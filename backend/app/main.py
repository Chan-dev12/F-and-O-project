"""FastAPI entry point.  Run locally:  uvicorn app.main:app --reload"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import update

from .api.account import router as account_router
from .api.assistant import router as assistant_router
from .api.news import router as news_router
from .api.orders import router as orders_router
from .api.routes import router
from .api.users import router as users_router
from .api.analyze import router as analyze_router
from .config import get_settings
from .db import init_db, session_scope
from .models import Run
from .state import init_services, shutdown

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    svc = init_services()
    with session_scope() as db:  # runs interrupted by a restart cannot continue mid-step
        db.execute(update(Run).where(Run.status.in_(["running", "queued"]))
                   .values(status="failed", error="The server restarted while this run was in progress."))
        if svc.checkpointer_kind == "memory":
            db.execute(update(Run).where(Run.status == "paused")
                       .values(status="failed", error="Paused run expired (server restarted without Postgres)."))
    yield
    shutdown()


settings = get_settings()
app = FastAPI(title="F&O Debate Desk", version="1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins_list,
    allow_origin_regex=settings.frontend_origin_regex or None,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
app.include_router(account_router)
app.include_router(orders_router)
app.include_router(assistant_router)
app.include_router(news_router)
app.include_router(users_router)
app.include_router(analyze_router)


@app.get("/")
def root():
    return {"service": "F&O Debate Desk API", "docs": "/docs", "health": "/health"}
