"""Search one option ("NIFTY 24500 CE") and get a full analysis for the next few hours."""

from __future__ import annotations

import json
import logging
from datetime import timedelta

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
from ..news import news_for_symbol, news_rows
from ..engine.news_impact import INDICES
from ..state import services

log = logging.getLogger(__name__)
router = APIRouter()

ANALYST = """You are a careful Indian F&O analyst. You get a computed analysis of ONE option the user is thinking of
buying for the next few hours. Write a short plain-English brief (max 200 words) for a retail trader:
1) the verdict in one line, 2) the exact order (BUY, contract, limit price range, stop, targets, exit time),
3) the two strongest reasons for and the strongest reason against, 4) the news effect: the news tilt, the chance the
premium is higher at exit with and without news, and any event inside the window, 5) what would cancel the idea.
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
    brief_inline: bool = False  # the page asks /analyze/brief separately so numbers show up first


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


def _news_inputs(symbol: str) -> tuple[list[dict], list[dict]]:
    """Recent headlines for the impact model (up to 12) and the stored history used to measure past reactions."""
    sym = symbol.upper()
    try:
        recent = news_rows(48, sym, "medium", 200)
        mine = [r for r in recent if sym in r["symbols"]]
        market = [r for r in recent if r["scope"] == "market" and r not in mine]
        history = [r for r in news_rows(24 * 14, sym, "medium", 600) if sym in r["symbols"]
                   or (sym in INDICES and r["scope"] == "market")]
        return (mine[:8] + market[:4])[:12], history
    except Exception as exc:
        log.info("news history unavailable: %s", exc)
        return [], []


def _calendar(symbol: str, days_ahead: int = 14) -> tuple[list[dict], dict]:
    """Upcoming events for this symbol (and market-wide ones), and past dates of each kind for move history."""
    sym = symbol.upper()
    today = today_ist()
    try:
        with session_scope() as db:
            rows = db.scalars(select(CalendarEvent).where(CalendarEvent.symbol.in_([sym, "*"]))).all()
            up, past = [], {}
            for r in rows:
                if today <= r.date <= today + timedelta(days=days_ahead):
                    up.append({"symbol": r.symbol, "date": r.date.isoformat(), "kind": r.kind, "note": r.note})
                elif r.date < today:
                    past.setdefault(r.kind, []).append(r.date)
        up.sort(key=lambda e: e["date"])
        return up[:10], past
    except Exception as exc:
        log.info("calendar unavailable: %s", exc)
        return [], {}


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
        fetcher = None
        if s.news_enabled and svc.news:
            # fresh headlines for this exact stock/index, fetched while the market data loads (max ~6 s wait)
            import threading

            def fetch():
                try:
                    svc.news.fetch_symbol(symbol)
                except Exception as exc:
                    log.info("on-demand news failed: %s", exc)

            fetcher = threading.Thread(target=fetch, daemon=True)
            fetcher.start()
        md.contracts([symbol])  # warm caches in parallel with the news fetch
        if fetcher:
            fetcher.join(timeout=6)
        recent, history = _news_inputs(symbol)
        upcoming, past_dates = _calendar(symbol)
        a = analyze_call(md, symbol, kind, body.strike or p["strike"], body.hours, expiry=body.expiry or p["expiry"],
                         day=p["day"], month=p["month"], history_years=s.history_years, rate=s.risk_free_rate,
                         news=recent or _news(symbol), events=_events(symbol, 3), capital=body.capital, alt=p.get("alt"),
                         news_history=history, upcoming=upcoming, past_event_dates=past_dates)
        a["summary"], a["summary_by"] = template_summary(a), "rules"
        a["brief_available"] = bool(svc.brains.pool)
        if body.explain and body.brief_inline and svc.brains.pool:
            data = {k: a[k] for k in ("contract", "market_open", "basics", "plan", "intraday", "score", "verdict", "reasons", "warnings")}
            data["chart"] = {k: a["chart"][k] for k in ("trend", "patterns", "fired_for", "fired_against")}
            data["oi"] = {k: a["oi"].get(k) for k in ("pcr", "max_pain", "call_wall", "put_wall", "bias")}
            data["news"] = [{"title": n["title"], "impact": n["impact"], "direction": n["direction"]} for n in a["news"][:5]]
            ni = a["news_impact"]
            data["news_impact"] = {k: ni[k] for k in ("tilt_label", "drift_pct", "prob", "verdict", "why")}
            data["upcoming_events"] = [{k: e[k] for k in ("date", "name", "typical_move_pct", "in_window")} for e in ni["upcoming"]]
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


class BriefIn(BaseModel):
    analysis: dict


@router.post("/analyze/brief")
async def brief(body: BriefIn, user: User = Depends(current_user)):
    """Gemini's plain-English brief for an analysis the page already shows (asked separately so the page is fast)."""
    svc = services()
    if not svc.brains.pool:
        raise HTTPException(400, "No Gemini key on the server.")
    a = body.analysis
    keys = ("contract", "market_open", "basics", "plan", "intraday", "score", "verdict", "reasons", "warnings")
    data = {k: a.get(k) for k in keys}
    ch = a.get("chart") or {}
    data["chart"] = {k: ch.get(k) for k in ("trend", "patterns", "fired_for", "fired_against")}
    data["oi"] = {k: (a.get("oi") or {}).get(k) for k in ("pcr", "max_pain", "call_wall", "put_wall", "bias")}
    ni = a.get("news_impact") or {}
    data["news_impact"] = {k: ni.get(k) for k in ("tilt_label", "drift_pct", "prob", "verdict", "why")}
    data["upcoming_events"] = [{k: e.get(k) for k in ("date", "name", "typical_move_pct", "in_window")} for e in ni.get("upcoming") or []]
    data["news"] = [{"title": n.get("title"), "impact": n.get("impact"), "direction": n.get("direction")} for n in (a.get("news") or [])[:5]]

    def work():
        return svc.brains.pool.stream(ANALYST, json.dumps(data, default=str), "analyst", lambda e: None)

    try:
        text = await run_in_threadpool(work)
    except Exception as exc:
        raise HTTPException(502, f"Gemini could not write the brief: {exc}")
    return {"summary": (text or "").strip()}
