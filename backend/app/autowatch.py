"""Auto watch: picks the best contracts for your budget every morning and tells you WHEN to enter.

At about 9:25 (and again around 11:30 and 13:30) it runs the budget filter over your watch list with your saved
budget, ranks every contract that fits by the chance of hitting your target before the stop
(engine.target_odds), and keeps the best few. For each one it sets an entry price a little below the current
premium (a normal pullback for that underlying), with the stop and target worked out from that entry.

You get the list on Telegram ("if it touches ₹118, enter; exit at ₹168 or ₹94"). Then every minute it watches
the live premiums: when one touches its entry zone you get an alert to enter, with the exit prices. Ideas that
fall through their stop before triggering are marked missed; whatever is left at 3:15 pm expires.
"""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select

from .config import Settings
from .db import session_scope
from .engine.budget import FilterInputs, run_budget_filter
from .engine.target_odds import target_odds
from .market.base import add_trading_days, market_open, now_ist, today_ist
from .models import User, WatchIdea
from .notify import Telegram, raise_alert

log = logging.getLogger(__name__)

DEFAULTS = {"on": False, "capital": 100000, "risk_pct": 2.0, "target_r": 2.0, "hold_days": 3, "max_ideas": 5,
            "min_chance": 0.30, "symbols": "", "index_options": True, "stock_options": True}
PLAN_TIMES = ((9, 25), (11, 30), (13, 30))


def prefs(u: User) -> dict:
    return {**DEFAULTS, **(u.auto_watch or {})}


def _tick(x: float) -> float:
    return round(round(x / 0.05) * 0.05, 2)


def entry_plan(f: dict, odds: dict, spot: float, stop_pct: float, target_r: float) -> dict | None:
    """Entry a little below today's premium: the premium after a normal pullback (0.3 of a day's move)."""
    px = float(f["entry_price"])
    delta = abs(f.get("delta") or 0.5)
    dm = (odds.get("daily_move_pct") or 1.0) / 100
    entry = _tick(max(px - delta * spot * dm * 0.3, px * 0.85))
    if entry <= 0.5:
        return None
    stop = _tick(entry * (1 - stop_pct / 100))
    target = _tick(entry + target_r * (entry - stop))
    if not (stop < entry < target):
        return None
    high = _tick(min(max(entry * 1.015, entry + 0.1), px - 0.05))  # zone stays below today's premium
    return {"entry": entry, "entry_high": max(high, entry), "stop": stop, "target": target}


def pick(md, s: Settings, p: dict, today: date) -> list[dict]:
    """The best contracts for this budget, with entry/stop/target. Options only (calls and puts)."""
    fi = FilterInputs(capital=float(p["capital"]), risk_pct=float(p["risk_pct"]), tolerance_pct=10,
                      hold_days=int(p["hold_days"]), allow_index_options=bool(p["index_options"]),
                      allow_stock_options=bool(p["stock_options"]), allow_futures=False, allow_stocks=False,
                      allow_spreads=False, target_r=float(p["target_r"]))
    extra = [x.strip().upper() for x in str(p.get("symbols") or "").split(",") if x.strip()]
    syms = list(dict.fromkeys(extra or ["NIFTY", "BANKNIFTY", *s.universe_list]))[:16]
    rows = []
    for sym in syms:
        try:
            cons = (md.contracts([sym]) or {}).get(sym) or []
            if not cons:
                continue
            key = next((c.underlying_key for c in cons if c.instrument_type != "EQ"), cons[0].underlying_key)
            candles = md.daily_candles(key, s.history_years, symbol=sym)
            if len(candles) < 60:
                continue
            br = run_budget_filter(md, sym, cons, fi, s, today, candles)
            fits = [f for f in br.fits if f.get("kind") in ("CE", "PE")]
            odds = target_odds(fits, candles, br.spot, fi.hold_days, today, s.risk_free_rate)
        except Exception as exc:
            log.info("auto watch: %s skipped: %s", sym, exc)
            continue
        for f in fits:
            o = odds.get(f["instrument_key"])
            if not o or o["p_target"] < float(p["min_chance"]) or o["exp_pnl_lot"] <= 0:
                continue
            plan = entry_plan(f, o, br.spot, s.option_stop_pct, float(p["target_r"]))
            if plan:
                rows.append({"symbol": sym, "f": f, "o": o, **plan})
    rows.sort(key=lambda r: (-r["o"]["p_target"], -r["o"]["exp_pnl_lot"]))
    out, per = [], {}
    for r in rows:
        if per.get(r["symbol"], 0) >= 2:
            continue
        per[r["symbol"]] = per.get(r["symbol"], 0) + 1
        out.append(r)
        if len(out) >= int(p["max_ideas"]):
            break
    return out


