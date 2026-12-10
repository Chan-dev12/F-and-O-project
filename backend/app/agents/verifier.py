"""Checks the Decision Maker's proposal with code before anyone argues about it.

* Every cited number must match the test report (no invented statistics).
* The instrument must come from the budget filter's list and match the strategy.
* Sizing, max loss, reward:risk and expected value after charges are recomputed here,
  at the LIVE price, never taken from the LLM.
* Expected value <= 0 turns the proposal into NO_SETUP.
* Spreads use fixed exit rules (from settings) and are sized on their defined worst case.
* When volatility is in its top 20% of the past year, the size is cut (volatility-scaled sizing).
"""

from __future__ import annotations

import math

from ..config import Settings
from ..engine.sizing import Budget, size_position
from ..market.base import MarketData
from ..market.broker import SPREAD_STRATEGIES, strategy_sign
from .schemas import Thesis

KIND_FOR = {"BUY_CE": "CE", "BUY_PE": "PE", "LONG_FUT": "FUT", "SHORT_FUT": "FUT", "BUY_STOCK": "EQ",
            **{k: "SPREAD" for k in SPREAD_STRATEGIES}}
DIRECTION_FOR = {"BUY_CE": "long", "BUY_PE": "short", "LONG_FUT": "long", "SHORT_FUT": "short", "BUY_STOCK": "long",
                 "BULL_CALL_SPREAD": "long", "BULL_PUT_SPREAD": "long", "BEAR_PUT_SPREAD": "short",
                 "BEAR_CALL_SPREAD": "short"}


def vol_scale(lots: int, candidate: dict, s: Settings) -> tuple[int, str | None]:
    """Cut size when volatility is unusually high (hv20 in the top 20% of the last year)."""
    vol = candidate["report"]["context"]["volatility"]
    if not s.volatility_sizing or vol.get("label") != "high" or lots <= 1:
        return lots, None
    new = max(1, math.floor(lots * s.high_vol_size_factor))
    return new, (f"Size cut from {lots} to {new} lots: volatility is high "
                 f"(20-day volatility at the {vol.get('hv20_percentile')} percentile of the past year).")


def check_evidence(thesis_evidence: list[dict], flat: dict[str, float]) -> tuple[list[dict], list[dict]]:
    good, bad = [], []
    for e in thesis_evidence:
        key = f"{e['test_id']}.{e['metric']}"
        actual = flat.get(key)
        if actual is None:
            bad.append({**e, "problem": "not in report"})
            continue
        tol = max(abs(actual) * 0.03, 0.011)
        if abs(float(e["value"]) - actual) > tol:
            bad.append({**e, "problem": f"report says {actual:g}"})
        else:
            good.append({**e, "value": actual})
    return good, bad


