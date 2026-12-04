"""Hard risk rules in plain code. No agent can argue past these.

Per trade: max loss, reward:risk (or probability of profit for credit spreads), worst case on a gap,
days to expiry. Per portfolio: daily loss lock (journal AND your live broker P&L), losing streak,
open positions, portfolio heat (total open risk), no doubling up. Per clock: no new entries in the
first minutes of the session or late in the day.
"""

from __future__ import annotations

from datetime import datetime, time

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..market.base import IST, now_ist, today_ist
from ..market.broker import strategy_sign
from ..models import Trade
from ..learning.report import aware


def trade_open_risk(t: Trade) -> float:
    """Rupees lost if this open trade hits its stop now (no stop: premium for options, 5% for the rest)."""
    qty = t.lots * t.lot_size
    if t.stop:
        return max(strategy_sign(t.strategy) * (t.entry_price - t.stop), 0.0) * qty
    return t.entry_price * qty * (1.0 if t.strategy in ("BUY_CE", "BUY_PE") else 0.05)


def market_session(now: datetime | None = None) -> dict:
    now = (now or now_ist()).astimezone(IST)
    open_t, close_t = time(9, 15), time(15, 30)
    is_open = now.weekday() < 5 and open_t <= now.time() < close_t
    minutes = (now.hour * 60 + now.minute) - (9 * 60 + 15)
    return {"open": is_open, "minutes_since_open": minutes if is_open else None, "now": now.isoformat(timespec="minutes")}


def journal_state(db: Session, user_id: str | None = None) -> dict:
    today = today_ist()
    trades = db.scalars(select(Trade).where(Trade.user_id == user_id)).all()
    closed_today = sorted(
        [t for t in trades if t.status == "closed" and t.exit_time and aware(t.exit_time).astimezone(IST).date() == today],
        key=lambda t: aware(t.exit_time),
    )
    loss_today = -sum(min(t.pnl or 0, 0) for t in closed_today)
    net_today = sum(t.pnl or 0 for t in closed_today)
    streak = 0
    for t in reversed(closed_today):
        if (t.pnl or 0) < 0:
            streak += 1
        else:
            break
    open_trades = [t for t in trades if t.status == "open"]
    return {
        "open_risk": round(sum(trade_open_risk(t) for t in open_trades), 0),
        "net_pnl_today": round(net_today, 0),
        "loss_today": round(loss_today, 0),
        "consecutive_losses_today": streak,
        "open_positions": len(open_trades),
        "open_underlyings": sorted({t.underlying for t in open_trades}),
    }


def check(verified: dict, inputs: dict, journal: dict, s: Settings, broker: dict | None = None,
          now: datetime | None = None) -> dict:
    rules = []
    capital = inputs["capital"]
    max_loss_budget = capital * inputs["risk_pct"] / 100

    def rule(name: str, ok: bool, detail: str):
        rules.append({"rule": name, "ok": bool(ok), "detail": detail})

    rule("Fits your max loss", verified["max_loss"] <= max_loss_budget + 1,
         f"Rs {verified['max_loss']:,.0f} vs limit Rs {max_loss_budget:,.0f}")
    rr = verified.get("reward_risk") or 0
    if verified.get("credit"):  # credit spreads win often and small: judged on odds, not reward:risk
        rule("Reward-to-risk (credit spread)", rr >= s.credit_min_reward_risk, f"{rr:.2f} vs minimum {s.credit_min_reward_risk}")
        pop = verified.get("pop") or 0
        rule("Probability of profit", pop >= s.credit_min_pop, f"{pop:.0%} historically vs minimum {s.credit_min_pop:.0%}")
    else:
        rule("Reward-to-risk", rr >= s.min_reward_risk, f"{rr:.2f} vs minimum {s.min_reward_risk}")
    worst = verified.get("worst_case_loss")
    if worst:
        cap = capital * s.max_worst_case_pct / 100
        rule("Worst case (gap or expiry)", worst <= cap + 1, f"Rs {worst:,.0f} if it goes to zero/max loss vs limit Rs {cap:,.0f}")
    heat_cap = capital * s.max_portfolio_heat_pct / 100
    open_risk = journal.get("open_risk", 0) or 0
    rule("Portfolio heat", open_risk + verified["max_loss"] <= heat_cap + 1,
         f"open risk Rs {open_risk:,.0f} + this trade Rs {verified['max_loss']:,.0f} vs limit Rs {heat_cap:,.0f}")
    day_limit = capital * s.daily_loss_limit_pct / 100
    rule("Daily loss limit", -journal["net_pnl_today"] < day_limit,
         f"today's P&L Rs {journal['net_pnl_today']:,.0f}, lock at -Rs {day_limit:,.0f}")
    rule("Losing streak lock", journal["consecutive_losses_today"] < s.max_consecutive_losses_per_day,
         f"{journal['consecutive_losses_today']} losses in a row today (lock at {s.max_consecutive_losses_per_day})")
    rule("Open positions", journal["open_positions"] < s.max_open_positions,
         f"{journal['open_positions']} open (max {s.max_open_positions})")
    sym = verified.get("underlying", "")
    rule("No doubling up", sym not in journal["open_underlyings"],
         f"already holding {sym}" if sym in journal["open_underlyings"] else "no open position in this name")
    if verified.get("kind") in ("CE", "PE", "SPREAD"):
        dte = verified.get("dte") or 0
        rule("Days to expiry", dte >= s.min_dte, f"{dte} days (minimum {s.min_dte})")
    if broker and broker.get("live"):
        f = broker.get("funds")
        if f:
            mtm = (f.get("m2m_realized") or 0) + (f.get("m2m_unrealized") or 0)
            rule("Broker P&L today (live)", -mtm < day_limit, f"Angel One shows Rs {mtm:,.0f} today, lock at -Rs {day_limit:,.0f}")
            cash = f.get("available_cash") or 0
            need = verified.get("capital_used") or 0
            rule("Funds in your account", cash >= need, f"Rs {cash:,.0f} available vs Rs {need:,.0f} needed")
        else:
            rule("Broker account reachable", False, broker.get("error") or "could not read funds")
    if s.data_mode != "demo":
        sess = market_session(now)
        if sess["open"]:
            m = sess["minutes_since_open"]
            rule("Not in the opening rush", m >= s.avoid_first_minutes,
                 f"{m} min after the open (wait {s.avoid_first_minutes} min for prices to settle)")
            hh, mm = (int(x) for x in s.no_new_trades_after.split(":"))
            late = (sess["minutes_since_open"] + 9 * 60 + 15) >= hh * 60 + mm
            rule("Not too late in the day", not late, f"no new entries after {s.no_new_trades_after}")
    passed = all(r["ok"] for r in rules)
    return {"passed": passed, "rules": rules, "checked_at": datetime.now(IST).isoformat(timespec="seconds")}
