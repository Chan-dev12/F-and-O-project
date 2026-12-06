"""Analyze one option contract the user searched for ("NIFTY 24500 CE").

Everything is computed from data, then explained in plain words:
  * the contract basics (premium, lot, cost, breakeven, moneyness, Greeks, IV vs realised vol, OI, liquidity)
  * an intraday plan for the next few hours: entry zone, stop, two targets, exit time, the odds of the
    underlying reaching the target (or the stop) in that time, and what time decay costs meanwhile
  * the chart: trend, every strategy's track record on this stock, chart patterns and look-alike past charts
  * open-interest positioning, recent news and upcoming events
  * a score with the reasons for and against, and a verdict: Favourable / Mixed / Against
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ..market.base import IST, add_trading_days, ChainSnapshot, Contract, MarketData, market_open, now_ist, today_ist
from . import indicators as ind
from .lab import analyze_underlying
from .oi import analyze_oi
from .news_impact import news_impact, session_day_for
from .pricing import bs_price

MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
SESSION_HOURS = 6.25


class AnalyzeError(ValueError):
    pass


# ------------------------------------------------------------------ parsing the search box
def parse_query(q: str) -> dict:
    """'nifty 24500 ce 30 dec' -> {symbol, strike, kind, day, month}. Missing parts are None."""
    out: dict = {"symbol": None, "strike": None, "kind": None, "day": None, "month": None, "expiry": None}
    # Broker format, all joined: NIFTY29DEC2627250CE  (symbol, day, month, 2-digit year, strike, CE/PE)
    compact = re.sub(r"[^A-Z0-9&\-]", "", (q or "").upper())
    m2 = re.fullmatch(r"([A-Z&\-]+?)(\d{1,2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(\d+(?:\.\d+)?)(CE|PE)", compact)
    no_year = None  # same text read WITHOUT a year: NIFTY29DEC27250CE -> 29 Dec, strike 27250
    if m2:
        no_year = {"strike": float(m2.group(4)), "day": int(m2.group(2)), "month": MONTHS[m2.group(3)]}
    spaced = re.search(r"(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s+\d", (q or "").upper())
    m = None if spaced else re.fullmatch(r"([A-Z&\-]+?)(\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(\d{2})(\d+(?:\.\d+)?)(CE|PE)", compact)
    if m:
        sym, dd, mon, yy, strike, kind = m.groups()
        try:
            exp = date(2000 + int(yy), MONTHS[mon], int(dd))
        except ValueError:
            exp = None
        return {**out, "symbol": sym, "strike": float(strike), "kind": kind, "day": int(dd), "month": MONTHS[mon],
                "expiry": exp.isoformat() if exp else None, "alt": no_year}
    if m2:
        return {**out, "symbol": m2.group(1), "kind": m2.group(5), **no_year}
    toks = re.findall(r"\d{4}-\d{2}-\d{2}|[A-Za-z&\-]+|\d+(?:\.\d+)?", (q or "").upper())
    for t in toks:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
            out["expiry"] = t
        elif t in ("CE", "CALL", "CALLS"):
            out["kind"] = "CE"
        elif t in ("PE", "PUT", "PUTS"):
            out["kind"] = "PE"
        elif t[:3] in MONTHS and len(t) <= 9 and out["symbol"] is not None:
            out["month"] = MONTHS[t[:3]]
        elif re.fullmatch(r"\d+(?:\.\d+)?", t):
            v = float(t)
            if v <= 31 and out["day"] is None and out["strike"] is not None:
                out["day"] = int(v)
            elif out["strike"] is None and v > 31:
                out["strike"] = v
            elif v <= 31 and out["day"] is None:
                out["day"] = int(v)
        elif out["symbol"] is None and t not in ("BUY", "SELL", "OPTION", "OPTIONS"):
            out["symbol"] = t
    return out


def pick_contract(cons: list[Contract], kind: str, strike: float | None, spot: float, today: date,
                  expiry: str | None = None, day: int | None = None, month: int | None = None) -> Contract:
    opts = [c for c in cons if c.instrument_type == kind and c.expiry >= today]
    if not opts:
        raise AnalyzeError(f"No {kind} options found for this symbol.")
    exps = sorted({c.expiry for c in opts})
    exp = None
    if expiry:
        want = date.fromisoformat(expiry)
        exp = min(exps, key=lambda e: abs((e - want).days))
    elif day or month:
        def fits(e: date) -> bool:
            return (not day or e.day == day) and (not month or e.month == month)
        hits = [e for e in exps if fits(e)]
        exp = hits[0] if hits else None
        if exp is None:
            raise AnalyzeError("No expiry matches that date. Available: " + ", ".join(e.strftime("%d %b") for e in exps[:6]))
    else:
        live = [e for e in exps if e > today] or exps  # skip same-day expiry unless it is the only one
        exp = live[0]
    same = [c for c in opts if c.expiry == exp]
    target = strike if strike else spot
    return min(same, key=lambda c: abs((c.strike or 0) - target))


# ------------------------------------------------------------------ helpers
def session_hours_left() -> float | None:
    """Hours until 3:15 pm (time to square off an intraday option) when the market is open, else None."""
    if not market_open():
        return None
    n = now_ist()
    left = (n.replace(hour=15, minute=15, second=0, microsecond=0) - n).total_seconds() / 3600
    return round(max(left, 0.5), 2)

def _r(x, n=2):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), n)


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _touch_prob(move_frac: float, sigma_h: float, hours: float) -> float:
    """Chance a driftless random walk touches a level `move_frac` away within `hours` (reflection principle)."""
    sd = sigma_h * math.sqrt(max(hours, 0.01))
    if sd <= 0:
        return 0.0
    return float(min(1.0, 2 * (1 - _phi(abs(math.log1p(move_frac)) / sd))))


def _intraday(md: MarketData, ukey: str, daily: pd.DataFrame) -> dict:
    """Intraday picture from 15-minute candles of the last few sessions; falls back to daily volatility."""
    hv = float(ind.hist_vol(daily["close"], 20).iloc[-1]) or 0.2
    sigma_h = hv / math.sqrt(252 * SESSION_HOURS)
    out = {"source": "daily", "sigma_hour_pct": _r(sigma_h * 100, 3)}
    try:
        end = now_ist()
        bars = md.intraday_candles(ukey, end - timedelta(days=7), end)
    except Exception:
        bars = None
    if bars is None or len(bars) < 20:
        return out | {"trend": "unknown", "note": "Intraday candles unavailable; using daily volatility."}
    bars = bars.copy()
    bars["ts"] = pd.to_datetime(bars["ts"])
    rets = np.log(bars["close"]).diff().dropna()
    rets = rets[rets.abs() < 0.05]  # drop overnight-gap outliers
    if len(rets) > 10:
        sigma_h = float(rets.std() * math.sqrt(4))  # 4 fifteen-minute bars per hour
    day_key = bars["ts"].dt.tz_localize(None).dt.date if bars["ts"].dt.tz is not None else bars["ts"].dt.date
    days = sorted(day_key.unique())
    last = bars[day_key == days[-1]]
    prev = bars[day_key == days[-2]] if len(days) > 1 else None
    vol = last["volume"].replace(0, np.nan) if "volume" in last else None
    tp = (last["high"] + last["low"] + last["close"]) / 3
    vwap = float((tp * vol).sum() / vol.sum()) if vol is not None and vol.notna().any() and vol.sum() > 0 else float(tp.mean())
    px = float(last["close"].iloc[-1])
    hour_ago = float(last["close"].iloc[-5]) if len(last) >= 5 else float(last["open"].iloc[0])
    ema_fast = float(ind.ema(bars["close"], 8).iloc[-1])
    ema_slow = float(ind.ema(bars["close"], 21).iloc[-1])
    if px > vwap and ema_fast > ema_slow:
        trend = "up"
    elif px < vwap and ema_fast < ema_slow:
        trend = "down"
    else:
        trend = "sideways"
    return {
        "source": "15m", "session": str(days[-1]), "trend": trend, "last": _r(px), "vwap": _r(vwap),
        "day_high": _r(last["high"].max()), "day_low": _r(last["low"].min()),
        "prev_high": _r(prev["high"].max()) if prev is not None else None,
        "prev_low": _r(prev["low"].min()) if prev is not None else None,
        "change_1h_pct": _r((px / hour_ago - 1) * 100), "sigma_hour_pct": _r(sigma_h * 100, 3),
        "ema8_vs_ema21": "above" if ema_fast > ema_slow else "below",
    }


# ------------------------------------------------------------------ main
def analyze_call(md: MarketData, symbol: str, kind: str, strike: float | None, hours: float, *,
                 expiry: str | None = None, day: int | None = None, month: int | None = None,
                 history_years: int = 6, rate: float = 0.065, news: list[dict] | None = None,
                 events: list[dict] | None = None, capital: float | None = None, alt: dict | None = None,
                 news_history: list[dict] | None = None, upcoming: list[dict] | None = None,
                 past_event_dates: dict | None = None) -> dict:
    symbol = symbol.upper().strip()
    kind = (kind or "CE").upper()
    if not hours:
        hours = session_hours_left() or 3.0
    hours = float(min(max(hours, 0.5), 6.0))
    today = today_ist()
    cons = (md.contracts([symbol]) or {}).get(symbol) or []
    if not cons:
        raise AnalyzeError(f"'{symbol}' was not found in the F&O list. Use the NSE symbol, e.g. NIFTY, BANKNIFTY, RELIANCE.")
    ukey = next((c.underlying_key for c in cons if c.instrument_type != "EQ"), cons[0].underlying_key)
    daily = md.daily_candles(ukey, history_years, symbol=symbol)
    if len(daily) < 260:
        raise AnalyzeError(f"Only {len(daily)} daily candles for {symbol}; need about a year of history.")
    spot_guess = md.ltp([ukey]).get(ukey) or float(daily["close"].iloc[-1])
    if alt and strike:
        listed = {c.strike for c in cons if c.instrument_type == kind}
        if strike not in listed and alt.get("strike") in listed:  # "27250" was the strike, not year 27 + strike 250
            strike, expiry, day, month = alt["strike"], None, alt.get("day"), alt.get("month")
    c = pick_contract(cons, kind, strike, spot_guess, today, expiry, day, month)
    chain: ChainSnapshot = md.option_chain(symbol, ukey, c.expiry)
    q = next((x for x in chain.quotes if x.instrument_key == c.instrument_key), None)
    if q is None:  # far from the money: the default chain only covers strikes near ATM, so widen it
        strikes = sorted({x.strike for x in cons if x.expiry == c.expiry and x.instrument_type == kind})
        atm_i = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot_guess))
        need = abs(strikes.index(c.strike) - atm_i) + 3
        try:
            chain = md.option_chain(symbol, ukey, c.expiry, strikes_each_side=min(need, 80))
        except TypeError:
            pass
        q = next((x for x in chain.quotes if x.instrument_key == c.instrument_key), None)
    if q is None:
        raise AnalyzeError(f"Angel One returned no price for {c.trading_symbol} (strike {c.strike:g}). "
                           "It may not have traded yet; try a strike closer to the current price.")
    spot = chain.spot or spot_guess
    is_open = market_open()
    direction = 1 if kind == "CE" else -1
    want = "long" if direction == 1 else "short"

    # ---- contract basics
    have_book = q.bid > 0 and q.ask > 0
    entry = float(q.ask if have_book else q.ltp)
    if entry <= 0:
        raise AnalyzeError(f"{c.trading_symbol} has no traded price yet.")
    lot = c.lot_size
    cal_days = max((c.expiry - today).days, 0)
    t_now = max(cal_days, 0.2) / 365
    hv20 = float(ind.hist_vol(daily["close"], 20).iloc[-1])
    iv = (q.iv or 0) / 100 or hv20
    intrinsic = max(direction * (spot - c.strike), 0)
    moneyness = direction * (spot / c.strike - 1) * 100
    same_exp = sorted({x.strike for x in cons if x.expiry == c.expiry and x.instrument_type == kind})
    atm_strike = min(same_exp, key=lambda k: abs(k - spot)) if same_exp else c.strike
    money_label = "ATM" if c.strike == atm_strike else ("ITM" if moneyness > 0 else "OTM")
    breakeven = c.strike + entry if kind == "CE" else c.strike - entry

    basics = {
        "premium": _r(entry), "ltp": _r(q.ltp), "bid": _r(q.bid), "ask": _r(q.ask), "spread_pct": _r(q.spread_pct) if have_book else None,
        "lot_size": lot, "cost_per_lot": _r(entry * lot, 0), "spot": _r(spot), "strike": c.strike,
        "expiry": c.expiry.isoformat(), "days_to_expiry": cal_days, "moneyness": money_label,
        "moneyness_pct": _r(abs(moneyness)), "intrinsic": _r(intrinsic), "time_value": _r(max(entry - intrinsic, 0)),
        "breakeven_at_expiry": _r(breakeven), "breakeven_move_pct": _r(direction * (breakeven / spot - 1) * 100),
        "iv": _r(iv * 100), "hv20": _r(hv20 * 100), "iv_hv_ratio": _r(iv / hv20, 2) if hv20 else None,
        "delta": _r(q.delta, 3), "gamma": _r(q.gamma, 5), "theta": _r(q.theta), "vega": _r(q.vega),
        "oi": _r(q.oi, 0), "oi_lots": _r(q.oi / lot, 0), "volume": _r(q.volume, 0), "volume_lots": _r(q.volume / lot, 0),
        "lots_you_can_buy": int(capital // (entry * lot)) if capital else None,
    }

    # ---- intraday plan for the next `hours`
    intra = _intraday(md, ukey, daily)
    sigma_h = (intra.get("sigma_hour_pct") or 0.1) / 100
    em = sigma_h * math.sqrt(hours)  # one standard deviation of the move over the window, as a fraction
    t_after = max(t_now - hours / SESSION_HOURS * (7 / 5) / 365, 0.1 / 365)

    def opt_at(spot_frac: float) -> float:
        return max(bs_price(spot * (1 + spot_frac), c.strike, t_after, rate, iv, kind), 0.05)

    # anchor model prices to the market premium (model and market rarely agree exactly)
    model_now = bs_price(spot, c.strike, t_now, rate, iv, kind)
    adj = entry - model_now
    sp_stop = -direction * 0.75 * em
    sp_t1, sp_t2 = direction * 1.0 * em, direction * 1.75 * em
    prem_stop = max(opt_at(sp_stop) + adj, 0.05)
    prem_t1, prem_t2 = opt_at(sp_t1) + adj, opt_at(sp_t2) + adj
    prem_flat = opt_at(0.0) + adj
    risk, reward = entry - prem_stop, prem_t1 - entry
    exit_by = None
    n = now_ist()
    if is_open:
        start = n
    else:  # the plan starts at the next open
        nxt = n.date() if (n.weekday() < 5 and n.hour * 60 + n.minute < 555) else add_trading_days(n.date(), 1)
        start = datetime(nxt.year, nxt.month, nxt.day, 9, 15, tzinfo=IST)
    close_t = start.replace(hour=15, minute=15, second=0, microsecond=0)
    exit_at = min(start + timedelta(hours=hours), close_t)
    if is_open:
        exit_by = exit_at.strftime("%H:%M")
    plan = {
        "side": "BUY", "hours": hours,
        "entry": _r(entry), "entry_low": _r(q.bid if have_book else entry * 0.99), "entry_high": _r(entry if have_book else entry * 1.01),
        "stop": _r(prem_stop), "target1": _r(prem_t1), "target2": _r(prem_t2),
        "spot_stop": _r(spot * (1 + sp_stop)), "spot_target1": _r(spot * (1 + sp_t1)), "spot_target2": _r(spot * (1 + sp_t2)),
        "expected_move_pts": _r(spot * em), "expected_move_pct": _r(em * 100),
        "risk_per_lot": _r(risk * lot, 0), "reward_per_lot": _r(reward * lot, 0),
        "reward_risk": _r(reward / risk, 2) if risk > 0 else None,
        "decay_if_flat": _r(entry - prem_flat), "decay_if_flat_per_lot": _r((entry - prem_flat) * lot, 0),
        "prob_target1": _r(_touch_prob(sp_t1, sigma_h, hours), 3), "prob_stop": _r(_touch_prob(sp_stop, sigma_h, hours), 3),
        "exit_by": exit_by, "exit_at": exit_at.isoformat(timespec="minutes"),
        "entry_note": ("Live order book: place a LIMIT buy between bid and ask." if have_book and is_open else
                       "Market is closed, so these are last-session prices. Re-check the premium after 9:15 before entering;"
                       " if it opens far away, re-run this analysis."),
    }

    # ---- the chart, its strategies and patterns (holding period ~ 1 day for an intraday call)
    rep = analyze_underlying(symbol, daily, None, 1)
    setups = rep["setups"]
    mine = [s for s in setups if s["direction"] == want]
    against = [s for s in setups if s["direction"] != want]
    fired_for = [s for s in mine if s["signal_active"] and s["verdict"] in ("working", "weak")]
    fired_against = [s for s in against if s["signal_active"] and s["verdict"] in ("working", "weak")]
    working_for = sorted([s for s in mine if s["verdict"] == "working"], key=lambda s: -s["oos_avg_r"])
    pat = rep["context"]["patterns"]
    oi = analyze_oi(chain)

    # ---- score: reasons for and against this direction
    reasons: list[dict] = []

    def add(points: float, text: str):
        reasons.append({"points": round(points, 2), "text": text})

    tr = rep["context"]["trend"]["label"]
    if tr != "sideways":
        add(1.0 if (tr == "uptrend") == (direction == 1) else -1.0, f"Daily trend is {tr}.")
    it = intra.get("trend")
    if it in ("up", "down"):
        add(1.0 if (it == "up") == (direction == 1) else -1.0,
            f"Intraday price is {'above' if it == 'up' else 'below'} VWAP with short averages pointing {it}.")
    for s in fired_for[:2]:
        add(1.5 if s["verdict"] == "working" else 0.7, f"{s['name']} signal fired today ({s['verdict']} on this stock, {s['n']} past trades).")
    for s in fired_against[:2]:
        add(-1.5 if s["verdict"] == "working" else -0.7, f"{s['name']} fired the other way today ({s['verdict']}).")
    if pat.get("chart_pattern") and pat.get("chart_bars_ago", 99) <= 5:
        add(1.0 if pat["chart_direction"] == want else -1.0, f"{pat['chart_pattern'].capitalize()} breakout {pat['chart_bars_ago']} day(s) ago.")
    if pat.get("candle"):
        add(0.5 if pat["candle_direction"] == want else -0.5, f"{pat['candle'].capitalize()} candle in the last 3 days.")
    if pat.get("lookalikes"):
        up = pat["lookalike_pct_up"]
        lean = (up - 50) / 50 * direction
        if abs(up - 50) >= 10:
            add(round(lean * 1.5, 2), f"{pat['lookalikes']} look-alike past charts: {up:.0f}% went up next day (avg {pat['lookalike_mean_fwd_pct']:+.2f}%).")
    sd = rep["similar_days"]
    if sd.get("k") and abs(sd["pct_up"] - 50) >= 10:
        add(0.5 if (sd["pct_up"] > 50) == (direction == 1) else -0.5, f"Similar past days: {sd['pct_up']:.0f}% rose.")
    if oi.get("bias") in ("bullish", "bearish"):
        add(0.5 * oi["bias_score"] * direction, f"Option open interest leans {oi['bias']} (PCR {oi.get('pcr')}).")
    wall = oi.get("call_wall") if direction == 1 else oi.get("put_wall")
    if wall and abs(wall / spot - 1) < em * 1.5:
        add(-0.7, f"Big {'call' if direction == 1 else 'put'} wall at {wall:g}, inside the expected move: price may stall there.")
    if basics["iv_hv_ratio"] and basics["iv_hv_ratio"] >= 1.3:
        add(-0.5, f"Option is expensive: IV {basics['iv']}% vs realised {basics['hv20']}%.")
    if plan["decay_if_flat"] and reward > 0 and plan["decay_if_flat"] > 0.3 * reward:
        add(-0.5, f"Time decay costs about ₹{plan['decay_if_flat_per_lot']:,.0f} per lot if price goes nowhere for {hours:g}h.")
    if have_book and q.spread_pct > 3:
        add(-0.5, f"Wide bid-ask spread ({q.spread_pct:.1f}%): you lose some just getting in and out.")
    if (q.oi / lot) < 50:
        add(-0.5, "Thin open interest: hard to exit in a hurry.")
    if cal_days <= 1:
        add(-0.5, "Expiry day/next day: premium can collapse very fast.")
    news = news or []
    events = events or []

    def prem(spot_frac: float, h: float) -> float:
        t = max(t_now - h / SESSION_HOURS * (7 / 5) / 365, 0.1 / 365)
        return max(bs_price(spot * (1 + spot_frac), c.strike, t, rate, iv, kind) + adj, 0.05)

    impact = news_impact(
        symbol=symbol, kind=kind, news=news, history=news_history or [], upcoming=upcoming or events,
        past_event_dates=past_event_dates or {}, daily=daily, spot=spot, sigma_h=sigma_h, hours=hours, entry=entry,
        lot=lot, expiry=c.expiry, prem=prem, target1=prem_t1, now=now_ist(),
        session_day=session_day_for(now_ist(), is_open, add_trading_days))
    pw, pn = impact["prob"]["higher_with_news"], impact["prob"]["higher_without_news"]
    if impact["tilt_label"] != "neutral" and pw is not None and pn is not None:
        shift = (pw - pn) * 100
        add(round(max(min(shift / 5, 1.5), -1.5), 2),
            f"News tilt is {impact['tilt_label']} ({impact['headlines']} headlines): odds this premium is higher at exit move "
            f"from {pn * 100:.0f}% to {pw * 100:.0f}%.")
    if impact["events_in_window"]:
        ev = next(e for e in impact["upcoming"] if e["in_window"])
        add(-0.3, f"{ev['name']} falls in your window (typical move ±{ev['typical_move_pct']}%): bigger swings both ways.")
    warnings = [f"{e['date']}: {e.get('kind', 'event')} {('- ' + e['note']) if e.get('note') else ''}".strip() for e in events]
    if not is_open:
        warnings.insert(0, "Market is closed: prices are from the last session. Gaps at 9:15 can move the premium a lot.")

    score = round(sum(r["points"] for r in reasons), 2)
    verdict = "Favourable" if score >= 2 else "Against" if score <= -1 else "Mixed"
    reasons.sort(key=lambda r: -abs(r["points"]))
    return {
        "query": {"symbol": symbol, "kind": kind, "strike": strike, "hours": hours},
        "contract": {"trading_symbol": c.trading_symbol, "instrument_key": c.instrument_key, "symbol": symbol,
                     "kind": kind, "strike": c.strike, "expiry": c.expiry.isoformat(), "lot_size": lot,
                     "underlying_key": ukey, "is_index": c.is_index},
        "market_open": is_open,
        "as_of": now_ist().isoformat(timespec="seconds"),
        "basics": basics,
        "plan": plan,
        "intraday": intra,
        "chart": {
            "trend": rep["context"]["trend"], "volatility": rep["context"]["volatility"], "patterns": pat,
            "similar_days": sd,
            "fired_for": [_slim(s) for s in fired_for], "fired_against": [_slim(s) for s in fired_against],
            "working_for": [_slim(s) for s in working_for[:4]],
            "verdict_counts": rep["verdict_counts"],
        },
        "oi": oi,
        "news": news,
        "events": events,
        "news_impact": impact,
        "warnings": warnings,
        "score": score, "verdict": verdict, "reasons": reasons,
        "expiries": sorted({x.expiry.isoformat() for x in cons if x.instrument_type == kind and x.expiry >= today})[:8],
    }


def _slim(s: dict) -> dict:
    return {k: s.get(k) for k in ("test_id", "name", "direction", "verdict", "grade", "n", "win_rate", "oos_avg_r",
                                  "signal_active", "last_signal_date")}


def template_summary(a: dict) -> str:
    b, p = a["basics"], a["plan"]
    lines = [
        f"{a['verdict']} for buying {a['contract']['trading_symbol']} over the next {p['hours']:g} hours (score {a['score']:+.1f}).",
        f"Entry ₹{p['entry_low']}–{p['entry_high']}, stop ₹{p['stop']} (spot {p['spot_stop']}), "
        f"targets ₹{p['target1']} / ₹{p['target2']} (spot {p['spot_target1']} / {p['spot_target2']}).",
        f"One lot is {b['lot_size']} qty and costs ₹{b['cost_per_lot']:,.0f}; risk ₹{p['risk_per_lot']:,.0f} to make ₹{p['reward_per_lot']:,.0f} at target 1.",
        f"Odds the spot reaches target 1 in {p['hours']:g}h: about {(p['prob_target1'] or 0) * 100:.0f}% (stop: {(p['prob_stop'] or 0) * 100:.0f}%).",
    ]
    ni = a.get("news_impact") or {}
    if ni.get("prob", {}).get("higher_with_news") is not None:
        lines.append(f"News: {ni['tilt_label']}; chance the premium is higher at exit {ni['prob']['higher_with_news'] * 100:.0f}% "
                     f"({ni['verdict'].lower()}).")
    if a["reasons"]:
        lines.append("Main reason: " + a["reasons"][0]["text"])
    return " ".join(lines)


# ------------------------------------------------------------------ search suggestions
def suggest(md: MarketData, text: str, limit: int = 12) -> dict:
    """Suggestions while typing: symbols first, then strikes (CE and PE) around the money for the chosen expiry."""
    p = parse_query(text)
    raw = (text or "").strip().upper()
    names = []
    try:
        names = list(getattr(md, "fno_symbols")())
    except Exception:
        names = []
    sym = p["symbol"] or ""
    exact = sym in names or (not names and sym)
    typing_symbol = bool(raw) and " " not in raw and not exact
    if not raw or typing_symbol or (sym and not exact):
        pre = [n for n in names if n.startswith(sym)]
        inner = [n for n in names if sym and sym in n and n not in pre]
        indices = [n for n in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX") if n in names or not names]
        pool = pre + inner if sym else indices + [n for n in names if n not in indices]
        return {"kind": "symbol", "items": [{"label": n, "value": n + " "} for n in pool[:limit]]}
    cons = (md.contracts([sym]) or {}).get(sym) or []
    today = today_ist()
    opts = [c for c in cons if c.instrument_type in ("CE", "PE") and c.expiry >= today]
    if not opts:
        return {"kind": "none", "items": [], "note": f"No options found for {sym}."}
    ukey = next((c.underlying_key for c in cons if c.instrument_type != "EQ"), cons[0].underlying_key)
    try:
        spot = md.ltp([ukey]).get(ukey) or 0.0
    except Exception:
        spot = 0.0
    exps = sorted({c.expiry for c in opts})
    toks = raw.split()
    if len(toks) == 2 and toks[1].isdigit() and not p["month"]:
        p["day"] = None
    exp = None
    if p["expiry"]:
        exp = min(exps, key=lambda e: abs((e - date.fromisoformat(p["expiry"])).days))
    elif p["day"] or p["month"]:
        exp = next((e for e in exps if (not p["day"] or e.day == p["day"]) and (not p["month"] or e.month == p["month"])), None)
    exp = exp or next((e for e in exps if e > today), exps[0])
    strikes = sorted({c.strike for c in opts if c.expiry == exp})
    last = raw.split()[-1] if raw.split() else ""
    if p["strike"] is None and last.isdigit() and not p["month"] and len(raw.split()) == 2:
        p["strike"] = float(last)  # "NIFTY 27" is the start of a strike, not the 27th
    if p["strike"]:
        typed = str(int(p["strike"])) if p["strike"] == int(p["strike"]) else str(p["strike"])
        cand = [k for k in strikes if f"{k:g}".startswith(typed)] or strikes
        centre = p["strike"] if f"{p['strike']:g}" in {f"{k:g}" for k in strikes} else (spot or strikes[len(strikes) // 2])
    else:
        cand, centre = strikes, spot or strikes[len(strikes) // 2]
    cand = sorted(cand, key=lambda k: abs(k - centre))[: max(limit // 2, 3)]
    kinds = [p["kind"]] if p["kind"] else ["CE", "PE"]
    atm = min(strikes, key=lambda k: abs(k - spot)) if spot else None
    items = []
    for k in sorted(cand):
        for kind in kinds:
            m = (spot - k) * (1 if kind == "CE" else -1) if spot else 0
            tag = "" if not spot else "ATM" if k == atm else ("ITM" if m > 0 else "OTM")
            label = f"{sym} {k:g} {kind} {exp.strftime('%d %b').upper()}"
            items.append({"label": label, "value": label, "tag": tag, "expiry": exp.isoformat()})
    return {"kind": "contract", "symbol": sym, "spot": round(spot, 2) if spot else None, "expiry": exp.isoformat(),
            "items": items[:limit]}
