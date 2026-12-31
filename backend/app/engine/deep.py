"""Deep analysis of one autopilot call: the stock's own record, Greeks, expiry, candles, and a combined win/loss estimate.

Pure calculations on candles and the contract; news and the web search are added by app/deep_analysis.py.

Win / loss / time-out percentages come from two independent views and are shown side by side:
  - model:   the Monte Carlo odds the picker already computed (the stock's recent volatility, the option repriced
             with time decay), chance the contract reaches its target before its stop within the hold;
  - history: the stock's own past. Every day in the candle history is treated as an entry: did the stock (or index)
             move far enough to hit the target before moving far enough to hit the stop, within the same number of
             days? A day that touched both counts as a loss (we can't tell which came first), so this leans cautious.
The headline estimate is the average of the two when there is enough history, otherwise the model alone.
"""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd

from .indicators import hist_vol, rsi, sma
from .patterns import describe
from .pricing import bs_greeks

MIN_HISTORY = 120  # past entries needed before the stock's own record is used in the estimate


def history_odds(daily: pd.DataFrame, target_move_pct: float | None, stop_move_pct: float | None, hold: int,
                 last: int | None = None) -> dict | None:
    """Over past entries: % that reached the target move first, % that hit the stop move first, % neither in `hold` days.

    Moves are signed % of the underlying from the entry (a put's target move is negative, its stop move positive)."""
    if daily is None or len(daily) < 30 or not target_move_pct or stop_move_pct is None or not stop_move_pct:
        return None
    hold = max(int(hold or 1), 1)
    hi, lo, cl = (daily[c].to_numpy(float) for c in ("high", "low", "close"))
    n = len(cl)
    start = 0 if last is None else max(0, n - hold - last)
    t, s = target_move_pct / 100, stop_move_pct / 100
    win = loss = neither = 0
    for i in range(start, n - hold):
        ref = cl[i]
        t_lvl, s_lvl = ref * (1 + t), ref * (1 + s)
        outcome = 0
        for j in range(i + 1, i + hold + 1):
            hit_t = hi[j] >= t_lvl if t > 0 else lo[j] <= t_lvl
            hit_s = lo[j] <= s_lvl if s < 0 else hi[j] >= s_lvl
            if hit_s:  # stop first, or both on one day: count as a loss
                outcome = -1
                break
            if hit_t:
                outcome = 1
                break
        win += outcome == 1
        loss += outcome == -1
        neither += outcome == 0
    total = win + loss + neither
    if total == 0:
        return None
    return {"win": round(win / total, 3), "loss": round(loss / total, 3), "time": round(neither / total, 3), "n": total,
            "from": str(pd.Timestamp(daily["ts"].iloc[start]).date()) if "ts" in daily else None}


def greeks_block(kind: str, spot: float | None, strike: float | None, expiry: str | None, entry: float, iv_pct: float | None,
                 qty: int, hold: int, today: date, reward: float, daily: pd.DataFrame | None, rate: float = 0.065) -> dict | None:
    """Delta, gamma, theta, vega for the whole position, IV against the stock's own volatility, and time decay over the hold."""
    if kind not in ("CE", "PE") or not spot or not strike or not expiry:
        return None
    exp = date.fromisoformat(str(expiry)[:10])
    dte = max((exp - today).days, 0)
    hv = None
    if daily is not None and len(daily) > 25:
        v = hist_vol(daily["close"], 20).iloc[-1]
        hv = float(v) * 100 if pd.notna(v) else None
    sigma = (iv_pct or hv or 20) / 100
    g = bs_greeks(spot, float(strike), max(dte, 0.25) / 365, rate, sigma, kind)
    cal_days = min(dte, max(1, round(hold * 7 / 5)))  # calendar days held (weekends decay too)
    decay = abs(g["theta"]) * qty * cal_days
    out = {
        "delta": round(g["delta"], 3), "gamma": round(g["gamma"], 5), "theta_day": round(g["theta"] * qty, 0),
        "vega_point": round(g["vega"] * qty, 0), "delta_rupees": round(g["delta"] * qty, 1),
        "iv": round(iv_pct, 1) if iv_pct else None, "hv": round(hv, 1) if hv else None,
        "iv_vs_hv": round(iv_pct / hv, 2) if iv_pct and hv else None,
        "decay_over_hold": round(decay, 0), "decay_vs_reward": round(decay / reward, 2) if reward else None,
        "moneyness": ("ITM" if (spot > strike) == (kind == "CE") else "OTM") if abs(spot - strike) / spot > 0.005 else "ATM",
        "premium_pct_of_spot": round(entry / spot * 100, 2),
    }
    notes = []
    if out["iv_vs_hv"] and out["iv_vs_hv"] >= 1.3:
        notes.append(f"Options are expensive: IV {out['iv']}% vs the stock's own {out['hv']}%. A calm market can shrink the premium.")
    elif out["iv_vs_hv"] and out["iv_vs_hv"] <= 0.8:
        notes.append(f"Options are cheap: IV {out['iv']}% vs the stock's own {out['hv']}%.")
    if out["decay_vs_reward"] is not None and out["decay_vs_reward"] >= 0.3:
        notes.append(f"Time decay could cost about ₹{decay:,.0f} over the hold, {out['decay_vs_reward'] * 100:.0f}% of the target profit.")
    if abs(out["delta"]) < 0.3:
        notes.append(f"Low delta ({out['delta']}): the stock has to move a lot before the option moves much.")
    out["notes"] = notes
    return out


