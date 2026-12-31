"""Database engine and session helpers (SQLAlchemy 2.x)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def sqlalchemy_url(url: str) -> str:
    """Render and Neon hand out postgres:// URLs; SQLAlchemy needs the psycopg driver name."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def psycopg_url(url: str) -> str:
    """Plain libpq URL for psycopg (used by the LangGraph Postgres checkpointer)."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql+psycopg://"):
        url = "postgresql://" + url[len("postgresql+psycopg://") :]
    return url


def _make_engine():
    settings = get_settings()
    url = sqlalchemy_url(settings.database_url)
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=300)


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


OWNED_TABLES = ("runs", "decisions", "trades", "lessons", "alerts", "broker_orders")


def init_db() -> None:
    from sqlalchemy import inspect, text

    from . import models  # noqa: F401  (registers tables)

    Base.metadata.create_all(engine)
    # tiny migration: tables created before logins existed get a user_id column
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in OWNED_TABLES:
            cols = {c["name"] for c in insp.get_columns(table)}
            if "user_id" not in cols:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN user_id VARCHAR(32)"))
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_user_id ON {table} (user_id)"))
        # columns added to users later
        ucols = {c["name"] for c in insp.get_columns("users")}
        if "momentum_alerts" not in ucols:
            conn.execute(text("ALTER TABLE users ADD COLUMN momentum_alerts BOOLEAN DEFAULT TRUE"))
        if "auto_watch" not in ucols:
            conn.execute(text("ALTER TABLE users ADD COLUMN auto_watch JSON"))
        if "autopilot" not in ucols:
            conn.execute(text("ALTER TABLE users ADD COLUMN autopilot JSON"))
        if "wrap_telegram" not in ucols:
            conn.execute(text("ALTER TABLE users ADD COLUMN wrap_telegram BOOLEAN DEFAULT TRUE"))
        dcols = {c["name"] for c in insp.get_columns("autopilot_days")}
        if "plan_info" not in dcols:
            conn.execute(text("ALTER TABLE autopilot_days ADD COLUMN plan_info JSON"))
        ccols = {c["name"] for c in insp.get_columns("autopilot_calls")}
        if "pick_spot" not in ccols:
            conn.execute(text("ALTER TABLE autopilot_calls ADD COLUMN pick_spot FLOAT"))
        if "deep" not in ccols:
            conn.execute(text("ALTER TABLE autopilot_calls ADD COLUMN deep JSON"))
        tcols = {c["name"] for c in insp.get_columns("trades")}
        if "time_stop_at" not in tcols:
            conn.execute(text("ALTER TABLE trades ADD COLUMN time_stop_at TIMESTAMP WITH TIME ZONE"
                              if engine.dialect.name == "postgresql" else "ALTER TABLE trades ADD COLUMN time_stop_at TIMESTAMP"))


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """For background threads: commit on success, roll back on error."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
