"""Login, your own settings (password, Angel One keys, Telegram), and user management for admins."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import auth as A
from ..config import get_settings
from ..db import get_db
from ..models import Run, Trade, User
from ..state import services
from .routes import TAPE

router = APIRouter()
_FAILS: dict[str, list[float]] = {}  # username|ip -> recent failed attempts
LOCK_AFTER, LOCK_SECONDS = 5, 300


class Login(BaseModel):
    username: str = Field(max_length=40)
    password: str = Field(max_length=200)


class Setup(Login):
    app_key: str = Field(default="", max_length=200)


def _user_dict(u: User, db: Session | None = None) -> dict:
    out = {"id": u.id, "username": u.username, "is_admin": u.is_admin, "active": u.active,
           "created_at": u.created_at.isoformat() if u.created_at else None,
           "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
           "has_angel_keys": A.user_has_angel(u), "orders_enabled": u.orders_enabled,
           "telegram_chat_id": bool(u.telegram_chat_id), "momentum_alerts": bool(u.momentum_alerts)}
    if db is not None:
        out["runs"] = db.scalar(select(func.count()).select_from(Run).where(Run.user_id == u.id)) or 0
        out["trades"] = db.scalar(select(func.count()).select_from(Trade).where(Trade.user_id == u.id)) or 0
    return out


def _session(u: User) -> dict:
    return {"token": A.make_token(u), "user": _user_dict(u)}


# ------------------------------------------------------------------ login
@router.get("/auth/status")
def status(db: Session = Depends(get_db)):
    s = get_settings()
    return {"needs_setup": A.needs_setup(db), "setup_needs_app_key": bool(s.app_api_key),
            "database": "postgres" if s.is_postgres else "sqlite", "temporary_database": A.temporary_database(),
            "admin_from_env": bool(s.admin_username and s.admin_password)}


@router.post("/auth/setup")
def setup(body: Setup, db: Session = Depends(get_db)):
    """One time only: creates the first admin when there are no users yet."""
    if not A.needs_setup(db):
        raise HTTPException(409, "Setup is already done. Log in instead.")
    key = get_settings().app_api_key
    if key and body.app_key != key:
        raise HTTPException(403, "Wrong app key (the APP_API_KEY from Render).")
    u = A.create_user(db, body.username, body.password, is_admin=True)
    A.touch_login(db, u)
    return _session(u)


@router.post("/auth/login")
def login(body: Login, request: Request, db: Session = Depends(get_db)):
    who = f"{body.username.lower()}|{request.client.host if request.client else ''}"
    now = time.time()
    recent = [t for t in _FAILS.get(who, []) if now - t < LOCK_SECONDS]
    if len(recent) >= LOCK_AFTER:
        raise HTTPException(429, "Too many wrong attempts. Try again in 5 minutes.")
    u = db.scalars(select(User).where(func.lower(User.username) == body.username.strip().lower())).first()
    if not u or not u.active or not A.verify_password(body.password, u.password_hash):
        _FAILS[who] = recent + [now]
        raise HTTPException(401, "Wrong username or password.")
    _FAILS.pop(who, None)
    A.touch_login(db, u)
    return _session(u)


@router.get("/auth/me")
def me(user: User = Depends(A.current_user)):
    C = services().ctx(user.id)
    return {**_user_dict(user), "data_mode": C.data_mode, "broker": C.broker.name, "broker_live": bool(C.broker.live),
            "orders_live": C.orders_enabled, "tape": TAPE.get(C.data_mode, []),
            "telegram": bool(services().telegram.configured and C.telegram_chat_id)}


class PasswordIn(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


@router.post("/auth/password")
def change_password(body: PasswordIn, db: Session = Depends(get_db), user: User = Depends(A.current_user)):
    u = db.get(User, user.id)
    if not A.verify_password(body.current, u.password_hash):
        raise HTTPException(400, "Your current password is wrong.")
    if problem := A.password_problem(body.new):
        raise HTTPException(422, problem)
    u.password_hash = A.hash_password(body.new)
    db.commit()
    return _session(u)  # other devices are logged out; this one gets a fresh token


# ------------------------------------------------------------------ my settings
class BrokerIn(BaseModel):
    angel_api_key: str = Field(min_length=3, max_length=100)
    angel_client_code: str = Field(min_length=3, max_length=40)
    angel_mpin: str = Field(min_length=4, max_length=12)
    angel_totp_secret: str = Field(min_length=16, max_length=100)
    test_login: bool = True


@router.put("/me/broker")
def save_broker(body: BrokerIn, db: Session = Depends(get_db), user: User = Depends(A.current_user)):
    """Saves YOUR Angel One keys (encrypted). With test_login, logs in once to check them first."""
    vals = {k: v.strip().replace(" ", "") if k == "angel_totp_secret" else v.strip()
            for k, v in body.model_dump(exclude={"test_login"}).items()}
    if body.test_login:
        from ..market.angelone import AngelOneClient

        try:
            client = AngelOneClient(get_settings().model_copy(update={"data_mode": "angelone", **vals}))
            client.funds()
        except Exception as exc:
            raise HTTPException(400, f"Angel One did not accept these details: {exc}")
    u = db.get(User, user.id)
    for k, v in vals.items():
        setattr(u, k, A.encrypt(v))
    db.commit()
    services().contexts.invalidate(u.id)
    return {"ok": True, "user": _user_dict(u)}


@router.delete("/me/broker")
def remove_broker(db: Session = Depends(get_db), user: User = Depends(A.current_user)):
    u = db.get(User, user.id)
    u.angel_api_key = u.angel_client_code = u.angel_mpin = u.angel_totp_secret = None
    u.orders_enabled = False
    db.commit()
    services().contexts.invalidate(u.id)
    return {"ok": True, "user": _user_dict(u)}


class MySettings(BaseModel):
    telegram_chat_id: str | None = Field(default=None, max_length=40, pattern=r"^-?\d*$")
    orders_enabled: bool | None = None
    momentum_alerts: bool | None = None


@router.put("/me/settings")
def save_settings(body: MySettings, db: Session = Depends(get_db), user: User = Depends(A.current_user)):
    u = db.get(User, user.id)
    if body.telegram_chat_id is not None:
        u.telegram_chat_id = body.telegram_chat_id or None
    if body.momentum_alerts is not None:
        u.momentum_alerts = body.momentum_alerts
    if body.orders_enabled is not None:
        if body.orders_enabled and not A.user_has_angel(u) and not u.is_admin:
            raise HTTPException(400, "Save your Angel One keys first.")
        u.orders_enabled = body.orders_enabled
    db.commit()
    services().contexts.invalidate(u.id)
    return {"ok": True, "user": _user_dict(u), "server_orders_enabled": get_settings().orders_enabled}


# ------------------------------------------------------------------ admin: users
class NewUser(BaseModel):
    username: str = Field(max_length=40)
    password: str = Field(max_length=200)
    is_admin: bool = False


class UserPatch(BaseModel):
    active: bool | None = None
    is_admin: bool | None = None
    password: str | None = Field(default=None, max_length=200)


@router.get("/admin/users")
def list_users(db: Session = Depends(get_db), admin: User = Depends(A.admin_user)):
    return [_user_dict(u, db) for u in db.scalars(select(User).order_by(User.created_at)).all()]


@router.post("/admin/users")
def add_user(body: NewUser, db: Session = Depends(get_db), admin: User = Depends(A.admin_user)):
    u = A.create_user(db, body.username, body.password, body.is_admin)
    db.commit()
    return _user_dict(u, db)


@router.patch("/admin/users/{user_id}")
def edit_user(user_id: str, body: UserPatch, db: Session = Depends(get_db), admin: User = Depends(A.admin_user)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    other_admins = db.scalar(select(func.count()).select_from(User).where(
        User.is_admin.is_(True), User.active.is_(True), User.id != u.id)) or 0
    if u.id == admin.id and (body.active is False or body.is_admin is False):
        raise HTTPException(400, "You can't disable or demote yourself.")
    if (body.active is False or body.is_admin is False) and u.is_admin and other_admins == 0:
        raise HTTPException(400, "Keep at least one active admin.")
    if body.active is not None:
        u.active = body.active
    if body.is_admin is not None:
        u.is_admin = body.is_admin
    if body.password:
        if problem := A.password_problem(body.password):
            raise HTTPException(422, problem)
        u.password_hash = A.hash_password(body.password)
    db.commit()
    services().contexts.invalidate(u.id)
    return _user_dict(u, db)
