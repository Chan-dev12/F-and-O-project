"""Logins, per-user data separation, admin user management and encrypted broker keys."""

import pytest
from fastapi.testclient import TestClient

from app import auth as A


@pytest.fixture(scope="module")
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def login(client, u, p):
    r = client.post("/auth/login", json={"username": u, "password": p})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_password_hash_token_and_encryption():
    h = A.hash_password("s3cret-pass")
    assert h.startswith("pbkdf2$") and A.verify_password("s3cret-pass", h) and not A.verify_password("nope", h)
    enc = A.encrypt("ABCD1234")
    assert enc != "ABCD1234" and A.decrypt(enc) == "ABCD1234"
    assert A.read_token("garbage.token") is None
    assert A.password_problem("short") and A.password_problem("allletters") and not A.password_problem("letters123")


def test_users_see_only_their_own_data(client):
    admin = login(client, "admin", "admin-pass-123")
    assert client.get("/auth/me", headers=admin).json()["is_admin"]
    assert client.get("/auth/status").json()["needs_setup"] is False
    r = client.post("/admin/users", headers=admin, json={"username": "ravi", "password": "ravi-pass-1"})
    assert r.status_code == 200, r.text
    assert client.post("/admin/users", headers=admin, json={"username": "ravi", "password": "ravi-pass-1"}).status_code == 409
    ravi = login(client, "ravi", "ravi-pass-1")
    me = client.get("/auth/me", headers=ravi).json()
    assert not me["is_admin"] and me["broker"] == "paper" and not me["broker_live"]
    assert client.get("/admin/users", headers=ravi).status_code == 403

    t = client.post("/trades", headers=ravi, json={"underlying": "INFY", "contract": "INFY CE", "strategy": "BUY_CE",
                                                   "entry_price": 10, "lots": 1, "lot_size": 1, "stop": 7, "target": 16}).json()
    assert [x["id"] for x in client.get("/trades", headers=ravi).json()] == [t["id"]]
    assert t["id"] not in [x["id"] for x in client.get("/trades", headers=admin).json()]
    assert client.post(f"/trades/{t['id']}/close", headers=admin, json={"exit_price": 12}).status_code == 404

    run = client.post("/runs", headers=admin, json={"capital": 100000, "risk_pct": 1, "universe": ["INFY"], "max_candidates": 1}).json()
    assert client.get(f"/runs/{run['id']}", headers=ravi).status_code == 404
    assert run["id"] not in [x["id"] for x in client.get("/runs", headers=ravi).json()]
    assert client.get(f"/runs/{run['id']}", headers=admin).status_code == 200


def test_login_errors_lockout_password_change_and_disable(client):
    admin = login(client, "admin", "admin-pass-123")
    client.post("/admin/users", headers=admin, json={"username": "meena", "password": "meena-pass-1"})
    for _ in range(5):
        assert client.post("/auth/login", json={"username": "meena", "password": "wrong-pass-9"}).status_code == 401
    assert client.post("/auth/login", json={"username": "meena", "password": "meena-pass-1"}).status_code == 429

    client.post("/admin/users", headers=admin, json={"username": "kumar", "password": "kumar-pass-1"})
    old = login(client, "kumar", "kumar-pass-1")
    r = client.post("/auth/password", headers=old, json={"current": "kumar-pass-1", "new": "kumar-pass-2"})
    assert r.status_code == 200
    assert client.get("/auth/me", headers=old).status_code == 401  # old sessions end
    new = {"Authorization": f"Bearer {r.json()['token']}"}
    assert client.get("/auth/me", headers=new).status_code == 200

    uid = client.get("/auth/me", headers=new).json()["id"]
    assert client.patch(f"/admin/users/{uid}", headers=admin, json={"active": False}).status_code == 200
    assert client.get("/auth/me", headers=new).status_code == 401
    assert client.post("/auth/login", json={"username": "kumar", "password": "kumar-pass-2"}).status_code == 401
    me = client.get("/auth/me", headers=admin).json()
    assert client.patch(f"/admin/users/{me['id']}", headers=admin, json={"active": False}).status_code == 400


def test_broker_keys_are_encrypted_and_switch_the_account(client):
    admin = login(client, "admin", "admin-pass-123")
    client.post("/admin/users", headers=admin, json={"username": "devi", "password": "devi-pass-1"})
    devi = login(client, "devi", "devi-pass-1")
    body = {"angel_api_key": "key123", "angel_client_code": "D12345", "angel_mpin": "1234",
            "angel_totp_secret": "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", "test_login": False}
    assert client.put("/me/broker", headers=devi, json=body).json()["user"]["has_angel_keys"]
    from app.db import session_scope
    from app.models import User

    with session_scope() as db:
        u = db.query(User).filter(User.username == "devi").one()
        assert u.angel_mpin != "1234" and A.decrypt(u.angel_mpin) == "1234"
    me = client.get("/auth/me", headers=devi).json()
    assert me["broker"] == "angelone" and me["data_mode"] == "angelone"
    assert client.put("/me/settings", headers=devi, json={"telegram_chat_id": "12345", "orders_enabled": True}).status_code == 200
    assert client.delete("/me/broker", headers=devi).json()["user"]["has_angel_keys"] is False
    assert client.get("/auth/me", headers=devi).json()["broker"] == "paper"


def test_status_flags_a_temporary_database_on_render(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("RENDER", "true")
    st = client.get("/auth/status").json()
    assert st["database"] == ("postgres" if get_settings().is_postgres else "sqlite")
    assert st["temporary_database"] is (not get_settings().is_postgres)
    monkeypatch.delenv("RENDER")
    assert client.get("/auth/status").json()["temporary_database"] is False
