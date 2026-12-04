"""'What if...' questions asked during a pause, answered with recomputed numbers, not guesses.

Understands: hold N days, risk N%, stop N%, target N R, capital Rs N. Re-runs the backtests,
option tests and sizing with the changed values and returns a compact text block plus the data.
"""

from __future__ import annotations

import re
from datetime import date

import pandas as pd

from ..config import Settings
from ..engine.backtest import run_backtest, summarize
from ..engine import indicators as ind
from ..engine.option_tests import contract_tests
from ..engine.setups import SETUPS
from ..engine.sizing import Budget, size_position
from ..market.base import ChainSnapshot
from .schemas import WhatIf

PATTERNS = {
    "hold_days": [r"hold(?:ing)?\s*(?:it\s*)?(?:for\s*)?(\d{1,2})\s*(?:trading\s*)?days?", r"(\d{1,2})[\s-]*day\s*hold"],
    "risk_pct": [r"risk(?:ing)?\s*(?:of\s*)?(\d+(?:\.\d+)?)\s*%", r"(\d+(?:\.\d+)?)\s*%\s*risk"],
    "stop_pct": [r"stop(?:\s*loss)?\s*(?:at|of)?\s*(\d+(?:\.\d+)?)\s*%"],
    "target_r": [r"target\s*(?:of|at)?\s*(\d+(?:\.\d+)?)\s*r\b", r"(\d+(?:\.\d+)?)\s*r\s*target"],
    "capital": [r"capital\s*(?:of)?\s*(?:rs\.?|₹)?\s*([\d,]+)", r"(?:rs\.?|₹)\s*([\d,]{4,})"],
}


def parse(question: str) -> WhatIf:
    q = question.lower()
    found = {}
    for field, pats in PATTERNS.items():
        for p in pats:
            m = re.search(p, q)
            if m:
                raw = m.group(1).replace(",", "")
                found[field] = int(raw) if field == "hold_days" else float(raw)
                break
    return WhatIf(**found)


def compute(wi: WhatIf, cand: dict, verified: dict | None, inputs: dict, candles: pd.DataFrame,
            chains: dict[str, ChainSnapshot], s: Settings, today: date) -> tuple[str, dict]:
    if not any(v is not None for v in wi.model_dump().values()):
        return "", {}
    hold = wi.hold_days or inputs["hold_days"]
    risk_pct = wi.risk_pct or inputs["risk_pct"]
    capital = wi.capital or inputs["capital"]
    stop_pct = wi.stop_pct or s.option_stop_pct
    target_r = wi.target_r or inputs.get("target_r") or s.target_r
    data: dict = {"changes": {k: v for k, v in wi.model_dump().items() if v is not None}}
    lines = [f"WHAT-IF RESULTS ({', '.join(f'{k}={v}' for k, v in data['changes'].items())}):"]

    setup_id = (verified or {}).get("setup_id") or (cand["report"].get("best_long") or cand["report"].get("best_short") or {}).get("test_id")
    if setup_id:
        _, name, direction = setup_id.split(".")
        long_sig, short_sig = SETUPS[name](candles)
        sig = long_sig if direction == "long" else short_sig
        o, h, l, c = (candles[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        a = ind.atr(candles["high"], candles["low"], candles["close"], 14).to_numpy()
        res = run_backtest(o, h, l, c, a, sig, 1 if direction == "long" else -1, hold, rr=target_r)
        m = summarize(res.trades, int(len(candles) * 0.7))
        old = next((r for r in cand["report"]["setups"] if r["test_id"] == setup_id), {})
        data["setup"] = {"test_id": setup_id, "hold_days": hold, **m}
        lines.append(f"- {setup_id} with hold {hold}d, target {target_r}R: trades={m['n']}, win_rate={m['win_rate']:.3f}, "
                     f"avg_r={m['avg_r']:+.3f}, oos_avg_r={m['oos_avg_r']:+.3f} (was win_rate={old.get('win_rate', 0):.3f}, "
                     f"avg_r={old.get('avg_r', 0):+.3f} at {old.get('hold_days')}d)")

    if verified and verified.get("kind") in ("CE", "PE"):
        fit = next((f for f in cand["fits"] if f["instrument_key"] == verified["instrument_key"]), None)
        chain = chains.get(fit["expiry"]) if fit else None
        if fit and chain:
            fit = {**fit, "entry_price": verified["entry"]}
            t = contract_tests(fit, chain, candles, today, hold, stop_pct, target_r, s.risk_free_rate)
            data["option"] = t
            lines.append(f"- {t['contract']}: hist_prob_target={t['hist_prob_target']}, theta_burn_pct={t['theta_burn_pct']} "
                         f"over {t['hold_days']}d, stop={t['stop']}, target={t['target']}")
            grid = ", ".join(f"{g['move_pct']:+.0f}%: Rs {g['pnl_per_lot']:,.0f}" for g in t["what_if"])
            lines.append(f"- P&L per lot at the new horizon: {grid}")
    if verified and verified.get("status") == "PROPOSE":
        entry, lot = verified["entry"], verified["lot_size"]
        stop = entry * (1 - stop_pct / 100) if (wi.stop_pct and verified["kind"] in ("CE", "PE")) else verified["stop"]
        risk_per_lot = abs(entry - stop) * lot
        if verified["kind"] == "SPREAD":  # spreads are sized on their defined worst case
            risk_per_lot = verified["max_loss"] / max(verified["lots"], 1)
        cost = verified["capital_used"] / max(verified["lots"], 1)
        sz = size_position(Budget(capital, risk_pct, inputs.get("tolerance_pct", 0)), cost, risk_per_lot)
        data["sizing"] = sz
        lines.append(f"- Sizing with capital Rs {capital:,.0f} and {risk_pct}% risk: lots={sz['lots']}, "
                     f"max_loss=Rs {sz['max_loss']:,.0f}, capital_used=Rs {sz['capital_used']:,.0f}"
                     + (f" ({sz['reason']})" if sz.get("reason") else ""))
    return "\n".join(lines), data
