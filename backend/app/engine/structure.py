"""Chart reading for the autopilot: support and resistance, fair value gaps (FVG) and volume.

Works on 15-minute candles of the underlying (the stock or index, not the option), plus daily candles for the
bigger levels and, when available, the option chain's OI walls. Nothing looks ahead: only completed bars are
used, a swing point counts once the bars that confirm it have closed, and an FVG counts once its third candle
has closed.

read_chart() builds the picture. decide() says whether NOW is a good moment to enter in one direction:

* ENTER, breakout: the last bar closed beyond the nearest level on strong volume (1.5x the average bar or
  more; with no volume data, a decisive close well past the level instead).
* ENTER, pullback: price dipped into support or an open FVG on the trade's side and the bar closed back out
  of the zone in the trade's direction, so buyers (or sellers, for a put) defended it. Never against the trend.
* WAIT: a level or an opposite FVG sits between price and the level the target needs (it has to break first);
  heavy volume against the trade on the last bar; price stretched far from VWAP; or nothing has set up yet.
  The reason says what it is waiting for.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from ..market.base import IST
from . import indicators as ind
from .patterns import _pivots

BAR_MINUTES = 15
INTRA_PIVOT = 3      # 15-minute bars each side that confirm an intraday swing
DAILY_PIVOT = 3      # daily bars each side that confirm a daily swing
STRONG_RVOL = 1.5    # a breakout needs this much volume vs the average bar
HEAVY_RVOL = 2.0     # a bar this heavy against the trade means wait
MIN_GAP_ATR = 0.15   # FVGs smaller than this share of a 15-minute ATR are noise
BLOCK_SHARE = 0.6    # a level closer than this share of the way to the target blocks it
STRETCH_ATR = 2.5    # this many 15-minute ATRs from VWAP is too stretched to chase


def _r(x, nd: int = 2):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), nd)


def _prep(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    ts = pd.to_datetime(out["ts"])
    ts = ts.dt.tz_localize(IST) if ts.dt.tz is None else ts.dt.tz_convert(IST)
    out["ts"] = ts
    for c in ("open", "high", "low", "close"):
        out[c] = out[c].astype(float)
    out["volume"] = out["volume"].astype(float) if "volume" in out else 0.0
    out["day"] = out["ts"].dt.date
    return out.sort_values("ts").reset_index(drop=True)


def completed_bars(intra: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Only bars that have finished: a 15-minute bar stamped 10:00 closes at 10:15."""
    df = _prep(intra)
    return df[df["ts"] + timedelta(minutes=BAR_MINUTES) <= now.astimezone(IST)].reset_index(drop=True)


def _label_time(ts) -> str:
    return pd.Timestamp(ts).strftime("%d %b %H:%M")


