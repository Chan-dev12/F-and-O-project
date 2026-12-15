"""Order ticket: preview -> type the confirm phrase -> place.

Nothing is ever placed automatically. A preview lists the exact legs (LIMIT orders only), the
margin needed, and fresh checks (risk gate re-run on live data, funds, order value cap, entry zone,
market hours). Placing needs the preview token (valid 3 minutes) AND the confirm phrase.

Paper mode (no Angel One account connected) records a paper order and a paper journal trade, so the
whole flow can be practised safely. Live mode also needs ORDERS_ENABLED=true and must run from the
static IP registered with Angel One.
"""

from __future__ import annotations

import math
import secrets
import time
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..agents.risk_gate import check as gate_check
from ..agents.risk_gate import journal_state, market_session
from ..config import get_settings
from ..db import get_db
from ..market.base import add_trading_days, today_ist
from ..market.broker import OrderLeg, split_spread_key
from ..models import BrokerOrder, Decision, Run, Trade
from ..notify import raise_alert
from ..picks import recall
from ..state import services
from ..auth import current_user
from ..models import User
from .routes import auth

router = APIRouter()
_PREVIEWS: dict[str, dict] = {}
PREVIEW_TTL = 180


def _exchange(key: str, kind: str) -> str:
    seg = key.split("|", 1)[0].upper()
    if seg in ("NFO", "NSE_FO", "DEMO_FO") or kind in ("CE", "PE", "FUT", "SPREAD"):
        return "NFO"
    return "NSE"


def _tick(px: float, up: bool) -> float:
    """Rounds to the 0.05 tick: buys round up, sells round down (never a worse price than intended)."""
    steps = px / 0.05
    return round((math.ceil(steps - 1e-9) if up else math.floor(steps + 1e-9)) * 0.05, 2)


class PreviewIn(BaseModel):
    decision_id: str | None = None
    pick_id: str | None = Field(default=None, description="a call from 'Calls for your capital' (POST /picks)")
    lots: int | None = Field(default=None, ge=1, le=100)
    limit_price: float | None = Field(default=None, gt=0, description="single-leg orders only")


class PlaceIn(BaseModel):
    token: str
    confirm: str


def _build_legs(d: Decision, lots: int, live: dict, broker, limit_price: float | None) -> tuple[list[OrderLeg], list[str]]:
    v, notes = d.thesis or {}, []
    kind = v.get("kind") or ""
    qty = lots * (d.lot_size or 1)
    product = "DELIVERY" if kind == "EQ" else "CARRYFORWARD"
    legs: list[OrderLeg] = []
    if split_spread_key(d.instrument_key or ""):
        for leg in v.get("legs") or []:
            px = (live.get(leg["instrument_key"]) or {}).get("ltp") or leg["price"]
            buy = leg["side"] == "BUY"
            legs.append(OrderLeg(leg["instrument_key"], broker.tradingsymbol(leg["instrument_key"]) or leg["trading_symbol"],
                                 _exchange(leg["instrument_key"], "SPREAD"), leg["side"], qty, _tick(float(px), buy), product))
        notes.append("Spread legs go as two LIMIT orders, bought leg first so the sold leg gets the hedge margin benefit.")
    else:
        side = "SELL" if (d.strategy or "") == "SHORT_FUT" else "BUY"
        px = limit_price or (live.get(d.instrument_key) or {}).get("ltp") or d.entry
        ts = broker.tradingsymbol(d.instrument_key)
        legs.append(OrderLeg(d.instrument_key, ts if ts != d.instrument_key else (d.contract or ts),
                             _exchange(d.instrument_key, kind), side, qty, _tick(float(px), side == "BUY"), product))
    return legs, notes


def _from_pick(pk: dict) -> SimpleNamespace:
    """A listed call in the shape of a Decision, so the same preview, checks and order code handle it."""
    return SimpleNamespace(
        id=None, decision="PICK", run_id=None, underlying=pk["symbol"], instrument_key=pk["instrument_key"],
        contract=pk["label"], strategy=pk["strategy"], entry=pk["entry"], stop=pk["stop"], target=pk["target"],
        lots=pk["lots"], lot_size=pk["lot_size"], capital_used=pk["capital_used"], max_loss=pk["max_loss"],
        time_stop_days=pk["hold_days"], setup_id=None, tags=[f"strategy:{pk['strategy']}", "source:capital_picks"],
        thesis={"status": "PROPOSE", "kind": pk["kind"], "strategy": pk["strategy"], "p_target": pk["p_target"],
                "expected": pk["expected"], "dte": pk.get("dte"),
                "reward_risk": round(pk["reward"] / pk["max_loss"], 2) if pk.get("max_loss") else None},
    )


