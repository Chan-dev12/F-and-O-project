"""Synthetic market for testing the whole app without an Upstox token.

Everything here is made up: prices, lot sizes, option quotes. The UI shows a "Demo data" banner
whenever this source is active. The synthetic world is deterministic (same symbol and time give
the same price) and extends a few weeks into the future, so outcome scoring, lessons and the weekly
report can be tested end to end.
"""

from __future__ import annotations

import math
import zlib
from datetime import date, datetime, time, timedelta
from functools import lru_cache

import numpy as np
import pandas as pd

from ..config import Settings
from ..engine.pricing import bs_greeks, bs_price
from .base import IST, ChainSnapshot, Contract, OptionQuote, now_ist

DEMO_META: dict[str, dict] = {
    "NIFTY": {"price": 24500, "vol": 0.14, "lot": 75, "step": 50, "index": True, "weekly": True},
    "BANKNIFTY": {"price": 52000, "vol": 0.17, "lot": 35, "step": 100, "index": True, "weekly": False},
    "RELIANCE": {"price": 1400, "vol": 0.24, "lot": 500, "step": 10},
    "HDFCBANK": {"price": 1900, "vol": 0.20, "lot": 550, "step": 10},
    "ICICIBANK": {"price": 1350, "vol": 0.22, "lot": 700, "step": 10},
    "INFY": {"price": 1550, "vol": 0.26, "lot": 400, "step": 20},
    "TCS": {"price": 3200, "vol": 0.22, "lot": 175, "step": 20},
    "SBIN": {"price": 820, "vol": 0.27, "lot": 750, "step": 5},
    "AXISBANK": {"price": 1150, "vol": 0.26, "lot": 625, "step": 10},
    "LT": {"price": 3600, "vol": 0.24, "lot": 175, "step": 20},
    "BHARTIARTL": {"price": 1900, "vol": 0.22, "lot": 475, "step": 10},
    "ITC": {"price": 420, "vol": 0.20, "lot": 1600, "step": 2.5},
}
START = date(2015, 1, 1)
ANCHOR = date(2026, 1, 1)
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)
MINUTES = 375


def _seed(*parts) -> int:
    return zlib.crc32("|".join(str(p) for p in parts).encode()) & 0xFFFFFFFF


def meta(symbol: str) -> dict:
    base = DEMO_META.get(symbol.upper())
    if base:
        return {"index": False, "weekly": False, **base}
    rng = np.random.default_rng(_seed("meta", symbol))
    return {"price": float(rng.uniform(200, 3000)), "vol": float(rng.uniform(0.18, 0.32)),
            "lot": int(rng.choice([250, 500, 750, 1000])), "step": 10, "index": False, "weekly": False}


@lru_cache(maxsize=64)
def _series(symbol: str) -> pd.DataFrame:
    """Daily OHLCV from START until ~60 business days in the future (stable over time)."""
    m = meta(symbol)
    end = date.today() + timedelta(days=120)
    days = pd.bdate_range(START, end)
    n = len(days)
    rng = np.random.default_rng(_seed("series", symbol))
    drift = np.empty(n)
    i = 0
    while i < n:  # regimes: up-trend, down-trend, range
        length = int(rng.integers(20, 90))
        drift[i : i + length] = rng.choice([0.30, -0.22, 0.02, 0.10], p=[0.3, 0.25, 0.3, 0.15])
        i += length
    vol_noise = np.zeros(n)
    for t in range(1, n):  # volatility clustering
        vol_noise[t] = 0.94 * vol_noise[t - 1] + 0.25 * rng.normal()
    sigma = m["vol"] * np.exp(0.35 * vol_noise - 0.06)
    shocks = rng.standard_t(5, size=n) / math.sqrt(5 / 3)
    rets = (drift - 0.5 * sigma**2) / 252 + sigma / math.sqrt(252) * shocks
    close = np.exp(np.cumsum(rets))
    anchor_idx = int(np.searchsorted(days.values, np.datetime64(ANCHOR)))
    close = close * (m["price"] / close[min(anchor_idx, n - 1)])
    gap = rng.normal(0, 1, n) * sigma / math.sqrt(252) * 0.35
    open_ = np.empty(n)
    open_[0] = close[0]
    open_[1:] = close[:-1] * np.exp(gap[1:])
    span = np.abs(rng.normal(0, 1, (2, n))) * sigma / math.sqrt(252) * 0.6
    high = np.maximum(open_, close) * np.exp(span[0])
    low = np.minimum(open_, close) * np.exp(-span[1])
    volume = np.exp(rng.normal(14 if m["index"] else 13, 0.4, n))
    df = pd.DataFrame({"day": days.date, "open": open_, "high": high, "low": low, "close": close,
                       "volume": volume, "sigma": sigma})
    return df


