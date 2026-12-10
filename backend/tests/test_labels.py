"""Readable contract names ("NIFTY 29 Dec 26500 Call") shown in the debate and the budget filter."""

import re
from datetime import date

from app.config import Settings
from app.engine.budget import FilterInputs, run_budget_filter
from app.engine.labels import contract_label, option_label
from app.market.base import today_ist
from app.market.demo import DemoMarket

S = Settings(data_mode="demo")


def test_labels_read_like_a_broker_app():
    assert option_label("NIFTY", date(2026, 12, 29), 26500.0, "CE") == "NIFTY 29 Dec 26500 Call"
    assert option_label("ITC", "2027-01-26", 302.5, "PE") == "ITC 26 Jan 302.5 Put"
    assert contract_label("NIFTY", {"kind": "CE", "strike": 26500, "expiry": "2026-12-01"}) == "NIFTY 01 Dec 26500 Call"
    assert contract_label("ITC", {"kind": "FUT", "expiry": "2026-12-29"}) == "ITC 29 Dec Fut"
    assert contract_label("ITC", {"kind": "EQ"}) == "ITC (cash)"
    spread = {"kind": "SPREAD", "strategy": "BULL_CALL_SPREAD", "buy_strike": 26000.0, "sell_strike": 26500.0,
              "expiry": "2026-12-29"}
    assert contract_label("NIFTY", spread) == "NIFTY 29 Dec 26000/26500 Bull call spread"


def test_every_fit_carries_a_readable_label():
    md = DemoMarket(S)
    cons = md.contracts(["NIFTY"])["NIFTY"]
    candles = md.daily_candles(cons[0].underlying_key, 6, symbol="NIFTY")
    fi = FilterInputs(capital=1_000_000, risk_pct=2, tolerance_pct=10, hold_days=3)
    br = run_budget_filter(md, "NIFTY", cons, fi, S, today_ist(), candles)
    assert br.fits
    pattern = re.compile(r"^NIFTY \d{2} [A-Z][a-z]{2} [\d.]+ (Call|Put)$")
    for f in br.fits:
        assert f["label"] and f["label"] != f["trading_symbol"] or f["kind"] == "EQ"
        if f["kind"] in ("CE", "PE"):
            assert pattern.match(f["label"]), f["label"]
        for leg in f.get("legs") or []:
            assert pattern.match(leg["label"]), leg["label"]
    assert all(row["label"] for row in br.summary()["fit_list"])
