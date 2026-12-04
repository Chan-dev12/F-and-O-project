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
                 telegram=None, news=None):
        self.md, self.live, self.brains, self.graph, self.runner = md, live, brains, graph, runner
        self.checkpointer_kind = checkpointer_kind
        self.broker, self.manager, self.telegram, self.news = broker, manager, telegram, news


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

    s = get_settings()
    md = _market(s)
    broker = md if s.data_mode == "angelone" else PaperBroker(s)  # your Angel One account, or paper
    live = LivePrices(md, interval=2.0)
    brains = Brains(s)
    saver, kind = _checkpointer(s)
    graph = build_graph(Services(s, md, live, brains, broker), saver)
    tg = Telegram(s)
    manager = TradeManager(s, md, live, broker, tg)
    news = NewsService(s, brains.pool, tg)
    _svc = AppServices(md, live, brains, graph, RunManager(graph), kind, broker, manager, tg, news)
    live.start()
    manager.start()
    if s.news_enabled:
        news.start()
    log.info("services ready: data=%s broker=%s llm=%s checkpointer=%s", md.name, broker.name, brains.mode, kind)
    return _svc


def services() -> AppServices:
    return _svc or init_services()


def shutdown() -> None:
    global _svc
    if _svc is not None:
        _svc.live.stop()
        if _svc.manager:
            _svc.manager.stop()
        if _svc.news:
            _svc.news.stop()
    if _pool is not None:
        _pool.close()
    _svc = None
