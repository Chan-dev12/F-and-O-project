"""Market-context tests: trend, volatility, gap risk, relative strength and similar past days."""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import indicators as ind


def _r(x: float, nd: int = 4) -> float:
    return round(float(x), nd) if np.isfinite(x) else 0.0


def trend_regime(df: pd.DataFrame) -> dict:
    c = df["close"]
    s50, s200 = ind.sma(c, 50), ind.sma(c, 200)
    last = c.iloc[-1]
    slope = (s50.iloc[-1] / s50.iloc[-11] - 1) * 100 if len(c) > 210 else 0.0
    ret20 = (last / c.iloc[-21] - 1) * 100 if len(c) > 21 else 0.0
    vs50 = (last / s50.iloc[-1] - 1) * 100 if np.isfinite(s50.iloc[-1]) else 0.0
    vs200 = (last / s200.iloc[-1] - 1) * 100 if np.isfinite(s200.iloc[-1]) else 0.0
    if last > s50.iloc[-1] > s200.iloc[-1] and slope > 0:
        label = "uptrend"
    elif last < s50.iloc[-1] < s200.iloc[-1] and slope < 0:
        label = "downtrend"
    else:
        label = "sideways"
    return {"test_id": "context.trend", "label": label, "ret20_pct": _r(ret20, 2), "slope50_pct": _r(slope, 2),
            "close_vs_sma50_pct": _r(vs50, 2), "close_vs_sma200_pct": _r(vs200, 2)}


def volatility_regime(df: pd.DataFrame, iv_history: list[float] | None = None, atm_iv: float | None = None) -> dict:
    c = df["close"]
    hv20, hv60 = ind.hist_vol(c, 20), ind.hist_vol(c, 60)
    pct = ind.pct_rank_last(hv20.to_numpy()[-252:])
    a = ind.atr(df["high"], df["low"], c, 14)
    atr_pct = a.iloc[-1] / c.iloc[-1] * 100
    label = "high" if pct >= 80 else "low" if pct <= 20 else "normal"
    out = {"test_id": "context.volatility", "label": label, "hv20_pct": _r(hv20.iloc[-1] * 100, 2),
           "hv60_pct": _r(hv60.iloc[-1] * 100, 2), "hv20_percentile": _r(pct, 1), "atr_pct": _r(atr_pct, 2),
           "iv_percentile": None, "iv_history_days": len(iv_history or [])}
    if iv_history and atm_iv and len(iv_history) >= 60:
        out["iv_percentile"] = _r(float((np.array(iv_history) < atm_iv).mean() * 100), 1)
    return out


def gap_risk(df: pd.DataFrame) -> dict:
    o, c = df["open"].to_numpy()[-252:], df["close"].shift(1).to_numpy()[-252:]
    gaps = (o / c - 1) * 100
    gaps = gaps[np.isfinite(gaps)]
    if len(gaps) == 0:
        return {"test_id": "context.gaps", "gap_days_pct": 0.0, "worst_gap_pct": 0.0, "avg_abs_gap_pct": 0.0}
    return {"test_id": "context.gaps", "gap_days_pct": _r((np.abs(gaps) > 1).mean() * 100, 1),
            "worst_gap_pct": _r(gaps[np.argmax(np.abs(gaps))], 2), "avg_abs_gap_pct": _r(np.abs(gaps).mean(), 3)}


def relative_strength(df: pd.DataFrame, index_df: pd.DataFrame | None) -> dict:
    ret20 = (df["close"].iloc[-1] / df["close"].iloc[-21] - 1) * 100 if len(df) > 21 else 0.0
    if index_df is None or len(index_df) < 22:
        return {"test_id": "context.relative", "label": "n/a", "ret20_pct": _r(ret20, 2), "index_ret20_pct": 0.0, "rs20_pct": 0.0}
    iret = (index_df["close"].iloc[-1] / index_df["close"].iloc[-21] - 1) * 100
    rs = ret20 - iret
    label = "outperforming" if rs > 1 else "underperforming" if rs < -1 else "in line"
    return {"test_id": "context.relative", "label": label, "ret20_pct": _r(ret20, 2),
            "index_ret20_pct": _r(iret, 2), "rs20_pct": _r(rs, 2)}


def similar_days(df: pd.DataFrame, hold: int, k: int = 25) -> dict:
    """Find past days that looked like the latest day and report what happened over the next `hold` days."""
    c, h, l = df["close"], df["high"], df["low"]
    feats = pd.DataFrame({
        "ret20": c.pct_change(20),
        "ret5": c.pct_change(5),
        "rsi": ind.rsi(c, 14) / 100,
        "atr_pct": ind.atr(h, l, c, 14) / c,
        "dist_high": c / h.rolling(20).max() - 1,
        "hv_rank": ind.hist_vol(c, 20).rolling(252, min_periods=60).rank(pct=True),
    })
    fwd = c.shift(-hold) / c - 1
    fwd_max = h[::-1].rolling(hold, min_periods=1).max()[::-1].shift(-1) / c - 1
    fwd_min = l[::-1].rolling(hold, min_periods=1).min()[::-1].shift(-1) / c - 1
    valid = feats.notna().all(axis=1) & fwd.notna()
    valid.iloc[-(hold + 20):] = False
    today = feats.iloc[-1]
    if today.isna().any() or valid.sum() < k:
        return {"test_id": "similar_days", "k": 0, "mean_fwd_ret_pct": 0.0, "median_fwd_ret_pct": 0.0,
                "pct_up": 0.0, "avg_mfe_pct": 0.0, "avg_mae_pct": 0.0, "hold_days": hold, "examples": []}
    hist = feats[valid]
    mu, sd = hist.mean(), hist.std().replace(0, 1)
    z_hist, z_today = (hist - mu) / sd, (today - mu) / sd
    dist = np.sqrt(((z_hist - z_today) ** 2).sum(axis=1))
    nearest = dist.nsmallest(k).index
    f = fwd.loc[nearest]
    examples = [{"date": str(df["ts"].iloc[i].date()) if "ts" in df else str(i),
                 "fwd_ret_pct": _r(fwd.iloc[i] * 100, 2)} for i in list(nearest[:5])]
    return {
        "test_id": "similar_days",
        "k": int(len(nearest)),
        "hold_days": hold,
        "mean_fwd_ret_pct": _r(f.mean() * 100, 2),
        "median_fwd_ret_pct": _r(f.median() * 100, 2),
        "pct_up": _r((f > 0).mean() * 100, 1),
        "avg_mfe_pct": _r(fwd_max.loc[nearest].mean() * 100, 2),
        "avg_mae_pct": _r(fwd_min.loc[nearest].mean() * 100, 2),
        "examples": examples,
    }


def forward_return_distribution(df: pd.DataFrame, days: int) -> np.ndarray:
    """All historical `days`-day close-to-close returns (decimal)."""
    c = df["close"].to_numpy()
    if len(c) <= days + 1:
        return np.array([])
    return c[days:] / c[:-days] - 1


def forward_excursions(df: pd.DataFrame, days: int) -> tuple[np.ndarray, np.ndarray]:
    """Best favourable move up (max high) and down (min low) within the next `days` bars, as decimals."""
    c, h, l = df["close"], df["high"], df["low"]
    up = h[::-1].rolling(days, min_periods=1).max()[::-1].shift(-1) / c - 1
    dn = l[::-1].rolling(days, min_periods=1).min()[::-1].shift(-1) / c - 1
    mask = up.notna() & dn.notna()
    mask.iloc[-days:] = False
    return up[mask].to_numpy(), dn[mask].to_numpy()
