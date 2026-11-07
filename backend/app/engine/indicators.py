"""Technical indicators on numpy arrays / pandas Series (no TA library needed)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def atr(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 14) -> pd.Series:
    prev = close.shift(1)
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[pd.Series, pd.Series]:
    line = ema(close, fast) - ema(close, slow)
    return line, ema(line, signal)


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> tuple[pd.Series, pd.Series, pd.Series, pd.Series]:
    mid = sma(close, n)
    sd = close.rolling(n).std()
    upper, lower = mid + k * sd, mid - k * sd
    width = (upper - lower) / mid
    return mid, upper, lower, width


def supertrend(high: pd.Series, low: pd.Series, close: pd.Series, n: int = 10, mult: float = 3.0) -> np.ndarray:
    """Direction array: +1 up-trend, -1 down-trend."""
    a = atr(high, low, close, n).to_numpy()
    h, l, c = high.to_numpy(), low.to_numpy(), close.to_numpy()
    hl2 = (h + l) / 2
    upper_basic, lower_basic = hl2 + mult * a, hl2 - mult * a
    upper, lower = upper_basic.copy(), lower_basic.copy()
    direction = np.ones(len(c))
    for i in range(1, len(c)):
        upper[i] = upper_basic[i] if (upper_basic[i] < upper[i - 1] or c[i - 1] > upper[i - 1]) else upper[i - 1]
        lower[i] = lower_basic[i] if (lower_basic[i] > lower[i - 1] or c[i - 1] < lower[i - 1]) else lower[i - 1]
        if direction[i - 1] == 1:
            direction[i] = -1 if c[i] < lower[i] else 1
        else:
            direction[i] = 1 if c[i] > upper[i] else -1
    return direction


def hist_vol(close: pd.Series, n: int = 20) -> pd.Series:
    """Annualised close-to-close volatility (decimal)."""
    return np.log(close).diff().rolling(n).std() * np.sqrt(252)


def pct_rank_last(values: np.ndarray) -> float:
    """Percentile (0-100) of the last value within the array."""
    v = values[~np.isnan(values)]
    if len(v) < 2:
        return float("nan")
    return float((v[:-1] < v[-1]).mean() * 100)


def crossed_above(a: pd.Series, b: pd.Series) -> np.ndarray:
    return ((a > b) & (a.shift(1) <= b.shift(1))).fillna(False).to_numpy()


def crossed_below(a: pd.Series, b: pd.Series) -> np.ndarray:
    return ((a < b) & (a.shift(1) >= b.shift(1))).fillna(False).to_numpy()