@router.post("/orders/preview")
def preview(body: PreviewIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    s, svc = get_settings(), services()
    C = svc.ctx(user.id)
    b = C.broker
    pick_inputs = None
    if body.pick_id:
        found = recall(user.id, body.pick_id)
        if not found:
            raise HTTPException(410, "This list is more than 30 minutes old. Refresh 'Calls for your capital' for live prices.")
        pick, pick_inputs = found
        d = _from_pick(pick)
    else:
        d = db.get(Decision, body.decision_id) if body.decision_id else None
        if not d or d.user_id != user.id or not d.instrument_key or (d.thesis or {}).get("status") != "PROPOSE":
            raise HTTPException(404, "No tradable proposal with that id")
    v = d.thesis
    lots = body.lots or d.lots or 1
    keys = [d.instrument_key] + [l["instrument_key"] for l in v.get("legs") or []]
    live = C.live.snapshot(keys)
    legs, notes = _build_legs(d, lots, live, b, body.limit_price)
    checks = []

    def chk(name, ok, detail, blocking=True):
        checks.append({"check": name, "ok": bool(ok), "detail": detail, "blocking": blocking})

    if b.live:
        chk("Real orders switched on", C.orders_enabled, "Real orders are on for your account" if C.orders_enabled
            else "Real orders need ORDERS_ENABLED=true on the server AND 'Allow real orders' in My settings")
        chk("Static IP", True, "Angel One only accepts API orders from the static IP registered in your SmartAPI app", False)
    else:
        chk("Paper mode", True, "No Angel One account connected: this records a paper order only", False)
    if d.decision == "PICK":
        chk("Picked by the odds", True, f"From 'Calls for your capital': {round((v.get('p_target') or 0) * 100)}% chance of the "
            f"target first, average result after charges Rs {v.get('expected') or 0:,.0f}. The agents did not debate it.", blocking=False)
    else:
        chk("Judge's verdict", d.decision == "TAKE", f"The Judge said {d.decision}" +
            ("" if d.decision == "TAKE" else ": re-run the debate instead of forcing it"), blocking=d.decision != "WAIT")
    per_lot_capital = (d.capital_used or 0) / max(d.lots or 1, 1)
    value = per_lot_capital * lots
    chk("Order value cap", value <= s.max_order_value, f"Rs {value:,.0f} vs cap Rs {s.max_order_value:,.0f} (MAX_ORDER_VALUE)")
    try:
        margin, est = b.margin_for(legs)
        if v.get("credit"):
            margin = max(margin, (v.get("width") or 0) * lots * (d.lot_size or 1))
        f = b.funds()
        chk("Margin available", margin <= f.available_cash,
            f"needs Rs {margin:,.0f}{' (estimate)' if est else ''}, available Rs {f.available_cash:,.0f}", blocking=b.live)
    except Exception as exc:
        margin = None
        chk("Margin available", False, f"could not check: {exc}", blocking=b.live)
    run = db.get(Run, d.run_id) if d.run_id else None
    inputs = dict(pick_inputs or (run.inputs if run else None) or {"capital": per_lot_capital * 10, "risk_pct": 2, "hold_days": 3})
    v_now = {**v, "lots": lots, "max_loss": (d.max_loss or 0) / max(d.lots or 1, 1) * lots, "capital_used": value,
             "worst_case_loss": (v.get("worst_case_loss") or 0) / max(d.lots or 1, 1) * lots or None,
             "underlying": d.underlying}
    gate = gate_check(v_now, inputs, journal_state(db, user.id), s, {"live": True, "funds": b.funds().to_dict()} if b.live else None)
    for r in gate["rules"]:
        chk(f"Risk gate: {r['rule']}", r["ok"], r["detail"])
    px = (live.get(d.instrument_key) or {}).get("ltp")
    lo, hi = (v.get("thesis") or {}).get("entry_zone_low"), (v.get("thesis") or {}).get("entry_zone_high")
    if px is not None and lo and hi:
        chk("Live price in the entry zone", lo <= px <= hi, f"live {px:.2f}, zone {lo:.2f}-{hi:.2f}", blocking=False)
    sess = market_session()
    if C.data_mode != "demo":
        chk("Market open", sess["open"], "NSE is open" if sess["open"] else "Market closed: the order would be rejected",
            blocking=b.live)
    gtt = None
    if s.place_stoploss_gtt and len(legs) == 1 and d.stop:
        sell_stop = legs[0].side == "BUY"
        gtt = {"trigger": round(d.stop, 2), "limit": _tick(d.stop * (0.99 if sell_stop else 1.01), not sell_stop),
               "side": "SELL" if sell_stop else "BUY"}
    elif len(legs) > 1:
        notes.append("No GTT for spreads: the trade manager watches the spread price and alerts you at the stop.")
    token = secrets.token_urlsafe(16)
    now = time.monotonic()
    for k in [k for k, p in _PREVIEWS.items() if now - p["at"] > PREVIEW_TTL]:
        _PREVIEWS.pop(k, None)
    blocking = any(not c["ok"] and c["blocking"] for c in checks)
    _PREVIEWS[token] = {"at": now, "user_id": user.id, "decision_id": d.id, "pick": vars(d) if d.decision == "PICK" else None, "legs": legs, "gtt": gtt, "lots": lots, "blocking": blocking,
                        "entry": px if px is not None else d.entry}
    return {"token": token, "expires_in": PREVIEW_TTL, "broker": b.name, "live": b.live, "decision": d.decision,
            "contract": d.contract, "strategy": d.strategy, "lots": lots, "lot_size": d.lot_size,
            "legs": [vars(l) for l in legs], "margin": margin, "value": round(value, 0), "stop": d.stop, "target": d.target,
            "gtt": gtt, "checks": checks, "blocking": blocking, "notes": notes, "confirm_phrase": s.order_confirm_phrase}


@router.post("/orders/place")
def place(body: PlaceIn, db: Session = Depends(get_db), user: User = Depends(current_user)):
    s, svc = get_settings(), services()
    C = svc.ctx(user.id)
    b = C.broker
    p = _PREVIEWS.pop(body.token, None)
    if p and p.get("user_id") != user.id:
        p = None  # a preview belongs to the person who opened it
    if not p or time.monotonic() - p["at"] > PREVIEW_TTL:
        raise HTTPException(410, "This preview expired. Open the order ticket again for fresh prices and checks.")
    if body.confirm.strip().upper() != s.order_confirm_phrase.strip().upper():
        _PREVIEWS[body.token] = p  # let them retype
        raise HTTPException(400, f'Type "{s.order_confirm_phrase}" exactly to confirm.')
    if p["blocking"]:
        raise HTTPException(409, "A blocking check failed in the preview. Fix it and preview again.")
    if b.live and not C.orders_enabled:
        raise HTTPException(403, "Real orders are switched off for your account.")
    d = db.get(Decision, p["decision_id"]) if p["decision_id"] else (SimpleNamespace(**p["pick"]) if p.get("pick") else None)
    legs: list[OrderLeg] = p["legs"]
    res = b.place_legs(legs)
    if res.ok and p["gtt"]:
        gid = b.create_stoploss_gtt(legs[0], p["gtt"]["trigger"], p["gtt"]["limit"])
        if gid:
            res.gtt_ids.append(gid)
        else:
            res.message += " GTT stop-loss could not be created: watch the stop yourself (alerts stay on)."
    trade = None
    if res.ok and d:
        entry = p["entry"] if len(legs) > 1 else legs[0].price
        trade = Trade(user_id=user.id, decision_id=p["decision_id"], underlying=d.underlying, instrument_key=d.instrument_key, contract=d.contract or "",
                      strategy=d.strategy or "", setup_id=d.setup_id, mode="real" if b.live else "paper",
                      entry_price=float(entry or d.entry or 0), lots=p["lots"], lot_size=d.lot_size or 1, stop=d.stop,
                      target=d.target, time_stop_date=add_trading_days(today_ist(), d.time_stop_days or 3),
                      tags=sorted(set((d.tags or []) + ([f"override:judge_{d.decision.lower()}"] if d.decision in ("WAIT", "SKIP") else []))),
                      overrode_verdict=d.decision if d.decision in ("WAIT", "SKIP") else None,
                      notes=f"Order ids: {', '.join(res.order_ids)}")
        db.add(trade)
        db.flush()
        C.live.subscribe([d.instrument_key])
    row = BrokerOrder(user_id=user.id, decision_id=p["decision_id"], trade_id=trade.id if trade else None, broker=b.name, paper=not b.live,
                      status="placed" if res.ok else "failed", legs=[vars(l) for l in legs], order_ids=res.order_ids,
                      gtt_ids=res.gtt_ids, message=res.message, raw=[str(x)[:500] for x in res.raw])
    db.add(row)
    db.flush()
    raise_alert(db, svc.telegram, f"order:{row.id}", "order",
                f"{'Order placed' if res.ok else 'Order FAILED'}: {d.contract if d else ''}", res.message,
                "good" if res.ok else "danger", trade_id=trade.id if trade else None, decision_id=p["decision_id"],
                user_id=user.id, chat_id=C.telegram_chat_id)
    db.commit()
    return {"ok": res.ok, "message": res.message, "order_ids": res.order_ids, "gtt_ids": res.gtt_ids,
            "paper": not b.live, "trade_id": trade.id if trade else None, "order_row": row.id}