def _day_row(symbol: str, d: date) -> pd.Series | None:
    df = _series(symbol)
    idx = df.index[df["day"] == d]
    return df.loc[idx[0]] if len(idx) else None


def _prev_row(symbol: str, d: date) -> pd.Series:
    df = _series(symbol)
    pos = int(np.searchsorted(df["day"].values, d)) - 1
    return df.iloc[max(pos, 0)]


def price_at(symbol: str, when: datetime) -> float:
    """Deterministic intraday price: a Brownian bridge from the day's open to its close."""
    when = when.astimezone(IST)
    row = _day_row(symbol, when.date())
    if row is None:  # weekend / holiday: last close
        return float(_prev_row(symbol, when.date())["close"])
    minute = (when.hour * 60 + when.minute) - (MARKET_OPEN.hour * 60 + MARKET_OPEN.minute)
    if minute <= 0:
        return float(row["open"]) if minute == 0 else float(_prev_row(symbol, when.date())["close"])
    minute = min(minute, MINUTES)
    rng = np.random.default_rng(_seed("intraday", symbol, when.date()))
    steps = rng.normal(0, 1, MINUTES)
    walk = np.concatenate([[0.0], np.cumsum(steps)])
    bridge = walk - np.arange(MINUTES + 1) / MINUTES * walk[-1]
    day_sigma = float(row["sigma"]) / math.sqrt(252)
    base = math.log(row["open"]) + (math.log(row["close"]) - math.log(row["open"])) * minute / MINUTES
    noise = bridge[minute] * day_sigma / math.sqrt(MINUTES) * 0.8
    return float(math.exp(base + noise))


def _last_completed_day(now: datetime) -> date:
    d = now.date()
    if now.time() < MARKET_CLOSE or d.weekday() >= 5:
        d = d - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _expiries(symbol: str, today: date) -> list[date]:
    m = meta(symbol)
    out: list[date] = []
    if m.get("weekly"):
        d = today
        while len(out) < 3:
            d += timedelta(days=1)
            if d.weekday() == 1:  # Tuesday
                out.append(d)
    month = date(today.year, today.month, 1)
    for _ in range(3):
        nxt = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        last = nxt - timedelta(days=1)
        while last.weekday() != 1:
            last -= timedelta(days=1)
        if last > today:
            out.append(last)
        month = nxt
    return sorted(set(out))


def _round_tick(x: float) -> float:
    return max(0.05, round(x * 20) / 20)


