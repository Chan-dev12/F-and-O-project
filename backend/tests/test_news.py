"""Web news: RSS parsing, rule classification, refresh into the database, calendar events and alerts."""

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.market.base import today_ist
from app.news import NewsService, _event_date, classify_rules, news_for_symbol, parse_rss

H = {"X-App-Key": "test-key"}
NOW = datetime.now(timezone.utc)


def rss(items):
    body = "".join(
        f"<item><title>{t} - {src}</title><link>https://example.com/{i}</link>"
        f"<pubDate>{format_datetime(NOW - timedelta(hours=h))}</pubDate><source url='https://x'>{src}</source></item>"
        for i, (t, src, h) in enumerate(items))
    return f"<?xml version='1.0'?><rss><channel><title>x</title>{body}</channel></rss>"


def test_parse_rss_strips_source_and_dates():
    items = parse_rss(rss([("RBI keeps repo rate unchanged", "Mint", 1), ("Old story", "ET", 2)]))
    assert items[0]["title"] == "RBI keeps repo rate unchanged" and items[0]["source"] == "Mint"
    assert items[0]["published_at"].tzinfo is not None


def test_rules_classifier_and_event_dates():
    pub = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
    r = classify_rules({"title": "Infosys Q3 results on January 15; profit seen rising", "published_at": pub, "region": "stock"}, ["INFY", "TCS"])
    assert r["kind"] == "results" and r["symbols"] == ["INFY"] and r["impact"] == "high"
    assert r["event_date"].isoformat() == "2027-01-15"
    m = classify_rules({"title": "Crude oil prices plunge as OPEC raises output", "published_at": pub, "region": "world"}, ["INFY"])
    assert m["kind"] == "commodity" and m["direction"] == "bearish" and m["scope"] == "market"
    assert _event_date("RBI policy meeting tomorrow", pub.date()).isoformat() == "2026-12-05"
    assert _event_date("Nothing dated here", pub.date()) is None


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def test_refresh_stores_news_adds_events_and_alerts(client):
    day = (today_ist() + timedelta(days=5)).strftime("%d %B")
    feeds = {
        "Sensex": rss([("Sensex crashes 1,000 points as war fears grip markets", "Reuters", 1)]),
        "Infosys": rss([(f"Infosys to announce Q3 results on {day}", "Moneycontrol", 2),
                        ("Infosys shares rise after big deal win", "ET", 3)]),
    }

    def fake_get(url):
        for k, v in feeds.items():
            if k in url:
                return v
        return rss([])

    from app.db import session_scope
    from app.models import Alert, CalendarEvent, NewsItem, Trade

    with session_scope() as db:
        from app.models import User

        admin = db.query(User).filter(User.username == "admin").one()
        db.add(Trade(user_id=admin.id, underlying="INFY", contract="INFY CE", strategy="BUY_CE", entry_price=10, lots=1, lot_size=1, stop=7, target=16))
    svc = NewsService(Settings(news_symbols_max=3, universe="INFY,RELIANCE,NIFTY"), pool=None, telegram=None, http_get=fake_get)
    svc.queries = lambda held: [("india", "Sensex Nifty"), ("stock", "Infosys shares")]
    out = svc.refresh()
    assert out["ok"] and out["new"] == 3 and out["events_added"] >= 1 and out["alerts"] >= 1
    again = svc.refresh()
    assert again["new"] == 0  # no duplicates
    with session_scope() as db:
        assert db.query(NewsItem).count() == 3
        ev = db.query(CalendarEvent).filter(CalendarEvent.symbol == "INFY", CalendarEvent.kind == "results",
                                            CalendarEvent.note.like("[web]%")).all()
        assert len(ev) == 1
        assert db.query(Alert).filter(Alert.kind == "news").count() >= 1
    mine = news_for_symbol("INFY", 24)
    assert any("Infosys" in n["title"] for n in mine) and any(n["scope"] == "market" for n in mine)
    api = client.get("/news", headers=H, params={"impact": "medium"}).json()
    assert len(api["items"]) >= 2 and api["classifier"] == "rules"
    with session_scope() as db:  # leave the journal clean for other modules
        for m in (Alert, Trade, NewsItem, CalendarEvent):
            db.query(m).delete()


def test_gemini_classification_is_used_when_available():
    from app.news import _Batch, _Judgement, classify_gemini

    class Pool:
        def structured(self, system, user, schema):
            assert "HEADLINES" in user and schema is _Batch
            return _Batch(items=[_Judgement(idx=0, impact="high", scope="stock", symbols=["infy", "XYZ"], direction="bullish",
                                            kind="results", event_date="2027-01-15", why="Results day")])

    items = [{"title": "Infosys results date set", "source": "ET", "published_at": NOW, "region": "stock"}]
    out = classify_gemini(Pool(), items, ["INFY"])
    assert out[0]["symbols"] == ["INFY"] and out[0]["event_date"].isoformat() == "2027-01-15" and out[0]["classified_by"] == "gemini"


def test_fetch_symbol_pulls_and_tags_headlines_once(client):
    calls = []

    def fake_get(url):
        calls.append(url)
        return rss([("Acmeco shares jump after big order win", "Mint", 3), ("Acmeco slides on weak guidance", "ET", 5)])

    svc = NewsService(Settings(universe="INFY"), pool=None, telegram=None, http_get=fake_get)
    assert svc.fetch_symbol("ACMECO") == 2
    from app.news import news_rows
    rows = [r for r in news_rows(48, "ACMECO", "low", 50) if "ACMECO" in r["symbols"]]
    assert len(rows) == 2 and {r["direction"] for r in rows} == {"bullish", "bearish"}
    n = len(calls)
    assert svc.fetch_symbol("ACMECO") == 0 and len(calls) == n  # cached for 30 minutes
