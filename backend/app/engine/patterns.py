"""Chart-pattern strategies, learned from each stock's own past chart.

Three setups, each backtested like the others (signal at the close, entry next open, ATR stop):

* chart_patterns   - classic swing patterns: double bottom / double top and (inverse) head & shoulders,
                     traded on the close through the neckline.
* candle_patterns  - reversal candles after a short pullback: bullish / bearish engulfing, hammer / shooting star.
* pattern_match    - "has this chart shape happened before?": the last 20 closes are compared with every
                     earlier 20-day window of the same stock; if the closest look-alikes mostly went up (or down)
                     over the holding period, that is the signal.

Nothing here looks ahead: a swing point only counts once the bars that confirm it have closed, and
pattern_match only learns from past windows whose outcome was already known on the signal day.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PIVOT = 5          # bars on each side that confirm a swing high / low
MATCH_WINDOW = 20  # bars in a chart "shape"
MATCH_K = 20       # look-alikes used
MATCH_MIN_CORR = 0.80
MATCH_MIN_HIST = 250


# ------------------------------------------------------------------ swing points
def _pivots(high: np.ndarray, low: np.ndarray, k: int = PIVOT) -> tuple[list[int], list[int]]:
    n = len(high)
    highs, lows = [], []
    for i in range(k, n - k):
        h, l = high[i - k:i + k + 1], low[i - k:i + k + 1]
        if high[i] == h.max() and np.argmax(h) == k:
            highs.append(i)
        if low[i] == l.min() and np.argmin(l) == k:
            lows.append(i)
    return highs, lows


def _detect(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, list[dict]]:
    """Signals plus a list of pattern events (for explaining what the chart shows)."""
    h, l, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
    n = len(c)
    long_, short = np.zeros(n, bool), np.zeros(n, bool)
    events: list[dict] = []
    ph, pl = _pivots(h, l)
    tol = 0.03

    def trigger(level: float, start: int, end: int, up: bool) -> int | None:
        for t in range(start, min(end, n)):
            if (up and c[t] > level and c[t - 1] <= level) or (not up and c[t] < level and c[t - 1] >= level):
                return t
        return None

    # double bottom: two similar lows, a peak between, close breaks above the peak (neckline)
    for a, b in zip(pl, pl[1:]):
        if not (10 <= b - a <= 80) or abs(l[b] / l[a] - 1) > tol:
            continue
        mids = [p for p in ph if a < p < b]
        if not mids:
            continue
        peak = max(mids, key=lambda p: h[p])
        if h[peak] < max(l[a], l[b]) * 1.03:
            continue
        t = trigger(h[peak], b + PIVOT, b + PIVOT + 20, True)
        if t is not None:
            long_[t] = True
            events.append({"i": t, "pattern": "double bottom", "direction": "long", "neckline": round(float(h[peak]), 2)})
    # double top
    for a, b in zip(ph, ph[1:]):
        if not (10 <= b - a <= 80) or abs(h[b] / h[a] - 1) > tol:
            continue
        mids = [p for p in pl if a < p < b]
        if not mids:
            continue
        trough = min(mids, key=lambda p: l[p])
        if l[trough] > min(h[a], h[b]) * 0.97:
            continue
        t = trigger(l[trough], b + PIVOT, b + PIVOT + 20, False)
        if t is not None:
            short[t] = True
            events.append({"i": t, "pattern": "double top", "direction": "short", "neckline": round(float(l[trough]), 2)})
    # head & shoulders (top): three highs, middle the highest, shoulders similar; break of the lows between
    for a, b, d in zip(ph, ph[1:], ph[2:]):
        if not (h[b] > h[a] * 1.02 and h[b] > h[d] * 1.02 and abs(h[a] / h[d] - 1) <= tol and d - a <= 120):
            continue
        lows_between = [p for p in pl if a < p < d]
        if not lows_between:
            continue
        neck = min(l[p] for p in lows_between)
        t = trigger(neck, d + PIVOT, d + PIVOT + 20, False)
        if t is not None:
            short[t] = True
            events.append({"i": t, "pattern": "head and shoulders", "direction": "short", "neckline": round(float(neck), 2)})
    # inverse head & shoulders (bottom)
    for a, b, d in zip(pl, pl[1:], pl[2:]):
        if not (l[b] < l[a] * 0.98 and l[b] < l[d] * 0.98 and abs(l[a] / l[d] - 1) <= tol and d - a <= 120):
            continue
        highs_between = [p for p in ph if a < p < d]
        if not highs_between:
            continue
        neck = max(h[p] for p in highs_between)
        t = trigger(neck, d + PIVOT, d + PIVOT + 20, True)
        if t is not None:
            long_[t] = True
            events.append({"i": t, "pattern": "inverse head and shoulders", "direction": "long", "neckline": round(float(neck), 2)})
    return long_, short, events


def chart_patterns(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    long_, short, _ = _detect(df)
    return long_, short


# ------------------------------------------------------------------ candles
def _candles(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, list[str], list[str]]:
    o, h, l, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    n = len(c)
    body = np.abs(c - o)
    rng = np.maximum(h - l, 1e-9)
    upper = h - np.maximum(o, c)
    lower = np.minimum(o, c) - l
    prev_o, prev_c = np.roll(o, 1), np.roll(c, 1)
    c5 = np.roll(c, 5)
    down5 = c < c5 * 0.98  # a short pullback before a bullish reversal candle
    up5 = c > c5 * 1.02
    # compare against the pullback before today's candle
    down_before = np.roll(down5, 1)
    up_before = np.roll(up5, 1)
    bull_engulf = (c > o) & (prev_c < prev_o) & (c >= prev_o) & (o <= prev_c) & (body > np.abs(prev_c - prev_o))
    bear_engulf = (c < o) & (prev_c > prev_o) & (c <= prev_o) & (o >= prev_c) & (body > np.abs(prev_c - prev_o))
    hammer = (lower >= 2 * body) & (upper <= 0.3 * rng) & (body / rng >= 0.1)
    star = (upper >= 2 * body) & (lower <= 0.3 * rng) & (body / rng >= 0.1)
    long_ = down_before & (bull_engulf | hammer)
    short = up_before & (bear_engulf | star)
    long_[:6] = short[:6] = False
    lname = np.where(bull_engulf, "bullish engulfing", "hammer").tolist()
    sname = np.where(bear_engulf, "bearish engulfing", "shooting star").tolist()
    return long_, short, lname, sname


def candle_patterns(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    long_, short, _, _ = _candles(df)
    return long_, short


# ------------------------------------------------------------------ look-alike charts
def _shapes(close: np.ndarray, w: int = MATCH_WINDOW) -> np.ndarray:
    """Row j = z-scored closes of the window ending at bar j (NaN before there is a full window)."""
    n = len(close)
    out = np.full((n, w), np.nan)
    if n < w:
        return out
    win = np.lib.stride_tricks.sliding_window_view(close, w)
    z = (win - win.mean(axis=1, keepdims=True)) / (win.std(axis=1, keepdims=True) + 1e-12)
    out[w - 1:] = z
    return out


def match_at(close: np.ndarray, t: int, hold: int, shapes: np.ndarray | None = None) -> dict | None:
    """Compare the chart shape ending at bar t with every earlier shape whose outcome was known by t."""
    shapes = _shapes(close) if shapes is None else shapes
    last_known = t - hold  # windows ending here or earlier have a full holding-period outcome by bar t
    first = MATCH_WINDOW - 1
    if last_known - first < MATCH_MIN_HIST or not np.isfinite(shapes[t]).all():
        return None
    past = shapes[first:last_known + 1]
    corr = past @ shapes[t] / MATCH_WINDOW
    # skip windows that overlap today's own window (they look alike only because they share bars)
    corr[max(0, t - MATCH_WINDOW - first + 1):] = -1
    idx = np.argsort(-corr)[:MATCH_K]
    idx = idx[corr[idx] >= MATCH_MIN_CORR]
    if len(idx) < 8:
        return None
    ends = idx + first
    fwd = close[ends + hold] / close[ends] - 1
    return {"k": int(len(idx)), "avg_corr": float(corr[idx].mean()), "pct_up": float((fwd > 0).mean() * 100),
            "mean_fwd_pct": float(fwd.mean() * 100), "dates_idx": ends.tolist()}


def pattern_match(df: pd.DataFrame, hold: int = 5) -> tuple[np.ndarray, np.ndarray]:
    c = df["close"].to_numpy(float)
    n = len(c)
    long_, short = np.zeros(n, bool), np.zeros(n, bool)
    shapes = _shapes(c)
    for t in range(MATCH_WINDOW + MATCH_MIN_HIST + hold, n):
        m = match_at(c, t, hold, shapes)
        if not m:
            continue
        if m["pct_up"] >= 65 and m["mean_fwd_pct"] > 0:
            long_[t] = True
        elif m["pct_up"] <= 35 and m["mean_fwd_pct"] < 0:
            short[t] = True
    return long_, short


pattern_match.needs_hold = True  # type: ignore[attr-defined]


# ------------------------------------------------------------------ explanation for agents and the UI
def describe(df: pd.DataFrame, hold: int, lookback: int = 10) -> dict:
    """What the chart shows right now: recent classic/candle patterns and the look-alike history."""
    n = len(df)
    dates = df["ts"]
    _, _, events = _detect(df)
    recent = sorted([e for e in events if e["i"] >= n - lookback], key=lambda e: -e["i"])
    cl, cs, lname, sname = _candles(df)
    candles = [{"i": i, "pattern": lname[i], "direction": "long"} for i in range(max(0, n - 3), n) if cl[i]]
    candles += [{"i": i, "pattern": sname[i], "direction": "short"} for i in range(max(0, n - 3), n) if cs[i]]
    m = match_at(df["close"].to_numpy(float), n - 1, hold)
    out: dict = {"test_id": "context.patterns"}
    parts = []
    if recent:
        e = recent[0]
        ago = n - 1 - e["i"]
        out.update(chart_pattern=e["pattern"], chart_direction=e["direction"], neckline=e["neckline"],
                   chart_bars_ago=ago, chart_date=dates.iloc[e["i"]].date().isoformat())
        parts.append(f"{e['pattern']} breakout {'today' if ago == 0 else f'{ago} day(s) ago'} (neckline {e['neckline']})")
    if candles:
        e = max(candles, key=lambda e: e["i"])
        out.update(candle=e["pattern"], candle_direction=e["direction"])
        parts.append(f"{e['pattern']} candle")
    if m:
        out.update(lookalikes=m["k"], lookalike_corr=round(m["avg_corr"], 2), lookalike_pct_up=round(m["pct_up"], 1),
                   lookalike_mean_fwd_pct=round(m["mean_fwd_pct"], 2),
                   lookalike_dates=[dates.iloc[i].date().isoformat() for i in m["dates_idx"][:5]])
        parts.append(f"{m['k']} look-alike charts: {m['pct_up']:.0f}% rose over {hold} days (avg {m['mean_fwd_pct']:+.2f}%)")
    out["label"] = "; ".join(parts) if parts else "no clear pattern right now"
    return out
