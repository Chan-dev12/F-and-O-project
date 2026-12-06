"""Order ticket (paper), account page, alerts, trade manager and the chat assistant, in demo mode."""

import pytest
from fastapi.testclient import TestClient

H = {"X-App-Key": "test-key"}


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c
    from sqlalchemy import delete

    from app.db import session_scope
    from app.models import Alert, BrokerOrder, Decision, Lesson, Trade

    with session_scope() as db:  # leave an empty journal for the other test modules
        for m in (Alert, BrokerOrder, Trade, Decision, Lesson):
            db.execute(delete(m))


def _proposal(decision="TAKE"):
    """A real demo option with a verified-looking thesis, stored as a Judge decision."""
    from app.db import session_scope
    from app.market.demo import DemoMarket
    from app.config import get_settings
    from app.models import Decision, Run

    md = DemoMarket(get_settings())
    calls = [x for x in md.contracts(["INFY"])["INFY"] if x.instrument_type == "CE"]
    c = sorted(calls, key=lambda x: (x.expiry, -x.strike))[4]  # a cheap out-of-the-money call
    px = md.ltp([c.instrument_key])[c.instrument_key]
    v = {"status": "PROPOSE", "kind": "CE", "strategy": "BUY_CE", "instrument_key": c.instrument_key, "entry": px,
         "stop": round(px * 0.7, 2), "target": round(px * 1.6, 2), "lots": 1, "lot_size": c.lot_size, "max_loss": round(px * 0.3 * c.lot_size),
         "capital_used": round(px * c.lot_size), "reward_risk": 2.0, "dte": 10, "worst_case_loss": round(px * c.lot_size),
         "thesis": {"entry_zone_low": px * 0.9, "entry_zone_high": px * 1.1}}
    from app.models import User

    with session_scope() as db:
        admin = db.query(User).filter(User.username == "admin").one()
        run = Run(user_id=admin.id, inputs={"capital": 1_000_000, "risk_pct": 2, "tolerance_pct": 10, "hold_days": 3})
        db.add(run)
        db.flush()
        d = Decision(user_id=admin.id, run_id=run.id, underlying="INFY", instrument_key=c.instrument_key, contract=c.trading_symbol, strategy="BUY_CE",
                     direction="long", decision=decision, entry=px, stop=v["stop"], target=v["target"], time_stop_days=3,
                     lots=1, lot_size=c.lot_size, max_loss=v["max_loss"], capital_used=v["capital_used"], reward_risk=2.0,
                     thesis=v, verdict={"summary": "test"})
        db.add(d)
        db.flush()
        return d.id, px


def test_order_ticket_paper_flow(client):
    did, px = _proposal()
    pv = client.post("/orders/preview", headers=H, json={"decision_id": did}).json()
    assert pv["broker"] == "paper" and not pv["live"] and len(pv["legs"]) == 1
    assert pv["legs"][0]["order_type"] == "LIMIT" and pv["legs"][0]["side"] == "BUY"
    assert pv["gtt"] and pv["gtt"]["side"] == "SELL"
    assert not pv["blocking"], [c for c in pv["checks"] if not c["ok"]]
    bad = client.post("/orders/place", headers=H, json={"token": pv["token"], "confirm": "yes"})
    assert bad.status_code == 400
    ok = client.post("/orders/place", headers=H, json={"token": pv["token"], "confirm": "place order"}).json()
    assert ok["ok"] and ok["paper"] and ok["trade_id"]
    again = client.post("/orders/place", headers=H, json={"token": pv["token"], "confirm": "PLACE ORDER"})
    assert again.status_code == 410  # tokens are single-use
    orders = client.get("/account/orders", headers=H).json()
    assert orders["app_orders"][0]["status"] == "placed"
    alerts = client.get("/alerts", headers=H).json()
    assert any(a["kind"] == "order" for a in alerts["items"])


def test_skip_verdict_is_blocked(client):
    did, _ = _proposal("SKIP")
    pv = client.post("/orders/preview", headers=H, json={"decision_id": did}).json()
    assert pv["blocking"] and any(c["check"] == "Judge's verdict" and not c["ok"] for c in pv["checks"])


def test_account_page(client):
    a = client.get("/account", headers=H).json()
    assert a["broker"] == "paper" and a["funds"]["available_cash"] > 0
    assert "open_risk" in a["heat"] and "pnl" in a["day"]
    assert a["greeks"] is not None and "totals" in a["greeks"]


def test_trade_manager_closes_paper_trade_at_stop_once(client):
    did, px = _proposal()
    from app.db import session_scope
    from app.models import Decision

    with session_scope() as db:
        key = db.get(Decision, did).instrument_key
    t = client.post("/trades", headers=H, json={"decision_id": did, "underlying": "INFY", "instrument_key": key,
                                                "contract": "INFY test CE", "strategy": "BUY_CE", "entry_price": px * 2,
                                                "lots": 1, "lot_size": 1, "stop": px * 1.5, "target": px * 4}).json()
    made = client.post("/manager/tick", headers=H).json()["alerts"]
    assert {"kind": "stop", "trade_id": t["id"]} in made
    closed = [x for x in client.get("/trades", headers=H).json() if x["id"] == t["id"]][0]
    assert closed["status"] == "closed" and closed["exit_reason"] == "stop"
    assert client.post("/manager/tick", headers=H).json()["alerts"] == []  # no duplicate alerts


def test_telegram_not_configured_is_reported(client):
    r = client.post("/alerts/test", headers=H).json()
    assert r["ok"] is False and "TELEGRAM_BOT_TOKEN" in r["message"]  # the server token is checked first


def test_assistant_streams_offline_answer(client):
    with client.stream("POST", "/assistant/chat", headers=H,
                       json={"messages": [{"role": "user", "content": "How is INFY and my account?"}], "page": "/account"}) as r:
        body = "".join(r.iter_text())
    assert "event: token" in body and "event: done" in body and "Offline mode" in body
