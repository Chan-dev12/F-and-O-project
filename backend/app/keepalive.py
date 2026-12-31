"""Keep a Render free-plan backend awake by calling its own public /health address every few minutes.

Render's free plan sleeps a web service after 15 minutes with no requests *from outside*. A call to the service's own
public URL goes out through Render's front door and comes back in, so it counts as a visitor. GitHub's scheduled
keep-awake job is not reliable for this: GitHub delays or drops scheduled runs on quiet repos (runs came hours
apart), so the server slept through the morning and the autopilot missed the market.

Render sets RENDER_EXTERNAL_URL on every web service; elsewhere set SELF_PING_URL. Nothing runs when neither is set.
Once awake, this keeps it awake: the service still has to be woken once after a restart (any visit, or an outside
pinger such as cron-job.org on /health) and from then on keeps itself up.
"""

from __future__ import annotations

import logging
import os
import threading

import httpx

log = logging.getLogger(__name__)


def self_url(s) -> str:
    return (s.self_ping_url or os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")


class KeepAlive:
    def __init__(self, s):
        self.s, self.url = s, self_url(s)
        self.minutes = max(1.0, float(s.self_ping_minutes))
        self._stop = threading.Event()
        self.last_ok: bool | None = None

    def ping(self) -> bool:
        try:
            r = httpx.get(f"{self.url}/health", timeout=30)
            self.last_ok = r.status_code < 500
        except Exception as exc:  # a missed ping is harmless: the next one tries again
            log.info("self-ping failed: %s", exc)
            self.last_ok = False
        return bool(self.last_ok)

    def _loop(self) -> None:
        while not self._stop.wait(self.minutes * 60):
            self.ping()

    def start(self) -> bool:
        if not self.url or not self.s.self_ping_enabled:
            return False
        threading.Thread(target=self._loop, name="self-ping", daemon=True).start()
        log.info("self-ping: calling %s/health every %g minutes so the free plan doesn't sleep", self.url, self.minutes)
        return True

    def stop(self) -> None:
        self._stop.set()
