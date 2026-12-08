"""Vertical spreads: defined-risk ways to trade a direction with options.

Debit spreads (buy near the money, sell further out) cost less than a plain option buy and lose
less to time decay, in exchange for a capped profit:
    BULL_CALL_SPREAD (long view), BEAR_PUT_SPREAD (short view)
Credit spreads (sell an out-of-the-money option, buy one further out as insurance) collect premium
and win if the stock simply does not move hard against you. They suit expensive options
(IV well above realised volatility):
    BULL_PUT_SPREAD (long view), BEAR_CALL_SPREAD (short view)

Every spread is sized on its DEFINED worst case (the loss if both legs expire at their worst),
not on the planned stop, because gaps can jump straight past a stop.

Spread instrument keys are "SPREAD:<first>:<second>" with price = first - second
(debit spreads: first = bought leg; credit spreads: first = sold leg, so the price is the credit).
"""

from __future__ import annotations

from collections import Counter
from datetime import date

import numpy as np
import pandas as pd

from ..config import Settings
from ..market.base import ChainSnapshot, Contract, OptionQuote, trading_days_between
from ..market.broker import spread_key
from . import indicators as ind
from .context import forward_return_distribution
from .sizing import Budget, size_position

SPREAD_DEFS = {
    "BULL_CALL_SPREAD": {"type": "CE", "credit": False, "direction": "long", "label": "bull call spread"},
    "BEAR_PUT_SPREAD": {"type": "PE", "credit": False, "direction": "short", "label": "bear put spread"},
    "BULL_PUT_SPREAD": {"type": "PE", "credit": True, "direction": "long", "label": "bull put spread"},
    "BEAR_CALL_SPREAD": {"type": "CE", "credit": True, "direction": "short", "label": "bear call spread"},
}


def _r(x, nd=2):
    return round(float(x), nd) if x is not None and np.isfinite(x) else None


def _buy_px(q: OptionQuote) -> float:
    return q.ask if q.ask > 0 else q.ltp


def _sell_px(q: OptionQuote) -> float:
    return q.bid if q.bid > 0 else q.ltp


def straddle_move_pct(chain: ChainSnapshot) -> float | None:
    atm = chain.atm_strike()
    ce, pe = (chain.quote(atm, "CE"), chain.quote(atm, "PE")) if atm else (None, None)
    if not (ce and pe and chain.spot):
        return None
    return (ce.mid + pe.mid) / chain.spot * 100


def _liquid(q: OptionQuote, lot: int, s: Settings) -> bool:
    return q.oi / lot >= s.min_oi_lots * 0.5 and q.spread_pct <= s.max_spread_pct * 1.5 and _buy_px(q) > 0


def _nearest(qs: list[OptionQuote], target: float) -> OptionQuote:
    return min(qs, key=lambda q: abs(q.strike - target))


def leg_choices(chain: ChainSnapshot, strategy: str) -> list[tuple[OptionQuote, OptionQuote]]:
    """Candidate (bought leg, sold leg) pairs, widest (the intended structure) first.

    Debit: buy the at-the-money strike, sell a strike up to one implied move away.
    Credit: sell the ~0.30-delta out-of-the-money strike, buy a wing up to half an implied move further out.
    Narrower versions are kept as fallbacks so a smaller account can still use a spread.
    """
    d = SPREAD_DEFS[strategy]
    typ, spot = d["type"], chain.spot
    qs = sorted([q for q in chain.quotes if q.option_type == typ], key=lambda q: q.strike)
    if len(qs) < 4 or not spot:
        return []
    move = spot * max(straddle_move_pct(chain) or 0.0, 1.0) / 100
    up = typ == "CE"

    def beyond(k: float) -> list[OptionQuote]:
        out = [q for q in qs if (q.strike > k if up else q.strike < k)]
        return out if up else out[::-1]  # nearest first

    if not d["credit"]:
        buy = _nearest(qs, spot)
        far = beyond(buy.strike)
        limit = spot + move if up else spot - move
        sells = [q for q in far if (q.strike <= limit if up else q.strike >= limit)] or far[:1]
        return [(buy, q) for q in reversed(sells[:6])]
    otm = [q for q in qs if (q.strike > spot if up else q.strike < spot)]
    if not otm:
        return []
    with_delta = [q for q in otm if q.delta is not None]
    sell = (min(with_delta, key=lambda q: abs(abs(q.delta) - 0.30)) if with_delta
            else _nearest(otm, spot + 0.6 * move if up else spot - 0.6 * move))
    wings = beyond(sell.strike)
    limit = sell.strike + 0.5 * move if up else sell.strike - 0.5 * move
    buys = [q for q in wings if (q.strike <= limit if up else q.strike >= limit)] or wings[:1]
    return [(q, sell) for q in reversed(buys[:4])]


