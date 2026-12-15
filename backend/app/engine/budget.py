"""Stage 1 - the budget filter. Runs before any agent.

For every contract it works out the cost of one lot, the loss at the default stop, and how many
lots fit BOTH your capital and your max loss. It also drops illiquid strikes, strikes with a delta
outside the band, and expiries too close or too far away. Every rejection is counted so the UI can
show why contracts were dropped.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from ..config import Settings
from ..market.base import ChainSnapshot, Contract, MarketData, market_open
from . import indicators as ind
from .labels import add_labels, option_label
from .sizing import Budget, size_option_buy, size_position
from .spreads import build_spread_fits


@dataclass
class FilterInputs:
    capital: float
    risk_pct: float
    tolerance_pct: float
    hold_days: int
    allow_index_options: bool = True
    allow_stock_options: bool = True
    allow_futures: bool = False
    allow_stocks: bool = True  # buy the stock itself (delivery), long only
    allow_spreads: bool = True  # defined-risk vertical spreads (debit and credit)
    target_r: float | None = None  # profit target as a multiple of the risk (None = settings.target_r)

    @property
    def budget(self) -> Budget:
        return Budget(self.capital, self.risk_pct, self.tolerance_pct)


@dataclass
class BudgetResult:
    symbol: str
    underlying_key: str
    spot: float
    is_index: bool
    fits: list[dict] = field(default_factory=list)
    rejects: Counter = field(default_factory=Counter)
    chains: dict[str, ChainSnapshot] = field(default_factory=dict)
    examined: int = 0
    closest: dict | None = None  # the cheapest-risk trade that did NOT fit (to say what budget would work)

    def near_miss(self, name: str, entry: float, lot_size: int, cost_per_lot: float, risk_per_lot: float, reason: str,
                  label: str | None = None):
        if risk_per_lot <= 0 or cost_per_lot <= 0:
            return
        if self.closest is None or risk_per_lot < self.closest["risk_per_lot"]:
            self.closest = {"symbol": self.symbol, "trading_symbol": name, "label": label or name, "entry": round(entry, 2),
                            "lot_size": lot_size, "cost_per_lot": round(cost_per_lot, 2), "risk_per_lot": round(risk_per_lot, 2),
                            "reason": reason}

    def summary(self, limit: int = 25) -> dict:
        return {"symbol": self.symbol, "spot": round(self.spot, 2), "examined": self.examined,
                "fits": len(self.fits), "rejects": dict(self.rejects.most_common()), "closest": self.closest,
                "fit_list": [fit_row(f) for f in self.fits[:limit]]}


def fit_row(f: dict) -> dict:
    """The few fields the UI needs to show one contract that fits the budget."""
    return {"instrument_key": f.get("instrument_key"), "trading_symbol": f.get("trading_symbol"), "label": f.get("label"),
            "kind": f.get("kind"),
            "strategy": f.get("strategy"), "strike": f.get("strike"), "expiry": f.get("expiry"), "dte": f.get("dte"),
            "entry": f.get("entry_price"), "lot_size": f.get("lot_size"), "lots": f.get("lots"),
            "cost_per_lot": f.get("cost_per_lot"), "risk_per_lot": f.get("risk_per_lot"),
            "capital_used": f.get("capital_used"), "max_loss": f.get("max_loss"), "delta": f.get("delta")}


def pick_expiries(contracts: list[Contract], today: date, s: Settings, hold: int) -> list[date]:
    exps = sorted({c.expiry for c in contracts if c.instrument_type in ("CE", "PE")})
    after_hold = [e for e in exps if (e - today).days >= s.min_dte and (e - today).days > hold + 1]
    good = [e for e in after_hold if (e - today).days <= s.max_dte]
    if not good:  # monthly stock options with a long hold: take the next expiry after the hold
        good = [e for e in after_hold if (e - today).days <= s.max_dte_fallback][:1]
    return good[: s.expiries_per_underlying]


def no_expiry_reason(contracts: list[Contract], today: date, hold: int) -> str:
    """Why no option expiry was usable, naming the nearest expiries so the user can see the clash."""
    exps = sorted({c.expiry for c in contracts if c.instrument_type in ("CE", "PE") and c.expiry >= today})
    if not exps:
        return "options: none listed"
    near = ", ".join(f"{e.day} {e:%b} ({(e - today).days} days)" for e in exps[:2])
    return f"options: no expiry suits a {hold}-day hold (next: {near})"


def run_budget_filter(md: MarketData, symbol: str, contracts: list[Contract], inp: FilterInputs,
                      s: Settings, today: date, candles: pd.DataFrame | None = None) -> BudgetResult:
    equity = [c for c in contracts if c.instrument_type == "EQ"]
    derivs = [c for c in contracts if c.instrument_type != "EQ"]
    if not contracts:
        return BudgetResult(symbol, "", 0.0, False, rejects=Counter({"symbol not found": 1}))
    ukey = derivs[0].underlying_key if derivs else equity[0].instrument_key
    is_index = derivs[0].is_index if derivs else False
    res = BudgetResult(symbol, ukey, 0.0, is_index)
    contracts = derivs
    budget = inp.budget
    if inp.allow_stocks and equity and not is_index and candles is not None and len(candles) > 30:
        eq = equity[0]
        px = md.ltp([eq.instrument_key]).get(eq.instrument_key) or float(candles["close"].iloc[-1])
        res.spot = px
        a = float(ind.atr(candles["high"], candles["low"], candles["close"], 14).iloc[-1])
        stop_dist = s.futures_stop_atr * a
        res.examined += 1
        sz = size_position(budget, px, stop_dist)  # one "lot" = one share
        if sz["lots"] >= 1:
            res.fits.append({
                "instrument_key": eq.instrument_key, "trading_symbol": f"{symbol} (cash)", "kind": "EQ",
                "strike": None, "expiry": None, "dte": None, "lot_size": 1, "entry_price": round(px, 2),
                "cost_per_lot": round(px, 2), "risk_per_lot": round(stop_dist, 2), "stop_distance": round(stop_dist, 2),
                # stop and target like every option fit, so cash stocks get "chance to hit target" too
                "strategy": "BUY_STOCK", "stop": round(px - stop_dist, 2),
                "target": round(px + (inp.target_r or s.target_r) * stop_dist, 2),
                "spread_pct": 0.0, "oi_lots": None, **sz,
            })
        else:
            res.rejects[f"stock: {sz['reason']}"] += 1
            res.near_miss(f"{symbol} (cash)", px, 1, px, stop_dist, sz["reason"])
    if not contracts:
        res.fits.sort(key=lambda f: f.get("spread_pct") or 0)
        add_labels(symbol, res.fits)
        return res
    allowed = inp.allow_index_options if is_index else inp.allow_stock_options
    by_key = {c.instrument_key: c for c in contracts}
    budget = inp.budget

    if allowed:
        expiries = pick_expiries(contracts, today, s, inp.hold_days)
        if not expiries:  # say so, instead of silently checking only the cash stock
            res.rejects[no_expiry_reason(contracts, today, inp.hold_days)] += 1
        for exp in expiries:
            chain = md.option_chain(symbol, ukey, exp)
            res.chains[exp.isoformat()] = chain
            res.spot = chain.spot or res.spot
            if not chain.quotes:
                res.rejects[f"options: no quotes for the {exp.day} {exp:%b} expiry"] += 1
            for q in chain.quotes:
                res.examined += 1
                c = by_key.get(q.instrument_key)
                if c is None:
                    res.rejects["not in contract list"] += 1
                    continue
                entry = q.ask if q.ask > 0 else q.ltp
                if entry <= 0:
                    res.rejects["no price"] += 1
                    continue
                delta = abs(q.delta or 0.0)
                if not (s.delta_min <= delta <= s.delta_max):
                    res.rejects["delta outside band"] += 1
                    continue
                oi_lots, vol_lots = q.oi / c.lot_size, q.volume / c.lot_size
                quiet = vol_lots == 0 and not market_open()  # no trades yet today (pre-open / weekend): OI decides
                if oi_lots < s.min_oi_lots or (vol_lots < s.min_volume_lots and not quiet):
                    res.rejects["illiquid (OI/volume)"] += 1
                    continue
                if q.spread_pct > s.max_spread_pct:
                    res.rejects["wide bid-ask spread"] += 1
                    continue
                stop = entry * (1 - s.option_stop_pct / 100)
                sz = size_option_buy(budget, entry, stop, c.lot_size)
                if sz["lots"] < 1:
                    res.rejects[sz["reason"]] += 1
                    res.near_miss(c.trading_symbol, entry, c.lot_size, entry * c.lot_size, (entry - stop) * c.lot_size, sz["reason"],
                                  label=option_label(symbol, exp, c.strike, c.instrument_type))
                    continue
                res.fits.append({
                    "instrument_key": q.instrument_key, "trading_symbol": c.trading_symbol, "kind": q.option_type,
                    "strike": q.strike, "expiry": exp.isoformat(), "dte": (exp - today).days,
                    "lot_size": c.lot_size, "entry_price": round(entry, 2), "bid": q.bid, "ask": q.ask, "ltp": q.ltp,
                    "iv": q.iv, "delta": q.delta, "theta": q.theta, "oi_lots": round(oi_lots, 1),
                    "volume_lots": round(vol_lots, 1), "spread_pct": round(q.spread_pct, 2),
                    "after_hours": not (q.bid > 0 and q.ask > 0),
                    "cost_per_lot": round(entry * c.lot_size, 2), "risk_per_lot": round((entry - stop) * c.lot_size, 2),
                    "stop": round(stop, 2), "target": round(entry + (inp.target_r or s.target_r) * (entry - stop), 2), **sz,
                })
            if s.enable_spreads and inp.allow_spreads:
                spreads = build_spread_fits(chain, by_key, budget, s, today, res.rejects)
                res.examined += 4
                res.fits.extend(spreads)
    else:
        res.rejects["options not allowed for this type"] += 1

    if inp.allow_futures and candles is not None and len(candles) > 30:
        futs = sorted([c for c in contracts if c.instrument_type == "FUT" and (c.expiry - today).days > inp.hold_days],
                      key=lambda c: c.expiry)
        if futs:
            fut = futs[0]
            px = md.ltp([fut.instrument_key]).get(fut.instrument_key) or res.spot
            a = float(ind.atr(candles["high"], candles["low"], candles["close"], 14).iloc[-1])
            stop_dist = s.futures_stop_atr * a
            margin, est = md.futures_margin(fut.instrument_key, fut.lot_size, px)
            res.examined += 1
            sz = size_position(budget, margin, stop_dist * fut.lot_size)
            if sz["lots"] >= 1:
                res.fits.append({
                    "instrument_key": fut.instrument_key, "trading_symbol": fut.trading_symbol, "kind": "FUT",
                    "strike": None, "expiry": fut.expiry.isoformat(), "dte": (fut.expiry - today).days,
                    "lot_size": fut.lot_size, "entry_price": round(px, 2), "cost_per_lot": round(margin, 2),
                    "risk_per_lot": round(stop_dist * fut.lot_size, 2), "stop_distance": round(stop_dist, 2),
                    "margin_is_estimate": est, "spread_pct": 0.0, **sz,
                })
            else:
                res.rejects[f"future: {sz['reason']}"] += 1
    res.fits.sort(key=lambda f: (-(f.get("oi_lots") or 0), f.get("spread_pct") or 0))
    add_labels(symbol, res.fits)
    return res
