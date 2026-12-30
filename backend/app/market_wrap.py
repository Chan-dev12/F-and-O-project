"""Daily market wrap: what happened today, what moved the market up or down, and what tomorrow could look like.

Built after the close (15:40 IST on weekdays) and on request during the day ("so far"). Every number comes from
code: index moves and the intraday path, breadth and movers in the universe, Nifty's option OI (PCR, max pain,
call and put walls), support and resistance, the typical one-day range, and how Nifty behaved on the day after
past days like today. Gemini only turns those facts and today's news into plain words; it is told not to add
numbers, and without Gemini the same facts are written up by plain rules.

The wrap is kept per day (market_wraps), shown at the top of the News tab, and sent to Telegram.
"""

from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
from sqlalchemy import select

from .config import Settings
from .db import session_scope
from .engine import indicators as ind
from .engine.context import trend_regime
from .engine.oi import analyze_oi
from .engine.structure import _prep, read_chart
from .market.base import IST, now_ist
from .models import CalendarEvent, MarketWrap, User, utcnow

log = logging.getLogger(__name__)

WRAP_AT = (15, 40)  # IST: build the final wrap after the close
SECTORS = {
    "HDFCBANK": "Banks", "ICICIBANK": "Banks", "SBIN": "Banks", "AXISBANK": "Banks", "KOTAKBANK": "Banks",
    "INDUSINDBK": "Banks", "BANKBARODA": "Banks", "PNB": "Banks", "INFY": "IT", "TCS": "IT", "WIPRO": "IT",
    "HCLTECH": "IT", "TECHM": "IT", "LTIM": "IT", "RELIANCE": "Energy", "ONGC": "Energy", "BPCL": "Energy",
    "IOC": "Energy", "NTPC": "Power", "POWERGRID": "Power", "TATAPOWER": "Power", "LT": "Capital goods",
    "BHARTIARTL": "Telecom", "ITC": "FMCG", "HINDUNILVR": "FMCG", "NESTLEIND": "FMCG", "BRITANNIA": "FMCG",
    "MARUTI": "Auto", "TATAMOTORS": "Auto", "M&M": "Auto", "BAJAJ-AUTO": "Auto", "EICHERMOT": "Auto",
    "SUNPHARMA": "Pharma", "DRREDDY": "Pharma", "CIPLA": "Pharma", "TATASTEEL": "Metals", "JSWSTEEL": "Metals",
    "HINDALCO": "Metals", "BAJFINANCE": "Finance", "BAJAJFINSV": "Finance", "HDFCLIFE": "Finance", "SBILIFE": "Finance",
    "ASIANPAINT": "Consumer", "TITAN": "Consumer", "ULTRACEMCO": "Cement", "ADANIENT": "Conglomerate", "ADANIPORTS": "Infra",
}
INDEX_NAMES = {"NIFTY": "Nifty", "BANKNIFTY": "Bank Nifty", "FINNIFTY": "Fin Nifty", "MIDCPNIFTY": "Midcap Nifty"}
VIX_KEYS = {"angelone": "NSE|99926017", "upstox": "NSE_INDEX|India VIX"}


def _r(x, nd=2):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), nd)


