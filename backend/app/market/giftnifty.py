"""GIFT Nifty: Nifty 50 futures traded on NSE IX (GIFT City) for about 21 hours a day.

Before 9:15 IST it is the earliest read on where Nifty may open. The implied gap compares it with
Nifty's last level; GIFT Nifty tracks the near-month future, so the gap includes a small futures
premium and is approximate.

Sources: a JSON feed you are allowed to use (GIFT_NIFTY_URL + GIFT_NIFTY_FIELD), polled every
minute, or a level typed into the app. Angel One's API has no NSE IX data.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

import httpx

from ..config import Settings
from ..db import session_scope
from ..models import MarketNote, utcnow
from .base import IST, now_ist

log = logging.getLogger(__name__)
KEY = "gift_nifty"
STALE_HOURS = 12


def dig(obj, path: str):
    for part in [p for p in path.split(".") if p]:
        obj = obj[int(part)] if isinstance(obj, list) else obj[part]
    return obj


class GiftNifty:
    def __init__(self, settings: Settings, default_ctx, http_get=None):
        self.s, self.ctx = settings, default_ctx
        self._get = http_get or (lambda url: httpx.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"}).json())
        self._stop = threading.Event()
        self.last_error: str | None = None

    # ------------------------------------------------------------- storage
    def _save(self, level: float, source: str, by: str | None = None) -> None:
        with session_scope() as db:
            row = db.get(MarketNote, KEY) or MarketNote(key=KEY)
            row.value = {"level": round(float(level), 2), "source": source, "by": by,
                         "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            row.updated_at = utcnow()
            db.merge(row)

    def set_manual(self, level: float, username: str) -> dict:
        self._save(level, "manual", username)
        return self.snapshot()

    def fetch(self) -> float | None:
        if not (self.s.gift_nifty_url and self.s.gift_nifty_field):
            return None
        try:
            level = float(str(dig(self._get(self.s.gift_nifty_url), self.s.gift_nifty_field)).replace(",", ""))
            if not 1000 < level < 200000:
                raise ValueError(f"unlikely level {level}")
            self._save(level, "feed")
            self.last_error = None
            return level
        except Exception as exc:
            self.last_error = f"GIFT Nifty feed: {exc}"
            log.info(self.last_error)
            return None

    # ------------------------------------------------------------- reading
    def nifty_reference(self) -> tuple[float | None, str]:
        try:
            md = self.ctx.md
            cons = md.contracts([self.s.index_symbol]).get(self.s.index_symbol) or []
            if not cons:
                return None, ""
            key = cons[0].underlying_key
            px = (self.ctx.live.snapshot([key]) or {}).get(key, {}).get("ltp")
            return (float(px), "Nifty now") if px else (None, "")
        except Exception as exc:
            log.info("Nifty reference unavailable: %s", exc)
            return None, ""

    def snapshot(self) -> dict:
        with session_scope() as db:
            row = db.get(MarketNote, KEY)
            v = dict(row.value) if row else {}
        out = {"level": v.get("level"), "source": v.get("source"), "by": v.get("by"), "as_of": v.get("as_of"),
               "stale": True, "nifty_ref": None, "nifty_ref_label": "", "implied_gap_pct": None,
               "feed_configured": bool(self.s.gift_nifty_url and self.s.gift_nifty_field), "error": self.last_error}
        if v.get("as_of"):
            age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(v["as_of"])).total_seconds() / 3600
            out["stale"] = age_h > STALE_HOURS
            out["as_of"] = datetime.fromisoformat(v["as_of"]).astimezone(IST).isoformat(timespec="minutes")
        ref, label = self.nifty_reference()
        out["nifty_ref"], out["nifty_ref_label"] = ref, label
        if ref and v.get("level"):
            out["implied_gap_pct"] = round((v["level"] / ref - 1) * 100, 2)
        return out

    def cue_for_agents(self) -> dict | None:
        snap = self.snapshot()
        ok = snap["level"] and not snap["stale"] and snap["implied_gap_pct"] is not None
        return snap if ok and abs(snap["implied_gap_pct"]) <= 5 else None  # a bigger "gap" is almost surely a typo or stale value

    # ------------------------------------------------------------- background
    def start(self) -> None:
        if self.s.gift_nifty_url and self.s.gift_nifty_field:
            threading.Thread(target=self._loop, name="gift-nifty", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.fetch()
            if self._stop.wait(max(self.s.gift_nifty_refresh_seconds, 15)):
                return


__all__ = ["GiftNifty", "dig", "now_ist"]
