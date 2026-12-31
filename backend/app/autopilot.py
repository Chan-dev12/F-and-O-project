"""Autopilot: you set today's capital, stop loss % and target % (both as % of capital); it does the rest.

Each trading day
1. Picks (09:30, again at 11:30 and 13:30 while it has room for more trades): the best calls for today's
   numbers, with the same engine as "Calls for your capital" (fits capital and max loss, chance of the target
   before the stop, average after charges). Names with an open position or a results/RBI/Fed/Budget day inside
   the hold are left out.
2. Chart, every completed 15-minute bar: support and resistance, fair value gaps and volume on the stock or
   index (engine.structure). Nothing happens until the chart says ENTER.
3. AI review (autopilot_ai): Gemini weighs the budget, the news, the type of market and the chart and says TAKE
   or SKIP. It can only veto.
4. Guardrails, then the order: trades per day, open autopilot positions, last entry time, pause, and the full
   risk gate (daily loss lock, losing streak, portfolio heat, no doubling up...).
   * Paper: a paper trade at the live price; the trade manager closes it at the target, stop or exit date.
   * Real: a LIMIT order on Angel One. The fill is read back from the order book (unfilled orders are cancelled
     after a few minutes), a GTT stop-loss goes in, and the autopilot sells with a LIMIT order at the target or
     on the exit date after checking the position is still there.

No numbers for today means no trading today. Real orders unlock only after `autopilot_unlock_trades` closed
autopilot paper trades on live data with a net profit after charges, and also need Angel One connected,
'Allow real orders' and ORDERS_ENABLED=true on a server that runs from the static IP registered with Angel One.
"""

from __future__ import annotations

import logging
import math
import threading
from datetime import date, datetime, timedelta

import pandas as pd
from sqlalchemy import select

from .agents.risk_gate import check as gate_check
from .agents.risk_gate import journal_state
from .autopilot_ai import market_picture, review
from .deep_analysis import brief
from .config import Settings
from .db import session_scope
from .engine.structure import _prep, decide, read_chart
from .learning.journal import close_trade_row
from .learning.tags import events_in_window
from .market.base import IST, add_trading_days, market_open, now_ist
from .market.broker import OrderLeg
from .models import AutopilotCall, AutopilotDay, AutopilotEvent, BrokerOrder, CalendarEvent, Trade, User, utcnow
from .notify import Telegram, raise_alert
from .picks import find_picks, worst_case_lots

log = logging.getLogger(__name__)

DEFAULTS = {"on": False, "mode": "paper", "paused": False, "max_trades_per_day": 1, "max_open": 2, "symbols": "",
            "allow_stocks": True, "allow_stock_options": True, "allow_index_options": True, "ai_review": True,
            "real_unlocked_at": None}
PLAN_SLOTS = ("09:30",)  # kept for the API; calls are now looked for every AUTOPILOT_SCAN_MINUTES (see _due_slot)
MAX_CALLS = 5          # calls watched at once
RUN_UP_SHARE = 0.5     # the stock/index already covered this share of the move the target needs: too late
RUN_UP_PCT = 15.0      # fallback when the pick's spot price is unknown: the contract's own price ran up this much
EXIT_ORDER_MINUTES = 3  # an unfilled exit order is re-priced after this long
STOP_GRACE_MINUTES = 2  # stop touched but the GTT did not fire: sell after this long
EVENT_KINDS = {"results", "rbi", "fed", "budget"}
DONE = {"entered", "ordered"}


def prefs(u: User | None) -> dict:
    return {**DEFAULTS, **((u.autopilot if u else None) or {})}


def inr(x: float) -> str:
    """Rupees with Indian grouping, like the app shows them: 200000 -> ₹2,00,000."""
    n = int(round(abs(float(x or 0))))
    s = str(n)
    if len(s) > 3:
        head, tail, parts = s[:-3], s[-3:], []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if float(x or 0) < 0 else "") + "₹" + s




def _choose(items: list[dict], day: date, hold: int, acted: set[str], held: set[str], kept: list) -> tuple[list[dict], list[dict]]:
    """Which passed picks become calls to watch, and why the others are left out (shown in 'Why no trade yet')."""
    chosen, left = [], []
    kept_keys, kept_syms = {c.instrument_key for c in kept}, {c.symbol for c in kept}
    for it in items:
        sym = it["symbol"]
        if it["instrument_key"] in kept_keys:
            continue
        why, kind = None, None
        if sym in acted:
            why, kind = "already traded, skipped or expired today", "acted"
        elif sym in held:
            why, kind = "you already hold a position in it", "held"
        elif sym in kept_syms or any(x["symbol"] == sym for x in chosen):
            why, kind = "already watching another contract on it", "dup"
        elif len(chosen) + len(kept) >= MAX_CALLS:
            why, kind = f"already watching {MAX_CALLS} calls", "full"
        else:
            ev = _events(sym, day, hold)
            if ev:
                e = ev[0]
                what = {"results": f"{sym} results", "rbi": "RBI policy", "fed": "US Fed decision", "budget": "Union Budget"}.get(
                    e["kind"], e["kind"])
                why, kind = f"{what} on {date.fromisoformat(e['date']):%d %b} falls inside the {hold}-day hold", "event"
        if why:
            left.append({"label": it["label"], "symbol": sym, "why": why, "kind": kind})
        else:
            chosen.append(it)
    return chosen, left

def _mins_between(iso: str, now: datetime) -> float:
    try:
        then = datetime.fromisoformat(iso)
        return (now - then).total_seconds() / 60
    except (TypeError, ValueError):
        return 1e9

def _hhmm(t: str) -> tuple[int, int]:
    h, m = t.split(":")
    return int(h), int(m)


def _tick(px: float, up: bool) -> float:
    steps = px / 0.05
    return round((math.ceil(steps - 1e-9) if up else math.floor(steps + 1e-9)) * 0.05, 2)


def _aware(dt):
    from datetime import timezone

    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _utc(dt: datetime) -> datetime:
    """Stored in UTC: SQLite keeps no zone, and naive values are read back as UTC."""
    from datetime import timezone

    return dt.astimezone(timezone.utc)


def _tags(t: Trade) -> list[str]:
    return list(t.tags or [])


def is_autopilot(t: Trade) -> bool:
    return "source:autopilot" in _tags(t)


