"""Broker account interface (funds, positions, holdings, orders) and a paper broker for demo mode.

Real orders are never placed automatically. The API only places an order after the user has seen
a preview and typed the confirm phrase, and only when ORDERS_ENABLED=true.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from typing import Protocol

from ..config import Settings

SHORT_STRATEGIES = {"SHORT_FUT", "BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"}
SPREAD_STRATEGIES = {"BULL_CALL_SPREAD", "BEAR_PUT_SPREAD", "BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"}


def strategy_sign(strategy: str | None) -> int:
    """+1 when the position profits as its price rises, -1 when it profits as its price falls."""
    return -1 if strategy in SHORT_STRATEGIES else 1


def spread_key(first: str, second: str) -> str:
    """A spread's price = price(first) - price(second). Debit spreads: first = bought leg.
    Credit spreads: first = sold leg, so the price is the credit and the position is short."""
    return f"SPREAD:{first}:{second}"


def split_spread_key(key: str) -> tuple[str, str] | None:
    if not key.startswith("SPREAD:"):
        return None
    body = key[len("SPREAD:"):]
    # leg keys contain "|" but never ":" so a single split is safe
    first, _, second = body.partition(":")
    return (first, second) if first and second else None


@dataclass
class Funds:
    available_cash: float = 0.0
    net: float = 0.0
    used_margin: float = 0.0
    m2m_realized: float = 0.0
    m2m_unrealized: float = 0.0
    source: str = "paper"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BrokerPosition:
    instrument_key: str
    tradingsymbol: str
    exchange: str
    product: str
    net_qty: int
    avg_price: float
    ltp: float
    realized: float
    unrealized: float
    lot_size: int = 1
    instrument_type: str = ""
    strike: float | None = None
    option_type: str | None = None
    expiry: str | None = None
    underlying: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BrokerHolding:
    tradingsymbol: str
    exchange: str
    quantity: int
    avg_price: float
    ltp: float
    pnl: float
    instrument_key: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class OrderLeg:
    instrument_key: str
    tradingsymbol: str
    exchange: str
    side: str  # BUY | SELL
    quantity: int
    price: float
    product: str  # CARRYFORWARD | DELIVERY | INTRADAY
    order_type: str = "LIMIT"  # LIMIT only for API orders (market/IOC not allowed for algos)


@dataclass
class OrderResult:
    ok: bool
    order_ids: list[str] = field(default_factory=list)
    gtt_ids: list[str] = field(default_factory=list)
    message: str = ""
    raw: list = field(default_factory=list)
    paper: bool = False


class Broker(Protocol):
    name: str
    live: bool

    def funds(self) -> Funds: ...
    def positions(self) -> list[BrokerPosition]: ...
    def holdings(self) -> list[BrokerHolding]: ...
    def tradingsymbol(self, instrument_key: str) -> str: ...
    def place_legs(self, legs: list[OrderLeg]) -> OrderResult: ...
    def create_stoploss_gtt(self, leg: OrderLeg, trigger: float, limit_price: float) -> str | None: ...
    def order_book(self) -> list[dict]: ...
    def cancel_order(self, order_id: str) -> bool: ...
    def cancel_gtt(self, gtt_id: str, instrument_key: str) -> bool: ...
    def margin_for(self, legs: list[OrderLeg]) -> tuple[float, bool]: ...


class PaperBroker:
    """Demo / no-account mode: funds are a fixed paper balance; positions come from the journal."""

    name = "paper"
    live = False

    def __init__(self, settings: Settings, paper_capital: float = 500000.0):
        self.settings = settings
        self.paper_capital = paper_capital

    def funds(self) -> Funds:
        return Funds(available_cash=self.paper_capital, net=self.paper_capital, source="paper")

    def positions(self) -> list[BrokerPosition]:
        return []

    def holdings(self) -> list[BrokerHolding]:
        return []

    def tradingsymbol(self, instrument_key: str) -> str:
        return instrument_key

    def place_legs(self, legs: list[OrderLeg]) -> OrderResult:
        ids = [f"PAPER-{uuid.uuid4().hex[:8]}" for _ in legs]
        return OrderResult(ok=True, order_ids=ids, message="Paper order recorded (no real order sent).", paper=True)

    def create_stoploss_gtt(self, leg: OrderLeg, trigger: float, limit_price: float) -> str | None:
        return f"PAPER-GTT-{uuid.uuid4().hex[:6]}"

    def order_book(self) -> list[dict]:
        return []

    def cancel_order(self, order_id: str) -> bool:
        return True

    def cancel_gtt(self, gtt_id: str, instrument_key: str) -> bool:
        return True

    def margin_for(self, legs: list[OrderLeg]) -> tuple[float, bool]:
        # Rough paper estimate: premium paid on bought legs; sold legs are assumed hedged by the
        # bought leg, so callers add the spread's max loss separately.
        return sum(leg.price * leg.quantity for leg in legs if leg.side == "BUY"), True
