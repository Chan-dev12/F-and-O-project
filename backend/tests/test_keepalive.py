from types import SimpleNamespace

from app.keepalive import KeepAlive


def _s(**kw):
    return SimpleNamespace(**{"self_ping_enabled": True, "self_ping_url": "", "self_ping_minutes": 10, **kw})


def test_uses_render_url_and_pings_health(monkeypatch):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://bench.onrender.com/")
    seen = []
    monkeypatch.setattr("app.keepalive.httpx.get", lambda url, timeout: seen.append(url) or SimpleNamespace(status_code=200))
    k = KeepAlive(_s())
    assert k.url == "https://bench.onrender.com"
    assert k.ping() and seen == ["https://bench.onrender.com/health"]


def test_off_without_a_url_or_when_disabled(monkeypatch):
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    assert KeepAlive(_s()).start() is False
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://x.onrender.com")
    assert KeepAlive(_s(self_ping_enabled=False)).start() is False


def test_failed_ping_is_harmless(monkeypatch):
    def boom(url, timeout):
        raise OSError("asleep")
    monkeypatch.setattr("app.keepalive.httpx.get", boom)
    k = KeepAlive(_s(self_ping_url="https://y.onrender.com"))
    assert k.ping() is False and k.last_ok is False
