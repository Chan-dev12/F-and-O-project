"""Web news that can move the market: India, world, and each of your symbols.

Source: Google News RSS search (free, no key), last 24 hours per query. Only headlines and links are
stored; articles are never copied. Each new headline is classified by Gemini (or by keyword rules
when Gemini is off) for impact (high/medium/low), direction, the symbols it touches, its kind
(results, policy, macro, geopolitics...) and, for a scheduled event, its date.

What happens with them
  * dated events (results day, RBI or Fed meeting, budget) go into the events calendar, so the
    Betrayer flags them inside the holding period;
  * recent high/medium-impact headlines are shown to all three agents for the symbol being debated;
  * a high-impact headline touching an open trade (or the whole market while you hold trades)
    raises an alert in the app and on Telegram.

Headlines are incomplete and often late. They inform the debate; they are not signals.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from .config import Settings
from .db import session_scope
from .market.base import IST, now_ist, today_ist
from .models import CalendarEvent, NewsItem, Trade, utcnow

log = logging.getLogger(__name__)

INDIA_QUERIES = ["Sensex Nifty", "RBI policy repo rate", "India inflation GDP data", "SEBI F&O rules",
                 "FII DII flows Indian stocks", "India budget tax markets"]
WORLD_QUERIES = ["Federal Reserve rate decision", "US inflation jobs data", "crude oil prices OPEC",
                 "Wall Street stocks", "China economy stimulus", "war sanctions markets", "tariffs trade war"]
NAMES = {
    "NIFTY": "Nifty 50", "BANKNIFTY": "Bank Nifty", "FINNIFTY": "Nifty Financial Services", "RELIANCE": "Reliance Industries",
    "TCS": "TCS", "INFY": "Infosys", "HDFCBANK": "HDFC Bank", "ICICIBANK": "ICICI Bank", "SBIN": "State Bank of India",
    "AXISBANK": "Axis Bank", "KOTAKBANK": "Kotak Mahindra Bank", "BHARTIARTL": "Bharti Airtel", "ITC": "ITC",
    "LT": "Larsen & Toubro", "HINDUNILVR": "Hindustan Unilever", "BAJFINANCE": "Bajaj Finance", "MARUTI": "Maruti Suzuki",
    "TATAMOTORS": "Tata Motors", "TATASTEEL": "Tata Steel", "WIPRO": "Wipro", "HCLTECH": "HCLTech", "SUNPHARMA": "Sun Pharma",
    "M&M": "Mahindra & Mahindra", "ADANIENT": "Adani Enterprises", "ADANIPORTS": "Adani Ports", "ONGC": "ONGC",
    "NTPC": "NTPC", "POWERGRID": "Power Grid", "ASIANPAINT": "Asian Paints", "TITAN": "Titan", "ULTRACEMCO": "UltraTech Cement",
    "JSWSTEEL": "JSW Steel", "COALINDIA": "Coal India", "DRREDDY": "Dr Reddy's", "CIPLA": "Cipla", "TECHM": "Tech Mahindra",
}
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

KIND_WORDS = [
    ("results", ["results", "q1", "q2", "q3", "q4", "quarterly", "earnings", "net profit", "profit falls", "profit rises", "revenue"]),
    ("policy", ["rbi", "repo", "monetary policy", "fed ", "federal reserve", "rate cut", "rate hike", "fomc", "central bank", "ecb"]),
    ("geopolitics", ["war", "attack", "missile", "sanction", "conflict", "tension", "ceasefire", "border"]),
    ("macro", ["gdp", "inflation", "cpi", "wpi", "jobs", "payrolls", "pmi", "iip", "trade deficit", "recession", "budget"]),
    ("flows", ["fii", "dii", "foreign investors", "fpi", "outflow", "inflow"]),
    ("regulation", ["sebi", "regulator", "ban ", "rule", "circular", "probe", "penalty"]),
    ("commodity", ["crude", "oil price", "opec", "gold", "brent"]),
    ("corporate", ["merger", "acquisition", "acquire", "stake", "order win", "bags order", "deal win", "large deal", "buyback",
                   "dividend", "block deal", "ipo"]),
]
BULL = ["surge", "rally", "jump", "soar", "gain", "rise", "rises", "climb", "rebound", "recover", "beats", "record high", "upgrade",
        "rate cut", "cuts rate", "stimulus", "strong", "buyback", "bags order", "wins order", "order win", "deal win", "ceasefire", "eases"]
BEAR = ["fall", "falls", "slip", "slump", "plunge", "drop", "dip", "decline", "slide", "sink", "tumble", "shed", "misses", "downgrade",
        "rate hike", "hikes rate", "war", "attack", "sanction", "tariff", "crash", "fraud", "raid", "penalty", "weak", "sell-off",
        "selloff", "selling", "recession", "slowdown", "probe"]


class _Judgement(BaseModel):
    idx: int
    impact: Literal["high", "medium", "low", "none"] = "low"
    scope: Literal["market", "sector", "stock"] = "market"
    symbols: list[str] = Field(default_factory=list)
    direction: Literal["bullish", "bearish", "mixed", "unclear"] = "unclear"
    kind: Literal["results", "policy", "macro", "geopolitics", "flows", "regulation", "commodity", "corporate", "other"] = "other"
    event_date: str | None = Field(default=None, description="YYYY-MM-DD only for a scheduled future event dated in the headline")
    why: str = Field(default="", max_length=160)


class _Batch(BaseModel):
    items: list[_Judgement]


CLASSIFY_SYSTEM = """You rate news headlines for an Indian F&O trader (NSE stocks, Nifty, Bank Nifty).
For every headline return: impact on Indian stock prices over the next 1-5 trading days (high = can move Nifty
or the named stock 1%+, medium = noticeable, low = minor, none = irrelevant); scope (market, sector or stock);
symbols = only symbols from the given list that the headline is clearly about (empty for market-wide news);
direction for those prices (bullish, bearish, mixed, unclear); kind; event_date ONLY when the headline names
the date of a scheduled future event (results day, RBI/Fed meeting, budget, data release), else null;
why = one short plain sentence. Judge from the headline alone; do not invent facts."""


def _key(title: str) -> str:
    norm = re.sub(r"[^a-z0-9 ]", "", title.lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    return hashlib.sha1(norm.encode()).hexdigest()


def parse_rss(xml_text: str, limit: int = 8) -> list[dict]:
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        if not title:
            continue
        src_el = item.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3].strip()
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "")
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            published = datetime.now(timezone.utc)
        out.append({"title": title[:300], "link": (item.findtext("link") or "").strip(), "source": source[:80],
                    "published_at": published})
        if len(out) >= limit:
            break
    return out


def _alias_hits(title: str, universe: list[str]) -> list[str]:
    up, low = title.upper(), title.lower()
    hits = []
    for sym in universe:
        name = NAMES.get(sym)
        if re.search(rf"(?<![A-Z]){re.escape(sym)}(?![A-Z])", up) or (name and name.lower() in low):
            hits.append(sym)
    return hits


def _event_date(title: str, published: date) -> date | None:
    low = title.lower()
    if "tomorrow" in low:
        return published + timedelta(days=1)
    if re.search(r"\btoday\b", low):
        return published
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", low) \
        or re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b", low)
    if not m:
        return None
    a, b = m.group(1), m.group(2)
    day, mon = (int(a), MONTHS[b[:3]]) if a.isdigit() else (int(b), MONTHS[a[:3]])
    try:
        d = date(published.year, mon, day)
    except ValueError:
        return None
    if d < published - timedelta(days=2):
        try:
            d = date(published.year + 1, mon, day)
        except ValueError:
            return None
    return d if published <= d <= published + timedelta(days=75) else None


def classify_rules(item: dict, universe: list[str]) -> dict:
    title = item["title"]
    low = f" {title.lower()} "
    kind = next((k for k, words in KIND_WORDS if any(w in low for w in words)), "other")
    syms = _alias_hits(title, universe)
    bull = sum(w in low for w in BULL)
    bear = sum(w in low for w in BEAR)
    direction = "bullish" if bull > bear else "bearish" if bear > bull else ("mixed" if bull else "unclear")
    if kind in ("policy", "geopolitics") or any(w in low for w in (" crash", " war ", "plunge", "record high", " budget")):
        impact = "high"
    elif kind != "other" or syms:
        impact = "medium" if (syms or item.get("region") != "stock") else "low"
    else:
        impact = "low"
    if kind == "results" and syms:
        impact = "high"
    ev = _event_date(title, item["published_at"].astimezone(IST).date()) if kind in ("results", "policy", "macro") else None
    return {"impact": impact, "scope": "stock" if syms else "market", "symbols": syms, "direction": direction,
            "kind": kind, "event_date": ev, "why": "", "classified_by": "rules"}


def classify_gemini(pool, items: list[dict], universe: list[str]) -> list[dict | None]:
    lines = [f"{i}. [{it['region']}] {it['title']} ({it['source']}, {it['published_at'].astimezone(IST):%d %b %H:%M} IST)"
             for i, it in enumerate(items)]
    user = (f"Today is {today_ist():%A %d %B %Y}. Symbols you may use: {', '.join(universe)}.\n\nHEADLINES:\n" + "\n".join(lines))
    try:
        out = pool.structured(CLASSIFY_SYSTEM, user, _Batch)
    except Exception as exc:  # quota or parsing trouble: fall back to rules
        log.info("news classification by Gemini failed: %s", exc)
        out = None
    res: list[dict | None] = [None] * len(items)
    for j in (out.items if out else []):
        if 0 <= j.idx < len(items):
            ev = None
            if j.event_date:
                try:
                    ev = date.fromisoformat(j.event_date[:10])
                except ValueError:
                    ev = None
            res[j.idx] = {"impact": j.impact, "scope": j.scope, "symbols": [x.upper() for x in j.symbols if x.upper() in universe],
                          "direction": j.direction, "kind": j.kind, "event_date": ev, "why": j.why[:200], "classified_by": "gemini"}
    return res


def _calendar_kind(kind: str, title: str) -> str:
    low = title.lower()
    if kind == "results":
        return "results"
    if "rbi" in low or "repo" in low:
        return "rbi"
    if "fed" in low or "fomc" in low:
        return "fed"
    if "budget" in low:
        return "budget"
    return "other"


class NewsService:
    def __init__(self, settings: Settings, pool=None, telegram=None, http_get=None, contexts=None):
        self.s, self.pool, self.tg, self.contexts = settings, pool, telegram, contexts
        self._get = http_get or self._http_get
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.last_refresh: str | None = None
        self.last_error: str | None = None
        self._sym_fetched: dict[str, datetime] = {}

    # ------------------------------------------------------------ fetching
    def _http_get(self, url: str) -> str:
        r = httpx.get(url, timeout=15, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (news-reader)"})
        r.raise_for_status()
        return r.text

    def _url(self, q: str) -> str:
        return f"{self.s.news_rss_url}?q={quote(q + ' when:1d')}&hl=en-IN&gl=IN&ceid=IN:en"

    def queries(self, extra_symbols: list[str]) -> list[tuple[str, str]]:
        syms = list(dict.fromkeys([*extra_symbols, *self.s.universe_list]))[: self.s.news_symbols_max]
        return ([("india", q) for q in INDIA_QUERIES] + [("world", q) for q in WORLD_QUERIES]
                + [("stock", f"{NAMES.get(sym, sym)} shares") for sym in syms])

    # ------------------------------------------------------------- refresh
    def refresh(self) -> dict:
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "detail": "A refresh is already running."}
        try:
            return self._refresh()
        finally:
            self._lock.release()

    def _refresh(self) -> dict:
        universe = self.s.universe_list
        with session_scope() as db:
            open_trades = db.scalars(select(Trade).where(Trade.status == "open")).all()
            held = sorted({t.underlying.upper() for t in open_trades})
            held_by: dict[str | None, set[str]] = {}
            for t in open_trades:
                held_by.setdefault(t.user_id, set()).add(t.underlying.upper())
            universe = list(dict.fromkeys([*universe, *held]))
        fetched, errors, seen = [], [], set()
        for region, q in self.queries(held):
            try:
                for it in parse_rss(self._get(self._url(q))):
                    k = _key(it["title"])
                    if k not in seen:
                        seen.add(k)
                        fetched.append({**it, "key": k, "region": region, "query": q[:80]})
            except Exception as exc:
                errors.append(f"{q}: {exc}")
            time.sleep(0.2)
        cutoff = datetime.now(timezone.utc) - timedelta(hours=30)
        fetched = [f for f in fetched if f["published_at"] >= cutoff]
        with session_scope() as db:
            known = set(db.scalars(select(NewsItem.key).where(NewsItem.key.in_([f["key"] for f in fetched]))).all()) if fetched else set()
        new = [f for f in fetched if f["key"] not in known]
        labels: list[dict | None] = [None] * len(new)
        if self.pool and new:
            for i in range(0, len(new), 40):
                labels[i : i + 40] = classify_gemini(self.pool, new[i : i + 40], universe)
        added_events, alerts = 0, 0
        with session_scope() as db:
            rows = []
            for it, lab in zip(new, labels):
                lab = lab or classify_rules(it, universe)
                row = NewsItem(key=it["key"], title=it["title"], link=it["link"], source=it["source"],
                               published_at=it["published_at"], region=it["region"], query=it["query"], **lab)
                db.add(row)
                rows.append(row)
            db.flush()
            for row in rows:
                added_events += self._to_calendar(db, row)
            alerts = sum(self._alerts(db, rows, sorted(syms), uid) for uid, syms in held_by.items())
            db.execute(delete(NewsItem).where(NewsItem.published_at < datetime.now(timezone.utc) - timedelta(days=14)))
        self.last_refresh = now_ist().isoformat(timespec="seconds")
        self.last_error = "; ".join(errors[:3]) if errors else None
        return {"ok": True, "fetched": len(fetched), "new": len(new), "events_added": added_events, "alerts": alerts,
                "classified_by": "gemini" if self.pool else "rules", "errors": errors[:5]}

    def fetch_symbol(self, symbol: str, max_age_minutes: int = 30) -> int:
        """Pull fresh headlines for one stock/index on demand (for Analyze a call). Returns how many were new.

        Skipped if this symbol was fetched recently, so repeated searches don't hammer the news feed."""
        sym = symbol.upper()
        now = datetime.now(timezone.utc)
        last = self._sym_fetched.get(sym)
        if last and (now - last).total_seconds() < max_age_minutes * 60:
            return 0
        self._sym_fetched[sym] = now
        name = NAMES.get(sym, sym)
        queries = [f"{name} shares", f"{name} stock news"] if sym not in ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY") \
            else [f"{name} outlook today", f"{name} market"]
        fetched, seen = [], set()
        for q in queries:
            url = f"{self.s.news_rss_url}?q={quote(q + ' when:3d')}&hl=en-IN&gl=IN&ceid=IN:en"
            try:
                for it in parse_rss(self._get(url), limit=10):
                    k = _key(it["title"])
                    if k not in seen:
                        seen.add(k)
                        fetched.append({**it, "key": k, "region": "stock", "query": q[:80]})
            except Exception as exc:
                log.info("news for %s failed: %s", sym, exc)
        fetched = [f for f in fetched if f["published_at"] >= now - timedelta(days=3)]
        if not fetched:
            return 0
        universe = list(dict.fromkeys([sym, *self.s.universe_list]))
        with session_scope() as db:
            known = set(db.scalars(select(NewsItem.key).where(NewsItem.key.in_([f["key"] for f in fetched]))).all())
        new = [f for f in fetched if f["key"] not in known]
        labels: list[dict | None] = [None] * len(new)
        if self.pool and new:
            try:
                labels = classify_gemini(self.pool, new[:40], universe) + [None] * max(0, len(new) - 40)
            except Exception as exc:
                log.info("gemini news labels failed: %s", exc)
        with session_scope() as db:
            for it, lab in zip(new, labels):
                by_rules = lab is None
                lab = lab or classify_rules(it, universe)
                # it came from a search for this name, so unless Gemini judged it market-wide, it is about this stock
                if sym not in (lab.get("symbols") or []) and (by_rules or lab.get("scope") != "market"):
                    lab = {**lab, "symbols": [sym, *(lab.get("symbols") or [])][:5], "scope": "stock"}
                row = NewsItem(key=it["key"], title=it["title"], link=it["link"], source=it["source"],
                               published_at=it["published_at"], region="stock", query=it["query"], **lab)
                db.add(row)
                db.flush()
                self._to_calendar(db, row)
        return len(new)

    def _to_calendar(self, db, row: NewsItem) -> int:
        if not row.event_date or row.event_date < today_ist() or row.impact not in ("high", "medium"):
            return 0
        kind = _calendar_kind(row.kind, row.title)
        note = f"[web] {row.title}"[:200]
        n = 0
        for sym in (row.symbols[:3] if row.scope == "stock" and row.symbols else ["*"]):
            exists = db.scalar(select(CalendarEvent.id).where(CalendarEvent.symbol == sym, CalendarEvent.date == row.event_date,
                                                              CalendarEvent.kind == kind, CalendarEvent.note == note))
            if not exists:
                db.add(CalendarEvent(symbol=sym, date=row.event_date, kind=kind, note=note))
                n += 1
        return n

    def _alerts(self, db, rows: list[NewsItem], held: list[str], user_id: str | None = None) -> int:
        if not held:
            return 0
        from .notify import raise_alert

        chat = self.contexts.get(user_id).telegram_chat_id if self.contexts else None
        n = 0
        for row in rows:
            if row.impact != "high":
                continue
            touched = sorted(set(row.symbols) & set(held))
            if not touched and row.scope != "market":
                continue
            who = ", ".join(touched) if touched else "the whole market (you hold " + ", ".join(held) + ")"
            a = raise_alert(db, self.tg, f"news:{row.key}", "news", f"News: {row.title[:140]}",
                            f"High impact, {row.direction}. Touches {who}. {row.why} ({row.source})".strip(), "warn",
                            user_id=user_id, chat_id=chat)
            n += 1 if a else 0
        return n

    # ---------------------------------------------------------- background
    def start(self) -> None:
        threading.Thread(target=self._loop, name="news-watcher", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        if self._stop.wait(20):
            return
        while not self._stop.is_set():
            if 6 <= now_ist().hour < 23:
                try:
                    res = self.refresh()
                    log.info("news refresh: %s", {k: res.get(k) for k in ("fetched", "new", "events_added", "alerts")})
                except Exception as exc:
                    self.last_error = str(exc)
                    log.warning("news refresh failed: %s", exc)
            if self._stop.wait(max(self.s.news_refresh_minutes, 5) * 60):
                return


def news_rows(hours: int = 48, symbol: str | None = None, min_impact: str = "low", limit: int = 100) -> list[dict]:
    order = {"high": 3, "medium": 2, "low": 1, "none": 0}
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    with session_scope() as db:
        rows = db.scalars(select(NewsItem).where(NewsItem.published_at >= since).order_by(NewsItem.published_at.desc())).all()
        out = []
        for r in rows:
            if order.get(r.impact, 0) < order.get(min_impact, 0):
                continue
            if symbol and not (symbol.upper() in (r.symbols or []) or r.scope == "market"):
                continue
            out.append({"id": r.id, "title": r.title, "link": r.link, "source": r.source,
                        "published_at": r.published_at.astimezone(IST).isoformat(timespec="minutes"), "region": r.region,
                        "impact": r.impact, "direction": r.direction, "kind": r.kind, "scope": r.scope, "symbols": r.symbols or [],
                        "event_date": r.event_date.isoformat() if r.event_date else None, "why": r.why, "by": r.classified_by})
            if len(out) >= limit:
                break
    return out


def news_for_symbol(symbol: str, hours: int) -> list[dict]:
    """High/medium-impact headlines about this symbol, plus high-impact market-wide ones, newest first."""
    rows = news_rows(hours, symbol, "medium", 60)
    mine = [r for r in rows if symbol.upper() in r["symbols"]]
    market = [r for r in rows if r["scope"] == "market" and r["impact"] == "high" and r not in mine]
    return (mine[:5] + market[:4])[:8]
