"""Open interest, spreads, verifier for spreads, risk gate rules, live spread prices."""

from collections import Counter
from datetime import date, datetime, timedelta

from app.agents.risk_gate import check, market_session
from app.agents.schemas import Evidence, Thesis
from app.agents.verifier import verify, vol_scale
from app.config import Settings
from app.engine.budget import FilterInputs, run_budget_filter
from app.engine.lab import analyze_underlying, flatten, option_report
from app.engine.oi import analyze_oi
from app.engine.sizing import Budget
from app.engine.spreads import build_spread_fits
from app.market.base import IST, ChainSnapshot, OptionQuote, today_ist
from app.market.broker import spread_key, split_spread_key, strategy_sign
from app.market.demo import DemoMarket
from app.market.live import LivePrices

S = Settings(data_mode="demo")


def q(k, t, oi, prev=0.0, ltp=10.0, delta=None):
    return OptionQuote(instrument_key=f"X|{k}{t}", strike=k, option_type=t, ltp=ltp, bid=ltp - 0.1, ask=ltp + 0.1,
                       oi=oi, prev_oi=prev, volume=1000, close=ltp, iv=15.0, delta=delta, gamma=0.0, theta=-1.0, vega=1.0)


def test_oi_pcr_max_pain_walls():
    quotes = [q(100, "CE", 500), q(105, "CE", 3000, 2000), q(110, "CE", 1500), q(95, "PE", 4000, 2500),
              q(100, "PE", 2000), q(90, "PE", 1000)]
    chain = ChainSnapshot("TEST", "X|TEST", date(2030, 1, 30), 101.0, datetime.now(IST), quotes)
    oi = analyze_oi(chain, "long build-up")
    assert oi["pcr"] == round(7000 / 5000, 3)
    assert oi["call_wall"] == 105 and oi["put_wall"] == 95
    assert oi["max_pain"] in (95, 100, 105)
    assert oi["bias"] == "bullish" and oi["bias_score"] >= 2  # PCR 1.4 + put writing + long build-up


def test_spread_keys_and_signs():
    k = spread_key("NFO|1", "NFO|2")
    assert split_spread_key(k) == ("NFO|1", "NFO|2") and split_spread_key("NFO|1") is None
    assert strategy_sign("BULL_PUT_SPREAD") == -1 and strategy_sign("BULL_CALL_SPREAD") == 1


def _demo_inputs():
    md = DemoMarket(S)
    sym = "NIFTY"
    cons = md.contracts([sym])[sym]
    candles = md.daily_candles(cons[0].underlying_key, 6, symbol=sym)
    fi = FilterInputs(capital=1_000_000, risk_pct=2, tolerance_pct=10, hold_days=3)
    br = run_budget_filter(md, sym, cons, fi, S, today_ist(), candles)
    return md, sym, cons, candles, br


def test_spreads_math_and_sizing_on_worst_case():
    md, sym, cons, candles, br = _demo_inputs()
    spreads = [f for f in br.fits if f["kind"] == "SPREAD"]
    assert {f["strategy"] for f in spreads} >= {"BULL_CALL_SPREAD", "BEAR_PUT_SPREAD"}
    for f in spreads:
        width, net, lot = f["width"], f["entry_price"], f["lot_size"]
        assert 0 < net < width
        worst = (width - net) if f["credit"] else net
        assert abs(f["max_loss_per_lot"] - round(worst * lot)) <= 1
        assert f["max_loss"] <= 1_000_000 * 0.02 + 1  # sized on the worst case, inside the max loss
        if f["credit"]:
            assert f["target"] < net < f["stop"]
        else:
            assert f["stop"] < net < f["target"]
        legs = {l["side"]: l for l in f["legs"]}
        assert split_spread_key(f["instrument_key"])[0] == (legs["SELL"] if f["credit"] else legs["BUY"])["instrument_key"]


def test_budget_summary_lists_the_fitting_contracts():
    md, sym, cons, candles, br = _demo_inputs()
    summ = br.summary(limit=5)
    assert summ["fits"] == len(br.fits) and br.fits
    rows = summ["fit_list"]
    assert len(rows) == min(5, len(br.fits))
    for row, fit in zip(rows, br.fits):
        assert row["trading_symbol"] == fit["trading_symbol"] and row["entry"] == fit["entry_price"]
        assert row["lots"] >= 1 and row["max_loss"] <= 1_000_000 * 0.02 + 1