def build_spread_fits(chain: ChainSnapshot, contracts: dict[str, Contract], budget: Budget, s: Settings,
                      today: date, rejects: Counter) -> list[dict]:
    fits = []
    for strategy, d in SPREAD_DEFS.items():
        choices = leg_choices(chain, strategy)
        if not choices:
            rejects["spread: not enough strikes"] += 1
            continue
        why = "spread: prices do not make sense"
        for buy, sell in choices:
            fit, why = _spread_fit(chain, strategy, buy, sell, contracts, budget, s, today) or (None, why)
            if fit:
                fits.append(fit)
                break
        else:
            rejects[why] += 1
    return fits


def _spread_fit(chain: ChainSnapshot, strategy: str, buy: OptionQuote, sell: OptionQuote,
                contracts: dict[str, Contract], budget: Budget, s: Settings, today: date) -> tuple[dict | None, str]:
    d = SPREAD_DEFS[strategy]
    cb, cs = contracts.get(buy.instrument_key), contracts.get(sell.instrument_key)
    if cb is None or cs is None:
        return None, "spread: leg not in contract list"
    lot = cb.lot_size
    if not (_liquid(buy, lot, s) and _liquid(sell, lot, s)):
        return None, "spread: a leg is illiquid"
    width = abs(buy.strike - sell.strike)
    bpx, spx = _buy_px(buy), _sell_px(sell)
    credit = d["credit"]
    net = (spx - bpx) if credit else (bpx - spx)
    if net <= 0 or net >= width:
        return None, "spread: prices do not make sense"
    if credit:
        max_profit, max_loss = net, width - net
        target = net * (1 - s.credit_spread_target_pct / 100)
        stop = min(net * s.credit_spread_stop_mult, width)
        breakeven = sell.strike + net if d["type"] == "CE" else sell.strike - net
        cost_per_lot = width * lot  # margin estimate for a hedged short option
    else:
        max_profit, max_loss = width - net, net
        stop = net * (1 - s.debit_spread_stop_pct / 100)
        target = net + s.debit_spread_target_pct / 100 * (width - net)
        breakeven = buy.strike + net if d["type"] == "CE" else buy.strike - net
        cost_per_lot = net * lot
    sz = size_position(budget, cost_per_lot, max_loss * lot)
    if sz["lots"] < 1:
        return None, f"spread: {sz['reason']}"
    first, second = (sell, buy) if credit else (buy, sell)
    lo, hi = sorted([buy.strike, sell.strike])

    def g(q, name):
        return getattr(q, name) or 0.0

    return {
        "instrument_key": spread_key(first.instrument_key, second.instrument_key),
        "trading_symbol": f"{chain.underlying} {chain.expiry:%d%b} {lo:g}/{hi:g} {d['type']} {d['label']}",
        "kind": "SPREAD", "strategy": strategy, "direction": d["direction"], "credit": credit,
        "option_type": d["type"], "buy_strike": buy.strike, "sell_strike": sell.strike, "strike": sell.strike,
        "width": width, "expiry": chain.expiry.isoformat(), "dte": (chain.expiry - today).days, "spot": chain.spot,
        "lot_size": lot, "entry_price": round(net, 2), "stop": round(stop, 2), "target": round(target, 2),
        "max_profit_per_lot": round(max_profit * lot, 0), "max_loss_per_lot": round(max_loss * lot, 0),
        "breakeven": round(breakeven, 2), "cost_per_lot": round(cost_per_lot, 2),
        "risk_per_lot": round(max_loss * lot, 2), "margin_is_estimate": credit,
        "spread_pct": round(max(buy.spread_pct, sell.spread_pct), 2),
        "oi_lots": round(min(buy.oi, sell.oi) / lot, 1), "iv": sell.iv if credit else buy.iv,
        "net_delta": round((g(buy, "delta") - g(sell, "delta")) * lot, 2),
        "net_theta": round((g(buy, "theta") - g(sell, "theta")) * lot, 2),
        "net_vega": round((g(buy, "vega") - g(sell, "vega")) * lot, 2),
        "legs": [
            {"instrument_key": buy.instrument_key, "trading_symbol": cb.trading_symbol, "side": "BUY",
             "strike": buy.strike, "option_type": d["type"], "price": round(bpx, 2)},
            {"instrument_key": sell.instrument_key, "trading_symbol": cs.trading_symbol, "side": "SELL",
             "strike": sell.strike, "option_type": d["type"], "price": round(spx, 2)},
        ],
        **sz,
    }, ""