class DemoMarket:
    name = "demo"

    def __init__(self, settings: Settings):
        self.settings = settings

    # ------------------------------------------------------------- contracts
    def contracts(self, symbols: list[str]) -> dict[str, list[Contract]]:
        today = now_ist().date()
        out: dict[str, list[Contract]] = {}
        for sym in symbols:
            sym = sym.upper()
            m = meta(sym)
            ref = float(_prev_row(sym, today + timedelta(days=1))["close"])
            atm = round(ref / m["step"]) * m["step"]
            ukey = f"DEMO_IDX|{sym}" if m["index"] else f"DEMO_EQ|{sym}"
            items: list[Contract] = []
            if not m["index"]:
                items.append(Contract(instrument_key=ukey, trading_symbol=sym, underlying_symbol=sym, underlying_key=ukey,
                                      instrument_type="EQ", expiry=date(2099, 12, 31), strike=None, lot_size=1))
            for exp in _expiries(sym, today):
                tag = exp.strftime("%y%m%d")
                for i in range(-18, 19):
                    k = atm + i * m["step"]
                    for kind in ("CE", "PE"):
                        items.append(Contract(
                            instrument_key=f"DEMO|{sym}{tag}{k:g}{kind}",
                            trading_symbol=f"{sym} {k:g} {kind} {exp.strftime('%d %b %y').upper()}",
                            underlying_symbol=sym, underlying_key=ukey, instrument_type=kind,
                            expiry=exp, strike=float(k), lot_size=int(m["lot"]), is_index=m["index"]))
                if exp.day > 21:  # monthly expiry also has a future
                    items.append(Contract(
                        instrument_key=f"DEMO|{sym}{exp.strftime('%y%b').upper()}FUT",
                        trading_symbol=f"{sym} FUT {exp.strftime('%d %b %y').upper()}",
                        underlying_symbol=sym, underlying_key=ukey, instrument_type="FUT",
                        expiry=exp, strike=None, lot_size=int(m["lot"]), is_index=m["index"]))
            out[sym] = items
        return out

    def _symbol_from_key(self, key: str) -> str:
        if key.startswith(("DEMO_IDX|", "DEMO_EQ|")):
            return key.split("|", 1)[1]
        body = key.split("|", 1)[1]
        letters = ""
        for ch in body:
            if ch.isdigit():
                break
            letters += ch
        return letters

    def _base_iv(self, symbol: str, d: date) -> float:
        df = _series(symbol)
        pos = int(np.searchsorted(df["day"].values, d))
        window = df["close"].iloc[max(pos - 21, 1) : max(pos, 2)]
        hv = float(np.std(np.diff(np.log(window.values))) * math.sqrt(252)) if len(window) > 3 else meta(symbol)["vol"]
        premium = 1.0 + (_seed("ivp", symbol, d) % 30) / 100  # options trade 0-30% above realised vol
        return max(hv * premium, 0.08)

    # ---------------------------------------------------------- option chain
    def fno_symbols(self) -> list[str]:
        return sorted(DEMO_META)

    def option_chain(self, symbol: str, underlying_key: str, expiry: date, strikes_each_side: int = 18) -> ChainSnapshot:
        now = now_ist()
        spot = price_at(symbol, now)
        m = meta(symbol)
        base_iv = self._base_iv(symbol, now.date())
        expiry_dt = datetime.combine(expiry, MARKET_CLOSE, IST)
        t = max((expiry_dt - now).total_seconds() / (365 * 86400), 1 / 365 / 24)
        r = self.settings.risk_free_rate
        rng = np.random.default_rng(_seed("chain", symbol, expiry, now.strftime("%Y%m%d%H%M")))
        quotes: list[OptionQuote] = []
        for c in self.contracts([symbol])[symbol]:
            if c.instrument_type == "FUT" or c.expiry != expiry:
                continue
            k = c.strike or spot
            mny = math.log(k / spot)
            iv = base_iv * (1 + 25 * mny * mny + (0.6 * abs(mny) if (k < spot) else 0.0))
            fair = bs_price(spot, k, t, r, iv, c.instrument_type)
            g = bs_greeks(spot, k, t, r, iv, c.instrument_type)
            width = fair * (0.004 + 0.03 * min(abs(mny) * 10, 1.0)) * (1.0 if m["index"] else 1.6)
            width = max(width, 0.10)
            bid, ask = _round_tick(fair - width / 2), _round_tick(fair + width / 2)
            oi_lots = 4000 if m["index"] else 900
            oi = oi_lots * c.lot_size * math.exp(-((mny / 0.045) ** 2)) * rng.uniform(0.6, 1.4)
            vol = oi * rng.uniform(0.2, 0.9)
            quotes.append(OptionQuote(
                instrument_key=c.instrument_key, strike=k, option_type=c.instrument_type,
                ltp=_round_tick(fair), bid=bid, ask=ask, oi=round(oi), prev_oi=round(oi * rng.uniform(0.8, 1.1)),
                volume=round(vol), close=_round_tick(fair * rng.uniform(0.9, 1.1)), iv=round(iv * 100, 2),
                delta=round(g["delta"], 4), gamma=g["gamma"], theta=round(g["theta"], 3), vega=round(g["vega"], 3)))
        return ChainSnapshot(underlying=symbol, underlying_key=underlying_key, expiry=expiry, spot=spot,
                             ts=now, quotes=quotes, pcr=None)

    # --------------------------------------------------------------- candles
    def daily_candles(self, instrument_key: str, years: int, symbol: str = "") -> pd.DataFrame:
        sym = symbol or self._symbol_from_key(instrument_key)
        df = _series(sym)
        last = _last_completed_day(now_ist())
        start = last - timedelta(days=int(365.25 * years))
        part = df[(df["day"] >= start) & (df["day"] <= last)].copy()
        part["ts"] = pd.to_datetime(part["day"]).dt.tz_localize("Asia/Kolkata")
        return part[["ts", "open", "high", "low", "close", "volume"]].reset_index(drop=True)

    def intraday_candles(self, instrument_key: str, start: datetime, end: datetime) -> pd.DataFrame:
        """15-minute bars for an option, future or underlying (simulated, also into the future)."""
        sym = self._symbol_from_key(instrument_key)
        contract = None
        if instrument_key.startswith("DEMO|"):
            for c in self.contracts([sym])[sym]:
                if c.instrument_key == instrument_key:
                    contract = c
                    break
        start, end = start.astimezone(IST), end.astimezone(IST)
        iv = self._base_iv(sym, start.date())
        r = self.settings.risk_free_rate
        rows = []
        for d in pd.bdate_range(start.date(), end.date()):
            for slot in range(0, MINUTES, 15):
                ts = datetime.combine(d.date(), MARKET_OPEN, IST) + timedelta(minutes=slot)
                if ts < start - timedelta(minutes=15) or ts > end:
                    continue
                prices = []
                for off in (0, 5, 10, 15):
                    t_ = ts + timedelta(minutes=off)
                    s = price_at(sym, t_)
                    if contract is None or contract.instrument_type == "FUT":
                        prices.append(s)
                    else:
                        exp_dt = datetime.combine(contract.expiry, MARKET_CLOSE, IST)
                        tt = max((exp_dt - t_).total_seconds() / (365 * 86400), 0.0)
                        prices.append(bs_price(s, contract.strike, tt, r, iv, contract.instrument_type))
                rows.append({"ts": ts, "open": prices[0], "high": max(prices), "low": min(prices),
                             "close": prices[-1], "volume": 0.0})
        return pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])

    # ------------------------------------------------------------------- LTP
    def ltp(self, instrument_keys: list[str]) -> dict[str, float]:
        now = now_ist()
        out = {}
        for key in instrument_keys:
            sym = self._symbol_from_key(key)
            if not sym:
                continue
            if key.startswith(("DEMO_IDX|", "DEMO_EQ|")) or key.endswith("FUT"):
                out[key] = round(price_at(sym, now), 2)
                continue
            contract = next((c for c in self.contracts([sym])[sym] if c.instrument_key == key), None)
            if contract is None:
                continue
            chain = self.option_chain(sym, contract.underlying_key, contract.expiry)  # same model as the chain
            q = next((q for q in chain.quotes if q.instrument_key == key), None)
            if q:
                out[key] = q.ltp
        return out

    # ------------------------------------------------------- charges & margin
    def charges(self, instrument_key: str, quantity: int, price: float, side: str) -> tuple[float, bool]:
        s = self.settings
        return s.charges_fixed_per_order + price * quantity * s.charges_pct_turnover / 100, True

    def futures_margin(self, instrument_key: str, quantity: int, price: float) -> tuple[float, bool]:
        return price * quantity * self.settings.futures_margin_pct / 100, True
