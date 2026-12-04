"""Demo mode only: six weeks of simulated history so Lessons and the Weekly report can be explored.

The pattern is deliberate: buying calls the day before results mostly loses, so the lessons
engine should discover exactly that rule.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Decision, Trade
from . import lessons as lessons_mod

SETUPS = ["setup.breakout_20d.long", "setup.ema_cross.long", "setup.rsi_reversal.long",
          "setup.macd_trend.short", "setup.supertrend_flip.short", "setup.squeeze_breakout.long"]
SYMBOLS = ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "NIFTY", "TCS", "AXISBANK"]


def seed(db: Session, _md=None, user_id: str | None = None) -> dict:
    rng = random.Random(42)
    now = datetime.now(timezone.utc)
    made_d = made_t = 0
    for i in range(70):
        created = now - timedelta(days=rng.uniform(1, 42), hours=rng.uniform(0, 5))
        setup = rng.choice(SETUPS)
        long_ = setup.endswith("long")
        strategy = rng.choice(["BUY_CE", "BUY_STOCK"]) if long_ else "BUY_PE"
        sym = rng.choice(SYMBOLS)
        tags = [f"strategy:{strategy}", f"setup:{setup}", f"grade:{rng.choice('ABBC')}",
                f"trend:{rng.choice(['uptrend', 'sideways', 'downtrend'])}"]
        results_tomorrow = strategy == "BUY_CE" and rng.random() < 0.35
        if results_tomorrow:
            tags += ["event:results_in_hold", "event:results_next_day"]
        if strategy in ("BUY_CE", "BUY_PE"):
            tags.append(rng.choice(["dte:4-7", "dte:8-20", "dte:0-3"]))
            if rng.random() < 0.3:
                tags.append("iv:rich")
        edge = {"setup.breakout_20d.long": 0.35, "setup.ema_cross.long": 0.15, "setup.rsi_reversal.long": -0.25,
                "setup.macd_trend.short": 0.1, "setup.supertrend_flip.short": -0.1, "setup.squeeze_breakout.long": 0.2}[setup]
        p_win = 0.42 + edge * 0.4 - (0.32 if results_tomorrow else 0) - (0.12 if "iv:rich" in tags else 0)
        win = rng.random() < p_win
        r = round(rng.uniform(0.8, 2.0) if win else rng.uniform(-1.0, -0.3), 3)
        fatal = 1 if (results_tomorrow and rng.random() < 0.8) or rng.random() < 0.12 else 0
        cats = ["event"] if results_tomorrow else [rng.choice(["time_decay", "volatility", "trend", "evidence"])]
        decision = "SKIP" if fatal else rng.choice(["TAKE", "TAKE", "WAIT"])
        conf = round(min(max(p_win + rng.uniform(-0.1, 0.1), 0.2), 0.8), 3)
        entry = round(rng.uniform(40, 220), 2) if strategy != "BUY_STOCK" else round(rng.uniform(400, 3000), 2)
        stop = round(entry * (0.7 if strategy != "BUY_STOCK" else 0.97), 2)
        target = round(entry + 2 * (entry - stop), 2)
        d = Decision(
            user_id=user_id, created_at=created, underlying=sym, instrument_key=f"DEMO|SEED{i}", contract=f"{sym} demo contract {i}",
            strategy=strategy, direction="long" if strategy != "BUY_PE" else "short", setup_id=setup, decision=decision,
            entry=entry, stop=stop, target=target, time_stop_days=3, lots=1, lot_size=250 if strategy != "BUY_STOCK" else 20,
            max_loss=round((entry - stop) * 250, 0), reward_risk=2.0, confidence=conf, tags=sorted(set(tags)),
            fatal_objections=fatal, objections=[{"id": "O1", "severity": "fatal" if fatal else "major", "category": cats[0],
                                                 "claim": "seeded objection"}],
            verdict={"decision": decision, "summary": "seeded demo decision", "unresolved_fatal": fatal},
            outcome_status="evaluated", outcome_r=r, outcome_detail={"reason": "seeded"}, evaluated_at=created + timedelta(days=4),
        )
        db.add(d)
        db.flush()
        made_d += 1
        if decision == "TAKE" or (results_tomorrow and rng.random() < 0.6):
            qty = d.lot_size
            t = Trade(user_id=user_id, decision_id=d.id, created_at=created + timedelta(minutes=10), underlying=sym, instrument_key=d.instrument_key,
                      contract=d.contract, strategy=strategy, setup_id=setup, mode=rng.choice(["paper", "paper", "real"]),
                      entry_price=entry, entry_time=created, lots=1, lot_size=qty, stop=stop, target=target,
                      exit_price=round(entry + r * (entry - stop), 2), exit_time=created + timedelta(days=rng.uniform(0.5, 3)),
                      exit_reason="target" if r > 1 else ("stop" if r <= -0.9 else "time"), status="closed",
                      charges=60.0, pnl=round(r * (entry - stop) * qty - 60, 2), r_multiple=r,
                      tags=sorted(set(tags + ([f"override:judge_{decision.lower()}"] if decision != "TAKE" else []))),
                      overrode_verdict=decision if decision != "TAKE" else None, notes="demo seed")
            db.add(t)
            made_t += 1
    db.commit()
    active = lessons_mod.mine(db, get_settings(), user_id)
    return {"decisions": made_d, "trades": made_t, "lessons": [l.text for l in active]}
