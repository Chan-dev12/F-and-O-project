"""Database tables.

runs / run_events  - each analysis run and every event streamed to the browser
decisions          - every candidate the agents judged (TAKE / WAIT / SKIP / NO_SETUP)
trades             - trades you actually recorded (paper or real)
lessons            - repeated mistakes mined from the journal; the Betrayer checks them
calendar_events    - results dates, RBI policy, etc. that you add
weekly_reports     - cached weekly report snapshots
iv_history         - daily ATM IV per underlying (builds IV percentile over time)
alerts             - stop / target / trailing-stop / WAIT-trigger alerts from the trade manager
broker_orders      - orders sent to Angel One (or paper-recorded) after you confirmed them
news_items         - web headlines (India and world) with their likely market impact
budget_changes     - budget edits made while a debate is running
watch_ideas        - auto-watch: contracts picked each morning with an entry price to wait for
autopilot_days     - autopilot: the capital, stop loss % and target % you set for each day
autopilot_calls    - autopilot: calls picked for a day, their chart and AI checks, and the trade or order
autopilot_events   - autopilot: activity log (picks, chart signals, reviews, orders, exits, guardrails)
market_wraps       - the daily market wrap: facts, the write-up, and when it went to Telegram
users              - logins; every row above that belongs to a person carries user_id
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex[:16]


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # owner
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued|running|paused|completed|failed
    inputs: Mapped[dict] = mapped_column(JSON, default=dict)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    interrupt: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    pause_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    data_mode: Mapped[str] = mapped_column(String(16), default="demo")
    llm_mode: Mapped[str] = mapped_column(String(16), default="offline")


class RunEvent(Base):
    __tablename__ = "run_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    type: Mapped[str] = mapped_column(String(32))
    agent: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)


class Decision(Base):
    __tablename__ = "decisions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # owner
    run_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("runs.id", ondelete="SET NULL"), index=True, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    underlying: Mapped[str] = mapped_column(String(32))
    instrument_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contract: Mapped[str | None] = mapped_column(String(96), nullable=True)
    strategy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    direction: Mapped[str | None] = mapped_column(String(8), nullable=True)
    setup_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision: Mapped[str] = mapped_column(String(16))  # TAKE|WAIT|SKIP|NO_SETUP
    decided_by: Mapped[str] = mapped_column(String(16), default="judge")  # judge|gate|verifier|decision_maker
    entry: Mapped[float | None] = mapped_column(Float, nullable=True)
    stop: Mapped[float | None] = mapped_column(Float, nullable=True)
    target: Mapped[float | None] = mapped_column(Float, nullable=True)
    time_stop_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lots: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lot_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    capital_used: Mapped[float | None] = mapped_column(Float, nullable=True)
    reward_risk: Mapped[float | None] = mapped_column(Float, nullable=True)
    expected_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    fatal_objections: Mapped[int] = mapped_column(Integer, default=0)
    objections: Mapped[list] = mapped_column(JSON, default=list)
    thesis: Mapped[dict] = mapped_column(JSON, default=dict)
    verdict: Mapped[dict] = mapped_column(JSON, default=dict)
    qa_log: Mapped[list] = mapped_column(JSON, default=list)
    outcome_status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|evaluated|unavailable|na
    outcome_r: Mapped[float | None] = mapped_column(Float, nullable=True)
    outcome_detail: Mapped[dict] = mapped_column(JSON, default=dict)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Trade(Base):
    __tablename__ = "trades"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # owner
    decision_id: Mapped[str | None] = mapped_column(String(32), ForeignKey("decisions.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    underlying: Mapped[str] = mapped_column(String(32))
    instrument_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contract: Mapped[str] = mapped_column(String(96))
    strategy: Mapped[str] = mapped_column(String(16))
    setup_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mode: Mapped[str] = mapped_column(String(8), default="paper")  # paper|real
    entry_price: Mapped[float] = mapped_column(Float)
    entry_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lots: Mapped[int] = mapped_column(Integer)
    lot_size: Mapped[int] = mapped_column(Integer)
    stop: Mapped[float | None] = mapped_column(Float, nullable=True)
    target: Mapped[float | None] = mapped_column(Float, nullable=True)
    time_stop_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    time_stop_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # intraday exit time
    exit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    exit_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(8), default="open")  # open|closed
    charges: Mapped[float] = mapped_column(Float, default=0.0)
    pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    r_multiple: Mapped[float | None] = mapped_column(Float, nullable=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    overrode_verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)  # judge verdict you overrode
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class Lesson(Base):
    __tablename__ = "lessons"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # owner
    key: Mapped[str] = mapped_column(String(160), unique=True)
    condition: Mapped[list] = mapped_column(JSON, default=list)
    text: Mapped[str] = mapped_column(Text)
    n: Mapped[int] = mapped_column(Integer, default=0)
    losses: Mapped[int] = mapped_column(Integer, default=0)
    loss_rate: Mapped[float] = mapped_column(Float, default=0.0)
    avg_r: Mapped[float] = mapped_column(Float, default=0.0)
    severity: Mapped[str] = mapped_column(String(8), default="major")  # major|fatal
    sources: Mapped[dict] = mapped_column(JSON, default=dict)  # counts by source (trade/simulated)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    muted: Mapped[bool] = mapped_column(Boolean, default=False)
    times_triggered: Mapped[int] = mapped_column(Integer, default=0)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CalendarEvent(Base):
    __tablename__ = "calendar_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), default="*")  # "*" = market-wide (RBI, Fed, Budget)
    date: Mapped[date] = mapped_column(Date, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # results|dividend|rbi|fed|budget|expiry|other
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)


class WeeklyReport(Base):
    __tablename__ = "weekly_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    week_start: Mapped[date] = mapped_column(Date, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    data: Mapped[dict] = mapped_column(JSON, default=dict)


class IVHistory(Base):
    __tablename__ = "iv_history"
    __table_args__ = (UniqueConstraint("day", "underlying", name="uq_iv_day_underlying"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    underlying: Mapped[str] = mapped_column(String(32), index=True)
    atm_iv: Mapped[float] = mapped_column(Float)


class Alert(Base):
    """Things the trade manager wants you to know (stop hit, target hit, move stop, WAIT trigger...)."""

    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # owner
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    key: Mapped[str] = mapped_column(String(120), unique=True)  # de-duplicates repeat alerts
    kind: Mapped[str] = mapped_column(String(16))  # stop|target|trail|time|wait|dayloss|order|info
    level: Mapped[str] = mapped_column(String(8), default="info")  # info|warn|danger|good
    title: Mapped[str] = mapped_column(String(160))
    message: Mapped[str] = mapped_column(Text, default="")
    trade_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decision_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    telegram: Mapped[str] = mapped_column(String(8), default="off")  # off|sent|failed
    read: Mapped[bool] = mapped_column(Boolean, default=False)


class BrokerOrder(Base):
    """Every order the app sent (or paper-recorded) after you confirmed it."""

    __tablename__ = "broker_orders"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)  # owner
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    decision_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    trade_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    broker: Mapped[str] = mapped_column(String(16))
    paper: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(16))  # placed|failed
    legs: Mapped[list] = mapped_column(JSON, default=list)
    order_ids: Mapped[list] = mapped_column(JSON, default=list)
    gtt_ids: Mapped[list] = mapped_column(JSON, default=list)
    message: Mapped[str] = mapped_column(Text, default="")
    raw: Mapped[list] = mapped_column(JSON, default=list)


class NewsItem(Base):
    """A web headline (India or world) classified for its likely market impact."""

    __tablename__ = "news_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(40), unique=True)  # hash of the normalised headline
    title: Mapped[str] = mapped_column(String(300))
    link: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(80), default="")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    region: Mapped[str] = mapped_column(String(8), default="india")  # india|world|stock
    query: Mapped[str] = mapped_column(String(80), default="")
    impact: Mapped[str] = mapped_column(String(8), default="low")  # high|medium|low|none
    direction: Mapped[str] = mapped_column(String(8), default="unclear")  # bullish|bearish|mixed|unclear
    kind: Mapped[str] = mapped_column(String(16), default="other")
    scope: Mapped[str] = mapped_column(String(8), default="market")  # market|sector|stock
    symbols: Mapped[list] = mapped_column(JSON, default=list)
    event_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    why: Mapped[str] = mapped_column(String(200), default="")
    classified_by: Mapped[str] = mapped_column(String(8), default="rules")  # gemini|rules


class BudgetChange(Base):
    """A budget edit made while a debate is running; applied before the next agent turn."""

    __tablename__ = "budget_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(32), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    inputs: Mapped[dict] = mapped_column(JSON, default=dict)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class User(Base):
    """A person who can log in. Each user has their own debates, journal, lessons, alerts and broker keys."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Angel One keys, encrypted with SECRET_KEY (never returned by the API)
    angel_api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    angel_client_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    angel_mpin: Mapped[str | None] = mapped_column(Text, nullable=True)
    angel_totp_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    orders_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    telegram_chat_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    momentum_alerts: Mapped[bool] = mapped_column(Boolean, default=True)  # premium-spike and opening alerts
    auto_watch: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {"on", capital, risk_pct, target_r, hold_days, ...}
    autopilot: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # {"on", "mode", "paused", limits, kinds, symbols}
    wrap_telegram: Mapped[bool] = mapped_column(Boolean, default=True)  # send me the daily market wrap on Telegram


