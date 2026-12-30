"""Upstox market data using the free, read-only Analytics Token (valid for one year).

Endpoints used (all GET):
  instruments file  https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz
  option chain      /v2/option/chain?instrument_key=..&expiry_date=YYYY-MM-DD
  candles           /v3/historical-candle/{key}/{unit}/{interval}/{to}/{from}
  LTP               /v3/market-quote/ltp?instrument_key=a,b,c
  charges           /v2/charges/brokerage?instrument_token=..&quantity=..&product=..&transaction_type=..&price=..

The Analytics Token cannot place orders, so this client is data-only by design.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from urllib.parse import quote

import httpx
import ijson
import pandas as pd

from ..config import Settings
from ..engine.corporate import fix_daily
from .base import IST, ChainSnapshot, Contract, OptionQuote, now_ist, today_ist

log = logging.getLogger(__name__)


class UpstoxError(RuntimeError):
    pass


class _RateLimiter:
    def __init__(self, per_second: float):
        self.min_gap = 1.0 / max(per_second, 0.5)
        self.lock = threading.Lock()
        self.last = 0.0

    def wait(self) -> None:
        with self.lock:
            gap = time.monotonic() - self.last
            if gap < self.min_gap:
                time.sleep(self.min_gap - gap)
            self.last = time.monotonic()


def _f(x, default: float = 0.0) -> float:
    try:
        return float(x) if x is not None else default
    except (TypeError, ValueError):
        return default


class UpstoxClient:
    name = "upstox"

    def __init__(self, settings: Settings):
        if not settings.upstox_analytics_token:
            raise UpstoxError("UPSTOX_ANALYTICS_TOKEN is not set")
        self.settings = settings
        self.http = httpx.Client(
            base_url=settings.upstox_base_url,
            headers={
                "Authorization": f"Bearer {settings.upstox_analytics_token}",
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(25.0, connect=10.0),
        )
        self.rate = _RateLimiter(settings.upstox_requests_per_second)
        self._contracts_day: date | None = None
        self._contracts: dict[str, list[Contract]] = {}
        self._contracts_lock = threading.Lock()
        self._charges_cache: dict[tuple, float] = {}

    # ------------------------------------------------------------------ http
    def _get(self, path: str, params: dict | None = None) -> dict:
        last_err: Exception | None = None
        for attempt in range(4):
            self.rate.wait()
            try:
                resp = self.http.get(path, params=params)
            except httpx.HTTPError as exc:
                last_err = exc
                time.sleep(0.6 * (attempt + 1))
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                last_err = UpstoxError(f"{resp.status_code} on {path}")
                time.sleep(1.0 * (attempt + 1))
                continue
            if resp.status_code >= 400:
                raise UpstoxError(f"Upstox {resp.status_code} on {path}: {resp.text[:300]}")
            body = resp.json()
            if body.get("status") not in (None, "success"):
                raise UpstoxError(f"Upstox error on {path}: {str(body)[:300]}")
            return body
        raise UpstoxError(f"Upstox request failed after retries: {last_err}")

    # ----------------------------------------------------------- instruments
    def _download_instruments(self) -> str:
        cache_dir = os.path.join(tempfile.gettempdir(), "fno_agent")
        os.makedirs(cache_dir, exist_ok=True)
        path = os.path.join(cache_dir, f"NSE-{today_ist().isoformat()}.json.gz")
        if os.path.exists(path) and os.path.getsize(path) > 1000:
            return path
        tmp = path + ".part"
        with httpx.stream("GET", self.settings.upstox_instruments_url, timeout=120, follow_redirects=True) as r:
            r.raise_for_status()
            with open(tmp, "wb") as fh:
                for chunk in r.iter_bytes(1 << 16):
                    fh.write(chunk)
        os.replace(tmp, path)
        return path

    def contracts(self, symbols: list[str]) -> dict[str, list[Contract]]:
        wanted = {s.upper() for s in symbols}
        with self._contracts_lock:
            if self._contracts_day != today_ist() or not wanted.issubset(self._contracts.keys() | {"__none__"}):
                self._load_contracts(wanted | set(self._contracts.keys()))
        return {s: self._contracts.get(s, []) for s in wanted}

    def _load_contracts(self, wanted: set[str]) -> None:
        path = self._download_instruments()
        found: dict[str, list[Contract]] = {s: [] for s in wanted}
        with gzip.open(path, "rb") as fh:
            for item in ijson.items(fh, "item", use_float=True):
                seg = item.get("segment")
                if seg == "NSE_EQ" and item.get("instrument_type") == "EQ":
                    sym = str(item.get("trading_symbol", "")).upper()
                    if sym in wanted:  # cash stock, for BUY_STOCK suggestions
                        found[sym].append(Contract(
                            instrument_key=item["instrument_key"], trading_symbol=sym, underlying_symbol=sym,
                            underlying_key=item["instrument_key"], instrument_type="EQ", expiry=date(2099, 12, 31),
                            strike=None, lot_size=1, is_index=False))
                    continue
                if seg != "NSE_FO":
                    continue
                sym = str(item.get("underlying_symbol", "")).upper()
                if sym not in wanted:
                    continue
                itype = item.get("instrument_type")
                if itype not in ("CE", "PE", "FUT"):
                    continue
                try:
                    expiry = datetime.fromtimestamp(int(item["expiry"]) / 1000, tz=IST).date()
                except (KeyError, TypeError, ValueError):
                    continue
                found[sym].append(
                    Contract(
                        instrument_key=item["instrument_key"],
                        trading_symbol=item.get("trading_symbol", item["instrument_key"]),
                        underlying_symbol=sym,
                        underlying_key=item.get("underlying_key", ""),
                        instrument_type=itype,
                        expiry=expiry,
                        strike=_f(item.get("strike_price")) if itype != "FUT" else None,
                        lot_size=int(_f(item.get("lot_size"), 1)),
                        is_index=str(item.get("underlying_type", "")).upper() == "INDEX",
                    )
                )
        self._contracts = found
        self._contracts_day = today_ist()
        log.info("Loaded contracts for %s", {k: len(v) for k, v in found.items()})

    # ---------------------------------------------------------- option chain
    def option_chain(self, symbol: str, underlying_key: str, expiry: date) -> ChainSnapshot:
        body = self._get(
            "/v2/option/chain",
            params={"instrument_key": underlying_key, "expiry_date": expiry.isoformat()},
        )
        rows = body.get("data") or []
        quotes: list[OptionQuote] = []
        spot = 0.0
        pcr = None
        for row in rows:
            spot = _f(row.get("underlying_spot_price"), spot)
            pcr = row.get("pcr", pcr)
            strike = _f(row.get("strike_price"))
            for side, kind in (("call_options", "CE"), ("put_options", "PE")):
                leg = row.get(side) or {}
                md = leg.get("market_data") or {}
                gk = leg.get("option_greeks") or {}
                if not leg.get("instrument_key"):
                    continue
                quotes.append(
                    OptionQuote(
                        instrument_key=leg["instrument_key"],
                        strike=strike,
                        option_type=kind,
                        ltp=_f(md.get("ltp")),
                        bid=_f(md.get("bid_price")),
                        ask=_f(md.get("ask_price")),
                        oi=_f(md.get("oi")),
                        prev_oi=_f(md.get("prev_oi")),
                        volume=_f(md.get("volume")),
                        close=_f(md.get("close_price")),
                        iv=_f(gk.get("iv"), 0.0) or None,
                        delta=gk.get("delta"),
                        gamma=gk.get("gamma"),
                        theta=gk.get("theta"),
                        vega=gk.get("vega"),
                        pop=gk.get("pop"),
                    )
                )
        return ChainSnapshot(
            underlying=symbol, underlying_key=underlying_key, expiry=expiry, spot=spot,
            ts=now_ist(), quotes=quotes, pcr=_f(pcr) if pcr is not None else None,
        )

    # --------------------------------------------------------------- candles
    def _candles(self, instrument_key: str, unit: str, interval: int, to_d: date, from_d: date) -> pd.DataFrame:
        key = quote(instrument_key, safe="")
        body = self._get(f"/v3/historical-candle/{key}/{unit}/{interval}/{to_d.isoformat()}/{from_d.isoformat()}")
        candles = (body.get("data") or {}).get("candles") or []
        if not candles:
            return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
        df = pd.DataFrame(candles).iloc[:, :6]
        df.columns = ["ts", "open", "high", "low", "close", "volume"]
        df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert("Asia/Kolkata")
        for c in ["open", "high", "low", "close", "volume"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        return df.sort_values("ts").drop_duplicates("ts").reset_index(drop=True)

    def daily_candles(self, instrument_key: str, years: int, symbol: str = "") -> pd.DataFrame:
        to_d = today_ist()
        from_d = to_d - timedelta(days=int(365.25 * min(years, 10)))
        return fix_daily(symbol, self._candles(instrument_key, "days", 1, to_d, from_d))  # splits and bonuses, from NSE

    def intraday_candles(self, instrument_key: str, start: datetime, end: datetime) -> pd.DataFrame:
        start_d = start.astimezone(IST).date()
        end_d = min(end.astimezone(IST).date(), today_ist())
        frames = []
        cursor = start_d
        while cursor <= end_d:  # the 15-minute unit allows one month per request
            chunk_end = min(cursor + timedelta(days=27), end_d)
            frames.append(self._candles(instrument_key, "minutes", 15, chunk_end, cursor))
            cursor = chunk_end + timedelta(days=1)
        if not frames:
            return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
        df = pd.concat(frames, ignore_index=True)
        mask = (df["ts"] >= pd.Timestamp(start).tz_convert("Asia/Kolkata")) & (
            df["ts"] <= pd.Timestamp(end).tz_convert("Asia/Kolkata")
        )
        return df[mask].reset_index(drop=True)

    # ------------------------------------------------------------------- LTP
    def ltp(self, instrument_keys: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        keys = [k for k in dict.fromkeys(instrument_keys) if k]
        for i in range(0, len(keys), 400):
            batch = keys[i : i + 400]
            body = self._get("/v3/market-quote/ltp", params={"instrument_key": ",".join(batch)})
            for value in (body.get("data") or {}).values():
                token = value.get("instrument_token")
                if token:
                    out[token] = _f(value.get("last_price"))
        return out

    # --------------------------------------------------------------- charges
    def charges(self, instrument_key: str, quantity: int, price: float, side: str) -> tuple[float, bool]:
        cache_key = (instrument_key, quantity, round(price, 1), side)
        if cache_key in self._charges_cache:
            return self._charges_cache[cache_key], False
        try:
            body = self._get(
                "/v2/charges/brokerage",
                params={
                    "instrument_token": instrument_key,
                    "quantity": int(quantity),
                    "product": self.settings.upstox_product,
                    "transaction_type": side.upper(),
                    "price": round(price, 2),
                },
            )
            total = _f(((body.get("data") or {}).get("charges") or {}).get("total"), -1)
            if total >= 0:
                self._charges_cache[cache_key] = total
                return total, False
        except UpstoxError as exc:
            log.warning("charges API failed, using estimate: %s", exc)
        s = self.settings
        return s.charges_fixed_per_order + price * quantity * s.charges_pct_turnover / 100, True

    def futures_margin(self, instrument_key: str, quantity: int, price: float) -> tuple[float, bool]:
        # The margin calculator is a POST endpoint and the Analytics Token is GET-only, so estimate.
        return price * quantity * self.settings.futures_margin_pct / 100, True


def dump_debug(obj) -> str:
    return json.dumps(obj, default=str)[:2000]