def expiry_block(kind: str, expiry: str | None, today: date, exit_by: str | None, hold: int) -> dict | None:
    if not expiry:
        return None
    exp = date.fromisoformat(str(expiry)[:10])
    dte = (exp - today).days
    left = (exp - date.fromisoformat(exit_by)).days if exit_by else None
    notes = []
    if dte <= 3:
        notes.append(f"Expires in {dte} day(s): premium can fall very fast and gaps hurt more.")
    elif dte <= 7:
        notes.append(f"Expiry week ({dte} days): time decay speeds up and the option swings more with each move.")
    if left is not None and left <= 2:
        notes.append(f"The latest exit ({exit_by}) is only {left} day(s) before expiry.")
    return {"expiry": exp.isoformat(), "dte": dte, "exit_by": exit_by, "days_left_at_exit": left,
            "type": "monthly" if exp.day >= 22 else "weekly", "notes": notes}


def candles_block(daily: pd.DataFrame | None, direction: int, hold: int) -> dict | None:
    """Trend, momentum, the last few daily candles, chart and candle patterns, and look-alike past charts."""
    if daily is None or len(daily) < 60:
        return None
    c = daily["close"]
    px, d20, d50 = float(c.iloc[-1]), float(sma(c, 20).iloc[-1]), float(sma(c, 50).iloc[-1])
    r = float(rsi(c, 14).iloc[-1])
    last5 = daily.tail(5)
    ups = int((last5["close"] > last5["open"]).sum())
    trend = "up" if px > d20 > d50 else "down" if px < d20 < d50 else "sideways"
    pat = describe(daily, hold)
    ret5 = (px / float(c.iloc[-6]) - 1) * 100 if len(c) > 6 else None
    with_us = {"up": 1, "down": -1}.get(trend, 0) == direction
    notes = []
    notes.append(f"Daily trend is {trend} (price {px:,.1f}, 20-day {d20:,.1f}, 50-day {d50:,.1f})"
                 + (": in the trade's favour." if with_us else ": against the trade." if trend != "sideways" else "."))
    if r >= 70 and direction > 0:
        notes.append(f"RSI {r:.0f}: already stretched up, a pause is common.")
    elif r <= 30 and direction < 0:
        notes.append(f"RSI {r:.0f}: already stretched down, a bounce is common.")
    if pat.get("lookalike_pct_up") is not None:
        good = pat["lookalike_pct_up"] if direction > 0 else 100 - pat["lookalike_pct_up"]
        notes.append(f"{pat['lookalikes']} past charts that looked like this one: {good:.0f}% moved the trade's way over {hold} day(s).")
    return {"trend": trend, "price": round(px, 2), "dma20": round(d20, 2), "dma50": round(d50, 2), "rsi": round(r, 1),
            "up_candles_last5": ups, "return_5d_pct": round(ret5, 2) if ret5 is not None else None,
            "pattern": pat.get("label"), "chart_pattern": pat.get("chart_pattern"), "chart_direction": pat.get("chart_direction"),
            "candle": pat.get("candle"), "candle_direction": pat.get("candle_direction"),
            "lookalike_pct_up": pat.get("lookalike_pct_up"), "lookalikes": pat.get("lookalikes"),
            "with_trade": with_us, "notes": notes}


def news_tilt(news: list[dict], direction: int) -> dict:
    """Counts headlines for, against and neutral to the trade (by their bullish/bearish reading)."""
    want = "bullish" if direction > 0 else "bearish"
    other = "bearish" if direction > 0 else "bullish"
    weight = {"high": 3, "medium": 2, "low": 1}
    f = sum(weight.get(n.get("impact"), 1) for n in news if n.get("direction") == want)
    a = sum(weight.get(n.get("impact"), 1) for n in news if n.get("direction") == other)
    return {"for": sum(1 for n in news if n.get("direction") == want), "against": sum(1 for n in news if n.get("direction") == other),
            "neutral": sum(1 for n in news if n.get("direction") not in (want, other)), "score": f - a}