class MarketNote(Base):
    """Small shared market values, e.g. the last GIFT Nifty level."""

    __tablename__ = "market_notes"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WatchIdea(Base):
    """A contract the auto-watch picked: alert when its premium touches the entry price."""

    __tablename__ = "watch_ideas"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    symbol: Mapped[str] = mapped_column(String(32))
    instrument_key: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(8))
    strike: Mapped[float | None] = mapped_column(Float, nullable=True)
    expiry: Mapped[str | None] = mapped_column(String(10), nullable=True)
    lot_size: Mapped[int] = mapped_column(Integer, default=1)
    lots: Mapped[int] = mapped_column(Integer, default=1)
    price_at_pick: Mapped[float] = mapped_column(Float)
    entry: Mapped[float] = mapped_column(Float)          # buy when the premium touches this
    entry_high: Mapped[float] = mapped_column(Float)     # ...up to this
    stop: Mapped[float] = mapped_column(Float)
    target: Mapped[float] = mapped_column(Float)
    p_target: Mapped[float] = mapped_column(Float, default=0.0)
    exit_by: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="watching")  # watching|triggered|expired|missed
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    triggered_price: Mapped[float | None] = mapped_column(Float, nullable=True)


class AutopilotDay(Base):
    """Today's numbers for the autopilot. No row for a day = the autopilot skips that day."""

    __tablename__ = "autopilot_days"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    capital: Mapped[float] = mapped_column(Float)
    sl_pct: Mapped[float] = mapped_column(Float)       # stop loss, % of capital (max loss per trade)
    target_pct: Mapped[float] = mapped_column(Float)   # target, % of capital (profit per trade)
    hold_days: Mapped[int] = mapped_column(Integer, default=3)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    planned_slots: Mapped[list] = mapped_column(JSON, default=list)  # e.g. ["09:30", "11:30"]
    plan_info: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # last pick: why calls were or weren't found


