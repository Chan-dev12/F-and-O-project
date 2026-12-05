"""How much recent and upcoming news can move ONE option, with probabilities.

Three inputs, each kept honest about how much data it rests on:

1. Recent headlines (last 48h). Each one is weighted by impact (high 1, medium 0.5, low 0.2), by how fresh it is
   (half-life 12 hours) and by how directly it concerns this symbol. Their bullish/bearish directions add up to a
   news "tilt" between -1 and +1.
2. How this symbol actually reacted to past headlines (last 14 days of stored news vs the next session's move).
   When there are enough of them, that hit rate decides how strongly the tilt shifts the expected move; otherwise
   a cautious default is used (news shifts the expected move by at most a third of a typical move).
3. Upcoming events (results, RBI, Fed, budget, expiry...). Their typical move comes from this symbol's own past
   moves on the same kind of event, or, without that history, from its biggest daily moves.

The move model is a normal distribution of the spot's return over the holding window: its spread is the measured
hourly volatility (plus the event's typical move if an event falls inside the window), its centre is the news drift.
The option is repriced with Black-Scholes at the window's end (time decay included), so the probabilities answer
"will this premium be higher when I exit?", not just "will the index go up?".
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Callable

import numpy as np
import pandas as pd

IMPACT_W = {"high": 1.0, "medium": 0.5, "low": 0.2}
HALF_LIFE_H = 12.0
DEFAULT_ALPHA = 0.35  # max share of one standard deviation that news can shift the expected move
TYPICAL_PCTL = {"results": 92, "budget": 90, "rbi": 80, "fed": 75, "policy": 80, "expiry": 60, "dividend": 55}
KIND_NAMES = {"results": "Quarterly results", "rbi": "RBI policy", "fed": "US Fed decision", "budget": "Union Budget",
              "expiry": "F&O expiry", "dividend": "Dividend / ex-date", "other": "Event"}
INDICES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX"}


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _r(x, n=2):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), n)


def _parse_dt(s: str) -> datetime | None:
    try:
        d = datetime.fromisoformat(s)
        return d
    except Exception:
        return None


def _session_of(ts: datetime, sessions: list[date]) -> date | None:
    """The trading session a headline can first move: same day if before 15:30 IST, else the next session."""
    d = ts.date()
    after_close = ts.hour * 60 + ts.minute >= 930
    for s in sessions:
        if s > d or (s == d and not after_close):
            return s
    return None


def reaction_study(history: list[dict], daily: pd.DataFrame) -> dict:
    """Did past bullish/bearish headlines on this symbol line up with the next session's move?"""
    if daily is None or len(daily) < 30 or not history:
        return {"n": 0}
    closes = daily.set_index(daily["ts"].dt.date)["close"]
    sessions = list(closes.index)
    rets = closes.pct_change()
    hits, moves, seen = 0, [], set()
    for h in history:
        if h.get("direction") not in ("bullish", "bearish"):
            continue
        ts = _parse_dt(h.get("published_at") or "")
        if ts is None:
            continue
        s = _session_of(ts, sessions)
        if s is None or s not in rets.index or (s, h["direction"]) in seen:
            continue
        seen.add((s, h["direction"]))  # one vote per session and direction (headlines repeat)
        r = float(rets.loc[s])
        if not math.isfinite(r):
            continue
        moves.append(abs(r) * 100)
        hits += (r > 0) == (h["direction"] == "bullish")
    n = len(moves)
    if not n:
        return {"n": 0}
    return {"n": n, "hit_rate": _r(hits / n, 3), "avg_abs_move_pct": _r(float(np.mean(moves)))}


def typical_event_move(kind: str, past_dates: list[date], daily: pd.DataFrame) -> tuple[float, int, str]:
    """Typical absolute % move on this kind of event: from past event days if any, else from big-move days."""
    closes = daily.set_index(daily["ts"].dt.date)["close"]
    rets = closes.pct_change().abs().dropna() * 100
    hits = [float(rets.loc[d]) for d in past_dates if d in rets.index]
    if len(hits) >= 2:
        return float(np.median(hits)), len(hits), f"median of {len(hits)} past {KIND_NAMES.get(kind, kind).lower()} days"
    last = rets.iloc[-500:]
    p = TYPICAL_PCTL.get(kind, 75)
    return float(np.percentile(last, p)) if len(last) else 1.0, 0, f"{p}th percentile of daily moves (no past dates on file)"


