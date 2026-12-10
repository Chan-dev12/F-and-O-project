"""Auto watch: morning list with entry prices, then an alert when a premium touches its entry."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.market.base import IST


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def _h(c):
    return {"Authorization": "Bearer " + c.post("/auth/login", json={"username": "admin", "password": "admin-pass-123"}).json()["token"]}


def test_settings_plan_and_entry_alert(client, monkeypatch):
    h = _h(client)
    st = client.put("/autowatch", headers=h, json={"on": True, "capital": 300000, "risk_pct": 3, "target_r": 1.5,
                                                    "hold_days": 3, "min_chance": 0.05, "symbols": "nifty, reliance"}).json()
    assert st["settings"]["on"] and st["settings"]["symbols"] == "NIFTY,RELIANCE"
    ideas = client.post("/autowatch/plan", headers=h).json()["ideas"]
    assert ideas, "demo data should give at least one idea"
    for i in ideas:
        assert i["stop"] < i["entry"] <= i["entry_high"] < i["price_at_pick"] and i["target"] > i["entry"]
        assert i["status"] == "watching" and "if it touches" in i["line"]

    # the premium drops into the entry zone -> one 'entry now' alert
    from app.state import services
    svc = services()
    first = ideas[0]
    C = svc.contexts.get(None)
    monkeypatch.setattr(C.live, "snapshot", lambda keys: {})
    monkeypatch.setattr(C.md, "ltp", lambda keys: {k: first["entry"] for k in keys})
    sent = svc.autowatch.check(datetime.now(IST))
    assert sent >= 1
    after = {i["id"]: i for i in client.get("/autowatch", headers=h).json()["ideas"]}
    assert after[first["id"]]["status"] == "triggered" and after[first["id"]]["triggered_price"] == first["entry"]
    alerts = client.get("/alerts", headers=h).json()
    items = alerts["items"] if isinstance(alerts, dict) else alerts
    assert any("Entry now" in a["title"] for a in items)
    assert svc.autowatch.check(datetime.now(IST)) == 0  # no repeat
    client.put("/autowatch", headers=h, json={"on": False})


def test_entry_plan_levels():
    from app.autowatch import entry_plan
    p = entry_plan({"entry_price": 100.0, "delta": 0.5}, {"daily_move_pct": 1.2}, 20000, 30, 2.0)
    assert p["stop"] < p["entry"] < 100 and p["entry_high"] < 100 and p["target"] == round(p["entry"] + 2 * (p["entry"] - p["stop"]), 2)