def verify(thesis: Thesis, candidate: dict, flat: dict[str, float], inputs: dict, s: Settings,
           md: MarketData, live: dict[str, dict]) -> dict:
    t = thesis.model_dump()
    out = {"thesis": t, "status": "NO_SETUP", "notes": [], "bad_evidence": [], "good_evidence": []}
    if thesis.decision != "PROPOSE":
        out["notes"].append(thesis.no_setup_reason or "Decision Maker found no setup.")
        return out

    fit = next((f for f in candidate["fits"] if f["instrument_key"] == thesis.instrument_key), None)
    if fit is None:
        out["notes"].append("Instrument is not in the budget filter's list.")
        return out
    strategy = thesis.strategy or fit.get("strategy") or {"CE": "BUY_CE", "PE": "BUY_PE", "EQ": "BUY_STOCK", "FUT": "LONG_FUT"}[fit["kind"]]
    if KIND_FOR.get(strategy) != fit["kind"] or (fit["kind"] == "SPREAD" and fit["strategy"] != strategy):
        out["notes"].append(f"Strategy {strategy} does not match the {fit.get('strategy') or fit['kind']} contract.")
        return out
    direction = DIRECTION_FOR[strategy]
    setup = next((r for r in candidate["report"]["setups"] if r["test_id"] == thesis.setup_id), None)
    rep = candidate["report"]
    watch_ids = {b["test_id"] for b in (rep.get("best_long"), rep.get("best_short")) if b and b.get("watch")}
    if setup is None or (not setup["signal_active"] and setup["test_id"] not in watch_ids):
        out["notes"].append(f"Setup {thesis.setup_id} is not an active strategy today.")
        return out
    if not setup["signal_active"]:
        out["watch"] = True
        out["notes"].append(f"{setup['test_id']} has not fired yet: this is a conditional call (wait for the signal).")
    if setup["direction"] != direction:
        out["notes"].append(f"Setup {setup['test_id']} points {setup['direction']} but {strategy} is {direction}.")
        return out

    if fit["kind"] == "SPREAD":
        return _verify_spread(out, t, thesis, fit, setup, strategy, direction, candidate, flat, inputs, s, md, live)

    live_px = (live.get(fit["instrument_key"]) or {}).get("ltp")
    entry = float(thesis.entry_price or live_px or fit["entry_price"])
    stop = float(thesis.stop_price or fit.get("stop") or 0)
    target = float(thesis.target_price or fit.get("target") or 0)
    if live_px and abs(entry / live_px - 1) > 0.05:
        ratio = float(live_px) / entry
        out["notes"].append(f"Entry {entry:.2f} was far from the live price {live_px:.2f}; re-based entry, stop and target "
                            f"on the live price (same % distances).")
        entry, stop, target = float(live_px), stop * ratio, target * ratio
        for k in ("entry_zone_low", "entry_zone_high"):
            if t.get(k):
                t[k] = round(t[k] * ratio, 2)
    sign = strategy_sign(strategy)
    if sign < 0:
        ok_levels = target < entry < stop
    else:
        ok_levels = stop < entry < target
    if not ok_levels or stop <= 0 or target <= 0:
        out["notes"].append("Stop and target are on the wrong side of the entry.")
        return out

    qty_per_lot = fit["lot_size"]
    risk_per_lot = abs(entry - stop) * qty_per_lot
    reward_per_lot = abs(target - entry) * qty_per_lot
    cost_per_lot = fit["cost_per_lot"] * (entry / fit["entry_price"]) if fit["kind"] in ("CE", "PE", "EQ") else fit["cost_per_lot"]
    budget = Budget(inputs["capital"], inputs["risk_pct"], inputs.get("tolerance_pct", 0))
    sz = size_position(budget, cost_per_lot, risk_per_lot)
    if sz["lots"] < 1:
        out["notes"].append(f"At the live price this no longer fits: {sz['reason']}.")
        return out
    sz["lots"], vnote = vol_scale(sz["lots"], candidate, s)
    if vnote:
        out["notes"].append(vnote)

    good, bad = check_evidence(t.get("evidence") or [], flat)
    out["good_evidence"], out["bad_evidence"] = good, bad
    if bad:
        out["notes"].append(f"{len(bad)} cited number(s) did not match the report and were dropped.")
    if len(good) < 2:
        out["notes"].append("Fewer than two verified pieces of evidence.")
        return out

    evidence_p = setup["oos_win_rate"] if setup["oos_n"] >= 5 else setup["win_rate"]
    p_used = min(float(thesis.win_probability), float(evidence_p) + 0.10)
    qty = sz["lots"] * qty_per_lot
    side_in, side_out = ("SELL", "BUY") if sign < 0 else ("BUY", "SELL")
    c_in, est1 = md.charges(fit["instrument_key"], qty, entry, side_in)
    c_out, est2 = md.charges(fit["instrument_key"], qty, (entry + target) / 2, side_out)
    charges = c_in + c_out
    reward, risk = reward_per_lot * sz["lots"], risk_per_lot * sz["lots"]
    ev = p_used * reward - (1 - p_used) * risk - charges

    out.update({
        "status": "PROPOSE", "instrument_key": fit["instrument_key"], "contract": fit["trading_symbol"],
        "label": fit.get("label") or fit["trading_symbol"],
        "kind": fit["kind"], "strategy": strategy, "direction": direction, "setup_id": setup["test_id"],
        "entry": round(entry, 2), "stop": round(stop, 2), "target": round(target, 2),
        "lots": sz["lots"], "lot_size": qty_per_lot, "quantity": qty,
        "capital_used": round(cost_per_lot * sz["lots"], 0), "max_loss": round(risk, 0), "reward": round(reward, 0),
        "reward_risk": round(reward / risk, 2) if risk else None, "charges": round(charges, 0),
        "charges_estimated": est1 or est2, "p_used": round(p_used, 3), "expected_value": round(ev, 0),
        "live_price": live_px, "expiry": fit.get("expiry"), "dte": fit.get("dte"),
        "time_stop_days": thesis.time_stop_days or inputs["hold_days"], "sign": sign,
        "worst_case_loss": round(entry * qty, 0) if fit["kind"] in ("CE", "PE") else None,
        "strike": fit.get("strike"),
    })
    if ev <= 0:
        out["status"] = "NO_SETUP"
        out["notes"].append(f"Expected value after charges is Rs {ev:,.0f}, not positive.")
    return out