# ------------------------------------------------------------------ facts, all computed in code
def session_facts(daily: pd.DataFrame, intra: pd.DataFrame, now: datetime) -> dict | None:
    """Today's (or the latest session's) move from 15-minute bars, against the previous daily close."""
    if intra is None or not len(intra) or daily is None or len(daily) < 2:
        return None
    bars = _prep(intra)
    bars = bars[bars["ts"] + timedelta(minutes=15) <= now.astimezone(IST)]
    if not len(bars):
        return None
    day = bars["day"].iloc[-1]
    t = bars[bars["day"] == day].reset_index(drop=True)
    d = daily.copy()
    d["day"] = pd.to_datetime(d["ts"]).dt.date
    prev = d[d["day"] < day]
    if not len(prev):
        return None
    pc = float(prev["close"].iloc[-1])
    o, h, l, c = float(t["open"].iloc[0]), float(t["high"].max()), float(t["low"].min()), float(t["close"].iloc[-1])
    first = t[t["ts"] < t["ts"].iloc[0] + timedelta(hours=1)]
    last_hr = t[t["ts"] >= t["ts"].iloc[-1] - timedelta(minutes=45)]
    tp = (t["high"] + t["low"] + t["close"]) / 3
    vwap = float((tp * t["volume"]).sum() / t["volume"].sum()) if t["volume"].sum() > 0 else float(tp.mean())
    return {
        "day": day.isoformat(), "bars": len(t), "prev_close": _r(pc), "open": _r(o), "high": _r(h), "low": _r(l), "close": _r(c),
        "change": _r(c - pc), "change_pct": _r((c / pc - 1) * 100), "gap_pct": _r((o / pc - 1) * 100),
        "first_hour_pct": _r((float(first["close"].iloc[-1]) / o - 1) * 100) if len(first) else None,
        "last_hour_pct": _r((c / float(last_hr["open"].iloc[0]) - 1) * 100) if len(last_hr) else None,
        "range_pct": _r((h / l - 1) * 100), "close_in_range": _r((c - l) / (h - l), 2) if h > l else 0.5,
        "high_at": t.loc[t["high"].idxmax(), "ts"].strftime("%H:%M"), "low_at": t.loc[t["low"].idxmin(), "ts"].strftime("%H:%M"),
        "vwap": _r(vwap), "close_vs_vwap_pct": _r((c / vwap - 1) * 100),
    }


def next_day_odds(daily: pd.DataFrame, change_pct: float, close_in_range: float) -> dict:
    """How Nifty did on the day after past days like today: same direction, similar size, similar close."""
    d = daily.copy().reset_index(drop=True)
    c, o, h, l = (d[k].astype(float) for k in ("close", "open", "high", "low"))
    r = c.pct_change() * 100
    pos = ((c - l) / (h - l).replace(0, np.nan)).fillna(0.5)
    nxt = r.shift(-1)
    gap = (o.shift(-1) / c - 1) * 100
    valid = nxt.notna() & r.notna()
    band = max(abs(change_pct) * 0.5, 0.25)
    same = valid & (np.sign(r) == np.sign(change_pct)) & ((r - change_pct).abs() <= band)
    third = lambda x: 0 if x < 1 / 3 else 2 if x > 2 / 3 else 1  # noqa: E731
    like = same & (pos.map(third) == third(close_in_range))
    desc = (f"days when Nifty {'rose' if change_pct >= 0 else 'fell'} about {abs(change_pct):.1f}% "
            f"and closed near the {['low', 'middle', 'high'][third(close_in_range)]} of its range")
    if like.sum() < 30:
        like = same
        desc = f"days when Nifty {'rose' if change_pct >= 0 else 'fell'} about {abs(change_pct):.1f}%"
    if like.sum() < 30:
        like = valid & (np.sign(r) == np.sign(change_pct))
        desc = f"{'up' if change_pct >= 0 else 'down'} days"
    n = int(like.sum())
    if n == 0:
        return {"n": 0}
    return {"n": n, "like": desc, "up_pct": _r((nxt[like] > 0).mean() * 100, 0), "avg_pct": _r(nxt[like].mean(), 2),
            "gap_up_pct": _r((gap[like] > 0).mean() * 100, 0), "avg_abs_pct": _r(nxt[like].abs().mean(), 2),
            "base_up_pct": _r((nxt[valid] > 0).mean() * 100, 0), "years": round(len(d) / 250, 1)}


def expected_range(daily: pd.DataFrame, close: float) -> dict:
    hv = float(ind.hist_vol(daily["close"].astype(float), 20).iloc[-1])  # annualised, decimal (0.14 = 14%)
    sd = close * hv / np.sqrt(252) if hv and not np.isnan(hv) else close * 0.008
    return {"low": _r(close - sd), "high": _r(close + sd), "sd_pts": _r(sd), "sd_pct": _r(sd / close * 100),
            "note": "about two days in three close inside this range"}


def bias_from(odds: dict, trend: str | None, pcr: float | None) -> str:
    score = 0.0
    if odds.get("n"):
        score += (odds["up_pct"] - odds["base_up_pct"]) / 6
    score += {"uptrend": 0.5, "downtrend": -0.5}.get(trend or "", 0)
    if pcr is not None:
        score += 0.4 if pcr >= 1.2 else -0.4 if pcr <= 0.7 else 0
    return "bullish" if score >= 1.5 else "mildly bullish" if score >= 0.6 else "bearish" if score <= -1.5 \
        else "mildly bearish" if score <= -0.6 else "neutral"


