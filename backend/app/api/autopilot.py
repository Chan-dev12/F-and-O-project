"""Autopilot API: today's numbers, settings, pause, and everything it did today."""

from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import current_user
from ..autopilot import PLAN_SLOTS, inr, is_autopilot, paper_record, prefs, real_ready
from ..config import get_settings
from ..db import get_db
from ..market.base import IST, market_open, now_ist, today_ist
from ..models import AutopilotCall, AutopilotDay, AutopilotEvent, Trade, User, utcnow
from ..state import services

router = APIRouter()


class TodayIn(BaseModel):
    capital: float = Field(gt=0, le=1e9)
    sl_pct: float = Field(gt=0, le=10, description="stop loss: the most you can lose on one trade, % of capital")
    target_pct: float = Field(gt=0, le=100, description="target: the profit you aim for on one trade, % of capital")
    hold_days: int = Field(default=3, ge=1, le=10)


class SettingsIn(BaseModel):
    on: bool | None = None
    mode: str | None = Field(default=None, pattern="^(paper|real)$")
    max_trades_per_day: int | None = Field(default=None, ge=1, le=5)
    max_open: int | None = Field(default=None, ge=1, le=5)
    symbols: str | None = Field(default=None, max_length=600)
    allow_stocks: bool | None = None
    allow_stock_options: bool | None = None
    allow_index_options: bool | None = None
    ai_review: bool | None = None


class PauseIn(BaseModel):
    paused: bool


def _call(c: AutopilotCall) -> dict:
    return {"id": c.id, "symbol": c.symbol, "label": c.label, "kind": c.kind, "strategy": c.strategy, "direction": c.direction,
            "lots": c.lots, "lot_size": c.lot_size, "qty": c.lots * c.lot_size, "entry": c.entry, "stop": c.stop, "target": c.target,
            "p_target": c.p_target, "expected": c.expected, "charges": c.charges, "max_loss": c.max_loss, "cost": c.cost,
            "expiry": c.expiry, "exit_by": c.exit_by.isoformat() if c.exit_by else None, "status": c.status, "note": c.note,
            "chart": c.chart or {}, "review": c.review or {}, "deep": c.deep, "mode": c.mode, "trade_id": c.trade_id, "order_id": c.order_id,
            "updated_at": (c.updated_at or c.created_at).astimezone(IST).isoformat(timespec="seconds") if (c.updated_at or c.created_at) else None}


def _day(d: AutopilotDay | None) -> dict | None:
    if d is None:
        return None
    return {"date": d.day.isoformat(), "capital": d.capital, "sl_pct": d.sl_pct, "target_pct": d.target_pct, "hold_days": d.hold_days,
            "max_loss": round(d.capital * d.sl_pct / 100, 0), "target_rupees": round(d.capital * d.target_pct / 100, 0),
            "target_r": round(d.target_pct / d.sl_pct, 2), "planned_slots": d.planned_slots or [], "plan_info": d.plan_info}


def _state(db: Session, user: User) -> dict:
    s, svc = get_settings(), services()
    C = svc.ctx(user.id)
    u = db.get(User, user.id)
    p = prefs(u)
    today = today_ist()
    d = db.scalars(select(AutopilotDay).where(AutopilotDay.user_id == user.id, AutopilotDay.day == today)).first()
    last = db.scalars(select(AutopilotDay).where(AutopilotDay.user_id == user.id).order_by(AutopilotDay.day.desc())).first()
    calls = db.scalars(select(AutopilotCall).where(AutopilotCall.user_id == user.id, AutopilotCall.day == today)
                       .order_by(AutopilotCall.p_target.desc())).all()
    events = db.scalars(select(AutopilotEvent).where(AutopilotEvent.user_id == user.id).order_by(AutopilotEvent.id.desc()).limit(40)).all()
    rec = paper_record(db, user.id, s)
    ok, why = real_ready(rec, C)
    open_trades = [t for t in db.scalars(select(Trade).where(Trade.user_id == user.id, Trade.status == "open")).all() if is_autopilot(t)]
    ap = svc.autopilot
    return {
        "settings": p, "today": _day(d), "last_plan": _day(last), "calls": [_call(c) for c in calls],
        "events": [{"at": e.at.astimezone(IST).isoformat(timespec="seconds") if e.at.tzinfo else e.at.isoformat(timespec="seconds"),
                    "kind": e.kind, "level": e.level, "message": e.message, "call_id": e.call_id} for e in events],
        "record": rec, "real": {"ready": ok, "reason": why, "broker_live": bool(C.broker and C.broker.live),
                                "orders_enabled": bool(C.orders_enabled)},
        "open_trades": [{"id": t.id, "contract": t.contract, "mode": t.mode, "entry": t.entry_price, "stop": t.stop,
                         "target": t.target, "qty": t.lots * t.lot_size, "exit_by": t.time_stop_date.isoformat() if t.time_stop_date else None}
                        for t in open_trades],
        "running": bool(ap and ap.running), "last_tick": ap.last_tick if ap else None,
        "started_at": ap.started_at if ap else None, "last_error": ap.last_error if ap else None,
        "market": {"open": market_open(), "data_mode": C.data_mode},
        "rules": {"min_reward_risk": s.min_reward_risk, "last_entry": s.autopilot_last_entry, "plan_slots": list(PLAN_SLOTS), "scan_minutes": s.autopilot_scan_minutes,
                  "option_stop_pct": s.option_stop_pct, "stock_stop_atr": s.futures_stop_atr, "unlock_trades": s.autopilot_unlock_trades,
                  "order_minutes": s.autopilot_order_minutes},
    }


def _kick(user_id: str, force: bool) -> None:
    ap = services().autopilot
    if ap is None:
        return
    threading.Thread(target=lambda: ap.run_user(user_id, now_ist(), force=force), name="autopilot-now", daemon=True).start()


