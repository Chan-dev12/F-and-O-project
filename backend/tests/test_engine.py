import numpy as np
from app.engine.sizing import Budget, size_option_buy
from app.engine.backtest import run_backtest, summarize
from app.agents.whatif import parse
from app.agents.llm import JsonTailFilter, parse_json_block
from app.agents.schemas import Verdict
from app.config import Settings


def test_sizing_example_from_chat():
    # Rs 1,00,000 capital, 2% max loss, premium 20, lot 500, stop 16 -> exactly one lot
    sz = size_option_buy(Budget(100000, 2.0, 10), entry=20, stop=16, lot_size=500)
    assert sz["lots"] == 1 and sz["max_loss"] == 2000 and sz["capital_used"] == 10000


def test_tolerance_stretches_capital_not_risk():
    sz = size_option_buy(Budget(10000, 50, 10), entry=21, stop=15, lot_size=500)  # cost 10,500, risk 3,000
    assert sz["lots"] == 1  # 10% tolerance lets a Rs 10,500 lot through on Rs 10,000
    sz = size_option_buy(Budget(100000, 0.5, 50), entry=20, stop=16, lot_size=500)
    assert sz["lots"] == 0 and "risky" in sz["reason"]


def test_backtest_stop_first_and_no_lookahead():
    o = np.array([100, 100, 100, 100.0]); h = np.array([101, 106, 101, 101.0])
    l = np.array([99, 96, 99, 99.0]); c = np.array([100, 100, 100, 100.0]); atr = np.full(4, 2.0)
    sig = np.array([True, False, False, False])
    res = run_backtest(o, h, l, c, atr, sig, 1, hold=2, stop_atr=1.5, rr=2.0, cost_pct=0)
    t = res.trades[0]
    assert t.entry_i == 1 and t.reason == "stop" and round(t.r, 6) == -1.0  # both touched -> stop assumed


def test_summary_grades():
    rs = [type("T", (), {"r": 1.0 if i % 2 else -0.5, "entry_i": i, "exit_i": i + 1})() for i in range(40)]
    m = summarize(rs, split_i=28)
    assert m["n"] == 40 and m["grade"] == "A" and m["streak_p95"] >= 1


def test_whatif_parse():
    w = parse("What if I hold for 5 days and risk 1% with a 3R target?")
    assert w.hold_days == 5 and w.risk_pct == 1 and w.target_r == 3


def test_json_tail_filter_hides_json():
    out = []
    f = JsonTailFilter(out.append)
    for piece in ["The trade looks ", "fine.<js", "on>{\"decision\":\"TAKE\"}</json>"]:
        f.feed(piece)
    f.flush()
    assert "".join(out) == "The trade looks fine."
    v = parse_json_block('prose <json>{"decision":"SKIP","summary":"x"}</json>', Verdict)
    assert v.decision == "SKIP"


def test_gemini_keys_dedupe_and_cap():
    s = Settings(gemini_api_keys="a,b,a", gemini_api_key_1="c", gemini_api_key_2="d", gemini_api_key_3="e")
    assert s.gemini_keys == ["a", "b", "c", "d"]


def test_pattern_report_is_plain_python():
    """A recent double top/bottom used to leave a numpy neckline in the report, which the debate's checkpoint
    cannot store ("Type is not msgpack serializable: numpy.float64")."""
    import numpy as np
    import pandas as pd

    from app.engine.patterns import _detect, describe

    rng = np.random.default_rng(3)
    close = 100 + np.cumsum(rng.normal(0, 1.2, 600))
    df = pd.DataFrame({"ts": pd.bdate_range("2024-01-01", periods=600), "open": close, "high": close + 1.0,
                       "low": close - 1.0, "close": close, "volume": 1e5})
    _, _, events = _detect(df)
    assert events, "the synthetic chart should contain at least one classic pattern"
    for e in events:
        assert type(e["neckline"]) is float
    last = max(e["i"] for e in events)
    out = describe(df.iloc[: last + 1].reset_index(drop=True), hold=3)
    assert "neckline" in out and type(out["neckline"]) is float