def paper_record(db, uid: str | None, s: Settings) -> dict:
    """The autopilot's closed paper trades on live data: the record that unlocks real orders."""
    rows = db.scalars(select(Trade).where(Trade.user_id == uid, Trade.mode == "paper", Trade.status == "closed")).all()
    mine = [t for t in rows if is_autopilot(t)]
    live = [t for t in mine if "data:demo" not in _tags(t)]
    n = len(live)
    net = round(sum(t.pnl or 0 for t in live), 0)
    wins = sum(1 for t in live if (t.pnl or 0) > 0)
    targets = sum(1 for t in live if t.exit_reason == "target")
    ids = [t.id for t in live]
    calls = db.scalars(select(AutopilotCall).where(AutopilotCall.trade_id.in_(ids))).all() if ids else []
    avg_chance = round(sum(c.p_target for c in calls) / len(calls), 3) if calls else None
    need = s.autopilot_unlock_trades
    return {"trades": n, "needed": need, "net_pnl": net, "wins": wins, "win_rate": round(wins / n, 3) if n else None,
            "target_rate": round(targets / n, 3) if n else None, "avg_chance": avg_chance,
            "unlocked": n >= need and net > 0, "demo_trades": len(mine) - n}


def real_ready(rec: dict, C) -> tuple[bool, str]:
    if not rec["unlocked"]:
        left = max(rec["needed"] - rec["trades"], 0)
        return False, (f"{left} more autopilot paper trade{'s' if left != 1 else ''} on live data needed" if left
                       else "the paper record is not in profit after charges yet")
    if not (C.broker and getattr(C.broker, "live", False)):
        return False, "Angel One is not connected"
    if not C.orders_enabled:
        return False, "real orders are off ('Allow real orders' in My settings and ORDERS_ENABLED on the server)"
    return True, ""


def _events(symbol: str, today: date, hold: int) -> list[dict]:
    with session_scope() as db:
        rows = db.scalars(select(CalendarEvent).where(CalendarEvent.date >= today)).all()
        evs = [{"symbol": r.symbol, "date": r.date.isoformat(), "kind": r.kind, "note": r.note} for r in rows if r.kind in EVENT_KINDS]
    return events_in_window(evs, symbol, today, hold)


def chart_summary(ch: dict, dec: dict) -> dict:
    if not ch.get("ok"):
        return {"ok": False, "decision": dec}
    return {"ok": True, "bar": ch["bar"], "price": ch["price"], "trend": ch["trend"], "vwap": ch["vwap"],
            "supports": ch["supports"][:3], "resistances": ch["resistances"][:3], "gaps": ch["gaps"][:4],
            "volume": ch["volume"], "decision": dec}


