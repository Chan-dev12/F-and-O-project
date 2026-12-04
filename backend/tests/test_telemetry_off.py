"""Render crashed on every request inside FastAPI's built-in OpenTelemetry; the app keeps it off."""

from fastapi.testclient import TestClient


def test_health_survives_broken_opentelemetry(monkeypatch):
    try:
        from opentelemetry import _logs
    except ImportError:
        return
    from app.main import app

    monkeypatch.setattr(_logs, "get_logger", lambda name: (_ for _ in ()).throw(TypeError("bad otel")), raising=False)
    t = getattr(app, "_telemetry", None)
    if t is not None:
        assert not t["logs"] and not t["tracing"] and not t["metrics"]
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200