def _payoff_per_share(fit: dict, prices: np.ndarray) -> np.ndarray:
    """P&L per share at expiry for each underlying price (entry prices from the fit)."""
    total = np.zeros_like(prices, dtype=float)
    for leg in fit["legs"]:
        k = leg["strike"]
        intrinsic = np.maximum(prices - k, 0) if leg["option_type"] == "CE" else np.maximum(k - prices, 0)
        side = 1 if leg["side"] == "BUY" else -1
        total += side * (intrinsic - leg["price"])
    return total


def spread_tests(fit: dict, candles: pd.DataFrame, today: date, s: Settings) -> dict:
    """Odds and expected value of holding the spread to expiry, from this stock's own history."""
    expiry = date.fromisoformat(fit["expiry"])
    days = max(trading_days_between(today, expiry), 1)
    spot, lot = float(fit["spot"]), int(fit["lot_size"])
    rets = forward_return_distribution(candles, days)
    hv20 = float(ind.hist_vol(candles["close"], 20).iloc[-1])
    long_view = fit["direction"] == "long"
    profit_k = max(fit["buy_strike"], fit["sell_strike"]) if long_view else min(fit["buy_strike"], fit["sell_strike"])
    loss_k = min(fit["buy_strike"], fit["sell_strike"]) if long_view else max(fit["buy_strike"], fit["sell_strike"])
    out = {"test_id": f"spread.{fit['instrument_key']}", "instrument_key": fit["instrument_key"],
           "contract": fit["trading_symbol"], "label": fit.get("label") or fit["trading_symbol"],
           "kind": "SPREAD", "strategy": fit["strategy"], "credit": fit["credit"],
           "direction": fit["direction"], "expiry": fit["expiry"], "days_to_expiry": days, "entry": fit["entry_price"],
           "stop": fit["stop"], "target": fit["target"], "width": fit["width"], "breakeven": fit["breakeven"],
           "max_profit_per_lot": fit["max_profit_per_lot"], "max_loss_per_lot": fit["max_loss_per_lot"],
           "reward_risk": _r(abs(fit["target"] - fit["entry_price"]) / max(abs(fit["entry_price"] - fit["stop"]), 1e-9), 2),
           "required_move_pct": _r((fit["breakeven"] / spot - 1) * 100), "lots": fit["lots"], "lot_size": lot,
           "max_loss": fit["max_loss"], "capital_used": fit["capital_used"], "net_delta": fit["net_delta"],
           "net_theta": fit["net_theta"], "iv": fit.get("iv"),
           "iv_hv_ratio": _r((fit.get("iv") or 0) / 100 / hv20, 3) if hv20 > 0 and fit.get("iv") else None,
           "hist_prob_breakeven": None, "hist_prob_max_profit": None, "hist_prob_max_loss": None,
           "hist_ev_expiry_per_lot": None, "legs": fit["legs"]}
    if len(rets) == 0:
        return out
    final = spot * (1 + rets)
    pnl = _payoff_per_share(fit, final) * lot
    be = fit["breakeven"]
    out.update({
        "hist_prob_breakeven": _r(float((final >= be).mean() if long_view else (final <= be).mean()), 3),
        "hist_prob_max_profit": _r(float((final >= profit_k).mean() if long_view else (final <= profit_k).mean()), 3),
        "hist_prob_max_loss": _r(float((final <= loss_k).mean() if long_view else (final >= loss_k).mean()), 3),
        "hist_ev_expiry_per_lot": _r(float(pnl.mean()), 0),
    })
    return out


def spread_score(t: dict, prefer_credit: bool) -> float:
    s = (t.get("hist_ev_expiry_per_lot") or 0) / max(t.get("max_loss_per_lot") or 1, 1) * 4
    s += (t.get("hist_prob_breakeven") or 0) * 2
    s -= (t.get("hist_prob_max_loss") or 0) * 1.5
    if t["credit"] == prefer_credit:
        s += 0.5
    return round(s, 4)
