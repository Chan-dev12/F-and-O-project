"""Account, alerts and the trade manager.

/account shows your Angel One funds, positions and holdings (or the paper account), live P&L,
portfolio Greeks, portfolio heat (total open risk) and whether the daily loss lock is on.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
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
from .routes import auth

router = APIRouter()


def _capital_reference(db: Session, funds: dict | None, live: bool) -> float:
    if live and funds and (funds.get("net") or funds.get("available_cash")):
        return float(funds.get("net") or funds.get("available_cash"))
    last = db.scalars(select(Run).order_by(Run.created_at.desc()).limit(1)).first()
    if last and (last.inputs or {}).get("capital"):
        return float(last.inputs["capital"])
    return float((funds or {}).get("net") or 100000)


@router.get("/account", dependencies=auth)
def account(db: Session = Depends(get_db)):
    s, svc = get_settings(), services()
    b = svc.broker
    out = {"broker": b.name, "live": b.live, "orders_enabled": s.orders_enabled, "confirm_phrase": s.order_confirm_phrase,
           "telegram": svc.telegram.configured if svc.telegram else False,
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

    trades = db.scalars(select(Trade).where(Trade.status == "open")).all()
    decisions = {d.id: d for d in db.scalars(select(Decision).where(Decision.id.in_([t.decision_id for t in trades if t.decision_id]))).all()}
    keys = [t.instrument_key for t in trades if t.instrument_key]
    snap = svc.live.snapshot(keys) if keys else {}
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

    js = journal_state(db)
    capital = _capital_reference(db, funds, b.live)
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
        legs = legs_from_broker(positions) if (b.live and positions) else legs_from_journal(trades, decisions, svc.md)
        out["greeks"] = compute_greeks(legs, svc.md, svc.live, s, today_ist())
    except Exception as exc:
        out["greeks"] = None
        out["errors"].append(f"Greeks unavailable: {exc}")
    return out


@router.get("/account/orders", dependencies=auth)
def orders(db: Session = Depends(get_db)):
    svc = services()
    rows = db.scalars(select(BrokerOrder).order_by(BrokerOrder.created_at.desc()).limit(50)).all()
    out = {"app_orders": [{"id": o.id, "created_at": o.created_at.isoformat(), "decision_id": o.decision_id,
                           "trade_id": o.trade_id, "broker": o.broker, "paper": o.paper, "status": o.status,
                           "legs": o.legs, "order_ids": o.order_ids, "gtt_ids": o.gtt_ids, "message": o.message} for o in rows],
           "broker_book": [], "error": None}
    if svc.broker.live:
        try:
            out["broker_book"] = svc.broker.order_book()[:50]
        except Exception as exc:
            out["error"] = str(exc)
    return out


# ------------------------------------------------------------------ alerts
def _alert_dict(a: Alert) -> dict:
    return {"id": a.id, "created_at": a.created_at.isoformat(), "kind": a.kind, "level": a.level, "title": a.title,
            "message": a.message, "trade_id": a.trade_id, "decision_id": a.decision_id, "telegram": a.telegram, "read": a.read}


@router.get("/alerts", dependencies=auth)
def list_alerts(limit: int = 50, db: Session = Depends(get_db)):
    rows = db.scalars(select(Alert).order_by(Alert.created_at.desc()).limit(min(limit, 200))).all()
    unread = len(db.scalars(select(Alert.id).where(Alert.read.is_(False))).all())
    return {"items": [_alert_dict(a) for a in rows], "unread": unread}


@router.post("/alerts/read", dependencies=auth)
def read_alerts(db: Session = Depends(get_db)):
    db.execute(update(Alert).where(Alert.read.is_(False)).values(read=True))
    db.commit()
    return {"ok": True}


@router.post("/alerts/test", dependencies=auth)
def test_telegram():
    ok, msg = services().telegram.send("✅ Test from your F&O Debate Desk. Alerts will arrive here.")
    return {"ok": ok, "message": msg}


@router.post("/manager/tick", dependencies=auth)
def manager_tick():
    """Runs the trade manager once now (it also runs on its own every few seconds)."""
    return {"alerts": services().manager.tick()}
