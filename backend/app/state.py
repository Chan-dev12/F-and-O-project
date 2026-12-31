"""Builds the long-lived services once per process: market data, live prices, Gemini, graph, runner."""

from __future__ import annotations

import logging
import threading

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
        self.autowatch = None
        self.autopilot = None
        self.wrap = None
        self.nse = None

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
    from .autowatch import AutoWatch

    _svc.autowatch = AutoWatch(s, contexts, tg)
    if s.autowatch_enabled:
        _svc.autowatch.start()
    from .autopilot import Autopilot

    _svc.autopilot = Autopilot(s, contexts, tg, brains.pool)
    if s.autopilot_enabled:
        _svc.autopilot.start()
    from .market.nse_mcp import NseData

    _svc.nse = NseData(enabled=s.nse_mcp_enabled and s.data_mode != "demo")
    from .engine import corporate

    corporate.configure(_svc.nse)  # daily candles get splits and bonuses fixed (before the warm-up fetches any)
    from .market_wrap import MarketWrapService

    _svc.wrap = MarketWrapService(s, md, brains.pool, tg, s.data_mode, nse=_svc.nse)
    if s.market_wrap_enabled:
        _svc.wrap.start()
    if s.news_enabled:
        news.start()
    from .market.giftnifty import GiftNifty

    _svc.gift = GiftNifty(s, contexts.default)
    graph_services.gift = _svc.gift
    _svc.gift.start()
    from .keepalive import KeepAlive

    _svc.keepalive = KeepAlive(s)
    _svc.keepalive.start()
    log.info("services ready: data=%s broker=%s llm=%s checkpointer=%s", md.name, broker.name, brains.mode, kind)
    if s.warmup_on_start:
        threading.Thread(target=_warm_up, args=(s, md), name="warm-up", daemon=True).start()
    return _svc


WARM: dict = {"state": "idle", "contracts": False, "candles": 0, "symbols": 0, "seconds": None, "error": None}


def _warm_up(s, md) -> None:
    """Load the slow, once-a-day data in the background right after start-up, so the first search or debate
    doesn't wait for it: Angel One's instrument file, then a day of price history for every watched symbol."""
    import time as _t

    t0 = _t.monotonic()
    syms = list(dict.fromkeys(["NIFTY", "BANKNIFTY", *s.universe_list]))
    WARM.update(state="running", symbols=len(syms), candles=0, error=None)
    try:
        cons = md.contracts(syms)
        WARM["contracts"] = True
        for sym in syms:
            c = cons.get(sym) or []
            if not c:
                continue
            key = next((x.underlying_key for x in c if x.instrument_type != "EQ"), c[0].underlying_key)
            try:
                md.daily_candles(key, s.history_years, symbol=sym)
                WARM["candles"] += 1
            except Exception as exc:
                log.info("warm-up candles for %s failed: %s", sym, exc)
        WARM["state"] = "done"
    except Exception as exc:
        WARM.update(state="failed", error=str(exc)[:200])
        log.warning("warm-up failed: %s", exc)
    WARM["seconds"] = round(_t.monotonic() - t0, 1)
    log.info("warm-up %s in %ss (%d/%d symbols)", WARM["state"], WARM["seconds"], WARM["candles"], len(syms))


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
        if getattr(_svc, "autowatch", None):
            _svc.autowatch.stop()
        if getattr(_svc, "autopilot", None):
            _svc.autopilot.stop()
        if getattr(_svc, "wrap", None):
            _svc.wrap.stop()
        if _svc.news:
            _svc.news.stop()
        if _svc.gift:
            _svc.gift.stop()
        if getattr(_svc, "keepalive", None):
            _svc.keepalive.stop()
    if _pool is not None:
        _pool.close()
    _svc = None