def _prob_beyond(m_req: float, mu: float, sd: float, up: bool) -> float:
    if sd <= 0:
        return float((mu > m_req) if up else (mu < m_req))
    z = (m_req - mu) / sd
    return 1 - _phi(z) if up else _phi(z)


def _touch_with_drift(b: float, mu: float, sd: float) -> float:
    """P(a Brownian path with total drift mu and total sd reaches level b>0 at some point in the window)."""
    if b <= 0:
        return 1.0
    if sd <= 0:
        return float(mu >= b)
    v = sd * sd
    a = _phi((-b + mu) / sd)
    expo = 2 * mu * b / v
    bterm = math.exp(min(expo, 50)) * _phi((-b - mu) / sd)
    return float(min(1.0, max(0.0, a + bterm)))


def _solve_move(prem: Callable[[float, float], float], hours: float, target: float, up: bool) -> float | None:
    """Spot return (fraction) at which the premium after `hours` equals `target`."""
    lo, hi = -0.35, 0.35
    f = lambda m: prem(m, hours) - target  # noqa: E731
    flo, fhi = f(lo), f(hi)
    if (flo > 0) == (fhi > 0):
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        fm = f(mid)
        if (fm > 0) == (fhi > 0):
            hi, fhi = mid, fm
        else:
            lo, flo = mid, fm
    return (lo + hi) / 2


