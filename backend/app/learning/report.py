"""Weekly report: your results, whether the Judge and Betrayer earn their keep, and which strategies work.

Definitions
* Win rate / average R  - closed trades (paper and real) that were opened during the week.
* Judge lift            - average R of TAKE calls minus average R of every proposal the Judge saw
                          (simulated outcomes). Positive = the Judge picks better than taking everything.
* Skip saves            - share of SKIP calls whose simulated outcome was a loss.
* Betrayer accuracy     - when the Betrayer raised a fatal objection, how often the trade would have lost.
* Strategies            - per setup: proposals, wins, average R this week and all time.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..market.base import IST, today_ist
from ..models import Decision, Lesson, Trade


def aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def week_bounds(week_start: date | None) -> tuple[date, datetime, datetime]:
    d = week_start or today_ist()
    monday = d - timedelta(days=d.weekday())
    start = datetime.combine(monday, time(0, 0), IST)
    return monday, start, start + timedelta(days=7)


def _avg(xs):
    return round(sum(xs) / len(xs), 3) if xs else None


def _rate(xs):
    return round(sum(1 for x in xs if x > 0) / len(xs), 3) if xs else None


def _monday(dt: datetime) -> date:
    d = aware(dt).astimezone(IST).date()
    return d - timedelta(days=d.weekday())


def build(db: Session, week_start: date | None = None, user_id: str | None = None, overall: bool = False) -> dict:
    """One week's report, or with overall=True the same report over every trade and call so far (plus a week-by-week table)."""
    all_trades = db.scalars(select(Trade).where(Trade.user_id == user_id)).all()
    decisions_all = db.scalars(select(Decision).where(Decision.user_id == user_id)).all()
    if overall:
        firsts = [aware(x.created_at) for x in [*all_trades, *decisions_all] if x.created_at]
        start = min(firsts) if firsts else datetime.combine(today_ist(), time(0, 0), IST)
        monday, end = _monday(start), datetime.now(timezone.utc) + timedelta(days=1)
    else:
        monday, start, end = week_bounds(week_start)
    trades = [t for t in all_trades if start <= aware(t.created_at) < end]
    closed = [t for t in trades if t.status == "closed" and t.r_multiple is not None]
    rs = [t.r_multiple for t in closed]
    week = [d for d in decisions_all if start <= aware(d.created_at) < end]
    scored = [d for d in week if d.outcome_status == "evaluated" and d.outcome_r is not None]
    proposals = [d for d in scored if d.decision in ("TAKE", "WAIT", "SKIP")]
    take = [d.outcome_r for d in proposals if d.decision == "TAKE"]
    skip = [d.outcome_r for d in proposals if d.decision == "SKIP"]
    all_prop = [d.outcome_r for d in proposals]
    fatal = [d.outcome_r for d in proposals if d.fatal_objections > 0]
    no_fatal = [d.outcome_r for d in proposals if d.fatal_objections == 0]

    by_cat: dict[str, list[float]] = defaultdict(list)
    for d in proposals:
        for o in d.objections or []:
            if o.get("severity") in ("fatal", "major"):
                by_cat[o.get("category", "other")].append(d.outcome_r)
    betrayer_cats = [{"category": c, "raised": len(v), "right": sum(1 for r in v if r <= 0),
                      "accuracy": round(sum(1 for r in v if r <= 0) / len(v), 3)} for c, v in sorted(by_cat.items())]

    setups: dict[str, dict] = {}
    all_scored = [d for d in decisions_all if d.outcome_status == "evaluated" and d.outcome_r is not None and d.setup_id]
    for d in all_scored:
        row = setups.setdefault(d.setup_id, {"setup_id": d.setup_id, "week_n": 0, "week_r": [], "all_n": 0, "all_r": [], "taken": 0})
        row["all_n"] += 1
        row["all_r"].append(d.outcome_r)
        if start <= aware(d.created_at) < end:
            row["week_n"] += 1
            row["week_r"].append(d.outcome_r)
            row["taken"] += int(d.decision == "TAKE")
    setup_rows = []
    for row in setups.values():
        all_avg = _avg(row["all_r"])
        status = "insufficient data" if row["all_n"] < 5 else ("working" if (all_avg or 0) > 0 else "not working")
        setup_rows.append({"setup_id": row["setup_id"], "week_proposals": row["week_n"], "week_avg_r": _avg(row["week_r"]),
                           "week_win_rate": _rate(row["week_r"]), "taken": row["taken"], "all_proposals": row["all_n"],
                           "all_avg_r": all_avg, "all_win_rate": _rate(row["all_r"]), "status": status})
    setup_rows.sort(key=lambda r: -(r["all_avg_r"] or -9))

    buckets = []
    for lo in (0.0, 0.3, 0.45, 0.6, 0.75):
        hi = lo + (0.3 if lo == 0 else 0.15) if lo < 0.75 else 1.01
        xs = [d for d in decisions_all if d.decision == "TAKE" and d.confidence is not None and d.outcome_r is not None
              and lo <= d.confidence < hi]
        if xs:
            buckets.append({"bucket": f"{lo:.0%}-{min(hi, 1):.0%}", "n": len(xs),
                            "predicted": round(sum(d.confidence for d in xs) / len(xs), 3),
                            "actual": round(sum(1 for d in xs if d.outcome_r > 0) / len(xs), 3)})

    overrides = [t for t in closed if t.overrode_verdict]
    lessons_new = [l for l in db.scalars(select(Lesson).where(Lesson.active.is_(True), Lesson.user_id == user_id)).all() if start <= aware(l.first_seen) < end]
    equity, cum = [], 0.0
    for t in sorted(closed, key=lambda t: aware(t.exit_time or t.created_at)):
        cum += t.r_multiple
        equity.append({"at": aware(t.exit_time or t.created_at).astimezone(IST).isoformat(timespec="minutes"),
                       "r": round(t.r_multiple, 3), "cum_r": round(cum, 3), "contract": t.contract})

    lift = round(_avg(take) - _avg(all_prop), 3) if take and all_prop else None
    insights = []
    if lift is not None:
        insights.append(f"The Judge's TAKE calls averaged {_avg(take):+.2f}R vs {_avg(all_prop):+.2f}R for every proposal "
                        f"({'+' if lift >= 0 else ''}{lift:.2f}R lift).")
    if skip:
        insights.append(f"{sum(1 for r in skip if r <= 0)} of {len(skip)} skipped trades would have lost money.")
    if fatal:
        insights.append(f"When the Betrayer raised a fatal objection, {sum(1 for r in fatal if r <= 0)} of {len(fatal)} trades would have lost.")
    if overrides:
        insights.append(f"You overrode the Judge {len(overrides)} time(s); average {_avg([t.r_multiple for t in overrides]):+.2f}R.")
    for row in setup_rows[:1]:
        if row["status"] == "working":
            from .tags import phrase
            name = phrase(f"setup:{row['setup_id']}").removeprefix("with the ").removesuffix(" setup")
            insights.append(f"Best strategy so far: {name} ({row['all_avg_r']:+.2f}R over {row['all_proposals']} calls).")
    if not insights:
        insights.append(f"Not enough scored trades {'yet' if overall else 'this week yet'}. Outcomes are scored after each holding period ends.")

    by_week = []
    if overall:  # one row per week, newest first, for weeks that had any trade or call
        weeks: dict[date, dict] = {}
        for t in closed:
            w = weeks.setdefault(_monday(t.created_at), {"r": [], "pnl": 0.0, "calls": 0, "taken": 0})
            w["r"].append(t.r_multiple)
            w["pnl"] += t.pnl or 0
        for d in decisions_all:
            w = weeks.setdefault(_monday(d.created_at), {"r": [], "pnl": 0.0, "calls": 0, "taken": 0})
            w["calls"] += 1
            w["taken"] += int(d.decision == "TAKE")
        by_week = [{"week_start": k.isoformat(), "trades": len(v["r"]), "win_rate": _rate(v["r"]), "avg_r": _avg(v["r"]),
                    "total_r": round(sum(v["r"]), 3), "pnl": round(v["pnl"], 0), "calls": v["calls"], "taken": v["taken"]}
                   for k, v in sorted(weeks.items(), reverse=True)]

    return {
        "period": "overall" if overall else "week",
        "week_start": monday.isoformat(),
        "week_end": (today_ist() if overall else monday + timedelta(days=6)).isoformat(),
        "by_week": by_week,
        "trades": {"count": len(trades), "closed": len(closed), "open": len(trades) - len(closed),
                   "real": sum(1 for t in closed if t.mode == "real"), "paper": sum(1 for t in closed if t.mode == "paper"),
                   "wins": sum(1 for r in rs if r > 0), "losses": sum(1 for r in rs if r <= 0), "win_rate": _rate(rs),
                   "avg_r": _avg(rs), "total_r": round(sum(rs), 3) if rs else 0.0,
                   "pnl": round(sum(t.pnl or 0 for t in closed), 0), "best_r": max(rs) if rs else None, "worst_r": min(rs) if rs else None},
        "decisions": {k: sum(1 for d in week if d.decision == k) for k in ("TAKE", "WAIT", "SKIP", "NO_SETUP")} | {"total": len(week),
                      "scored": len(scored)},
        "judge": {"take_avg_r": _avg(take), "all_avg_r": _avg(all_prop), "lift_r": lift, "n_take": len(take),
                  "n_all": len(all_prop), "skip_n": len(skip),
                  "skip_saved_rate": round(sum(1 for r in skip if r <= 0) / len(skip), 3) if skip else None},
        "betrayer": {"fatal_raised": len(fatal), "fatal_right": sum(1 for r in fatal if r <= 0),
                     "accuracy": round(sum(1 for r in fatal if r <= 0) / len(fatal), 3) if fatal else None,
                     "no_fatal_loss_rate": round(sum(1 for r in no_fatal if r <= 0) / len(no_fatal), 3) if no_fatal else None,
                     "by_category": betrayer_cats},
        "setups": setup_rows,
        "calibration": buckets,
        "equity": equity,
        "discipline": {"overrides": len(overrides), "override_avg_r": _avg([t.r_multiple for t in overrides])},
        "lessons_new": [{"text": l.text, "severity": l.severity} for l in lessons_new],
        "lessons_active": db.query(Lesson).filter(Lesson.active.is_(True), Lesson.user_id == user_id).count(),
        "insights": insights,
    }
