"""Per-user market data, live prices and broker.

* A user who saved their own Angel One keys gets their own Angel One session: their data, funds,
  positions and orders. Nothing is shared with other users.
* The admin without saved keys uses the server's configuration (DATA_MODE / ANGEL_* variables).
* Any other user without keys gets demo data and a paper account.
"""

from __future__ import annotations

import logging
import threading

from .auth import angel_creds
from .config import Settings
from .db import session_scope
from .market.broker import PaperBroker
from .market.live import LivePrices
from .models import User

log = logging.getLogger(__name__)


class UserCtx:
    def __init__(self, label: str, md, live: LivePrices, broker, settings: Settings, orders_enabled: bool,
                 telegram_chat_id: str | None = None, owns_live: bool = True):
        self.label, self.md, self.live, self.broker, self.s = label, md, live, broker, settings
        self.orders_enabled, self.telegram_chat_id, self.owns_live = orders_enabled, telegram_chat_id, owns_live

    @property
    def data_mode(self) -> str:
        return self.s.data_mode


class ContextRegistry:
    def __init__(self, settings: Settings, default: UserCtx):
        self.s, self.default = settings, default
        self._ctx: dict[str, UserCtx] = {}
        self._demo: UserCtx | None = None
        self._lock = threading.Lock()

    def _demo_ctx(self) -> UserCtx:
        if self.default.data_mode == "demo":
            return self.default
        if self._demo is None:
            from .market.demo import DemoMarket

            s = self.s.model_copy(update={"data_mode": "demo"})
            md = DemoMarket(s)
            live = LivePrices(md, interval=2.0)
            live.start()
            self._demo = UserCtx("demo", md, live, PaperBroker(s), s, False)
        return self._demo

    def get(self, user_id: str | None) -> UserCtx:
        if not user_id:
            return self.default
        with self._lock:
            if user_id in self._ctx:
                return self._ctx[user_id]
            with session_scope() as db:
                u = db.get(User, user_id)
                if u is None:
                    return self.default
                creds = angel_creds(u)
                chat = u.telegram_chat_id
                if creds:
                    from .market.angelone import AngelOneClient

                    s = self.s.model_copy(update={"data_mode": "angelone", **creds})
                    md = AngelOneClient(s)
                    live = LivePrices(md, interval=2.0)
                    live.start()
                    ctx = UserCtx(f"angelone:{u.username}", md, live, md, s, bool(u.orders_enabled and self.s.orders_enabled), chat)
                elif u.is_admin:
                    d = self.default
                    ctx = UserCtx(d.label, d.md, d.live, d.broker, d.s, d.orders_enabled, chat or self.s.telegram_chat_id or None,
                                  owns_live=False)
                else:
                    d = self._demo_ctx()
                    ctx = UserCtx(d.label, d.md, d.live, d.broker, d.s, False, chat, owns_live=False)
            self._ctx[user_id] = ctx
            return ctx

    def invalidate(self, user_id: str) -> None:
        with self._lock:
            ctx = self._ctx.pop(user_id, None)
        if ctx and ctx.owns_live and ctx is not self.default and ctx is not self._demo:
            ctx.live.stop()

    def stop_all(self) -> None:
        for uid in list(self._ctx):
            self.invalidate(uid)
        if self._demo and self._demo is not self.default:
            self._demo.live.stop()