def news_impact(*, symbol: str, kind: str, news: list[dict], history: list[dict], upcoming: list[dict],
                past_event_dates: dict[str, list[date]], daily: pd.DataFrame, spot: float, sigma_h: float,
                hours: float, entry: float, lot: int, expiry: date, prem: Callable[[float, float], float],
                target1: float, now: datetime, session_day: date) -> dict:
    sym = symbol.upper()
    is_index = sym in INDICES
    up = kind == "CE"
    dirn = 1 if up else -1

    # ---- 1) recent headlines -> tilt
    items, total = [], 0.0
    for n in news:
        ts = _parse_dt(n.get("published_at") or "")
        age_h = max((now - ts).total_seconds() / 3600, 0) if ts else 24.0
        mine = sym in (n.get("symbols") or [])
        rel = 1.2 if mine else (1.0 if is_index else 0.6)  # market news moves a single stock less than an index
        w = IMPACT_W.get(n.get("impact"), 0) * 0.5 ** (age_h / HALF_LIFE_H) * rel
        sign = 1 if n.get("direction") == "bullish" else -1 if n.get("direction") == "bearish" else 0
        total += w * sign
        items.append({"title": n.get("title"), "link": n.get("link"), "source": n.get("source"),
                      "published_at": n.get("published_at"), "age_hours": _r(age_h, 1), "impact": n.get("impact"),
                      "direction": n.get("direction"), "about": "this symbol" if mine else "whole market",
                      "weight": _r(w * sign, 3), "why": n.get("why")})
    tilt = math.tanh(total / 1.5)

    # ---- 2) how strongly news has actually moved this symbol
    study = reaction_study(history, daily)
    if study.get("n", 0) >= 6:
        alpha = float(np.clip((study["hit_rate"] - 0.5) * 2.4, 0.0, 0.6))
        alpha_src = (f"from {study['n']} past headlines on this symbol: {study['hit_rate'] * 100:.0f}% were followed by a move "
                     f"the same way (avg {study['avg_abs_move_pct']}%)")
    else:
        alpha = DEFAULT_ALPHA
        alpha_src = ("not enough past headlines on file for this symbol yet, so a cautious default is used "
                     "(news can shift the expected move by up to a third of a typical move)")

    sd_window = sigma_h * math.sqrt(max(hours, 0.1))
    drift = tilt * alpha * sd_window  # expected spot return from news over the window (fraction)

    # ---- 3) upcoming events
    ev_out, ev_var = [], 0.0
    for e in upcoming:
        try:
            d = date.fromisoformat(e["date"])
        except Exception:
            continue
        k = (e.get("kind") or "other").lower()
        mv, n_hist, how = typical_event_move(k, past_event_dates.get(k, []), daily)
        in_window = d == session_day
        if in_window:
            ev_var += (mv / 100) ** 2
        frac = mv / 100
        swing_up = (prem(frac, hours) - entry) * lot
        swing_dn = (prem(-frac, hours) - entry) * lot
        ev_out.append({
            "date": e["date"], "kind": k, "name": KIND_NAMES.get(k, k.title()), "note": e.get("note"),
            "days_away": (d - session_day).days, "in_window": in_window, "before_expiry": d <= expiry,
            "typical_move_pct": _r(mv), "typical_move_pts": _r(spot * frac), "basis": how, "history_n": n_hist,
            "premium_if_up_per_lot": _r(swing_up if up else swing_dn, 0),
            "premium_if_down_per_lot": _r(swing_dn if up else swing_up, 0),
            "note_iv": ("Option prices usually drop right after results/policy (IV crush), even if the stock moves your way."
                        if k in ("results", "rbi", "fed", "budget") else None),
        })

    sd_total = math.sqrt(sd_window ** 2 + ev_var)

    # ---- probabilities for THIS option (time decay included via repricing)
    m_even = _solve_move(prem, hours, entry, up)
    m_20 = _solve_move(prem, hours, entry * 1.2, up)
    m_t1 = _solve_move(prem, hours, target1, up)
    p_no = _prob_beyond(m_even, 0.0, sd_total, up) if m_even is not None else None
    p_yes = _prob_beyond(m_even, drift, sd_total, up) if m_even is not None else None
    p_20 = _prob_beyond(m_20, drift, sd_total, up) if m_20 is not None else None
    p_t1 = _touch_with_drift(abs(m_t1), drift * dirn, sd_total) if m_t1 is not None else None

    # ---- per-headline effect on the premium (share of the drift, in rupees per lot)
    delta_rupees_per_frac = (prem(0.001, hours) - prem(-0.001, hours)) / 0.002  # premium change per unit spot return
    for it in items:
        share = (it["weight"] or 0) / 1.5 * alpha * sd_window
        it["spot_move_pct"] = _r(share * 100, 3)
        it["premium_per_lot"] = _r(share * delta_rupees_per_frac * lot, 0)
        it["effect"] = "helps" if (it["premium_per_lot"] or 0) > 0 else "hurts" if (it["premium_per_lot"] or 0) < 0 else "neutral"
    items.sort(key=lambda i: -abs(i["premium_per_lot"] or 0))

    label = "bullish" if tilt > 0.15 else "bearish" if tilt < -0.15 else "neutral"
    if p_yes is None:
        verdict, why = "Unclear", "Could not price this option across moves."
    elif p_yes >= 0.58:
        verdict, why = "Likely to go higher", "News and volatility favour this option over your window."
    elif p_yes <= 0.42:
        verdict, why = "Likely to go lower", "Time decay and/or news work against this option over your window."
    else:
        verdict, why = "Coin flip", "News does not give a clear edge; the outcome rests on the next moves of the price."
    in_win = [e for e in ev_out if e["in_window"]]
    if in_win:
        why += f" {in_win[0]['name']} falls inside your window: expect a bigger swing (±{in_win[0]['typical_move_pct']}%)."

    return {
        "tilt": _r(tilt, 3), "tilt_label": label, "headlines": len(items),
        "drift_pct": _r(drift * 100, 3), "drift_pts": _r(spot * drift), "alpha": _r(alpha, 3), "alpha_basis": alpha_src,
        "reaction": study,
        "window_sd_pct": _r(sd_total * 100, 3), "events_in_window": len(in_win),
        "prob": {
            "higher_without_news": _r(p_no, 3), "higher_with_news": _r(p_yes, 3), "up_20pct": _r(p_20, 3),
            "reach_target1": _r(p_t1, 3),
            "breakeven_move_pct": _r(m_even * 100, 3) if m_even is not None else None,
        },
        "verdict": verdict, "why": why,
        "items": items, "upcoming": ev_out,
    }


def session_day_for(now: datetime, is_open: bool, add_trading_days) -> date:
    """The session the trade would run in: today while the market is open (or before 9:15 on a weekday)."""
    d = now.date()
    if is_open or (now.weekday() < 5 and now.hour * 60 + now.minute < 555):
        return d
    return add_trading_days(d, 1)


__all__ = ["news_impact", "reaction_study", "typical_event_move", "session_day_for", "timedelta"]
