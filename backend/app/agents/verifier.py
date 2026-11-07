"""Checks the Decision Maker's proposal with code before anyone argues about it.

* Every cited number must match the test report (no invented statistics).
* The instrument must come from the budget filter's list and match the strategy.
* Sizing, max loss, reward:risk and expected value after charges are recomputed here,
  at the LIVE price, never taken from the LLM.
* Expected value <= 0 turns the proposal into NO_SETUP.
"""

from __future__ import annotations

from ..config import Settings
from ..engine.sizing import Budget, size_position
from ..market.base import MarketData
from .schemas import Thesis

KIND_FOR = {"BUY_CE": "CE", "BUY_PE": "PE", "LONG_FUT": "FUT", "SHORT_FUT": "FUT", "BUY_STOCK": "EQ"}
DIRECTION_FOR = {"BUY_CE": "long", "BUY_PE": "short", "LONG_FUT": "long", "SHORT_FUT": "short", "BUY_STOCK": "long"}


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
    strategy = thesis.strategy or {"CE": "BUY_CE", "PE": "BUY_PE", "EQ": "BUY_STOCK", "FUT": "LONG_FUT"}[fit["kind"]]
    if KIND_FOR.get(strategy) != fit["kind"]:
        out["notes"].append(f"Strategy {strategy} does not match a {fit['kind']} contract.")
        return out
    direction = DIRECTION_FOR[strategy]
    setup = next((r for r in candidate["report"]["setups"] if r["test_id"] == thesis.setup_id), None)
    if setup is None or not setup["signal_active"]:
        out["notes"].append(f"Setup {thesis.setup_id} is not an active strategy today.")
        return out
    if setup["direction"] != direction:
        out["notes"].append(f"Setup {setup['test_id']} points {setup['direction']} but {strategy} is {direction}.")
        return out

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
    sign = -1 if strategy == "SHORT_FUT" else 1
    if strategy == "SHORT_FUT":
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
    side_in, side_out = ("SELL", "BUY") if strategy == "SHORT_FUT" else ("BUY", "SELL")
    c_in, est1 = md.charges(fit["instrument_key"], qty, entry, side_in)
    c_out, est2 = md.charges(fit["instrument_key"], qty, (entry + target) / 2, side_out)
    charges = c_in + c_out
    reward, risk = reward_per_lot * sz["lots"], risk_per_lot * sz["lots"]
    ev = p_used * reward - (1 - p_used) * risk - charges

    out.update({
        "status": "PROPOSE", "instrument_key": fit["instrument_key"], "contract": fit["trading_symbol"],
        "kind": fit["kind"], "strategy": strategy, "direction": direction, "setup_id": setup["test_id"],
        "entry": round(entry, 2), "stop": round(stop, 2), "target": round(target, 2),
        "lots": sz["lots"], "lot_size": qty_per_lot, "quantity": qty,
        "capital_used": round(cost_per_lot * sz["lots"], 0), "max_loss": round(risk, 0), "reward": round(reward, 0),
        "reward_risk": round(reward / risk, 2) if risk else None, "charges": round(charges, 0),
        "charges_estimated": est1 or est2, "p_used": round(p_used, 3), "expected_value": round(ev, 0),
        "live_price": live_px, "expiry": fit.get("expiry"), "dte": fit.get("dte"),
        "time_stop_days": thesis.time_stop_days or inputs["hold_days"], "sign": sign,
    })
    if ev <= 0:
        out["status"] = "NO_SETUP"
        out["notes"].append(f"Expected value after charges is Rs {ev:,.0f}, not positive.")
    return out
