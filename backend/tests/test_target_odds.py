"""Chance of hitting the target before the stop."""

from datetime import date

import numpy as np
import pandas as pd

from app.engine.pricing import bs_price
from app.engine.target_odds import rank_fits, target_odds

TODAY = date(2026, 12, 10)


def _candles(drift=0.0, n=300, sd=0.012, seed=1):
    rng = np.random.default_rng(seed)
    close = 1000 * np.exp(np.cumsum(drift + sd * rng.standard_normal(n)))
    return pd.DataFrame({"close": close})


def _fit(kind, strike, target_mult, stop_mult=0.7, key=None):
    e = bs_price(1000, strike, 20 / 365, 0.065, 0.2, kind)
    return {"instrument_key": key or f"{kind}{strike}{target_mult}", "kind": kind, "strike": strike,
            "expiry": "2026-12-30", "iv": 20, "lot_size": 50, "entry_price": e, "stop": e * stop_mult, "target": e * target_mult}


def test_closer_target_is_more_likely():
    fits = [_fit("CE", 1000, 1.3, key="near"), _fit("CE", 1000, 2.5, key="far")]
    o = target_odds(fits, _candles(), 1000, 3, TODAY)
    assert o["near"]["p_target"] > o["far"]["p_target"]
    for v in o.values():
        assert abs(v["p_target"] + v["p_stop"] + v["p_time"] - 1) < 0.01


def test_uptrend_favours_calls():
    fits = [_fit("CE", 1000, 1.5, key="ce"), _fit("PE", 1000, 1.5, key="pe")]
    o = target_odds(fits, _candles(drift=0.004), 1000, 5, TODAY)
    assert o["ce"]["p_target"] > o["pe"]["p_target"]


def test_rank_caps_per_symbol_and_sorts():
    f = [_fit("CE", k, 1.4, key=f"k{k}") for k in (960, 980, 1000, 1020)]
    odds = target_odds(f, _candles(), 1000, 3, TODAY)
    ranked = rank_fits({"ACME": (f, odds)}, {"ACME"}, per_symbol_cap=3)
    assert len(ranked) == 3 and ranked[0]["debated"]
    ps = [r["odds"]["p_target"] for r in ranked]
    assert ps == sorted(ps, reverse=True)
