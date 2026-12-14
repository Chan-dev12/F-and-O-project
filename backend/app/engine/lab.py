"""The strategy lab: every test Agent 1 relies on, computed by code (never by the LLM).

For each underlying it backtests every setup (including the chart-pattern ones) in both directions, labels each one
(working / weak / not working), runs the context tests and the similar-days check, then tests
each option contract that passed the budget filter. The flat metric map lets the verifier
check every number an agent cites.
"""

from __future__ import annotations

import copy
from collections import OrderedDict

from collections.abc import Callable
from datetime import date

import numpy as np
import pandas as pd

from ..config import Settings
from . import context as ctx
from . import indicators as ind
from .backtest import run_backtest, summarize
from .budget import BudgetResult
from .oi import analyze_oi
from .option_tests import contract_score, contract_tests, futures_tests, implied_move
from .spreads import spread_score, spread_tests
from .patterns import describe as describe_patterns
from .setups import SETUP_INFO, SETUPS, strategy_verdict

Emit = Callable[[dict], None]
GRADE_POINTS = {"A": 4.0, "B": 3.0, "C": 1.5, "D": 0.0}


def backtest_all(df: pd.DataFrame, hold: int, emit: Emit | None = None, symbol: str = "") -> list[dict]:
    o, h, l, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    a = ind.atr(df["high"], df["low"], df["close"], 14).to_numpy()
    split = int(len(df) * 0.7)
    rows = []
    for name, fn in SETUPS.items():
        long_sig, short_sig = fn(df, hold) if getattr(fn, "needs_hold", False) else fn(df)
        for direction, sig in ((1, long_sig), (-1, short_sig)):
            res = run_backtest(o, h, l, c, a, sig, direction, hold)
            m = summarize(res.trades, split)
            d = "long" if direction == 1 else "short"
            last_sig = df["ts"].iloc[res.last_signal_i].date().isoformat() if res.last_signal_i is not None else None
            row = {
                "test_id": f"setup.{name}.{d}", "setup": name, "name": SETUP_INFO[name]["name"],
                "family": SETUP_INFO[name]["family"], "direction": d, **m,
                "verdict": strategy_verdict(m), "signal_active": res.signal_active, "last_signal_date": last_sig,
                "hold_days": hold,
            }
            rows.append(row)
            if emit:
                emit({"type": "test", "symbol": symbol, "test": row})
    return rows


_LAB_CACHE: "OrderedDict[tuple, dict]" = OrderedDict()


def analyze_underlying(symbol: str, df: pd.DataFrame, index_df: pd.DataFrame | None, hold: int,
                       emit: Emit | None = None, iv_history: list[float] | None = None,
                       atm_iv: float | None = None) -> dict:
    """Runs every test for one symbol. Results are reused while the inputs are unchanged (same daily candles,
    holding period and option IV), because the backtests are the slowest part of a debate on a small server."""
    def tag(d):
        return None if d is None or not len(d) else (len(d), str(d["ts"].iloc[-1]), float(d["close"].iloc[-1]))

    key = (symbol, tag(df), tag(index_df), hold, round(atm_iv or 0, 1), len(iv_history or []))
    hit = _LAB_CACHE.get(key)
    if hit is not None:
        _LAB_CACHE.move_to_end(key)
        return copy.deepcopy(hit)
    rep = _analyze_underlying(symbol, df, index_df, hold, emit, iv_history, atm_iv)
    _LAB_CACHE[key] = copy.deepcopy(rep)
    while len(_LAB_CACHE) > 96:
        _LAB_CACHE.popitem(last=False)
    return rep


def _analyze_underlying(symbol: str, df: pd.DataFrame, index_df: pd.DataFrame | None, hold: int,
                        emit: Emit | None = None, iv_history: list[float] | None = None,
                        atm_iv: float | None = None) -> dict:
    setups = backtest_all(df, hold, emit, symbol)
    context = {
        "trend": ctx.trend_regime(df),
        "volatility": ctx.volatility_regime(df, iv_history, atm_iv),
        "gaps": ctx.gap_risk(df),
        "relative": ctx.relative_strength(df, index_df) if symbol != "NIFTY" else
        {"test_id": "context.relative", "label": "n/a", "ret20_pct": 0.0, "index_ret20_pct": 0.0, "rs20_pct": 0.0},
        "patterns": describe_patterns(df, hold),
    }
    similar = ctx.similar_days(df, hold)
    if emit:
        emit({"type": "context", "symbol": symbol, "context": context, "similar_days": similar})
    active = [s for s in setups if s["signal_active"]]

    def best(direction: str) -> dict | None:
        cands = [s for s in active if s["direction"] == direction]
        if not cands:
            return None
        return max(cands, key=lambda s: (GRADE_POINTS[s["grade"]], s["oos_avg_r"]))

    def watch(direction: str) -> dict | None:
        # No setup fired today: the best strategy that has historically worked here becomes a
        # conditional ("watch") idea, so the debate still ends with a concrete, triggered call.
        cands = [s for s in setups if s["direction"] == direction and s["verdict"] in ("working", "weak")
                 and s["oos_avg_r"] > 0]
        if not cands:
            return None
        return {**max(cands, key=lambda s: (s["verdict"] == "working", GRADE_POINTS[s["grade"]], s["oos_avg_r"])),
                "watch": True}

    mode = "active" if active else "watch"
    pick = best if active else watch
    verdicts = {v: sum(1 for s in setups if s["verdict"] == v) for v in ("working", "weak", "not working", "not enough trades")}
    return {
        "symbol": symbol,
        "last_date": df["ts"].iloc[-1].date().isoformat(),
        "last_close": round(float(df["close"].iloc[-1]), 2),
        "bars": len(df),
        "hold_days": hold,
        "setups": setups,
        "context": context,
        "similar_days": similar,
        "tests_run": len(setups) + len(context) + 1,
        "verdict_counts": verdicts,
        "active": [s["test_id"] for s in active],
        "mode": mode,
        "best_long": pick("long"),
        "best_short": pick("short"),
    }


