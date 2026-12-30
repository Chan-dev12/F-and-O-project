"""Angel One SmartAPI: market data AND your trading account, through the official smartapi-python SDK.

Free for Angel One clients. Login uses your client code + MPIN + a TOTP code that this module
generates from your TOTP secret, so no manual daily login is needed.

Data used
  instrument master  OpenAPIScripMaster.json (tokens, lot sizes, expiries; strikes are x100)
  quotes             getMarketData FULL/LTP (up to 50 tokens per call)
  candles            getCandleData (ONE_DAY up to ~2000 days per call, FIFTEEN_MINUTE ~200 days)
  option Greeks      optionGreek (live contracts only; computed locally if missing)
  OI build-up / PCR  oIBuildup, putCallRatio
Account used
  funds rmsLimit, positions position, holdings holding, margin getMarginApi, charges estimateCharges
Orders (only after preview + typed confirmation, and only from your registered static IP)
  placeOrder (LIMIT only), gttCreateRule (stop-loss)

Instrument keys inside this app look like "NSE|2885" (exchange|token).
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
import time
from datetime import date, datetime, timedelta

import httpx
import ijson
import pandas as pd

from ..config import Settings
from ..engine.corporate import fix_daily
from ..engine.pricing import bs_greeks, implied_vol
from .base import market_open, IST, ChainSnapshot, Contract, OptionQuote, now_ist, today_ist
from .broker import BrokerHolding, BrokerPosition, Funds, OrderLeg, OrderResult

log = logging.getLogger(__name__)

# Index spot symbols in the instrument master (exch NSE, instrumenttype AMXIDX) and known tokens.
INDEX_SPOT = {
    "NIFTY": ("Nifty 50", "99926000"),
    "BANKNIFTY": ("Nifty Bank", "99926009"),
    "FINNIFTY": ("Nifty Fin Service", "99926037"),
    "MIDCPNIFTY": ("NIFTY MID SELECT", "99926074"),
    "INDIAVIX": ("India VIX", "99926017"),
}
RELOGIN_CODES = {"AG8001", "AG8002", "AG8003", "AB1010", "AB8050", "AB8051"}


class AngelError(RuntimeError):
    pass


def _f(x, default: float = 0.0) -> float:
    try:
        return float(x) if x not in (None, "") else default
    except (TypeError, ValueError):
        return default


def split_key(key: str) -> tuple[str, str]:
    exch, _, token = key.partition("|")
    return exch, token


_MASTER: dict = {"day": None, "contracts": {}, "names": set(), "tsym": {}, "eq": {}}
_MASTER_LOCK = threading.Lock()


class _HistoryLimiter:
    """Angel One's candle API allows ~3 requests/second and ~180/minute PER ACCOUNT, across every caller.

    Debates, Analyze, the scanner and each user context all fetch candles, so the limit is shared process-wide.
    When it is exceeded Angel One answers with an empty body, which the SDK reports as
    "Couldn't parse the JSON response" - that was the data error on the Budget filter."""

    def __init__(self, per_second: float = 2.0, per_minute: int = 150):
        self.gap = 1.0 / per_second
        self.per_minute = per_minute
        self.lock = threading.Lock()
        self.last = 0.0
        self.window: list[float] = []

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            self.window = [t for t in self.window if now - t < 60]
            if len(self.window) >= self.per_minute:
                time.sleep(60 - (now - self.window[0]) + 0.05)
                now = time.monotonic()
                self.window = [t for t in self.window if now - t < 60]
            if now - self.last < self.gap:
                time.sleep(self.gap - (now - self.last))
            self.last = time.monotonic()
            self.window.append(self.last)


_HISTORY = _HistoryLimiter()
_RATE_LIMIT_HINTS = ("couldn't parse the json", "access rate", "too many requests", "exceeding", "rate limit")
_CANDLES: dict[tuple, pd.DataFrame] = {}
_QUOTES: dict[str, tuple] = {}  # instrument key -> (monotonic time, mode, row); shared by all users
_GREEKS: dict[tuple, tuple] = {}
_BUILDUP: dict[str, tuple] = {}  # (symbol, expiry) -> (time, greeks); shared by all users
_FULL_TTL = 8.0   # seconds a full quote (depth, OI) is reused while the market is open
_LTP_TTL = 2.0
# Angel One's published per-second limits (with a little headroom); other endpoints use ANGEL_REQUESTS_PER_SECOND
_METHOD_RPS = {"getMarketData": 8.0, "ltpData": 8.0, "optionGreek": 1.0, "oIBuildup": 1.0, "getCandleData": 2.5}


def _parse_master(path: str) -> dict:
    """Every NFO future/option grouped by underlying, plus the spot key of each underlying (one pass)."""
    index_names = {v[0].upper(): k for k, v in INDEX_SPOT.items()}
    eq: dict[str, str] = {}
    spot_idx: dict[str, str] = {}
    tsym: dict[str, str] = {}
    rows: list[dict] = []
    names: set[str] = set()
    with open(path, "rb") as fh:
        for it in ijson.items(fh, "item"):
            seg, itype = it.get("exch_seg"), it.get("instrumenttype", "")
            sym = str(it.get("symbol", ""))
            if seg == "NSE" and itype == "AMXIDX" and sym.upper() in index_names:
                spot_idx[index_names[sym.upper()]] = f"NSE|{it['token']}"
                tsym[f"NSE|{it['token']}"] = sym
            elif seg == "NSE" and sym.endswith("-EQ"):
                name = str(it.get("name", "")).upper()
                key = f"NSE|{it['token']}"
                eq.setdefault(name, key)
                tsym[key] = sym
            elif seg == "NFO" and itype in ("OPTSTK", "OPTIDX", "FUTSTK", "FUTIDX"):
                names.add(str(it.get("name", "")).upper())
                rows.append({k: it.get(k) for k in ("name", "expiry", "instrumenttype", "symbol", "token", "strike", "lotsize")})
    for k, (_, token) in INDEX_SPOT.items():  # fall back to well-known index tokens
        spot_idx.setdefault(k, f"NSE|{token}")
    spot = {**eq, **spot_idx}
    found: dict[str, list[Contract]] = {}
    for n in names:
        if n in eq and n not in INDEX_SPOT:
            found[n] = [Contract(instrument_key=eq[n], trading_symbol=n, underlying_symbol=n, underlying_key=eq[n],
                                 instrument_type="EQ", expiry=date(2099, 12, 31), strike=None, lot_size=1)]
        else:
            found[n] = []
    for it in rows:
        name = str(it["name"]).upper()
        try:
            expiry = datetime.strptime(str(it["expiry"]), "%d%b%Y").date()
        except ValueError:
            continue
        itype = it["instrumenttype"]
        sym = str(it["symbol"])
        kind = "FUT" if itype.startswith("FUT") else ("CE" if sym.endswith("CE") else "PE")
        key = f"NFO|{it['token']}"
        tsym[key] = sym
        found[name].append(Contract(
            instrument_key=key, trading_symbol=sym, underlying_symbol=name,
            underlying_key=spot.get(name, ""), instrument_type=kind, expiry=expiry,
            strike=_f(it.get("strike")) / 100 if kind != "FUT" else None,
            lot_size=int(_f(it.get("lotsize"), 1)), is_index=itype.endswith("IDX")))
    return {"contracts": found, "names": names, "tsym": tsym, "eq": eq}


class AngelOneClient:
    name = "angelone"
    live = True

    def __init__(self, settings: Settings, sdk_factory=None):
        if not settings.angel_configured:
            raise AngelError("Set ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_MPIN and ANGEL_TOTP_SECRET")
        self.s = settings
        self._sdk_factory = sdk_factory  # tests inject a fake SmartConnect
        self._api = None
        self._login_day: date | None = None
        self._lock = threading.RLock()
        self._last_call = 0.0
        self._min_gap = 1.0 / max(settings.angel_requests_per_second, 0.5)
        self._gap_lock = threading.Lock()
        self._last_by_method: dict[str, float] = {}
        self._master_day: date | None = None
        self._contracts: dict[str, list[Contract]] = {}
        self._fno_names: set[str] = set()
        self._tsym: dict[str, str] = {}  # instrument_key -> tradingsymbol
        self._greeks_cache: dict[tuple, tuple[float, dict]] = {}

    # ------------------------------------------------------------ session
    def _new_sdk(self):
        if self._sdk_factory:
            return self._sdk_factory(self.s.angel_api_key)
        from SmartApi import SmartConnect  # imported lazily: it calls out to the network on import

        return SmartConnect(api_key=self.s.angel_api_key)

    def _login(self) -> None:
        import pyotp

        api = self._new_sdk()
        totp = pyotp.TOTP(self.s.angel_totp_secret.replace(" ", "")).now()
        res = api.generateSession(self.s.angel_client_code, self.s.angel_mpin, totp)
        if not res or not res.get("status"):
            raise AngelError(f"Angel One login failed: {(res or {}).get('message', 'no response')}")
        self._api, self._login_day = api, today_ist()
        log.info("Angel One session started for %s", self.s.angel_client_code)

    def _sdk(self):
        with self._lock:
            # sessions end overnight, so log in again each trading day
            if self._api is None or self._login_day != today_ist():
                self._login()
            return self._api

    def _call(self, method: str, *args, retry: bool = True):
        # Each endpoint has its own Angel One limit, so quotes (10/s) are no longer held back to the slowest
        # endpoint's pace. The wait happens per method, outside the login lock.
        gap_needed = 1.0 / _METHOD_RPS.get(method, max(self.s.angel_requests_per_second, 0.5))
        with self._gap_lock:
            last = self._last_by_method.get(method, 0.0)
            wait = gap_needed - (time.monotonic() - last)
            self._last_by_method[method] = time.monotonic() + max(wait, 0.0)
        if wait > 0:
            time.sleep(wait)
        with self._lock:
            api = self._sdk()
        try:
            res = getattr(api, method)(*args)
        except Exception as exc:  # network errors bubble up from requests
            if retry:
                time.sleep(1.0)
                return self._call(method, *args, retry=False)
            raise AngelError(f"{method} failed: {exc}") from exc
        if isinstance(res, dict) and res.get("status") is False:
            if retry and res.get("errorcode") in RELOGIN_CODES:
                with self._lock:
                    self._api = None
                return self._call(method, *args, retry=False)
            raise AngelError(f"{method}: {res.get('message')} ({res.get('errorcode')})")
        return res

    # --------------------------------------------------- instrument master
    def _download_master(self) -> str:
        folder = os.path.join(tempfile.gettempdir(), "fno_agent")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"angel-master-{today_ist().isoformat()}.json")
        if os.path.exists(path) and os.path.getsize(path) > 1_000_000:
            return path
        with httpx.stream("GET", self.s.angel_instruments_url, timeout=180, follow_redirects=True) as r:
            r.raise_for_status()
            with open(path + ".part", "wb") as fh:
                for chunk in r.iter_bytes(1 << 16):
                    fh.write(chunk)
        os.replace(path + ".part", path)
        return path

    def load_master(self, symbols: list[str] | None = None, path: str | None = None) -> None:
        """Parse Angel One's instrument file ONCE per day for every F&O name, shared by all users.

        It used to be re-parsed (a ~40 MB file) whenever a new symbol was searched, which made the first search for
        each symbol take 10-30 seconds."""
        with _MASTER_LOCK:
            if _MASTER["day"] != today_ist() or path:
                _MASTER.update(_parse_master(path or self._download_master()))
                _MASTER["day"] = today_ist()
        self._master_day = _MASTER["day"]
        self._contracts = _MASTER["contracts"]
        self._fno_names = _MASTER["names"]
        self._tsym = _MASTER["tsym"]

    def contracts(self, symbols: list[str]) -> dict[str, list[Contract]]:
        wanted = [s.upper() for s in symbols]
        if self._master_day != today_ist() or _MASTER["day"] != today_ist():
            self.load_master()
        out = {}
        for s in wanted:
            cons = self._contracts.get(s)
            if cons is None and s in _MASTER["eq"]:  # a cash-only stock: just its spot
                k = _MASTER["eq"][s]
                cons = [Contract(instrument_key=k, trading_symbol=s, underlying_symbol=s, underlying_key=k,
                                 instrument_type="EQ", expiry=date(2099, 12, 31), strike=None, lot_size=1)]
            out[s] = cons or []
        return out

    def fno_symbols(self) -> list[str]:
        """Every underlying with NSE futures or options (for search suggestions)."""
        if not self._fno_names:
            self.contracts(["NIFTY"])
        return sorted(self._fno_names)

    def tradingsymbol(self, instrument_key: str) -> str:
        return self._tsym.get(instrument_key, instrument_key)

    def index_key(self, name: str) -> str:
        return f"NSE|{INDEX_SPOT[name][1]}"

    # --------------------------------------------------------------- quotes
    def quotes(self, keys: list[str], mode: str = "FULL") -> dict[str, dict]:
        """Quotes, served from a short shared cache when fresh (debates, Analyze, the scanner and auto watch all ask
        for the same option chains). FULL rows also answer LTP requests."""
        out: dict[str, dict] = {}
        now = time.monotonic()
        ttl = (_FULL_TTL if mode == "FULL" else _LTP_TTL) * (1 if market_open() else 30)
        need: list[str] = []
        for k in dict.fromkeys(keys):
            hit = _QUOTES.get(k)
            if hit and now - hit[0] < ttl and (mode != "FULL" or hit[1] == "FULL"):
                out[k] = hit[2]
            else:
                need.append(k)
        if need:
            fresh = self._fetch_quotes(need, mode)
            t = time.monotonic()
            for k, row in fresh.items():
                _QUOTES[k] = (t, mode, row)
            out.update(fresh)
            if len(_QUOTES) > 20000:
                _QUOTES.clear()
        return out

    def _fetch_quotes(self, keys: list[str], mode: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        by_exch: dict[str, list[str]] = {}
        for k in dict.fromkeys(keys):
            if "|" in k:
                e, t = split_key(k)
                by_exch.setdefault(e, []).append(t)
        for exch, tokens in by_exch.items():
            for i in range(0, len(tokens), 50):
                res = self._call("getMarketData", mode, {exch: tokens[i : i + 50]})
                for row in ((res or {}).get("data") or {}).get("fetched") or []:
                    out[f"{row.get('exchange', exch)}|{row.get('symbolToken')}"] = row
        return out

    def ltp(self, instrument_keys: list[str]) -> dict[str, float]:
        rows = self.quotes(instrument_keys, mode="LTP")
        return {k: _f(v.get("ltp")) for k, v in rows.items()}

    # --------------------------------------------------------------- candles
    def _candles(self, key: str, interval: str, start: datetime, end: datetime, max_days: int) -> pd.DataFrame:
        exch, token = split_key(key)
        frames, cursor = [], start
        while cursor <= end:
            chunk_end = min(cursor + timedelta(days=max_days), end)
            params = {"exchange": exch, "symboltoken": token, "interval": interval,
                      "fromdate": cursor.strftime("%Y-%m-%d %H:%M"), "todate": chunk_end.strftime("%Y-%m-%d %H:%M")}
            res = None
            for attempt in range(4):  # back off and retry when Angel One throttles us
                _HISTORY.wait()
                try:
                    res = self._call("getCandleData", params)
                    break
                except AngelError as exc:
                    if attempt == 3 or not any(h in str(exc).lower() for h in _RATE_LIMIT_HINTS):
                        raise
                    log.info("getCandleData throttled for %s (try %d): %s", key, attempt + 1, exc)
                    time.sleep(1.5 * (2 ** attempt))
            data = (res or {}).get("data") or []
            if data:
                frames.append(pd.DataFrame([r[:6] for r in data], columns=["ts", "open", "high", "low", "close", "volume"]))
            cursor = chunk_end + timedelta(minutes=1)
        if not frames:
            return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
        df = pd.concat(frames, ignore_index=True)
        df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert("Asia/Kolkata")
        for c in ("open", "high", "low", "close", "volume"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        return df.sort_values("ts").drop_duplicates("ts").reset_index(drop=True)

    def daily_candles(self, instrument_key: str, years: int, symbol: str = "") -> pd.DataFrame:
        """Completed daily candles. Cached for the day (shared by all users): history doesn't change intraday."""
        closed = now_ist().time() >= datetime.strptime("15:30", "%H:%M").time()
        key = (instrument_key, min(years, 10), today_ist(), closed)
        hit = _CANDLES.get(key)
        if hit is not None:
            return hit.copy()
        df = fix_daily(symbol, self._daily_candles(instrument_key, years))  # splits and bonuses, from NSE
        if len(df):
            if len(_CANDLES) > 400:
                _CANDLES.clear()
            _CANDLES[key] = df
        return df.copy()

    def _daily_candles(self, instrument_key: str, years: int) -> pd.DataFrame:
        end = now_ist().replace(tzinfo=None)
        start = (end - timedelta(days=int(365.25 * min(years, 10)))).replace(hour=9, minute=15)
        df = self._candles(instrument_key, "ONE_DAY", start, end, 1900)
        if len(df) and now_ist().time() < datetime.strptime("15:30", "%H:%M").time():
            df = df[df["ts"].dt.date < today_ist()].reset_index(drop=True)  # keep completed days only
        return df

    def intraday_candles(self, instrument_key: str, start: datetime, end: datetime) -> pd.DataFrame:
        s = start.astimezone(IST).replace(tzinfo=None)
        e = min(end, now_ist()).astimezone(IST).replace(tzinfo=None)
        return self._candles(instrument_key, "FIFTEEN_MINUTE", s, e, 180)

    # --------------------------------------------------------- option chain
    def _greeks(self, symbol: str, expiry: date) -> dict[tuple, dict]:
        cache_key = (symbol, expiry)
        hit = _GREEKS.get(cache_key)
        if hit and time.monotonic() - hit[0] < (120 if market_open() else 1800):
            return hit[1]
        out: dict[tuple, dict] = {}
        try:
            res = self._call("optionGreek", {"name": symbol, "expirydate": expiry.strftime("%d%b%Y").upper()}, retry=False)
            for g in (res or {}).get("data") or []:
                out[(round(_f(g.get("strikePrice")), 2), g.get("optionType"))] = g
        except AngelError as exc:  # weekly expiries and closed markets often return "No Data"
            log.info("optionGreek unavailable for %s %s: %s", symbol, expiry, exc)
        _GREEKS[cache_key] = (time.monotonic(), out)
        return out

    def option_chain(self, symbol: str, underlying_key: str, expiry: date, strikes_each_side: int = 15) -> ChainSnapshot:
        spot = self.ltp([underlying_key]).get(underlying_key, 0.0)
        opts = [c for c in self.contracts([symbol])[symbol] if c.expiry == expiry and c.instrument_type in ("CE", "PE")]
        strikes = sorted({c.strike for c in opts})
        if spot and strikes:
            atm_i = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))
            keep = set(strikes[max(atm_i - strikes_each_side, 0) : atm_i + strikes_each_side + 1])
            opts = [c for c in opts if c.strike in keep]
        quotes = self.quotes([c.instrument_key for c in opts], mode="FULL")
        greeks = self._greeks(symbol, expiry)
        t = max((datetime.combine(expiry, datetime.min.time(), IST) + timedelta(hours=15, minutes=30) - now_ist()).total_seconds()
                / (365 * 86400), 1 / 365 / 24)
        out: list[OptionQuote] = []
        for c in opts:
            q = quotes.get(c.instrument_key)
            if not q:
                continue
            depth = q.get("depth") or {}
            bid = _f(((depth.get("buy") or [{}])[0] or {}).get("price"))
            ask = _f(((depth.get("sell") or [{}])[0] or {}).get("price"))
            ltp = _f(q.get("ltp"))
            g = greeks.get((round(c.strike, 2), c.instrument_type))
            if g:
                iv, delta, gamma, theta, vega = (_f(g.get("impliedVolatility")), _f(g.get("delta")), _f(g.get("gamma")),
                                                 _f(g.get("theta")), _f(g.get("vega")))
            else:  # compute from the option's own price
                mid = (bid + ask) / 2 if bid > 0 and ask > 0 else ltp
                sigma = implied_vol(mid, spot, c.strike, t, self.s.risk_free_rate, c.instrument_type) if spot and mid else None
                gk = bs_greeks(spot, c.strike, t, self.s.risk_free_rate, sigma or 0.0, c.instrument_type) if sigma else {}
                iv = round(sigma * 100, 2) if sigma else None
                delta, gamma, theta, vega = gk.get("delta"), gk.get("gamma"), gk.get("theta"), gk.get("vega")
            out.append(OptionQuote(
                instrument_key=c.instrument_key, strike=c.strike, option_type=c.instrument_type, ltp=ltp, bid=bid, ask=ask,
                oi=_f(q.get("opnInterest")), prev_oi=0.0, volume=_f(q.get("tradeVolume")), close=_f(q.get("close")),
                iv=iv, delta=delta, gamma=gamma, theta=theta, vega=vega))
        return ChainSnapshot(underlying=symbol, underlying_key=underlying_key, expiry=expiry, spot=spot, ts=now_ist(), quotes=out)

    # ------------------------------------------------------ market breadth
    def oi_buildup(self) -> dict[str, str]:
        """Near-month futures OI build-up label per underlying (Long/Short build-up, covering, unwinding).
        Shared for 5 minutes: it is market-wide and takes four calls."""
        hit = _BUILDUP.get("v")
        if hit and time.monotonic() - hit[0] < 300:
            return dict(hit[1])
        labels = self._oi_buildup()
        if labels:
            _BUILDUP["v"] = (time.monotonic(), labels)
        return labels

    def _oi_buildup(self) -> dict[str, str]:
        labels: dict[str, str] = {}
        for datatype in ("Long Built Up", "Short Built Up", "Short Covering", "Long Unwinding"):
            try:
                res = self._call("oIBuildup", {"expirytype": "NEAR", "datatype": datatype}, retry=False)
            except AngelError:
                continue
            for row in (res or {}).get("data") or []:
                tsym = str(row.get("tradingSymbol", "")).upper()
                m = re.match(r"^(.+?)\d{2}[A-Z]{3}\d{2}FUT$", tsym)  # e.g. RELIANCE30DEC25FUT -> RELIANCE
                labels[m.group(1) if m else tsym] = datatype.lower().replace("built up", "build-up")
        return labels

    # ---------------------------------------------------- charges & margin
    def charges(self, instrument_key: str, quantity: int, price: float, side: str) -> tuple[float, bool]:
        exch, token = split_key(instrument_key)
        try:
            res = self._call("estimateCharges", {"orders": [{
                "product_type": "DELIVERY" if exch == "NSE" else "CARRYFORWARD", "transaction_type": side.upper(),
                "quantity": str(int(quantity)), "price": str(round(price, 2)), "exchange": exch,
                "symbol_name": self.tradingsymbol(instrument_key), "token": token}]}, retry=False)
            total = _f((((res or {}).get("data") or {}).get("summary") or {}).get("total_charges"), -1)
            if total >= 0:
                return total, False
        except AngelError as exc:
            log.info("charges estimate failed: %s", exc)
        return self.s.charges_fixed_per_order + price * quantity * self.s.charges_pct_turnover / 100, True

    def margin_for(self, legs: list[OrderLeg]) -> tuple[float, bool]:
        positions = []
        for leg in legs:
            exch, token = split_key(leg.instrument_key)
            positions.append({"exchange": exch, "qty": int(leg.quantity), "price": 0, "productType": leg.product,
                              "token": token, "tradeType": leg.side})
        try:
            res = self._call("getMarginApi", {"positions": positions}, retry=False)
            total = _f(((res or {}).get("data") or {}).get("totalMarginRequired"), -1)
            if total >= 0:
                return total, False
        except AngelError as exc:
            log.info("margin API failed: %s", exc)
        return sum(l.price * l.quantity for l in legs if l.side == "BUY"), True

    def futures_margin(self, instrument_key: str, quantity: int, price: float) -> tuple[float, bool]:
        leg = OrderLeg(instrument_key, self.tradingsymbol(instrument_key), "NFO", "BUY", quantity, price, "CARRYFORWARD")
        m, est = self.margin_for([leg])
        if est:
            return price * quantity * self.s.futures_margin_pct / 100, True
        return m, False

    # --------------------------------------------------------------- account
    def funds(self) -> Funds:
        d = (self._call("rmsLimit") or {}).get("data") or {}
        return Funds(available_cash=_f(d.get("availablecash")), net=_f(d.get("net")),
                     used_margin=_f(d.get("utiliseddebits")), m2m_realized=_f(d.get("m2mrealized")),
                     m2m_unrealized=_f(d.get("m2munrealized")), source="angelone")

    def positions(self) -> list[BrokerPosition]:
        out = []
        for p in (self._call("position") or {}).get("data") or []:
            qty = int(_f(p.get("netqty")))
            avg = _f(p.get("netprice")) or (_f(p.get("buyavgprice")) if qty > 0 else _f(p.get("sellavgprice")))
            out.append(BrokerPosition(
                instrument_key=f"{p.get('exchange')}|{p.get('symboltoken')}", tradingsymbol=p.get("tradingsymbol", ""),
                exchange=p.get("exchange", ""), product=p.get("producttype", ""), net_qty=qty, avg_price=avg,
                ltp=_f(p.get("ltp")), realized=_f(p.get("realised")), unrealized=_f(p.get("unrealised")),
                lot_size=int(_f(p.get("lotsize"), 1)) or 1, instrument_type=p.get("instrumenttype", ""),
                strike=_f(p.get("strikeprice")) or None, option_type=p.get("optiontype") or None,
                expiry=p.get("expirydate") or None, underlying=p.get("symbolname", "")))
        return out

    def holdings(self) -> list[BrokerHolding]:
        out = []
        for h in (self._call("holding") or {}).get("data") or []:
            out.append(BrokerHolding(tradingsymbol=h.get("tradingsymbol", ""), exchange=h.get("exchange", ""),
                                     quantity=int(_f(h.get("quantity"))), avg_price=_f(h.get("averageprice")),
                                     ltp=_f(h.get("ltp")), pnl=_f(h.get("profitandloss")),
                                     instrument_key=f"{h.get('exchange')}|{h.get('symboltoken')}"))
        return out

    def order_book(self) -> list[dict]:
        return list((self._call("orderBook") or {}).get("data") or [])

    def cancel_order(self, order_id: str) -> bool:
        try:
            self._call("cancelOrder", order_id, "NORMAL", retry=False)
            return True
        except AngelError as exc:
            log.warning("cancel order %s failed: %s", order_id, exc)
            return False

    def cancel_gtt(self, gtt_id: str, instrument_key: str) -> bool:
        exch, token = split_key(instrument_key)
        try:
            self._call("gttCancelRule", {"id": str(gtt_id), "symboltoken": token, "exchange": exch}, retry=False)
            return True
        except AngelError as exc:
            log.warning("cancel GTT %s failed: %s", gtt_id, exc)
            return False

    # ---------------------------------------------------------------- orders
    def place_legs(self, legs: list[OrderLeg]) -> OrderResult:
        """Places each leg as a LIMIT order (bought legs first so spreads get the hedge benefit)."""
        result = OrderResult(ok=True)
        for leg in sorted(legs, key=lambda l: 0 if l.side == "BUY" else 1):
            exch, token = split_key(leg.instrument_key)
            params = {"variety": "NORMAL", "tradingsymbol": self.tradingsymbol(leg.instrument_key), "symboltoken": token,
                      "transactiontype": leg.side, "exchange": exch, "ordertype": "LIMIT", "producttype": leg.product,
                      "duration": "DAY", "price": f"{leg.price:.2f}", "quantity": str(int(leg.quantity)),
                      "squareoff": "0", "stoploss": "0"}
            try:
                res = self._call("placeOrderFullResponse", params, retry=False)
                oid = ((res or {}).get("data") or {}).get("orderid")
                result.raw.append(res)
                if not oid:
                    raise AngelError(f"no order id returned: {res}")
                result.order_ids.append(str(oid))
            except AngelError as exc:
                result.ok = False
                result.message = (f"Leg {leg.side} {leg.tradingsymbol} failed: {exc}. "
                                  + ("Earlier legs WERE placed - check your Angel One order book now." if result.order_ids else ""))
                return result
        result.message = f"Placed {len(result.order_ids)} LIMIT order(s)."
        return result

    def create_stoploss_gtt(self, leg: OrderLeg, trigger: float, limit_price: float) -> str | None:
        exch, token = split_key(leg.instrument_key)
        params = {"tradingsymbol": self.tradingsymbol(leg.instrument_key), "symboltoken": token, "exchange": exch,
                  "producttype": leg.product, "transactiontype": "SELL" if leg.side == "BUY" else "BUY",
                  "price": f"{limit_price:.2f}", "qty": str(int(leg.quantity)), "disclosedqty": "0",
                  "triggerprice": f"{trigger:.2f}", "timeperiod": "365"}
        try:
            api = self._sdk()
            return str(api.gttCreateRule(params))
        except Exception as exc:  # GTT is a best-effort extra; the trade manager still watches the stop
            log.warning("GTT stop-loss failed: %s", exc)
            return None
