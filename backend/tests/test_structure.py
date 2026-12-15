"""Chart reading: support/resistance, fair value gaps, volume and the ENTER/WAIT decision (synthetic candles)."""

from datetime import datetime, timedelta

import pandas as pd

from app.engine.structure import completed_bars, decide, read_chart
from app.market.base import IST

PREV, TODAY = datetime(2026, 12, 14, tzinfo=IST), datetime(2026, 12, 15, tzinfo=IST)
NOW = TODAY.replace(hour=15, minute=0)


def _daily():
    """Flat daily bars (no swing points), daily range 3 -> ATR 3."""
    days = pd.bdate_range(end="2026-12-12", periods=40)
    return pd.DataFrame({"ts": days, "open": 100.0, "high": 101.5, "low": 98.5, "close": 100.0, "volume": 1e6})


def _bar(day, slot, o, h, l, c, v=1000.0):
    return {"ts": day.replace(hour=9, minute=15) + timedelta(minutes=15 * slot), "open": o, "high": h, "low": l, "close": c, "volume": v}


def _prev_day(high=105.0, low=98.0):
    rows = []
    for k in range(25):  # gentle swing between the day's low and high
        mid = 101.5 + 2.0 * (1 if k % 6 < 3 else -1)
        rows.append(_bar(PREV, k, mid - 0.4, mid + 0.6, mid - 0.6, mid + 0.4))
    rows[10] = _bar(PREV, 10, 104.0, high, 103.6, 104.2)
    rows[20] = _bar(PREV, 20, 99.0, 99.4, low, 98.8)
    return rows


def _chart(today_rows, **kw):
    intra = pd.DataFrame(_prev_day() + today_rows)
    return read_chart(_daily(), intra, NOW, **kw)


def _flat_today(n, base=103.6, v=1000.0):
    return [_bar(TODAY, k, base - 0.2, base + 0.5, base - 0.5, base + 0.2, v) for k in range(n)]


def test_unfinished_bar_is_ignored():
    rows = pd.DataFrame(_flat_today(5))
    now = TODAY.replace(hour=10, minute=20)  # the 10:15 bar is still forming
    assert completed_bars(rows, now)["ts"].iloc[-1] == TODAY.replace(hour=10, minute=0)


def test_breakout_needs_volume():
    today = _flat_today(10, base=103.6)
    strong = today + [_bar(TODAY, 10, 104.0, 106.2, 103.9, 106.0, 3000.0)]
    ch = _chart(strong)
    assert any("previous day high" in " ".join(x["sources"]) for x in ch["levels"])
    d = decide(ch, +1)
    assert d["action"] == "ENTER" and d["setup"] == "breakout", d
    assert "3.0x" in d["reasons"][0] and d["invalidation"] < 106

    thin = today + [_bar(TODAY, 10, 104.0, 106.2, 103.9, 106.0, 900.0)]
    d = decide(_chart(thin), +1)
    assert d["action"] == "WAIT" and "thin volume" in d["reasons"][0]


def test_breakout_without_volume_data_needs_a_decisive_close():
    today = _flat_today(10, base=103.6, v=0.0)
    ch = _chart([{**r, "volume": 0.0} for r in today] + [_bar(TODAY, 10, 104.0, 106.2, 103.9, 106.0, 0.0)])
    ch_prev_no_vol = read_chart(_daily(), pd.DataFrame([{**r, "volume": 0.0} for r in _prev_day()] + today
                                                        + [_bar(TODAY, 10, 104.0, 106.2, 103.9, 106.0, 0.0)]), NOW)
    assert ch_prev_no_vol["volume"] is None
    assert decide(ch_prev_no_vol, +1)["action"] == "ENTER"
    weak = read_chart(_daily(), pd.DataFrame([{**r, "volume": 0.0} for r in _prev_day()] + today
                                             + [_bar(TODAY, 10, 104.9, 106.0, 104.0, 105.2, 0.0)]), NOW)
    assert decide(weak, +1)["action"] == "WAIT"
    assert ch["ok"]


def _fvg_day(last):
    rows = [_bar(TODAY, k, 101.9, 102.4, 101.7, 102.1) for k in range(4)]
    rows += [_bar(TODAY, 4, 102.0, 102.5, 101.8, 102.4),          # candle 1: high 102.5
             _bar(TODAY, 5, 102.4, 104.5, 102.3, 104.4, 2500.0),  # displacement candle on 2.5x volume
             _bar(TODAY, 6, 104.4, 105.0, 103.2, 104.8)]          # candle 3: low 103.2 -> bullish FVG 102.5-103.2
    rows += [_bar(TODAY, 7 + k, 104.2, 104.7, 103.6, 104.3) for k in range(4)]
    return rows + [last]


def test_fvg_found_and_defended_pullback_enters():
    ch = _chart(_fvg_day(_bar(TODAY, 11, 103.6, 104.1, 102.9, 103.9, 1200.0)))
    bull = [g for g in ch["gaps"] if g["side"] == "bull"]
    assert bull and bull[0]["low"] == 102.5 and bull[0]["high"] == 103.2 and bull[0]["rvol"] >= 2
    d = decide(ch, +1)
    assert d["action"] == "ENTER" and d["setup"] == "pullback", d
    assert d["invalidation"] < 103.2


def test_filled_fvg_is_dropped():
    ch = _chart(_fvg_day(_bar(TODAY, 11, 103.6, 104.0, 102.2, 103.8)))  # traded through the whole gap
    assert not [g for g in ch["gaps"] if g["side"] == "bull" and g["low"] == 102.5]


def test_level_before_the_target_blocks_the_entry():
    ch = _chart(_fvg_day(_bar(TODAY, 11, 103.6, 104.1, 102.9, 103.9, 1200.0)))
    d = decide(ch, +1, target_level=107.0)  # resistance ~105 (previous day high, today's high) is in the way
    assert d["action"] == "WAIT" and "sits before the level your target needs" in d["reasons"][0]
    assert d["waiting_for"].startswith("a close above")


def test_heavy_volume_against_the_trade_waits():
    ch = _chart(_flat_today(10) + [_bar(TODAY, 10, 104.3, 104.4, 102.6, 102.8, 2600.0)])
    d = decide(ch, +1)
    assert d["action"] == "WAIT" and "sellers are in control" in d["reasons"][0]


def test_put_side_breakdown_mirrors():
    today = [_bar(TODAY, k, 99.6, 100.1, 99.1, 99.4) for k in range(10)]
    ch = _chart(today + [_bar(TODAY, 10, 99.2, 99.3, 96.9, 97.1, 3200.0)])
    d = decide(ch, -1)
    assert d["action"] == "ENTER" and d["setup"] == "breakout" and "support" in d["reasons"][0]
    assert decide(ch, +1)["action"] == "WAIT"


def test_nothing_set_up_says_what_it_waits_for():
    d = decide(_chart(_flat_today(11)), +1)
    assert d["action"] == "WAIT" and d["waiting_for"]
