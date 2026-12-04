"""Shared market-data types and the interface every data source implements."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Protocol

import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def market_open(now: datetime | None = None) -> bool:
    """NSE cash/F&O session, 9:15 to 15:30 IST on weekdays (exchange holidays ignored)."""
    n = (now or now_ist()).astimezone(IST)
    mins = n.hour * 60 + n.minute
    return n.weekday() < 5 and 555 <= mins < 930


AFTER_HOURS_SPREAD = 1.0  # nominal bid-ask % used when the order book is empty because the market is shut


def trading_days_between(start: date, end: date) -> int:
    """Weekdays strictly after `start` up to and including `end` (exchange holidays ignored)."""
    if end <= start:
        return 0
    days = pd.bdate_range(start + timedelta(days=1), end)
    return len(days)


def add_trading_days(start: date, n: int) -> date:
    return (pd.Timestamp(start) + pd.offsets.BDay(n)).date()


@dataclass
class Contract:
    instrument_key: str
    trading_symbol: str
    underlying_symbol: str
    underlying_key: str
    instrument_type: str  # CE | PE | FUT
    expiry: date
    strike: float | None
    lot_size: int
    is_index: bool = False


@dataclass
class OptionQuote:
    instrument_key: str
    strike: float
    option_type: str  # CE | PE
    ltp: float
    bid: float
    ask: float
    oi: float
    prev_oi: float
    volume: float
    close: float
    iv: float | None  # percent, e.g. 18.4
    delta: float | None
    gamma: float | None
    theta: float | None  # rupees per day
    vega: float | None
    pop: float | None = None

    @property
    def mid(self) -> float:
        if self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / 2
        return self.ltp

    @property
    def spread_pct(self) -> float:
        m = self.mid
        if self.bid > 0 and self.ask > 0 and m > 0:
            return (self.ask - self.bid) / m * 100
        if self.ltp > 0 and not market_open():
            # After hours the order book is empty, which is not the same as an illiquid strike:
            # judge it on OI/volume and the last traded price instead.
            return AFTER_HOURS_SPREAD
        return 100.0


@dataclass
class ChainSnapshot:
    underlying: str
    underlying_key: str
    expiry: date
    spot: float
    ts: datetime
    quotes: list[OptionQuote] = field(default_factory=list)
    pcr: float | None = None

    def atm_strike(self) -> float | None:
        strikes = sorted({q.strike for q in self.quotes})
        if not strikes:
            return None
        return min(strikes, key=lambda k: abs(k - self.spot))

    def quote(self, strike: float, option_type: str) -> OptionQuote | None:
        for q in self.quotes:
            if q.strike == strike and q.option_type == option_type:
                return q
        return None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["expiry"] = self.expiry.isoformat()
        d["ts"] = self.ts.isoformat()
        return d


class MarketData(Protocol):
    """Interface implemented by the Upstox client and the demo data source."""

    name: str

    def contracts(self, symbols: list[str]) -> dict[str, list[Contract]]:
        """F&O contracts per underlying symbol (lot size, expiry, strike)."""

    def option_chain(self, symbol: str, underlying_key: str, expiry: date) -> ChainSnapshot:
        """Live option chain for one expiry."""

    def daily_candles(self, instrument_key: str, years: int, symbol: str = "") -> pd.DataFrame:
        """Daily OHLCV candles, oldest first. Columns: ts, open, high, low, close, volume."""

    def ltp(self, instrument_keys: list[str]) -> dict[str, float]:
        """Last traded prices keyed by instrument key."""

    def charges(self, instrument_key: str, quantity: int, price: float, side: str) -> tuple[float, bool]:
        """(charges in rupees, is_estimate) for one order."""

    def futures_margin(self, instrument_key: str, quantity: int, price: float) -> tuple[float, bool]:
        """(margin in rupees, is_estimate) for one futures position."""

    def intraday_candles(self, instrument_key: str, start: datetime, end: datetime) -> pd.DataFrame:
        """15-minute candles between two times (used to score outcomes)."""
