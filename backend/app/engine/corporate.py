"""Splits and bonuses in daily price history, fixed with NSE's corporate-action data.

Broker history is usually not adjusted: on a 1:1 bonus the price halves overnight, and every backtest, ATR, level
and lesson sees a crash that never happened. NSE's bhavcopy MCP server lists corporate actions; this module reads
the split and bonus ones and back-adjusts the days before the ex-date (prices divided by the factor, volume
multiplied by it). Dividends are left alone: they move the price by a small amount.

A fix is applied only if the raw prices agree: the close before the ex-date divided by the open on it must be
within 35% of the factor. A misread action, or history the broker had already adjusted, is never applied, so the
fix can't make good data worse.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date, datetime, timedelta

import pandas as pd

log = logging.getLogger(__name__)

INDICES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX", "INDIAVIX"}
AGREE = 0.35            # raw overnight ratio must be within 35% of the factor
CACHE_SECONDS = 24 * 3600
FAIL_SECONDS = 3600
_TEXT_KEYS = ("purpose", "subject", "action", "desc", "detail", "remark", "type", "event", "ratio", "corp")
_DATE_FORMATS = ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%d-%B-%Y", "%Y%m%d", "%d-%b-%y")

_SPLIT = re.compile(r"(?:rs|re|inr|₹)\.?\s*([\d.]+)\s*/?-?.*?\bto\b\s*(?:rs|re|inr|₹)\.?\s*([\d.]+)", re.I | re.S)
_BONUS = re.compile(r"bonus\D{0,20}?(\d+)\s*[:]\s*(\d+)", re.I)


def parse_factor(text: str) -> float | None:
    """Price factor of one action: 2.0 = prices before the ex-date are halved. None for dividends and the rest."""
    t = (text or "").lower()
    if "bonus" in t:
        m = _BONUS.search(t)
        if m and int(m.group(2)) > 0:
            a, b = int(m.group(1)), int(m.group(2))  # a new shares for every b held
            return (a + b) / b
        return None
    if any(w in t for w in ("split", "sub-division", "subdivision", "sub division", "consolidat")):
        m = _SPLIT.search(t)
        if m:
            old, new = float(m.group(1)), float(m.group(2))
            if old > 0 and new > 0 and old != new:
                return old / new  # face value 10 -> 2: factor 5; consolidation 1 -> 10: factor 0.1
    return None


def _date(v) -> date | None:
    if isinstance(v, date):
        return v
    s = str(v or "").strip()[:20]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    try:
        return pd.to_datetime(s).date()
    except Exception:
        return None


def _records(payload) -> list[dict]:
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for v in payload.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
        return [payload]
    return []


def extract(payload) -> list[dict]:
    """[{"ex_date", "factor", "text"}] for the splits and bonuses in a corporate-actions reply, whatever its shape."""
    out = []
    for r in _records(payload):
        keys = {k.lower().replace("_", "").replace("-", ""): k for k in r}
        text = " ".join(str(r[k]) for lk, k in keys.items() if any(w in lk for w in _TEXT_KEYS) and r[k] is not None)
        ex = next((r[k] for lk, k in keys.items() if lk.startswith("ex") and "date" in lk), None)
        if ex is None:
            ex = next((r[k] for lk, k in keys.items() if "date" in lk and "record" not in lk and "announce" not in lk), None)
        d, f = _date(ex), parse_factor(text)
        if d and f:
            out.append({"ex_date": d, "factor": f, "text": text[:160].strip()})
    return sorted({a["ex_date"]: a for a in out}.values(), key=lambda a: a["ex_date"])


def adjust(df: pd.DataFrame, actions: list[dict]) -> tuple[pd.DataFrame, list[dict]]:
    """Back-adjusts prices (and volume) before each ex-date that the raw prices confirm. Returns (df, applied)."""
    if df is None or not len(df) or not actions:
        return df, []
    out = df.copy()
    days = pd.to_datetime(out["ts"]).dt.date
    applied = []
    for a in sorted(actions, key=lambda a: a["ex_date"], reverse=True):  # newest first: each check sees raw-scale prices
        before, on = out[days < a["ex_date"]], out[days >= a["ex_date"]]
        if not len(before) or not len(on):
            continue
        raw = float(before["close"].iloc[-1]) / float(on["open"].iloc[0])
        if abs(raw / a["factor"] - 1) > AGREE:
            log.info("corporate action %s on %s not applied: prices moved %.2fx, action says %.2fx",
                     a["text"], a["ex_date"], raw, a["factor"])
            continue
        mask = days < a["ex_date"]
        for c in ("open", "high", "low", "close"):
            out.loc[mask, c] = out.loc[mask, c].astype(float) / a["factor"]
        if "volume" in out:
            out.loc[mask, "volume"] = out.loc[mask, "volume"].astype(float) * a["factor"]
        applied.append({**a, "ex_date": a["ex_date"].isoformat(), "raw_ratio": round(raw, 3)})
    return out, applied


class CorporateActions:
    """Fetches and caches each symbol's corporate actions from NSE, and fixes daily candles with them."""

    def __init__(self, nse=None):
        self.nse = nse
        self._cache: dict[str, tuple[float, list[dict]]] = {}
        self.applied: dict[str, list[dict]] = {}  # symbol -> fixes applied (shown in My settings)
        self._lock = threading.Lock()

    def actions(self, symbol: str, years: int = 10) -> list[dict]:
        now = time.monotonic()
        hit = self._cache.get(symbol)
        if hit and now < hit[0]:  # cached until this time
            return hit[1]
        if self.nse is None or not self.nse.available("bhavcopy"):
            return []
        end = date.today()
        payload = self.nse.call("bhavcopy", "get_corporate_actions", symbol=symbol,
                                from_date=end - timedelta(days=int(365.25 * years)), to_date=end)
        acts = extract(payload) if payload is not None else []
        with self._lock:
            self._cache[symbol] = (now + (CACHE_SECONDS if payload is not None else FAIL_SECONDS), acts)
        return acts

    def fix(self, symbol: str, df: pd.DataFrame) -> pd.DataFrame:
        """Daily candles with splits and bonuses adjusted. Never raises; unchanged when NSE has nothing."""
        sym = (symbol or "").upper()
        if not sym or sym in INDICES or df is None or not len(df) or self.nse is None:
            return df
        try:
            acts = self.actions(sym)
            if not acts:
                return df
            out, applied = adjust(df, acts)
            if applied:
                with self._lock:
                    self.applied[sym] = applied
                log.info("adjusted %s history for %s", sym, ", ".join(f"{a['text']} ({a['ex_date']})" for a in applied))
            return out
        except Exception as exc:
            log.warning("corporate actions for %s failed: %s", sym, exc)
            return df


_SERVICE = CorporateActions()


def configure(nse) -> CorporateActions:
    _SERVICE.nse = nse
    return _SERVICE


def fix_daily(symbol: str, df: pd.DataFrame) -> pd.DataFrame:
    return _SERVICE.fix(symbol, df)


def service() -> CorporateActions:
    return _SERVICE