def gather(md, s: Settings, now: datetime, broker_kind: str = "demo", nse=None) -> dict:
    """Every fact the wrap uses. Each part is optional: a missing feed leaves its section out, never the wrap."""
    out: dict = {"as_of": now.isoformat(timespec="minutes"), "indices": {}, "movers": [], "sectors": {}}
    syms = list(dict.fromkeys(["NIFTY", "BANKNIFTY", "FINNIFTY"] + s.universe_list))
    try:
        cons = md.contracts(syms)
    except Exception as exc:
        log.warning("wrap: contracts failed: %s", exc)
        cons = {}
    keys = {sym: (next((c.underlying_key for c in cs if c.instrument_type != "EQ"), cs[0].underlying_key) if cs else None)
            for sym, cs in cons.items()}
    nifty_daily = None
    for sym in syms:
        key = keys.get(sym)
        if not key:
            continue
        try:
            daily = md.daily_candles(key, s.history_years if sym == "NIFTY" else 1, symbol=sym)
            intra = md.intraday_candles(key, now - timedelta(days=5), now)
            f = session_facts(daily, intra, now)
        except Exception as exc:
            log.info("wrap: %s skipped: %s", sym, exc)
            continue
        if not f:
            continue
        if sym in INDEX_NAMES:
            out["indices"][sym] = {"name": INDEX_NAMES[sym], **f}
            if sym == "NIFTY":
                nifty_daily, nifty_intra = daily, intra
        else:
            out["movers"].append({"symbol": sym, "sector": SECTORS.get(sym, "Other"), "change_pct": f["change_pct"], "close": f["close"]})
    vix_key = VIX_KEYS.get(broker_kind)
    if vix_key:
        try:
            vd = md.daily_candles(vix_key, 1, symbol="INDIAVIX")
            vi = md.intraday_candles(vix_key, now - timedelta(days=5), now)
            vf = session_facts(vd, vi, now)
            if vf:
                out["vix"] = {"close": vf["close"], "change_pct": vf["change_pct"]}
        except Exception as exc:
            log.info("wrap: VIX unavailable: %s", exc)
    mv = out["movers"]
    if mv:
        mv.sort(key=lambda x: x["change_pct"], reverse=True)
        out["breadth"] = {"up": sum(1 for x in mv if x["change_pct"] > 0), "down": sum(1 for x in mv if x["change_pct"] < 0), "of": len(mv)}
        out["gainers"], out["losers"] = mv[:3], [x for x in mv[::-1][:3] if x["change_pct"] < 0]
        sect: dict[str, list[float]] = {}
        for x in mv:
            sect.setdefault(x["sector"], []).append(x["change_pct"])
        out["sectors"] = {k: _r(sum(v) / len(v)) for k, v in sorted(sect.items(), key=lambda kv: -sum(kv[1]) / len(kv[1]))}
    n = out["indices"].get("NIFTY")
    if n and nifty_daily is not None:
        try:
            out["trend"] = trend_regime(nifty_daily)["label"]
        except Exception:
            pass
        out["odds"] = next_day_odds(nifty_daily, n["change_pct"], n["close_in_range"])
        out["range"] = expected_range(nifty_daily, n["close"])
        try:
            ch = read_chart(nifty_daily, nifty_intra, now)
            if ch.get("ok"):
                out["levels"] = {"support": [x["price"] for x in ch["supports"][:2]], "resistance": [x["price"] for x in ch["resistances"][:2]],
                                 "support_why": [", ".join(x["sources"][:2]) for x in ch["supports"][:2]],
                                 "resistance_why": [", ".join(x["sources"][:2]) for x in ch["resistances"][:2]]}
        except Exception as exc:
            log.info("wrap: levels failed: %s", exc)
        try:
            nc = sorted([c for c in cons.get("NIFTY", []) if c.instrument_type in ("CE", "PE") and c.expiry >= now.date()],
                        key=lambda c: c.expiry)
            if nc:
                oi = analyze_oi(md.option_chain("NIFTY", keys["NIFTY"], nc[0].expiry))
                out["oi"] = {k: oi.get(k) for k in ("expiry", "pcr", "max_pain", "call_wall", "put_wall", "reading")}
        except Exception as exc:
            log.info("wrap: OI failed: %s", exc)
    n_day = date.fromisoformat(n["day"]) if n else now.date()
    try:
        out["nse"] = nse_market(nse, n_day, live_ok=n_day == now.date())
    except Exception as exc:
        log.info("wrap: NSE data failed: %s", exc)
    out["bias"] = bias_from(out.get("odds") or {}, out.get("trend"), (out.get("oi") or {}).get("pcr"))
    try:
        from .news import news_rows

        out["news"] = [{k: r[k] for k in ("title", "impact", "direction", "scope", "symbols", "published_at", "why")}
                       for r in news_rows(hours=20, min_impact="medium", limit=40)
                       if r["scope"] == "market" or set(r["symbols"]) & set(syms)][:12]
    except Exception:
        out["news"] = []
    with session_scope() as db:
        upto = now.date() + timedelta(days=4)
        out["events"] = [{"date": e.date.isoformat(), "kind": e.kind, "symbol": e.symbol, "note": e.note}
                         for e in db.scalars(select(CalendarEvent).where(CalendarEvent.date > now.date(), CalendarEvent.date <= upto)
                                             .order_by(CalendarEvent.date)).all()
                         if e.kind != "expiry" or e.symbol in ("*", "NIFTY", "BANKNIFTY")][:8]
    return out


