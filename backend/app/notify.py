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
        return self.s.telegram_configured

    def send(self, text: str) -> tuple[bool, str]:
        if not self.configured:
            return False, "Telegram is not set up (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)."
        try:
            r = httpx.post(f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage",
                           json={"chat_id": self.s.telegram_chat_id, "text": text[:4000],
                                 "disable_web_page_preview": True}, timeout=10)
            if r.status_code == 200 and r.json().get("ok"):
                return True, "sent"
            return False, f"Telegram said {r.status_code}: {r.text[:200]}"
        except Exception as exc:  # network trouble must never break the app
            return False, f"Telegram unreachable: {exc}"


def raise_alert(db: Session, tg: Telegram | None, key: str, kind: str, title: str, message: str = "",
                level: str = "info", trade_id: str | None = None, decision_id: str | None = None) -> Alert | None:
    """Creates the alert once per key; repeats are ignored. Returns the new alert or None."""
    if db.scalar(select(Alert.id).where(Alert.key == key)):
        return None
    a = Alert(key=key[:120], kind=kind, title=title[:160], message=message, level=level,
              trade_id=trade_id, decision_id=decision_id)
    if tg and tg.configured:
        icon = {"danger": "🔴", "warn": "🟠", "good": "🟢"}.get(level, "🔵")
        ok, _ = tg.send(f"{icon} {title}\n{message}".strip())
        a.telegram = "sent" if ok else "failed"
    db.add(a)
    db.flush()
    return a
