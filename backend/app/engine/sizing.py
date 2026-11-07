"""Position sizing: how many lots fit your capital AND your max loss."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class Budget:
    capital: float
    risk_pct: float  # max loss per trade, % of capital
    tolerance_pct: float = 0.0  # how far above your capital the cost may go

    @property
    def max_loss(self) -> float:
        return self.capital * self.risk_pct / 100

    @property
    def capital_ceiling(self) -> float:
        # The tolerance stretches the capital you may deploy, never the max loss.
        return self.capital * (1 + self.tolerance_pct / 100)


def size_position(budget: Budget, cost_per_lot: float, risk_per_lot: float) -> dict:
    """lots = the smaller of (max loss / risk per lot) and (capital ceiling / cost per lot)."""
    if cost_per_lot <= 0 or risk_per_lot <= 0:
        return {"lots": 0, "reason": "invalid price"}
    by_risk = math.floor(budget.max_loss / risk_per_lot + 1e-9)
    by_capital = math.floor(budget.capital_ceiling / cost_per_lot + 1e-9)
    lots = max(min(by_risk, by_capital), 0)
    reason = None
    if lots < 1:
        reason = "too risky for your max loss" if by_risk < 1 else "too expensive for your capital"
    return {
        "lots": lots,
        "lots_by_risk": by_risk,
        "lots_by_capital": by_capital,
        "capital_used": round(lots * cost_per_lot, 2),
        "max_loss": round(lots * risk_per_lot, 2),
        "reason": reason,
    }


def size_option_buy(budget: Budget, entry: float, stop: float, lot_size: int) -> dict:
    return size_position(budget, entry * lot_size, (entry - stop) * lot_size)
