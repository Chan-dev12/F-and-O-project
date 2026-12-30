"""Daily market wrap: facts computed in code, the write-up (Gemini or rules), scheduling and Telegram."""

from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.market.base import IST

H = {"X-App-Key": "test-key"}
CLOSE = datetime(2026, 12, 18, 15, 45, tzinfo=IST)   # a Friday, after the close
MIDDAY = datetime(2026, 12, 18, 11, 0, tzinfo=IST)


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c
    _clean()


def _clean():
    from sqlalchemy import delete

    from app.db import session_scope
    from app.models import MarketWrap

    with session_scope() as db:
        db.execute(delete(MarketWrap))


@pytest.fixture()
def svc(client):
    from app.state import services

    _clean()
    return services().wrap


class FakeTelegram:
    configured = True

    def __init__(self):
        self.sent = []

    def send(self, text, chat_id=None):
        self.sent.append((chat_id, text))
        return True, "sent"


def test_next_day_odds_counts_only_similar_days():
    from app.market_wrap import next_day_odds

    rng = np.random.default_rng(7)
    r = rng.normal(0.03, 0.9, 1500) / 100
    close = 20000 * np.cumprod(1 + r)
    df = pd.DataFrame({"ts": pd.bdate_range("2020-01-01", periods=1500), "open": close * 0.999, "high": close * 1.004,
                       "low": close * 0.995, "close": close})
    o = next_day_odds(df, -1.2, 0.1)
    assert o["n"] >= 30 and 0 <= o["up_pct"] <= 100 and 0 <= o["base_up_pct"] <= 100
    assert "fell about 1.2%" in o["like"]


def test_wrap_after_close_is_final_with_facts_and_tomorrow(svc):
    w = svc.generate(CLOSE)
    f, t = w["facts"], w["text"]
    n = f["indices"]["NIFTY"]
    assert w["final"] and w["by"] == "rules" and w["day"] == "2026-12-18"
    assert abs(n["close"] - n["prev_close"] - n["change"]) < 0.05 and n["low"] <= n["close"] <= n["high"]
    assert f["odds"]["n"] >= 30 and f["range"]["low"] < n["close"] < f["range"]["high"]
    assert 0.2 < f["range"]["sd_pct"] < 3, "a normal day's range is a fraction of a percent to a few percent"
    assert f["breadth"]["of"] > 0 and f["bias"] in ("bullish", "mildly bullish", "neutral", "mildly bearish", "bearish")
    assert t["headline"] and t["what_happened"] and "next day" in t["outlook"]


def test_midday_wrap_is_marked_so_far(svc):
    assert svc.generate(MIDDAY)["final"] is False


def test_gemini_writes_the_words_rules_are_the_fallback(svc, monkeypatch):
    from app.market_wrap import WrapText

    class Pool:
        def __init__(self, ok):
            self.ok, self.seen = ok, None

        def structured(self, system, user, schema):
            self.seen = user
            return WrapText(headline="Nifty gains on IT buying", what_happened="Opened flat, rallied after noon.",
                            drivers_up=["IT stocks rose"], drivers_down=[], outlook="History: next day higher 45% of the time.",
                            watch=["Support 26,944"]) if self.ok else None

    p = Pool(True)
    monkeypatch.setattr(svc, "pool", p)
    w = svc.generate(CLOSE)
    assert w["by"] == "gemini" and w["text"]["headline"] == "Nifty gains on IT buying"
    assert '"odds"' in p.seen and '"levels"' in p.seen, "Gemini gets the computed facts"
    monkeypatch.setattr(svc, "pool", Pool(False))
    assert svc.generate(CLOSE)["by"] == "rules"


def test_sent_once_after_the_close_and_never_at_the_weekend(svc, monkeypatch):
    from app.db import session_scope
    from app.models import User

    tg = FakeTelegram()
    monkeypatch.setattr(svc, "tg", tg)
    with session_scope() as db:
        u = db.query(User).filter(User.username == "admin").one()
        u.telegram_chat_id, u.wrap_telegram = "111", True
    assert svc.tick(datetime(2026, 12, 18, 15, 20, tzinfo=IST)) is False   # before 15:40
    assert svc.tick(CLOSE) is True
    assert svc.tick(CLOSE.replace(minute=50)) is False                        # once a day
    assert [c for c, _ in tg.sent] == ["111"]
    text = tg.sent[0][1]
    assert text.startswith("📊 Market wrap, Fri 18 Dec") and "Tomorrow (" in text and "Not advice" in text
    assert svc.tick(datetime(2026, 12, 19, 16, 0, tzinfo=IST)) is False      # Saturday
    with session_scope() as db:
        db.query(User).filter(User.username == "admin").one().wrap_telegram = False
    assert svc._chats() == []


