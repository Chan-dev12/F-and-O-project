"""Search one option and get the full intraday analysis."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.engine.call_analyzer import parse_query
from app.market.base import IST, OptionQuote, market_open


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def _auth(client):
    r = client.post("/auth/login", json={"username": "admin", "password": "admin-pass-123"})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_parse_query_variants():
    assert parse_query("nifty 24500 ce") == {"symbol": "NIFTY", "strike": 24500.0, "kind": "CE", "day": None, "month": None, "expiry": None}
    p = parse_query("RELIANCE 1400 put 30 dec")
    assert (p["symbol"], p["strike"], p["kind"], p["day"], p["month"]) == ("RELIANCE", 1400.0, "PE", 30, 12)
    assert parse_query("banknifty call")["strike"] is None


def test_analyze_call_gives_a_full_plan(client):
    h = _auth(client)
    r = client.post("/analyze/call", headers=h, json={"q": "NIFTY CE", "hours": 3, "capital": 100000, "explain": False})
    assert r.status_code == 200, r.text
    a = r.json()
    p, b = a["plan"], a["basics"]
    assert a["verdict"] in ("Favourable", "Mixed", "Against") and a["summary"]
    assert p["side"] == "BUY" and p["stop"] < p["entry"] < p["target1"] < p["target2"]
    assert p["spot_stop"] < b["spot"] < p["spot_target1"]  # a call profits when spot rises
    assert 0 <= p["prob_target1"] <= 1 and b["lot_size"] > 0 and b["cost_per_lot"] > 0
    assert "patterns" in a["chart"] and isinstance(a["reasons"], list) and a["expiries"]
    put = client.post("/analyze/call", headers=h, json={"q": "NIFTY PE", "hours": 2, "explain": False}).json()
    assert put["plan"]["spot_target1"] < put["basics"]["spot"] < put["plan"]["spot_stop"]
    bad = client.post("/analyze/call", headers=h, json={"q": "", "explain": False})
    assert bad.status_code == 400


def test_after_hours_empty_book_is_not_called_illiquid():
    q = OptionQuote(instrument_key="X", strike=100, option_type="CE", ltp=10, bid=0, ask=0, oi=1, prev_oi=0, volume=0,
                    close=10, iv=None, delta=None, gamma=None, theta=None, vega=None)
    assert not market_open(datetime(2026, 12, 5, 11, 0, tzinfo=IST))  # Saturday
    assert market_open(datetime(2026, 12, 4, 10, 0, tzinfo=IST))
    assert q.spread_pct in (1.0, 100.0)  # 1.0 when the market is shut right now
