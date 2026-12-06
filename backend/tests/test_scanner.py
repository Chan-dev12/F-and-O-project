"""Momentum scanner: premium spikes with traded lots raise one alert with the reason; opening report at 9:20."""

from collections import deque
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from app.config import Settings
from app.market.base import IST, ChainSnapshot, Contract, OptionQuote
from app.scanner import MomentumScanner, change_over

EXP = date(2026, 12, 10)
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=IST)


def C(sym, strike, kind):
    return Contract(instrument_key=f"K|{sym}{strike:g}{kind}", trading_symbol=f"{sym}{strike:g}{kind}", underlying_symbol=sym,
                    underlying_key=f"U|{sym}", instrument_type=kind, strike=strike, expiry=EXP, lot_size=50, is_index=False)


class FakeMD:
    def __init__(self):
        self.t = 0
        self.cons = [C("ACME", k, t) for k in (90, 100, 110) for t in ("CE", "PE")]

    def contracts(self, syms):
        return {s: self.cons for s in syms if s == "ACME"}

    def option_chain(self, sym, ukey, exp, strikes_each_side=4):
        spot = 100 + (2.0 if self.t >= 6 else 0.1 * self.t)   # jump after minute 6
        qs = []
        for c in self.cons:
            base = 5.0 if c.instrument_type == "CE" else 6.0
            ltp = base * (1.6 if (c.instrument_type == "CE" and c.strike == 100 and self.t >= 6) else 1.0)
            vol = 1000 + self.t * (5000 if self.t >= 6 else 100)
            qs.append(OptionQuote(instrument_key=c.instrument_key, strike=c.strike, option_type=c.instrument_type, ltp=ltp,
                                  bid=ltp - 0.05, ask=ltp + 0.05, oi=100000, prev_oi=90000, volume=vol, close=base * 0.9,
                                  iv=20, delta=0.5, gamma=0.01, theta=-1, vega=1))
        return ChainSnapshot(underlying=sym, underlying_key=ukey, expiry=exp, spot=spot, ts=T0, quotes=qs)

    def daily_candles(self, key, years, symbol=None):
        return pd.DataFrame({"ts": [pd.Timestamp("2026-12-04", tz=IST)], "open": [99], "high": [100], "low": [98],
                             "close": [99.0], "volume": [1]})


class Ctx:
    def __init__(self, md):
        self.default = type("D", (), {"md": md})()

    def get(self, uid):
        return type("U", (), {"telegram_chat_id": None})()


def test_change_over_needs_enough_history():
    s = deque([(T0, 10.0, 0.0), (T0 + timedelta(minutes=2), 12.0, 100.0)])
    assert change_over(s, T0 + timedelta(minutes=2), 5) is None
    s.append((T0 + timedelta(minutes=5), 15.0, 400.0))
    pct, vol, mins = change_over(s, T0 + timedelta(minutes=5), 5)
    assert round(pct) == 50 and vol == 400 and mins == 5


def test_spike_alerts_once_with_reason(monkeypatch):
    md = FakeMD()
    sc = MomentumScanner(Settings(universe="ACME", momentum_symbols="", momentum_max_symbols=3, news_enabled=False),
                         Ctx(md), telegram=None, news=None)
    monkeypatch.setattr(MomentumScanner, "symbols", property(lambda self: ["ACME"]))
    sent = []
    monkeypatch.setattr(MomentumScanner, "_send", lambda self, key, kind, title, msg, level: sent.append((kind, title, msg)) or 1)
    alerts = []
    for m in range(0, 12):
        md.t = m
        alerts += [a for a in sc.tick(T0 + timedelta(minutes=m)) if a.get("type") != "opening"]
    assert len(alerts) == 1  # cooldown keeps it to one per symbol and side
    a = alerts[0]
    assert a["contract"] == "ACME100CE" and a["pct"] >= 15 and a["lots_traded"] >= 10
    assert a["why"]["type"] == "price" and "new high" in a["why"]["detail"]
    kind, title, msg = [x for x in sent if x[0] == "momentum"][0]
    assert kind == "momentum" and "+60%" in title and "Why:" in msg


def test_opening_report_once_a_day(monkeypatch):
    md = FakeMD()
    sc = MomentumScanner(Settings(universe="ACME", news_enabled=False), Ctx(md), telegram=None, news=None)
    monkeypatch.setattr(MomentumScanner, "symbols", property(lambda self: ["ACME"]))
    sent = []
    monkeypatch.setattr(MomentumScanner, "_send", lambda self, key, kind, title, msg, level: sent.append((kind, title, msg)) or 1)
    t = datetime(2026, 12, 7, 9, 21, tzinfo=IST)
    out = sc.tick(t) + sc.tick(t + timedelta(minutes=1))
    opens = [s for s in sent if s[0] == "opening"]
    assert len(opens) == 1 and "ACME" in opens[0][2] and "Options up most" in opens[0][2]
    assert any(o.get("type") == "opening" for o in out)


def test_admin_can_run_scan_and_toggle(client=None):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        tok = c.post("/auth/login", json={"username": "admin", "password": "admin-pass-123"}).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        st = c.get("/momentum/status", headers=h).json()
        assert "rules" in st and st["rules"]["pct_5m"] == 15.0
        r = c.post("/momentum/scan", headers=h)
        assert r.status_code == 200 and "alerts" in r.json()
        me = c.put("/me/settings", headers=h, json={"momentum_alerts": False}).json()
        assert me["user"]["momentum_alerts"] is False
        c.put("/me/settings", headers=h, json={"momentum_alerts": True})


def test_reason_uses_matching_news(monkeypatch):
    sc = MomentumScanner(Settings(news_enabled=False), Ctx(FakeMD()), telegram=None, news=None)
    now = T0
    rows = [{"title": "Acme wins ₹5,000 crore order", "symbols": ["ACME"], "scope": "stock", "direction": "bullish",
             "impact": "high", "source": "Mint", "link": "https://x", "published_at": (now - timedelta(minutes=12)).isoformat()},
            {"title": "Acme faces probe", "symbols": ["ACME"], "scope": "stock", "direction": "bearish",
             "impact": "medium", "source": "ET", "link": "https://y", "published_at": now.isoformat()}]
    import app.news as N
    monkeypatch.setattr(N, "news_rows", lambda *a, **k: rows)
    why = sc._why({"symbol": "ACME", "kind": "CE", "spot": 101}, None, now)
    assert why["type"] == "news" and "order" in why["headline"] and why["minutes_ago"] == 12
    why_put = sc._why({"symbol": "ACME", "kind": "PE", "spot": 99}, None, now)
    assert why_put["type"] == "news" and "probe" in why_put["headline"]
