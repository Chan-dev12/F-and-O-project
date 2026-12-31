from datetime import date

import numpy as np
import pandas as pd

from app.engine.deep import analyse, finish, greeks_block, history_odds


def _daily(drift: float, n: int = 400, seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.01, n)))
    return pd.DataFrame({"ts": pd.date_range("2025-01-01", periods=n, freq="B"), "open": close * 0.999,
                         "high": close * 1.006, "low": close * 0.994, "close": close, "volume": 1e6})


def test_history_odds_follow_the_stock():
    up, down = _daily(0.004), _daily(-0.004)
    a = history_odds(up, 2.0, -2.0, 3)
    b = history_odds(down, 2.0, -2.0, 3)
    assert a["win"] > a["loss"] and b["loss"] > b["win"]
    assert abs(a["win"] + a["loss"] + a["time"] - 1) < 1e-6
    put = history_odds(down, -2.0, 2.0, 3)  # a put wins when the stock falls
    assert put["win"] > put["loss"]


def test_touching_both_on_one_day_counts_as_a_loss():
    df = pd.DataFrame({"ts": pd.date_range("2025-01-01", periods=40, freq="B"), "open": 100.0, "high": 110.0, "low": 90.0,
                       "close": 100.0, "volume": 1.0})
    h = history_odds(df, 5.0, -5.0, 1)
    assert h["loss"] == 1.0 and h["win"] == 0.0


def test_greeks_and_time_decay_notes():
    g = greeks_block("CE", 1000, 1050, "2026-01-08", 8.0, 30.0, 500, 3, date(2026, 1, 1), 2000, _daily(0.0))
    assert 0 < g["delta"] < 0.5 and g["theta_day"] < 0 and g["moneyness"] == "OTM"
    assert g["iv_vs_hv"] and g["iv_vs_hv"] > 1.3
    assert any("expensive" in n for n in g["notes"]) and any("Time decay" in n for n in g["notes"])
    assert greeks_block("EQ", 1000, None, None, 1000, None, 10, 3, date(2026, 1, 1), 100, None) is None


def test_estimate_blends_model_and_history_and_web_counts():
    call = {"kind": "EQ", "direction": 1, "hold_days": 3, "lots": 1, "lot_size": 10, "entry": 100.0, "stop": 98.0,
            "target": 102.0, "p_target": 0.40, "p_stop": 0.45, "p_time": 0.15}
    base = analyse(call, _daily(0.004), date(2026, 1, 1))
    out = finish(base, [{"direction": "bearish", "impact": "high"}, {"direction": "bearish", "impact": "medium"}], 1,
                 {"stance": "against", "headline": "Broker downgrade on weak margins"})
    h = out["history"]
    assert out["estimate"]["win"] == round((0.40 + h["win"]) / 2, 3)
    assert any("Web research" in x for x in out["against"]) and any("News leans against" in x for x in out["against"])
    assert out["news_tilt"]["against"] == 2


def test_web_answer_is_parsed():
    from app.deep_analysis import _web

    class Pool:
        def web_search(self, prompt):
            assert "ITC" in prompt and "bullish" in prompt
            return {"text": "- 30 Dec: Q3 preview positive\\n- 29 Dec: FMCG peers up\\n"
                            '{"stance": "supports", "headline": "Analysts expect steady Q3", "risks": ["cigarette tax"]}',
                    "sources": [{"title": "x", "url": "https://e.com/a", "domain": "e.com"}], "queries": ["ITC news"], "model": "m"}

    w = _web(Pool(), {"symbol": "ITC", "direction": 1, "hold_days": 2, "label": "ITC 25 Jan 307.5 Call"}, date(2026, 12, 31))
    assert w["stance"] == "supports" and w["headline"] == "Analysts expect steady Q3" and w["risks"] == ["cigarette tax"]
    assert "stance" not in w["summary"] and w["sources"][0]["url"] == "https://e.com/a"
