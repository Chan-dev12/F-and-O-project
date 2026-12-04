"""Shared journal helpers (closing a trade is done by the API and by the trade manager)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..market.base import MarketData
from ..market.broker import split_spread_key, strategy_sign
from ..models import Trade, utcnow


def estimate_charges(md: MarketData, t: Trade, exit_price: float) -> float:
    if not t.instrument_key:
        return 0.0
    qty = t.lots * t.lot_size
    sign = strategy_sign(t.strategy)
    legs = split_spread_key(t.instrument_key)
    if legs:  # two legs, each bought/sold once in and once out (prices approximated)
        total = 0.0
        for leg in legs:
            total += md.charges(leg, qty, max(t.entry_price, 1.0), "BUY")[0]
            total += md.charges(leg, qty, max(exit_price, 1.0), "SELL")[0]
        return round(total, 2)
    c1, _ = md.charges(t.instrument_key, qty, t.entry_price, "SELL" if sign < 0 else "BUY")
    c2, _ = md.charges(t.instrument_key, qty, exit_price, "BUY" if sign < 0 else "SELL")
    return round(c1 + c2, 2)


def close_trade_row(db: Session, t: Trade, exit_price: float, reason: str, md: MarketData,
                    charges: float | None = None) -> Trade:
    qty = t.lots * t.lot_size
    sign = strategy_sign(t.strategy)
    charges = estimate_charges(md, t, exit_price) if charges is None else charges
    gross = sign * (exit_price - t.entry_price) * qty
    risk = abs(t.entry_price - (t.stop if t.stop is not None else t.entry_price * 0.7)) * qty
    t.exit_price, t.exit_time, t.exit_reason, t.status = exit_price, utcnow(), reason[:32], "closed"
    t.charges, t.pnl = charges, round(gross - charges, 2)
    t.r_multiple = round(t.pnl / risk, 3) if risk else None
    return t