# ------------------------------------------------------------------ NSE-wide breadth and movers (NSE's MCP servers)
def _find(obj, names: tuple[str, ...], depth: int = 0):
    """First value under any of `names` (case and _ insensitive) anywhere in a nested reply."""
    if depth > 5:
        return None
    want = {n.lower().replace("_", "") for n in names}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower().replace("_", "") in want and not isinstance(v, (dict, list)):
                return v
        for v in obj.values():
            hit = _find(v, names, depth + 1)
            if hit is not None:
                return hit
    elif isinstance(obj, list):
        for v in obj[:3]:
            hit = _find(v, names, depth + 1)
            if hit is not None:
                return hit
    return None


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _dated_for(obj, day: date) -> bool:
    """False only when the reply names a different trading day: yesterday's numbers are never shown as today's."""
    v = _find(obj, ("date", "trade_date", "trading_date", "as_of", "asof", "timestamp", "bhavdate"))
    text = str(v or "").strip()
    d = None
    for cand in (text, text[:11], text[:10]):  # "18-Dec-2026", "2026-12-18T15:30:00"...
        for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y", "%Y%m%d"):
            try:
                d = datetime.strptime(cand, fmt).date()
                break
            except ValueError:
                continue
        if d:
            break
    return d is None or d == day


def _breadth(obj) -> dict | None:
    adv = _num(_find(obj, ("advances", "advance", "adv", "advancers", "up")))
    dec = _num(_find(obj, ("declines", "decline", "dec", "decliners", "down")))
    if adv is None or dec is None or adv + dec <= 0:
        return None
    unch = _num(_find(obj, ("unchanged", "unch", "flat")))
    return {"up": int(adv), "down": int(dec), "unchanged": int(unch) if unch is not None else None}


def _movers(obj, n: int = 5) -> list[dict]:
    rows = obj if isinstance(obj, list) else next((v for v in (obj or {}).values() if isinstance(v, list)), []) \
        if isinstance(obj, dict) else []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        sym = _find(r, ("symbol", "sym", "ticker", "tradingsymbol"))
        pct = _num(_find(r, ("pChange", "perChange", "percent_change", "pct_change", "change_pct", "changePercent", "netChange%", "pctchange")))
        px = _num(_find(r, ("ltp", "lastPrice", "last_price", "close", "closePrice", "close_price")))
        if sym and pct is not None:
            out.append({"symbol": str(sym), "change_pct": round(pct, 2), "price": px})
    return out[:n]


