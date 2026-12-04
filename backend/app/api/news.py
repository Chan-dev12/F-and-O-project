"""Web news (India, world and your symbols) with likely market impact."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool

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
