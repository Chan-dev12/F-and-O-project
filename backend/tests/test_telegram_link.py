"""Telegram: plain-English errors, one-tap linking, and debate results."""

from app.config import Settings
from app.notify import Telegram, explain, run_summary_text


def test_explain_maps_common_errors():
    assert "token" in explain(401, '{"ok":false,"description":"Unauthorized"}')
    assert "Start" in explain(400, '{"description":"Bad Request: chat not found"}')
    assert "Start" in explain(403, '{"description":"Forbidden: bot can\'t initiate conversation with a user"}')
    assert "webhook" in explain(409, "Conflict: can't use getUpdates method while webhook is active")


def test_link_finds_chat_from_start_message(monkeypatch):
    tg = Telegram(Settings(telegram_bot_token="123456789:" + "A" * 35))
    Telegram._me = None
    calls = []

    def fake_api(self, method, **params):
        calls.append(method)
        if method == "getMe":
            return {"username": "fno_desk_bot"}
        if method == "getUpdates":
            return [{"message": {"text": "hello", "chat": {"id": 1}}},
                    {"message": {"text": f"/start {code}", "chat": {"id": 987654}}}]
        return True

    monkeypatch.setattr(Telegram, "_api", fake_api)
    link = tg.start_link("u1")
    code = link["code"]
    assert link["url"] == f"https://t.me/fno_desk_bot?start={code}"
    assert tg.find_chat(code) == "987654"
    try:
        tg.find_chat(code)  # one-time code
        assert False
    except RuntimeError as exc:
        assert "expired" in str(exc)
    Telegram._me = None


def test_run_summary_lists_calls():
    txt = run_summary_text("r1", [
        {"decision": "SKIP", "symbol": "INFY", "top_risk": "IV too high"},
        {"decision": "TAKE", "action": "BUY 1 lot (75 qty) NIFTY 24500 CE @ ₹112", "contract": "NIFTY 24500 CE",
         "stop": 80, "target": 170, "max_loss": 2400},
    ], {}, "https://desk.example.com")
    lines = txt.splitlines()
    assert lines[1].startswith("🟢 TAKE: BUY 1 lot") and "INFY: no trade – IV too high" in txt
    assert "https://desk.example.com/runs/r1" in txt
    assert "No trade today" in run_summary_text("r2", [], {})


def test_bot_link_in_chat_id_is_ignored():
    assert Settings(telegram_chat_id="t.me/Tradealyz_bot").telegram_chat_id == ""
    assert Settings(telegram_chat_id="-100123456").telegram_chat_id == "-100123456"


def test_pasted_token_newline_is_stripped():
    assert Settings(telegram_bot_token="123:abc\n").telegram_bot_token == "123:abc"
    assert Settings(telegram_bot_token="  123:abc \r\n").telegram_bot_token == "123:abc"


def test_token_without_bot_number_is_explained():
    tg = Telegram(Settings(telegram_bot_token="AAFSA8GQyiykpeb9apf3-FWZabcdefghijklmnop"))
    assert "first part" in tg.token_problem
    ok, msg = tg.send("hi", "123")
    assert not ok and "1234567890:AAF" in msg
    assert Telegram(Settings(telegram_bot_token="1234567890:" + "A" * 35)).token_problem is None