def combine(model: dict, hist: dict | None, recent: dict | None, factors: list[tuple[int, str]]) -> dict:
    """The headline win/loss/time-out estimate, and the reasons for and against."""
    use_hist = hist is not None and hist["n"] >= MIN_HISTORY
    parts = [model] + ([hist] if use_hist else [])
    est = {k: round(sum(p[k] for p in parts) / len(parts), 3) for k in ("win", "loss", "time")}
    pos = [t for s, t in factors if s > 0]
    neg = [t for s, t in factors if s < 0]
    ratio = est["win"] / est["loss"] if est["loss"] else None
    return {"estimate": est, "basis": "model and the stock's own history" if use_hist else "model only (not enough history)",
            "win_loss_ratio": round(ratio, 2) if ratio is not None else None, "for": pos, "against": neg,
            "model": model, "history": hist, "history_recent": recent}


def analyse(call: dict, daily: pd.DataFrame | None, today: date) -> dict:
    """Everything except news and the web search. `call` has the pick's fields (see AutopilotCall + the pick item)."""
    kind, direction, hold = call["kind"], call["direction"], int(call.get("hold_days") or 1)
    qty = int(call["lots"]) * int(call["lot_size"])
    reward = abs(call["target"] - call["entry"]) * qty
    model = {"win": call["p_target"], "loss": call.get("p_stop") or 0.0,
             "time": call.get("p_time") if call.get("p_time") is not None else max(0.0, 1 - call["p_target"] - (call.get("p_stop") or 0))}
    t_move, s_move = call.get("move_to_target_pct"), call.get("move_to_stop_pct")
    if kind == "EQ":
        t_move = (call["target"] / call["entry"] - 1) * 100
        s_move = (call["stop"] / call["entry"] - 1) * 100
    hist = history_odds(daily, t_move, s_move, hold)
    recent = history_odds(daily, t_move, s_move, hold, last=120)
    greeks = greeks_block(kind, call.get("spot"), call.get("strike"), call.get("expiry"), call["entry"], call.get("iv"), qty, hold,
                          today, reward, daily)
    expiry = expiry_block(kind, call.get("expiry"), today, call.get("exit_by"), hold)
    candles = candles_block(daily, direction, hold)
    factors: list[tuple[int, str]] = []
    if hist and hist["n"] >= MIN_HISTORY:
        factors.append((1 if hist["win"] > hist["loss"] else -1,
                        f"In the past {hist['n']} entries, the stock made this move first {hist['win'] * 100:.0f}% of the time "
                        f"and hit the stop first {hist['loss'] * 100:.0f}%."))
    if recent and hist and recent["n"] >= 60 and abs(recent["win"] - hist["win"]) >= 0.08:
        better = recent["win"] > hist["win"]
        factors.append((1 if better else -1, f"Last ~6 months: {recent['win'] * 100:.0f}% wins, "
                                             f"{'better' if better else 'worse'} than the long-run {hist['win'] * 100:.0f}%."))
    if candles:
        if candles["trend"] != "sideways":
            factors.append((1 if candles["with_trade"] else -1, candles["notes"][0]))
        for n in candles["notes"][1:]:
            factors.append((-1 if "stretched" in n else (1 if _pct_in(n) >= 55 else -1 if _pct_in(n) <= 45 else 0), n))
    for block in (greeks, expiry):
        for n in (block or {}).get("notes", []):
            factors.append((1 if n.startswith("Options are cheap") else -1, n))
    return {"model": model, "history": hist, "history_recent": recent, "greeks": greeks, "expiry": expiry, "candles": candles,
            "factors": [{"sign": s, "text": t} for s, t in factors if s]}


def _pct_in(text: str) -> float:
    import re

    m = re.search(r"(\d+)% moved", text)
    return float(m.group(1)) if m else 50.0


def finish(base: dict, news: list[dict], direction: int, web: dict | None) -> dict:
    """Adds the news tilt and the web view to the factors, and works out the headline estimate."""
    tilt = news_tilt(news, direction)
    factors = [(f["sign"], f["text"]) for f in base["factors"]]
    if tilt["score"] >= 3:
        factors.append((1, f"News leans the trade's way ({tilt['for']} for, {tilt['against']} against)."))
    elif tilt["score"] <= -3:
        factors.append((-1, f"News leans against the trade ({tilt['against']} against, {tilt['for']} for)."))
    if web and web.get("stance") in ("supports", "against"):
        factors.append((1 if web["stance"] == "supports" else -1, f"Web research: {web.get('headline') or web['stance']}."))
    out = combine(base["model"], base["history"], base["history_recent"], factors)
    out.update(greeks=base["greeks"], expiry=base["expiry"], candles=base["candles"], news_tilt=tilt)
    return out