# ------------------------------------------------------------------ levels
def _levels(daily: pd.DataFrame, intra: pd.DataFrame, price: float, atr_d: float, extra) -> list[dict]:
    raw: list[tuple[float, str]] = []
    d = daily.tail(150).reset_index(drop=True)
    if len(d) > 2 * DAILY_PIVOT + 1:
        hs, ls = _pivots(d["high"].to_numpy(float), d["low"].to_numpy(float), DAILY_PIVOT)
        dates = pd.to_datetime(d["ts"])
        raw += [(float(d["high"].iloc[i]), f"daily swing high {dates.iloc[i]:%d %b}") for i in hs]
        raw += [(float(d["low"].iloc[i]), f"daily swing low {dates.iloc[i]:%d %b}") for i in ls]
    days = sorted(intra["day"].unique())
    today = intra[intra["day"] == days[-1]]
    if len(days) > 1:
        prev = intra[intra["day"] == days[-2]]
        raw += [(float(prev["high"].max()), "previous day high"), (float(prev["low"].min()), "previous day low"),
                (float(prev["close"].iloc[-1]), "previous close")]
    raw.append((float(today["open"].iloc[0]), "today's open"))
    before = today.iloc[:-1]  # the last bar can't be its own level
    if len(before) >= 2:
        raw += [(float(before["high"].max()), "today's high so far"), (float(before["low"].min()), "today's low so far")]
    recent = intra[intra["day"].isin(days[-5:])].reset_index(drop=True)
    if len(recent) > 2 * INTRA_PIVOT + 1:
        hs, ls = _pivots(recent["high"].to_numpy(float), recent["low"].to_numpy(float), INTRA_PIVOT)
        raw += [(float(recent["high"].iloc[i]), f"15-min swing high {_label_time(recent['ts'].iloc[i])}") for i in hs]
        raw += [(float(recent["low"].iloc[i]), f"15-min swing low {_label_time(recent['ts'].iloc[i])}") for i in ls]
    raw += [(float(p), src) for p, src in extra if p]
    raw = [(p, s) for p, s in raw if abs(p - price) <= 4 * atr_d]
    if not raw:
        return []
    tol = max(0.2 * atr_d, price * 0.0015)
    raw.sort()
    groups: list[list[tuple[float, str]]] = [[raw[0]]]
    for p, s in raw[1:]:
        if p - groups[-1][-1][0] <= tol:
            groups[-1].append((p, s))
        else:
            groups.append([(p, s)])
    out = []
    for g in groups:
        lvl = float(np.median([p for p, _ in g]))
        sources = list(dict.fromkeys(s for _, s in g))
        out.append({"price": _r(lvl), "side": "resistance" if lvl > price else "support", "sources": sources[:4],
                    "strength": len(sources), "dist_pct": _r((lvl / price - 1) * 100)})
    return out


# ------------------------------------------------------------------ fair value gaps
def _gaps(intra: pd.DataFrame, atr_i: float, vol_avg: float | None, lookback: int = 75) -> list[dict]:
    b = intra.tail(lookback + 2).reset_index(drop=True)
    h, l, v = b["high"].to_numpy(float), b["low"].to_numpy(float), b["volume"].to_numpy(float)
    day = b["day"].to_numpy()
    out = []
    for i in range(2, len(b)):
        if day[i] != day[i - 2]:
            continue  # the overnight gap is not an FVG (previous close and today's open already mark it)
        if l[i] > h[i - 2] and l[i] - h[i - 2] >= MIN_GAP_ATR * atr_i:
            side, lo, hi = "bull", h[i - 2], l[i]
        elif h[i] < l[i - 2] and l[i - 2] - h[i] >= MIN_GAP_ATR * atr_i:
            side, lo, hi = "bear", h[i], l[i - 2]
        else:
            continue
        after = b.iloc[i + 1:]
        if side == "bull":
            deepest = float(after["low"].min()) if len(after) else np.inf
            if deepest <= lo:
                continue  # filled: no longer a gap
            filled = float(np.clip((hi - deepest) / (hi - lo), 0, 1)) if deepest < hi else 0.0
        else:
            highest = float(after["high"].max()) if len(after) else -np.inf
            if highest >= hi:
                continue
            filled = float(np.clip((highest - lo) / (hi - lo), 0, 1)) if highest > lo else 0.0
        rvol = float(v[i - 1] / vol_avg) if vol_avg and v[i - 1] > 0 else None
        out.append({"side": side, "low": _r(lo), "high": _r(hi), "formed": _label_time(b["ts"].iloc[i - 1]),
                    "filled_pct": round(filled * 100), "rvol": _r(rvol, 1)})
    return out