def option_report(report: dict, budget: BudgetResult, candles: pd.DataFrame, today: date, s: Settings,
                  hold: int, emit: Emit | None = None, buildup: str | None = None, target_r: float | None = None) -> dict:
    """Tests for the best contracts (and spreads) in the direction(s) that have an active setup,
    plus open-interest positioning for every expiry examined."""
    out = {"implied_moves": [], "contracts": [], "futures": [], "spreads": [], "oi": [], "prefer_credit": False}
    for chain in budget.chains.values():
        out["implied_moves"].append(implied_move(chain, candles, today))
        out["oi"].append(analyze_oi(chain, buildup))
    hv20 = report["context"]["volatility"].get("hv20_pct") or 0
    atm_iv = next((im["atm_iv"] for im in out["implied_moves"] if im.get("atm_iv")), None)
    out["atm_iv_hv_ratio"] = round(atm_iv / hv20, 3) if atm_iv and hv20 else None
    out["prefer_credit"] = bool(out["atm_iv_hv_ratio"] and out["atm_iv_hv_ratio"] >= s.credit_spread_iv_hv)
    wanted = []
    if report["best_long"]:
        wanted.append(("CE", 1))
    if report["best_short"]:
        wanted.append(("PE", -1))
    for kind, direction in wanted:
        tests = []
        for fit in [f for f in budget.fits if f["kind"] == kind]:
            chain = budget.chains.get(fit["expiry"])
            if chain is None:
                continue
            t = contract_tests(fit, chain, candles, today, hold, s.option_stop_pct, target_r or s.target_r, s.risk_free_rate)
            t["score"] = contract_score(t)
            tests.append(t)
        tests.sort(key=lambda t: -t["score"])
        out["contracts"].extend(tests[:3])
        want_dir = "long" if direction == 1 else "short"
        sp_tests = []
        for fit in [f for f in budget.fits if f["kind"] == "SPREAD" and f["direction"] == want_dir]:
            t = spread_tests(fit, candles, today, s)
            t["score"] = spread_score(t, out["prefer_credit"])
            sp_tests.append(t)
        for credit in (False, True):  # best debit and best credit spread for this direction
            best = sorted([t for t in sp_tests if t["credit"] == credit], key=lambda t: -t["score"])[:1]
            out["spreads"].extend(best)
        for fut in [f for f in budget.fits if f["kind"] == "FUT"]:
            out["futures"].append(futures_tests(fut, candles, hold, direction))
        if direction == 1:  # cash stocks: long only (no overnight shorting in delivery)
            for eq in [f for f in budget.fits if f["kind"] == "EQ"]:
                t = futures_tests(eq, candles, hold, 1)
                t.update({"test_id": f"stock.{eq['instrument_key']}", "kind": "EQ"})
                out["futures"].append(t)
    if emit:
        emit({"type": "option_tests", "symbol": report["symbol"], "data": out})
    return out


def candidate_score(report: dict, options: dict) -> float:
    best = [b for b in (report["best_long"], report["best_short"]) if b]
    if not best or not (options["contracts"] or options["futures"] or options.get("spreads")):
        return -99.0
    top = max(best, key=lambda b: (GRADE_POINTS[b["grade"]], b["oos_avg_r"]))
    if top["verdict"] not in ("working", "weak"):
        return -99.0
    score = GRADE_POINTS[top["grade"]] + float(np.clip(top["oos_avg_r"] * 2, -2, 2))
    if top.get("watch"):
        score -= 2.0  # conditional idea: always ranks below a setup that fired today
    agree = sum(1 for sid in report["active"] if sid.endswith(top["direction"]))
    score += 0.3 * (agree - 1)
    sim = report["similar_days"]
    if sim.get("k"):
        up = sim["pct_up"] >= 55
        score += 0.5 if (up and top["direction"] == "long") or (not up and top["direction"] == "short") else -0.3
    oi = next((o for o in options.get("oi") or [] if o.get("pcr") is not None), None)
    if oi:  # open-interest positioning agreeing (or not) with the trade direction
        lean = oi["bias_score"] if top["direction"] == "long" else -oi["bias_score"]
        score += 0.2 * lean
    return round(score, 3)


def flatten(candidate: dict) -> dict[str, float]:
    """test_id.metric -> numeric value, for checking the numbers agents cite."""
    flat: dict[str, float] = {}

    def put(test_id: str, d: dict):
        for k, v in d.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v is None:
                continue
            flat[f"{test_id}.{k}"] = float(v)

    rep = candidate["report"]
    for srow in rep["setups"]:
        put(srow["test_id"], srow)
    for c in rep["context"].values():
        put(c["test_id"], c)
    put("similar_days", rep["similar_days"])
    for im in candidate["options"]["implied_moves"]:
        put(im["test_id"], im)
    opts = candidate["options"]
    for t in opts["contracts"] + opts["futures"] + opts.get("spreads", []) + opts.get("oi", []):
        put(t["test_id"], t)
    return flat