def idea_line(i: WatchIdea, n: int | None = None) -> str:
    head = f"{n}. " if n else ""
    exit_by = f", by {i.exit_by:%d %b}" if i.exit_by else ""
    return (f"{head}{i.label}: if it touches ₹{i.entry:g} (now ₹{i.price_at_pick:g}), enter ₹{i.entry:g}–{i.entry_high:g} "
            f"for {i.lots} lot{'s' if i.lots > 1 else ''} ({i.lots * i.lot_size} qty). Exit ₹{i.target:g} (target) or ₹{i.stop:g} (stop)"
            f"{exit_by}. Chance to hit target ≈{round(i.p_target * 100)}%.")


class AutoWatch:
    def __init__(self, settings: Settings, contexts, telegram: Telegram | None, clock=now_ist):
        self.s, self.contexts, self.tg, self.clock = settings, contexts, telegram, clock
        self.planned: dict[str, set] = {}  # user id -> plan slots done today, e.g. {"2026-12-11 9:25"}
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._expired_day = None  # the day whose leftover ideas were already expired
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="auto-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(60):
            try:
                self.tick()
            except Exception as exc:
                self.last_error = str(exc)[:300]
                log.exception("auto watch tick failed")

    # ------------------------------------------------------------------ scheduling
    def tick(self, now: datetime | None = None) -> dict:
        now = now or self.clock()
        out = {"planned": [], "alerts": 0}
        if not market_open(now):
            if now.weekday() < 5 and now.hour * 60 + now.minute >= 915 and self._expired_day != now.date():
                self._expire(now.date())  # once a day: a server kept awake at night must not query the database every minute
                self._expired_day = now.date()
            return out
        with session_scope() as db:
            users = [u.id for u in db.scalars(select(User).where(User.active.is_(True))).all() if prefs(u)["on"]]
        for uid in users:
            slot = self._due_slot(uid, now)
            if slot:
                self.plan(uid, now)
                self.planned.setdefault(uid, set()).add(slot)
                out["planned"].append(uid)
        out["alerts"] = self.check(now)
        return out

    def _due_slot(self, uid: str, now: datetime) -> str | None:
        done = self.planned.get(uid, set())
        due = None
        for h, m in PLAN_TIMES:
            if (now.hour, now.minute) >= (h, m):
                due = f"{now.date()} {h}:{m:02d}"
        return due if due and due not in done else None

    # ------------------------------------------------------------------ planning
    def plan(self, uid: str, now: datetime | None = None, force_note: str = "") -> list[WatchIdea]:
        """Pick today's ideas for one user and send the list. Keeps ideas that already triggered."""
        with self._lock:
            now = now or self.clock()
            today = now.date()
            with session_scope() as db:
                u = db.get(User, uid)
                if u is None:
                    return []
                p = prefs(u)
            C = self.contexts.get(uid)
            rows = pick(C.md, self.s, p, today)
            hold = int(p["hold_days"])
            with session_scope() as db:
                kept = {i.instrument_key for i in db.scalars(select(WatchIdea).where(
                    WatchIdea.user_id == uid, WatchIdea.day == today, WatchIdea.status != "watching")).all()}
                db.execute(delete(WatchIdea).where(WatchIdea.user_id == uid, WatchIdea.day == today,
                                                   WatchIdea.status == "watching"))
                ideas = []
                for r in rows:
                    f, o = r["f"], r["o"]
                    if f["instrument_key"] in kept:
                        continue
                    i = WatchIdea(user_id=uid, day=today, symbol=r["symbol"], instrument_key=f["instrument_key"],
                                  label=f.get("label") or f["trading_symbol"], kind=f["kind"], strike=f.get("strike"),
                                  expiry=str(f.get("expiry"))[:10], lot_size=f["lot_size"], lots=max(int(f.get("lots") or 1), 1),
                                  price_at_pick=float(f["entry_price"]), entry=r["entry"], entry_high=r["entry_high"],
                                  stop=r["stop"], target=r["target"], p_target=o["p_target"],
                                  exit_by=add_trading_days(today, hold))
                    db.add(i)
                    ideas.append(i)
                db.flush()
                title = (f"Auto watch {now:%H:%M}: {len(ideas)} contract{'s' if len(ideas) != 1 else ''} to watch"
                         if ideas else f"Auto watch {now:%H:%M}: nothing good enough for your budget right now")
                lines = [idea_line(i, n) for n, i in enumerate(ideas, 1)]
                head = (f"Budget ₹{float(p['capital']):,.0f} · max loss {p['risk_pct']}% · target {p['target_r']}× risk · "
                        f"hold {hold} days. I'll alert you when a premium touches its entry.")
                msg = "\n".join([head, *lines] + ([force_note] if force_note else []) +
                                ["Chances are estimates from past price moves, not promises. Not financial advice."])
                raise_alert(db, self.tg, f"aw:plan:{now:%Y%m%d%H%M}", "watch", title, msg, "info",
                            user_id=uid, chat_id=C.telegram_chat_id)
                for i in ideas:
                    db.expunge(i)
            return ideas

    # ------------------------------------------------------------------ live checks
    def check(self, now: datetime | None = None) -> int:
        now = now or self.clock()
        sent = 0
        with session_scope() as db:
            ideas = db.scalars(select(WatchIdea).where(WatchIdea.day == now.date(), WatchIdea.status == "watching")).all()
            by_user: dict[str, list[WatchIdea]] = {}
            for i in ideas:
                by_user.setdefault(i.user_id or "", []).append(i)
            for uid, mine in by_user.items():
                C = self.contexts.get(uid or None)
                keys = list({i.instrument_key for i in mine})
                prices = {}
                try:
                    snap = C.live.snapshot(keys) if C.live else {}
                    prices = {k: (v or {}).get("ltp") for k, v in snap.items()}
                    missing = [k for k in keys if not prices.get(k)]
                    if missing:
                        prices.update(C.md.ltp(missing) or {})
                except Exception as exc:
                    log.info("auto watch prices failed: %s", exc)
                for i in mine:
                    px = prices.get(i.instrument_key)
                    if not px:
                        continue
                    if px <= i.stop:
                        i.status = "missed"
                        continue
                    if px <= i.entry_high:
                        i.status, i.triggered_at, i.triggered_price = "triggered", now, float(px)
                        risk = (i.entry - i.stop) * i.lot_size * i.lots
                        reward = (i.target - i.entry) * i.lot_size * i.lots
                        msg = (f"Live ₹{px:g} is in your entry zone ₹{i.entry:g}–{i.entry_high:g}.\n"
                               f"Buy {i.lots} lot{'s' if i.lots > 1 else ''} ({i.lots * i.lot_size} qty) with a LIMIT order up to ₹{i.entry_high:g}.\n"
                               f"Exit at ₹{i.target:g} (target, +₹{reward:,.0f}) or ₹{i.stop:g} (stop, −₹{risk:,.0f})"
                               f"{f', latest by {i.exit_by:%d %b}' if i.exit_by else ''}.\n"
                               f"Chance to hit the target first ≈{round(i.p_target * 100)}%. Check the chart before you buy. Not financial advice.")
                        if raise_alert(db, self.tg, f"aw:hit:{i.id}", "watch", f"🎯 Entry now: {i.label} at ₹{px:g}", msg, "good",
                                       user_id=uid or None, chat_id=C.telegram_chat_id):
                            sent += 1
        return sent

    def _expire(self, day: date) -> None:
        with session_scope() as db:
            for i in db.scalars(select(WatchIdea).where(WatchIdea.day <= day, WatchIdea.status == "watching")).all():
                i.status = "expired"


def ideas_for(uid: str, day: date | None = None) -> list[dict]:
    day = day or today_ist()
    with session_scope() as db:
        rows = db.scalars(select(WatchIdea).where(WatchIdea.user_id == uid, WatchIdea.day >= day - timedelta(days=0))
                          .order_by(WatchIdea.p_target.desc())).all()
        return [{"id": i.id, "symbol": i.symbol, "label": i.label, "kind": i.kind, "strike": i.strike, "expiry": i.expiry,
                 "instrument_key": i.instrument_key, "lots": i.lots, "lot_size": i.lot_size, "price_at_pick": i.price_at_pick,
                 "entry": i.entry, "entry_high": i.entry_high, "stop": i.stop, "target": i.target, "p_target": i.p_target,
                 "exit_by": i.exit_by.isoformat() if i.exit_by else None, "status": i.status,
                 "triggered_price": i.triggered_price,
                 "triggered_at": i.triggered_at.isoformat() if i.triggered_at else None,
                 "line": idea_line(i)} for i in rows]
