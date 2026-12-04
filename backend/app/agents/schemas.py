"""Structured outputs every agent must return (validated with Pydantic)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Evidence(BaseModel):
    test_id: str = Field(description="Exact test_id from the report, e.g. setup.breakout_20d.long")
    metric: str = Field(description="Exact metric name, e.g. oos_avg_r")
    value: float
    note: str = ""


class Thesis(BaseModel):
    decision: Literal["PROPOSE", "NO_SETUP"]
    instrument_key: str | None = None
    strategy: Literal["BUY_CE", "BUY_PE", "LONG_FUT", "SHORT_FUT", "BUY_STOCK", "BULL_CALL_SPREAD",
                      "BEAR_PUT_SPREAD", "BULL_PUT_SPREAD", "BEAR_CALL_SPREAD"] | None = None
    setup_id: str | None = Field(default=None, description="test_id of the main active setup")
    entry_price: float | None = None
    entry_zone_low: float | None = None
    entry_zone_high: float | None = None
    stop_price: float | None = None
    target_price: float | None = None
    time_stop_days: int | None = None
    why_this_trade: list[str] = Field(default_factory=list)
    why_now: str = ""
    invalidation: str = ""
    win_probability: float = Field(default=0.4, ge=0, le=1)
    evidence: list[Evidence] = Field(default_factory=list)
    no_setup_reason: str = ""


class Objection(BaseModel):
    id: str = Field(description="O1, O2, ...")
    severity: Literal["fatal", "major", "minor"]
    category: Literal["event", "volatility", "time_decay", "liquidity", "trend", "evidence", "lesson",
                      "sizing", "correlation", "live_price", "open_interest", "other"] = "other"
    claim: str
    evidence: list[Evidence] = Field(default_factory=list)
    lesson_key: str | None = None


class BetrayerOutput(BaseModel):
    objections: list[Objection] = Field(default_factory=list)
    pre_mortem: str = ""


class RebuttalItem(BaseModel):
    objection_id: str
    response: str
    concede: bool = False


class RebuttalOutput(BaseModel):
    items: list[RebuttalItem] = Field(default_factory=list)


class Ruling(BaseModel):
    objection_id: str
    status: Literal["resolved", "unresolved"]
    reason: str = ""


class Scores(BaseModel):
    evidence: int = Field(default=3, ge=1, le=5)
    timing: int = Field(default=3, ge=1, le=5)
    risk_reward: int = Field(default=3, ge=1, le=5)
    objection_weight: int = Field(default=3, ge=1, le=5, description="5 = objections are weak")


class Verdict(BaseModel):
    decision: Literal["TAKE", "WAIT", "SKIP"]
    rulings: list[Ruling] = Field(default_factory=list)
    scores: Scores = Field(default_factory=Scores)
    confidence: float = Field(default=0.4, ge=0, le=1)
    wait_trigger: str | None = None
    summary: str = ""
    top_risk: str = ""


class WhatIf(BaseModel):
    hold_days: int | None = None
    risk_pct: float | None = None
    stop_pct: float | None = None
    target_r: float | None = None
    capital: float | None = None
