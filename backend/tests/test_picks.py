"""Calls for your capital: ranked list that fits the budget, and the paper / real trade paths from it (demo mode)."""

import pytest
from fastapi.testclient import TestClient

H = {"X-App-Key": "test-key"}
BIG = {"capital": 200000, "risk_pct": 2, "target_r": 2, "hold_days": 3, "universe": ["INFY", "ITC", "HDFCBANK"]}


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c
    from sqlalchemy import delete

    from app.db import session_scope
    from app.models import Alert, BrokerOrder, Trade

    with session_scope() as db:  # leave an empty journal for the other test modules
        for m in (Alert, BrokerOrder, Trade):
            db.execute(delete(m))


def test_cash_stocks_get_stop_and_target():
    """Small capital: only cash stocks fit, and they must be rankable (stop + target), not silently skipped."""
    from app.config import get_settings
    from app.engine.budget import FilterInputs, run_budget_filter
    from app.engine.target_odds import target_odds
    from app.market.base import today_ist
    from app.market.demo import DemoMarket

    s, md, today = get_settings(), DemoMarket(get_settings()), today_ist()
    cons = md.contracts(["ITC"])["ITC"]
    key = next(c.underlying_key for c in cons if c.instrument_type != "EQ")
    candles = md.daily_candles(key, s.history_years, symbol="ITC")
    fi = FilterInputs(capital=5000, risk_pct=3, tolerance_pct=0, hold_days=3, target_r=2)
    br = run_budget_filter(md, "ITC", cons, fi, s, today, candles)
    eq = [f for f in br.fits if f["kind"] == "EQ"]
    assert eq, "ITC cash should fit Rs 5,000"
    f = eq[0]
    assert f["strategy"] == "BUY_STOCK" and f["stop"] < f["entry_price"] < f["target"]
    assert abs((f["target"] - f["entry_price"]) - 2 * (f["entry_price"] - f["stop"])) < 0.05
    assert f["instrument_key"] in target_odds(eq, candles, br.spot, 3, today)


def test_picks_ranked_and_within_budget(client):
    r = client.post("/picks", headers=H, json=BIG)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["fitting"] > 0 and out["items"], out
    chances = [p["p_target"] for p in out["items"]]
    assert chances == sorted(chances, reverse=True)
    for p in out["items"]:
        assert p["max_loss"] <= BIG["capital"] * BIG["risk_pct"] / 100 + 1
        assert p["expected"] > 0 and p["p_target"] >= out["min_chance"]
        assert p["stop"] < p["entry"] < p["target"] and p["charges"] > 0
    syms = [p["symbol"] for p in out["items"]]
    assert all(syms.count(x) <= 2 for x in syms)
    for p in out["not_worth"]:
        assert p["why_not"]


def test_tiny_capital_is_honest(client):
    """With very little money, charges beat the profit: nothing is recommended, and it says why."""
    out = client.post("/picks", headers=H, json={**BIG, "capital": 1000, "risk_pct": 3}).json()
    assert not out["items"]
    assert out["not_worth"] or out["closest"]
    if out["not_worth"]:
        assert all(("chance" in p["why_not"] or "Charges" in p["why_not"] or "loses" in p["why_not"]) for p in out["not_worth"])
        assert all(p["expected"] <= 0 or p["p_target"] < out["min_chance"] for p in out["not_worth"])


def test_needs_a_kind_of_trade(client):
    r = client.post("/picks", headers=H, json={**BIG, "allow_stocks": False, "allow_stock_options": False, "allow_index_options": False})
    assert r.status_code == 422


def test_real_trade_from_a_pick_goes_through_the_order_ticket(client):
    p = client.post("/picks", headers=H, json=BIG).json()["items"][0]
    pv = client.post("/orders/preview", headers=H, json={"pick_id": p["id"]}).json()
    assert pv["decision"] == "PICK" and pv["contract"] == p["label"] and pv["stop"] == p["stop"] and pv["target"] == p["target"]
    assert any(c["check"] == "Picked by the odds" for c in pv["checks"])
    assert not any(c["check"] == "Judge's verdict" for c in pv["checks"])
    assert any(c["check"].startswith("Risk gate") for c in pv["checks"])
    if pv["blocking"]:  # e.g. outside market hours rules: nothing to place
        return
    res = client.post("/orders/place", headers=H, json={"token": pv["token"], "confirm": pv["confirm_phrase"]}).json()
    assert res["ok"] and res["paper"] and res["trade_id"]
    t = next(x for x in client.get("/trades", headers=H).json() if x["id"] == res["trade_id"])
    assert t["decision_id"] is None and t["stop"] == p["stop"] and t["target"] == p["target"]
    assert "source:capital_picks" in t["tags"]


def test_unknown_or_old_pick_is_refused(client):
    r = client.post("/orders/preview", headers=H, json={"pick_id": "nope"})
    assert r.status_code == 410


def test_paper_trade_from_a_pick(client):
    p = client.post("/picks", headers=H, json=BIG).json()["items"][0]
    r = client.post("/trades", headers=H, json={
        "underlying": p["symbol"], "instrument_key": p["instrument_key"], "contract": p["label"], "strategy": p["strategy"],
        "mode": "paper", "entry_price": p["entry"], "lots": p["lots"], "lot_size": p["lot_size"], "stop": p["stop"],
        "target": p["target"], "time_stop_days": p["hold_days"]})
    assert r.status_code == 200 and r.json()["mode"] == "paper"
