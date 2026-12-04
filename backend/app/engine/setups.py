"""The entry setups Agent 1 tests on every underlying (each in both directions)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pandas as pd

from . import indicators as ind
from .patterns import candle_patterns, chart_patterns, pattern_match

SETUP_INFO: dict[str, dict] = {
    "ema_cross": {
        "name": "EMA 20/50 crossover", "family": "trend",
        "what": "Buys when the 20-day average price crosses above the 50-day average; sells short when it crosses below.",
        "use": "Catching the start of a new trend that lasts weeks. Works best in trending markets; gives many false signals when prices move sideways.",
        "rules": "Signal at the close, entry at next open, stop 1.5x ATR, target 2x the risk, exit after the holding period.",
    },
    "breakout_20d": {
        "name": "20-day breakout", "family": "breakout",
        "what": "Buys when the close breaks above the highest high of the last 20 days; shorts below the 20-day low.",
        "use": "Riding strong moves out of a range, often after news or results. Fails when breakouts quickly fall back (false breakouts).",
        "rules": "Signal at the close, entry at next open, stop 1.5x ATR, target 2x the risk, exit after the holding period.",
    },
    "rsi_reversal": {
        "name": "RSI reversal", "family": "mean reversion",
        "what": "Buys when RSI(14) climbs back above 30 after being oversold; shorts when it drops back below 70 after being overbought.",
        "use": "Buying dips and selling rallies inside a range. Dangerous in strong trends, where oversold can keep getting more oversold.",
        "rules": "Signal at the close, entry at next open, stop 1.5x ATR, target 2x the risk, exit after the holding period.",
    },
    "macd_trend": {
        "name": "MACD cross with trend filter", "family": "momentum",
        "what": "Buys when the MACD line crosses above its signal line while price is above the 50-day average (and the reverse for shorts).",
        "use": "Joining an existing trend after a pause. The trend filter avoids buying momentum against the bigger trend.",
        "rules": "Signal at the close, entry at next open, stop 1.5x ATR, target 2x the risk, exit after the holding period.",
    },
    "supertrend_flip": {
        "name": "Supertrend flip", "family": "trend",
        "what": "Supertrend (10, 3) is an ATR-based trailing line. A flip from below price to above (or the reverse) marks a trend change.",
        "use": "Clear trend-change signals with a built-in volatility buffer. Lags at turning points and whipsaws in choppy markets.",
        "rules": "Signal at the close, entry at next open, stop 1.5x ATR, target 2x the risk, exit after the holding period.",
    },
    "squeeze_breakout": {
        "name": "Bollinger squeeze breakout", "family": "volatility",
        "what": "Waits for the Bollinger Bands to get unusually narrow (a quiet period), then trades the first close outside the bands.",
        "use": "Quiet markets often come before big moves. Useful before events, but the first break can be a fake-out.",
        "rules": "Squeeze = band width within 10% of its 120-day low in the last 5 days. Same entry, stop and target rules as the others.",
    },
    "chart_patterns": {
        "name": "Classic chart patterns", "family": "chart pattern",
        "what": "Finds double bottoms / double tops and (inverse) head and shoulders from the stock's swing highs and lows, and trades the close through the neckline.",
        "use": "Catching a reversal once the pattern is confirmed. Tested on this stock's own past chart, so you see how often its patterns actually worked.",
        "rules": "Swing point = highest/lowest of 11 bars, counted only after 5 bars confirm it. Lows (or highs) within 3%; neckline break within 20 bars. Same entry, stop and target rules as the others.",
    },
    "candle_patterns": {
        "name": "Reversal candles", "family": "chart pattern",
        "what": "Bullish engulfing or hammer after a 2%+ five-day pullback (buy); bearish engulfing or shooting star after a 2%+ rally (short).",
        "use": "Short-term turning points after a quick move. Single candles are noisy, so only the stock's own track record decides if they count.",
        "rules": "Signal at the close of the pattern candle, entry at next open, stop 1.5x ATR, target 2x the risk.",
    },
    "pattern_match": {
        "name": "Look-alike past charts", "family": "chart pattern",
        "what": "Compares the shape of the last 20 closes with every earlier 20-day stretch of this stock and finds the closest look-alikes (correlation 0.8 or more).",
        "use": "\"This chart has happened before\": buys when at least 65% of the look-alikes rose over your holding period, shorts when at most 35% did.",
        "rules": "Needs 8+ look-alikes from at least 250 earlier bars; only past windows whose outcome was already known are used (no peeking).",
    },
}

# Plain-English help for every other test, shown behind the (i) buttons in the UI.
TEST_INFO: dict[str, dict] = {
    "context.trend": {"name": "Trend", "what": "Compares the price with its 50- and 200-day averages and the slope of the 50-day average.",
                      "use": "Trades that go with the bigger trend usually have better odds."},
    "context.volatility": {"name": "Volatility", "what": "Recent volatility (HV20) and where it ranks in the last year; IV percentile once 60 days of IV history are logged.",
                           "use": "High volatility means bigger swings: smaller size, wider stops, pricier options."},
    "context.gaps": {"name": "Gap risk", "what": "How often the stock opened more than 1% away from the previous close in the last year, and the worst gap.",
                     "use": "Overnight gaps can jump straight past your stop when you hold positions overnight."},
    "context.relative": {"name": "Relative strength", "what": "The stock's 20-day return minus Nifty's 20-day return.",
                         "use": "Buying a stock that is beating the index (or shorting one that lags) adds a tailwind."},
    "context.patterns": {"name": "Chart patterns now", "what": "Any double bottom/top or head and shoulders breakout in the last 10 days, a reversal candle in the last 3 days, and what the closest look-alike past charts did next.",
                         "use": "Reads today's chart the way a chartist would, but backed by this stock's own history."},
    "similar_days": {"name": "Similar past days", "what": "Finds the 25 past days that looked most like today (trend, RSI, volatility, distance from the 20-day high) and shows what happened next.",
                     "use": "A quick history check: did similar situations usually go up or down over your holding period?"},
    "option.implied_move": {"name": "Implied vs historical move", "what": "The move the ATM straddle is pricing in by expiry, compared with the stock's real moves over the same number of days.",
                            "use": "If options price a bigger move than usually happens, buyers are overpaying."},
    "option.contract": {"name": "Option contract tests", "what": "Odds of finishing past breakeven, odds of hitting the target within the hold, time decay over the hold, IV vs realised volatility, and a what-if P&L grid.",
                        "use": "Checks whether this specific strike and expiry give the idea a fair chance."},
    "oi": {"name": "Open interest (OI)", "what": "Where option writers sit: PCR (put OI / call OI), max pain (the expiry price where option buyers collect least), the call wall (most call OI above spot) and put wall (most put OI below spot), fresh OI added today, and the futures build-up from Angel One.",
           "use": "Walls often act as resistance and support; a long trade straight into a big call wall needs a reason. It reads crowd positioning, not the future.",
           "rules": "Bias score: +1 for PCR 1.0-1.6, +1 if fresh put writing beats call writing, +1 for long build-up or short covering; the opposite subtracts. Capped at plus or minus 2."},
    "spread": {"name": "Vertical spreads", "what": "Two options of the same expiry. Debit spread (bull call / bear put): buy near the money, sell further out; cheaper and less time decay than a plain buy, profit capped. Credit spread (bull put / bear call): sell an out-of-the-money option, buy one further out as insurance; wins if price simply does not move hard against you.",
               "use": "Credit spreads when options are expensive (IV well above realised volatility), debit spreads when they are cheap. Both have a known worst case, so the size is set on that worst case.",
               "rules": "Exits are fixed: debit spreads stop at a 50% loss of the debit and take profit at 75% of the maximum; credit spreads take profit when half the credit is earned and stop at 2x the credit. Odds come from this stock's own history of moves to expiry."},
    "verdict": {"name": "Strategy verdict", "what": "Working: grade A or B and profitable on recent data. Weak: grade C, or profitable overall but not recently. Not working: grade D or losing money.",
                "use": "Only 'working' strategies with a signal today can be proposed with confidence."},
}


def strategy_verdict(m: dict) -> str:
    """Simple success label for a tested strategy."""
    if m.get("n", 0) < 10:
        return "not enough trades"
    if m.get("grade") in ("A", "B") and m.get("oos_avg_r", 0) > 0:
        return "working"
    if m.get("avg_r", 0) > 0:
        return "weak"
    return "not working"


def ema_cross(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    fast, slow = ind.ema(df["close"], 20), ind.ema(df["close"], 50)
    return ind.crossed_above(fast, slow), ind.crossed_below(fast, slow)


def breakout_20d(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    hi = df["high"].rolling(20).max().shift(1)
    lo = df["low"].rolling(20).min().shift(1)
    c = df["close"]
    long_ = (c > hi) & (c.shift(1) <= hi.shift(1))
    short = (c < lo) & (c.shift(1) >= lo.shift(1))
    return long_.fillna(False).to_numpy(), short.fillna(False).to_numpy()


def rsi_reversal(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    r = ind.rsi(df["close"], 14)
    thirty, seventy = pd.Series(30.0, index=r.index), pd.Series(70.0, index=r.index)
    return ind.crossed_above(r, thirty), ind.crossed_below(r, seventy)


def macd_trend(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    line, sig = ind.macd(df["close"])
    trend = ind.ema(df["close"], 50)
    up = ind.crossed_above(line, sig) & (df["close"] > trend).to_numpy()
    down = ind.crossed_below(line, sig) & (df["close"] < trend).to_numpy()
    return up, down


def supertrend_flip(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    d = ind.supertrend(df["high"], df["low"], df["close"], 10, 3.0)
    prev = np.roll(d, 1)
    prev[0] = d[0]
    return (d == 1) & (prev == -1), (d == -1) & (prev == 1)


def squeeze_breakout(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    _, upper, lower, width = ind.bollinger(df["close"], 20, 2.0)
    squeeze = width <= width.rolling(120, min_periods=60).min() * 1.10
    recent = squeeze.rolling(5, min_periods=1).max().astype(bool)
    c = df["close"]
    long_ = recent & (c > upper) & (c.shift(1) <= upper.shift(1))
    short = recent & (c < lower) & (c.shift(1) >= lower.shift(1))
    return long_.fillna(False).to_numpy(), short.fillna(False).to_numpy()


SETUPS: dict[str, Callable[[pd.DataFrame], tuple[np.ndarray, np.ndarray]]] = {
    "ema_cross": ema_cross,
    "breakout_20d": breakout_20d,
    "rsi_reversal": rsi_reversal,
    "macd_trend": macd_trend,
    "supertrend_flip": supertrend_flip,
    "squeeze_breakout": squeeze_breakout,
    "chart_patterns": chart_patterns,
    "candle_patterns": candle_patterns,
    "pattern_match": pattern_match,
}
