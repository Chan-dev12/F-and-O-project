"""Bar-by-bar backtester for daily setups, measured in R (profit per unit of risk).

Rules (kept conservative on purpose):
* A signal on bar i (known at that bar's close) enters at bar i+1's open. No look-ahead.
* Stop = entry -/+ stop_atr x ATR(i). Target = entry +/- rr x stop distance.
* If a bar touches both stop and target, the stop is assumed to hit first.
* Gaps through the stop or target exit at that bar's open.
* Exit at the close after `hold` bars if neither level was touched (time stop).
* Costs are charged on entry and exit, converted to R.
* One open trade per setup and direction; signals while in a trade are ignored.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class BTTrade:
    entry_i: int
    exit_i: int
    entry: float
    exit: float
    r: float
    reason: str  # stop | target | time
    mfe_r: float
    mae_r: float


@dataclass
class BTResult:
    trades: list[BTTrade] = field(default_factory=list)
    signal_active: bool = False
    last_signal_i: int | None = None


def run_backtest(
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    atr: np.ndarray,
    signals: np.ndarray,
    direction: int,
    hold: int,
    stop_atr: float = 1.5,
    rr: float = 2.0,
    cost_pct: float = 0.0005,
) -> BTResult:
    n = len(close)
    res = BTResult()
    sig_idx = np.flatnonzero(signals)
    if len(sig_idx):
        res.last_signal_i = int(sig_idx[-1])
    res.signal_active = bool(n and signals[n - 1])
    next_free = 0
    for i in sig_idx:
        i = int(i)
        if i < next_free or i + 1 >= n:
            continue
        risk = stop_atr * atr[i]
        if not np.isfinite(risk) or risk <= 0:
            continue
        entry = open_[i + 1]
        stop = entry - direction * risk
        target = entry + direction * rr * risk
        last = i + hold
        if last >= n:  # not enough future bars to score this trade
            break
        exit_px, reason, exit_i = None, "time", last
        mfe = mae = 0.0
        for j in range(i + 1, last + 1):
            if direction == 1:
                fav, adv = high[j] - entry, entry - low[j]
            else:
                fav, adv = entry - low[j], high[j] - entry
            mfe, mae = max(mfe, fav / risk), max(mae, adv / risk)
            o = open_[j]
            if j > i + 1:
                if (direction == 1 and o <= stop) or (direction == -1 and o >= stop):
                    exit_px, reason, exit_i = o, "stop", j
                    break
                if (direction == 1 and o >= target) or (direction == -1 and o <= target):
                    exit_px, reason, exit_i = o, "target", j
                    break
            hit_stop = low[j] <= stop if direction == 1 else high[j] >= stop
            hit_target = high[j] >= target if direction == 1 else low[j] <= target
            if hit_stop:
                exit_px, reason, exit_i = stop, "stop", j
                break
            if hit_target:
                exit_px, reason, exit_i = target, "target", j
                break
        if exit_px is None:
            exit_px = close[last]
        r = direction * (exit_px - entry) / risk - cost_pct * (entry + exit_px) / risk
        res.trades.append(BTTrade(i + 1, exit_i, float(entry), float(exit_px), float(r), reason, float(mfe), float(mae)))
        next_free = exit_i + 1
    return res


def _max_losing_streak(rs: np.ndarray) -> int:
    best = cur = 0
    for r in rs:
        cur = cur + 1 if r <= 0 else 0
        best = max(best, cur)
    return best


def summarize(trades: list[BTTrade], split_i: int, seed: int = 7) -> dict:
    """Metrics for all trades plus older (in-sample) vs recent (out-of-sample) halves."""
    rs = np.array([t.r for t in trades], dtype=float)
    out = _metrics(rs)
    is_rs = np.array([t.r for t in trades if t.entry_i < split_i], dtype=float)
    oos_rs = np.array([t.r for t in trades if t.entry_i >= split_i], dtype=float)
    is_m, oos_m = _metrics(is_rs), _metrics(oos_rs)
    out.update({
        "is_n": is_m["n"], "is_avg_r": is_m["avg_r"], "is_win_rate": is_m["win_rate"],
        "oos_n": oos_m["n"], "oos_avg_r": oos_m["avg_r"], "oos_win_rate": oos_m["win_rate"],
        "avg_bars": round(float(np.mean([t.exit_i - t.entry_i + 1 for t in trades])), 2) if trades else 0.0,
        "streak_p95": _streak_p95(rs, seed),
    })
    out["grade"] = grade(out)
    return out


def _metrics(rs: np.ndarray) -> dict:
    n = len(rs)
    if n == 0:
        return {"n": 0, "win_rate": 0.0, "avg_r": 0.0, "total_r": 0.0, "profit_factor": 0.0,
                "max_dd_r": 0.0, "max_losing_streak": 0}
    wins, losses = rs[rs > 0], rs[rs <= 0]
    pf = float(wins.sum() / abs(losses.sum())) if losses.sum() != 0 else 99.0
    equity = np.cumsum(rs)
    dd = float(np.max(np.maximum.accumulate(np.concatenate([[0.0], equity]))[1:] - equity)) if n else 0.0
    return {
        "n": int(n),
        "win_rate": round(float(len(wins) / n), 4),
        "avg_r": round(float(rs.mean()), 4),
        "total_r": round(float(rs.sum()), 3),
        "profit_factor": round(min(pf, 99.0), 3),
        "max_dd_r": round(max(dd, 0.0), 3),
        "max_losing_streak": _max_losing_streak(rs),
    }


def _streak_p95(rs: np.ndarray, seed: int) -> int:
    """Monte Carlo: shuffle the trade order 1,000 times; 95th percentile of the worst losing streak."""
    if len(rs) < 5:
        return int(_max_losing_streak(rs))
    rng = np.random.default_rng(seed)
    streaks = [_max_losing_streak(rng.permutation(rs)) for _ in range(1000)]
    return int(np.percentile(streaks, 95))


def grade(m: dict) -> str:
    """A-D evidence grade: sample size, recent (out-of-sample) edge, profit factor, consistency."""
    n, pf, oos, is_ = m["n"], m["profit_factor"], m.get("oos_avg_r", 0.0), m.get("is_avg_r", 0.0)
    if n >= 30 and oos > 0.10 and pf >= 1.3 and is_ > 0:
        return "A"
    if n >= 20 and oos > 0 and pf >= 1.1:
        return "B"
    if n >= 10 and m["avg_r"] > 0:
        return "C"
    return "D"
