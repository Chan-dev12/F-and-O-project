"""Calls for your capital: every contract that fits your budget, ranked by the chance of hitting your target.

No strategy test and no debate is needed for a contract to be listed (that is what the Bench is for). For each
symbol it runs the budget filter (capital, max loss, lot size), works out the chance of reaching the target
before the stop over your hold (engine.target_odds), and takes the broker's charges off the expected result.

* Recommended: average result after charges is positive AND the chance of the target is at least MIN_CHANCE.
* Fits but not worth it: fits the budget, but charges or poor odds make it a losing bet on average. Shown so
  you can see why, never offered as a call.

The list is kept on the server for a while so "Real trade" can place exactly the contract you clicked, with
the stop and target computed here, not values sent back by the browser.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from .config import Settings
from .engine.budget import FilterInputs, run_budget_filter
from .engine.oi import analyze_oi
from .engine.target_odds import target_odds
from .market.base import add_trading_days

log = logging.getLogger(__name__)

MIN_CHANCE = 0.25        # a call needs at least this chance of reaching the target first
MAX_PICKS = 12
PER_SYMBOL = 2
CHARGE_CHECKS = 40       # broker charge estimates are API calls: only for the best this many contracts
PICKS_TTL = 30 * 60      # a listed call can be traded for 30 minutes, then refresh the list
STRATEGY = {"CE": "BUY_CE", "PE": "BUY_PE", "EQ": "BUY_STOCK"}

_CACHE: dict[str, dict] = {}  # user id -> {"at", "items": {pick id: pick}, "inputs"}


def _symbols(inp: dict, s: Settings) -> list[str]:
    mine = [x.strip().upper() for x in inp.get("universe") or [] if str(x).strip()]
    idx = ["NIFTY", "BANKNIFTY"] if inp.get("allow_index_options") else []
    return list(dict.fromkeys(idx + (mine or s.universe_list)))[:25]


def worst_case_lots(kind: str, entry: float, lot_size: int, lots: int, capital: float, s: Settings) -> int:
    """Bought options can go to zero: keep the premium paid within the worst-case limit the risk gate applies."""
    if kind not in ("CE", "PE"):
        return lots
    cap = capital * s.max_worst_case_pct / 100
    return min(lots, int(cap // (entry * lot_size)) if entry * lot_size > 0 else 0)


def _why_not(p_target: float, ev: float, charges: float, gross: float) -> str:
    eaten = gross > 0 and ev <= 0
    if p_target < MIN_CHANCE:
        odds = "Less than 1%" if p_target < 0.01 else f"Only {round(p_target * 100)}%"
        return (f"{odds} chance of reaching the target before the stop in your hold"
                + (f", and charges of about ₹{charges:,.0f} eat the expected profit." if eaten else "."))
    if eaten:
        return f"Charges of about ₹{charges:,.0f} eat the expected profit of ₹{gross:,.0f}."
    return "On average this loses money over your hold."


def find_picks(md, s: Settings, inp: dict, today: date) -> dict:
    fi = FilterInputs(capital=float(inp["capital"]), risk_pct=float(inp["risk_pct"]),
                      tolerance_pct=float(inp.get("tolerance_pct") or 0), hold_days=int(inp["hold_days"]),
                      allow_index_options=bool(inp.get("allow_index_options")),
                      allow_stock_options=bool(inp.get("allow_stock_options")),
                      allow_futures=False, allow_stocks=bool(inp.get("allow_stocks")), allow_spreads=False,
                      target_r=float(inp.get("target_r") or s.target_r))
    symbols = _symbols(inp, s)
    contracts = md.contracts(symbols)
    keys = {}
    for sym in symbols:
        cons = contracts.get(sym) or []
        if cons:
            keys[sym] = next((c.underlying_key for c in cons if c.instrument_type != "EQ"), cons[0].underlying_key)
    try:  # one call for every spot price; the option chains reuse it
        md.ltp(list(keys.values()))
    except Exception as exc:
        log.info("picks: spot prefetch failed: %s", exc)

    def load(sym: str):
        candles = md.daily_candles(keys[sym], s.history_years, symbol=sym)
        if len(candles) < 60:
            raise ValueError(f"only {len(candles)} daily candles")
        br = run_budget_filter(md, sym, contracts[sym], fi, s, today, candles)
        fits = [f for f in br.fits if f.get("kind") in STRATEGY]
        walls = {}
        for chain in br.chains.values():  # OI walls of the nearest expiry: support and resistance from option writers
            try:
                oi = analyze_oi(chain)
                walls = {"call_wall": oi.get("call_wall"), "put_wall": oi.get("put_wall")}
            except Exception:
                pass
            break
        for f in fits:
            f["_walls"], f["_spot"] = walls, br.spot
        return br, fits, target_odds(fits, candles, br.spot, fi.hold_days, today, s.risk_free_rate)

    rows, closest, examined, fitting, skipped = [], [], 0, 0, []
    budget_rejects: Counter = Counter()  # why contracts didn't fit the capital and max loss at all
    with ThreadPoolExecutor(max_workers=max(1, min(s.prepare_workers, len(keys) or 1))) as pool:
        futs = {sym: pool.submit(load, sym) for sym in symbols if sym in keys}
        for sym, fut in futs.items():
            try:
                br, fits, odds = fut.result()
            except Exception as exc:
                skipped.append(sym)
                log.info("picks: %s skipped: %s", sym, exc)
                continue
            examined += br.examined
            fitting += len(fits)
            budget_rejects.update(br.rejects)
            if br.closest:
                closest.append(br.closest)
            for f in fits:
                o = odds.get(f["instrument_key"])
                if o:
                    rows.append((sym, f, o))
    skipped += [sym for sym in symbols if sym not in keys]

    rows.sort(key=lambda r: (-r[2]["p_target"], -r[2]["exp_pnl_lot"]))
    exit_by = add_trading_days(today, fi.hold_days)
    good, poor, per = [], [], {}
    blocked: Counter = Counter()  # why fitting contracts were not recommended
    if len(rows) > CHARGE_CHECKS:
        blocked["lower chance (not checked)"] = len(rows) - CHARGE_CHECKS
    cache: dict[tuple, float] = {}

    def charge(key: str, qty: int, px: float, side: str) -> float:
        k = (key, qty, round(px, 1), side)
        if k not in cache:
            try:
                cache[k] = float(md.charges(key, qty, px, side)[0])
            except Exception:
                cache[k] = s.charges_fixed_per_order + px * qty * s.charges_pct_turnover / 100
        return cache[k]

    for n, (sym, f, o) in enumerate(rows):
        if n >= CHARGE_CHECKS:
            break
        lots, lot = max(int(f.get("lots") or 1), 1), int(f.get("lot_size") or 1)
        entry, stop, target = float(f["entry_price"]), float(f["stop"]), float(f["target"])
        lots = worst_case_lots(f["kind"], entry, lot, lots, fi.capital, s)
        if lots < 1:
            blocked["worst case over the limit"] += 1
            if len(poor) < 8:
                poor.append({"id": secrets.token_urlsafe(8), "symbol": sym, "instrument_key": f["instrument_key"],
                             "label": f.get("label") or f["trading_symbol"], "kind": f["kind"], "cost": round(entry * lot, 0),
                             "p_target": o["p_target"], "charges": 0, "expected": 0,
                             "why_not": f"One lot costs Rs {entry * lot:,.0f}: if it went to zero that is more than the "
                                        f"{s.max_worst_case_pct:g}% of capital the risk rules allow."})
            continue
        qty = lots * lot
        charges = charge(f["instrument_key"], qty, entry, "BUY") + charge(f["instrument_key"], qty, (entry + target) / 2, "SELL")
        gross = float(o["exp_pnl_lot"]) * lots
        ev = gross - charges
        pick = {
            "id": secrets.token_urlsafe(8), "symbol": sym, "instrument_key": f["instrument_key"],
            "underlying_key": f.get("underlying_key") or keys.get(sym, ""), "spot": f.get("_spot"),
            "call_wall": (f.get("_walls") or {}).get("call_wall"), "put_wall": (f.get("_walls") or {}).get("put_wall"),
            "label": f.get("label") or f["trading_symbol"], "trading_symbol": f["trading_symbol"], "kind": f["kind"],
            "strategy": STRATEGY[f["kind"]], "strike": f.get("strike"), "expiry": str(f.get("expiry"))[:10] if f.get("expiry") else None,
            "dte": f.get("dte"), "entry": round(entry, 2), "stop": round(stop, 2), "target": round(target, 2),
            "lots": lots, "lot_size": lot, "qty": qty, "cost": round(entry * qty, 0),
            "capital_used": f.get("capital_used") or round(entry * qty, 0),
            "max_loss": round(abs(entry - stop) * qty, 0), "reward": round(abs(target - entry) * qty, 0),
            "charges": round(charges, 0), "expected": round(ev, 0),
            "p_target": o["p_target"], "p_stop": o["p_stop"], "p_time": o["p_time"],
            "move_to_target_pct": o["move_to_target_pct"], "move_to_stop_pct": o.get("move_to_stop_pct"),
            "iv": f.get("iv"), "hold_days": fi.hold_days, "exit_by": exit_by.isoformat(),
        }
        if ev > 0 and o["p_target"] >= MIN_CHANCE:
            if per.get(sym, 0) < PER_SYMBOL and len(good) < MAX_PICKS:
                per[sym] = per.get(sym, 0) + 1
                good.append(pick)
            continue
        blocked["under the minimum chance" if o["p_target"] < MIN_CHANCE else
                "charges eat the profit" if gross > 0 else "loses money on average"] += 1
        if len(poor) < 8:
            poor.append({**pick, "why_not": _why_not(o["p_target"], ev, charges, gross)})

    near = min(closest, key=lambda m: m["risk_per_lot"]) if closest else None
    out = {"items": good, "not_worth": poor, "examined": examined, "fitting": fitting, "symbols": len(symbols),
           "blocked": dict(blocked.most_common()), "budget_rejects": dict(budget_rejects.most_common(5)),
           "skipped": skipped, "hold_days": fi.hold_days, "target_r": fi.target_r, "min_chance": MIN_CHANCE,
           "closest": None}
    if not good and near:
        cap = fi.capital
        out["closest"] = {**near, "need_capital": round(near["cost_per_lot"]),
                          "need_risk_pct": round(near["risk_per_lot"] / cap * 100 + 0.05, 1) if cap else None}
    return out


def remember(user_id: str, inp: dict, result: dict) -> None:
    now = time.monotonic()
    for k in [k for k, v in _CACHE.items() if now - v["at"] > PICKS_TTL]:
        _CACHE.pop(k, None)
    _CACHE[user_id] = {"at": now, "inputs": inp, "items": {p["id"]: p for p in result["items"]}}


def recall(user_id: str, pick_id: str) -> tuple[dict, dict] | None:
    """(pick, budget inputs) for a call listed in the last 30 minutes, else None."""
    c = _CACHE.get(user_id)
    if not c or time.monotonic() - c["at"] > PICKS_TTL or pick_id not in c["items"]:
        return None
    return c["items"][pick_id], c["inputs"]
