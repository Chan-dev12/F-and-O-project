"""Autopilot: daily numbers, picks, chart-gated entry, AI veto, guardrails, the unlock gate and real orders."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

H = {"X-App-Key": "test-key"}
TODAY = {"capital": 200000, "sl_pct": 2, "target_pct": 4, "hold_days": 3}
ENTER = {"action": "ENTER", "setup": "breakout", "reasons": ["Breakout: closed above resistance 100 on 2.0x normal volume."],
         "waiting_for": None, "invalidation": 99.0}


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c
    _clean()


def _clean():
    from sqlalchemy import delete

    from app.db import session_scope
    from app.models import Alert, AutopilotCall, AutopilotDay, AutopilotEvent, BrokerOrder, Trade, User

    with session_scope() as db:
        for m in (Alert, BrokerOrder, Trade, AutopilotCall, AutopilotDay, AutopilotEvent):
            db.execute(delete(m))
        for u in db.query(User).all():
            u.autopilot = None


@pytest.fixture()
def ap(client, monkeypatch):
    import app.api.autopilot as api_mod
    from app.state import services

    _clean()
    monkeypatch.setattr(api_mod, "_kick", lambda *a, **k: None)  # the tests drive each pass themselves
    ap = services().autopilot
    monkeypatch.setattr(ap, "deep_inline", True)  # deep analysis in the same thread, so tests can read it
    monkeypatch.setattr("app.deep_analysis._news", lambda svc, sym: [])  # no network in tests
    return ap


def _uid():
    from app.db import session_scope
    from app.models import User

    with session_scope() as db:
        return db.query(User).filter(User.username == "admin").one().id


def _now(h=10, m=0):
    from app.market.base import now_ist

    return now_ist().replace(hour=h, minute=m, second=0, microsecond=0)


def _rows(model, **kw):
    from app.db import session_scope

    with session_scope() as db:
        q = db.query(model)
        for k, v in kw.items():
            q = q.filter(getattr(model, k) == v)
        rows = q.all()
        for r in rows:
            db.expunge(r)
        return rows


def test_no_numbers_no_trading(client, ap):
    from app.models import AutopilotCall, AutopilotEvent

    client.put("/autopilot/settings", headers=H, json={"on": True})
    ap.run_user(_uid(), _now())
    assert not _rows(AutopilotCall)
    assert any(e.kind == "skip" for e in _rows(AutopilotEvent))


def test_target_must_beat_the_house_minimum(client, ap):
    r = client.post("/autopilot/today", headers=H, json={**TODAY, "target_pct": 3})
    assert r.status_code == 422 and "at least" in r.json()["detail"]


def test_chart_signal_then_paper_trade(client, ap, monkeypatch):
    import app.autopilot as mod
    from app.models import AutopilotCall, Trade

    st = client.post("/autopilot/today", headers=H, json=TODAY).json()
    assert st["today"]["max_loss"] == 4000 and st["today"]["target_r"] == 2 and st["settings"]["on"]
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: {"action": "WAIT", "setup": None, "reasons": ["No entry signal."],
                                                             "waiting_for": "a dip into support 100", "invalidation": None})
    ap.run_user(_uid(), _now())
    calls = _rows(AutopilotCall)
    assert calls and all(c.status == "watching" for c in calls)
    assert all(c.max_loss <= 4000 for c in calls) and "Waiting for a dip" in calls[0].note
    assert not _rows(Trade)

    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: ENTER)
    ap.run_user(_uid(), _now(10, 15), force=True)
    trades = _rows(Trade)
    assert len(trades) == 1, "one trade a day by default"
    t = trades[0]
    assert t.mode == "paper" and "source:autopilot" in t.tags and "data:demo" in t.tags
    assert (t.entry_price - t.stop) * t.lots * t.lot_size <= 4000 + 1
    assert abs((t.target - t.entry_price) - 2 * (t.entry_price - t.stop)) < 0.05
    calls = _rows(AutopilotCall)
    assert sum(c.status == "entered" for c in calls) == 1
    others = [(c.label, c.status, c.note) for c in calls if c.status != "entered"]
    assert all(st == "skipped" and "Daily limit" in note for _, st, note in others), others
    entered = next(c for c in calls if c.status == "entered")
    assert entered.review["decision"] == "TAKE" and entered.review["by"] == "rules"

    st = client.get("/autopilot", headers=H).json()
    assert st["open_trades"] and any(e["kind"] == "entry" for e in st["events"])


def test_ai_review_can_veto(client, ap, monkeypatch):
    import app.autopilot as mod
    from app.models import AutopilotCall, Trade

    client.post("/autopilot/today", headers=H, json=TODAY)
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: ENTER)
    monkeypatch.setattr(mod, "review", lambda pool, ctx: {"decision": "SKIP", "confidence": 0.2, "market_type": "volatile",
                                                         "reasons": ["RBI policy surprise is bearish for banks."], "risks": [], "by": "gemini"})
    ap.run_user(_uid(), _now(), force=True)
    assert not _rows(Trade)
    calls = _rows(AutopilotCall)
    assert calls and all(c.status == "skipped" for c in calls)
    assert "AI review said skip" in calls[0].note


def test_rules_review_vetoes_news_against_the_trade():
    from app.autopilot_ai import review

    ctx = {"call": {"symbol": "HDFCBANK", "direction": 1, "p_target": 0.4, "expected": 300},
           "chart": {"setup": "pullback"}, "market": {"label": "trending up"}, "events": [],
           "news": [{"title": "HDFC Bank results miss estimates, NPAs jump", "impact": "high", "direction": "bearish"}]}
    r = review(None, ctx)
    assert r["decision"] == "SKIP" and "news" in r["reasons"][0].lower()
    ctx["news"] = []
    assert review(None, ctx)["decision"] == "TAKE"


def test_pause_stops_new_entries(client, ap, monkeypatch):
    import app.autopilot as mod
    from app.models import Trade

    client.post("/autopilot/today", headers=H, json=TODAY)
    client.post("/autopilot/pause", headers=H, json={"paused": True})
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: ENTER)
    ap.run_user(_uid(), _now(), force=True)
    assert not _rows(Trade)
    assert client.post("/autopilot/pause", headers=H, json={"paused": False}).json()["settings"]["paused"] is False


def test_real_mode_unlocks_only_after_profitable_live_paper_trades(client, ap):
    from app.config import get_settings
    from app.db import session_scope
    from app.market.base import today_ist
    from app.models import Trade

    uid = _uid()
    r = client.put("/autopilot/settings", headers=H, json={"mode": "real"})
    assert r.status_code == 409 and "paper trade" in r.json()["detail"]
    with session_scope() as db:
        for i in range(30):  # demo-data trades never count
            db.add(Trade(user_id=uid, underlying="X", contract="X", strategy="BUY_CE", mode="paper", entry_price=10, lots=1, lot_size=1,
                         status="closed", pnl=50, exit_reason="target", time_stop_date=today_ist(),
                         tags=["source:autopilot", "data:demo"]))
    from app.autopilot import paper_record

    with session_scope() as db:
        assert not paper_record(db, uid, get_settings())["unlocked"]
        for i in range(30):
            db.add(Trade(user_id=uid, underlying="X", contract="X", strategy="BUY_CE", mode="paper", entry_price=10, lots=1, lot_size=1,
                         status="closed", pnl=50 if i % 3 else -40, exit_reason="target" if i % 3 else "stop",
                         time_stop_date=today_ist(), tags=["source:autopilot"]))
    with session_scope() as db:
        rec = paper_record(db, uid, get_settings())
    assert rec["unlocked"] and rec["trades"] == 30 and rec["net_pnl"] > 0 and rec["demo_trades"] == 30
    r = client.put("/autopilot/settings", headers=H, json={"mode": "real"})
    assert r.status_code == 409 and "Angel One is not connected" in r.json()["detail"]


# ---------------------------------------------------------------- real orders against a simulated broker
class FakeBroker:
    name, live = "fake-angel", True

    def __init__(self):
        self.orders, self.placed, self.cancelled, self.gtts, self.gtt_cancelled = {}, [], [], [], []
        self.pos: dict[str, int] = {}

    def funds(self):
        from app.market.broker import Funds

        return Funds(available_cash=1_000_000, net=1_000_000, source="fake")

    def tradingsymbol(self, key):
        return key

    def place_legs(self, legs):
        from app.market.broker import OrderResult

        ids = []
        for leg in legs:
            oid = f"O{len(self.placed) + 1}"
            self.placed.append(leg)
            self.orders[oid] = {"orderid": oid, "status": "open", "filledshares": "0", "averageprice": "0", "leg": leg}
            ids.append(oid)
        return OrderResult(ok=True, order_ids=ids, message="placed")

    def fill(self, oid, price):
        o = self.orders[oid]
        leg = o["leg"]
        o.update(status="complete", filledshares=str(leg.quantity), averageprice=str(price))
        self.pos[leg.instrument_key] = self.pos.get(leg.instrument_key, 0) + (leg.quantity if leg.side == "BUY" else -leg.quantity)

    def order_book(self):
        return [{k: v for k, v in o.items() if k != "leg"} for o in self.orders.values()]

    def cancel_order(self, oid):
        self.cancelled.append(oid)
        self.orders[oid]["status"] = "cancelled"
        return True

    def create_stoploss_gtt(self, leg, trigger, limit_price):
        self.gtts.append((leg.instrument_key, trigger))
        return f"G{len(self.gtts)}"

    def cancel_gtt(self, gid, key):
        self.gtt_cancelled.append(gid)
        return True

    def positions(self):
        return [SimpleNamespace(instrument_key=k, net_qty=q) for k, q in self.pos.items()]

    def holdings(self):
        return []

    def margin_for(self, legs):
        return sum(l.price * l.quantity for l in legs), True


def _real_setup(client, ap, monkeypatch):
    import app.autopilot as mod
    from app.state import services

    demo = services().ctx(_uid())
    broker = FakeBroker()
    C = SimpleNamespace(md=demo.md, live=demo.live, broker=broker, orders_enabled=True, telegram_chat_id=None, data_mode="live")
    monkeypatch.setattr(ap, "contexts", SimpleNamespace(get=lambda uid: C))
    monkeypatch.setattr(mod, "paper_record", lambda db, uid, s: {"trades": 30, "needed": 30, "net_pnl": 900, "wins": 20, "unlocked": True,
                                                                  "win_rate": 0.66, "target_rate": 0.6, "avg_chance": 0.4, "demo_trades": 0})
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: ENTER)
    client.post("/autopilot/today", headers=H, json=TODAY)
    from app.db import session_scope
    from app.models import User

    with session_scope() as db:
        u = db.get(User, _uid())
        u.autopilot = {**mod.prefs(u), "on": True, "mode": "real"}
    return broker, C


def test_real_entry_fill_gtt_and_target_exit(client, ap, monkeypatch):
    from app.models import AutopilotCall, BrokerOrder, Trade

    broker, C = _real_setup(client, ap, monkeypatch)
    uid, now = _uid(), _now(10, 0)
    ap.run_user(uid, now, force=True)
    call = next(c for c in _rows(AutopilotCall) if c.status == "ordered")
    assert call.mode == "real" and broker.placed[0].side == "BUY" and broker.placed[0].order_type == "LIMIT"
    assert not _rows(Trade), "no journal trade until the broker confirms the fill"
    assert _rows(BrokerOrder)

    broker.fill(call.order_id, call.entry)
    ap.run_user(uid, now + timedelta(minutes=1))
    t = _rows(Trade)[0]
    assert t.mode == "real" and t.entry_price == call.entry and broker.gtts, "filled: journal trade + GTT stop"
    call = _rows(AutopilotCall, id=call.id)[0]
    assert call.status == "entered" and call.gtt_id

    monkeypatch.setattr(ap, "_prices", lambda C_, keys: {k: t.target + 0.5 for k in keys})  # price reaches the target
    ap.run_user(uid, now + timedelta(minutes=5))
    sell = broker.placed[-1]
    assert sell.side == "SELL" and sell.quantity == t.lots * t.lot_size and broker.gtt_cancelled == [call.gtt_id]
    exit_id = _rows(AutopilotCall, id=call.id)[0].exit_order_id
    broker.fill(exit_id, t.target)
    ap.run_user(uid, now + timedelta(minutes=6))
    t = _rows(Trade, id=t.id)[0]
    assert t.status == "closed" and t.exit_reason == "target" and t.pnl is not None


def test_unfilled_real_entry_is_cancelled(client, ap, monkeypatch):
    from app.models import AutopilotCall, Trade

    broker, C = _real_setup(client, ap, monkeypatch)
    uid, now = _uid(), _now(10, 0)
    ap.run_user(uid, now, force=True)
    call = next(c for c in _rows(AutopilotCall) if c.status == "ordered")
    ap.run_user(uid, now + timedelta(minutes=11))
    assert broker.cancelled == [call.order_id]
    assert _rows(AutopilotCall, id=call.id)[0].status == "expired" and not _rows(Trade)


def test_position_already_closed_at_broker(client, ap, monkeypatch):
    from app.models import AutopilotCall, Trade

    broker, C = _real_setup(client, ap, monkeypatch)
    uid, now = _uid(), _now(10, 0)
    ap.run_user(uid, now, force=True)
    call = next(c for c in _rows(AutopilotCall) if c.status == "ordered")
    broker.fill(call.order_id, call.entry)
    ap.run_user(uid, now + timedelta(minutes=1))
    broker.pos.clear()  # the GTT stop fired at the exchange
    t = _rows(Trade)[0]
    monkeypatch.setattr(ap, "_prices", lambda C_, keys: {k: t.target + 1 for k in keys})
    ap.run_user(uid, now + timedelta(minutes=5))
    t = _rows(Trade, id=t.id)[0]
    assert t.status == "closed" and t.exit_reason == "closed at broker"
    assert broker.placed[-1].side == "BUY", "never sells what is not held"


def test_late_entry_judged_by_the_underlying_not_the_premium(client, ap, monkeypatch):
    import app.autopilot as mod
    from app.db import session_scope
    from app.models import AutopilotCall, Trade

    client.post("/autopilot/today", headers=H, json=TODAY)
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: {"action": "WAIT", "setup": None, "reasons": ["x"],
                                                             "waiting_for": "y", "invalidation": None})
    ap.run_user(_uid(), _now())
    with session_scope() as db:  # pretend every stock/index already ran most of the way to the target since the pick
        for c in db.query(AutopilotCall).all():
            assert c.pick_spot, "the pick remembers the stock/index price"
            c.pick_spot = c.pick_spot / (1 + c.direction * abs(c.move_to_target_pct) / 100 * 0.8)
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: ENTER)
    ap.run_user(_uid(), _now(10, 15), force=True)
    assert not _rows(Trade)
    assert all("too late to chase" in c.note for c in _rows(AutopilotCall))


def test_premium_jump_after_breakout_still_enters(client, ap, monkeypatch):
    """Option premiums jump 5-10% on a breakout bar while the stock barely moves: that is the entry, not a reason to wait."""
    import app.autopilot as mod
    from app.models import AutopilotCall, Trade

    client.post("/autopilot/today", headers=H, json=TODAY)
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: {"action": "WAIT", "setup": None, "reasons": ["x"],
                                                             "waiting_for": "y", "invalidation": None})
    ap.run_user(_uid(), _now())
    entries = {c.instrument_key: c.entry for c in _rows(AutopilotCall)}
    real_prices = ap._prices
    monkeypatch.setattr(ap, "_prices", lambda C_, keys: {**real_prices(C_, keys),
                                                         **{k: entries[k] * 1.08 for k in keys if k in entries}})
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: ENTER)
    ap.run_user(_uid(), _now(10, 15), force=True)
    assert _rows(Trade), [c.note for c in _rows(AutopilotCall)]


def test_nothing_found_says_why_and_suggests(client, ap):
    from app.models import AutopilotDay

    client.post("/autopilot/today", headers=H, json={"capital": 10000, "sl_pct": 2, "target_pct": 4, "hold_days": 3})
    ap.run_user(_uid(), _now())
    info = _rows(AutopilotDay)[0].plan_info
    assert info["recommended"] == 0 and info["fitting"] > 0
    assert sum(info["blocked"].values()) > 0, "every fitting contract has a reason"
    assert isinstance(info["suggestions"], list)
    st = client.get("/autopilot", headers=H).json()
    assert st["today"]["plan_info"]["blocked"] == info["blocked"]



def test_looks_for_calls_every_five_minutes(client, ap, monkeypatch):
    import app.autopilot as mod
    from app.models import AutopilotCall, AutopilotDay, AutopilotEvent

    client.post("/autopilot/today", headers=H, json=TODAY)
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: {"action": "WAIT", "setup": None, "reasons": ["x"],
                                                             "waiting_for": "y", "invalidation": None})
    scans = []
    real = ap.plan
    monkeypatch.setattr(ap, "plan", lambda *a, **k: scans.append(a[-1]) or real(*a, **k))
    ap.run_user(_uid(), _now(9, 20))
    ap.run_user(_uid(), _now(9, 31))
    first = {c.instrument_key: c.id for c in _rows(AutopilotCall) if c.status == "watching"}
    assert first, [(c.status, c.note) for c in _rows(AutopilotCall)]
    for h, m in ((9, 33), (9, 36), (9, 41), (14, 31)):
        ap.run_user(_uid(), _now(h, m))
    assert scans == ["09:31", "09:36", "09:41"], "before 09:30 / within 5 minutes / after the last entry: no scan"
    now_watching = {c.instrument_key: c.id for c in _rows(AutopilotCall) if c.instrument_key in first}
    assert now_watching == first, "calls still recommended keep watching, same row"
    plans = [e for e in _rows(AutopilotEvent) if e.kind == "plan"]
    assert len(plans) == 1, "only scans that add calls are logged"
    assert _rows(AutopilotDay)[0].plan_info["scans"] == 3


def test_nothing_found_is_logged_once(client, ap, monkeypatch):
    import app.autopilot as mod
    from app.models import AutopilotEvent

    client.post("/autopilot/today", headers=H, json={"capital": 10000, "sl_pct": 2, "target_pct": 4, "hold_days": 3})
    suggested = []
    monkeypatch.setattr(ap, "_suggest", lambda *a, **k: suggested.append(1) or [])
    for m in (31, 36, 41):
        ap.run_user(_uid(), _now(9, m))
    nothing = [e for e in _rows(AutopilotEvent) if e.kind == "plan" and "nothing worth" in e.message]
    assert len(nothing) == 1
    assert len(suggested) == 1, "suggestions are re-checked at most every 30 minutes"


def test_event_in_hold_is_explained_and_not_suggested(client, ap):
    """A passed pick dropped for an RBI/Fed/results date is shown with its reason, and 'Use this' never offers a hold
    that the same event would block again (it used to flip between 1 and 2 days)."""
    from datetime import timedelta

    from app.db import session_scope
    from app.models import AutopilotCall, AutopilotDay, CalendarEvent

    now = _now(9, 31)
    with session_scope() as db:  # a market-wide event tomorrow: inside every hold
        ev = CalendarEvent(symbol="*", date=now.date() + timedelta(days=1), kind="rbi", note="RBI policy (test)")
        db.add(ev)
    try:
        client.post("/autopilot/today", headers=H, json=TODAY)
        ap.run_user(_uid(), now)
    finally:
        with session_scope() as db:
            db.query(CalendarEvent).filter(CalendarEvent.note == "RBI policy (test)").delete()
    info = _rows(AutopilotDay)[0].plan_info
    assert info["recommended"] > 0 and not _rows(AutopilotCall)
    assert info["left_out"] and all("RBI policy" in x["why"] for x in info["left_out"])
    assert info["suggestions"] == [], "no setting avoids the event, so nothing is offered"


def test_every_new_call_gets_a_deep_analysis_and_the_review_reads_it(client, ap, monkeypatch):
    import app.autopilot as mod
    from app.models import AutopilotCall

    client.post("/autopilot/today", headers=H, json=TODAY)
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: {"action": "WAIT", "setup": None, "reasons": ["x"],
                                                             "waiting_for": "y", "invalidation": None})
    ap.run_user(_uid(), _now())
    calls = _rows(AutopilotCall)
    from app.models import AutopilotDay, AutopilotEvent
    assert calls, (_rows(AutopilotDay)[0].plan_info, [e.message for e in _rows(AutopilotEvent)])
    assert all(c.deep for c in calls)
    for c in calls:
        d = c.deep
        est = d["estimate"]
        assert abs(est["win"] + est["loss"] + est["time"] - 1) < 0.02
        assert d["model"]["win"] == c.p_target
        assert d["history"]["n"] > 100, "the stock's own record over the candle history"
        assert d["candles"]["trend"] in ("up", "down", "sideways")
        if c.kind in ("CE", "PE"):
            g = d["greeks"]
            assert g and (g["delta"] > 0) == (c.kind == "CE") and g["theta_day"] < 0
            assert d["expiry"]["dte"] >= 0
    st = client.get("/autopilot", headers=H).json()
    assert st["calls"][0]["deep"]["estimate"]

    seen = {}
    monkeypatch.setattr(mod, "review", lambda pool, ctx: seen.update(ctx) or {"decision": "SKIP", "confidence": 0.5,
                                                                             "market_type": "x", "reasons": ["test"], "risks": [], "by": "rules"})
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: ENTER)
    ap.run_user(_uid(), _now(10, 15), force=True)
    assert seen["deep_analysis"]["win"] is not None and "for" in seen["deep_analysis"]


def test_deep_refresh_endpoint(client, ap, monkeypatch):
    import app.autopilot as mod

    client.post("/autopilot/today", headers=H, json=TODAY)
    monkeypatch.setattr(mod, "decide", lambda ch, d, t=None: {"action": "WAIT", "setup": None, "reasons": ["x"],
                                                             "waiting_for": "y", "invalidation": None})
    ap.run_user(_uid(), _now())
    cid = client.get("/autopilot", headers=H).json()["calls"][0]["id"]
    r = client.post(f"/autopilot/calls/{cid}/deep", headers=H)
    assert r.status_code == 200 and next(c for c in r.json()["calls"] if c["id"] == cid)["deep"]["estimate"]
    assert client.post("/autopilot/calls/nope/deep", headers=H).status_code == 404
