"""The floating chat assistant (Gemini, same 4-key fallback as the agents).

Every question is answered from a fresh snapshot of YOUR app: account and day P&L, open trades with
live P&L, portfolio heat, the latest debate's verdicts, active lessons and live prices of any symbol
you mention. It explains and checks; it cannot place orders (the order ticket does that, with a
typed confirmation).
"""

from __future__ import annotations

import asyncio
import json
import re

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..agents.llm import LLMUnavailable
from ..agents.risk_gate import journal_state, market_session
from ..config import get_settings
from ..db import session_scope
from ..market.base import now_ist
from ..market.broker import strategy_sign
from ..models import Decision, Lesson, Run, Trade
from ..state import services
from fastapi import Depends

from ..auth import current_user
from ..models import User
from .routes import auth

router = APIRouter()

SYSTEM = """You are the assistant inside the user's own F&O trading app for Indian markets (NSE stocks, futures, options).
The app runs a three-agent debate (Decision Maker, Betrayer, Judge) with hard risk rules in code.

How to answer:
- Use only the numbers in APP DATA and LIVE PRICES below. If something is not there, say you don't have it
  and say where in the app to find it. Never invent prices, Greeks, P&L or news.
- Be short and practical: 2-6 sentences or a few bullets. Plain words; explain jargon in a phrase.
- Think like a risk manager: position size, max loss, stop, time decay, events. Nobody can predict the market;
  never promise profits or certainty.
- You cannot place, modify or cancel orders. For orders, point to the "Place order" ticket on a TAKE verdict.
- If the user writes in Tamil (or Tanglish), answer the same way.
- Not financial advice: it is the user's decision; mention it only when they ask what to buy/sell.
"""


class Msg(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=2000)


class ChatIn(BaseModel):
    messages: list[Msg] = Field(min_length=1, max_length=20)
    page: str | None = Field(default=None, max_length=120)
    run_id: str | None = Field(default=None, max_length=32)


def _ist(dt):
    from datetime import timezone
    from ..market.base import IST
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(IST)


def _fmt(x, nd=2):
    if x is None:
        return "-"
    return f"{x:,.{nd}f}" if isinstance(x, (int, float)) else str(x)


