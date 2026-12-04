"""Live prices shared by the agents and the browser.

A background poller refreshes the LTP of every subscribed instrument every couple of seconds
(one batched request, well inside Upstox rate limits) and keeps the latest value in memory.
Agents call `snapshot()` at the start of every turn so each argument is made on fresh prices;
the browser reads the same cache through /quotes/stream.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

from .base import MarketData, now_ist
from .broker import split_spread_key

log = logging.getLogger(__name__)


class LivePrices:
    def __init__(self, md: MarketData, interval: float = 2.0, idle_expiry: float = 300.0):
        self.md = md
        self.interval = interval
        self.idle_expiry = idle_expiry
        self._subs: dict[str, float] = {}  # key -> last time someone asked for it
        self._prices: dict[str, dict] = {}  # key -> {"ltp", "ts", "prev"}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="live-prices", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def subscribe(self, keys: list[str]) -> None:
        now = time.monotonic()
        with self._lock:
            for k in keys:
                if k:
                    self._subs[k] = now

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception as exc:  # never let the poller die
                log.warning("live price refresh failed: %s", exc)
            self._stop.wait(self.interval)

    def refresh(self, keys: list[str] | None = None) -> dict[str, dict]:
        now = time.monotonic()
        with self._lock:
            for k, seen in list(self._subs.items()):
                if now - seen > self.idle_expiry:
                    self._subs.pop(k, None)
            wanted = keys or list(self._subs)
        if not wanted:
            return {}
        legs: list[str] = []
        for k in wanted:  # a spread is priced from its two legs
            sp = split_spread_key(k)
            legs.extend(sp if sp else [k])
        fresh = self.md.ltp(list(dict.fromkeys(legs)))
        for k in wanted:
            sp = split_spread_key(k)
            if sp and sp[0] in fresh and sp[1] in fresh:
                fresh[k] = round(fresh[sp[0]] - fresh[sp[1]], 2)
        ts = now_ist().isoformat(timespec="seconds")
        with self._lock:
            for k, v in fresh.items():
                prev = self._prices.get(k, {}).get("ltp")
                self._prices[k] = {"ltp": v, "ts": ts, "prev": prev}
            return {k: self._prices[k] for k in wanted if k in self._prices}

    def snapshot(self, keys: list[str], max_age_seconds: float = 4.0) -> dict[str, dict]:
        """Latest prices for `keys`; fetches directly if the cache is missing or stale."""
        self.subscribe(keys)
        with self._lock:
            cached = {k: self._prices.get(k) for k in keys}
        stale = [k for k, v in cached.items() if not v or _age(v["ts"]) > max_age_seconds]
        if stale:
            try:
                cached.update(self.refresh(stale))
            except Exception as exc:
                log.warning("direct LTP fetch failed: %s", exc)
        return {k: v for k, v in cached.items() if v}

    def get(self, keys: list[str]) -> dict[str, dict]:
        self.subscribe(keys)
        with self._lock:
            return {k: self._prices[k] for k in keys if k in self._prices}


def _age(ts: str) -> float:
    try:
        return (now_ist() - datetime.fromisoformat(ts)).total_seconds()
    except ValueError:
        return 1e9