class AutopilotCall(Base):
    """One call the autopilot picked for a day, and what happened to it."""

    __tablename__ = "autopilot_calls"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    symbol: Mapped[str] = mapped_column(String(32))
    underlying_key: Mapped[str] = mapped_column(String(64), default="")
    instrument_key: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(96))
    kind: Mapped[str] = mapped_column(String(8))
    strategy: Mapped[str] = mapped_column(String(16))
    direction: Mapped[int] = mapped_column(Integer, default=1)  # +1 up (calls, stocks), -1 down (puts)
    lots: Mapped[int] = mapped_column(Integer, default=1)
    lot_size: Mapped[int] = mapped_column(Integer, default=1)
    entry: Mapped[float] = mapped_column(Float)        # price when picked
    stop: Mapped[float] = mapped_column(Float)
    target: Mapped[float] = mapped_column(Float)
    p_target: Mapped[float] = mapped_column(Float, default=0.0)
    expected: Mapped[float] = mapped_column(Float, default=0.0)
    charges: Mapped[float] = mapped_column(Float, default=0.0)
    max_loss: Mapped[float] = mapped_column(Float, default=0.0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    move_to_target_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    pick_spot: Mapped[float | None] = mapped_column(Float, nullable=True)  # the stock/index price when picked
    deep: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # deep analysis: web, news, greeks, expiry, candles, odds
    expiry: Mapped[str | None] = mapped_column(String(10), nullable=True)
    dte: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hold_days: Mapped[int] = mapped_column(Integer, default=3)
    exit_by: Mapped[date | None] = mapped_column(Date, nullable=True)
    call_wall: Mapped[float | None] = mapped_column(Float, nullable=True)
    put_wall: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="watching")  # watching|entered|ordered|skipped|expired|failed
    note: Mapped[str] = mapped_column(Text, default="")       # latest reason, in words
    chart: Mapped[dict] = mapped_column(JSON, default=dict)   # latest chart reading and decision
    review: Mapped[dict] = mapped_column(JSON, default=dict)  # AI review (TAKE/SKIP with reasons)
    checked_bar: Mapped[str | None] = mapped_column(String(40), nullable=True)
    mode: Mapped[str | None] = mapped_column(String(8), nullable=True)  # paper|real once acted on
    trade_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    order_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    gtt_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    exit_order_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    exit_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    exit_ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stop_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AutopilotEvent(Base):
    """The autopilot's activity log: everything it decided and why."""

    __tablename__ = "autopilot_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # plan|signal|review|entry|order|fill|exit|guard|skip|error|unlock|pause|setup
    level: Mapped[str] = mapped_column(String(8), default="info")  # info|good|warn|danger
    message: Mapped[str] = mapped_column(Text)
    call_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class MarketWrap(Base):
    """One day's market wrap: what happened, why, and tomorrow's odds and levels."""

    __tablename__ = "market_wraps"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    day: Mapped[date] = mapped_column(Date, unique=True, index=True)
    final: Mapped[bool] = mapped_column(Boolean, default=False)  # False = written during the day ("so far")
    facts: Mapped[dict] = mapped_column(JSON, default=dict)      # every number, computed in code
    text: Mapped[dict] = mapped_column(JSON, default=dict)       # headline, what happened, drivers, outlook, watch
    by: Mapped[str] = mapped_column(String(8), default="rules")  # gemini|rules
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
