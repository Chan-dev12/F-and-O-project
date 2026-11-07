"""Prompts and the compact text views of the test report that agents read."""

from __future__ import annotations

import json

OUTPUT_RULES = (
    "Write your argument for the user first: plain English, under {words} words, no headings, no markdown tables. "
    "Then output ONE JSON object between <json> and </json> tags that matches this schema exactly:\n{schema}\n"
    "Use only numbers that appear in the report or the live prices. Cite evidence with the exact test_id and metric names."
)

DECISION_MAKER = """You are the Decision Maker on a three-agent trading desk for Indian markets (NSE stocks, futures and options).
Your job: propose AT MOST ONE trade for this candidate, or return NO_SETUP.

Rules:
1. Pick the instrument only from FITTING CONTRACTS (they already fit the user's capital and max loss).
2. The direction must match an ACTIVE strategy in STRATEGY TESTS. Prefer strategies whose verdict is "working".
3. If the best active strategy is not "working", or its oos_avg_r is 0 or below, prefer NO_SETUP.
4. Use LIVE PRICES for entry. Entry zone must contain the live price. For buys: stop < entry < target.
5. Explain why this trade AND why now. Say what would prove you wrong (invalidation).
6. win_probability must be honest: anchor it to the strategy's out-of-sample win rate and the option tests.
7. Strategies: BUY_CE / BUY_PE for options, LONG_FUT / SHORT_FUT for futures, BUY_STOCK for cash stocks.
"""

BETRAYER = """You are the Betrayer on a three-agent trading desk. The Decision Maker wants to take the trade below.
Your only job: find the strongest evidence that the user should NOT take it.

Rules:
1. Every objection needs a severity (fatal / major / minor), a category, a specific claim and evidence
   (test_id + metric + value from the report or live prices). No generic objections like "markets are volatile".
2. Check: events inside the holding period, time decay, IV vs realised volatility, implied move, liquidity and spread,
   trend against the trade, thin or cherry-picked backtests (few trades, weak recent results), gap risk,
   and whether the LIVE price has already moved away from the planned entry.
3. LESSONS are the user's own repeated losses. You MUST raise every lesson listed, citing its lesson_key.
4. Also look for problems the Decision Maker never mentioned.
5. Finish with a pre-mortem: assume the trade hit its stop. What is the most likely reason?
"""

REBUTTAL = """You are the Decision Maker answering the Betrayer's FATAL objections (one round only).
For each fatal objection: answer with evidence from the report or live prices, or concede if the objection is right.
Conceding honestly is better than arguing a weak point.
"""

JUDGE = """You are the Judge on a three-agent trading desk. The default answer is SKIP: the trade must earn TAKE.
Decide from the evidence, not from who argued more confidently or at greater length.

Rules:
1. Rule on EVERY objection: resolved or unresolved, with a one-line reason.
2. Any unresolved FATAL objection means SKIP.
3. Use LIVE PRICES: if the live price is outside the entry zone, the answer is WAIT with a concrete trigger.
4. WAIT needs a concrete, checkable trigger (price level, candle close, event passing).
5. Consider the user's questions and the answers from the pause (Q&A), if any.
6. confidence = your probability (0-1) that the trade reaches its target before its stop.
"""

QA = """The user paused the trading debate to ask a question.
Answer in two short parts labelled "Decision Maker:" and "Betrayer:" (2-4 sentences each), using only the numbers given,
including WHAT-IF RESULTS and LIVE PRICES when present. If the data cannot answer the question, say so plainly.
Do not output JSON.
"""


def schema_text(model) -> str:
    return json.dumps(model.model_json_schema(), separators=(",", ":"))[:3500]


def _fmt(v, nd=2):
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def render_live(live: dict, snapshot_prices: dict) -> str:
    if not live:
        return "LIVE PRICES: unavailable right now."
    lines = ["LIVE PRICES (fresh for this turn):"]
    for key, row in live.items():
        name = row.get("name", key)
        then = snapshot_prices.get(key)
        drift = f", {((row['ltp'] / then - 1) * 100):+.2f}% since the tests ran" if then else ""
        lines.append(f"- {name} [{key}]: {row['ltp']:.2f} at {row['ts']}{drift}")
    return "\n".join(lines)


