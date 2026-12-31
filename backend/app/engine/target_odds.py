"""Chance that a contract reaches YOUR target before its stop, within your holding days. No strategy needed.

For each symbol, 2,000 possible price paths are drawn from how the underlying has actually moved (recent and
1-year volatility blended; a small share of its 60-day trend as drift). Each contract's target and stop are turned
into the underlying price levels that would put the premium there (Black-Scholes at the window's midpoint, anchored
to today's market premium), and the paths are walked in order to see which level is touched first:

  target first  -> you book the target          stop first -> you take the planned loss
  neither       -> you exit at the end of the hold at whatever the premium is then

Expected profit per lot = average of those outcomes. These are estimates from past behaviour, not promises.
"""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd

from .pricing import bs_price

STEPS_PER_DAY = 5
N_PATHS = 1500


def _ncdf(x: np.ndarray) -> np.ndarray:
    """Standard normal CDF, vectorised (Abramowitz-Stegun 7.1.26, error < 2e-7)."""
    z = np.abs(x) / math.sqrt(2)
    t = 1 / (1 + 0.3275911 * z)
    y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * np.exp(-z * z)
    return 0.5 * (1 + np.sign(x) * y)


def _vec_bs(s: np.ndarray, k: float, t: float, r: float, sigma: float, kind: str) -> np.ndarray:
    s = np.asarray(s, dtype=float)
    if t <= 1e-6 or sigma <= 1e-6:
        return np.maximum(s - k if kind == "CE" else k - s, 0.0)
    v = sigma * math.sqrt(t)
    d1 = (np.log(s / k) + (r + 0.5 * sigma * sigma) * t) / v
    d2 = d1 - v
    disc = k * math.exp(-r * t)
    return s * _ncdf(d1) - disc * _ncdf(d2) if kind == "CE" else disc * _ncdf(-d2) - s * _ncdf(-d1)


def _vol_drift(candles: pd.DataFrame) -> tuple[float, float]:
    r = np.log(candles["close"].astype(float)).diff().dropna().to_numpy()
    if len(r) < 30:
        return 0.015, 0.0
    sd = 0.5 * float(np.std(r[-20:])) + 0.5 * float(np.std(r[-250:]))
    mu = 0.5 * float(np.mean(r[-60:]))  # only half the recent trend: trends fade
    return max(sd, 1e-4), float(np.clip(mu, -sd / 4, sd / 4))


def _paths(sd: float, mu: float, days: int, seed: int) -> np.ndarray:
    steps = max(days, 1) * STEPS_PER_DAY
    rng = np.random.default_rng(seed)
    z = rng.standard_normal((N_PATHS, steps))
    return np.cumsum(mu / STEPS_PER_DAY + sd / math.sqrt(STEPS_PER_DAY) * z, axis=1)  # log change of the underlying


def _solve(price_at, target: float, lo: float = -0.6, hi: float = 0.6) -> float | None:
    f_lo, f_hi = price_at(lo) - target, price_at(hi) - target
    if f_lo == 0:
        return lo
    if (f_lo > 0) == (f_hi > 0):
        return None
    for _ in range(50):
        mid = (lo + hi) / 2
        fm = price_at(mid) - target
        if (fm > 0) == (f_hi > 0):
            hi, f_hi = mid, fm
        else:
            lo, f_lo = mid, fm
    return (lo + hi) / 2


def _first_hit(paths: np.ndarray, level: float, up: bool) -> np.ndarray:
    hit = paths >= level if up else paths <= level
    idx = np.where(hit.any(axis=1), hit.argmax(axis=1), np.iinfo(np.int32).max)
    return idx