def test_tiny_account_gets_no_spread():
    md, sym, cons, candles, br = _demo_inputs()
    chain = next(iter(br.chains.values()))
    rejects = Counter()
    fits = build_spread_fits(chain, {c.instrument_key: c for c in cons}, Budget(10_000, 1), S, today_ist(), rejects)
    assert fits == [] and any(k.startswith("spread:") for k in rejects)


def _candidate_with_spread(credit: bool):
    md, sym, cons, candles, br = _demo_inputs()
    rep = analyze_underlying(sym, candles, None, 3)
    sp_fit = next(f for f in br.fits if f["kind"] == "SPREAD" and f["credit"] == credit)
    setup = next(r for r in rep["setups"] if r["direction"] == sp_fit["direction"])
    setup.update(signal_active=True, verdict="working", grade="A", oos_avg_r=0.3, oos_win_rate=0.55, oos_n=12, n=40, win_rate=0.55)
    key = "best_long" if sp_fit["direction"] == "long" else "best_short"
    rep[key] = setup
    rep["best_short" if key == "best_long" else "best_long"] = None  # one direction only
    opts = option_report(rep, br, candles, today_ist(), S, 3)
    t = next(x for x in opts["spreads"] if x["credit"] == credit)
    fit = next(f for f in br.fits if f["instrument_key"] == t["instrument_key"])
    cand = {"symbol": sym, "underlying_key": cons[0].underlying_key, "report": rep, "options": opts, "fits": [fit]}
    return md, cand, fit, t, setup


def test_verifier_accepts_debit_spread_with_fixed_exits():
    md, cand, fit, t, setup = _candidate_with_spread(credit=False)
    thesis = Thesis(decision="PROPOSE", instrument_key=fit["instrument_key"], strategy=fit["strategy"], setup_id=setup["test_id"],
                    entry_price=fit["entry_price"], stop_price=1.0, target_price=999.0, win_probability=0.6,
                    evidence=[Evidence(test_id=t["test_id"], metric="max_loss_per_lot", value=t["max_loss_per_lot"]),
                              Evidence(test_id=setup["test_id"], metric="oos_avg_r", value=0.3)])
    v = verify(thesis, cand, flatten(cand), {"capital": 1_000_000, "risk_pct": 2, "hold_days": 3}, S, md, {})
    assert v["kind"] == "SPREAD" and v["strategy"] == fit["strategy"], v["notes"]
    assert v["stop"] == round(fit["entry_price"] * 0.5, 2)  # code rule, not the LLM's 1.0
    assert v["max_loss"] == v["worst_case_loss"] and len(v["legs"]) == 2
    assert any("fixed rules" in n for n in v["notes"])


def test_verifier_credit_spread_uses_probability_of_profit():
    md, cand, fit, t, setup = _candidate_with_spread(credit=True)
    thesis = Thesis(decision="PROPOSE", instrument_key=fit["instrument_key"], strategy=fit["strategy"], setup_id=setup["test_id"],
                    entry_price=fit["entry_price"], win_probability=0.95,
                    evidence=[Evidence(test_id=t["test_id"], metric="max_loss_per_lot", value=t["max_loss_per_lot"]),
                              Evidence(test_id=setup["test_id"], metric="oos_avg_r", value=0.3)])
    v = verify(thesis, cand, flatten(cand), {"capital": 1_000_000, "risk_pct": 2, "hold_days": 3}, S, md, {})
    assert v.get("credit") is True and v["p_used"] <= (t["hist_prob_breakeven"] or 1)
    assert v["target"] < v["entry"] < v["stop"] and v["sign"] == -1


def _verified(**kw):
    base = {"max_loss": 2000, "reward_risk": 2.0, "kind": "CE", "dte": 10, "underlying": "INFY", "capital_used": 5000,
            "worst_case_loss": 5000}
    return {**base, **kw}


def _journal(**kw):
    return {"net_pnl_today": 0, "loss_today": 0, "consecutive_losses_today": 0, "open_positions": 0,
            "open_underlyings": [], "open_risk": 0, **kw}


def test_gate_credit_spread_rules_and_heat():
    inputs = {"capital": 100000, "risk_pct": 3}
    ok = check(_verified(credit=True, reward_risk=0.5, pop=0.72, kind="SPREAD"), inputs, _journal(), S)
    assert ok["passed"], ok["rules"]
    low_pop = check(_verified(credit=True, reward_risk=0.5, pop=0.5, kind="SPREAD"), inputs, _journal(), S)
    assert not low_pop["passed"] and any(r["rule"] == "Probability of profit" and not r["ok"] for r in low_pop["rules"])
    hot = check(_verified(), inputs, _journal(open_risk=5000), S)  # 5000 + 2000 > 6% of 1 lakh
    assert any(r["rule"] == "Portfolio heat" and not r["ok"] for r in hot["rules"])
    worst = check(_verified(worst_case_loss=9000), inputs, _journal(), S)
    assert any(r["rule"].startswith("Worst case") and not r["ok"] for r in worst["rules"])


