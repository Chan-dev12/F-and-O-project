"""GIFT Nifty: feed parsing, manual level, implied gap and the pre-open objection."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.market.giftnifty import GiftNifty, dig

H = {"X-App-Key": "test-key"}


def test_dig_paths():
    assert dig({"data": {"ltp": "24,500.5"}}, "data.ltp") == "24,500.5"
    assert dig({"result": [{"last": 1}]}, "result.0.last") == 1


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def test_feed_manual_and_gap(client):
    from app.state import services

    svc = services()
    g = GiftNifty(Settings(gift_nifty_url="https://example.com/g", gift_nifty_field="data.ltp"), svc.contexts.default,
                  http_get=lambda url: {"data": {"ltp": "1,234,567"}})
    assert g.fetch() is None and "unlikely" in g.last_error  # rejects nonsense
    g._get = lambda url: {"data": {"ltp": "26,000"}}
    assert g.fetch() == 26000.0
    snap = g.snapshot()
    assert snap["level"] == 26000.0 and snap["source"] == "feed" and not snap["stale"]
    assert snap["nifty_ref"] and snap["implied_gap_pct"] is not None

    r = client.post("/market/gift-nifty", headers=H, json={"level": 25000})
    assert r.status_code == 200 and r.json()["source"] == "manual" and r.json()["by"] == "admin"
    assert client.get("/market/gift-nifty", headers=H).json()["level"] == 25000
    assert client.post("/market/gift-nifty", headers=H, json={"level": 5}).status_code == 422


def test_gap_against_trade_is_an_objection():
    from app.agents.brains import offline_betrayer

    rep = {"setups": [], "context": {"trend": {"label": "sideways"}}, "similar_days": {}}
    cand = {"report": rep, "options": {"contracts": [], "futures": [], "spreads": [], "oi": []}, "gift": {"implied_gap_pct": -1.1, "level": 1, "as_of": "x", "source": "manual"}}
    out, _ = offline_betrayer(cand, {"direction": "long"}, [])
    assert any("gap down" in o.claim for o in out.objections)
