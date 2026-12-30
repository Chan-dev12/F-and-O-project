import time
import pytest
from fastapi.testclient import TestClient

H = {"X-App-Key": "test-key"}


@pytest.fixture(scope="module")
def client():
    import app.agents.graph as graph_mod
    real = graph_mod.analyze_underlying

    def forced(symbol, df, *a, **k):  # make one setup active and "working" so the full debate runs
        rep = real(symbol, df, *a, **k)
        s = max(rep["setups"], key=lambda r: r["n"] if r["direction"] == "long" else -1)
        s.update(signal_active=True, verdict="working", grade="A", oos_avg_r=0.3, oos_win_rate=0.5, oos_n=12)
        rep["best_long"], rep["active"] = s, [s["test_id"]]
        return rep

    graph_mod.analyze_underlying = forced
    from app.main import app
    with TestClient(app) as c:
        yield c
    graph_mod.analyze_underlying = real


def wait(client, rid, states, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = client.get(f"/runs/{rid}", headers=H).json()
        if st["status"] in states:
            return st
        time.sleep(0.3)
    raise AssertionError(f"timeout, last status {st['status']}")


def test_auth_required(client):
    assert client.get("/runs").status_code == 401


def test_full_debate_with_pause_and_question(client):
    r = client.post("/runs", headers=H, json={"capital": 300000, "risk_pct": 2, "hold_days": 3,
                                              "universe": ["RELIANCE", "INFY", "NIFTY"], "max_candidates": 1})
    rid = r.json()["id"]
    st = wait(client, rid, {"paused", "completed", "failed"})
    assert st["status"] in ("paused", "completed"), st.get("error")
    events = client.get(f"/runs/{rid}/events", headers=H).json()["events"]
    types = {e["type"] for e in events}
    sl = [e for e in events if e["type"] == "shortlist"]
    assert sl, "the run lists the contracts most likely to hit your target"
    items = sl[-1]["payload"]["items"]
    assert items and all(0 <= i["p_target"] <= 1 for i in items)
    assert [i["p_target"] for i in items] == sorted((i["p_target"] for i in items), reverse=True)
    assert all(i["label"] and i["entry"] and i["target"] > i["entry"] > i["stop"] for i in items if i["kind"] in ("CE", "PE"))
    assert {"budget", "test", "live", "agent_done"} <= types
    # the debate names the contracts it is choosing between
    start = next(e for e in events if e["type"] == "candidate_start")
    assert start["payload"]["contracts"] and start["payload"]["contracts"][0]["trading_symbol"]
    assert all(c["label"] for c in start["payload"]["contracts"])  # readable names, e.g. "NIFTY 29 Dec 26500 Call"
    if st["status"] == "paused":
        assert st["interrupt"]["stage"] == "risk_gate"
        assert "betrayer" in {e["agent"] for e in events if e["type"] == "agent_done"}
        client.post(f"/runs/{rid}/resume", headers=H, json={"action": "ask", "question": "what if I hold for 5 days?"})
        st = wait(client, rid, {"paused", "failed"})
        ev2 = client.get(f"/runs/{rid}/events", headers=H).json()["events"]
        qa = [e for e in ev2 if e["type"] == "qa_answer"]
        assert qa and "WHAT-IF" in qa[-1]["payload"]["item"]["answer"]
        client.post(f"/runs/{rid}/resume", headers=H, json={"action": "continue"})
        st = wait(client, rid, {"completed", "failed"})
    assert st["status"] == "completed", st.get("error")
    res = st["summary"]["results"]
    assert res and res[0]["decision"] in ("TAKE", "WAIT", "SKIP", "NO_SETUP")


def test_budget_edit_during_debate(client):
    r = client.post("/runs", headers=H, json={"capital": 300000, "risk_pct": 2, "hold_days": 3, "target_r": 2.5,
                                              "universe": ["RELIANCE", "INFY", "NIFTY"], "max_candidates": 1})
    rid = r.json()["id"]
    assert r.json()["inputs"]["target_r"] == 2.5
    st = wait(client, rid, {"paused", "completed", "failed"})
    if st["status"] != "paused":
        pytest.skip("no proposal reached the verdict pause in this demo run")
    before = [e for e in client.get(f"/runs/{rid}/events", headers=H).json()["events"] if e["type"] == "verify"][-1]["payload"]["data"]
    out = client.post(f"/runs/{rid}/budget", headers=H, json={"capital": 900000, "risk_pct": 1}).json()
    assert out["ok"] and out["applied"] == "now"
    time.sleep(0.5)
    st = wait(client, rid, {"paused", "failed"})
    assert st["inputs"]["capital"] == 900000 and st["inputs"]["risk_pct"] == 1
    events = client.get(f"/runs/{rid}/events", headers=H).json()["events"]
    changed = [e for e in events if e["type"] == "budget_changed"]
    assert changed and changed[-1]["payload"]["changed"] == {"capital": 900000, "risk_pct": 1}
    after = [e for e in events if e["type"] == "verify"][-1]["payload"]["data"]
    if before.get("status") == "PROPOSE" and after.get("status") == "PROPOSE":
        assert after["max_loss"] <= 900000 * 0.01 + 1  # re-sized to the new max loss
    client.post(f"/runs/{rid}/resume", headers=H, json={"action": "continue"})
    st = wait(client, rid, {"completed", "failed"})
    assert st["status"] == "completed", st.get("error")
    late = client.post(f"/runs/{rid}/budget", headers=H, json={"capital": 100000})
    assert late.status_code == 409


def test_budget_cut_that_no_longer_fits_ends_cleanly(client):
    r = client.post("/runs", headers=H, json={"capital": 300000, "risk_pct": 2, "hold_days": 3,
                                              "universe": ["RELIANCE", "INFY", "NIFTY"], "max_candidates": 1})
    rid = r.json()["id"]
    st = wait(client, rid, {"paused", "completed", "failed"})
    if st["status"] != "paused":
        pytest.skip("no proposal reached the verdict pause in this demo run")
    client.post(f"/runs/{rid}/budget", headers=H, json={"capital": 2000, "risk_pct": 0.5})
    time.sleep(0.5)
    st = wait(client, rid, {"paused", "failed"})
    client.post(f"/runs/{rid}/resume", headers=H, json={"action": "continue"})
    st = wait(client, rid, {"completed", "failed"})
    assert st["status"] == "completed", st.get("error")
    assert st["summary"]["results"][0]["decision"] == "NO_SETUP"


def test_seed_lessons_and_weekly_report(client):
    out = client.post("/demo/seed", headers=H).json()
    assert out["decisions"] == 70
    lessons = client.get("/lessons", headers=H).json()
    texts = " ".join(l["text"] for l in lessons if l["active"])
    assert "the day before results" in texts, texts
    rep = client.get("/reports/weekly", headers=H).json()
    for k in ("trades", "judge", "betrayer", "setups", "insights"):
        assert k in rep
    weeks = client.get("/reports/weeks", headers=H).json()
    assert len(weeks) >= 5
    prev = client.get("/reports/weekly", headers=H, params={"week_start": weeks[2]}).json()
    assert prev["trades"]["closed"] >= 1
    allr = client.get("/reports/weekly", headers=H, params={"overall": "true"}).json()
    assert allr["period"] == "overall" and allr["by_week"]
    assert allr["trades"]["closed"] >= prev["trades"]["closed"] + rep["trades"]["closed"]
    assert allr["trades"]["closed"] == sum(w["trades"] for w in allr["by_week"])
    assert allr["week_start"] <= weeks[-1]


def test_journal_trade_round_trip(client):
    t = client.post("/trades", headers=H, json={"underlying": "INFY", "contract": "INFY test", "strategy": "BUY_STOCK",
                                                "entry_price": 100, "lots": 10, "lot_size": 1, "stop": 95, "target": 110}).json()
    closed = client.post(f"/trades/{t['id']}/close", headers=H, json={"exit_price": 110, "charges": 10}).json()["trade"]
    assert closed["pnl"] == 90 and closed["r_multiple"] == 1.8


def test_calendar_and_quotes(client):
    assert client.post("/calendar", headers=H, json={"symbol": "INFY", "date": "2030-01-10", "kind": "results"}).status_code == 200
    q = client.get("/quotes", headers=H, params={"keys": "DEMO_EQ|INFY"}).json()
    assert q["DEMO_EQ|INFY"]["ltp"] > 0
