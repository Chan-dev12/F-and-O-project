"""Readable contract names, the way broker apps show them: "NIFTY 29 Dec 26500 Call".

Broker trading symbols such as ITC26JAN27300CE are kept for orders; these labels are only for people (and for
the agents, so their arguments name the contract the way you would)."""

from __future__ import annotations

from datetime import date

_SIDE = {"CE": "Call", "PE": "Put"}


def _strike(x) -> str:
    return f"{float(x):g}"


def _day(expiry) -> str:
    if not expiry:
        return ""
    d = expiry if isinstance(expiry, date) else date.fromisoformat(str(expiry)[:10])
    return f"{d:%d %b}"


def option_label(symbol: str, expiry, strike, kind: str) -> str:
    """ITC 26 Jan 300 Call"""
    return f"{symbol} {_day(expiry)} {_strike(strike)} {_SIDE.get(kind, kind)}"


def contract_label(symbol: str, f: dict) -> str:
    """Readable name for one fitting contract (an option, future, cash stock or spread)."""
    kind = f.get("kind")
    if kind in _SIDE and f.get("strike") is not None:
        return option_label(symbol, f.get("expiry"), f["strike"], kind)
    if kind == "FUT":
        return f"{symbol} {_day(f.get('expiry'))} Fut"
    if kind == "EQ":
        return f"{symbol} (cash)"
    if kind == "SPREAD" and f.get("buy_strike") is not None and f.get("sell_strike") is not None:
        lo, hi = sorted([f["buy_strike"], f["sell_strike"]])
        name = str(f.get("strategy") or "").replace("_", " ").capitalize() or f"{_SIDE.get(f.get('option_type'), '')} spread"
        return f"{symbol} {_day(f.get('expiry'))} {_strike(lo)}/{_strike(hi)} {name}"
    return str(f.get("trading_symbol") or symbol)


def add_labels(symbol: str, fits: list[dict]) -> None:
    """Give every fit (and each spread leg) a readable `label`, in place."""
    for f in fits:
        f["label"] = contract_label(symbol, f)
        for leg in f.get("legs") or []:
            leg["label"] = option_label(symbol, f.get("expiry"), leg["strike"], leg["option_type"])
