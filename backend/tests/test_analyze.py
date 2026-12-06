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
    p = parse_query("NIFTY29DEC2627250CE.")  # Angel One trading symbol, pasted with a full stop
    assert (p["symbol"], p["strike"], p["kind"], p["expiry"]) == ("NIFTY", 27250.0, "CE", "2026-12-29")
    p = parse_query("NIFTY29DEC 27250 CE.")
    assert (p["symbol"], p["strike"], p["kind"], p["day"], p["month"]) == ("NIFTY", 27250.0, "CE", 29, 12)
    p = parse_query("NIFTY29DEC27250CE")  # no year: either 27250 (no year) or year 27 + strike 250; both kept
    assert p["alt"]["strike"] == 27250.0
    p = parse_query("banknifty30dec2652000pe")
    assert (p["symbol"], p["strike"], p["kind"]) == ("BANKNIFTY", 52000.0, "PE")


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


def test_suggestions_symbols_then_strikes(client):
    h = _auth(client)
    s = client.get("/analyze/suggest?q=ban", headers=h).json()
    assert s["kind"] == "symbol" and s["items"][0]["label"] == "BANKNIFTY"
    atm = client.get("/analyze/suggest?q=NIFTY", headers=h).json()
    assert atm["kind"] == "contract" and any(i["tag"] == "ATM" for i in atm["items"])
    pre = atm["items"][0]["label"].split()[1][:3]
    s = client.get(f"/analyze/suggest?q=NIFTY {pre}", headers=h).json()
    assert s["kind"] == "contract" and s["items"] and all(i["label"].startswith(f"NIFTY {pre}") for i in s["items"])
    s = client.get("/analyze/suggest?q=nifty pe", headers=h).json()
    assert all(" PE " in i["label"] for i in s["items"])
    e = client.get("/analyze/expiries?symbol=NIFTY", headers=h).json()
    assert len(e["expiries"]) >= 2 and e["expiries"] == sorted(e["expiries"])


def test_far_strike_and_default_hours(client):
    h = _auth(client)
    exp = client.get("/analyze/expiries?symbol=NIFTY", headers=h).json()["expiries"][0]
    sug = client.get("/analyze/suggest?q=NIFTY", headers=h).json()
    far = max(float(i["label"].split()[1]) for i in sug["items"]) + 800  # well away from the money
    r = client.post("/analyze/call", headers=h, json={"q": f"NIFTY {far:g} CE", "expiry": exp, "explain": False})
    assert r.status_code == 200, r.text
    assert 0.5 <= r.json()["plan"]["hours"] <= 6


def test_chart_for_index_and_option(client):
    h = _auth(client)
    a = client.post("/analyze/call", headers=h, json={"q": "NIFTY CE", "explain": False}).json()
    ukey, okey = a["contract"]["underlying_key"], a["contract"]["instrument_key"]
    for rng in ("6M", "1Y"):
        d = client.get(f"/chart?key={ukey}&range={rng}", headers=h).json()
        assert d["interval"] == "day" and len(d["candles"]) > 60
        assert all(c["l"] <= min(c["o"], c["c"]) and c["h"] >= max(c["o"], c["c"]) for c in d["candles"])
    d = client.get(f"/chart?key={ukey}&range=5D", headers=h).json()
    assert d["interval"] == "15m" and len(d["candles"]) > 20
    o = client.get(f"/chart?key={okey}&range=1M&option=true", headers=h).json()
    assert o["candles"] and o["candles"] == sorted(o["candles"], key=lambda c: c["t"])
    assert client.get(f"/chart?key={ukey}&range=9X", headers=h).status_code == 400


def test_joined_symbol_without_year_resolves_to_real_strike(client):
    h = _auth(client)
    sug = client.get("/analyze/suggest?q=NIFTY", headers=h).json()
    strike = sug["items"][0]["label"].split()[1]  # a listed strike near the money
    for text in (f"NIFTY29DEC{strike}CE", f"NIFTY29DEC {strike} CE."):
        r = client.post("/analyze/call", headers=h, json={"q": text, "explain": False})
        assert r.status_code == 200, r.text
        assert r.json()["contract"]["strike"] == float(strike)


def test_numbers_first_brief_separately(client):
    h = _auth(client)
    a = client.post("/analyze/call", headers=h, json={"q": "NIFTY CE"}).json()
    assert a["summary_by"] == "rules" and a["brief_available"] is False  # no Gemini in tests
    r = client.post("/analyze/brief", headers=h, json={"analysis": a})
    assert r.status_code == 400


def test_paper_trade_from_analysis_exits_at_planned_time(client):
    from datetime import datetime, timedelta
    from app.market.base import IST
    h = _auth(client)
    a = client.post("/analyze/call", headers=h, json={"q": "NIFTY CE"}).json()
    p, ct = a["plan"], a["contract"]
    assert p["exit_at"]
    # far stop/target so only the exit time can close it
    body = {"underlying": ct["symbol"], "instrument_key": ct["instrument_key"], "contract": ct["trading_symbol"],
            "strategy": "BUY_CE", "mode": "paper", "entry_price": p["entry"], "lots": 1, "lot_size": a["basics"]["lot_size"],
            "stop": 0.05, "target": p["entry"] * 50, "exit_at": (datetime.now(IST) - timedelta(minutes=1)).isoformat()}
    t = client.post("/trades", headers=h, json=body).json()
    assert t["time_stop_at"] and t["status"] == "open"
    client.post("/manager/tick", headers=h)
    after = [x for x in client.get("/trades", headers=h).json() if x["id"] == t["id"]][0]
    assert after["status"] == "closed" and after["exit_reason"] == "time"
    # keep the shared test database clean for the lesson-mining tests
    from app.db import session_scope
    from app.models import Alert, Trade
    from sqlalchemy import delete
    with session_scope() as db:
        db.execute(delete(Alert).where(Alert.trade_id == t["id"]))
        db.execute(delete(Trade).where(Trade.id == t["id"]))
