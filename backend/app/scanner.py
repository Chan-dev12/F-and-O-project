"""Watches option premiums during market hours and alerts you (in the app and on Telegram) when one is shooting up.

Every minute (MOMENTUM_INTERVAL_SECONDS) it reads the near-the-money calls and puts of each watched symbol and
keeps a short history of every premium. An option is flagged when its premium jumped by at least
MOMENTUM_MIN_PCT_5M in about 5 minutes (or MOMENTUM_MIN_PCT_15M in about 15), it is not a penny option, and real
lots traded during the jump. Then it looks for the reason: fresh headlines on that symbol (fetched on the spot),
market-wide news, or the price itself (new day high, gap). The alert says what moved, by how much, and why.

At about 9:20 it also sends an opening report: how each symbol opened against yesterday's close, and the options
that gained most since the open, with the news behind them.
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict, deque
from datetime import date, datetime, timedelta

from sqlalchemy import select

from .config import Settings
from .db import session_scope
from .market.base import market_open, now_ist, today_ist
from .models import User
from .notify import Telegram, raise_alert

log = logging.getLogger(__name__)
INDICES = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY")


def change_over(series: deque, now: datetime, minutes: float) -> tuple[float, float, float] | None:
    """(% change, volume traded, actual minutes) from the newest point to the one about `minutes` ago."""
    if len(series) < 2:
        return None
    t_now, p_now, v_now = series[-1]
    target = now - timedelta(minutes=minutes)
    old = None
    for t, p, v in series:
        if t <= target:
            old = (t, p, v)
        else:
            break
    if old is None:
        # not enough history yet; only accept if we have at least 70% of the window
        t0, p0, v0 = series[0]
        if (t_now - t0).total_seconds() < minutes * 60 * 0.7:
            return None
        old = (t0, p0, v0)
    t0, p0, v0 = old
    if p0 <= 0:
        return None
    return (p_now / p0 - 1) * 100, max(v_now - v0, 0), (t_now - t0).total_seconds() / 60


class MomentumScanner:
    def __init__(self, settings: Settings, contexts, telegram: Telegram, news=None, clock=now_ist):
        self.s, self.contexts, self.tg, self.news, self.clock = settings, contexts, telegram, news, clock
        self.prem: dict[str, deque] = defaultdict(lambda: deque(maxlen=60))  # instrument -> (ts, ltp, volume)
        self.spot: dict[str, deque] = defaultdict(lambda: deque(maxlen=400))  # symbol -> (ts, spot, 0)
        self.meta: dict[str, dict] = {}
        self.prev_close: dict[str, float] = {}
        self.last_alert: dict[str, datetime] = {}
        self.opening_day: date | None = None
        self.last_scan: datetime | None = None
        self.last_error: str | None = None
        self.recent: deque = deque(maxlen=30)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="momentum-scanner", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.s.momentum_interval_seconds):
            if not market_open(self.clock()):
                continue
            try:
                self.tick()
            except Exception as exc:  # never let the scanner die
                self.last_error = str(exc)[:300]
                log.exception("momentum scan failed")

    @property
    def symbols(self) -> list[str]:
        extra = [x.strip().upper() for x in (self.s.momentum_symbols or "").split(",") if x.strip()]
        return list(dict.fromkeys([*INDICES[:2], *self.s.universe_list, *extra]))[: self.s.momentum_max_symbols]

    # ---------------------------------------------------------------- one scan
    def tick(self, now: datetime | None = None) -> list[dict]:
        with self._lock:
            now = now or self.clock()
            md = self.contexts.default.md
            found: list[dict] = []
            snaps: dict[str, dict] = {}
            for sym in self.symbols:
                try:
                    snap = self._read(md, sym, now)
                except Exception as exc:
                    log.info("momentum: %s unavailable: %s", sym, exc)
                    continue
                if snap:
                    snaps[sym] = snap
                    found += self._detect(sym, snap, now)
            self.last_scan = now
            alerts = []
            for f in found:
                key = f"{f['symbol']}:{f['kind']}"
                last = self.last_alert.get(key)
                if last and (now - last) < timedelta(minutes=self.s.momentum_cooldown_minutes):
                    continue
                self.last_alert[key] = now
                f["why"] = self._why(f, snaps.get(f["symbol"]), now)
                self.recent.appendleft({**f, "at": now.isoformat(timespec="seconds")})
                alerts.append(f)
                self._send(f"mom:{key}:{now:%Y%m%d%H%M}", "momentum", self._title(f), self._message(f), "warn")
            if self._opening_due(now) and snaps:
                self.opening_day = now.date()
                rep = self._opening(snaps, now)
                self._send(f"open:{now.date().isoformat()}", "opening", rep["title"], rep["message"], "info")
                alerts.append({"type": "opening", **rep})
            return alerts

    def _read(self, md, sym: str, now: datetime) -> dict | None:
        cons = (md.contracts([sym]) or {}).get(sym) or []
        opts = [c for c in cons if c.instrument_type in ("CE", "PE") and c.expiry >= now.date()]
        if not opts:
            return None
        ukey = next((c.underlying_key for c in cons if c.instrument_type != "EQ"), cons[0].underlying_key)
        exps = sorted({c.expiry for c in opts})
        exp = exps[0] if exps[0] > now.date() or len(exps) == 1 else exps[1]  # skip same-day expiry noise
        try:
            chain = md.option_chain(sym, ukey, exp, strikes_each_side=self.s.momentum_strikes)
        except TypeError:
            chain = md.option_chain(sym, ukey, exp)
        spot = chain.spot
        if not spot:
            return None
        self.spot[sym].append((now, spot, 0))
        if sym not in self.prev_close:
            try:
                d = md.daily_candles(ukey, 1, symbol=sym)
                d = d[d["ts"].dt.date < now.date()]
                if len(d):
                    self.prev_close[sym] = float(d["close"].iloc[-1])
            except Exception:
                pass
        lots = {c.instrument_key: c for c in opts if c.expiry == exp}
        strikes = sorted({q.strike for q in chain.quotes})
        atm = min(strikes, key=lambda k: abs(k - spot)) if strikes else spot
        rows = []
        for q in chain.quotes:
            c = lots.get(q.instrument_key)
            if not c or q.ltp <= 0:
                continue
            self.prem[q.instrument_key].append((now, float(q.ltp), float(q.volume or 0)))
            self.meta[q.instrument_key] = {"symbol": sym, "contract": c.trading_symbol, "kind": c.instrument_type,
                                           "strike": c.strike, "lot": c.lot_size, "expiry": exp.isoformat()}
            rows.append({"key": q.instrument_key, "ltp": float(q.ltp), "close": float(q.close or 0),
                         "volume": float(q.volume or 0), "oi": float(q.oi or 0), "kind": c.instrument_type,
                         "strike": c.strike, "lot": c.lot_size, "contract": c.trading_symbol})
        return {"spot": spot, "atm": atm, "rows": rows, "ukey": ukey, "expiry": exp}

    def _detect(self, sym: str, snap: dict, now: datetime) -> list[dict]:
        s = self.s
        best: dict[str, dict] = {}
        sp5 = change_over(self.spot[sym], now, 5)
        sp15 = change_over(self.spot[sym], now, 15)
        for r in snap["rows"]:
            if r["ltp"] < s.momentum_min_premium:
                continue
            ser = self.prem[r["key"]]
            c5, c15 = change_over(ser, now, 5), change_over(ser, now, 15)
            hit = None
            if c5 and c5[0] >= s.momentum_min_pct_5m:
                hit = ("5", c5)
            elif c15 and c15[0] >= s.momentum_min_pct_15m:
                hit = ("15", c15)
            if not hit:
                continue
            pct, vol, mins = hit[1]
            lots_traded = vol / max(r["lot"], 1)
            if lots_traded < s.momentum_min_lots:
                continue  # a jump with no trading behind it is usually a stale quote
            spot_chg = (sp5 if hit[0] == "5" else sp15)
            f = {"symbol": sym, "kind": r["kind"], "contract": r["contract"], "strike": r["strike"], "expiry": snap["expiry"].isoformat(),
                 "ltp": round(r["ltp"], 2), "pct": round(pct, 1), "minutes": round(mins, 1), "lots_traded": int(lots_traded),
                 "day_pct": round((r["ltp"] / r["close"] - 1) * 100, 1) if r["close"] > 0 else None,
                 "spot": round(snap["spot"], 2), "spot_pct": round(spot_chg[0], 2) if spot_chg else None,
                 "atm": snap["atm"], "lot": r["lot"]}
            cur = best.get(r["kind"])
            if cur is None or f["pct"] > cur["pct"]:
                best[r["kind"]] = f  # one alert per symbol and side: the strongest mover
        return list(best.values())

    # ---------------------------------------------------------------- reasons
    def _why(self, f: dict, snap: dict | None, now: datetime) -> dict:
        sym, bullish = f["symbol"], f["kind"] == "CE"
        if self.news and self.s.news_enabled:
            try:
                self.news.fetch_symbol(sym, max_age_minutes=10)
            except Exception as exc:
                log.info("momentum news fetch failed: %s", exc)
        from .news import news_rows

        try:
            rows = news_rows(3, sym, "low", 80)
        except Exception:
            rows = []
        want = "bullish" if bullish else "bearish"
        mine = [r for r in rows if sym in r["symbols"]]
        market = [r for r in rows if r["scope"] == "market" and r["impact"] in ("high", "medium")]

        def age(r):
            try:
                return int((now - datetime.fromisoformat(r["published_at"])).total_seconds() // 60)
            except Exception:
                return None

        for pool, label in ((mine, "news on this stock"), (market, "market-wide news")):
            match = [r for r in pool if r["direction"] == want] or ([r for r in pool if r["direction"] == "mixed"] if pool is mine else [])
            if match:
                r = match[0]
                return {"type": "news", "label": label, "headline": r["title"], "source": r["source"],
                        "minutes_ago": age(r), "impact": r["impact"], "link": r["link"]}
        # no news: describe the price action
        ser = self.spot[sym]
        reasons = []
        if len(ser) > 3:
            prior_high = max(p for _, p, _ in list(ser)[:-1])
            prior_low = min(p for _, p, _ in list(ser)[:-1])
            if bullish and f["spot"] > prior_high:
                reasons.append(f"{sym} just made a new high for the session ({f['spot']:g})")
            if not bullish and f["spot"] < prior_low:
                reasons.append(f"{sym} just made a new low for the session ({f['spot']:g})")
        pc = self.prev_close.get(sym)
        if pc:
            day = (f["spot"] / pc - 1) * 100
            reasons.append(f"{sym} is {day:+.2f}% on the day")
        against = [r for r in mine if r["direction"] not in (want, "mixed", "neutral")]
        return {"type": "price", "label": "no matching news found",
                "detail": "; ".join(reasons) or "buying in the option itself (flows or short covering)",
                "contrary": against[0]["title"] if against else None}

    # ---------------------------------------------------------------- opening report
    def _opening_due(self, now: datetime) -> bool:
        mins = now.hour * 60 + now.minute
        return self.opening_day != now.date() and 560 <= mins < 600  # 9:20 to 10:00

    def _opening(self, snaps: dict, now: datetime) -> dict:
        gaps = []
        for sym, snap in snaps.items():
            pc = self.prev_close.get(sym)
            if pc:
                gaps.append((sym, (snap["spot"] / pc - 1) * 100, snap["spot"]))
        gaps.sort(key=lambda g: -abs(g[1]))
        movers = []
        for sym, snap in snaps.items():
            for r in snap["rows"]:
                if r["close"] > 0 and r["ltp"] >= self.s.momentum_min_premium:
                    movers.append({"symbol": sym, "contract": r["contract"], "kind": r["kind"], "ltp": r["ltp"],
                                   "day_pct": (r["ltp"] / r["close"] - 1) * 100})
        movers.sort(key=lambda m: -m["day_pct"])
        top = movers[:5]
        lines = []
        if gaps:
            lines.append("Opening vs yesterday's close:")
            for sym, g, sp in gaps[:6]:
                arrow = "🟢" if g > 0.15 else "🔴" if g < -0.15 else "⚪"
                lines.append(f"{arrow} {sym} {sp:,.2f} ({g:+.2f}%)")
        if top:
            lines.append("")
            lines.append("Options up most since yesterday:")
            for m in top:
                why = self._why({"symbol": m["symbol"], "kind": m["kind"], "spot": snaps[m["symbol"]]["spot"]}, snaps[m["symbol"]], now)
                reason = (f"news: {why['headline'][:90]}" if why["type"] == "news" else why["detail"][:90])
                lines.append(f"• {m['contract']} ₹{m['ltp']:.2f} ({m['day_pct']:+.0f}%) – {reason}")
        lead = gaps[0] if gaps else None
        title = (f"Opening report: {lead[0]} {'gap up' if lead[1] > 0 else 'gap down'} {lead[1]:+.2f}%"
                 if lead and abs(lead[1]) >= 0.3 else "Opening report: a quiet open")
        return {"title": title, "message": "\n".join(lines) or "No data yet.", "gaps": gaps[:6], "movers": top}

    # ---------------------------------------------------------------- output
    def _title(self, f: dict) -> str:
        side = "Call" if f["kind"] == "CE" else "Put"
        return f"⚡ {f['contract']} {side} premium +{f['pct']:.0f}% in {f['minutes']:.0f} min"

    def _message(self, f: dict) -> str:
        w = f["why"]
        lines = [f"Premium now ₹{f['ltp']:.2f} ({'+' if (f['day_pct'] or 0) >= 0 else ''}{f['day_pct']}% today) · "
                 f"{f['lots_traded']} lots traded in the move."]
        if f.get("spot_pct") is not None:
            lines.append(f"{f['symbol']} at {f['spot']:,.2f} ({f['spot_pct']:+.2f}% over the same minutes).")
        if w["type"] == "news":
            ago = f", {w['minutes_ago']} min ago" if w.get("minutes_ago") is not None else ""
            lines.append(f"Why: {w['label']} – \"{w['headline'][:150]}\" ({w['source']}{ago}, {w['impact']} impact).")
        else:
            lines.append(f"Why: {w['label']}; {w['detail']}.")
            if w.get("contrary"):
                lines.append(f"Careful: a recent headline points the other way – \"{w['contrary'][:120]}\".")
        lines.append("Fast spikes often fade: check the chart and use Analyze a call before entering. Not financial advice.")
        origin = (self.s.frontend_origins.split(",")[0].strip() if self.s.frontend_origins else "")
        if origin.startswith("https"):
            lines.append(f"Analyze: {origin.rstrip('/')}/analyze?q={f['symbol']}%20{f['strike']:g}%20{f['kind']}")
        return "\n".join(lines)

    def _send(self, key: str, kind: str, title: str, message: str, level: str) -> int:
        n = 0
        with session_scope() as db:
            users = db.scalars(select(User).where(User.active.is_(True), User.momentum_alerts.is_(True))).all()
            for u in users:
                chat = self.contexts.get(u.id).telegram_chat_id
                if raise_alert(db, self.tg, key, kind, title, message, level, user_id=u.id, chat_id=chat):
                    n += 1
        return n

    def status(self) -> dict:
        return {"enabled": self.s.momentum_enabled, "running": bool(self._thread and self._thread.is_alive()),
                "market_open": market_open(self.clock()), "symbols": self.symbols,
                "last_scan": self.last_scan.isoformat(timespec="seconds") if self.last_scan else None,
                "last_error": self.last_error, "recent": list(self.recent)[:15],
                "rules": {"pct_5m": self.s.momentum_min_pct_5m, "pct_15m": self.s.momentum_min_pct_15m,
                          "min_premium": self.s.momentum_min_premium, "min_lots": self.s.momentum_min_lots,
                          "cooldown_minutes": self.s.momentum_cooldown_minutes}}


__all__ = ["MomentumScanner", "change_over", "today_ist"]