def target_odds(fits: list[dict], candles: pd.DataFrame, spot: float, hold_days: int, today: date,
                rate: float = 0.065, seed: int = 11) -> dict[str, dict]:
    """instrument_key -> {p_target, p_stop, p_time, exp_pnl_lot, reward_lot, risk_lot, move_to_target_pct}."""
    out: dict[str, dict] = {}
    if spot <= 0 or candles is None or len(candles) < 30:
        return out
    sd, mu = _vol_drift(candles)
    days = max(int(hold_days or 1), 1)
    paths = _paths(sd, mu, days, seed)
    end = paths[:, -1]
    for f in fits:
        entry, stop, target = f.get("entry_price"), f.get("stop"), f.get("target")
        kind, lot = f.get("kind"), f.get("lot_size") or 1
        if not entry or not stop or not target or kind not in ("CE", "PE", "FUT", "EQ"):
            continue
        if kind in ("CE", "PE"):
            k = float(f["strike"])
            exp = date.fromisoformat(str(f["expiry"])[:10])
            dte = max((exp - today).days, 0)
            iv = (f.get("iv") or 0) / 100 or sd * math.sqrt(252)
            t_now = max(dte, 0.25) / 365
            t_mid = max(dte - days / 2, 0.25) / 365
            t_end = max(dte - days, 0.05) / 365
            adj = entry - bs_price(spot, k, t_now, rate, iv, kind)  # market premium vs model

            def at(x, t=t_mid):
                return max(bs_price(spot * math.exp(x), k, t, rate, iv, kind) + adj, 0.05)

            x_t, x_s = _solve(at, target), _solve(at, stop)
            if x_t is None:
                continue
            up = kind == "CE"
            end_val = np.maximum(_vec_bs(spot * np.exp(end), k, t_end, rate, iv, kind) + adj, 0.05)
        else:
            sign = 1 if (f.get("strategy") or "") != "SHORT_FUT" else -1
            x_t = math.log(target / entry) if target > 0 else None
            x_s = math.log(stop / entry) if stop > 0 else None
            if x_t is None:
                continue
            up = sign > 0
            end_val = entry * np.exp(end)
        it = _first_hit(paths, x_t, up)
        is_ = _first_hit(paths, x_s, not up) if x_s is not None else np.full(N_PATHS, np.iinfo(np.int32).max)
        tgt = it < is_
        stp = (is_ < it)
        neither = ~(tgt | stp)
        sign = 1.0
        pnl = np.where(tgt, target - entry, np.where(stp, stop - entry, (end_val - entry)))
        if kind == "FUT" and (f.get("strategy") or "") == "SHORT_FUT":
            pnl = -pnl
            sign = -1.0
        out[f["instrument_key"]] = {
            "p_target": round(float(tgt.mean()), 3), "p_stop": round(float(stp.mean()), 3),
            "p_time": round(float(neither.mean()), 3),
            "exp_pnl_lot": round(float(pnl.mean()) * lot, 0),
            "reward_lot": round(abs(target - entry) * lot, 0), "risk_lot": round(abs(entry - stop) * lot, 0),
            "move_to_target_pct": round((math.exp(x_t) - 1) * 100, 2),
            "move_to_stop_pct": round((math.exp(x_s) - 1) * 100, 2) if x_s is not None else None,
            "daily_move_pct": round(sd * 100, 2),
        }
    return out


def rank_fits(per_symbol: dict[str, tuple[list[dict], dict[str, dict]]], debated: set[str], limit: int = 15,
              per_symbol_cap: int = 3) -> list[dict]:
    """Best contracts across symbols: highest chance of hitting the target first, then expected profit."""
    rows = []
    for sym, (fits, odds) in per_symbol.items():
        for f in fits:
            o = odds.get(f.get("instrument_key"))
            if not o:
                continue
            rows.append((sym, f, o))
    rows.sort(key=lambda r: (-r[2]["p_target"], -r[2]["exp_pnl_lot"]))
    out, seen = [], {}
    for sym, f, o in rows:
        if seen.get(sym, 0) >= per_symbol_cap:
            continue
        seen[sym] = seen.get(sym, 0) + 1
        out.append({"symbol": sym, "debated": sym in debated, "f": f, "odds": o})
        if len(out) >= limit:
            break
    return out