def nse_market(nse, day: date, live_ok: bool) -> dict | None:
    """Breadth and top movers for the whole NSE: end-of-day data for `day` if published yet, else the live snapshot
    (whose values at 15:40 are the close). Informational only, as NSE's terms require."""
    if nse is None or not getattr(nse, "enabled", False):
        return None
    out: dict = {}
    eod = nse.call("bhavcopy", "get_market_breadth", date=day)
    if eod is not None and _dated_for(eod, day) and _breadth(eod):
        out["breadth"], out["breadth_source"] = _breadth(eod), "NSE end-of-day"
    if live_ok and "breadth" not in out:
        live = nse.call("live", "cm_get_live_market_data", index="NIFTY 500")
        if live is not None and _breadth(live):
            out["breadth"], out["breadth_source"] = _breadth(live), "NSE live (Nifty 500, 1-3 min delayed)"
    for side in ("gainers", "losers"):
        rows = nse.call("live", f"nse_get_{side}", n=5) if live_ok else None
        src = "NSE live"
        if not rows:
            rows = nse.call("bhavcopy", "get_top_movers", date=day, n=5, side=side)
            src = "NSE end-of-day"
            if rows is not None and not _dated_for(rows, day):
                rows = None
        m = _movers(rows) if rows else []
        if side == "losers":
            m = [x for x in m if x["change_pct"] < 0]
        if m:
            out[side], out["movers_source"] = m, src
    return out or None


# ------------------------------------------------------------------ words
class WrapText(BaseModel):
    headline: str = Field(max_length=140, description="one line: what the market did today and why")
    what_happened: str = Field(max_length=900, description="3-5 plain sentences: open, the path through the day, the close")
    drivers_up: list[str] = Field(default_factory=list, max_length=4, description="what pushed prices higher, citing facts")
    drivers_down: list[str] = Field(default_factory=list, max_length=4, description="what pulled prices lower, citing facts")
    outlook: str = Field(max_length=800, description="tomorrow: the history odds, the likely range, the levels and what would change the view")
    watch: list[str] = Field(default_factory=list, max_length=4, description="specific things to watch tomorrow")


SYSTEM = """You write the end-of-day market wrap for an Indian retail F&O trader, in plain simple English.
You get a JSON of facts computed from market data plus today's news headlines. Rules:
- Use ONLY numbers that appear in the facts. Never invent prices, percentages, levels, news or reasons.
- Explain WHY the market moved by connecting the facts: the gap at the open, when the high and low came, which
  sectors and stocks led or dragged, VIX, option writers' positions (PCR, call/put walls), and the news.
  If the facts don't explain a move, say the reason is not clear rather than guessing.
- For tomorrow, never promise a direction. Use the history odds exactly as given ("after <like>, Nifty closed
  higher the next day <up_pct>% of the time over <n> such days, vs <base_up_pct>% on all days"), the likely
  range and the support/resistance levels, and say what would change the view (for example a close below support).
- Short sentences. No jargon without a few words explaining it. Rupee and point values as given."""


def _fmt_pct(x) -> str:
    return "–" if x is None else f"{x:+.2f}%"


