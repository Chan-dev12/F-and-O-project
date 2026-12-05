"""News impact on one option: tilt, reaction history, events and probabilities."""

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from app.engine.news_impact import news_impact, reaction_study, typical_event_move
from app.engine.pricing import bs_price
from app.market.base import IST

NOW = datetime(2026, 12, 7, 11, 0, tzinfo=IST)


def _daily(n=400, seed=3):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(end="2026-12-04", periods=n)
    close = 1000 * np.exp(np.cumsum(rng.normal(0, 0.012, n)))
    return pd.DataFrame({"ts": pd.to_datetime(days).tz_localize(IST), "open": close, "high": close * 1.01,
                         "low": close * 0.99, "close": close, "volume": 1e6})


def _run(news, kind="CE", upcoming=(), history=()):
    spot, strike, iv, t = 1000.0, 1000.0, 0.2, 7 / 365
    entry = bs_price(spot, strike, t, 0.065, iv, kind)

    def prem(m, h):
        return max(bs_price(spot * (1 + m), strike, max(t - h / 6.25 * 1.4 / 365, 1e-4), 0.065, iv, kind), 0.05)

    return news_impact(symbol="ACME", kind=kind, news=list(news), history=list(history), upcoming=list(upcoming),
                       past_event_dates={}, daily=_daily(), spot=spot, sigma_h=0.004, hours=3, entry=entry, lot=100,
                       expiry=date(2026, 12, 14), prem=prem, target1=entry * 1.25, now=NOW, session_day=date(2026, 12, 7))


def _item(direction, impact="high", hours_ago=2, mine=True):
    return {"title": f"{direction} news", "published_at": (NOW - timedelta(hours=hours_ago)).isoformat(),
            "impact": impact, "direction": direction, "symbols": ["ACME"] if mine else [], "scope": "stock" if mine else "market"}


def test_bullish_news_raises_call_odds_and_lowers_put_odds():
    base = _run([])
    bull_ce = _run([_item("bullish"), _item("bullish", "medium")])
    bull_pe = _run([_item("bullish"), _item("bullish", "medium")], kind="PE")
    assert base["tilt_label"] == "neutral" and base["prob"]["higher_with_news"] == base["prob"]["higher_without_news"]
    assert bull_ce["tilt_label"] == "bullish"
    assert bull_ce["prob"]["higher_with_news"] > bull_ce["prob"]["higher_without_news"]
    assert bull_pe["prob"]["higher_with_news"] < bull_pe["prob"]["higher_without_news"]
    assert bull_ce["items"][0]["effect"] == "helps" and bull_pe["items"][0]["effect"] == "hurts"
    for k in ("higher_with_news", "up_20pct", "reach_target1"):
        assert 0 <= bull_ce["prob"][k] <= 1


def test_old_and_low_impact_news_counts_less():
    fresh = _run([_item("bearish", "high", 1)])
    stale = _run([_item("bearish", "low", 40)])
    assert abs(fresh["tilt"]) > abs(stale["tilt"])


def test_event_in_window_widens_the_range():
    calm = _run([])
    ev = _run([], upcoming=[{"date": "2026-12-07", "kind": "results", "note": "Q3"}])
    assert ev["events_in_window"] == 1 and ev["window_sd_pct"] > calm["window_sd_pct"]
    e = ev["upcoming"][0]
    assert e["typical_move_pct"] > 0 and e["premium_if_up_per_lot"] > 0 > e["premium_if_down_per_lot"]
    assert e["note_iv"]


def test_reaction_study_and_event_history():
    d = _daily()
    rets = d.set_index(d["ts"].dt.date)["close"].pct_change()
    days = list(rets.index[-10:])
    hist = [{"published_at": datetime(x.year, x.month, x.day, 10, 0, tzinfo=IST).isoformat(),
             "direction": "bullish" if rets.loc[x] > 0 else "bearish"} for x in days]
    st = reaction_study(hist, d)
    assert st["n"] == 10 and st["hit_rate"] == 1.0
    mv, n, how = typical_event_move("results", days[:3], d)
    assert n == 3 and mv > 0 and "past" in how
    mv2, n2, _ = typical_event_move("results", [], d)
    assert n2 == 0 and mv2 > 0
