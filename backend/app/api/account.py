"""Account, alerts and the trade manager.

/account shows your Angel One funds, positions and holdings (or the paper account), live P&L,
portfolio Greeks, portfolio heat (total open risk) and whether the daily loss lock is on.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..agents.risk_gate import journal_state, market_session, trade_open_risk
from ..config import get_settings
from ..db import get_db
from ..engine.portfolio import compute_greeks, legs_from_broker, legs_from_journal
from ..market.base import today_ist
from ..market.broker import strategy_sign
from ..models import Alert, BrokerOrder, Decision, Run, Trade
from ..state import services
from ..auth import current_user
from ..models import User
from .routes import auth

router = APIRouter()


def _capital_reference(db: Session, funds: dict | None, live: bool, user_id: str) -> float:
    if live and funds and (funds.get("net") or funds.get("available_cash")):
        return float(funds.get("net") or funds.get("available_cash"))
    last = db.scalars(select(Run).where(Run.user_id == user_id).order_by(Run.created_at.desc()).limit(1)).first()
    if last and (last.inputs or {}).get("capital"):
        return float(last.inputs["capital"])
    return float((funds or {}).get("net") or 100000)


@router.get("/account")
def account(db: Session = Depends(get_db), user: User = Depends(current_user)):
    s, svc = get_settings(), services()
    C = svc.ctx(user.id)
    b = C.broker
    out = {"broker": b.name, "live": b.live, "orders_enabled": C.orders_enabled, "confirm_phrase": s.order_confirm_phrase,
           "telegram": bool(svc.telegram and svc.telegram.configured and C.telegram_chat_id),
           "manager_last_tick": svc.manager.last_tick if svc.manager else None, "session": market_session(),
           "errors": [], "positions": [], "holdings": []}
    funds = None
    try:
        funds = b.funds().to_dict()
    except Exception as exc:
        out["errors"].append(f"Funds unavailable: {exc}")
    positions = []
    if b.live:
        try:
            positions = b.positions()
            out["positions"] = [p.to_dict() for p in positions]
        except Exception as exc:
            out["errors"].append(f"Positions unavailable: {exc}")
        try:
            out["holdings"] = [h.to_dict() for h in b.holdings()]
        except Exception as exc:
            out["errors"].append(f"Holdings unavailable: {exc}")
    out["funds"] = funds

    trades = db.scalars(select(Trade).where(Trade.status == "open", Trade.user_id == user.id)).all()
    decisions = {d.id: d for d in db.scalars(select(Decision).where(Decision.id.in_([t.decision_id for t in trades if t.decision_id]))).all()}
    keys = [t.instrument_key for t in trades if t.instrument_key]
    snap = C.live.snapshot(keys) if keys else {}
    open_rows, unreal = [], 0.0
    for t in trades:
        px = (snap.get(t.instrument_key or "") or {}).get("ltp")
        qty = t.lots * t.lot_size
        pnl = strategy_sign(t.strategy) * (px - t.entry_price) * qty if px is not None else None
        unreal += pnl or 0.0
        open_rows.append({"id": t.id, "contract": t.contract, "underlying": t.underlying, "strategy": t.strategy,
                          "mode": t.mode, "entry": t.entry_price, "ltp": px, "stop": t.stop, "target": t.target,
                          "qty": qty, "pnl": round(pnl, 0) if pnl is not None else None,
                          "risk": round(trade_open_risk(t), 0),
                          "time_stop_date": t.time_stop_date.isoformat() if t.time_stop_date else None})
    out["open_trades"] = open_rows

    js = journal_state(db, user.id)
    capital = _capital_reference(db, funds, b.live, user.id)
    heat_cap = capital * s.max_portfolio_heat_pct / 100
    out["heat"] = {"open_risk": js["open_risk"], "limit": round(heat_cap, 0), "capital": round(capital, 0),
                   "pct_of_capital": round(js["open_risk"] / capital * 100, 2) if capital else None,
                   "used_pct": round(js["open_risk"] / heat_cap * 100, 1) if heat_cap else None}
    if b.live and funds:
        day_pnl, source = (funds.get("m2m_realized") or 0) + (funds.get("m2m_unrealized") or 0), "Angel One"
    else:
        day_pnl, source = js["net_pnl_today"] + unreal, "journal"
    day_limit = capital * s.daily_loss_limit_pct / 100
    out["day"] = {"pnl": round(day_pnl, 0), "source": source, "limit": round(day_limit, 0), "locked": -day_pnl >= day_limit,
                  "losing_streak": js["consecutive_losses_today"]}
    try:
        legs = legs_from_broker(positions) if (b.live and positions) else legs_from_journal(trades, decisions, C.md)
        out["greeks"] = compute_greeks(legs, C.md, C.live, s, today_ist())
    except Exception as exc:
        out["greeks"] = None
        out["errors"].append(f"Greeks unavailable: {exc}")
    return out


@router.get("/account/orders")
def orders(db: Session = Depends(get_db), user: User = Depends(current_user)):
    C = services().ctx(user.id)
    rows = db.scalars(select(BrokerOrder).where(BrokerOrder.user_id == user.id).order_by(BrokerOrder.created_at.desc()).limit(50)).all()
    out = {"app_orders": [{"id": o.id, "created_at": o.created_at.isoformat(), "decision_id": o.decision_id,
                           "trade_id": o.trade_id, "broker": o.broker, "paper": o.paper, "status": o.status,
                           "legs": o.legs, "order_ids": o.order_ids, "gtt_ids": o.gtt_ids, "message": o.message} for o in rows],
           "broker_book": [], "error": None}
    if C.broker.live:
        try:
            out["broker_book"] = C.broker.order_book()[:50]
        except Exception as exc:
            out["error"] = str(exc)
    return out


# ------------------------------------------------------------------ alerts
def _alert_dict(a: Alert) -> dict:
    return {"id": a.id, "created_at": a.created_at.isoformat(), "kind": a.kind, "level": a.level, "title": a.title,
            "message": a.message, "trade_id": a.trade_id, "decision_id": a.decision_id, "telegram": a.telegram, "read": a.read}


@router.get("/alerts")
def list_alerts(limit: int = 50, db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.scalars(select(Alert).where(Alert.user_id == user.id).order_by(Alert.created_at.desc()).limit(min(limit, 200))).all()
    unread = len(db.scalars(select(Alert.id).where(Alert.read.is_(False), Alert.user_id == user.id)).all())
    return {"items": [_alert_dict(a) for a in rows], "unread": unread}


@router.post("/alerts/read")
def read_alerts(db: Session = Depends(get_db), user: User = Depends(current_user)):
    db.execute(update(Alert).where(Alert.read.is_(False), Alert.user_id == user.id).values(read=True))
    db.commit()
    return {"ok": True}


@router.post("/alerts/test")
def test_telegram(user: User = Depends(current_user)):
    svc = services()
    if not svc.telegram.configured:
        return {"ok": False, "message": "The server has no TELEGRAM_BOT_TOKEN. Add it in Render → Environment, then redeploy."}
    chat = svc.ctx(user.id).telegram_chat_id
    if not chat:
        return {"ok": False, "message": "No chat linked yet: press 'Connect Telegram' first."}
    ok, msg = svc.telegram.send("✅ Test from your F&O Debate Desk. Alerts and debate results will arrive here.", chat)
    return {"ok": ok, "message": msg}


@router.get("/telegram/status")
def telegram_status(user: User = Depends(current_user)):
    svc = services()
    out = {"server_token": svc.telegram.configured, "linked": bool(svc.ctx(user.id).telegram_chat_id), "bot": None, "problem": None}
    if svc.telegram.configured:
        try:
            out["bot"] = svc.telegram.bot().get("username")
        except Exception as exc:
            out["problem"] = str(exc)
    else:
        out["problem"] = "The server has no TELEGRAM_BOT_TOKEN. Add it in Render → Environment, then redeploy."
    return out


@router.post("/telegram/link")
def telegram_link(user: User = Depends(current_user)):
    svc = services()
    if not svc.telegram.configured:
        raise HTTPException(400, "The server has no TELEGRAM_BOT_TOKEN. Add it in Render → Environment, then redeploy.")
    try:
        return svc.telegram.start_link(user.id)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@router.post("/telegram/link/{code}")
def telegram_link_check(code: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    svc = services()
    try:
        chat = svc.telegram.find_chat(code)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    if not chat:
        return {"linked": False, "message": "Not yet: open the link, press Start in Telegram, then check again."}
    u = db.get(User, user.id)
    u.telegram_chat_id = chat
    db.commit()
    svc.contexts.invalidate(user.id)
    ok, msg = svc.telegram.send("✅ Connected. Debate results and alerts from your F&O Debate Desk will arrive here.", chat)
    return {"linked": True, "chat_id": chat, "test_sent": ok, "message": msg}


@router.post("/manager/tick")
def manager_tick(user: User = Depends(current_user)):
    """Runs the trade manager once now for you (it also runs on its own every few seconds)."""
    return {"alerts": services().manager.tick(user.id)}


@router.get("/momentum/status")
def momentum_status(user: User = Depends(current_user)):
    sc = getattr(services(), "scanner", None)
    return sc.status() if sc else {"enabled": False}


@router.post("/momentum/scan")
def momentum_scan(user: User = Depends(current_user)):
    """Run one scan now (admins). Works outside market hours too, which is handy for checking the setup."""
    if not user.is_admin:
        raise HTTPException(403, "Only an admin can run the scanner by hand.")
    sc = getattr(services(), "scanner", None)
    if not sc:
        raise HTTPException(400, "The scanner is not running on this server.")
    return {"alerts": sc.tick(), "status": sc.status()}


class AutoWatchIn(BaseModel):
    on: bool | None = None
    capital: float | None = Field(None, gt=0)
    risk_pct: float | None = Field(None, gt=0, le=20)
    target_r: float | None = Field(None, gt=0.2, le=10)
    hold_days: int | None = Field(None, ge=1, le=30)
    max_ideas: int | None = Field(None, ge=1, le=10)
    min_chance: float | None = Field(None, ge=0, le=0.95)
    symbols: str | None = None
    index_options: bool | None = None
    stock_options: bool | None = None


@router.get("/autowatch")
def autowatch_get(db: Session = Depends(get_db), user: User = Depends(current_user)):
    from ..autowatch import ideas_for, prefs

    u = db.get(User, user.id)
    aw = getattr(services(), "autowatch", None)
    return {"settings": prefs(u), "ideas": ideas_for(user.id), "running": bool(aw and aw._thread and aw._thread.is_alive()),
            "plan_times": ["09:25", "11:30", "13:30"]}


@router.put("/autowatch")
def autowatch_put(body: AutoWatchIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    from ..autowatch import prefs

    u = db.get(User, user.id)
    cur = prefs(u)
    cur.update({k: v for k, v in body.model_dump().items() if v is not None})
    if cur.get("symbols"):
        cur["symbols"] = ",".join(x.strip().upper() for x in str(cur["symbols"]).split(",") if x.strip())
    u.auto_watch = cur
    db.commit()
    return {"settings": cur}


@router.post("/autowatch/plan")
def autowatch_plan(user: User = Depends(current_user)):
    """Pick the watch list now (also outside market hours, using last prices)."""
    from ..autowatch import ideas_for
    from ..market.base import market_open

    aw = getattr(services(), "autowatch", None)
    if aw is None:
        raise HTTPException(400, "Auto watch is not running on this server.")
    note = "" if market_open() else "Market is closed: these use last prices. The list is picked again at 9:25."
    aw.plan(user.id, force_note=note)
    return {"ideas": ideas_for(user.id)}