def test_api(client, svc, monkeypatch):
    import app.api.news as news_api

    assert client.get("/news/wrap", headers=H).json()["wrap"] is None
    monkeypatch.setattr(svc, "clock", lambda: CLOSE)
    news_api._last_build[0] = 0.0
    r = client.post("/news/wrap/refresh", headers=H)
    assert r.status_code == 200 and r.json()["wrap"]["final"]
    assert client.post("/news/wrap/refresh", headers=H).status_code == 429
    got = client.get("/news/wrap", headers=H).json()
    assert got["days"] == ["2026-12-18"] and got["wrap"]["text"]["headline"]
    assert client.put("/news/wrap/prefs", headers=H, json={"telegram": False}).json() == {"telegram": False}
    assert client.get("/news/wrap/prefs", headers=H).json()["telegram"] is False
    client.put("/news/wrap/prefs", headers=H, json={"telegram": True})


# ---------------------------------------------------------------- NSE-wide breadth and movers
class FakeNse:
    enabled = True

    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def call(self, server, tool, **kw):
        self.calls.append((server, tool))
        return self.replies.get((server, tool))


def test_nse_breadth_and_movers_for_today():
    from datetime import date

    from app.market_wrap import nse_market

    day = date(2026, 12, 18)
    nse = FakeNse({
        ("bhavcopy", "get_market_breadth"): {"date": "17-Dec-2026", "advances": 900, "declines": 1100},  # yesterday's
        ("live", "cm_get_live_market_data"): {"name": "NIFTY 500", "advance": {"advances": "312", "declines": "181", "unchanged": "7"}},
        ("live", "nse_get_gainers"): {"data": [{"symbol": "TATAMOTORS", "pChange": "4.21", "lastPrice": "812.5"},
                                               {"symbol": "INFY", "pChange": 2.1, "lastPrice": 1900}]},
        ("live", "nse_get_losers"): [{"symbol": "ITC", "perChange": -2.4, "ltp": 401}],
    })
    out = nse_market(nse, day, live_ok=True)
    assert out["breadth"] == {"up": 312, "down": 181, "unchanged": 7}, "yesterday's end-of-day breadth is not used for today"
    assert "live" in out["breadth_source"]
    assert out["gainers"][0] == {"symbol": "TATAMOTORS", "change_pct": 4.21, "price": 812.5}
    assert out["losers"] == [{"symbol": "ITC", "change_pct": -2.4, "price": 401.0}]


def test_nse_end_of_day_preferred_and_unreachable_is_fine():
    from datetime import date

    from app.market_wrap import nse_market, rules_text

    day = date(2026, 12, 18)
    nse = FakeNse({("bhavcopy", "get_market_breadth"): {"date": "2026-12-18", "advances": 1500, "declines": 600}})
    out = nse_market(nse, day, live_ok=False)
    assert out["breadth"]["up"] == 1500 and out["breadth_source"] == "NSE end-of-day"
    assert all(s == "bhavcopy" for s, _ in nse.calls), "an older day never asks the live snapshot"
    assert nse_market(FakeNse({}), day, live_ok=True) is None
    assert nse_market(None, day, live_ok=True) is None
    f = {"indices": {"NIFTY": {"name": "Nifty", "change_pct": 0.5, "gap_pct": 0.1, "high_at": "14:00", "low_at": "09:30",
                               "close": 26000.0, "change": 130.0, "close_in_range": 0.8}},
         "nse": out, "breadth": {"up": 6, "down": 4, "of": 10}}
    assert "Across NSE, 1,500 stocks rose and 600 fell." in rules_text(f)["drivers_up"]


def test_wrap_includes_nse_when_reachable(svc, monkeypatch):
    monkeypatch.setattr(svc, "nse", FakeNse({("bhavcopy", "get_market_breadth"): {"advances": 1400, "declines": 700}}))
    w = svc.generate(CLOSE)
    assert w["facts"]["nse"]["breadth"]["up"] == 1400
    from app.market_wrap import telegram_text

    assert "NSE 1,400 up / 700 down" in telegram_text(w["day"], w["final"], w["facts"], w["text"])
