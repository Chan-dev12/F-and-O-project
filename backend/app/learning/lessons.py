"""Lessons from losses: finds tag patterns where you keep losing and turns them into rules.

Data: closed trades (paper and real) plus the simulated outcome of TAKE decisions you did not
record as trades. For every single tag and every pair "strategy + other tag" it counts trades,
losses and average R. A pattern becomes a lesson when:
  * it happened at least `lesson_min_n` times,
  * the loss rate is at least `lesson_loss_rate` and the average R is negative,
  * and it is clearly worse than your overall loss rate.
Strong patterns become "fatal" lessons. The Betrayer must raise every lesson that matches a new trade.
"""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import Settings
from ..models import Decision, Lesson, Trade, utcnow
from .tags import phrase


def _samples(db: Session, user_id: str | None) -> list[dict]:
    rows = []
    traded_decisions = set()
    for t in db.scalars(select(Trade).where(Trade.status == "closed", Trade.user_id == user_id)).all():
        if t.r_multiple is None:
            continue
        rows.append({"tags": list(t.tags or []), "r": float(t.r_multiple), "source": f"trade_{t.mode}"})
        if t.decision_id:
            traded_decisions.add(t.decision_id)
    q = select(Decision).where(Decision.decision == "TAKE", Decision.outcome_status == "evaluated", Decision.user_id == user_id)
    for d in db.scalars(q).all():
        if d.id in traded_decisions or d.outcome_r is None:
            continue
        rows.append({"tags": list(d.tags or []), "r": float(d.outcome_r), "source": "simulated"})
    return rows


def lesson_text(cond: list[str], n: int, losses: int, avg_r: float) -> str:
    strategy = [c for c in cond if c.startswith("strategy:")]
    others = [c for c in cond if not c.startswith("strategy:")]
    words = " ".join(phrase(c) for c in strategy + others) or "trades"
    return f"Lost {losses} of {n} times {words} (average {avg_r:+.2f}R)."


def mine(db: Session, s: Settings, user_id: str | None = None) -> list[Lesson]:
    """Lessons come only from this user's own trades and scored calls."""
    samples = _samples(db, user_id)
    if not samples:
        return []
    base_loss = sum(1 for x in samples if x["r"] <= 0) / len(samples)
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for x in samples:
        tags = sorted(set(x["tags"]))
        strategy = [t for t in tags if t.startswith("strategy:")]
        for t in tags:
            groups[(t,)].append(x)
        for st in strategy:
            for t in tags:
                if t != st:
                    groups[tuple(sorted((st, t)))].append(x)
        for a, b in combinations([t for t in tags if t.startswith(("override:", "betrayer:"))], 2):
            groups[(a, b)].append(x)

    found: dict[str, dict] = {}
    for cond, items in groups.items():
        n = len(items)
        if n < s.lesson_min_n:
            continue
        losses = sum(1 for x in items if x["r"] <= 0)
        rate = losses / n
        avg_r = sum(x["r"] for x in items) / n
        if rate < s.lesson_loss_rate or avg_r >= 0 or rate < base_loss + 0.15:
            continue
        if len(cond) == 1 and cond[0].startswith(("weekday:", "trend:")) and n < 2 * s.lesson_min_n:
            continue  # weak single-tag patterns need more evidence
        severity = "fatal" if (n >= s.lesson_fatal_n and rate >= s.lesson_fatal_loss_rate and avg_r <= -0.5) else "major"
        sources: dict[str, int] = defaultdict(int)
        for x in items:
            sources[x["source"]] += 1
        found["|".join(cond)] = {"condition": list(cond), "n": n, "losses": losses, "loss_rate": round(rate, 3),
                                 "avg_r": round(avg_r, 3), "severity": severity, "sources": dict(sources),
                                 "ids": frozenset(id(x) for x in items)}
    # drop a pair lesson when its single-tag parent covers exactly the same trades
    for key, item in list(found.items()):
        if len(item["condition"]) == 2:
            for t in item["condition"]:
                parent = found.get(t)
                if parent and parent["ids"] == item["ids"]:
                    found.pop(key, None)
                    break

    existing = {l.key: l for l in db.scalars(select(Lesson).where(Lesson.user_id == user_id)).all()}
    keep = set()
    for cond_key, item in sorted(found.items(), key=lambda kv: -(kv[1]["loss_rate"] * kv[1]["n"]))[:30]:
        key = f"{user_id}:{cond_key}"[:160]
        keep.add(key)
        text = lesson_text(item["condition"], item["n"], item["losses"], item["avg_r"])
        row = existing.get(key)
        if row is None:
            row = Lesson(key=key, condition=item["condition"], text=text, user_id=user_id)
            db.add(row)
        row.text, row.n, row.losses = text, item["n"], item["losses"]
        row.loss_rate, row.avg_r, row.severity = item["loss_rate"], item["avg_r"], item["severity"]
        row.sources, row.active, row.updated_at = item["sources"], True, utcnow()
    for key, row in existing.items():
        if key not in keep:
            row.active = False
    db.commit()
    return db.scalars(select(Lesson).where(Lesson.active.is_(True), Lesson.user_id == user_id)).all()


def matching(db: Session, tags: list[str], user_id: str | None = None) -> list[dict]:
    tagset = set(tags)
    out = []
    for l in db.scalars(select(Lesson).where(Lesson.active.is_(True), Lesson.muted.is_(False), Lesson.user_id == user_id)).all():
        if set(l.condition) <= tagset:
            out.append({"id": l.id, "key": l.key, "text": l.text, "n": l.n, "loss_rate": l.loss_rate,
                        "avg_r": l.avg_r, "severity": l.severity, "condition": l.condition})
    return out


def mark_triggered(db: Session, lesson_ids: list[str]) -> None:
    for l in db.scalars(select(Lesson).where(Lesson.id.in_(lesson_ids))).all():
        l.times_triggered += 1
    db.commit()
