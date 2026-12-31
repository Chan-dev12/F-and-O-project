"""Splits and bonuses: parsing NSE's corporate actions and back-adjusting daily history, only when prices agree."""

from datetime import date

import numpy as np
import pandas as pd

from app.engine.corporate import CorporateActions, adjust, extract, parse_factor


def test_parse_factor():
    assert parse_factor("Bonus 1:1") == 2
    assert parse_factor("BONUS 3:2") == 2.5
    assert parse_factor("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share") == 5
    assert parse_factor("Sub-Division Of Equity Shares From Rs.10/- To Re.1/-") == 10
    assert abs(parse_factor("Consolidation of shares from Rs 1 to Rs 10") - 0.1) < 1e-9
    assert parse_factor("Dividend - Rs 10 Per Share") is None
    assert parse_factor("Interim Dividend Rs 2 / AGM") is None


def test_extract_handles_different_reply_shapes():
    rows = [{"symbol": "X", "purpose": "Bonus 1:1", "exDate": "28-Oct-2024", "recordDate": "28-Oct-2024"},
            {"symbol": "X", "subject": "Dividend - Rs 10", "ex_date": "2025-08-14"}]
    assert extract(rows) == [{"ex_date": date(2024, 10, 28), "factor": 2.0, "text": "Bonus 1:1"}]
    wrapped = {"symbol": "X", "data": [{"type": "Split", "details": "From Rs 10 to Rs 5", "ex-date": "2023-05-02"}]}
    assert extract(wrapped)[0]["factor"] == 2 and extract(wrapped)[0]["ex_date"] == date(2023, 5, 2)
    assert extract("no corporate actions") == [] and extract(None) == []


def _history(bonus_on: date | None, factor=2.0):
    days = pd.bdate_range("2024-10-01", periods=40)
    close = np.linspace(3000, 3100, 40)
    df = pd.DataFrame({"ts": days, "open": close, "high": close + 20, "low": close - 20, "close": close, "volume": 1e6})
    if bonus_on:
        after = df["ts"].dt.date >= bonus_on
        for c in ("open", "high", "low", "close"):
            df.loc[after, c] = df.loc[after, c] / factor
        df.loc[after, "volume"] *= factor
    return df


def test_adjusts_a_real_bonus_crash():
    ex = date(2024, 10, 28)
    raw = _history(ex)
    fixed, applied = adjust(raw, [{"ex_date": ex, "factor": 2.0, "text": "Bonus 1:1"}])
    assert applied and applied[0]["raw_ratio"] > 1.9
    r = fixed["close"].pct_change().abs().max()
    assert r < 0.01, "no fake 50% crash left"
    assert fixed["volume"].iloc[0] == 2e6 and fixed["close"].iloc[-1] == raw["close"].iloc[-1], "recent prices stay as traded"


def test_never_double_adjusts():
    already = _history(None)  # the broker had adjusted it already: no overnight drop
    fixed, applied = adjust(already, [{"ex_date": date(2024, 10, 28), "factor": 2.0, "text": "Bonus 1:1"}])
    assert applied == [] and fixed.equals(already)


class FakeNse:
    def __init__(self, payload):
        self.payload, self.calls = payload, 0

    def available(self, server):
        return True

    def call(self, server, tool, **kw):
        self.calls += 1
        return self.payload


def test_service_caches_and_skips_indices():
    nse = FakeNse([{"purpose": "Bonus 1:1", "ex_date": "28-Oct-2024"}])
    svc = CorporateActions(nse)
    raw = _history(date(2024, 10, 28))
    assert svc.fix("RELIANCE", raw)["close"].pct_change().abs().max() < 0.01
    svc.fix("RELIANCE", raw)
    assert nse.calls == 1, "one NSE call per symbol per day"
    assert svc.fix("NIFTY", raw) is raw and nse.calls == 1, "indices have no corporate actions"
    assert svc.applied["RELIANCE"][0]["text"] == "Bonus 1:1"
    assert CorporateActions(None).fix("RELIANCE", raw) is raw
