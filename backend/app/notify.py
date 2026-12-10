"""Alerts: saved in the database (shown in the app) and, if configured, sent to your Telegram.

Telegram is free: message @BotFather -> /newbot -> copy the token into TELEGRAM_BOT_TOKEN. Send your
bot any message, then open https://api.telegram.org/bot<token>/getUpdates and copy "chat":{"id":...}
into TELEGRAM_CHAT_ID.
"""

from __future__ import annotations

import logging
import secrets
import time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .models import Alert

log = logging.getLogger(__name__)


class Telegram:
    def __init__(self, settings: Settings):
        self.s = settings

    @property
    def configured(self) -> bool:
        return bool(self.s.telegram_bot_token)

    @property
    def token_problem(self) -> str | None:
        """A bot token is '<bot number>:<secret>', e.g. 1234567890:AAF...; catch the usual copy mistakes."""
        tok = self.s.telegram_bot_token
        if not tok:
            return None
        if ":" not in tok:
            return ("TELEGRAM_BOT_TOKEN is missing its first part. A token looks like 1234567890:AAF... (the bot's "
                    "number, a colon, then the secret). Copy the whole line from @BotFather (/mybots > your bot > API Token).")
        num, secret = tok.split(":", 1)
        if not num.isdigit() or len(secret) < 30:
            return "TELEGRAM_BOT_TOKEN doesn't look complete. Copy the whole token from @BotFather again."
        return None

    def send(self, text: str, chat_id: str | None = None) -> tuple[bool, str]:
        chat = chat_id or self.s.telegram_chat_id
        if not (self.s.telegram_bot_token and chat):
            return False, "Telegram is not set up (server TELEGRAM_BOT_TOKEN plus your chat id)."
        if self.token_problem:
            return False, self.token_problem
        try:
            r = httpx.post(f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage",
                           json={"chat_id": chat, "text": text[:4000],
                                 "disable_web_page_preview": True}, timeout=10)
            if r.status_code == 200 and r.json().get("ok"):
                return True, "sent"
            return False, explain(r.status_code, r.text)
        except Exception as exc:  # network trouble must never break the app
            return False, f"Could not reach Telegram from the server: {exc}"

    # ---- one-tap linking: the user opens t.me/<bot>?start=<code>, presses Start, we read the chat id
    _codes: dict[str, tuple[str, float]] = {}
    _me: dict | None = None

    def _api(self, method: str, **params) -> dict:
        r = httpx.post(f"https://api.telegram.org/bot{self.s.telegram_bot_token}/{method}", json=params, timeout=15)
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code != 200 or not data.get("ok"):
            raise RuntimeError(explain(r.status_code, r.text))
        return data["result"]

    def bot(self) -> dict:
        """The bot's username (needed for the link). Raises with a plain message if the token is wrong."""
        if self.token_problem:
            raise RuntimeError(self.token_problem)
        if Telegram._me is None:
            Telegram._me = self._api("getMe")
        return Telegram._me

    def start_link(self, user_id: str) -> dict:
        me = self.bot()
        code = secrets.token_hex(4)
        Telegram._codes[code] = (user_id, time.time())
        return {"bot": me.get("username"), "code": code, "url": f"https://t.me/{me.get('username')}?start={code}"}

    def find_chat(self, code: str) -> str | None:
        """Looks through the bot's recent messages for '/start <code>' and returns that chat's id."""
        item = Telegram._codes.get(code)
        if not item or time.time() - item[1] > 900:
            raise RuntimeError("This link expired. Press 'Connect Telegram' again.")
        try:
            updates = self._api("getUpdates", limit=100, allowed_updates=["message"])
        except RuntimeError as exc:
            if "webhook" in str(exc).lower():
                self._api("deleteWebhook")
                updates = self._api("getUpdates", limit=100, allowed_updates=["message"])
            else:
                raise
        for u in reversed(updates):
            m = u.get("message") or {}
            text = (m.get("text") or "").strip()
            if text in (f"/start {code}", code):
                Telegram._codes.pop(code, None)
                return str(m["chat"]["id"])
        return None


def explain(status: int, body: str) -> str:
    """Turn Telegram's error into what to fix."""
    b = (body or "").lower()
    if status == 401 or "unauthorized" in b:
        return "The bot token on the server is wrong. Copy it again from @BotFather into TELEGRAM_BOT_TOKEN on Render."
    if "chat not found" in b:
        return "Telegram doesn't know this chat id. Use 'Connect Telegram' (or open your bot and press Start), then try again."
    if status == 403 or "blocked" in b or "can't initiate" in b:
        return "The bot can't message you yet: open your bot in Telegram and press Start (or unblock it), then try again."
    if status == 409 or "webhook" in b:
        return "This bot has a webhook set by another app. Use a separate bot for this app, or remove the webhook."
    return f"Telegram said {status}: {body[:200]}"


def raise_alert(db: Session, tg: Telegram | None, key: str, kind: str, title: str, message: str = "",
                level: str = "info", trade_id: str | None = None, decision_id: str | None = None,
                user_id: str | None = None, chat_id: str | None = None) -> Alert | None:
    """Creates the alert once per key and user; repeats are ignored. Telegram goes only to that user's chat."""
    key = f"{user_id or '-'}:{key}"[:120]
    if db.scalar(select(Alert.id).where(Alert.key == key)):
        return None
    a = Alert(key=key, kind=kind, title=title[:160], message=message, level=level,
              trade_id=trade_id, decision_id=decision_id, user_id=user_id)
    if tg and tg.configured and chat_id:
        icon = {"danger": "🔴", "warn": "🟠", "good": "🟢"}.get(level, "🔵")
        ok, _ = tg.send(f"{icon} {title}\n{message}".strip(), chat_id)
        a.telegram = "sent" if ok else "failed"
    db.add(a)
    db.flush()
    return a


def run_summary_text(run_id: str, results: list[dict], funnel: dict, app_url: str = "") -> str:
    """Short Telegram message with the calls from a finished debate."""
    order = {"TAKE": 0, "WAIT": 1, "SKIP": 2, "NO_SETUP": 3}
    lines = ["🧠 Debate finished"]
    rs = sorted(results or [], key=lambda r: order.get(r.get("decision"), 9))
    for r in rs[:6]:
        d = r.get("decision")
        icon = {"TAKE": "🟢", "WAIT": "🟠"}.get(d, "⚪")
        head = r.get("action") or (f"{r.get('contract')} @ ₹{r.get('entry')}" if r.get("contract") else r.get("symbol", ""))
        if d in ("TAKE", "WAIT") and r.get("contract"):
            lines.append(f"{icon} {d}: {head}")
            lines.append(f"   Stop ₹{r.get('stop')} · Target ₹{r.get('target')} · Max loss ₹{r.get('max_loss')}")
            if d == "WAIT" and r.get("wait_trigger"):
                lines.append(f"   Trigger: {r['wait_trigger'][:160]}")
        else:
            why = (r.get("top_risk") or r.get("summary") or "")[:120]
            lines.append(f"{icon} {r.get('symbol', '')}: no trade{(' – ' + why) if why else ''}")
    if not rs:
        lines.append("No trade today: nothing fitted your budget and strategy rules.")
    if app_url:
        lines.append(f"Open: {app_url.rstrip('/')}/runs/{run_id}")
    lines.append("Not financial advice. Check the live price before you place any order.")
    return "\n".join(lines)