def build_context(question: str, page: str | None, run_id: str | None, user_id: str | None = None) -> str:
    s, svc = get_settings(), services()
    C = svc.ctx(user_id)
    lines = [f"APP DATA (as of {now_ist():%d %b %Y %H:%M} IST; market {'OPEN' if market_session()['open'] else 'CLOSED'}; "
             f"data source {C.data_mode}; broker {C.broker.name}{' (live account)' if C.broker.live else ' (paper)'}; "
             f"user is on page {page or '-'})"]
    try:
        f = C.broker.funds()
        lines.append(f"Funds: available Rs {_fmt(f.available_cash, 0)}, used margin Rs {_fmt(f.used_margin, 0)}, "
                     f"today's broker P&L Rs {_fmt(f.m2m_realized + f.m2m_unrealized, 0)}")
    except Exception as exc:
        lines.append(f"Funds: unavailable ({exc})")
    with session_scope() as db:
        js = journal_state(db, user_id)
        trades = db.scalars(select(Trade).where(Trade.status == "open", Trade.user_id == user_id)).all()
        keys = [t.instrument_key for t in trades if t.instrument_key]
        snap = C.live.snapshot(keys) if keys else {}
        lines.append(f"Journal today: net P&L Rs {_fmt(js['net_pnl_today'], 0)}, losing streak {js['consecutive_losses_today']}, "
                     f"open risk (portfolio heat) Rs {_fmt(js['open_risk'], 0)}, open positions {js['open_positions']}")
        for t in trades[:10]:
            px = (snap.get(t.instrument_key or "") or {}).get("ltp")
            pnl = strategy_sign(t.strategy) * (px - t.entry_price) * t.lots * t.lot_size if px is not None else None
            lines.append(f"- OPEN {t.mode} {t.contract} ({t.strategy}) entry {_fmt(t.entry_price)} live {_fmt(px)} "
                         f"stop {_fmt(t.stop)} target {_fmt(t.target)} qty {t.lots * t.lot_size} P&L Rs {_fmt(pnl, 0)}")
        run = db.get(Run, run_id) if run_id else None
        if run is None or run.user_id != user_id:
            run = db.scalars(select(Run).where(Run.user_id == user_id).order_by(Run.created_at.desc()).limit(1)).first()
        if run:
            inp = run.inputs or {}
            lines.append(f"Debate {run.id} ({run.status}, {_ist(run.created_at):%d %b %H:%M} IST): capital Rs {_fmt(inp.get('capital'), 0)}, "
                         f"risk {inp.get('risk_pct')}% per trade, hold {inp.get('hold_days')} days")
            for d in db.scalars(select(Decision).where(Decision.run_id == run.id)).all()[:8]:
                v = d.verdict or {}
                lines.append(f"- {d.underlying}: {d.decision} {d.contract or ''} {d.strategy or ''} entry {_fmt(d.entry)} stop {_fmt(d.stop)} "
                             f"target {_fmt(d.target)} lots {d.lots or '-'} max loss Rs {_fmt(d.max_loss, 0)} R:R {_fmt(d.reward_risk)} "
                             f"EV Rs {_fmt(d.expected_value, 0)} | {(v.get('summary') or '')[:220]} | top risk: {(v.get('top_risk') or '')[:140]}")
        lessons = db.scalars(select(Lesson).where(Lesson.active.is_(True), Lesson.muted.is_(False), Lesson.user_id == user_id).limit(5)).all()
        for l in lessons:
            lines.append(f"- LESSON: {l.text} (n={l.n}, loss rate {l.loss_rate:.0%})")
    try:
        from ..news import news_rows

        top = news_rows(24, None, "medium", 40)
        top = sorted(top, key=lambda n: n["impact"] != "high")[:6]
        if top:
            lines.append("NEWS (web headlines, last 24h, may be incomplete):")
            for n in top:
                lines.append(f"- [{n['impact']}, {n['direction']}, {', '.join(n['symbols']) or 'market'}] {n['title']} ({n['source']}, {n['published_at'][5:16]})")
    except Exception:
        pass
    try:
        g = svc.gift.snapshot() if svc.gift else None
        if g and g.get("level"):
            lines.append(f"GIFT Nifty: {g['level']:,.2f} as of {g['as_of']} IST ({'stale' if g['stale'] else 'fresh'}), "
                         f"implied Nifty gap {g['implied_gap_pct']}% vs {g['nifty_ref_label'] or 'Nifty'}")
    except Exception:
        pass
    lines.append(f"Risk rules: max loss/day {s.daily_loss_limit_pct}% of capital, max {s.max_open_positions} open positions, "
                 f"min reward:risk {s.min_reward_risk}, portfolio heat cap {s.max_portfolio_heat_pct}%, option stop {s.option_stop_pct}% of premium")
    # live prices for symbols mentioned in the question
    words = {w.upper() for w in re.findall(r"[A-Za-z&]{2,15}", question)}
    syms = [u for u in s.universe_list if u in words][:4]
    if syms:
        try:
            cons = C.md.contracts(syms)
            ukeys = {sym: next((c.underlying_key for c in cs if c.underlying_key), None) for sym, cs in cons.items()}
            snap = C.live.snapshot([k for k in ukeys.values() if k])
            lines.append("LIVE PRICES: " + ", ".join(f"{sym} {_fmt((snap.get(k) or {}).get('ltp'))}" for sym, k in ukeys.items() if k))
        except Exception as exc:
            lines.append(f"LIVE PRICES: unavailable ({exc})")
    return "\n".join(lines)


def offline_reply(context: str) -> str:
    keep = [l for l in context.splitlines() if l.startswith(("Funds", "Journal", "- OPEN", "Debate", "- ", "LIVE"))][:8]
    return ("[Offline mode: add a Gemini key on the server for real answers] Here is what your app shows right now:\n"
            + "\n".join(keep))


@router.post("/assistant/chat")
async def chat(body: ChatIn, request: Request, user: User = Depends(current_user)):
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()
    question = body.messages[-1].content

    def put(e: dict) -> None:
        loop.call_soon_threadsafe(q.put_nowait, e)

    def work() -> None:
        svc = services()
        try:
            ctx = build_context(question, body.page, body.run_id, user.id)
            history = "\n".join(f"{m.role.upper()}: {m.content}" for m in body.messages[-10:])
            prompt = f"{ctx}\n\nCONVERSATION SO FAR:\n{history}\n\nAnswer the last USER message."
            if svc.brains.pool:
                svc.brains.pool.stream(SYSTEM, prompt, "assistant",
                                       lambda e: put(e) if e.get("type") in ("token", "token_reset", "llm_used") else None)
            else:
                text = offline_reply(ctx)
                for i in range(0, len(text), 40):
                    put({"type": "token", "text": text[i : i + 40]})
            put({"type": "done"})
        except LLMUnavailable as exc:
            put({"type": "error", "message": f"Gemini is unavailable right now: {exc}"})
        except Exception as exc:
            put({"type": "error", "message": f"Something went wrong: {exc}"})

    loop.run_in_executor(None, work)

    async def gen():
        while True:
            if await request.is_disconnected():
                break
            try:
                e = await asyncio.wait_for(q.get(), timeout=120)
            except asyncio.TimeoutError:
                yield f"event: error\ndata: {json.dumps({'message': 'timed out'})}\n\n"
                break
            yield f"event: {e['type']}\ndata: {json.dumps(e)}\n\n"
            if e["type"] in ("done", "error"):
                break

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