# ------------------------------------------------------------------ the picture
def read_chart(daily: pd.DataFrame, intra: pd.DataFrame, now: datetime, volume: pd.Series | None = None,
               volume_source: str = "own", extra_levels=()) -> dict:
    """Support/resistance, open FVGs, volume and trend from the completed 15-minute bars."""
    bars = completed_bars(intra, now) if intra is not None and len(intra) else pd.DataFrame()
    if len(bars) < 12 or daily is None or len(daily) < 20:
        return {"ok": False, "note": "Not enough chart data yet (needs a few completed 15-minute bars)."}
    if volume is not None:  # e.g. an index's volume taken from its futures, matched by bar time
        bars["volume"] = bars["ts"].map(volume).fillna(0.0).astype(float)
    daily = daily.copy()
    for c in ("open", "high", "low", "close"):
        daily[c] = daily[c].astype(float)
    last, prev = bars.iloc[-1], bars.iloc[-2]
    price = float(last["close"])
    atr_d = float(ind.atr(daily["high"], daily["low"], daily["close"], 14).iloc[-1])
    atr_i = float(ind.atr(bars["high"], bars["low"], bars["close"], 14).iloc[-1])
    if not atr_d or np.isnan(atr_d):
        atr_d = price * 0.015
    if not atr_i or np.isnan(atr_i):
        atr_i = atr_d / 5

    vol = bars["volume"]
    vol_info = None
    if vol.sum() > 0:
        hist = vol.iloc[-21:-1]
        hist = hist[hist > 0]
        avg = float(hist.mean()) if len(hist) else None
        last10 = bars.tail(10)
        up = last10["close"] >= last10["open"]
        buy, sell = float(last10.loc[up, "volume"].sum()), float(last10.loc[~up, "volume"].sum())
        vol_info = {"avg": _r(avg, 0), "last": _r(float(last["volume"]), 0),
                    "rvol": _r(float(last["volume"]) / avg, 2) if avg else None,
                    "buy_share": _r(buy / (buy + sell) * 100, 0) if buy + sell > 0 else None, "source": volume_source}
    today = bars[bars["day"] == bars["day"].iloc[-1]]
    tp = (today["high"] + today["low"] + today["close"]) / 3
    tv = today["volume"]
    vwap = float((tp * tv).sum() / tv.sum()) if tv.sum() > 0 else float(tp.mean())
    ema9, ema21 = float(ind.ema(bars["close"], 9).iloc[-1]), float(ind.ema(bars["close"], 21).iloc[-1])
    trend = "up" if price > vwap and ema9 > ema21 else "down" if price < vwap and ema9 < ema21 else "sideways"

    levels = _levels(daily, bars, price, atr_d, extra_levels)
    gaps = _gaps(bars, atr_i, (vol_info or {}).get("avg"))
    sup = sorted([x for x in levels if x["side"] == "support"], key=lambda x: -x["price"])[:4]
    res = sorted([x for x in levels if x["side"] == "resistance"], key=lambda x: x["price"])[:4]
    return {
        "ok": True, "bar": _label_time(last["ts"]), "bar_ts": last["ts"].isoformat(), "price": _r(price),
        "prev_close": _r(float(prev["close"])), "atr_daily": _r(atr_d), "atr_15m": _r(atr_i),
        "trend": trend, "vwap": _r(vwap), "ema9": _r(ema9), "ema21": _r(ema21),
        "last_bar": {"o": _r(float(last["open"])), "h": _r(float(last["high"])), "l": _r(float(last["low"])), "c": _r(price),
                     "rvol": (vol_info or {}).get("rvol")},
        "supports": sup, "resistances": res, "levels": levels,
        "gaps": sorted(gaps, key=lambda g: abs((g["low"] + g["high"]) / 2 - price))[:6],
        "volume": vol_info,
    }


# ------------------------------------------------------------------ the decision
def _lvl(x: dict) -> str:
    return f"{x['price']:g} ({', '.join(x['sources'][:2])})"


