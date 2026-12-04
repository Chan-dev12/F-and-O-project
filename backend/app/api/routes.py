"""HTTP API. Every route except /health needs the X-App-Key header (when APP_API_KEY is set)."""

from __future__ import annotations

import asyncio
import json
import secrets
from datetime import date, datetime, timedelta

from anyio import to_thread
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal, get_db
from ..engine.setups import SETUP_INFO, TEST_INFO
from ..learning import lessons as lessons_mod
from ..learning import outcomes
from ..learning import report as report_mod
from ..learning.journal import close_trade_row
from ..learning.tags import trade_tags
from ..market.base import IST, add_trading_days, now_ist, today_ist
from ..models import BudgetChange, CalendarEvent, Decision, Lesson, Run, RunEvent, Trade, WeeklyReport, utcnow
from ..state import services

router = APIRouter()


def require_key(x_app_key: str = Header(default=""), key: str = Query(default="")) -> None:
    expected = get_settings().app_api_key
    if expected and not secrets.compare_digest((x_app_key or key).encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Wrong or missing app key")


auth = [Depends(require_key)]


# ------------------------------------------------------------------ health / meta
@router.get("/health")
def health():
    s = get_settings()
    svc = services()
    return {"ok": True, "data_mode": s.data_mode, "llm_mode": svc.brains.mode, "models": s.gemini_model_list,
            "broker": svc.broker.name if svc.broker else "paper", "broker_live": bool(svc.broker and svc.broker.live),
            "orders_enabled": s.orders_enabled, "telegram": s.telegram_configured,
            "gemini_keys": svc.brains.pool.status() if svc.brains.pool else [], "auth_required": bool(s.app_api_key),
            "database": "postgres" if s.is_postgres else "sqlite", "time": now_ist().isoformat(timespec="seconds"),
            "tape": TAPE.get(s.data_mode, [])}


TAPE = {
    "demo": [{"key": "DEMO_IDX|NIFTY", "name": "Nifty"}, {"key": "DEMO_IDX|BANKNIFTY", "name": "Bank Nifty"}],
    "upstox": [{"key": "NSE_INDEX|Nifty 50", "name": "Nifty"}, {"key": "NSE_INDEX|Nifty Bank", "name": "Bank Nifty"},
               {"key": "NSE_INDEX|India VIX", "name": "India VIX"}],
    "angelone": [{"key": "NSE|99926000", "name": "Nifty"}, {"key": "NSE|99926009", "name": "Bank Nifty"},
                 {"key": "NSE|99926037", "name": "Fin Nifty"}, {"key": "NSE|99926017", "name": "India VIX"}],
}


@router.get("/meta", dependencies=auth)
def meta():
    s = get_settings()
    return {
        "universe": s.universe_list,
        "defaults": {"capital": 100000, "risk_pct": 1.5, "tolerance_pct": 10, "hold_days": 3, "allow_index_options": True,
                     "allow_stock_options": True, "allow_futures": False, "allow_stocks": True, "allow_spreads": True,
                     "review_before_verdict": True, "target_r": s.target_r},
        "rules": {"daily_loss_limit_pct": s.daily_loss_limit_pct, "max_open_positions": s.max_open_positions,
                  "min_reward_risk": s.min_reward_risk, "option_stop_pct": s.option_stop_pct, "target_r": s.target_r,
                  "max_consecutive_losses_per_day": s.max_consecutive_losses_per_day,
                  "max_portfolio_heat_pct": s.max_portfolio_heat_pct, "max_worst_case_pct": s.max_worst_case_pct,
                  "avoid_first_minutes": s.avoid_first_minutes, "no_new_trades_after": s.no_new_trades_after,
                  "credit_min_pop": s.credit_min_pop, "volatility_sizing": s.volatility_sizing},
        "strategy_info": SETUP_INFO,
        "test_info": TEST_INFO,
    }


# ------------------------------------------------------------------ runs
class RunIn(BaseModel):
    capital: float = Field(gt=0)
    risk_pct: float = Field(gt=0, le=10)
    tolerance_pct: float = Field(default=10, ge=0, le=50)
    hold_days: int = Field(default=3, ge=1, le=20)
    universe: list[str] | None = None
    allow_index_options: bool = True
    allow_stock_options: bool = True
    allow_futures: bool = False
    allow_stocks: bool = True
    allow_spreads: bool = True
    review_before_verdict: bool = True
    max_candidates: int = Field(default=3, ge=1, le=6)
    target_r: float = Field(default=2.0, ge=1.0, le=10)


def _run_dict(r: Run) -> dict:
    return {"id": r.id, "created_at": r.created_at.isoformat(), "status": r.status, "inputs": r.inputs,
            "summary": r.summary, "interrupt": r.interrupt, "error": r.error, "data_mode": r.data_mode, "llm_mode": r.llm_mode}


@router.post("/runs", dependencies=auth)
def create_run(body: RunIn, db: Session = Depends(get_db)):
    s = get_settings()
    inputs = body.model_dump()
    inputs["universe"] = [u.strip().upper() for u in (body.universe or s.universe_list) if u.strip()][:40]
    svc = services()
    run = Run(inputs=inputs, data_mode=s.data_mode, llm_mode=svc.brains.mode, status="queued")
    db.add(run)
    db.commit()
    svc.runner.start(run.id, inputs)
    return _run_dict(run)


@router.get("/runs", dependencies=auth)
def list_runs(limit: int = 20, db: Session = Depends(get_db)):
    rows = db.scalars(select(Run).order_by(Run.created_at.desc()).limit(limit)).all()
    return [_run_dict(r) for r in rows]


@router.get("/runs/{run_id}", dependencies=auth)
def get_run(run_id: str, db: Session = Depends(get_db)):
    r = db.get(Run, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    return _run_dict(r)


def _events_after(run_id: str, after: int, limit: int = 500) -> tuple[list[dict], str | None]:
    with SessionLocal() as db:
        rows = db.scalars(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.id > after)
                          .order_by(RunEvent.id).limit(limit)).all()
        run = db.get(Run, run_id)
        return ([{"id": e.id, "type": e.type, "agent": e.agent, "ts": e.ts.isoformat(), "payload": e.payload} for e in rows],
                run.status if run else None)


@router.get("/runs/{run_id}/events", dependencies=auth)
def run_events(run_id: str, after: int = 0):
    events, status = _events_after(run_id, after)
    return {"events": events, "status": status}


@router.get("/runs/{run_id}/stream", dependencies=auth)
async def run_stream(run_id: str, request: Request, after: int = 0):
    """Server-sent events: replays everything after `after`, then follows the run live."""
    last_event = request.headers.get("last-event-id")
    cursor = int(last_event) if last_event and last_event.isdigit() else after

    async def gen():
        nonlocal cursor
        idle, beat = 0, 0.0
        yield "retry: 2000\n\n"
        while True:
            if await request.is_disconnected():
                break
            events, status = await to_thread.run_sync(_events_after, run_id, cursor)
            for e in events:
                cursor = e["id"]
                yield f"id: {e['id']}\nevent: {e['type']}\ndata: {json.dumps(e)}\n\n"
            if not events:
                idle += 1
                beat += 0.4
                if beat >= 15:
                    beat = 0.0
                    yield ": ping\n\n"
                if status in ("completed", "failed") and idle > 3:
                    yield f"event: end\ndata: {json.dumps({'status': status})}\n\n"
                    break
            else:
                idle = 0
            await asyncio.sleep(0.4)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


@router.post("/runs/{run_id}/pause", dependencies=auth)
def pause_run(run_id: str, db: Session = Depends(get_db)):
    r = db.get(Run, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    if r.status not in ("running", "queued"):
        return {"ok": False, "detail": f"Run is {r.status}"}
    r.pause_requested = True
    db.add(RunEvent(run_id=run_id, type="pause_requested", payload={"msg": "Pause requested: the debate stops at the next turn."}))
    db.commit()
    return {"ok": True}


class BudgetIn(BaseModel):
    capital: float | None = Field(default=None, gt=0)
    risk_pct: float | None = Field(default=None, gt=0, le=10)
    tolerance_pct: float | None = Field(default=None, ge=0, le=50)
    hold_days: int | None = Field(default=None, ge=1, le=20)
    target_r: float | None = Field(default=None, ge=1.0, le=10)


@router.post("/runs/{run_id}/budget", dependencies=auth)
def change_budget(run_id: str, body: BudgetIn, db: Session = Depends(get_db)):
    """Edit the budget while the debate runs. Applied before the next agent turn (at once if paused)."""
    r = db.get(Run, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    if r.status in ("completed", "failed"):
        raise HTTPException(409, "This debate has finished. Start a new debate with the new budget.")
    change = {k: v for k, v in body.model_dump().items() if v is not None and v != (r.inputs or {}).get(k)}
    if not change:
        return {"ok": True, "applied": "nothing changed"}
    db.add(BudgetChange(run_id=run_id, inputs=change))
    db.add(RunEvent(run_id=run_id, type="budget_pending", payload={"changed": change}))
    db.commit()
    now = r.status == "paused" and services().runner.resume(run_id, {"action": "budget"})
    return {"ok": True, "applied": "now" if now else "before the next turn", "changed": change}


class ResumeIn(BaseModel):
    action: str = Field(pattern="^(ask|continue|budget)$")
    question: str | None = Field(default=None, max_length=500)


@router.post("/runs/{run_id}/resume", dependencies=auth)
def resume_run(run_id: str, body: ResumeIn, db: Session = Depends(get_db)):
    r = db.get(Run, run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    if r.status != "paused":
        raise HTTPException(409, f"Run is {r.status}, not paused")
    if body.action == "ask" and not (body.question or "").strip():
        raise HTTPException(422, "Type a question first")
    if not services().runner.resume(run_id, body.model_dump()):
        raise HTTPException(409, "Run is busy")
    return {"ok": True}


# ------------------------------------------------------------------ live prices
@router.get("/quotes", dependencies=auth)
def quotes(keys: str):
    ks = [k for k in keys.split(",") if k][:200]
    return services().live.snapshot(ks, max_age_seconds=3)


@router.get("/quotes/stream", dependencies=auth)
async def quotes_stream(keys: str, request: Request):
    ks = [k for k in keys.split(",") if k][:200]
    live = services().live

    async def gen():
        yield "retry: 3000\n\n"
        while not await request.is_disconnected():
            data = await to_thread.run_sync(live.snapshot, ks, 3.0)
            yield f"event: quotes\ndata: {json.dumps(data)}\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ------------------------------------------------------------------ decisions
def _decision_dict(d: Decision) -> dict:
    return {"id": d.id, "run_id": d.run_id, "created_at": d.created_at.isoformat(), "underlying": d.underlying,
            "instrument_key": d.instrument_key, "contract": d.contract, "strategy": d.strategy, "direction": d.direction,
            "setup_id": d.setup_id, "decision": d.decision, "decided_by": d.decided_by, "entry": d.entry, "stop": d.stop,
            "target": d.target, "time_stop_days": d.time_stop_days, "lots": d.lots, "lot_size": d.lot_size,
            "max_loss": d.max_loss, "capital_used": d.capital_used, "reward_risk": d.reward_risk,
            "expected_value": d.expected_value, "confidence": d.confidence, "tags": d.tags,
            "fatal_objections": d.fatal_objections, "objections": d.objections, "verdict": d.verdict, "qa_log": d.qa_log,
            "outcome_status": d.outcome_status, "outcome_r": d.outcome_r, "outcome_detail": d.outcome_detail}


@router.get("/decisions", dependencies=auth)
def list_decisions(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(Decision).order_by(Decision.created_at.desc()).limit(limit)).all()
    return [_decision_dict(d) for d in rows]


@router.post("/decisions/evaluate", dependencies=auth)
def evaluate(db: Session = Depends(get_db)):
    svc = services()
    n = outcomes.evaluate_pending(db, svc.md, allow_future=False)
    lessons_mod.mine(db, get_settings())
    return {"evaluated": n}


# ------------------------------------------------------------------ trades (journal)
class TradeIn(BaseModel):
    decision_id: str | None = None
    underlying: str
    instrument_key: str | None = None
    contract: str
    strategy: str
    mode: str = Field(default="paper", pattern="^(paper|real)$")
    entry_price: float = Field(gt=0)
    lots: int = Field(ge=1)
    lot_size: int = Field(ge=1)
    stop: float | None = None
    target: float | None = None
    time_stop_days: int | None = None
    notes: str | None = None


class CloseIn(BaseModel):
    exit_price: float = Field(gt=0)
    exit_reason: str = Field(default="manual", max_length=32)
    charges: float | None = None


def _trade_dict(t: Trade) -> dict:
    return {"id": t.id, "decision_id": t.decision_id, "created_at": t.created_at.isoformat(), "underlying": t.underlying,
            "instrument_key": t.instrument_key, "contract": t.contract, "strategy": t.strategy, "setup_id": t.setup_id,
            "mode": t.mode, "entry_price": t.entry_price, "lots": t.lots, "lot_size": t.lot_size, "stop": t.stop,
            "target": t.target, "time_stop_date": t.time_stop_date.isoformat() if t.time_stop_date else None,
            "exit_price": t.exit_price, "exit_time": t.exit_time.isoformat() if t.exit_time else None,
            "exit_reason": t.exit_reason, "status": t.status, "charges": t.charges, "pnl": t.pnl, "r_multiple": t.r_multiple,
            "tags": t.tags, "overrode_verdict": t.overrode_verdict, "notes": t.notes}


@router.post("/trades", dependencies=auth)
def create_trade(body: TradeIn, db: Session = Depends(get_db)):
    d = db.get(Decision, body.decision_id) if body.decision_id else None
    tags = list(d.tags or []) if d else [f"strategy:{body.strategy}"]
    override = None
    if d and d.decision in ("SKIP", "WAIT"):
        override = d.decision
        tags.append(f"override:judge_{d.decision.lower()}")
        if (d.verdict or {}).get("unresolved_fatal"):
            tags.append("betrayer:fatal_ignored")
    hold = body.time_stop_days or (d.time_stop_days if d else None) or 3
    t = Trade(decision_id=body.decision_id, underlying=body.underlying.upper(), instrument_key=body.instrument_key,
              contract=body.contract, strategy=body.strategy, setup_id=d.setup_id if d else None, mode=body.mode,
              entry_price=body.entry_price, lots=body.lots, lot_size=body.lot_size,
              stop=body.stop if body.stop is not None else (d.stop if d else None),
              target=body.target if body.target is not None else (d.target if d else None),
              time_stop_date=add_trading_days(today_ist(), hold), tags=sorted(set(tags)), overrode_verdict=override,
              notes=body.notes)
    db.add(t)
    db.commit()
    services().live.subscribe([body.instrument_key] if body.instrument_key else [])
    return _trade_dict(t)


@router.get("/trades", dependencies=auth)
def list_trades(status: str | None = None, db: Session = Depends(get_db)):
    q = select(Trade).order_by(Trade.created_at.desc())
    if status:
        q = q.where(Trade.status == status)
    return [_trade_dict(t) for t in db.scalars(q).all()]


@router.post("/trades/{trade_id}/close", dependencies=auth)
def close_trade(trade_id: str, body: CloseIn, db: Session = Depends(get_db)):
    t = db.get(Trade, trade_id)
    if not t:
        raise HTTPException(404, "Trade not found")
    if t.status == "closed":
        raise HTTPException(409, "Trade already closed")
    close_trade_row(db, t, body.exit_price, body.exit_reason, services().md, body.charges)
    db.commit()
    new = lessons_mod.mine(db, get_settings())
    return {"trade": _trade_dict(t), "active_lessons": len(new)}


@router.delete("/trades/{trade_id}", dependencies=auth)
def delete_trade(trade_id: str, db: Session = Depends(get_db)):
    t = db.get(Trade, trade_id)
    if t:
        db.delete(t)
        db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ lessons
def _lesson_dict(l: Lesson) -> dict:
    return {"id": l.id, "key": l.key, "condition": l.condition, "text": l.text, "n": l.n, "losses": l.losses,
            "loss_rate": l.loss_rate, "avg_r": l.avg_r, "severity": l.severity, "sources": l.sources, "active": l.active,
            "muted": l.muted, "times_triggered": l.times_triggered, "first_seen": l.first_seen.isoformat(),
            "updated_at": l.updated_at.isoformat()}


@router.get("/lessons", dependencies=auth)
def list_lessons(db: Session = Depends(get_db)):
    rows = db.scalars(select(Lesson).order_by(Lesson.active.desc(), Lesson.loss_rate.desc())).all()
    return [_lesson_dict(l) for l in rows]


@router.post("/lessons/recompute", dependencies=auth)
def recompute_lessons(db: Session = Depends(get_db)):
    outcomes.evaluate_pending(db, services().md)
    return [_lesson_dict(l) for l in lessons_mod.mine(db, get_settings())]


class LessonPatch(BaseModel):
    muted: bool


@router.patch("/lessons/{lesson_id}", dependencies=auth)
def patch_lesson(lesson_id: str, body: LessonPatch, db: Session = Depends(get_db)):
    l = db.get(Lesson, lesson_id)
    if not l:
        raise HTTPException(404, "Lesson not found")
    l.muted = body.muted
    db.commit()
    return _lesson_dict(l)


# ------------------------------------------------------------------ weekly report
@router.get("/reports/weekly", dependencies=auth)
def weekly(week_start: date | None = None, refresh: bool = True, db: Session = Depends(get_db)):
    if refresh:
        outcomes.evaluate_pending(db, services().md)
    data = report_mod.build(db, week_start)
    monday = date.fromisoformat(data["week_start"])
    row = db.scalar(select(WeeklyReport).where(WeeklyReport.week_start == monday))
    if row:
        row.data, row.created_at = data, utcnow()
    else:
        db.add(WeeklyReport(week_start=monday, data=data))
    db.commit()
    return data


@router.get("/reports/weeks", dependencies=auth)
def weeks(db: Session = Depends(get_db)):
    firsts = db.scalars(select(Decision.created_at).order_by(Decision.created_at)).first()
    start = report_mod.aware(firsts).astimezone(IST).date() if firsts else today_ist()
    monday = start - timedelta(days=start.weekday())
    out, cur = [], today_ist() - timedelta(days=today_ist().weekday())
    while cur >= monday and len(out) < 52:
        out.append(cur.isoformat())
        cur -= timedelta(days=7)
    return out


# ------------------------------------------------------------------ events calendar
class EventIn(BaseModel):
    symbol: str = "*"
    date: date
    kind: str = Field(pattern="^(results|dividend|rbi|fed|budget|expiry|other)$")
    note: str | None = Field(default=None, max_length=200)


@router.get("/calendar", dependencies=auth)
def list_events(db: Session = Depends(get_db)):
    rows = db.scalars(select(CalendarEvent).where(CalendarEvent.date >= today_ist() - timedelta(days=30))
                      .order_by(CalendarEvent.date)).all()
    return [{"id": e.id, "symbol": e.symbol, "date": e.date.isoformat(), "kind": e.kind, "note": e.note} for e in rows]


@router.post("/calendar", dependencies=auth)
def add_event(body: EventIn, db: Session = Depends(get_db)):
    e = CalendarEvent(symbol=body.symbol.upper() or "*", date=body.date, kind=body.kind, note=body.note)
    db.add(e)
    db.commit()
    return {"id": e.id}


@router.delete("/calendar/{event_id}", dependencies=auth)
def delete_event(event_id: int, db: Session = Depends(get_db)):
    e = db.get(CalendarEvent, event_id)
    if e:
        db.delete(e)
        db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ demo data
@router.post("/demo/seed", dependencies=auth)
def demo_seed(db: Session = Depends(get_db)):
    """Demo mode only: fills the journal with ~6 weeks of simulated decisions and trades so the
    lessons and weekly report pages have something to show."""
    s = get_settings()
    if s.data_mode != "demo":
        raise HTTPException(400, "Seeding is only allowed with DATA_MODE=demo")
    from ..learning.demo_seed import seed

    return seed(db, services().md)


__all__ = ["router", "trade_tags", "datetime"]