def test_gate_live_broker_and_clock():
    live = Settings(data_mode="angelone")
    inputs = {"capital": 100000, "risk_pct": 2}
    broker = {"live": True, "funds": {"available_cash": 50000, "m2m_realized": -2500, "m2m_unrealized": -800}}
    g = check(_verified(), inputs, _journal(), live, broker, now=datetime(2026, 12, 7, 9, 20, tzinfo=IST))  # Monday 9:20
    failed = {r["rule"] for r in g["rules"] if not r["ok"]}
    assert "Broker P&L today (live)" in failed and "Not in the opening rush" in failed
    late = check(_verified(), inputs, _journal(), live, None, now=datetime(2026, 12, 7, 15, 10, tzinfo=IST))
    assert any(r["rule"] == "Not too late in the day" and not r["ok"] for r in late["rules"])
    mid = check(_verified(), inputs, _journal(), live, None, now=datetime(2026, 12, 7, 11, 0, tzinfo=IST))
    assert mid["passed"]
    assert not market_session(datetime(2026, 12, 6, 11, 0, tzinfo=IST))["open"]  # Sunday


def test_vol_scale():
    cand = {"report": {"context": {"volatility": {"label": "high", "hv20_percentile": 93}}}}
    assert vol_scale(4, cand, S)[0] == 2 and vol_scale(1, cand, S)[0] == 1
    cand["report"]["context"]["volatility"]["label"] = "normal"
    assert vol_scale(4, cand, S) == (4, None)


def test_live_prices_price_spreads_from_legs():
    class MD:
        def ltp(self, keys):
            return {k: {"A|1": 120.0, "A|2": 45.5}[k] for k in keys if k in ("A|1", "A|2")}

    lp = LivePrices(MD())
    snap = lp.snapshot([spread_key("A|1", "A|2")])
    assert snap[spread_key("A|1", "A|2")]["ltp"] == 74.5


def test_watch_mode_gives_conditional_setup_when_nothing_fires():
    md, sym, cons, candles, br = _demo_inputs()
    rep = analyze_underlying(sym, candles, None, 3)
    if rep["active"]:
        assert rep["mode"] == "active"
        return
    assert rep["mode"] == "watch"
    for b in (rep["best_long"], rep["best_short"]):
        if b:
            assert b["watch"] and b["verdict"] in ("working", "weak") and b["oos_avg_r"] > 0


def test_no_trade_explains_smallest_budget_change():
    from app.agents.graph import _no_trade, _action
    ev = _no_trade({"capital": 10_000}, {"fitting": 0}, [
        {"symbol": "NIFTY", "trading_symbol": "NIFTY X CE", "entry": 100, "lot_size": 75, "cost_per_lot": 7500,
         "risk_per_lot": 3750, "reason": "too risky for your max loss"}])
    assert ev["type"] == "no_trade" and ev["need_risk_pct"] >= 37.5 and ev["need_capital"] == 7500
    assert _action({"contract": "NIFTY X CE", "entry": 100, "lots": 2, "lot_size": 75, "strategy": "BUY_CE"}) == \
        "BUY 2 lots (150 qty) NIFTY X CE @ ₹100"
    assert _action({"contract": "S", "entry": 5, "lots": 1, "lot_size": 75, "strategy": "BEAR_CALL_SPREAD"}).startswith("SELL 1 lot")


def test_chart_pattern_setups_do_not_peek_ahead():
    from app.engine.patterns import candle_patterns, chart_patterns, describe, pattern_match
    _, _, _, candles, _ = _demo_inputs()
    cut = len(candles) - 60
    for fn in (chart_patterns, candle_patterns):
        full, part = fn(candles), fn(candles.iloc[:cut].reset_index(drop=True))
        assert (full[0][:cut - 5] == part[0][:cut - 5]).all() and (full[1][:cut - 5] == part[1][:cut - 5]).all()
    full, part = pattern_match(candles, 3), pattern_match(candles.iloc[:cut].reset_index(drop=True), 3)
    assert (full[0][:cut] == part[0][:cut]).all() and (full[1][:cut] == part[1][:cut]).all()
    d = describe(candles, 3)
    assert d["test_id"] == "context.patterns" and d["label"]
