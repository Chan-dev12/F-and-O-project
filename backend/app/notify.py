"""Alerts: saved in the database (shown in the app) and, if configured, sent to your Telegram.

Telegram is free: message @BotFather -> /newbot -> copy the token into TELEGRAM_BOT_TOKEN. Send your
bot any message, then open https://api.telegram.org/bot<token>/getUpdates and copy "chat":{"id":...}
into TELEGRAM_CHAT_ID.
"""

from __future__ import annotations

import logging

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

    def send(self, text: str, chat_id: str | None = None) -> tuple[bool, str]:
        chat = chat_id or self.s.telegram_chat_id
        if not (self.s.telegram_bot_token and chat):
            return False, "Telegram is not set up (server TELEGRAM_BOT_TOKEN plus your chat id)."
        try:
            r = httpx.post(f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage",
                           json={"chat_id": chat, "text": text[:4000],
                                 "disable_web_page_preview": True}, timeout=10)
            if r.status_code == 200 and r.json().get("ok"):
                return True, "sent"
            return False, f"Telegram said {r.status_code}: {r.text[:200]}"
        except Exception as exc:  # network trouble must never break the app
            return False, f"Telegram unreachable: {exc}"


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