def decide(ch: dict, direction: int, target_level: float | None = None) -> dict:
    """ENTER or WAIT for a trade in `direction` (+1 = up: calls and stocks, -1 = down: puts), with reasons."""
    if not ch.get("ok"):
        return {"action": "WAIT", "setup": None, "reasons": [ch.get("note") or "No chart data."],
                "waiting_for": "enough chart data", "invalidation": None}
    d = 1 if direction >= 0 else -1
    lb, px, prev_c = ch["last_bar"], ch["price"], ch["prev_close"]
    atr = ch["atr_15m"] or ch["atr_daily"] / 5
    tol = 0.1 * atr
    vol = ch.get("volume") or {}
    rvol = vol.get("rvol")
    has_vol = rvol is not None
    up_word, side_word = ("buyers", "above") if d > 0 else ("sellers", "below")
    against = (ch["trend"] == "down" and d > 0) or (ch["trend"] == "up" and d < 0)
    rng = max(lb["h"] - lb["l"], 1e-9)
    bar_dir = 1 if lb["c"] > lb["o"] else -1 if lb["c"] < lb["o"] else 0
    context = [f"Trend {ch['trend']}: price {px:g} vs VWAP {ch['vwap']:g}, 9-bar average "
               f"{'above' if ch['ema9'] > ch['ema21'] else 'below'} the 21-bar."]
    if vol.get("buy_share") is not None:
        context.append(f"Buyers took {vol['buy_share']:.0f}% of the volume in the last 10 bars"
                       + (" (from futures: the index has no volume)" if vol.get("source") == "futures" else "") + ".")
    elif not has_vol:
        context.append("No volume data for this chart: breakouts need a decisive close instead.")

    def wait(reason: str, waiting_for: str | None = None) -> dict:
        return {"action": "WAIT", "setup": None, "reasons": [reason] + context, "waiting_for": waiting_for, "invalidation": None}

    # 1. heavy volume against the trade on the last bar
    if has_vol and bar_dir == -d and rvol >= HEAVY_RVOL:
        return wait(f"The last 15-min bar {'fell' if d > 0 else 'rose'} on {rvol:.1f}x normal volume: "
                    f"{'sellers' if d > 0 else 'buyers'} are in control right now.", "that pressure to fade")

    levels = ch.get("levels") or []
    gaps = ch.get("gaps") or []
    setup, why, invalidation = None, [], None

    # 2. breakout: closed beyond a level the previous bar was on the other side of
    broken = [x for x in levels if (d > 0 and prev_c <= x["price"] < px - tol) or (d < 0 and prev_c >= x["price"] > px + tol)]
    if broken:
        lv = max(broken, key=lambda x: x["price"]) if d > 0 else min(broken, key=lambda x: x["price"])
        decisive = (px - lv["price"]) * d >= 0.25 * atr and abs(lb["c"] - lb["o"]) >= 0.5 * rng
        strong = rvol >= STRONG_RVOL if has_vol else decisive
        if not strong:
            return wait(f"Crossed {'resistance' if d > 0 else 'support'} {_lvl(lv)} but "
                        + (f"on thin volume ({rvol:.1f}x)." if has_vol else "without a decisive close."),
                        f"a close {side_word} {lv['price']:g} on {STRONG_RVOL}x volume")
        setup, invalidation = "breakout", _r(lv["price"] - d * tol)
        why.append(f"Breakout: closed {side_word} {'resistance' if d > 0 else 'support'} {_lvl(lv)}"
                   + (f" on {rvol:.1f}x normal volume." if has_vol else " with a decisive close."))

    # 3. pullback into a defended zone: support/resistance band or an open FVG on the trade's side
    if setup is None:
        zones = []
        for x in levels:
            if (d > 0 and x["price"] < px) or (d < 0 and x["price"] > px):
                zones.append((x["price"] - tol, x["price"] + tol, f"{'support' if d > 0 else 'resistance'} {_lvl(x)}", x["strength"]))
        for g in gaps:
            if (d > 0 and g["side"] == "bull" and g["high"] < px + tol) or (d < 0 and g["side"] == "bear" and g["low"] > px - tol):
                zones.append((g["low"], g["high"], f"{'bullish' if d > 0 else 'bearish'} FVG {g['low']:g}-{g['high']:g} "
                              f"(formed {g['formed']}" + (f" on {g['rvol']:.1f}x volume" if g.get("rvol") else "") + ")", 2))
        held = []
        for lo, hi, name, strength in zones:
            came_from = min(lb["o"], prev_c) > hi if d > 0 else max(lb["o"], prev_c) < lo  # a real dip, not a bar sitting on it
            touched = came_from and (lb["l"] <= hi - tol if d > 0 else lb["h"] >= lo + tol)
            closed_out = lb["c"] > hi if d > 0 else lb["c"] < lo
            rejected = (lb["c"] - lb["l"]) >= 0.5 * rng if d > 0 else (lb["h"] - lb["c"]) >= 0.5 * rng
            if touched and closed_out and rejected:
                held.append((strength, lo, hi, name))
        if held:
            strength, lo, hi, name = max(held, key=lambda z: (z[0], -abs((z[1] + z[2]) / 2 - px)))
            if against:
                return wait(f"Bounced from {name}, but the trend is {ch['trend']}: only a breakout counts against the trend.",
                            f"a close {side_word} the nearest {'resistance' if d > 0 else 'support'} on volume")
            if has_vol and rvol < 0.8:
                return wait(f"Bounced from {name} on thin volume ({rvol:.1f}x): {up_word} have not shown up yet.",
                            f"a bounce from {name.split(' (')[0]} on normal volume")
            setup, invalidation = "pullback", _r(lo - tol if d > 0 else hi + tol)
            why.append(f"Pullback: dipped into {name} and closed back {side_word} it: {up_word} defended it"
                       + (f" on {rvol:.1f}x volume." if has_vol else "."))

    # 4. room to the target: a level or an opposite FVG between price and the target's level blocks it
    if setup and target_level:
        dist = abs(target_level - px)
        blockers = [(x["price"], f"{'resistance' if d > 0 else 'support'} {_lvl(x)}", x["strength"]) for x in levels
                    if (d > 0 and px + tol < x["price"] < target_level) or (d < 0 and target_level < x["price"] < px - tol)]
        blockers += [((g["low"] if d > 0 else g["high"]), f"unfilled {'bearish' if d > 0 else 'bullish'} FVG {g['low']:g}-{g['high']:g}", 2)
                     for g in gaps if (d > 0 and g["side"] == "bear" and px + tol < g["low"] < target_level)
                     or (d < 0 and g["side"] == "bull" and target_level < g["high"] < px - tol)]
        blockers = [b for b in blockers if b[2] >= 2 or abs(b[0] - px) < BLOCK_SHARE * dist]
        if blockers:
            b = min(blockers, key=lambda b: abs(b[0] - px))
            return wait(f"{b[1][0].upper()}{b[1][1:]} sits before the level your target needs ({target_level:g}).",
                        f"a close {side_word} {b[0]:g} on volume")

    # 5. stretched far from VWAP: chasing is how good setups turn into bad fills
    if setup == "breakout" and (px - ch["vwap"]) * d > STRETCH_ATR * atr:
        return wait(f"Price is {(px - ch['vwap']) * d / atr:.1f} 15-min ranges {side_word} VWAP: too stretched to chase.",
                    "a pause or a dip back toward VWAP")

    if setup:
        return {"action": "ENTER", "setup": setup, "reasons": why + context, "waiting_for": None, "invalidation": invalidation}

    # 6. nothing has set up: say what would make it a trade
    near_zone = next(iter(sorted([x for x in levels if (x["price"] - px) * d < 0], key=lambda x: abs(x["price"] - px))), None)
    near_wall = next(iter(sorted([x for x in levels if (x["price"] - px) * d > 0], key=lambda x: abs(x["price"] - px))), None)
    gap = next((g for g in gaps if (g["side"] == "bull") == (d > 0) and ((g["high"] < px) if d > 0 else (g["low"] > px))), None)
    parts = []
    if gap:
        parts.append(f"{'a dip' if d > 0 else 'a rise'} into the {'bullish' if d > 0 else 'bearish'} FVG {gap['low']:g}-{gap['high']:g} "
                     f"that {'holds' if d > 0 else 'turns it back down'}")
    elif near_zone:
        parts.append(f"{'a dip to support' if d > 0 else 'a rise to resistance'} {near_zone['price']:g} that "
                     f"{'holds' if d > 0 else 'turns it back down'}")
    if near_wall:
        parts.append(f"a close {side_word} {near_wall['price']:g} on strong volume")
    return wait("No entry signal on the last bar.", " or ".join(parts) or "a clear setup")
