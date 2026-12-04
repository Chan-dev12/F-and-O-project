"""Trade manager: watches your open trades and WAIT calls on live prices, every few seconds.

For every open journal trade
  * stop hit        -> alert (paper trades are closed at the live price automatically)
  * target hit      -> alert (paper trades closed)
  * up 1R or more   -> suggests moving the stop to breakeven (paper trades: done automatically)
  * time stop date  -> alert to exit as planned (paper trades closed)
For WAIT verdicts from the last 2 days: alerts when the price comes back inside the entry zone,
so you can re-run the debate. With Angel One connected it also watches your live day P&L
against the daily loss limit.

It never places, modifies or cancels a real order. Real trades only get alerts.
"""

from __future__ import annotations

import logging
import threading
from datetime import timedelta

from sqlalchemy import select

from .agents.risk_gate import market_session
from .config import Settings
from .db import session_scope
from .learning.journal import close_trade_row
from .market.base import now_ist, today_ist
from .market.broker import strategy_sign
from .models import Decision, Trade, utcnow
from .notify import Telegram, raise_alert

log = logging.getLogger(__name__)


class TradeManager:
    def __init__(self, settings: Settings, md, live, broker, telegram: Telegram):
        self.s, self.md, self.live, self.broker, self.tg = settings, md, live, broker, telegram
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_tick: str | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="trade-manager", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.s.trade_manager_interval_seconds):
            if self.s.data_mode != "demo" and not market_session()["open"]:
                continue  # real prices only move during the session
            try:
                self.tick()
            except Exception as exc:
                log.warning("trade manager tick failed: %s", exc)

    # ------------------------------------------------------------------
    def tick(self) -> list[dict]:
        made: list[dict] = []
        with session_scope() as db:
            trades = db.scalars(select(Trade).where(Trade.status == "open")).all()
            since = utcnow() - timedelta(days=2)
            waits = db.scalars(select(Decision).where(Decision.decision == "WAIT", Decision.created_at >= since)).all()
            keys = [t.instrument_key for t in trades if t.instrument_key] + [d.instrument_key for d in waits if d.instrument_key]
            prices = self.live.snapshot(list(dict.fromkeys(keys))) if keys else {}
            for t in trades:
                px = (prices.get(t.instrument_key or "") or {}).get("ltp")
                if px is not None:
                    made += self._check_trade(db, t, float(px))
            for d in waits:
                px = (prices.get(d.instrument_key or "") or {}).get("ltp")
                th = (d.thesis or {}).get("thesis") or {}
                lo, hi = th.get("entry_zone_low"), th.get("entry_zone_high")
                if px is not None and lo and hi and lo <= px <= hi:
                    a = raise_alert(db, self.tg, f"wait:{d.id}", "wait", f"{d.contract}: back in the entry zone",
                                    f"Live {px:.2f} is inside {lo:.2f}-{hi:.2f}. The Judge said WAIT; re-run the debate "
                                    f"before acting.", "info", decision_id=d.id)
                    if a:
                        made.append({"kind": "wait", "decision_id": d.id})
            made += self._check_day_loss(db)
            if any(m["kind"] in ("stop", "target", "time") for m in made):
                from .learning import lessons as lessons_mod

                db.flush()
                lessons_mod.mine(db, self.s)
        self.last_tick = now_ist().isoformat(timespec="seconds")
        return made

    def _check_trade(self, db, t: Trade, px: float) -> list[dict]:
        sign = strategy_sign(t.strategy)
        paper = t.mode == "paper"
        name = t.contract
        out = []

        def alert(kind, title, msg, level):
            a = raise_alert(db, self.tg, f"{kind}:{t.id}", kind, title, msg, level, trade_id=t.id, decision_id=t.decision_id)
            if a:
                out.append({"kind": kind, "trade_id": t.id})

        if t.stop is not None and sign * (px - t.stop) <= 0:
            if paper:
                close_trade_row(db, t, px, "stop", self.md)
            alert("stop", f"{name} hit its stop", f"Live {px:.2f} vs stop {t.stop:.2f}. "
                  + ("Paper trade closed." if paper else "Exit in your Angel One app as planned."), "danger")
            return out
        if t.target is not None and sign * (px - t.target) >= 0:
            if paper:
                close_trade_row(db, t, px, "target", self.md)
            alert("target", f"{name} reached its target", f"Live {px:.2f} vs target {t.target:.2f}. "
                  + ("Paper trade closed." if paper else "Book the profit or trail the stop."), "good")
            return out
        risk = abs(t.entry_price - t.stop) if t.stop is not None else 0
        if risk and sign * (px - t.entry_price) >= risk and sign * (t.stop - t.entry_price) < 0:
            if paper:
                t.stop = t.entry_price
            alert("trail", f"{name} is up 1R: protect it", f"Live {px:.2f}. Move the stop to breakeven "
                  f"({t.entry_price:.2f})" + (" - done for this paper trade." if paper else "."), "good")
        if t.time_stop_date and today_ist() >= t.time_stop_date:
            if paper:
                close_trade_row(db, t, px, "time", self.md)
            alert("time", f"{name}: time stop reached", f"The planned holding period ended. Live {px:.2f}. "
                  + ("Paper trade closed." if paper else "Exit as planned unless a new debate says otherwise."), "warn")
        return out

    def _check_day_loss(self, db) -> list[dict]:
        if not (self.broker and getattr(self.broker, "live", False)):
            return []
        try:
            f = self.broker.funds()
        except Exception:
            return []
        mtm = f.m2m_realized + f.m2m_unrealized
        capital = f.net or f.available_cash
        limit = capital * self.s.daily_loss_limit_pct / 100 if capital else 0
        if limit and -mtm >= limit:
            a = raise_alert(db, self.tg, f"dayloss:{today_ist().isoformat()}", "dayloss", "Daily loss limit reached",
                            f"Angel One shows Rs {mtm:,.0f} today (limit -Rs {limit:,.0f}). The risk gate blocks new trades "
                            f"for the rest of the day. Step away from the screen.", "danger")
            return [{"kind": "dayloss"}] if a else []
        return []