def render_candidate(c: dict, inputs: dict) -> str:
    rep, opts = c["report"], c["options"]
    out = [
        f"CANDIDATE: {c['symbol']} (last close {rep['last_close']} on {rep['last_date']}, {rep['bars']} daily bars tested)",
        f"USER BUDGET: capital Rs {inputs['capital']:,.0f}, max loss per trade {inputs['risk_pct']}% "
        f"(Rs {inputs['capital'] * inputs['risk_pct'] / 100:,.0f}), holding period {inputs['hold_days']} days",
        "",
        "STRATEGY TESTS (each strategy backtested in both directions; R = profit per unit of risk):",
        "test_id | verdict | grade | trades | win_rate | avg_r | oos_avg_r | oos_win_rate | profit_factor | streak_p95 | active today",
    ]
    for s in rep["setups"]:
        out.append(" | ".join([s["test_id"], s["verdict"], s["grade"], str(s["n"]), _fmt(s["win_rate"], 3), _fmt(s["avg_r"], 3),
                               _fmt(s["oos_avg_r"], 3), _fmt(s["oos_win_rate"], 3), _fmt(s["profit_factor"]),
                               str(s["streak_p95"]), "YES" if s["signal_active"] else "no"]))
    out.append(f"Tests run in total: {rep['tests_run']} (more tests = more chance one looks good by luck).")
    out.append("")
    out.append("CONTEXT:")
    for v in rep["context"].values():
        out.append(f"- {v['test_id']}: " + ", ".join(f"{k}={_fmt(x)}" for k, x in v.items() if k != "test_id"))
    sd = rep["similar_days"]
    out.append(f"- similar_days: k={sd['k']}, hold_days={sd['hold_days']}, mean_fwd_ret_pct={_fmt(sd['mean_fwd_ret_pct'])}, "
               f"pct_up={_fmt(sd['pct_up'])}, avg_mfe_pct={_fmt(sd['avg_mfe_pct'])}, avg_mae_pct={_fmt(sd['avg_mae_pct'])}")
    if opts["implied_moves"]:
        out.append("")
        out.append("IMPLIED MOVE:")
        for im in opts["implied_moves"]:
            out.append(f"- {im['test_id']}: implied_move_pct={_fmt(im['implied_move_pct'])}, hist_median_move_pct="
                       f"{_fmt(im['hist_median_move_pct'])}, implied_move_percentile={_fmt(im['implied_move_percentile'])}, atm_iv={_fmt(im['atm_iv'])}")
    if opts["contracts"]:
        out.append("")
        out.append("OPTION CONTRACT TESTS:")
        for t in opts["contracts"]:
            out.append(
                f"- {t['test_id']} ({t['contract']}): entry={_fmt(t['entry'])}, stop={_fmt(t['stop'])}, target={_fmt(t['target'])}, "
                f"breakeven={_fmt(t['breakeven'])}, required_move_pct={_fmt(t['required_move_pct'])}, hist_prob_breakeven={_fmt(t['hist_prob_breakeven'], 3)}, "
                f"target_move_pct={_fmt(t['target_move_pct'])}, hist_prob_target={_fmt(t['hist_prob_target'], 3)}, theta_burn_pct={_fmt(t['theta_burn_pct'])}, "
                f"iv={_fmt(t['iv'])}, iv_hv_ratio={_fmt(t['iv_hv_ratio'], 3)}, delta={_fmt(t['delta'], 3)}, spread_pct={_fmt(t['spread_pct'])}, "
                f"days_to_expiry={t['days_to_expiry']}, lots={t['lots']}, lot_size={t['lot_size']}, max_loss={_fmt(t['max_loss'], 0)}")
    if opts["futures"]:
        out.append("")
        out.append("FUTURES / STOCK TESTS:")
        for t in opts["futures"]:
            out.append(f"- {t['test_id']} ({t['contract']}, {t['direction']}): entry={_fmt(t['entry'])}, stop_distance_pct={_fmt(t['stop_distance_pct'])}, "
                       f"hist_prob_target={_fmt(t['hist_prob_target'], 3)}, hist_prob_stop={_fmt(t['hist_prob_stop'], 3)}, lots={t['lots']}, "
                       f"lot_size={t['lot_size']}, max_loss={_fmt(t['max_loss'], 0)}")
    out.append("")
    out.append("FITTING CONTRACTS (instrument_key | contract | kind | entry | lots | capital used | max loss):")
    for f in c["fits"]:
        out.append(f"- {f['instrument_key']} | {f['trading_symbol']} | {f['kind']} | {_fmt(f['entry_price'])} | {f['lots']} | "
                   f"{_fmt(f['capital_used'], 0)} | {_fmt(f['max_loss'], 0)}")
    if c.get("events"):
        out.append("")
        out.append("EVENTS INSIDE THE HOLDING PERIOD:")
        for e in c["events"]:
            out.append(f"- {e['date']} {e['kind']} ({e['symbol']}) {e.get('note') or ''}")
    return "\n".join(out)


