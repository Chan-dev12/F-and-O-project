"""Builds the long-lived services once per process: market data, live prices, Gemini, graph, runner."""

from __future__ import annotations

import logging

from .config import get_settings
from .db import psycopg_url

log = logging.getLogger(__name__)
_svc = None
_pool = None


class AppServices:
    def __init__(self, md, live, brains, graph, runner, checkpointer_kind: str, broker=None, manager=None,
                 telegram=None, news=None, contexts=None):
        self.md, self.live, self.brains, self.graph, self.runner = md, live, brains, graph, runner
        self.checkpointer_kind = checkpointer_kind
        self.broker, self.manager, self.telegram, self.news = broker, manager, telegram, news
        self.contexts = contexts
        self.gift = None
        self.scanner = None

    def ctx(self, user_id: str | None):
        """Market data, live prices and broker for one user (see contexts.py)."""
        return self.contexts.get(user_id)


def _market(settings):
    if settings.data_mode == "angelone":
        from .market.angelone import AngelOneClient

        return AngelOneClient(settings)
    if settings.data_mode == "upstox":
        from .market.upstox import UpstoxClient

        return UpstoxClient(settings)
    from .market.demo import DemoMarket

    return DemoMarket(settings)


def _checkpointer(settings):
    global _pool
    if settings.is_postgres:
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg_pool import ConnectionPool

        _pool = ConnectionPool(conninfo=psycopg_url(settings.database_url), max_size=5, open=True,
                               kwargs={"autocommit": True, "prepare_threshold": 0})
        saver = PostgresSaver(_pool)
        saver.setup()
        return saver, "postgres"
    from langgraph.checkpoint.memory import InMemorySaver

    return InMemorySaver(), "memory"


def init_services() -> AppServices:
    global _svc
    if _svc is not None:
        return _svc
    from .agents.brains import Brains
    from .agents.graph import Services, build_graph
    from .market.live import LivePrices
    from .runner import RunManager

    from .manager import TradeManager
    from .news import NewsService
    from .market.broker import PaperBroker
    from .notify import Telegram

    from .auth import bootstrap_admin
    from .contexts import ContextRegistry, UserCtx

    s = get_settings()
    bootstrap_admin()
    md = _market(s)
    broker = md if s.data_mode == "angelone" else PaperBroker(s)  # the server's Angel One account, or paper
    live = LivePrices(md, interval=2.0)
    contexts = ContextRegistry(s, UserCtx("server", md, live, broker, s, s.orders_enabled, s.telegram_chat_id or None, owns_live=False))
    brains = Brains(s)
    saver, kind = _checkpointer(s)
    graph_services = Services(s, contexts, brains)
    graph = build_graph(graph_services, saver)
    tg = Telegram(s)
    manager = TradeManager(s, contexts, tg)
    news = NewsService(s, brains.pool, tg, contexts=contexts)
    def on_done(run_id: str, results: list, funnel: dict) -> None:
        from .db import session_scope
        from .models import Run
        from .notify import raise_alert, run_summary_text

        with session_scope() as db:
            run = db.get(Run, run_id)
            uid = run.user_id if run else None
            chat = contexts.get(uid).telegram_chat_id
            take = sum(1 for r in results if r.get("decision") == "TAKE")
            wait = sum(1 for r in results if r.get("decision") == "WAIT")
            title = f"Debate finished: {take} TAKE, {wait} WAIT" if results else "Debate finished: no trade"
            raise_alert(db, tg, f"run:{run_id}", "run", title, "", "good" if take else "info", user_id=uid, chat_id=None)
            if tg.configured and chat:
                origin = (s.frontend_origins.split(",")[0].strip() if s.frontend_origins else "")
                ok, msg = tg.send(run_summary_text(run_id, results, funnel, origin if origin.startswith("https") else ""), chat)
                if not ok:
                    log.warning("telegram summary for run %s failed: %s", run_id, msg)

    _svc = AppServices(md, live, brains, graph, RunManager(graph, on_done), kind, broker, manager, tg, news, contexts)
    from .scanner import MomentumScanner

    _svc.scanner = MomentumScanner(s, contexts, tg, news)
    live.start()
    manager.start()
    if s.momentum_enabled:
        _svc.scanner.start()
    if s.news_enabled:
        news.start()
    from .market.giftnifty import GiftNifty

    _svc.gift = GiftNifty(s, contexts.default)
    graph_services.gift = _svc.gift
    _svc.gift.start()
    log.info("services ready: data=%s broker=%s llm=%s checkpointer=%s", md.name, broker.name, brains.mode, kind)
    return _svc


def services() -> AppServices:
    return _svc or init_services()


def shutdown() -> None:
    global _svc
    if _svc is not None:
        _svc.live.stop()
        if _svc.contexts:
            _svc.contexts.stop_all()
        if _svc.manager:
            _svc.manager.stop()
        if getattr(_svc, "scanner", None):
            _svc.scanner.stop()
        if _svc.news:
            _svc.news.stop()
        if _svc.gift:
            _svc.gift.stop()
    if _pool is not None:
        _pool.close()
    _svc = None
