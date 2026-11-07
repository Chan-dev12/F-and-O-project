"""Black-Scholes pricing, Greeks and implied volatility (no SciPy needed)."""

from __future__ import annotations

import math

SQRT2 = math.sqrt(2.0)


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT2))


def norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def _d1_d2(s: float, k: float, t: float, r: float, sigma: float) -> tuple[float, float]:
    vol_t = sigma * math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * sigma * sigma) * t) / vol_t
    return d1, d1 - vol_t


def bs_price(s: float, k: float, t: float, r: float, sigma: float, kind: str) -> float:
    """Option value. t in years, sigma as a decimal (0.18 = 18%). kind: CE or PE."""
    if s <= 0 or k <= 0:
        return 0.0
    if t <= 1e-6 or sigma <= 1e-6:
        intrinsic = s - k if kind == "CE" else k - s
        return max(intrinsic, 0.0)
    d1, d2 = _d1_d2(s, k, t, r, sigma)
    if kind == "CE":
        return s * norm_cdf(d1) - k * math.exp(-r * t) * norm_cdf(d2)
    return k * math.exp(-r * t) * norm_cdf(-d2) - s * norm_cdf(-d1)


def bs_greeks(s: float, k: float, t: float, r: float, sigma: float, kind: str) -> dict:
    """delta, gamma, theta (rupees per calendar day), vega (rupees per 1 vol point)."""
    if t <= 1e-6 or sigma <= 1e-6 or s <= 0 or k <= 0:
        itm = (s > k) if kind == "CE" else (s < k)
        return {"delta": (1.0 if itm else 0.0) * (1 if kind == "CE" else -1), "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    d1, d2 = _d1_d2(s, k, t, r, sigma)
    pdf = norm_pdf(d1)
    gamma = pdf / (s * sigma * math.sqrt(t))
    vega = s * pdf * math.sqrt(t) / 100.0
    if kind == "CE":
        delta = norm_cdf(d1)
        theta = (-s * pdf * sigma / (2 * math.sqrt(t)) - r * k * math.exp(-r * t) * norm_cdf(d2)) / 365.0
    else:
        delta = norm_cdf(d1) - 1.0
        theta = (-s * pdf * sigma / (2 * math.sqrt(t)) + r * k * math.exp(-r * t) * norm_cdf(-d2)) / 365.0
    return {"delta": delta, "gamma": gamma, "theta": theta, "vega": vega}


def implied_vol(price: float, s: float, k: float, t: float, r: float, kind: str) -> float | None:
    """Bisection IV solver. Returns a decimal (0.18) or None if no solution."""
    if price <= 0 or t <= 1e-6:
        return None
    intrinsic = max((s - k) if kind == "CE" else (k - s), 0.0)
    if price < intrinsic - 1e-6:
        return None
    lo, hi = 1e-4, 5.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if bs_price(s, k, t, r, mid, kind) > price:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-5:
            break
    return (lo + hi) / 2


def move_for_price(
    target_price: float, s: float, k: float, t_after: float, r: float, sigma: float, kind: str
) -> float | None:
    """Underlying % move (in the option's favour) needed for the option to be worth target_price
    after time passes (t_after = years left). Returns a positive % or None if unreachable within 50%."""
    sign = 1 if kind == "CE" else -1

    def value(pct: float) -> float:
        return bs_price(s * (1 + sign * pct / 100), k, max(t_after, 1e-6), r, sigma, kind)

    if value(0.0) >= target_price:
        return 0.0
    lo, hi = 0.0, 50.0
    if value(hi) < target_price:
        return None
    for _ in range(80):
        mid = (lo + hi) / 2
        if value(mid) >= target_price:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-4:
            break
    return hi
