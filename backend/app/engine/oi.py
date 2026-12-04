"""Open-interest analysis of one option chain: where option writers (usually the bigger players)
have positioned themselves.

* PCR (put-call ratio of open interest): many puts written = writers expect support below.
* Max pain: the expiry price at which option buyers, in total, would collect the least.
* Call wall / put wall: the strikes with the most call OI above spot (resistance) and the most
  put OI below spot (support).
* OI change: fresh puts written vs fresh calls written since the previous session.
* Futures build-up (Angel One): long build-up, short build-up, short covering or long unwinding.

This reads crowd positioning. It is context for the agents, not a forecast.
"""

from __future__ import annotations

from ..market.base import ChainSnapshot

BULLISH_BUILDUP = {"long build-up", "short covering"}
BEARISH_BUILDUP = {"short build-up", "long unwinding"}


def _r(x, nd=2):
    return round(float(x), nd) if x is not None else None


def analyze_oi(chain: ChainSnapshot, buildup: str | None = None) -> dict:
    out = {"test_id": f"oi.{chain.expiry.isoformat()}", "expiry": chain.expiry.isoformat(), "pcr": None,
           "max_pain": None, "max_pain_dist_pct": None, "call_wall": None, "call_wall_dist_pct": None,
           "put_wall": None, "put_wall_dist_pct": None, "ce_oi_change": None, "pe_oi_change": None,
           "bias_score": 0.0, "bias": "neutral", "futures_buildup": buildup or "n/a", "reasons": []}
    ce = {q.strike: q for q in chain.quotes if q.option_type == "CE"}
    pe = {q.strike: q for q in chain.quotes if q.option_type == "PE"}
    spot = chain.spot
    ce_oi, pe_oi = sum(q.oi for q in ce.values()), sum(q.oi for q in pe.values())
    if not (ce and pe and spot and ce_oi > 0 and pe_oi > 0):
        return out
    pcr = pe_oi / ce_oi
    strikes = sorted(set(ce) | set(pe))

    def payout(k: float) -> float:  # what option buyers would collect if expiry settled at k
        return (sum(max(k - s, 0.0) * q.oi for s, q in ce.items())
                + sum(max(s - k, 0.0) * q.oi for s, q in pe.items()))

    max_pain = min(strikes, key=payout)
    above = [q for q in ce.values() if q.strike >= spot]
    below = [q for q in pe.values() if q.strike <= spot]
    call_wall = max(above, key=lambda q: q.oi).strike if above else None
    put_wall = max(below, key=lambda q: q.oi).strike if below else None
    ce_chg = sum(q.oi - q.prev_oi for q in ce.values() if q.prev_oi > 0) if any(q.prev_oi for q in ce.values()) else None
    pe_chg = sum(q.oi - q.prev_oi for q in pe.values() if q.prev_oi > 0) if any(q.prev_oi for q in pe.values()) else None

    score, reasons = 0.0, []
    if 1.0 <= pcr <= 1.6:
        score += 1
        reasons.append(f"PCR {pcr:.2f}: more puts written than calls (support below)")
    elif pcr > 1.6:
        reasons.append(f"PCR {pcr:.2f} is stretched; crowded put writing can unwind sharply")
    elif pcr < 0.7:
        score -= 1
        reasons.append(f"PCR {pcr:.2f}: call writers dominate (resistance above)")
    if ce_chg is not None and pe_chg is not None:
        if pe_chg > 0 and pe_chg > 1.2 * max(ce_chg, 0):
            score += 1
            reasons.append("fresh put writing outpaces call writing today")
        elif ce_chg > 0 and ce_chg > 1.2 * max(pe_chg, 0):
            score -= 1
            reasons.append("fresh call writing outpaces put writing today")
    b = (buildup or "").lower()
    if b in BULLISH_BUILDUP:
        score += 1
        reasons.append(f"futures show {b}")
    elif b in BEARISH_BUILDUP:
        score -= 1
        reasons.append(f"futures show {b}")
    score = max(min(score, 2.0), -2.0)
    out.update({
        "pcr": _r(pcr, 3), "max_pain": max_pain, "max_pain_dist_pct": _r((max_pain / spot - 1) * 100),
        "call_wall": call_wall, "call_wall_dist_pct": _r((call_wall / spot - 1) * 100) if call_wall else None,
        "put_wall": put_wall, "put_wall_dist_pct": _r((1 - put_wall / spot) * 100) if put_wall else None,
        "ce_oi_change": _r(ce_chg, 0) if ce_chg is not None else None,
        "pe_oi_change": _r(pe_chg, 0) if pe_chg is not None else None,
        "bias_score": score, "bias": "bullish" if score >= 1 else "bearish" if score <= -1 else "neutral",
        "reasons": reasons,
    })
    return out


def room_to_wall(oi: dict, direction: str) -> float | None:
    """% distance from spot to the wall in the trade's way (call wall for longs, put wall for shorts)."""
    return oi.get("call_wall_dist_pct") if direction == "long" else oi.get("put_wall_dist_pct")
