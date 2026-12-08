"""Option-specific tests for each contract that passed the budget filter."""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd

from ..market.base import ChainSnapshot, trading_days_between
from . import indicators as ind
from .context import forward_excursions, forward_return_distribution
from .pricing import bs_price, move_for_price


def _r(x, nd=4):
    return round(float(x), nd) if x is not None and np.isfinite(x) else None


def implied_move(chain: ChainSnapshot, candles: pd.DataFrame, today: date) -> dict:
    """Move priced in by the ATM straddle vs. the stock's own history over the same number of days."""
    atm = chain.atm_strike()
    ce, pe = (chain.quote(atm, "CE"), chain.quote(atm, "PE")) if atm else (None, None)
    days = max(trading_days_between(today, chain.expiry), 1)
    out = {"test_id": f"option.implied_move.{chain.expiry.isoformat()}", "expiry": chain.expiry.isoformat(),
           "trading_days": days, "implied_move_pct": None, "hist_median_move_pct": None, "implied_move_percentile": None,
           "atm_iv": None}
    if not (ce and pe and chain.spot):
        return out
    straddle = ce.mid + pe.mid
    implied = straddle / chain.spot * 100
    hist = np.abs(forward_return_distribution(candles, days)) * 100
    out.update({
        "implied_move_pct": _r(implied, 2),
        "hist_median_move_pct": _r(float(np.median(hist)), 2) if len(hist) else None,
        "implied_move_percentile": _r(float((hist < implied).mean() * 100), 1) if len(hist) else None,
        "atm_iv": _r(((ce.iv or 0) + (pe.iv or 0)) / 2, 2) if (ce.iv and pe.iv) else None,
    })
    return out


def contract_tests(fit: dict, chain: ChainSnapshot, candles: pd.DataFrame, today: date, hold: int,
                   stop_pct: float, target_r: float, rate: float) -> dict:
    """Breakeven odds, odds of reaching the target within the hold, time decay, IV vs realised vol,
    and a what-if P&L grid for one option contract."""
    kind, strike, entry = fit["kind"], float(fit["strike"]), float(fit["entry_price"])
    spot, lot = chain.spot, int(fit["lot_size"])
    direction = 1 if kind == "CE" else -1
    days_to_exp = max(trading_days_between(today, chain.expiry), 1)
    cal_days = max((chain.expiry - today).days, 1)
    t_now = cal_days / 365
    hold = max(1, min(hold, days_to_exp - 1 if days_to_exp > 1 else 1))
    t_after = max(cal_days - hold * 7 / 5, 0.25) / 365
    iv = (fit.get("iv") or 0) / 100
    if iv <= 0:
        iv = float(ind.hist_vol(candles["close"], 20).iloc[-1])
    hv20 = float(ind.hist_vol(candles["close"], 20).iloc[-1])

    breakeven = strike + entry if kind == "CE" else strike - entry
    required = (breakeven / spot - 1) * 100 * direction
    rets = forward_return_distribution(candles, days_to_exp) * 100 * direction
    prob_be = float((rets >= required).mean()) if len(rets) else None

    stop_px = entry * (1 - stop_pct / 100)
    target_px = entry + target_r * (entry - stop_px)
    move_needed = move_for_price(target_px, spot, strike, t_after, rate, iv, kind)
    up, dn = forward_excursions(candles, hold)
    fav = (up if direction == 1 else -dn) * 100
    prob_target = float((fav >= move_needed).mean()) if (move_needed is not None and len(fav)) else 0.0
    theta = abs(float(fit.get("theta") or 0.0))
    theta_burn = theta * hold / entry * 100 if entry > 0 else None

    grid = []
    for mv in (-2.0, -1.0, 0.0, 1.0, 2.0):
        s2 = spot * (1 + mv / 100)
        same_iv = bs_price(s2, strike, t_after, rate, iv, kind)
        iv_drop = bs_price(s2, strike, t_after, rate, iv * 0.85, kind)
        grid.append({"move_pct": mv, "pnl_per_lot": round((same_iv - entry) * lot, 0),
                     "pnl_per_lot_iv_down": round((iv_drop - entry) * lot, 0)})

    return {
        "test_id": f"option.{fit['instrument_key']}",
        "instrument_key": fit["instrument_key"],
        "contract": fit["trading_symbol"],
        "label": fit.get("label") or fit["trading_symbol"],
        "kind": kind,
        "strike": strike,
        "expiry": chain.expiry.isoformat(),
        "entry": _r(entry, 2),
        "stop": _r(stop_px, 2),
        "target": _r(target_px, 2),
        "breakeven": _r(breakeven, 2),
        "required_move_pct": _r(required, 2),
        "hist_prob_breakeven": _r(prob_be, 3),
        "target_move_pct": _r(move_needed, 2) if move_needed is not None else None,
        "hist_prob_target": _r(prob_target, 3),
        "theta_burn_pct": _r(theta_burn, 2),
        "iv": _r(iv * 100, 2),
        "iv_hv_ratio": _r(iv / hv20, 3) if hv20 > 0 else None,
        "delta": _r(abs(float(fit.get("delta") or 0.0)), 3),
        "spread_pct": _r(fit.get("spread_pct"), 2),
        "oi_lots": _r(fit.get("oi_lots"), 0),
        "days_to_expiry": days_to_exp,
        "hold_days": hold,
        "lots": fit["lots"],
        "lot_size": lot,
        "max_loss": _r(fit["max_loss"], 0),
        "capital_used": _r(fit["capital_used"], 0),
        "what_if": grid,
    }


def contract_score(t: dict) -> float:
    """Ranks contracts of one direction: delta near 0.45, tight spread, decent odds, low decay."""
    s = 0.0
    s -= abs((t.get("delta") or 0) - 0.45) * 4
    s -= (t.get("spread_pct") or 10) * 0.15
    s += (t.get("hist_prob_target") or 0) * 3
    s += (t.get("hist_prob_breakeven") or 0) * 1.5
    s -= (t.get("theta_burn_pct") or 30) * 0.03
    s -= max((t.get("iv_hv_ratio") or 1) - 1.2, 0) * 2
    return round(s, 4)


def futures_tests(fit: dict, candles: pd.DataFrame, hold: int, direction: int) -> dict:
    up, dn = forward_excursions(candles, hold)
    stop_pct = fit["stop_distance"] / fit["entry_price"] * 100
    target_pct = stop_pct * 2
    fav = (up if direction == 1 else -dn) * 100
    adv = (-dn if direction == 1 else up) * 100
    return {
        "test_id": f"future.{fit['instrument_key']}",
        "instrument_key": fit["instrument_key"],
        "contract": fit["trading_symbol"],
        "label": fit.get("label") or fit["trading_symbol"],
        "kind": "FUT",
        "direction": "LONG" if direction == 1 else "SHORT",
        "entry": round(fit["entry_price"], 2),
        "stop_distance_pct": round(stop_pct, 2),
        "hist_prob_target": round(float((fav >= target_pct).mean()), 3) if len(fav) else None,
        "hist_prob_stop": round(float((adv >= stop_pct).mean()), 3) if len(adv) else None,
        "margin_per_lot": round(fit["cost_per_lot"], 0),
        "margin_is_estimate": fit.get("margin_is_estimate", True),
        "lots": fit["lots"],
        "lot_size": fit["lot_size"],
        "max_loss": round(fit["max_loss"], 0),
        "capital_used": round(fit["capital_used"], 0),
    }


def safe_math(x: float) -> float:
    return x if math.isfinite(x) else 0.0