def rules_text(f: dict) -> dict:
    n = f["indices"].get("NIFTY") or next(iter(f["indices"].values()), None)
    if not n:
        return {"headline": "No market data for today.", "what_happened": "", "drivers_up": [], "drivers_down": [], "outlook": "", "watch": []}
    up = n["change_pct"] >= 0
    path = (f"{n['name']} opened {'higher' if n['gap_pct'] > 0.05 else 'lower' if n['gap_pct'] < -0.05 else 'flat'} "
            f"({_fmt_pct(n['gap_pct'])}), made its high at {n['high_at']} and its low at {n['low_at']}, and closed at "
            f"{n['close']:,.2f}, {_fmt_pct(n['change_pct'])} ({n['change']:+,.2f} points), "
            f"{'near the high' if n['close_in_range'] > 0.66 else 'near the low' if n['close_in_range'] < 0.34 else 'mid-range'} of the day.")
    ups, downs = [], []
    nb = (f.get("nse") or {}).get("breadth")
    b = f.get("breadth")
    if nb:
        (ups if nb["up"] >= nb["down"] else downs).append(f"Across NSE, {nb['up']:,} stocks rose and {nb['down']:,} fell.")
    elif b:
        (ups if b["up"] >= b["down"] else downs).append(f"{b['up']} of {b['of']} tracked stocks rose and {b['down']} fell.")
    sect = list((f.get("sectors") or {}).items())
    if sect:
        if sect[0][1] > 0:
            ups.append(f"{sect[0][0]} led ({_fmt_pct(sect[0][1])}).")
        if sect[-1][1] < 0:
            downs.append(f"{sect[-1][0]} dragged ({_fmt_pct(sect[-1][1])}).")
    for g in f.get("gainers") or []:
        if g["change_pct"] > 0:
            ups.append(f"{g['symbol']} {_fmt_pct(g['change_pct'])}.")
            break
    for g in f.get("losers") or []:
        downs.append(f"{g['symbol']} {_fmt_pct(g['change_pct'])}.")
        break
    v = f.get("vix")
    if v:
        (downs if v["change_pct"] > 0 else ups).append(f"India VIX {'rose' if v['change_pct'] > 0 else 'fell'} to {v['close']} ({_fmt_pct(v['change_pct'])}): "
                                                       f"{'more' if v['change_pct'] > 0 else 'less'} fear in options.")
    for nw in f.get("news") or []:
        if nw["direction"] == "bullish" and len(ups) < 4:
            ups.append(nw["title"])
        elif nw["direction"] == "bearish" and len(downs) < 4:
            downs.append(nw["title"])
    o, rg, lv = f.get("odds") or {}, f.get("range") or {}, f.get("levels") or {}
    parts = []
    if o.get("n"):
        parts.append(f"After {o['like']}, Nifty closed higher the next day {o['up_pct']:.0f}% of the time ({o['n']} such days), "
                     f"vs {o['base_up_pct']:.0f}% on all days.")
    if rg:
        parts.append(f"A typical day's move puts tomorrow between {rg['low']:,.0f} and {rg['high']:,.0f}.")
    if lv.get("support") and lv.get("resistance"):
        parts.append(f"Support {lv['support'][0]:,.0f}, resistance {lv['resistance'][0]:,.0f}: a close beyond either changes the picture.")
    watch = [f"{e['kind'].upper() if e['kind'] in ('rbi', 'fed') else e['kind'].title()} {e['symbol'] if e['symbol'] != '*' else ''} on {e['date']}".replace("  ", " ")
             for e in (f.get("events") or [])[:3]]
    return {"headline": f"{n['name']} {'up' if up else 'down'} {abs(n['change_pct']):.2f}% at {n['close']:,.0f}",
            "what_happened": path, "drivers_up": ups[:4], "drivers_down": downs[:4], "outlook": " ".join(parts), "watch": watch}


def write(pool, facts: dict) -> tuple[dict, str]:
    base = rules_text(facts)
    if pool is None or not facts.get("indices"):
        return base, "rules"
    import json

    try:
        r = pool.structured(SYSTEM, "Facts:\n" + json.dumps(facts, default=str, ensure_ascii=False)[:14000], WrapText)
    except Exception as exc:
        log.info("wrap: Gemini failed: %s", exc)
        r = None
    return (r.model_dump(), "gemini") if r is not None else (base, "rules")


def telegram_text(day: str, final: bool, f: dict, t: dict) -> str:
    when = datetime.fromisoformat(day).strftime("%a %d %b")
    lines = [f"📊 Market wrap, {when}" + ("" if final else " (so far)")]
    tape = [f"{v['name']} {v['close']:,.2f} {_fmt_pct(v['change_pct'])}" for v in f["indices"].values()]
    if f.get("vix"):
        tape.append(f"VIX {f['vix']['close']} {_fmt_pct(f['vix']['change_pct'])}")
    nb = (f.get("nse") or {}).get("breadth")
    if nb:
        tape.append(f"NSE {nb['up']:,} up / {nb['down']:,} down")
    lines += [" · ".join(tape), "", t["headline"], "", t["what_happened"]]
    if t["drivers_up"]:
        lines += ["", "Pushed it up:"] + [f"▲ {x}" for x in t["drivers_up"]]
    if t["drivers_down"]:
        lines += ["", "Pulled it down:"] + [f"▼ {x}" for x in t["drivers_down"]]
    lines += ["", f"Tomorrow ({f.get('bias', 'neutral')}):", t["outlook"]]
    if t["watch"]:
        lines += ["", "Watch:"] + [f"• {x}" for x in t["watch"]]
    lines += ["", "Odds and ranges come from past price moves, not predictions. Not advice."]
    return "\n".join(lines)


