"""Search one option ("NIFTY 24500 CE") and get a full analysis for the next few hours."""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..auth import current_user
from ..config import get_settings
from ..db import session_scope
from ..engine.call_analyzer import AnalyzeError, analyze_call, parse_query, suggest, template_summary
from ..learning.tags import events_in_window
from ..market.base import today_ist
from ..models import CalendarEvent, User
from ..news import news_for_symbol
from ..state import services

log = logging.getLogger(__name__)
router = APIRouter()

ANALYST = """You are a careful Indian F&O analyst. You get a computed analysis of ONE option the user is thinking of
buying for the next few hours. Write a short plain-English brief (max 170 words) for a retail trader:
1) the verdict in one line, 2) the exact order (BUY, contract, limit price range, stop, targets, exit time),
3) the two strongest reasons for and the strongest reason against, 4) what would cancel the idea.
Use only numbers that appear in the data. Never promise profit; say it is not financial advice in 6 words or fewer."""


class CallQuery(BaseModel):
    q: str | None = Field(None, description="Free text, e.g. 'NIFTY 24500 CE 30 DEC'")
    symbol: str | None = None
    kind: str | None = Field(None, pattern="^(CE|PE)$")
    strike: float | None = None
    expiry: str | None = None
    hours: float | None = Field(None, ge=0.5, le=6, description="Leave empty: rest of today's session (3 hours when closed)")
    capital: float | None = None
    explain: bool = True


def _events(symbol: str, days: int) -> list[dict]:
    try:
        with session_scope() as db:
            rows = db.scalars(select(CalendarEvent).where(CalendarEvent.date >= today_ist())).all()
            evs = [{"symbol": r.symbol, "date": r.date.isoformat(), "kind": r.kind, "note": r.note} for r in rows]
        return events_in_window(evs, symbol, today_ist(), days)
    except Exception as exc:
        log.info("events unavailable: %s", exc)
        return []


def _news(symbol: str) -> list[dict]:
    try:
        return news_for_symbol(symbol, 48)
    except Exception as exc:
        log.info("news unavailable: %s", exc)
        return []


@router.post("/analyze/call")
async def analyze(body: CallQuery, user: User = Depends(current_user)):
    p = parse_query(body.q or "")
    symbol = (body.symbol or p["symbol"] or "").upper()
    if not symbol:
        raise HTTPException(400, "Type a symbol, for example: NIFTY 24500 CE")
    kind = body.kind or p["kind"] or "CE"
    svc, s = services(), get_settings()
    md = svc.ctx(user.id).md

    def work() -> dict:
        a = analyze_call(md, symbol, kind, body.strike or p["strike"], body.hours, expiry=body.expiry or p["expiry"],
                         day=p["day"], month=p["month"], history_years=s.history_years, rate=s.risk_free_rate,
                         news=_news(symbol), events=_events(symbol, 3), capital=body.capital, alt=p.get("alt"))
        a["summary"], a["summary_by"] = template_summary(a), "rules"
        if body.explain and svc.brains.pool:
            data = {k: a[k] for k in ("contract", "market_open", "basics", "plan", "intraday", "score", "verdict", "reasons", "warnings")}
            data["chart"] = {k: a["chart"][k] for k in ("trend", "patterns", "fired_for", "fired_against")}
            data["oi"] = {k: a["oi"].get(k) for k in ("pcr", "max_pain", "call_wall", "put_wall", "bias")}
            data["news"] = [{"title": n["title"], "impact": n["impact"], "direction": n["direction"]} for n in a["news"][:5]]
            data["events"] = a["events"]
            try:
                text = svc.brains.pool.stream(ANALYST, json.dumps(data, default=str), "analyst", lambda e: None)
                if text.strip():
                    a["summary"], a["summary_by"] = text.strip(), "gemini"
            except Exception as exc:
                log.info("analyst summary fell back to rules: %s", exc)
        return a

    try:
        return await run_in_threadpool(work)
    except AnalyzeError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        log.exception("analyze failed")
        raise HTTPException(502, f"Could not analyze this option: {exc}")


@router.get("/analyze/expiries")
async def expiries(symbol: str, user: User = Depends(current_user)):
    md = services().ctx(user.id).md

    def work():
        cons = (md.contracts([symbol.upper()]) or {}).get(symbol.upper()) or []
        today = today_ist()
        exps = sorted({c.expiry.isoformat() for c in cons if c.instrument_type in ("CE", "PE") and c.expiry >= today})
        return {"symbol": symbol.upper(), "expiries": exps, "lot_size": next((c.lot_size for c in cons if c.instrument_type == "CE"), None)}

    return await run_in_threadpool(work)


@router.get("/analyze/suggest")
async def suggestions(q: str = "", user: User = Depends(current_user)):
    md = services().ctx(user.id).md
    try:
        return await run_in_threadpool(suggest, md, q)
    except Exception as exc:
        log.info("suggest failed for %r: %s", q, exc)
        return {"kind": "none", "items": []}


RANGES = {"1D": ("15m", 1), "5D": ("15m", 5), "1M": ("day", 31), "6M": ("day", 183), "1Y": ("day", 366), "5Y": ("day", 1830)}


@router.get("/chart")
async def chart(key: str, range: str = "6M", option: bool = False, user: User = Depends(current_user)):
    """Past candles for an index, stock or option (option history comes from 15-minute bars)."""
    from datetime import timedelta

    import pandas as pd

    from ..market.base import now_ist

    if range not in RANGES:
        raise HTTPException(400, f"range must be one of {', '.join(RANGES)}")
    md = services().ctx(user.id).md
    interval, days = RANGES[range]
    is_opt = option or key.startswith("NFO|") or (key.startswith("DEMO|") and key[-2:] in ("CE", "PE"))

    def work():
        end = now_ist()
        if interval == "15m" or is_opt:
            span = days if interval == "15m" else min(days, 90)
            # look back extra calendar days so weekends/holidays still leave `days` sessions
            df = md.intraday_candles(key, end - timedelta(days=span + (4 if span <= 5 else 0)), end)
            df = df[df["ts"] <= end] if len(df) else df
            if len(df) and interval == "15m":
                sessions = sorted(df["ts"].dt.date.unique())[-days:]
                df = df[df["ts"].dt.date.isin(sessions)]
            elif len(df):  # daily bars from 15-minute ones (options)
                df = (df.set_index("ts").resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last",
                                                             "volume": "sum"}).dropna().reset_index())
            used = "15m" if interval == "15m" else "day"
        else:
            df = md.daily_candles(key, max(1, int(days / 365) + 1))
            df = df[df["ts"] >= pd.Timestamp(end - timedelta(days=days))] if len(df) else df
            used = "day"
        rows = [{"t": r.ts.isoformat(), "o": round(float(r.open), 2), "h": round(float(r.high), 2), "l": round(float(r.low), 2),
                 "c": round(float(r.close), 2), "v": float(r.volume or 0)} for r in df.itertuples()]
        return {"key": key, "range": range, "interval": used, "candles": rows}

    try:
        return await run_in_threadpool(work)
    except Exception as exc:
        log.info("chart failed for %s: %s", key, exc)
        raise HTTPException(502, f"Chart data unavailable: {exc}")
