"""Describes each trade with simple tags; lessons are patterns of losses across these tags."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from ..market.base import IST, add_trading_days

PHRASES = {
    "strategy:BUY_CE": "buying calls",
    "strategy:BUY_PE": "buying puts",
    "strategy:LONG_FUT": "going long futures",
    "strategy:SHORT_FUT": "shorting futures",
    "strategy:BUY_STOCK": "buying stocks",
    "strategy:BULL_CALL_SPREAD": "bull call spreads",
    "strategy:BEAR_PUT_SPREAD": "bear put spreads",
    "strategy:BULL_PUT_SPREAD": "selling put spreads",
    "strategy:BEAR_CALL_SPREAD": "selling call spreads",
    "oi:against": "when option open interest leaned against the trade",
    "news:against": "when a high-impact news headline went against the trade",
    "event:results_next_day": "the day before results",
    "event:results_in_hold": "with results inside the holding period",
    "event:dividend_in_hold": "with a dividend date inside the holding period",
    "event:rbi_in_hold": "with an RBI policy inside the holding period",
    "event:fed_in_hold": "with a Fed decision inside the holding period",
    "event:budget_in_hold": "with the Budget inside the holding period",
    "event:other_in_hold": "with an event inside the holding period",
    "dte:0-3": "with 3 or fewer days to expiry",
    "dte:4-7": "with 4-7 days to expiry",
    "dte:8-20": "with 8-20 days to expiry",
    "dte:21+": "with more than 20 days to expiry",
    "delta:otm": "on out-of-the-money strikes",
    "delta:atm": "on at-the-money strikes",
    "delta:itm": "on in-the-money strikes",
    "grade:A": "on grade A strategies",
    "grade:B": "on grade B strategies",
    "iv:rich": "when options were expensive (IV well above realised volatility)",
    "trend:downtrend": "in a downtrend",
    "trend:uptrend": "in an uptrend",
    "trend:sideways": "in a sideways market",
    "vol:high": "when volatility was high",
    "delta:far_otm": "on far out-of-the-money strikes",
    "grade:C": "on grade C strategies",
    "grade:D": "on grade D strategies",
    "entry:first_30m": "in the first 30 minutes of the session",
    "entry:last_hour": "in the last hour of the session",
    "weekday:mon": "on Mondays",
    "weekday:fri": "on Fridays",
    "override:judge_skip": "after overriding a Judge SKIP",
    "override:judge_wait": "after overriding a Judge WAIT",
    "betrayer:fatal_ignored": "despite an unresolved fatal objection",
}


def phrase(tag: str) -> str:
    if tag in PHRASES:
        return PHRASES[tag]
    if tag.startswith("setup:"):
        from ..engine.setups import SETUP_INFO
        _, name, direction = (tag.split(":", 1)[1].split(".") + ["", ""])[:3]
        label = SETUP_INFO.get(name, {}).get("name", name.replace("_", " "))
        return f"with the {label} ({direction}) setup"
    if tag.startswith("weekday:"):
        return "on " + {"mon": "Mondays", "tue": "Tuesdays", "wed": "Wednesdays", "thu": "Thursdays", "fri": "Fridays"}.get(tag[8:], tag[8:])
    return tag.replace(":", " ").replace("_", " ")


def events_in_window(events: list[dict], symbol: str, start: date, hold: int) -> list[dict]:
    end = add_trading_days(start, max(hold, 1))
    return [e for e in events if (e["symbol"] in (symbol, "*")) and start <= date.fromisoformat(e["date"]) <= end]


def trade_tags(verified: dict, candidate: dict, events: list[dict], when: datetime | None = None,
               verdict: str | None = None, unresolved_fatal: int = 0, taken_by_user: bool = False) -> list[str]:
    when = (when or datetime.now(IST)).astimezone(IST)
    rep = candidate["report"]
    tags = [f"strategy:{verified.get('strategy')}"]
    if verified.get("setup_id"):
        tags.append(f"setup:{verified['setup_id']}")
        setup = next((s for s in rep["setups"] if s["test_id"] == verified["setup_id"]), None)
        if setup:
            tags.append(f"grade:{setup['grade']}")
    tags.append(f"trend:{rep['context']['trend']['label']}")
    vol = rep["context"]["volatility"]["label"]
    if vol == "high":
        tags.append("vol:high")
    opt = next((t for t in candidate["options"]["contracts"] if t["instrument_key"] == verified.get("instrument_key")), None)
    if opt:
        dte = opt["days_to_expiry"]
        tags.append("dte:0-3" if dte <= 3 else "dte:4-7" if dte <= 7 else "dte:8-20" if dte <= 20 else "dte:21+")
        if (opt.get("iv_hv_ratio") or 0) >= 1.3:
            tags.append("iv:rich")
        d = opt.get("delta") or 0
        tags.append("delta:far_otm" if d < 0.3 else "delta:otm" if d < 0.45 else "delta:atm" if d <= 0.6 else "delta:itm")
    sp = next((t for t in candidate["options"].get("spreads", []) if t["instrument_key"] == verified.get("instrument_key")), None)
    if sp:
        dte = sp["days_to_expiry"]
        tags.append("dte:0-3" if dte <= 3 else "dte:4-7" if dte <= 7 else "dte:8-20" if dte <= 20 else "dte:21+")
        if (sp.get("iv_hv_ratio") or 0) >= 1.3:
            tags.append("iv:rich")
    oi = next((o for o in candidate["options"].get("oi", []) if o.get("pcr") is not None), None)
    if oi and verified.get("direction"):
        lean = oi["bias_score"] if verified["direction"] == "long" else -oi["bias_score"]
        if lean <= -1:
            tags.append("oi:against")
    for n in candidate.get("news") or []:
        if n.get("impact") == "high" and verified.get("direction") and (
                (n.get("direction") == "bearish" and verified["direction"] == "long")
                or (n.get("direction") == "bullish" and verified["direction"] == "short")):
            tags.append("news:against")
            break
    hold = verified.get("time_stop_days") or 3
    for e in events_in_window(events, candidate["symbol"], when.date(), hold):
        kind = e["kind"] if e["kind"] in ("results", "dividend", "rbi", "fed", "budget") else "other"
        tags.append(f"event:{kind}_in_hold")
        if kind == "results" and date.fromisoformat(e["date"]) <= add_trading_days(when.date(), 1):
            tags.append("event:results_next_day")
    minutes = when.hour * 60 + when.minute
    if 555 <= minutes < 585:
        tags.append("entry:first_30m")
    elif 870 <= minutes <= 930:
        tags.append("entry:last_hour")
    tags.append(f"weekday:{['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'][when.weekday()]}")
    if taken_by_user and verdict in ("SKIP", "WAIT"):
        tags.append(f"override:judge_{verdict.lower()}")
    if taken_by_user and unresolved_fatal:
        tags.append("betrayer:fatal_ignored")
    return sorted(set(tags))


def window_end(start: datetime, hold: int) -> datetime:
    end_day = add_trading_days(start.astimezone(IST).date(), max(hold, 1))
    return datetime.combine(end_day, datetime.min.time(), IST) + timedelta(hours=15, minutes=30)
