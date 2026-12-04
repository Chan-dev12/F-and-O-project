"""Logins: usernames, passwords, sessions, and encryption of saved broker keys.

* Passwords are stored as PBKDF2-SHA256 hashes (310,000 rounds, random salt), never as text.
* A login returns a signed token (HMAC-SHA256 with SECRET_KEY) valid for SESSION_DAYS. Changing a
  password or disabling a user makes their old tokens stop working.
* Angel One keys saved by a user are encrypted (Fernet) with a key derived from SECRET_KEY. If
  SECRET_KEY changes, saved keys can't be read and must be entered again.
* Only an admin can create, disable or reset users. The first admin comes from ADMIN_USERNAME /
  ADMIN_PASSWORD, or from the one-time setup screen (which needs APP_API_KEY when it is set).
* The APP_API_KEY header still works as a master key that acts as the first admin (scripts, tests).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, Header, HTTPException, Query
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from .config import get_settings
from .db import OWNED_TABLES, get_db, session_scope
from .models import Lesson, User, utcnow

log = logging.getLogger(__name__)
ROUNDS = 310_000
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,40}$")
_ephemeral = secrets.token_urlsafe(32)


def _secret() -> bytes:
    s = get_settings()
    key = s.secret_key or s.app_api_key
    if not key:
        log.warning("SECRET_KEY is not set: logins reset on every restart and saved broker keys can't be read later")
        key = _ephemeral
    return key.encode()


# ------------------------------------------------------------------ passwords
def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, ROUNDS)
    return f"pbkdf2${ROUNDS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt), int(rounds))
        return hmac.compare_digest(dk, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


def password_problem(pw: str) -> str | None:
    if len(pw) < 8:
        return "Password must be at least 8 characters."
    if pw.isdigit() or pw.isalpha():
        return "Use a mix of letters and numbers."
    return None


# ------------------------------------------------------------------ tokens
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _fingerprint(u: User) -> str:
    return hashlib.sha256(u.password_hash.encode()).hexdigest()[:12]


def make_token(u: User) -> str:
    payload = {"uid": u.id, "exp": int(time.time()) + get_settings().session_days * 86400, "fp": _fingerprint(u)}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str) -> dict | None:
    try:
        body, sig = token.split(".")
        good = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        data = json.loads(_unb64(body))
        return data if data.get("exp", 0) > time.time() else None
    except (ValueError, json.JSONDecodeError):
        return None


# ------------------------------------------------------------------ encryption of broker keys
def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"broker-keys:" + _secret()).digest()))


def encrypt(value: str | None) -> str | None:
    return _fernet().encrypt(value.encode()).decode() if value else None


def decrypt(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        return None


def user_has_angel(u: User) -> bool:
    return all([u.angel_api_key, u.angel_client_code, u.angel_mpin, u.angel_totp_secret])


def angel_creds(u: User) -> dict | None:
    vals = {k: decrypt(getattr(u, k)) for k in ("angel_api_key", "angel_client_code", "angel_mpin", "angel_totp_secret")}
    return vals if all(vals.values()) else None


# ------------------------------------------------------------------ users
def first_admin(db: Session) -> User | None:
    return db.scalars(select(User).where(User.is_admin.is_(True), User.active.is_(True)).order_by(User.created_at)).first()


def create_user(db: Session, username: str, password: str, is_admin: bool = False) -> User:
    username = username.strip()
    if not USERNAME_RE.match(username):
        raise HTTPException(422, "Username: 3-40 letters, numbers, dot, dash or underscore.")
    if problem := password_problem(password):
        raise HTTPException(422, problem)
    if db.scalar(select(User.id).where(User.username.ilike(username))):
        raise HTTPException(409, "That username is taken.")
    u = User(username=username, password_hash=hash_password(password), is_admin=is_admin)
    db.add(u)
    db.flush()
    if is_admin and db.scalar(select(User.id).where(User.id != u.id)) is None:
        adopt_orphans(db, u)
    return u


def adopt_orphans(db: Session, u: User) -> None:
    """Rows made before logins existed (user_id empty) become the first admin's."""
    for table in OWNED_TABLES:
        db.execute(text(f"UPDATE {table} SET user_id = :uid WHERE user_id IS NULL"), {"uid": u.id})
    for l in db.scalars(select(Lesson).where(Lesson.user_id == u.id)).all():
        if not l.key.startswith(f"{u.id}:"):
            l.key = f"{u.id}:{l.key}"[:160]


def bootstrap_admin() -> None:
    s = get_settings()
    if temporary_database():
        log.warning("DATABASE_URL is not a Postgres database: users, debates and the journal are stored in a "
                    "SQLite file that this host erases on every redeploy. Set DATABASE_URL (e.g. Neon Postgres).")
    if not (s.admin_username and s.admin_password):
        return
    with session_scope() as db:
        if db.scalar(select(User.id)) is None:
            create_user(db, s.admin_username, s.admin_password, is_admin=True)
            log.info("created admin user %s", s.admin_username)


def temporary_database() -> bool:
    """True when users live in a SQLite file on a host that wipes its disk on every deploy (Render, Railway, Fly...)."""
    import os
    s = get_settings()
    if s.is_postgres:
        return False
    return any(os.getenv(k) for k in ("RENDER", "RAILWAY_ENVIRONMENT", "FLY_APP_NAME", "K_SERVICE", "DYNO"))


def needs_setup(db: Session) -> bool:
    return db.scalar(select(User.id)) is None


# ------------------------------------------------------------------ FastAPI dependencies
def current_user(authorization: str = Header(default=""), x_app_key: str = Header(default=""),
                 token: str = Query(default=""), key: str = Query(default=""),
                 db: Session = Depends(get_db)) -> User:
    raw = authorization[7:] if authorization.lower().startswith("bearer ") else token
    if raw:
        data = read_token(raw)
        if data:
            u = db.get(User, data["uid"])
            if u and u.active and data.get("fp") == _fingerprint(u):
                return u
        raise HTTPException(401, "Your login expired. Please log in again.")
    master = get_settings().app_api_key
    given = x_app_key or key
    if master and given and secrets.compare_digest(given.encode(), master.encode()):
        u = first_admin(db)
        if u:
            return u
        raise HTTPException(401, "Create the admin account first (setup screen).")
    raise HTTPException(401, "Please log in.")


def admin_user(u: User = Depends(current_user)) -> User:
    if not u.is_admin:
        raise HTTPException(403, "Only an admin can do this.")
    return u


def touch_login(db: Session, u: User) -> None:
    u.last_login_at = utcnow()
    db.commit()


def disable(db: Session, u: User) -> None:
    db.execute(update(User).where(User.id == u.id).values(active=False))