def _verify_spread(out: dict, t: dict, thesis: Thesis, fit: dict, setup: dict, strategy: str, direction: str,
                   candidate: dict, flat: dict[str, float], inputs: dict, s: Settings, md: MarketData,
                   live: dict[str, dict]) -> dict:
    credit, width, lot = bool(fit["credit"]), float(fit["width"]), int(fit["lot_size"])
    live_px = (live.get(fit["instrument_key"]) or {}).get("ltp")
    entry = float(live_px) if live_px and 0 < live_px < width else float(fit["entry_price"])
    if live_px is not None and not (0 < live_px < width):
        out["notes"].append(f"Live spread price {live_px} looks stale; used the tested price {fit['entry_price']}.")
    # exits come from fixed rules, never from the LLM
    if credit:
        stop, target = min(entry * s.credit_spread_stop_mult, width), entry * (1 - s.credit_spread_target_pct / 100)
        max_loss_ps, cost_per_lot = width - entry, width * lot
    else:
        stop, target = entry * (1 - s.debit_spread_stop_pct / 100), entry + s.debit_spread_target_pct / 100 * (width - entry)
        max_loss_ps, cost_per_lot = entry, entry * lot
    if thesis.stop_price or thesis.target_price:
        out["notes"].append("Spread exits follow the fixed rules in settings; the proposed stop/target were replaced.")
    ratio = entry / fit["entry_price"] if fit["entry_price"] else 1.0
    for k in ("entry_zone_low", "entry_zone_high"):
        if t.get(k) and abs(ratio - 1) > 0.05:
            t[k] = round(t[k] * ratio, 2)
    if not t.get("entry_zone_low") or not t.get("entry_zone_high") or not (t["entry_zone_low"] <= entry <= t["entry_zone_high"]):
        t["entry_zone_low"], t["entry_zone_high"] = round(entry * 0.9, 2), round(entry * 1.1, 2)

    budget = Budget(inputs["capital"], inputs["risk_pct"], inputs.get("tolerance_pct", 0))
    sz = size_position(budget, cost_per_lot, max_loss_ps * lot)  # sized on the defined worst case
    if sz["lots"] < 1:
        out["notes"].append(f"At the live price this spread no longer fits: {sz['reason']}.")
        return out
    sz["lots"], vnote = vol_scale(sz["lots"], candidate, s)
    if vnote:
        out["notes"].append(vnote)

    good, bad = check_evidence(t.get("evidence") or [], flat)
    out["good_evidence"], out["bad_evidence"] = good, bad
    if bad:
        out["notes"].append(f"{len(bad)} cited number(s) did not match the report and were dropped.")
    if len(good) < 2:
        out["notes"].append("Fewer than two verified pieces of evidence.")
        return out

    test = next((x for x in candidate["options"].get("spreads", []) if x["instrument_key"] == fit["instrument_key"]), {})
    pop = test.get("hist_prob_breakeven")
    setup_p = setup["oos_win_rate"] if setup["oos_n"] >= 5 else setup["win_rate"]
    if credit:  # a credit spread wins when price merely stays on the right side of breakeven
        p_used = min(float(thesis.win_probability), float(pop if pop is not None else setup_p))
    else:
        p_used = min(float(thesis.win_probability), float(setup_p) + 0.10)
    lots = sz["lots"]
    qty = lots * lot
    charges, est = 0.0, False
    for leg in fit["legs"]:
        side_in = leg["side"]
        side_out = "SELL" if side_in == "BUY" else "BUY"
        c1, e1 = md.charges(leg["instrument_key"], qty, leg["price"], side_in)
        c2, e2 = md.charges(leg["instrument_key"], qty, leg["price"], side_out)
        charges, est = charges + c1 + c2, est or e1 or e2
    reward = abs(target - entry) * qty
    stop_risk = abs(entry - stop) * qty
    worst = max_loss_ps * qty
    ev = p_used * reward - (1 - p_used) * stop_risk - charges
    legs = [{**leg, "live": (live.get(leg["instrument_key"]) or {}).get("ltp")} for leg in fit["legs"]]
    out.update({
        "status": "PROPOSE", "instrument_key": fit["instrument_key"], "contract": fit["trading_symbol"],
        "label": fit.get("label") or fit["trading_symbol"],
        "kind": "SPREAD", "strategy": strategy, "direction": direction, "setup_id": setup["test_id"],
        "entry": round(entry, 2), "stop": round(stop, 2), "target": round(target, 2),
        "lots": lots, "lot_size": lot, "quantity": qty, "capital_used": round(cost_per_lot * lots, 0),
        "margin_is_estimate": credit, "max_loss": round(worst, 0), "worst_case_loss": round(worst, 0),
        "stop_loss_rs": round(stop_risk, 0), "reward": round(reward, 0),
        "reward_risk": round(reward / stop_risk, 2) if stop_risk else None, "charges": round(charges, 0),
        "charges_estimated": est, "p_used": round(p_used, 3), "pop": pop, "expected_value": round(ev, 0),
        "live_price": live_px, "expiry": fit.get("expiry"), "dte": fit.get("dte"), "credit": credit,
        "width": width, "legs": legs, "buy_strike": fit["buy_strike"], "sell_strike": fit["sell_strike"],
        "breakeven": fit["breakeven"], "time_stop_days": thesis.time_stop_days or inputs["hold_days"],
        "sign": strategy_sign(strategy),
    })
    if ev <= 0:
        out["status"] = "NO_SETUP"
        out["notes"].append(f"Expected value after charges is Rs {ev:,.0f}, not positive.")
    return out
