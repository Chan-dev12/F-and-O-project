"""Kept awake all night, the backend must not query the database every minute after the close."""

from datetime import datetime, timedelta

from app.market.base import IST

EVENING = datetime(2026, 12, 18, 16, 0, tzinfo=IST)  # a Friday after the close


def _count(monkeypatch, obj, name):
    calls = []
    monkeypatch.setattr(obj, name, lambda *a, **k: calls.append(1))
    return calls


def test_autopilot_expires_the_day_once(monkeypatch):
    from app.autopilot import Autopilot
    from app.config import get_settings

    ap = Autopilot(get_settings(), contexts=None, telegram=None)
    calls = _count(monkeypatch, ap, "_expire_day")
    for m in range(0, 300, 1):  # 16:00 to 21:00, once a minute
        ap.tick(EVENING + timedelta(minutes=m))
    assert len(calls) == 1
    ap.tick(EVENING + timedelta(days=3))  # next trading day (Monday) evening
    assert len(calls) == 2


def test_autowatch_expires_once(monkeypatch):
    from app.autowatch import AutoWatch
    from app.config import get_settings

    aw = AutoWatch(get_settings(), contexts=None, telegram=None)
    calls = _count(monkeypatch, aw, "_expire")
    for m in range(0, 480, 1):
        aw.tick(EVENING + timedelta(minutes=m))
    assert len(calls) == 1


def test_market_wrap_stops_checking_once_built(monkeypatch):
    import app.market_wrap as mw
    from app.config import get_settings

    svc = mw.MarketWrapService(get_settings(), md=None)
    built = []
    monkeypatch.setattr(svc, "generate", lambda now, send=False: built.append(now) or {"final": True, "day": now.date().isoformat()})
    queries = []
    real = mw.session_scope

    def counting():
        queries.append(1)
        return real()

    monkeypatch.setattr(mw, "session_scope", counting)
    for m in range(0, 360, 1):  # 15:40 to 21:40
        svc.tick(datetime(2026, 12, 18, 15, 40, tzinfo=IST) + timedelta(minutes=m))
    assert len(built) == 1 and len(queries) == 1