class Autopilot:
    def __init__(self, settings: Settings, contexts, telegram: Telegram | None, pool=None, clock=now_ist):
        self.s, self.contexts, self.tg, self.pool, self.clock = settings, contexts, telegram, pool, clock
        self.last_error: str | None = None
        self.last_tick: str | None = None
        self.started_at: str = now_ist().isoformat(timespec="seconds")  # when this server process (re)started
        self._expired_day: date | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ thread
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="autopilot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.wait(60):
            try:
                self.tick()
            except Exception as exc:
                self.last_error = str(exc)[:300]
                log.exception("autopilot tick failed")

    # ------------------------------------------------------------------ helpers
    def _event(self, db, uid, day: date, kind: str, msg: str, level: str = "info", call_id: str | None = None,
               alert_title: str | None = None, alert_key: str | None = None, C=None) -> None:
        db.add(AutopilotEvent(user_id=uid, day=day, kind=kind, level=level, message=msg, call_id=call_id))
        if alert_title:
            raise_alert(db, self.tg, alert_key or f"ap:{kind}:{call_id or day}", "autopilot", alert_title, msg, level,
                        user_id=uid, chat_id=getattr(C, "telegram_chat_id", None))

    def _prices(self, C, keys: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        try:
            snap = C.live.snapshot(keys) if C.live else {}
            out = {k: float((v or {}).get("ltp")) for k, v in snap.items() if (v or {}).get("ltp")}
            missing = [k for k in keys if k not in out]
            if missing:
                out.update({k: float(v) for k, v in (C.md.ltp(missing) or {}).items() if v})
        except Exception as exc:
            log.info("autopilot prices failed: %s", exc)
        return out

    def _today_plan(self, db, uid, day: date) -> AutopilotDay | None:
        return db.scalars(select(AutopilotDay).where(AutopilotDay.user_id == uid, AutopilotDay.day == day)).first()

    def _calls(self, db, uid, day: date, status: set[str] | None = None) -> list[AutopilotCall]:
        q = select(AutopilotCall).where(AutopilotCall.user_id == uid, AutopilotCall.day == day)
        rows = db.scalars(q.order_by(AutopilotCall.p_target.desc())).all()
        return [c for c in rows if status is None or c.status in status]

    def _open_autopilot(self, db, uid) -> list[Trade]:
        return [t for t in db.scalars(select(Trade).where(Trade.user_id == uid, Trade.status == "open")).all() if is_autopilot(t)]

    # ------------------------------------------------------------------ the tick
    def tick(self, now: datetime | None = None) -> dict:
        now = (now or self.clock()).astimezone(IST)
        out = {"users": 0}
        if now.weekday() >= 5:
            return out
        if not market_open(now):
            if now.hour * 60 + now.minute >= 15 * 60 + 30 and self._expired_day != now.date():
                self._expire_day(now.date())  # once a day: a server kept awake at night must not query the database every minute
                self._expired_day = now.date()
            return out
        with session_scope() as db:
            users = [u.id for u in db.scalars(select(User).where(User.active.is_(True))).all() if prefs(u)["on"]]
        for uid in users:
            try:
                self.run_user(uid, now)
                out["users"] += 1
            except Exception as exc:
                self.last_error = f"{uid}: {exc}"[:300]
                log.exception("autopilot failed for %s", uid)
        self.last_tick = now.isoformat(timespec="seconds")
        return out

    def run_user(self, uid: str, now: datetime, force: bool = False) -> None:
        """One pass for one user. `force` (the Run now button, demo data only) ignores the clock."""
        with self._lock:
            day = now.date()
            C = self.contexts.get(uid)
            with session_scope() as db:
                u = db.get(User, uid)
                p = prefs(u)
                plan = self._today_plan(db, uid, day)
                if plan is None:
                    if not db.scalars(select(AutopilotEvent).where(AutopilotEvent.user_id == uid, AutopilotEvent.day == day,
                                                                   AutopilotEvent.kind == "skip", AutopilotEvent.call_id.is_(None))).first():
                        self._event(db, uid, day, "skip", "No capital, stop loss and target set for today: the autopilot is "
                                    "skipping today. Set today's numbers to start it.", "warn")
                    plan_obj = None
                else:
                    plan_obj = {"capital": plan.capital, "sl_pct": plan.sl_pct, "target_pct": plan.target_pct,
                                "hold_days": plan.hold_days, "slots": list(plan.planned_slots or [])}
                self._check_unlock(db, uid, day, u, C)
            self.sync_orders(uid, now, C)
            self.manage_exits(uid, now, C)
            if plan_obj is None or p["paused"]:
                return
            slot = self._due_slot(plan_obj["slots"], now, force)
            if slot:
                self.plan(uid, now, C, p, plan_obj, slot)
            self.check_calls(uid, now, C, p, plan_obj, force)

    def _due_slot(self, done: list[str], now: datetime, force: bool) -> str | None:
        """Look for calls every AUTOPILOT_SCAN_MINUTES from the first scan time until the last entry time."""
        hm = (now.hour, now.minute)
        stamp = f"{now.hour:02d}:{now.minute:02d}"
        if force:
            return stamp
        if hm < _hhmm(self.s.autopilot_first_scan) or hm >= _hhmm(self.s.autopilot_last_entry):
            return None
        if done:
            h, m = _hhmm(done[-1])
            if (now.hour * 60 + now.minute) - (h * 60 + m) < self.s.autopilot_scan_minutes:
                return None
        return stamp

    def _check_unlock(self, db, uid, day: date, u: User, C) -> None:
        p = prefs(u)
        if p.get("real_unlocked_at"):
            return
        rec = paper_record(db, uid, self.s)
        if rec["unlocked"]:
            u.autopilot = {**p, "real_unlocked_at": now_ist().isoformat(timespec="seconds")}
            self._event(db, uid, day, "unlock", f"Real orders unlocked: {rec['trades']} autopilot paper trades, net "
                        f"+{inr(rec['net_pnl'])} after charges. Switch the mode to Real on the Autopilot page when you "
                        "are ready (Angel One and 'Allow real orders' needed).", "good",
                        alert_title="Autopilot: real orders unlocked", alert_key=f"ap:unlock:{uid}", C=C)

    def _expire_day(self, day: date) -> None:
        with session_scope() as db:
            for c in db.scalars(select(AutopilotCall).where(AutopilotCall.day <= day, AutopilotCall.status == "watching")).all():
                c.status, c.note, c.updated_at = "expired", "The day ended without a chart signal.", utcnow()

    # ------------------------------------------------------------------ 1. picks
    def plan(self, uid: str, now: datetime, C, p: dict, plan: dict, slot: str) -> list[str]:
        day = now.date()
        inp = {"capital": plan["capital"], "risk_pct": plan["sl_pct"], "target_r": plan["target_pct"] / plan["sl_pct"],
               "hold_days": plan["hold_days"], "tolerance_pct": 0, "allow_stocks": p["allow_stocks"],
               "allow_stock_options": p["allow_stock_options"], "allow_index_options": p["allow_index_options"],
               "universe": [x.strip().upper() for x in str(p.get("symbols") or "").split(",") if x.strip()]}
        try:
            res = find_picks(C.md, self.s, inp, day)
        except Exception as exc:
            with session_scope() as db:
                self._event(db, uid, day, "error", f"Could not pick calls: {exc}"[:400], "danger")
            return []
        with session_scope() as db:
            row = self._today_plan(db, uid, day)
            prev = dict(row.plan_info or {})
            row.planned_slots = list(row.planned_slots or [])[-80:] + [slot]
            calls = self._calls(db, uid, day)
            acted = {c.symbol for c in calls if c.status not in ("watching",)}
            # Calls still recommended keep watching (with their chart state); the ones that no longer pass are dropped.
            still = {it["instrument_key"] for it in res["items"]}
            kept = []
            for c in calls:
                if c.status == "watching":
                    if c.instrument_key in still:
                        kept.append(c)
                    else:
                        db.delete(c)
            held = set(journal_state(db, uid)["open_underlyings"])
            chosen, left_out = _choose(res["items"], day, plan["hold_days"], acted, held, kept)
            skipped = [f"{x['symbol']} ({x['why']})" for x in left_out if x["kind"] == "event"]
            names = []
            info = {"slot": slot, "at": now.isoformat(timespec="minutes"), "symbols": res.get("symbols"),
                    "examined": res.get("examined"), "fitting": res.get("fitting"), "recommended": len(res["items"]),
                    "chosen": len(chosen) + len(kept), "new": len(chosen), "scans": len(row.planned_slots),
                    "blocked": res.get("blocked") or {}, "budget_rejects": res.get("budget_rejects") or {},
                    "closest": res.get("closest"), "event_skips": skipped, "left_out": left_out[:8], "suggestions": []}
            for it in chosen:
                c = AutopilotCall(user_id=uid, day=day, symbol=it["symbol"], underlying_key=it.get("underlying_key") or "",
                                  instrument_key=it["instrument_key"], label=it["label"], kind=it["kind"], strategy=it["strategy"],
                                  direction=-1 if it["kind"] == "PE" else 1, lots=it["lots"], lot_size=it["lot_size"],
                                  entry=it["entry"], stop=it["stop"], target=it["target"], p_target=it["p_target"],
                                  expected=it["expected"], charges=it["charges"], max_loss=it["max_loss"], cost=it["cost"],
                                  move_to_target_pct=it.get("move_to_target_pct"), expiry=it.get("expiry"), dte=it.get("dte"),
                                  hold_days=plan["hold_days"], exit_by=date.fromisoformat(it["exit_by"]),
                                  call_wall=it.get("call_wall"), put_wall=it.get("put_wall"),
                                  note="Picked. Waiting for the chart to confirm an entry.")
                db.add(c)
                names.append(f"{it['label']} ({round(it['p_target'] * 100)}%)")
            budget = (f"{inr(plan['capital'])}, stop loss {plan['sl_pct']:g}% ({inr(plan['capital'] * plan['sl_pct'] / 100)}), "
                      f"target {plan['target_pct']:g}% ({inr(plan['capital'] * plan['target_pct'] / 100)})")
            if names:
                msg = (f"{slot}: new call{'s' if len(names) > 1 else ''} for {budget}: " + ", ".join(names) + ". It enters only "
                       "when the chart confirms and the AI review agrees." + (f" Left out for events: {', '.join(skipped)}." if skipped else ""))
                self._event(db, uid, day, "plan", msg, "info", alert_title=f"Autopilot {slot}: {len(names)} new call(s) to watch",
                            alert_key=f"ap:plan:{day}:{slot}", C=C)
            elif not kept and (not prev or prev.get("chosen", 0) > 0 or prev.get("slot") is None):
                # log 'nothing' once when it starts, not every 5 minutes
                why = ("Passed the checks but left out: " + "; ".join(f"{x['label']}: {x['why']}" for x in left_out[:3]) + "."
                       if left_out else
                       res["not_worth"][0]["why_not"] if res.get("not_worth") else
                       (f"Nothing fits: the cheapest ({res['closest']['label']}) needs about {inr(res['closest']['need_capital'])}."
                        if res.get("closest") else "No contract fits today's numbers."))
                self._event(db, uid, day, "plan", f"{slot}: nothing worth trading for {budget}. {why} Checking again every "
                            f"{self.s.autopilot_scan_minutes} minutes.", "warn")
            fresh = prev.get("suggested_at") and _mins_between(prev["suggested_at"], now) < self.s.autopilot_suggest_minutes
            if fresh and not chosen and not kept:
                info["suggestions"], info["suggested_at"] = prev.get("suggestions") or [], prev["suggested_at"]
            row.plan_info = info
        if chosen and self.s.autopilot_deep:
            self._start_deep(C, uid, day, plan, chosen)
        if not names and not kept and "suggested_at" not in info:
            info["suggestions"], info["suggested_at"] = self._suggest(C, p, plan, day, uid), now.isoformat(timespec="minutes")
            with session_scope() as db:
                row = self._today_plan(db, uid, day)
                if row is not None:
                    row.plan_info = info
        return names

    # ------------------------------------------------------------------ deep analysis
    deep_inline = False  # tests run it in the same thread

    def _start_deep(self, C, uid: str, day: date, plan: dict, items: list[dict]) -> None:
        calls = [{**it, "direction": -1 if it["kind"] == "PE" else 1, "hold_days": plan["hold_days"]} for it in items]
        if self.deep_inline:
            self._deep(C, uid, day, calls)
        else:
            threading.Thread(target=self._deep, args=(C, uid, day, calls), name="autopilot-deep", daemon=True).start()

    def _deep(self, C, uid: str, day: date, calls: list[dict]) -> None:
        """Web, news, Greeks, expiry, candles and the stock's own record for each new call; saved on the call."""
        from .deep_analysis import run

        news_svc = None
        try:
            from .state import services

            news_svc = services().news
        except Exception:
            pass
        for call in calls:
            try:
                deep = run(self.s, C.md, call, day, pool=self.pool, news_svc=news_svc)
            except Exception as exc:
                log.warning("deep analysis failed for %s: %s", call.get("label"), exc)
                continue
            with session_scope() as db:
                row = db.scalars(select(AutopilotCall).where(AutopilotCall.user_id == uid, AutopilotCall.day == day,
                                                             AutopilotCall.instrument_key == call["instrument_key"])).first()
                if row is None:
                    continue
                row.deep = _jsonable(deep)
                est = deep["estimate"]
                self._event(db, uid, day, "deep", f"{call['label']}: deep analysis: win {est['win'] * 100:.0f}%, loss "
                            f"{est['loss'] * 100:.0f}%, time-out {est['time'] * 100:.0f}% ({deep['basis']}). "
                            f"{len(deep['for'])} point(s) for, {len(deep['against'])} against.", "info", call_id=row.id)

    def refresh_deep(self, uid: str, call_id: str) -> bool:
        C = self.contexts.get(uid)
        with session_scope() as db:
            c = db.get(AutopilotCall, call_id)
            if c is None or c.user_id != uid:
                return False
            call = {"symbol": c.symbol, "underlying_key": c.underlying_key, "instrument_key": c.instrument_key, "label": c.label,
                    "kind": c.kind, "direction": c.direction, "lots": c.lots, "lot_size": c.lot_size, "entry": c.entry,
                    "stop": c.stop, "target": c.target, "p_target": c.p_target, "move_to_target_pct": c.move_to_target_pct,
                    "expiry": c.expiry, "hold_days": c.hold_days, "exit_by": c.exit_by.isoformat() if c.exit_by else None,
                    "spot": c.pick_spot, "day": c.day}
            prev = c.deep or {}
        model, inp = prev.get("model") or {}, prev.get("inputs") or {}
        call.update(p_stop=model.get("loss"), p_time=model.get("time"), iv=inp.get("iv"), strike=inp.get("strike"),
                    move_to_stop_pct=inp.get("move_to_stop_pct"), spot=inp.get("spot") or call["spot"])
        day = call.pop("day")
        self._deep(C, uid, day, [call])
        return True

    def _suggest(self, C, p: dict, plan: dict, day: date, uid: str | None = None) -> list[dict]:
        """Nothing to watch: would other settings find calls today? Tries a few nearby settings and counts only calls the
        autopilot would really watch (same event, already-traded and already-held rules as the pick), so 'Use this'
        never offers a call that would be dropped again."""
        acted: set[str] = set()
        held: set[str] = set()
        if uid:
            with session_scope() as db:
                acted = {c.symbol for c in self._calls(db, uid, day) if c.status != "watching"}
                held = set(journal_state(db, uid)["open_underlyings"])
        tries = [("hold", h) for h in (1, 2, 5) if h != plan["hold_days"]]
        if plan["target_pct"] / plan["sl_pct"] > self.s.min_reward_risk + 0.05:
            tries.append(("target", round(self.s.min_reward_risk * plan["sl_pct"], 2)))
        out = []
        for what, v in tries[:4]:
            hold = v if what == "hold" else plan["hold_days"]
            target = v if what == "target" else plan["target_pct"]
            inp = {"capital": plan["capital"], "risk_pct": plan["sl_pct"], "target_r": target / plan["sl_pct"], "hold_days": hold,
                   "tolerance_pct": 0, "allow_stocks": p["allow_stocks"], "allow_stock_options": p["allow_stock_options"],
                   "allow_index_options": p["allow_index_options"],
                   "universe": [x.strip().upper() for x in str(p.get("symbols") or "").split(",") if x.strip()]}
            try:
                res = find_picks(C.md, self.s, inp, day)
            except Exception as exc:
                log.info("autopilot suggestion %s=%s failed: %s", what, v, exc)
                continue
            usable, _ = _choose(res["items"], day, hold, acted, held, [])
            if usable:
                best = usable[0]
                out.append({"change": f"Hold up to {hold} day{'s' if hold > 1 else ''}" if what == "hold"
                            else f"Target {target:g}% of capital ({self.s.min_reward_risk}x the stop loss)",
                            "hold_days": hold, "target_pct": target, "calls": len(usable),
                            "best": best["label"], "chance": best["p_target"], "expected": best["expected"]})
        return out

    # ------------------------------------------------------------------ 2-4. chart, AI review, guardrails, order
    def check_calls(self, uid: str, now: datetime, C, p: dict, plan: dict, force: bool = False) -> None:
        day = now.date()
        with session_scope() as db:
            calls = self._calls(db, uid, day, {"watching"})
            taken = len(self._calls(db, uid, day, DONE))
            if not calls:
                return
            if taken >= int(p["max_trades_per_day"]):
                for c in calls:
                    c.status, c.note = "skipped", f"Daily limit of {p['max_trades_per_day']} autopilot trade(s) reached."
                return
            last = _hhmm(self.s.autopilot_last_entry)
            if not force and (now.hour, now.minute) > last:
                for c in calls:
                    c.status, c.note = "expired", f"No new entries after {self.s.autopilot_last_entry}."
                return
            if len(self._open_autopilot(db, uid)) >= int(p["max_open"]):
                for c in calls:
                    c.note = f"Waiting: {p['max_open']} autopilot positions are already open."
                return
            ids = [c.id for c in calls]
        cache: dict[str, tuple] = {}
        for cid in ids:
            entered = False
            with session_scope() as db:
                c = db.get(AutopilotCall, cid)
                if c is None or c.status != "watching":
                    continue
                try:
                    ch = self._chart(C, c, now, cache)
                except Exception as exc:
                    c.note = f"Chart unavailable: {exc}"[:300]
                    continue
                if ch.get("ok") and ch["bar_ts"] == c.checked_bar and not force:
                    continue  # already decided on this bar
                if ch.get("ok") and c.pick_spot is None:
                    c.pick_spot = ch["price"]  # where the stock/index stood at the pick: "too late?" is judged from here
                target_level = ch["price"] * (1 + c.move_to_target_pct / 100) if ch.get("ok") and c.move_to_target_pct else None
                dec = decide(ch, c.direction, target_level)
                c.chart, c.checked_bar, c.updated_at = chart_summary(ch, dec), ch.get("bar_ts"), utcnow()
                if dec["action"] != "ENTER":
                    c.note = f"Waiting for {dec['waiting_for']}. {dec['reasons'][0]}" if dec.get("waiting_for") else dec["reasons"][0]
                    continue
                self._event(db, uid, day, "signal", f"{c.label}: {dec['reasons'][0]}", "info", call_id=c.id)
                entered = self._try_enter(db, uid, c, ch, dec, now, C, p, plan, cache)
            if entered:
                with session_scope() as db:
                    if len(self._calls(db, uid, day, DONE)) >= int(p["max_trades_per_day"]):
                        for o in self._calls(db, uid, day, {"watching"}):
                            o.status, o.note = "skipped", f"Daily limit of {p['max_trades_per_day']} autopilot trade(s) reached."
                        return

    def _chart(self, C, c: AutopilotCall, now: datetime, cache: dict) -> dict:
        key = c.underlying_key
        if key not in cache:
            daily = C.md.daily_candles(key, self.s.history_years, symbol=c.symbol)
            intra = C.md.intraday_candles(key, now - timedelta(days=7), now)
            vol, src = None, "own"
            if intra is not None and len(intra) and float(pd.to_numeric(intra["volume"], errors="coerce").fillna(0).sum()) <= 0:
                vol = self._futures_volume(C, c.symbol, now)  # an index has no volume of its own
                src = "futures" if vol is not None else "own"
            cache[key] = (daily, intra, vol, src)
        daily, intra, vol, src = cache[key]
        extra = [(c.call_wall, "call wall (OI)"), (c.put_wall, "put wall (OI)")]
        return read_chart(daily, intra, now, volume=vol, volume_source=src, extra_levels=extra)

    def _futures_volume(self, C, symbol: str, now: datetime):
        try:
            futs = sorted([x for x in (C.md.contracts([symbol]).get(symbol) or []) if x.instrument_type == "FUT"],
                          key=lambda x: x.expiry)
            if not futs:
                return None
            f = C.md.intraday_candles(futs[0].instrument_key, now - timedelta(days=7), now)
            if f is None or not len(f) or float(f["volume"].sum()) <= 0:
                return None
            f = _prep(f)
            return pd.Series(f["volume"].to_numpy(float), index=f["ts"])
        except Exception as exc:
            log.info("futures volume for %s failed: %s", symbol, exc)
            return None

    def _index_daily(self, C, cache: dict):
        if "__nifty__" not in cache:
            try:
                cons = C.md.contracts([self.s.index_symbol]).get(self.s.index_symbol) or []
                cache["__nifty__"] = C.md.daily_candles(cons[0].underlying_key, self.s.history_years, symbol=self.s.index_symbol) if cons else None
            except Exception:
                cache["__nifty__"] = None
        return cache["__nifty__"]

    def _try_enter(self, db, uid: str, c: AutopilotCall, ch: dict, dec: dict, now: datetime, C, p: dict, plan: dict,
                   cache: dict) -> bool:
        day = now.date()
        px = self._prices(C, [c.instrument_key]).get(c.instrument_key)
        if not px:
            c.note = "Chart says enter, but there is no live price for the contract right now."
            return False
        # Too late? Judge by the stock or index, not the option's premium (which swings several % in minutes and is
        # always higher after a breakout): skip only if the underlying already covered half the move the target needs.
        spot = ch.get("price")
        if c.pick_spot and spot and c.move_to_target_pct:
            moved = (spot / c.pick_spot - 1) * 100 * c.direction
            need = abs(c.move_to_target_pct)
            if moved >= RUN_UP_SHARE * need:
                c.note = (f"Chart says enter, but {c.symbol} already moved {moved:.2f}% since the pick, "
                          f"{moved / need * 100:.0f}% of the {need:.2f}% the target needed: too late to chase.")
                return False
        elif px > c.entry * (1 + RUN_UP_PCT / 100):
            c.note = (f"Chart says enter, but the price ran up {(px / c.entry - 1) * 100:.1f}% since the pick "
                      f"({c.entry:g} -> {px:g}): waiting for it to come back.")
            return False
        # re-base the stop and target on the live price and size the trade to today's max loss
        r = plan["target_pct"] / plan["sl_pct"]
        if c.kind in ("CE", "PE"):
            stop = px * (1 - self.s.option_stop_pct / 100)
        else:
            stop = px - (c.entry - c.stop)
        stop, target = round(stop, 2), round(px + r * (px - stop), 2)
        risk_lot = (px - stop) * c.lot_size
        budget_loss = plan["capital"] * plan["sl_pct"] / 100
        lots = min(int(budget_loss // risk_lot) if risk_lot > 0 else 0, int(plan["capital"] // (px * c.lot_size)))
        lots = worst_case_lots(c.kind, px, c.lot_size, lots, plan["capital"], self.s)
        if lots < 1 or stop <= 0:
            c.status, c.note = "skipped", f"At the live price {px:g} one lot no longer fits today's capital and max loss."
            return False
        max_loss, cost = round(risk_lot * lots, 0), round(px * c.lot_size * lots, 0)
        j = journal_state(db, uid)

        # 3. AI review: budget, news, type of market, chart
        from .news import news_for_symbol

        try:
            news = [{k: n.get(k) for k in ("title", "impact", "direction", "scope", "kind", "published_at", "why")}
                    for n in news_for_symbol(c.symbol, 24)]
        except Exception:
            news = []
        daily = cache.get(c.underlying_key, (None,))[0]
        ctx = {
            "budget": {"capital": plan["capital"], "max_loss_rupees": budget_loss,
                       "target_rupees": plan["capital"] * plan["target_pct"] / 100, "hold_days": plan["hold_days"],
                       "open_positions": j["open_positions"], "pnl_today": j["net_pnl_today"]},
            "call": {"symbol": c.symbol, "label": c.label, "kind": c.kind, "direction": c.direction, "entry_now": px,
                     "stop": stop, "target": target, "lots": lots, "qty": lots * c.lot_size, "cost": cost, "max_loss": max_loss,
                     "p_target": c.p_target, "expected": c.expected, "charges": c.charges, "expiry": c.expiry, "dte": c.dte},
            "chart": {"setup": dec["setup"], "reasons": dec["reasons"], "trend": ch.get("trend"), "vwap": ch.get("vwap"),
                      "supports": ch.get("supports", [])[:3], "resistances": ch.get("resistances", [])[:3],
                      "gaps": ch.get("gaps", [])[:4], "volume": ch.get("volume")},
            "market": market_picture(daily, self._index_daily(C, cache), c.symbol),
            "news": news,
            "events": _events(c.symbol, day, plan["hold_days"]),
            "deep_analysis": brief(c.deep),
        }
        rv = review(self.pool if p.get("ai_review", True) else None, ctx)
        c.review = rv
        if rv["decision"] != "TAKE":
            c.status, c.note = "skipped", "AI review said skip: " + (rv["reasons"][0] if rv["reasons"] else "no reason given")
            self._event(db, uid, day, "review", f"{c.label}: skipped by the AI review ({rv['by']}). " + " ".join(rv["reasons"][:2]),
                        "warn", call_id=c.id, alert_title=f"Autopilot skipped {c.label}", alert_key=f"ap:review:{c.id}", C=C)
            return False

        # 4. guardrails: the full risk gate on today's numbers
        rec = paper_record(db, uid, self.s)
        want_real = p["mode"] == "real"
        ok_real, why_not = real_ready(rec, C) if want_real else (False, "")
        mode = "real" if want_real and ok_real else "paper"
        verified = {"max_loss": max_loss, "reward_risk": r, "worst_case_loss": cost if c.kind in ("CE", "PE") else None,
                    "capital_used": cost, "underlying": c.symbol, "kind": c.kind, "dte": c.dte}
        broker_info = None
        if mode == "real":
            try:
                broker_info = {"live": True, "funds": C.broker.funds().to_dict()}
            except Exception as exc:
                broker_info = {"live": True, "funds": None, "error": f"could not read funds: {exc}"}
        gate = gate_check(verified, {"capital": plan["capital"], "risk_pct": plan["sl_pct"], "hold_days": plan["hold_days"]},
                          j, self.s, broker_info, now)
        if not gate["passed"]:
            bad = next(x for x in gate["rules"] if not x["ok"])
            c.status, c.note = "skipped", f"Risk gate: {bad['rule']} ({bad['detail']})."
            self._event(db, uid, day, "guard", f"{c.label}: blocked by the risk gate: {bad['rule']} ({bad['detail']}).",
                        "warn", call_id=c.id)
            return False
        if mode == "real" and cost > self.s.max_order_value:
            c.status, c.note = "skipped", f"Order value {inr(cost)} is over the cap {inr(self.s.max_order_value)} (MAX_ORDER_VALUE)."
            return False
        if want_real and mode == "paper":
            self._event(db, uid, day, "guard", f"Real mode is not ready ({why_not}): {c.label} goes to paper instead.", "warn",
                        call_id=c.id, alert_title="Autopilot: real mode not ready, trading on paper",
                        alert_key=f"ap:notready:{day}", C=C)

        why = dec["reasons"][0]
        ai = (rv["reasons"][0] if rv.get("reasons") else "")
        c.lots, c.stop, c.target, c.max_loss, c.cost = lots, stop, target, max_loss, cost
        tags = [f"strategy:{c.strategy}", "source:autopilot", f"setup:chart_{dec['setup']}"]
        if C.data_mode == "demo":
            tags.append("data:demo")
        if mode == "paper":
            t = Trade(user_id=uid, underlying=c.symbol, instrument_key=c.instrument_key, contract=c.label, strategy=c.strategy,
                      mode="paper", entry_price=px, lots=lots, lot_size=c.lot_size, stop=stop, target=target,
                      time_stop_date=add_trading_days(day, plan["hold_days"]), tags=sorted(set(tags)),
                      notes=f"Autopilot: {why} AI: {ai}"[:1000])
            db.add(t)
            db.flush()
            C.live.subscribe([c.instrument_key])
            c.status, c.mode, c.trade_id, c.note = "entered", "paper", t.id, f"Bought on paper at {px:g}."
            self._event(db, uid, day, "entry", f"PAPER: bought {lots * c.lot_size} {c.label} at {px:g}. Stop {stop:g}, target "
                        f"{target:g}, exit by {t.time_stop_date:%d %b}. Chart: {why} AI ({rv['by']}): {ai}", "good", call_id=c.id,
                        alert_title=f"Autopilot (paper) bought {c.label} at {px:g}", alert_key=f"ap:entry:{c.id}", C=C)
            return True
        return self._place_entry(db, uid, c, px, lots, stop, target, now, C, why, ai, tags)

    # ------------------------------------------------------------------ real orders
    def _leg(self, C, key: str, kind: str, side: str, qty: int, price: float) -> OrderLeg:
        from .api.orders import _exchange

        ts = C.broker.tradingsymbol(key)
        return OrderLeg(key, ts, _exchange(key, kind), side, qty, price, "DELIVERY" if kind == "EQ" else "CARRYFORWARD")

    def _place_entry(self, db, uid, c: AutopilotCall, px: float, lots: int, stop: float, target: float, now, C,
                     why: str, ai: str, tags: list[str]) -> bool:
        day = now.date()
        leg = self._leg(C, c.instrument_key, c.kind, "BUY", lots * c.lot_size, _tick(px * 1.002, True))
        res = C.broker.place_legs([leg])
        db.add(BrokerOrder(user_id=uid, broker=C.broker.name, paper=False, status="placed" if res.ok else "failed",
                           legs=[vars(leg)], order_ids=res.order_ids, message=f"autopilot entry: {res.message}"[:500],
                           raw=[str(x)[:500] for x in res.raw]))
        if not res.ok or not res.order_ids:
            c.status, c.note = "failed", f"Entry order failed: {res.message}"
            self._event(db, uid, day, "order", f"{c.label}: entry order FAILED: {res.message}", "danger", call_id=c.id,
                        alert_title=f"Autopilot order failed: {c.label}", alert_key=f"ap:orderfail:{c.id}", C=C)
            return False
        c.status, c.mode, c.order_id, c.ordered_at = "ordered", "real", res.order_ids[0], _utc(now)
        c.note = f"LIMIT buy {leg.quantity} at {leg.price:g} sent to Angel One (order {res.order_ids[0]}). Waiting for the fill."
        c.chart = {**(c.chart or {}), "pending": {"tags": tags, "why": why, "ai": ai}}
        self._event(db, uid, day, "order", f"REAL: LIMIT buy {leg.quantity} {c.label} at {leg.price:g} (order {res.order_ids[0]}). "
                    f"Chart: {why} AI: {ai}", "good", call_id=c.id,
                    alert_title=f"Autopilot sent a real order: {c.label}", alert_key=f"ap:order:{c.id}", C=C)
        return True

    @staticmethod
    def _status(o: dict) -> str:
        return str(o.get("status") or o.get("orderstatus") or "").lower()

    def sync_orders(self, uid: str, now: datetime, C) -> None:
        """Reads real entry and exit orders back from Angel One: fills, rejections, and orders left hanging."""
        with session_scope() as db:
            pending = db.scalars(select(AutopilotCall).where(AutopilotCall.user_id == uid, AutopilotCall.mode == "real",
                                                             (AutopilotCall.status == "ordered") | AutopilotCall.exit_order_id.is_not(None))).all()
            if not pending:
                return
            try:
                book = {str(o.get("orderid")): o for o in C.broker.order_book()}
            except Exception as exc:
                log.info("order book failed: %s", exc)
                return
            for c in pending:
                if c.status == "ordered":
                    self._sync_entry(db, uid, c, book.get(str(c.order_id)) or {}, now, C)
                if c.exit_order_id:
                    self._sync_exit(db, uid, c, book.get(str(c.exit_order_id)) or {}, now, C)

    def _sync_entry(self, db, uid, c: AutopilotCall, o: dict, now: datetime, C) -> None:
        st = self._status(o)
        filled = int(float(o.get("filledshares") or 0))
        avg = float(o.get("averageprice") or 0) or c.entry
        age = (now - _aware(c.ordered_at)).total_seconds() / 60 if c.ordered_at else 0
        if st in ("rejected", "cancelled") and filled <= 0:
            c.status, c.note = "failed", f"Entry order {st}: {o.get('text') or 'no reason given'}"
            self._event(db, uid, c.day, "order", f"{c.label}: entry order {st} at Angel One: {o.get('text') or ''}", "danger",
                        call_id=c.id, alert_title=f"Autopilot order {st}: {c.label}", alert_key=f"ap:rej:{c.id}", C=C)
            return
        if st != "complete" and age >= self.s.autopilot_order_minutes:
            C.broker.cancel_order(str(c.order_id))
            if filled <= 0:
                c.status, c.note = "expired", f"Entry order not filled in {self.s.autopilot_order_minutes} minutes: cancelled."
                self._event(db, uid, c.day, "order", f"{c.label}: entry not filled in {self.s.autopilot_order_minutes} min, cancelled.",
                            "warn", call_id=c.id)
                return
            st = "complete"  # keep the part that filled
        if st == "complete":
            qty = filled or c.lots * c.lot_size
            lots = max(qty // max(c.lot_size, 1), 1)
            pend = (c.chart or {}).get("pending") or {}
            t = Trade(user_id=uid, underlying=c.symbol, instrument_key=c.instrument_key, contract=c.label, strategy=c.strategy,
                      mode="real", entry_price=avg, lots=lots, lot_size=c.lot_size, stop=c.stop, target=c.target,
                      time_stop_date=add_trading_days(c.day, c.hold_days), tags=sorted(set(pend.get("tags") or ["source:autopilot"])),
                      notes=f"Autopilot order {c.order_id}. {pend.get('why', '')} AI: {pend.get('ai', '')}"[:1000])
            db.add(t)
            db.flush()
            c.status, c.trade_id, c.lots = "entered", t.id, lots
            if self.s.place_stoploss_gtt:
                leg = self._leg(C, c.instrument_key, c.kind, "BUY", qty, avg)
                gid = C.broker.create_stoploss_gtt(leg, round(c.stop, 2), _tick(c.stop * 0.99, False))
                c.gtt_id = gid
            C.live.subscribe([c.instrument_key])
            c.note = f"Filled {qty} at {avg:g}." + (" GTT stop-loss placed." if c.gtt_id else " No GTT: the autopilot watches the stop.")
            self._event(db, uid, c.day, "fill", f"REAL: {c.label} filled {qty} at {avg:g}. Stop {c.stop:g}"
                        + (f" (GTT {c.gtt_id})" if c.gtt_id else "") + f", target {c.target:g}.", "good", call_id=c.id,
                        alert_title=f"Autopilot filled: {c.label} at {avg:g}", alert_key=f"ap:fill:{c.id}", C=C)

    def _sync_exit(self, db, uid, c: AutopilotCall, o: dict, now: datetime, C) -> None:
        t = db.get(Trade, c.trade_id) if c.trade_id else None
        st = self._status(o)
        if st == "complete" and t is not None:
            avg = float(o.get("averageprice") or 0) or t.target or t.entry_price
            close_trade_row(db, t, avg, c.exit_reason or "exit", C.md)
            c.exit_order_id, c.note = None, f"Sold at {avg:g} ({c.exit_reason}). P&L after charges {inr(t.pnl)}."
            self._event(db, uid, c.day, "exit", f"REAL: {c.label} sold at {avg:g} ({c.exit_reason}). P&L after charges "
                        f"{inr(t.pnl)}.", "good" if (t.pnl or 0) > 0 else "warn", call_id=c.id,
                        alert_title=f"Autopilot exited {c.label} ({c.exit_reason})", alert_key=f"ap:exit:{c.id}", C=C)
            return
        if st in ("rejected", "cancelled"):
            c.exit_order_id, c.exit_reason = None, "manual"
            self._event(db, uid, c.day, "exit", f"{c.label}: exit order {st} ({o.get('text') or ''}). EXIT THIS POSITION "
                        "YOURSELF in the Angel One app.", "danger", call_id=c.id,
                        alert_title=f"Autopilot exit FAILED: {c.label}", alert_key=f"ap:exitfail:{c.id}:{c.exit_order_id}", C=C)
            return
        age = (now - _aware(c.exit_ordered_at)).total_seconds() / 60 if c.exit_ordered_at else 0
        if age >= EXIT_ORDER_MINUTES:  # not filled at that price: cancel, and the next pass re-prices it
            C.broker.cancel_order(str(c.exit_order_id))
            c.exit_order_id = None

    def manage_exits(self, uid: str, now: datetime, C) -> None:
        """Real autopilot trades: sell at the target or on the exit date; back up the stop if the GTT did not fire."""
        with session_scope() as db:
            trades = [t for t in self._open_autopilot(db, uid) if t.mode == "real"]
            if not trades:
                return
            prices = self._prices(C, [t.instrument_key for t in trades if t.instrument_key])
            for t in trades:
                c = db.scalars(select(AutopilotCall).where(AutopilotCall.trade_id == t.id)).first()
                if c is None or c.exit_order_id or c.exit_reason == "manual":
                    continue
                px = prices.get(t.instrument_key or "")
                if not px:
                    continue
                reason = None
                if t.target is not None and px >= t.target:
                    reason = "target"
                elif t.time_stop_date and now.date() >= t.time_stop_date:
                    reason = "time"
                elif t.stop is not None and px <= t.stop:
                    if c.stop_seen_at is None:
                        c.stop_seen_at = _utc(now)
                    elif (now - _aware(c.stop_seen_at)).total_seconds() / 60 >= STOP_GRACE_MINUTES:
                        reason = "stop"
                if reason:
                    self._exit(db, uid, t, c, px, reason, now, C)

    def _exit(self, db, uid, t: Trade, c: AutopilotCall, px: float, reason: str, now: datetime, C) -> None:
        qty = t.lots * t.lot_size
        try:
            held = sum(p.net_qty for p in C.broker.positions() if p.instrument_key == t.instrument_key)
            if c.kind == "EQ":
                held += sum(h.quantity for h in C.broker.holdings() if h.instrument_key == t.instrument_key)
        except Exception as exc:
            log.info("positions failed: %s", exc)
            return
        if held <= 0:
            close_trade_row(db, t, px, "closed at broker", C.md)
            c.note = "The position was already closed at Angel One (stop-loss GTT or a manual exit)."
            self._event(db, uid, c.day, "exit", f"{c.label}: already closed at Angel One (GTT stop or manual). Check the fill "
                        "price there; the journal uses the live price.", "warn", call_id=c.id,
                        alert_title=f"Autopilot: {c.label} closed at the broker", alert_key=f"ap:gone:{c.id}", C=C)
            return
        if c.gtt_id:
            C.broker.cancel_gtt(str(c.gtt_id), t.instrument_key)
            c.gtt_id = None
        leg = self._leg(C, t.instrument_key, c.kind, "SELL", min(qty, held), _tick(px * 0.998, False))
        res = C.broker.place_legs([leg])
        db.add(BrokerOrder(user_id=uid, trade_id=t.id, broker=C.broker.name, paper=False, status="placed" if res.ok else "failed",
                           legs=[vars(leg)], order_ids=res.order_ids, message=f"autopilot exit ({reason}): {res.message}"[:500]))
        if res.ok and res.order_ids:
            c.exit_order_id, c.exit_reason, c.exit_ordered_at = res.order_ids[0], reason, _utc(now)
            c.note = f"Selling at {leg.price:g} ({reason}), order {res.order_ids[0]}."
        else:
            self._event(db, uid, c.day, "exit", f"{c.label}: exit order FAILED ({res.message}). EXIT THIS POSITION YOURSELF.",
                        "danger", call_id=c.id, alert_title=f"Autopilot exit FAILED: {c.label}",
                        alert_key=f"ap:exitfail:{c.id}:{now:%H%M}", C=C)


def _jsonable(x):
    """Plain JSON types for the database (numpy numbers, dates)."""
    import numpy as np

    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating,)):
        return float(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, (date, datetime)):
        return x.isoformat()
    return x
