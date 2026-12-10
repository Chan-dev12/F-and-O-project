"""Which option expiries the budget filter checks, and how it explains skipping them."""

from collections import Counter
from datetime import date, timedelta

from app.config import Settings
from app.engine.budget import FilterInputs, no_expiry_reason, pick_expiries, run_budget_filter
from app.market.base import Contract

S = Settings(data_mode="demo")
TODAY = date(2026, 12, 8)


def opt(exp: date, strike: float = 300, kind: str = "CE") -> Contract:
    return Contract(instrument_key=f"NFO|{exp:%y%m%d}{strike:g}{kind}", trading_symbol=f"ITC{exp:%d%b%y}{strike:g}{kind}".upper(),
                    underlying_symbol="ITC", underlying_key="NSE|1660", instrument_type=kind, expiry=exp,
                    strike=strike, lot_size=1600)


MONTHLY = [opt(date(2026, 12, 29)), opt(date(2027, 1, 26)), opt(date(2027, 2, 23))]  # stock options: last Tuesday


def test_long_hold_uses_the_next_monthly_expiry():
    # 29 Dec is only 21 days away (a 20-day hold needs 22+) and 26 Jan is past max_dte: take 26 Jan, not nothing
    assert pick_expiries(MONTHLY, TODAY, S, hold=20) == [date(2027, 1, 26)]


def test_short_hold_keeps_expiries_inside_the_window():
    assert pick_expiries(MONTHLY, TODAY, S, hold=3) == [date(2026, 12, 29)]


def test_weekly_expiries_are_not_stretched_past_max_dte():
    weekly = [opt(TODAY + timedelta(days=7 * i)) for i in range(1, 12)]
    picked = pick_expiries(weekly, TODAY, S, hold=20)
    assert picked and all(22 <= (e - TODAY).days <= S.max_dte for e in picked)


def test_no_usable_expiry_is_explained():
    only_near = [opt(date(2026, 12, 29))]
    assert pick_expiries(only_near, TODAY, S, hold=20) == []
    assert no_expiry_reason(only_near, TODAY, 20) == "options: no expiry suits a 20-day hold (next: 29 Dec (21 days))"


def test_budget_filter_reports_why_no_option_was_checked():
    fi = FilterInputs(capital=100_000, risk_pct=1.5, tolerance_pct=10, hold_days=20, allow_stocks=False)
    br = run_budget_filter(None, "ITC", [opt(date(2026, 12, 29))], fi, S, TODAY)
    assert br.examined == 0 and not br.fits
    assert br.rejects == Counter({"options: no expiry suits a 20-day hold (next: 29 Dec (21 days))": 1})