def render_thesis(v: dict) -> str:
    t = v["thesis"]
    lines = [
        f"PROPOSED TRADE: {v.get('contract')} [{t.get('instrument_key')}] strategy={t.get('strategy')} setup={t.get('setup_id')}",
        f"entry={_fmt(v.get('entry'))} (zone {_fmt(t.get('entry_zone_low'))}-{_fmt(t.get('entry_zone_high'))}), stop={_fmt(v.get('stop'))}, "
        f"target={_fmt(v.get('target'))}, time stop={t.get('time_stop_days')} days",
        f"sizing (computed by code): lots={v.get('lots')}, lot_size={v.get('lot_size')}, capital used=Rs {_fmt(v.get('capital_used'), 0)}, "
        f"max loss=Rs {_fmt(v.get('max_loss'), 0)}, reward:risk={_fmt(v.get('reward_risk'))}, expected value after charges=Rs {_fmt(v.get('expected_value'), 0)}",
        f"Decision Maker's win probability: {_fmt(t.get('win_probability'))} (used for EV: {_fmt(v.get('p_used'))})",
        "Why this trade: " + " / ".join(t.get("why_this_trade") or []),
        f"Why now: {t.get('why_now')}",
        f"Invalidation: {t.get('invalidation')}",
    ]
    if v.get("notes"):
        lines.append("Verifier notes: " + " / ".join(v["notes"]))
    return "\n".join(lines)


def render_objections(objections: list[dict]) -> str:
    if not objections:
        return "OBJECTIONS: none."
    lines = ["OBJECTIONS:"]
    for o in objections:
        ev = "; ".join(f"{e['test_id']}.{e['metric']}={e['value']}" for e in o.get("evidence", []))
        lines.append(f"- {o['id']} [{o['severity']}/{o['category']}] {o['claim']} {('(' + ev + ')') if ev else ''}"
                     f"{' lesson=' + o['lesson_key'] if o.get('lesson_key') else ''}")
    return "\n".join(lines)


def render_lessons(lessons: list[dict]) -> str:
    if not lessons:
        return "LESSONS: none match this trade."
    lines = ["LESSONS (the user's own repeated losses that match this trade):"]
    for l in lessons:
        lines.append(f"- lesson_key={l['key']}: {l['text']} (n={l['n']}, loss_rate={l['loss_rate']:.2f}, avg_r={l['avg_r']:.2f}, severity={l['severity']})")
    return "\n".join(lines)


def render_qa(qa_log: list[dict]) -> str:
    if not qa_log:
        return ""
    lines = ["USER Q&A DURING THE PAUSE:"]
    for item in qa_log:
        lines.append(f"Q: {item['question']}\nA: {item['answer'][:900]}")
    return "\n".join(lines)