# ------------------------------------------------------------------ service
class MarketWrapService:
    def __init__(self, settings: Settings, md, pool=None, telegram=None, broker_kind: str = "demo", clock=now_ist, nse=None):
        self.s, self.md, self.pool, self.tg, self.kind, self.clock = settings, md, pool, telegram, broker_kind, clock
        self.nse = nse  # NSE's MCP servers: NSE-wide breadth and movers when reachable
        self.last_error: str | None = None
        self._done_day: date | None = None  # today's final wrap is built: no more database checks today
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not (self._thread and self._thread.is_alive()):
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="market-wrap", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(60):
            try:
                self.tick()
            except Exception as exc:
                self.last_error = str(exc)[:300]
                log.exception("market wrap failed")

    def tick(self, now: datetime | None = None) -> bool:
        """After 15:40 on a weekday, once: build today's final wrap and send it."""
        now = (now or self.clock()).astimezone(IST)
        if now.weekday() >= 5 or (now.hour, now.minute) < WRAP_AT or now.hour >= 22 or self._done_day == now.date():
            return False
        with session_scope() as db:
            row = db.scalars(select(MarketWrap).where(MarketWrap.day == now.date())).first()
            if row is not None and row.final:
                self._done_day = now.date()
                return False
        w = self.generate(now, send=True)
        if w.get("final") and w.get("day") == now.date().isoformat():
            self._done_day = now.date()
        return True

    def generate(self, now: datetime | None = None, send: bool = False) -> dict:
        now = (now or self.clock()).astimezone(IST)
        with self._lock:
            facts = gather(self.md, self.s, now, self.kind, self.nse)
            n = facts["indices"].get("NIFTY") or next(iter(facts["indices"].values()), None)
            day = date.fromisoformat(n["day"]) if n else now.date()
            final = (now.hour, now.minute) >= (15, 30) or day < now.date()
            text, by = write(self.pool, facts)
            with session_scope() as db:
                row = db.scalars(select(MarketWrap).where(MarketWrap.day == day)).first()
                if row is None:
                    row = MarketWrap(day=day)
                    db.add(row)
                row.final, row.facts, row.text, row.by, row.updated_at = final, facts, text, by, utcnow()
                db.flush()
                out = wrap_dict(row)
            if send and final:
                out["sent"] = self.send(out)
            return out

    def send(self, w: dict, chat_id: str | None = None) -> int:
        if not (self.tg and self.tg.configured):
            return 0
        msg = telegram_text(w["day"], w["final"], w["facts"], w["text"])
        chats = [chat_id] if chat_id else self._chats()
        sent = 0
        for c in chats:
            ok, _ = self.tg.send(msg, chat_id=c)
            sent += ok
        if not chat_id:
            with session_scope() as db:
                row = db.scalars(select(MarketWrap).where(MarketWrap.day == date.fromisoformat(w["day"]))).first()
                if row is not None:
                    row.sent_at = utcnow()
        return sent

    def _chats(self) -> list[str]:
        with session_scope() as db:
            chats = [u.telegram_chat_id for u in db.scalars(select(User).where(User.active.is_(True))).all()
                     if u.telegram_chat_id and u.wrap_telegram is not False]
        if self.s.telegram_chat_id:
            chats.append(self.s.telegram_chat_id)
        return list(dict.fromkeys(chats))


def wrap_dict(row: MarketWrap) -> dict:
    return {"day": row.day.isoformat(), "final": row.final, "by": row.by, "facts": row.facts or {}, "text": row.text or {},
            "updated_at": (row.updated_at.astimezone(IST).isoformat(timespec="minutes") if row.updated_at and row.updated_at.tzinfo
                           else (row.updated_at.isoformat(timespec="minutes") if row.updated_at else None)),
            "sent_at": row.sent_at.isoformat(timespec="minutes") if row.sent_at else None}