@router.get("/autopilot")
def get_state(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return _state(db, user)


@router.post("/autopilot/today")
def set_today(body: TodayIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Today's capital, stop loss % and target % (both % of capital). Without this the autopilot skips the day."""
    s = get_settings()
    if body.target_pct < s.min_reward_risk * body.sl_pct - 1e-9:
        raise HTTPException(422, f"Target must be at least {s.min_reward_risk}x the stop loss (house rule): with a "
                                 f"{body.sl_pct:g}% stop loss, aim for {s.min_reward_risk * body.sl_pct:g}% or more.")
    today = today_ist()
    d = db.scalars(select(AutopilotDay).where(AutopilotDay.user_id == user.id, AutopilotDay.day == today)).first()
    changed = d is not None
    if d is None:
        d = AutopilotDay(user_id=user.id, day=today, capital=body.capital, sl_pct=body.sl_pct, target_pct=body.target_pct,
                         hold_days=body.hold_days)
        db.add(d)
    else:
        d.capital, d.sl_pct, d.target_pct, d.hold_days, d.updated_at = body.capital, body.sl_pct, body.target_pct, body.hold_days, utcnow()
        d.planned_slots, d.plan_info = [], None  # new numbers: pick again
        for c in db.scalars(select(AutopilotCall).where(AutopilotCall.user_id == user.id, AutopilotCall.day == today,
                                                        AutopilotCall.status == "watching")).all():
            db.delete(c)
    u = db.get(User, user.id)
    u.autopilot = {**prefs(u), "on": True}
    db.add(AutopilotEvent(user_id=user.id, day=today, kind="setup", level="info",
                          message=f"{'Updated' if changed else 'Set'} today's numbers: capital {inr(body.capital)}, stop loss "
                                  f"{body.sl_pct:g}% ({inr(body.capital * body.sl_pct / 100)}), target {body.target_pct:g}% "
                                  f"({inr(body.capital * body.target_pct / 100)}), hold up to {body.hold_days} day(s)."))
    db.commit()
    C = services().ctx(user.id)
    if market_open() or C.data_mode == "demo":
        _kick(user.id, force=C.data_mode == "demo")
    return _state(db, user)


@router.delete("/autopilot/today")
def clear_today(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """No trading today: removes today's numbers and the calls still being watched."""
    today = today_ist()
    for d in db.scalars(select(AutopilotDay).where(AutopilotDay.user_id == user.id, AutopilotDay.day == today)).all():
        db.delete(d)
    for c in db.scalars(select(AutopilotCall).where(AutopilotCall.user_id == user.id, AutopilotCall.day == today,
                                                    AutopilotCall.status == "watching")).all():
        c.status, c.note = "skipped", "You cleared today's numbers."
    db.add(AutopilotEvent(user_id=user.id, day=today, kind="setup", level="warn", message="Today's numbers cleared: no new trades today."))
    db.commit()
    return _state(db, user)


@router.put("/autopilot/settings")
def put_settings(body: SettingsIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    s = get_settings()
    u = db.get(User, user.id)
    cur = prefs(u)
    new = {k: v for k, v in body.model_dump().items() if v is not None}
    if new.get("mode") == "real" and cur.get("mode") != "real":
        ok, why = real_ready(paper_record(db, user.id, s), services().ctx(user.id))
        if not ok:
            raise HTTPException(409, f"Real orders are not available yet: {why}.")
    if "symbols" in new:
        new["symbols"] = ",".join(x.strip().upper() for x in new["symbols"].replace("\n", ",").split(",") if x.strip())
    cur.update(new)
    if not (cur["allow_stocks"] or cur["allow_stock_options"] or cur["allow_index_options"]):
        raise HTTPException(422, "Tick at least one of cash stocks, stock options or index options.")
    u.autopilot = cur
    if "mode" in new or "on" in new:
        db.add(AutopilotEvent(user_id=user.id, day=today_ist(), kind="setup", level="warn" if cur["mode"] == "real" else "info",
                              message=f"Autopilot {'on' if cur['on'] else 'off'}, {cur['mode'].upper()} mode."))
    db.commit()
    return _state(db, user)


@router.post("/autopilot/pause")
def pause(body: PauseIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Kill switch: no new entries while paused. Open trades keep their stops, targets and exits."""
    u = db.get(User, user.id)
    u.autopilot = {**prefs(u), "paused": body.paused}
    db.add(AutopilotEvent(user_id=user.id, day=today_ist(), kind="pause", level="warn" if body.paused else "info",
                          message="Paused: no new entries. Open trades keep their stops and exits." if body.paused else "Resumed."))
    db.commit()
    return _state(db, user)


@router.post("/autopilot/run")
def run_now(db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Run a pass now instead of waiting for the next minute (demo data: also outside market hours)."""
    C = services().ctx(user.id)
    demo = C.data_mode == "demo"
    if not demo and not market_open():
        raise HTTPException(409, "The market is closed: the autopilot runs between 9:30 and the last entry time.")
    ap = services().autopilot
    if ap is None:
        raise HTTPException(400, "The autopilot is not running on this server.")
    ap.run_user(user.id, now_ist(), force=demo)
    return _state(db, user)


@router.post("/autopilot/calls/{call_id}/deep")
def refresh_deep(call_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    """Run the deep analysis again for one call (fresh news, web search, Greeks and candles). Takes 10-30 seconds."""
    ap = services().autopilot
    if ap is None:
        raise HTTPException(400, "The autopilot is not running on this server.")
    if not ap.refresh_deep(user.id, call_id):
        raise HTTPException(404, "No such call.")
    db.expire_all()
    return _state(db, user)
