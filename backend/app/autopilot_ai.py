"""AI review: the last look before the autopilot takes an order.

Gemini gets the whole picture for one call (your budget for the day, the call and its odds after charges, the
chart signal, the type of market for the stock and for Nifty, and the latest news for the stock and the
market) and decides TAKE or SKIP with reasons. It can only veto: every guardrail and the risk gate still run,
and a TAKE never overrides them.

Without Gemini (offline mode, or every key failed) the same inputs go through plain rules, so the autopilot
behaves the same way whether or not the model is reachable, just with less nuance.
"""

from __future__ import annotations

import json
import logging
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field

from .engine.context import trend_regime, volatility_regime

log = logging.getLogger(__name__)


class Review(BaseModel):
    decision: Literal["TAKE", "SKIP"]
    confidence: float = Field(ge=0, le=1, description="how sure you are this trade is worth taking now")
    market_type: str = Field(max_length=60, description="e.g. 'trending up', 'range-bound', 'volatile, falling'")
    reasons: list[str] = Field(default_factory=list, max_length=4, description="short plain sentences, citing the inputs")
    risks: list[str] = Field(default_factory=list, max_length=3)


SYSTEM = """You are the final reviewer for an automated Indian F&O and stock trading assistant.
A call has already passed the budget filter (it fits the trader's capital and max loss), the odds model (chance of
hitting the target before the stop and the average result after charges) and a chart check (support and
resistance, fair value gaps, volume). You decide TAKE or SKIP for placing the order right now.

Rules:
- You can only veto. Say SKIP when something in the inputs is a real reason not to trade now: high-impact news
  against the trade's direction, a market type that works against it (for example buying calls while Nifty and
  the stock are both falling hard), an event inside the holding period, volatility so high the stop is likely to
  be hit by noise, or a chart signal that contradicts the market picture.
- Say TAKE when the inputs line up. Do not demand certainty: the stop and the position size already limit the loss.
- deep_analysis (when present) is a research pass on this exact contract: an estimated win / loss / time-out %, the
  stock's own record for this move, Greeks and time decay, expiry, daily candles, and a Google Search of the web with
  its stance and risks. Weigh its points for and against; a web finding or a clearly worse loss % than win % that
  the other inputs don't explain is a fair reason to SKIP.
- Judge only from the inputs. Do not invent news, prices or levels. Cite the numbers you use.
- Reasons are short plain sentences a retail trader understands. Confidence is between 0 and 1."""


def market_picture(stock_daily: pd.DataFrame | None, index_daily: pd.DataFrame | None, symbol: str) -> dict:
    """Type of market for the stock and for Nifty: trend and volatility regimes, in words."""
    out: dict = {}
    for name, df in ((symbol, stock_daily), ("NIFTY", index_daily)):
        if df is None or len(df) < 60:
            continue
        try:
            t, v = trend_regime(df), volatility_regime(df)
        except Exception as exc:  # short history and the like
            log.info("market picture for %s failed: %s", name, exc)
            continue
        out[name] = {"trend": t["label"], "ret20_pct": t["ret20_pct"], "volatility": v["label"],
                     "hv20_pct": v["hv20_pct"], "atr_pct": v["atr_pct"]}
    s, n = out.get(symbol), out.get("NIFTY")
    base = s or n
    if base:
        kind = {"uptrend": "trending up", "downtrend": "trending down"}.get(base["trend"], "range-bound")
        if base["volatility"] == "high":
            kind = f"volatile, {kind}"
        out["label"] = kind
    return out


def _against(direction: int, news_dir: str | None) -> bool:
    return (direction > 0 and news_dir == "bearish") or (direction < 0 and news_dir == "bullish")


def rules_review(ctx: dict) -> dict:
    """The same judgement in plain rules (no model)."""
    d = ctx["call"]["direction"]
    reasons, risks = [], []
    mp = ctx.get("market") or {}
    stock, nifty = mp.get(ctx["call"]["symbol"]) or {}, mp.get("NIFTY") or {}
    bad_trend = {1: "downtrend", -1: "uptrend"}[1 if d > 0 else -1]
    news_against = [n for n in ctx.get("news") or [] if n.get("impact") == "high" and _against(d, n.get("direction"))]
    skip = False
    if news_against:
        skip = True
        reasons.append(f"High-impact news goes against the trade: \"{news_against[0]['title'][:90]}\".")
    if stock.get("trend") == bad_trend and nifty.get("trend") == bad_trend and ctx["chart"].get("setup") != "breakout":
        skip = True
        reasons.append(f"Both {ctx['call']['symbol']} and Nifty are in a {bad_trend}; only a breakout would justify going the other way.")
    if ctx.get("events"):
        skip = True
        reasons.append(f"{ctx['events'][0].get('kind') or 'An event'} on {ctx['events'][0].get('date')} falls inside the holding period.")
    if (stock.get("volatility") == "high") and ctx["chart"].get("setup") == "pullback":
        risks.append("Volatility is high: pullbacks can overshoot the stop.")
    if not skip:
        reasons.append(f"Chart: {ctx['chart'].get('setup') or 'signal'} confirmed; market is {mp.get('label', 'mixed')}.")
        reasons.append(f"{round(ctx['call']['p_target'] * 100)}% chance of the target first, average +₹{ctx['call']['expected']:,.0f} after charges.")
        if not ctx.get("news"):
            risks.append("No recent news found for this stock: the review could not check for surprises.")
    deep = ctx.get("deep_analysis") or {}
    if deep.get("against"):
        risks.append("Deep analysis: " + deep["against"][0])
    if deep.get("web_stance") == "against" and deep.get("web"):
        risks.append("Web research leans against the trade: " + deep["web"])
    conf = 0.0 if skip else min(0.95, 0.35 + ctx["call"]["p_target"])
    return {"decision": "SKIP" if skip else "TAKE", "confidence": round(conf, 2), "market_type": mp.get("label", "unknown"),
            "reasons": reasons[:4], "risks": risks[:3], "by": "rules"}


def review(pool, ctx: dict) -> dict:
    """TAKE or SKIP from Gemini when available, otherwise from the rules. Always returns a dict."""
    rules = rules_review(ctx)
    if pool is None:
        return rules
    user = ("Decide TAKE or SKIP for this call. Inputs as JSON:\n"
            + json.dumps(ctx, default=str, ensure_ascii=False)[:12000])
    try:
        r = pool.structured(SYSTEM, user, Review)
    except Exception as exc:
        log.info("AI review failed: %s", exc)
        r = None
    if r is None:
        return {**rules, "risks": (rules["risks"] + ["Gemini was unavailable: this review used the plain rules."])[:3]}
    out = {**r.model_dump(), "by": "gemini"}
    if rules["decision"] == "SKIP" and out["decision"] == "TAKE" and any("news" in x.lower() for x in rules["reasons"]):
        # high-impact news against the trade is a hard veto even if the model talks itself into it
        out = {**out, "decision": "SKIP", "reasons": (rules["reasons"] + out["reasons"])[:4]}
    return out
