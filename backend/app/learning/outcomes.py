"""Scores what actually happened after each proposed trade (taken or not).

After the holding period ends, 15-minute candles of the instrument are replayed from the decision
time: stop first if a candle touches both levels, otherwise target, otherwise exit at the last
close. The result in R feeds the Judge-lift and Betrayer-accuracy numbers in the weekly report,
and simulated outcomes of TAKE calls you did not record also feed lessons.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

import pandas as pd

from ..market.base import MarketData, now_ist
from ..market.broker import split_spread_key, strategy_sign
from ..models import Decision, utcnow
from .report import aware
from .tags import window_end

log = logging.getLogger(__name__)


def replay(md: MarketData, d: Decision, allow_future: bool = False) -> dict | None:
    start = aware(d.created_at)
    end = window_end(start, d.time_stop_days or 3)
    if end > now_ist() and not allow_future:
        return None
    sp = split_spread_key(d.instrument_key or "")
    if sp:  # a spread's bars are rebuilt from both legs (close-to-close; highs and lows don't combine)
        a, b = md.intraday_candles(sp[0], start, end), md.intraday_candles(sp[1], start, end)
        if a is None or b is None or len(a) == 0 or len(b) == 0:
            return {"status": "unavailable"}
        m = pd.merge(a[["ts", "close"]], b[["ts", "close"]], on="ts", suffixes=("_a", "_b"))
        bars = pd.DataFrame({"ts": m["ts"], "close": m["close_a"] - m["close_b"]})
        bars["high"] = bars["low"] = bars["close"]
    else:
        bars = md.intraday_candles(d.instrument_key, start, end)
    if bars is None or len(bars) == 0:
        return {"status": "unavailable"}
    short = strategy_sign(d.strategy) < 0
    entry, stop, target = d.entry, d.stop, d.target
    risk = abs(entry - stop) or 1e-9
    for _, b in bars.iterrows():
        hit_stop = b["high"] >= stop if short else b["low"] <= stop
        hit_target = b["low"] <= target if short else b["high"] >= target
        if hit_stop:
            return {"status": "evaluated", "r": -1.0, "exit": stop, "reason": "stop", "at": str(b["ts"])}
        if hit_target:
            r = abs(target - entry) / risk
            return {"status": "evaluated", "r": round(r, 3), "exit": target, "reason": "target", "at": str(b["ts"])}
    last = float(bars["close"].iloc[-1])
    r = ((entry - last) if short else (last - entry)) / risk
    return {"status": "evaluated", "r": round(r, 3), "exit": round(last, 2), "reason": "time", "at": str(bars["ts"].iloc[-1])}


def evaluate_pending(db: Session, md: MarketData, allow_future: bool = False, limit: int = 200,
                     user_id: str | None = None) -> int:
    rows = db.scalars(select(Decision).where(Decision.outcome_status == "pending", Decision.user_id == user_id).limit(limit)).all()
    done = 0
    for d in rows:
        if not (d.instrument_key and d.entry and d.stop and d.target):
            d.outcome_status = "na"
            continue
        try:
            res = replay(md, d, allow_future)
        except Exception as exc:  # data not available (expired contract, API error)
            log.warning("outcome replay failed for %s: %s", d.id, exc)
            if now_ist() - aware(d.created_at) > timedelta(days=30):
                d.outcome_status = "unavailable"
            continue
        if res is None:
            continue
        d.outcome_status = res["status"]
        d.outcome_r = res.get("r")
        d.outcome_detail = res
        d.evaluated_at = utcnow()
        done += 1
    db.commit()
    return done
