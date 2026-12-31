"""Deep analysis of an autopilot call: web research, news, Greeks, expiry, candles and the stock's own win/loss record.

Runs once per new call (in the background so the 5-minute scan isn't held up) and is saved on the call. The AI review
reads it before any order. engine/deep.py does the numbers; this adds the news feed and a Google Search pass.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime

from .config import Settings
from .engine.deep import analyse, finish

log = logging.getLogger(__name__)

WEB_PROMPT = """You are an equity research assistant for Indian markets (NSE). Search the web for the latest on {name} ({symbol}).
Today is {today}. A trader is considering a {side} trade for up to {hold} trading day(s): {label}.

Cover, briefly and with dates: recent news and announcements, results date and expectations, analyst views or target
changes, sector and peer moves, large block or bulk deals, regulatory or legal issues, and anything scheduled in the next
{hold_cal} days that could move the stock. Ignore anything older than 30 days unless it matters now.

Write 4 to 7 short bullet points in plain English, each with its date. Then end with exactly one line of JSON:
{{"stance": "supports" | "against" | "neutral", "headline": "<one sentence: what the web says for this trade>",
  "risks": ["<risk>", ...]}}
"supports" means the web picture favours a {side} move in the next few days; "against" means it argues the other way."""


def _web(pool, call: dict, today: date) -> dict | None:
    if pool is None:
        return None
    side = "bullish (price up)" if call["direction"] > 0 else "bearish (price down)"
    hold = int(call.get("hold_days") or 1)
    from .news import NAMES

    prompt = WEB_PROMPT.format(name=NAMES.get(call["symbol"], call["symbol"]), symbol=call["symbol"], today=today.isoformat(),
                               side=side, hold=hold, hold_cal=max(3, hold * 2), label=call["label"])
    try:
        res = pool.web_search(prompt)
    except Exception as exc:
        log.info("deep web search failed for %s: %s", call["symbol"], exc)
        return None
    if not res:
        return None
    text = res["text"]
    meta = {}
    m = re.search(r"\{[^{}]*\"stance\"[^{}]*\}\s*$", text, re.S) or re.search(r"\{[^{}]*\"stance\"[^{}]*\}", text, re.S)
    if m:
        try:
            meta = json.loads(m.group(0))
            text = (text[: m.start()] + text[m.end():]).strip()
        except ValueError:
            meta = {}
    text = re.sub(r"```(json)?\s*```", "", text).strip()
    stance = meta.get("stance") if meta.get("stance") in ("supports", "against", "neutral") else "neutral"
    return {"summary": text[:2500], "stance": stance, "headline": str(meta.get("headline") or "")[:300],
            "risks": [str(r)[:200] for r in (meta.get("risks") or [])][:5], "sources": res.get("sources", []),
            "queries": res.get("queries", []), "model": res.get("model")}


def _news(news_svc, symbol: str) -> list[dict]:
    from .news import news_rows

    if news_svc is not None:
        try:
            news_svc.fetch_symbol(symbol)
        except Exception as exc:
            log.info("deep news fetch failed for %s: %s", symbol, exc)
    try:
        rows = news_rows(72, symbol, "low", 80)
    except Exception:
        return []
    mine = [r for r in rows if symbol.upper() in r["symbols"]]
    market = [r for r in rows if r["scope"] == "market" and r["impact"] == "high" and r not in mine]
    keep = ("title", "link", "source", "published_at", "impact", "direction", "kind", "why", "scope")
    return [{k: r.get(k) for k in keep} for r in (mine[:8] + market[:3])]


def run(s: Settings, md, call: dict, today: date, pool=None, news_svc=None, daily=None) -> dict:
    """Full deep analysis for one call (a dict with the pick's fields). Never raises: parts that fail are left out."""
    if daily is None:
        try:
            daily = md.daily_candles(call["underlying_key"], s.history_years, symbol=call["symbol"]) if call.get("underlying_key") else None
        except Exception as exc:
            log.info("deep candles failed for %s: %s", call["symbol"], exc)
            daily = None
    base = analyse(call, daily, today)
    news = _news(news_svc, call["symbol"])
    web = _web(pool, call, today) if s.autopilot_deep_web else None
    out = finish(base, news, call["direction"], web)
    out.update(news=news, web=web, at=datetime.now().astimezone().isoformat(timespec="minutes"),
               symbol=call["symbol"], label=call["label"],
               inputs={k: call.get(k) for k in ("strike", "iv", "spot", "move_to_target_pct", "move_to_stop_pct")})
    return out


def brief(deep: dict | None) -> dict | None:
    """The short version the AI review reads."""
    if not deep:
        return None
    est = deep.get("estimate") or {}
    return {"win": est.get("win"), "loss": est.get("loss"), "time_out": est.get("time"), "basis": deep.get("basis"),
            "for": (deep.get("for") or [])[:5], "against": (deep.get("against") or [])[:5],
            "web": (deep.get("web") or {}).get("headline"), "web_stance": (deep.get("web") or {}).get("stance"),
            "web_risks": (deep.get("web") or {}).get("risks")}
