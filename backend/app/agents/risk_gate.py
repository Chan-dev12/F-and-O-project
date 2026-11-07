"""Hard risk rules in plain code. No agent can argue past these."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..market.base import IST, today_ist
from ..models import Trade
from ..learning.report import aware


def journal_state(db: Session) -> dict:
    today = today_ist()
    trades = db.scalars(select(Trade)).all()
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
        "net_pnl_today": round(net_today, 0),
        "loss_today": round(loss_today, 0),
        "consecutive_losses_today": streak,
        "open_positions": len(open_trades),
        "open_underlyings": sorted({t.underlying for t in open_trades}),
    }


def check(verified: dict, inputs: dict, journal: dict, s: Settings) -> dict:
    rules = []
    max_loss_budget = inputs["capital"] * inputs["risk_pct"] / 100

    def rule(name: str, ok: bool, detail: str):
        rules.append({"rule": name, "ok": bool(ok), "detail": detail})

    rule("Fits your max loss", verified["max_loss"] <= max_loss_budget + 1,
         f"Rs {verified['max_loss']:,.0f} vs limit Rs {max_loss_budget:,.0f}")
    rr = verified.get("reward_risk") or 0
    rule("Reward-to-risk", rr >= s.min_reward_risk, f"{rr:.2f} vs minimum {s.min_reward_risk}")
    day_limit = inputs["capital"] * s.daily_loss_limit_pct / 100
    rule("Daily loss limit", -journal["net_pnl_today"] < day_limit,
         f"today's P&L Rs {journal['net_pnl_today']:,.0f}, lock at -Rs {day_limit:,.0f}")
    rule("Losing streak lock", journal["consecutive_losses_today"] < s.max_consecutive_losses_per_day,
         f"{journal['consecutive_losses_today']} losses in a row today (lock at {s.max_consecutive_losses_per_day})")
    rule("Open positions", journal["open_positions"] < s.max_open_positions,
         f"{journal['open_positions']} open (max {s.max_open_positions})")
    sym = verified.get("underlying", "")
    rule("No doubling up", sym not in journal["open_underlyings"],
         f"already holding {sym}" if sym in journal["open_underlyings"] else "no open position in this name")
    if verified.get("kind") in ("CE", "PE"):
        dte = verified.get("dte") or 0
        rule("Days to expiry", dte >= s.min_dte, f"{dte} days (minimum {s.min_dte})")
    passed = all(r["ok"] for r in rules)
    return {"passed": passed, "rules": rules, "checked_at": datetime.now(IST).isoformat(timespec="seconds")}
