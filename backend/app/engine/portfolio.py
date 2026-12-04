"""Portfolio Greeks: how your whole book behaves if the market moves, time passes or volatility changes.

delta (Rs) : rupee exposure to the underlying (delta x quantity x spot); delta_1pct_rs = gain for a 1% rise
gamma      : how fast delta changes
theta (Rs) : what the book earns (+) or loses (-) per calendar day from time decay alone
vega (Rs)  : gain or loss per 1 point rise in implied volatility

Greeks are computed with Black-Scholes from each option's own price (implied volatility).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, datetime

from ..config import Settings
from ..market.base import MarketData
from ..market.broker import BrokerPosition, split_spread_key, strategy_sign
from .pricing import bs_greeks, implied_vol

log = logging.getLogger(__name__)


def _parse_expiry(x) -> date | None:
    if isinstance(x, date):
        return x
    for fmt in ("%d%b%Y", "%Y-%m-%d", "%d-%b-%Y", "%d%b%y"):
        try:
            return datetime.strptime(str(x).upper() if "%b" in fmt else str(x), fmt).date()
        except (TypeError, ValueError):
            continue
    return None


def legs_from_broker(positions: list[BrokerPosition]) -> list[dict]:
    out = []
    for p in positions:
        if not p.net_qty:
            continue
        it = (p.instrument_type or "").upper()
        kind = (p.option_type or "").upper() if it.startswith("OPT") else "FUT" if it.startswith("FUT") else "EQ"
        out.append({"underlying": (p.underlying or p.tradingsymbol).upper(), "instrument_key": p.instrument_key,
                    "name": p.tradingsymbol, "kind": kind, "strike": p.strike, "expiry": _parse_expiry(p.expiry),
                    "qty": p.net_qty, "ltp": p.ltp, "source": "broker"})
    return out


def legs_from_journal(trades: list, decisions: dict, md: MarketData) -> list[dict]:
    """Open journal trades -> option/future legs (contract details looked up from the instrument list)."""
    out = []
    by_sym: dict[str, dict] = {}
    for t in trades:
        if not t.instrument_key:
            continue
        sym = t.underlying.upper()
        if sym not in by_sym:
            try:
                by_sym[sym] = {c.instrument_key: c for c in md.contracts([sym]).get(sym, [])}
            except Exception as exc:
                log.info("contracts unavailable for %s: %s", sym, exc)
                by_sym[sym] = {}
        qty = t.lots * t.lot_size
        sp = split_spread_key(t.instrument_key)
        if sp:
            d = decisions.get(t.decision_id or "")
            for leg in ((d.thesis or {}).get("legs") if d else None) or []:
                c = by_sym[sym].get(leg["instrument_key"])
                out.append({"underlying": sym, "instrument_key": leg["instrument_key"], "name": leg["trading_symbol"],
                            "kind": leg["option_type"], "strike": leg["strike"], "expiry": c.expiry if c else None,
                            "qty": qty if leg["side"] == "BUY" else -qty, "ltp": None, "source": "journal",
                            "trade_id": t.id})
            continue
        c = by_sym[sym].get(t.instrument_key)
        kind = c.instrument_type if c else ("EQ" if t.strategy == "BUY_STOCK" else "FUT")
        out.append({"underlying": sym, "instrument_key": t.instrument_key, "name": t.contract, "kind": kind,
                    "strike": c.strike if c else None, "expiry": c.expiry if c else None,
                    "qty": strategy_sign(t.strategy) * qty if kind in ("FUT", "EQ") else qty, "ltp": None,
                    "source": "journal", "trade_id": t.id})
    return out


def compute_greeks(legs: list[dict], md: MarketData, live, s: Settings, today: date) -> dict:
    if not legs:
        return {"rows": [], "by_underlying": [], "totals": {"delta_rs": 0, "delta_1pct_rs": 0, "gamma": 0, "theta_rs": 0, "vega_rs": 0}}
    # spot of every underlying
    ukeys: dict[str, str] = {}
    for sym in {l["underlying"] for l in legs}:
        try:
            cons = md.contracts([sym]).get(sym, [])
            if cons:
                ukeys[sym] = cons[0].underlying_key
        except Exception:
            continue
    keys = list(ukeys.values()) + [l["instrument_key"] for l in legs if l.get("ltp") in (None, 0)]
    snap = live.snapshot(list(dict.fromkeys(keys))) if keys else {}
    spot = {sym: (snap.get(k) or {}).get("ltp") for sym, k in ukeys.items()}
    rows, agg = [], defaultdict(lambda: {"delta_rs": 0.0, "gamma": 0.0, "theta_rs": 0.0, "vega_rs": 0.0})
    for l in legs:
        ltp = l.get("ltp") or (snap.get(l["instrument_key"]) or {}).get("ltp")
        sp = spot.get(l["underlying"])
        qty = l["qty"]
        row = {**l, "ltp": ltp, "spot": sp, "iv": None, "delta": None, "delta_rs": None, "gamma": None,
               "theta_rs": None, "vega_rs": None}
        row["expiry"] = l["expiry"].isoformat() if l.get("expiry") else None
        if l["kind"] in ("FUT", "EQ"):
            if sp or ltp:
                row.update({"delta": 1.0, "delta_rs": qty * (sp or ltp), "gamma": 0.0, "theta_rs": 0.0, "vega_rs": 0.0})
        elif l["kind"] in ("CE", "PE") and sp and ltp and l.get("strike") and l.get("expiry"):
            t = max((l["expiry"] - today).days, 0.5) / 365
            sigma = implied_vol(float(ltp), sp, float(l["strike"]), t, s.risk_free_rate, l["kind"]) or 0.2
            g = bs_greeks(sp, float(l["strike"]), t, s.risk_free_rate, sigma, l["kind"])
            row.update({"iv": round(sigma * 100, 2), "delta": round(g["delta"], 3), "delta_rs": qty * g["delta"] * sp,
                        "gamma": qty * g["gamma"], "theta_rs": qty * g["theta"], "vega_rs": qty * g["vega"]})
        if row["delta_rs"] is not None:
            a = agg[l["underlying"]]
            for k in ("delta_rs", "gamma", "theta_rs", "vega_rs"):
                a[k] += row[k] or 0.0
        for k in ("delta_rs", "theta_rs", "vega_rs"):
            if row[k] is not None:
                row[k] = round(row[k], 0)
        if row["gamma"] is not None:
            row["gamma"] = round(row["gamma"], 4)
        rows.append(row)
    by_u = [{"underlying": u, **{k: round(v, 4 if k == "gamma" else 0) for k, v in a.items()},
             "delta_1pct_rs": round(a["delta_rs"] / 100, 0)} for u, a in sorted(agg.items())]
    tot = {k: round(sum(a[k] for a in agg.values()), 4 if k == "gamma" else 0) for k in ("delta_rs", "gamma", "theta_rs", "vega_rs")}
    tot["delta_1pct_rs"] = round(tot["delta_rs"] / 100, 0)
    return {"rows": rows, "by_underlying": by_u, "totals": tot}
