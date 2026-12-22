"""Web news (India, world and your symbols) with likely market impact."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import select

from ..auth import current_user
from ..db import session_scope
from ..market_wrap import wrap_dict
from ..models import MarketWrap, User
from ..news import news_rows
from ..state import services
from .routes import auth

router = APIRouter()


@router.get("/news", dependencies=auth)
def list_news(hours: int = 48, impact: str = "low", symbol: str | None = None, limit: int = 100):
    svc = services()
    return {"items": news_rows(min(max(hours, 1), 24 * 14), symbol, impact, min(limit, 300)),
            "last_refresh": svc.news.last_refresh if svc.news else None,
            "last_error": svc.news.last_error if svc.news else None,
            "classifier": "gemini" if svc.brains.pool else "rules"}


@router.post("/news/refresh", dependencies=auth)
async def refresh_news():
    """Searches the web now (takes 10-30 seconds); it also runs by itself every 30 minutes."""
    return await run_in_threadpool(services().news.refresh)


# ------------------------------------------------------------------ daily market wrap
_last_build = [0.0]


@router.get("/news/wrap", dependencies=auth)
def get_wrap(day: str | None = None):
    """The market wrap for a day (latest if no day): facts, the write-up and tomorrow's odds. Also the last 10 days."""
    with session_scope() as db:
        q = select(MarketWrap).order_by(MarketWrap.day.desc())
        rows = db.scalars(q.limit(10)).all()
        pick = next((r for r in rows if r.day.isoformat() == day), None) if day else (rows[0] if rows else None)
        if day and pick is None:
            pick = db.scalars(select(MarketWrap).where(MarketWrap.day == day)).first()
        return {"wrap": wrap_dict(pick) if pick else None, "days": [r.day.isoformat() for r in rows]}


@router.post("/news/wrap/refresh", dependencies=auth)
async def refresh_wrap():
    """Builds the wrap now: 'so far' during market hours, final after the close. At most once a minute."""
    svc = services()
    if svc.wrap is None:
        raise HTTPException(400, "The market wrap is switched off on this server (MARKET_WRAP_ENABLED).")
    if time.monotonic() - _last_build[0] < 60:
        raise HTTPException(429, "The wrap was just rebuilt: try again in a minute.")
    _last_build[0] = time.monotonic()
    return {"wrap": await run_in_threadpool(svc.wrap.generate)}


class WrapSendIn(BaseModel):
    day: str | None = None


@router.post("/news/wrap/send")
def send_wrap(body: WrapSendIn, user: User = Depends(current_user)):
    """Sends the wrap to your own Telegram chat now."""
    svc = services()
    chat = svc.ctx(user.id).telegram_chat_id
    if not chat:
        raise HTTPException(409, "Link your Telegram first (My settings > Telegram).")
    w = get_wrap(body.day)["wrap"]
    if not w:
        raise HTTPException(404, "No market wrap yet: build one first.")
    if not svc.wrap.send(w, chat_id=chat):
        raise HTTPException(502, "Telegram did not accept the message: check the bot set-up in My settings.")
    return {"ok": True}


class WrapPrefIn(BaseModel):
    telegram: bool


@router.put("/news/wrap/prefs")
def wrap_prefs(body: WrapPrefIn, user: User = Depends(current_user)):
    """Turn the daily Telegram wrap on or off for yourself."""
    with session_scope() as db:
        u = db.get(User, user.id)
        u.wrap_telegram = body.telegram
    return {"telegram": body.telegram}


@router.get("/news/wrap/prefs")
def get_wrap_prefs(user: User = Depends(current_user)):
    with session_scope() as db:
        u = db.get(User, user.id)
        return {"telegram": u.wrap_telegram is not False, "linked": bool(u.telegram_chat_id)}


@router.get("/nse/status", dependencies=auth)
async def nse_status():
    """Can this server reach NSE's official MCP servers? Lists their tools and inputs (takes a few seconds)."""
    svc = services()
    if svc.nse is None:
        raise HTTPException(400, "NSE data is not set up on this server.")
    if not svc.nse.enabled:
        return {"enabled": False, "reachable": False, "servers": {},
                "hint": "Switched off (demo data, or NSE_MCP_ENABLED=false)."}
    from ..engine.corporate import service as corporate

    out = await run_in_threadpool(svc.nse.status)
    out["corporate_fixes"] = [{"symbol": sym, **a} for sym, fixes in corporate().applied.items() for a in fixes]
    return out
