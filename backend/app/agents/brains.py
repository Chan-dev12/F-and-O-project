"""One function per agent turn. Each returns (prose, structured output).

In "gemini" mode the prompt goes to Gemini (with key/model fallback). In "offline" mode a
rule-based stand-in writes the turn so the app works end to end without a key. Offline text is
always prefixed with "[Offline mode]" so it is never mistaken for AI analysis.
"""

from __future__ import annotations

from collections.abc import Callable

from ..config import Settings
from . import prompts as P
from .llm import GeminiPool, LLMUnavailable, offline_stream, parse_json_block, prose_part
from .schemas import BetrayerOutput, Evidence, Objection, RebuttalItem, RebuttalOutput, Ruling, Scores, Thesis, Verdict

Emit = Callable[[dict], None]


class Brains:
    def __init__(self, settings: Settings):
        self.s = settings
        self.pool = GeminiPool(settings) if settings.llm_mode == "gemini" else None

    @property
    def mode(self) -> str:
        return "gemini" if self.pool else "offline"

    # --------------------------------------------------------------- helpers
    def _llm(self, agent: str, system: str, user: str, schema, emit: Emit, words: int, judge: bool = False):
        sys = system + "\n\n" + P.OUTPUT_RULES.format(words=words, schema=P.schema_text(schema))
        models = self.s.gemini_judge_model_list if judge else None
        text = self.pool.stream(sys, user, agent, emit, models=models)
        parsed = parse_json_block(text, schema)
        if parsed is None:
            emit({"type": "progress", "msg": f"{agent}: repairing an unreadable answer"})
            parsed = self.pool.structured(
                "Convert the analysis below into the JSON schema. Do not add new facts.", text[:12000], schema)
        if parsed is None:
            raise LLMUnavailable(f"{agent} returned no usable JSON")
        return prose_part(text), parsed

    def _offline(self, agent: str, text: str, emit: Emit) -> str:
        text = "[Offline mode - rule-based placeholder, not AI analysis] " + text
        offline_stream(text, agent, emit, self.s.offline_stream_delay)
        return text

    # ---------------------------------------------------------- Agent 1
    def decision_maker(self, cand: dict, inputs: dict, live_text: str, emit: Emit) -> tuple[str, Thesis]:
        if self.pool:
            user = P.render_candidate(cand, inputs) + "\n\n" + live_text
            return self._llm("decision_maker", P.DECISION_MAKER, user, Thesis, emit, 170)
        thesis, text = offline_decision(cand, inputs)
        return self._offline("decision_maker", text, emit), thesis

    # ---------------------------------------------------------- Agent 2
    def betrayer(self, cand: dict, inputs: dict, verified: dict, lessons: list[dict], live_text: str,
                 emit: Emit) -> tuple[str, BetrayerOutput]:
        if self.pool:
            user = "\n\n".join([P.render_thesis(verified), P.render_lessons(lessons), P.render_candidate(cand, inputs), live_text])
            return self._llm("betrayer", P.BETRAYER, user, BetrayerOutput, emit, 170)
        out, text = offline_betrayer(cand, verified, lessons)
        return self._offline("betrayer", text, emit), out

    def rebuttal(self, cand: dict, inputs: dict, verified: dict, objections: list[dict], live_text: str,
                 emit: Emit) -> tuple[str, RebuttalOutput]:
        fatal = [o for o in objections if o["severity"] == "fatal"]
        if self.pool:
            user = "\n\n".join([P.render_thesis(verified), P.render_objections(fatal), P.render_candidate(cand, inputs), live_text])
            return self._llm("rebuttal", P.REBUTTAL, user, RebuttalOutput, emit, 120)
        items = [RebuttalItem(objection_id=o["id"], concede=o["category"] in ("event", "lesson", "live_price"),
                              response="Conceded: the data supports this objection." if o["category"] in ("event", "lesson", "live_price")
                              else "The setup's recent results still favour the trade; the stop limits the damage.") for o in fatal]
        text = " ".join(f"{i.objection_id}: {i.response}" for i in items) or "No fatal objections to answer."
        return self._offline("rebuttal", text, emit), RebuttalOutput(items=items)

    # ---------------------------------------------------------- Agent 3
    def judge(self, cand: dict, inputs: dict, verified: dict, objections: list[dict], rebuttal: list[dict],
              qa: list[dict], live_text: str, emit: Emit) -> tuple[str, Verdict]:
        if self.pool:
            reb = "\n".join(f"- {r['objection_id']}: {'CONCEDED' if r['concede'] else ''} {r['response']}" for r in rebuttal)
            user = "\n\n".join([P.render_thesis(verified), P.render_objections(objections), "REBUTTAL:\n" + (reb or "none"),
                                P.render_qa(qa), live_text, P.render_candidate(cand, inputs)])
            return self._llm("judge", P.JUDGE, user, Verdict, emit, 150, judge=True)
        v, text = offline_judge(verified, objections, rebuttal)
        return self._offline("judge", text, emit), v

    # ---------------------------------------------------------- Q&A
    def answer(self, question: str, context: str, emit: Emit) -> str:
        if self.pool:
            return self.pool.stream(P.QA, f"QUESTION: {question}\n\n{context}", "qa", emit)
        text = ("Decision Maker: " + _offline_qa_view(context, True) + "\n\nBetrayer: " + _offline_qa_view(context, False))
        return self._offline("qa", text, emit)


# ====================================================================== offline brains
def _best(cand: dict):
    rep = cand["report"]
    options = [b for b in (rep["best_long"], rep["best_short"]) if b]
    return max(options, key=lambda b: ({"A": 4, "B": 3, "C": 1.5, "D": 0}[b["grade"]], b["oos_avg_r"])) if options else None


def offline_decision(cand: dict, inputs: dict) -> tuple[Thesis, str]:
    best = _best(cand)
    if best is None or best["verdict"] != "working" or best["oos_avg_r"] <= 0:
        reason = "No active strategy with a 'working' verdict and positive recent results."
        return Thesis(decision="NO_SETUP", no_setup_reason=reason), reason
    kind = "CE" if best["direction"] == "long" else "PE"
    opts = [t for t in cand["options"]["contracts"] if t["kind"] == kind]
    stock = [t for t in cand["options"]["futures"] if t["kind"] == "EQ"] if best["direction"] == "long" else []
    spreads = [t for t in cand["options"].get("spreads", []) if t["direction"] == best["direction"]]
    prefer_credit = cand["options"].get("prefer_credit")
    credit = [t for t in spreads if t["credit"] and (t.get("hist_prob_breakeven") or 0) >= 0.6]
    debit = [t for t in spreads if not t["credit"]]
    pick = (credit[0] if prefer_credit and credit else None) or (None if opts else (debit[0] if debit else None))
    if pick:
        t = pick
        pop = t.get("hist_prob_breakeven")
        p = pop if t["credit"] and pop is not None else min(best["oos_win_rate"] + 0.05, 0.75)
        ev_metric = ("hist_prob_breakeven", pop) if pop is not None else ("max_loss_per_lot", t["max_loss_per_lot"])
        thesis = Thesis(
            decision="PROPOSE", instrument_key=t["instrument_key"], strategy=t["strategy"], setup_id=best["test_id"],
            entry_price=t["entry"], entry_zone_low=round(t["entry"] * 0.9, 2), entry_zone_high=round(t["entry"] * 1.1, 2),
            time_stop_days=inputs["hold_days"],
            why_this_trade=[f"{best['name']} ({best['direction']}) is active today with grade {best['grade']}",
                            "options are expensive, so selling a defined-risk spread" if t["credit"]
                            else "a debit spread cuts the cost and time decay of buying outright"],
            why_now=f"The signal fired on the last close ({best['last_signal_date']}).",
            invalidation=f"Price moves through the breakeven {t['breakeven']:g}.",
            win_probability=round(min(p, 0.85), 3),
            evidence=[Evidence(test_id=t["test_id"], metric=ev_metric[0], value=ev_metric[1] or 0),
                      Evidence(test_id=best["test_id"], metric="oos_avg_r", value=best["oos_avg_r"]),
                      Evidence(test_id=best["test_id"], metric="win_rate", value=best["win_rate"])])
        text = (f"I propose a {t['strategy'].replace('_', ' ').lower()} on {t['contract']} at a net {t['entry']:.2f} "
                f"({'credit' if t['credit'] else 'debit'}). The {best['name']} setup is active with grade {best['grade']}. "
                f"Max loss is capped at Rs {t['max_loss_per_lot']:,.0f} per lot; breakeven {t['breakeven']:g}.")
        return thesis, text
    if opts:
        t = opts[0]
        fit = next(f for f in cand["fits"] if f["instrument_key"] == t["instrument_key"])
        entry, stop, target, strategy = fit["entry_price"], t["stop"], t["target"], f"BUY_{kind}"
        evidence = [Evidence(test_id=t["test_id"], metric="hist_prob_target", value=t["hist_prob_target"] or 0)]
    elif stock:
        t = stock[0]
        fit = next(f for f in cand["fits"] if f["instrument_key"] == t["instrument_key"])
        entry = fit["entry_price"]
        stop, target, strategy = entry - fit["stop_distance"], entry + 2 * fit["stop_distance"], "BUY_STOCK"
        evidence = [Evidence(test_id=t["test_id"], metric="hist_prob_target", value=t["hist_prob_target"] or 0)]
    else:
        reason = "The active strategy has no instrument that fits the budget."
        return Thesis(decision="NO_SETUP", no_setup_reason=reason), reason
    evidence += [Evidence(test_id=best["test_id"], metric="oos_avg_r", value=best["oos_avg_r"]),
                 Evidence(test_id=best["test_id"], metric="win_rate", value=best["win_rate"])]
    thesis = Thesis(
        decision="PROPOSE", instrument_key=fit["instrument_key"], strategy=strategy, setup_id=best["test_id"],
        entry_price=entry, entry_zone_low=round(entry * 0.98, 2), entry_zone_high=round(entry * 1.02, 2),
        stop_price=round(stop, 2), target_price=round(target, 2), time_stop_days=inputs["hold_days"],
        why_this_trade=[f"{best['name']} ({best['direction']}) is active today with grade {best['grade']}",
                        f"recent results average {best['oos_avg_r']:+.2f}R per trade"],
        why_now=f"The signal fired on the last close ({best['last_signal_date']}).",
        invalidation="Price closes beyond the stop level.",
        win_probability=round(min(best["oos_win_rate"] + 0.05, 0.75), 3), evidence=evidence)
    text = (f"I propose {strategy.replace('_', ' ').lower()} on {fit['trading_symbol']} at about {entry:.2f}. "
            f"The {best['name']} setup is active with grade {best['grade']}, {best['n']} past trades, a {best['win_rate'] * 100:.0f}% win rate "
            f"and {best['oos_avg_r']:+.2f}R on recent data. Stop {stop:.2f}, target {target:.2f}.")
    return thesis, text


def offline_betrayer(cand: dict, verified: dict, lessons: list[dict]) -> tuple[BetrayerOutput, str]:
    objs: list[Objection] = []

    def add(sev, cat, claim, ev=None, lesson=None):
        objs.append(Objection(id=f"O{len(objs) + 1}", severity=sev, category=cat, claim=claim, evidence=ev or [], lesson_key=lesson))

    rep = cand["report"]
    setup = next((s for s in rep["setups"] if s["test_id"] == verified.get("setup_id")), None)
    opt = next((t for t in cand["options"]["contracts"] if t["instrument_key"] == verified.get("instrument_key")), None)
    if cand.get("events"):
        add("fatal", "event", f"{len(cand['events'])} event(s) fall inside the holding period.")
    if setup and setup["oos_n"] < 10:
        add("major", "evidence", f"Only {setup['oos_n']} recent trades back this setup.",
            [Evidence(test_id=setup["test_id"], metric="oos_n", value=setup["oos_n"])])
    if opt and (opt.get("theta_burn_pct") or 0) > 20:
        add("major", "time_decay", f"Time decay eats about {opt['theta_burn_pct']:.0f}% of the premium over the hold.",
            [Evidence(test_id=opt["test_id"], metric="theta_burn_pct", value=opt["theta_burn_pct"])])
    if opt and (opt.get("iv_hv_ratio") or 0) > 1.3:
        add("major", "volatility", f"Options are expensive: IV is {opt['iv_hv_ratio']:.2f}x realised volatility.",
            [Evidence(test_id=opt["test_id"], metric="iv_hv_ratio", value=opt["iv_hv_ratio"])])
    sp = next((t for t in cand["options"].get("spreads", []) if t["instrument_key"] == verified.get("instrument_key")), None)
    if sp and sp["credit"] and (sp.get("hist_prob_max_loss") or 0) >= 0.15:
        add("major", "volatility", f"The spread hit its maximum loss {sp['hist_prob_max_loss'] * 100:.0f}% of the time in history.",
            [Evidence(test_id=sp["test_id"], metric="hist_prob_max_loss", value=sp["hist_prob_max_loss"])])
    oi = next((o for o in cand["options"].get("oi", []) if o.get("pcr") is not None), None)
    if oi and verified.get("direction"):
        lean = oi["bias_score"] if verified["direction"] == "long" else -oi["bias_score"]
        wall = oi.get("call_wall_dist_pct") if verified["direction"] == "long" else oi.get("put_wall_dist_pct")
        if lean <= -1:
            add("major", "open_interest", f"Option open interest leans {oi['bias']}: " + "; ".join(oi["reasons"][:2]) + ".",
                [Evidence(test_id=oi["test_id"], metric="bias_score", value=oi["bias_score"])])
        elif wall is not None and wall < 1.0:
            metric = "call_wall_dist_pct" if verified["direction"] == "long" else "put_wall_dist_pct"
            add("minor", "open_interest", f"A big open-interest wall sits only {wall:.1f}% away, in the trade's path.",
                [Evidence(test_id=oi["test_id"], metric=metric, value=wall)])
    for n in cand.get("news") or []:
        if n["impact"] != "high" or not verified.get("direction"):
            continue
        against = (n["direction"] == "bearish" and verified["direction"] == "long") or (n["direction"] == "bullish" and verified["direction"] == "short")
        if against:
            add("major", "event", f"High-impact {n['direction']} headline: \"{n['title'][:140]}\" ({n['source']}).", [])
            break
        if n["direction"] in ("mixed", "unclear") and not n["symbols"]:
            add("minor", "event", f"Market-moving news today with an unclear direction: \"{n['title'][:140]}\".", [])
            break
    g = cand.get("gift")
    if g and verified.get("direction") and abs(g["implied_gap_pct"]) >= 0.7:
        against = (g["implied_gap_pct"] < 0) == (verified["direction"] == "long")
        if against:
            add("major", "event", f"GIFT Nifty points to a {'gap down' if g['implied_gap_pct'] < 0 else 'gap up'} of about "
                f"{abs(g['implied_gap_pct']):.1f}% at the open, against this trade.", [])
    trend = rep["context"]["trend"]["label"]
    if (trend == "downtrend" and verified.get("direction") == "long") or (trend == "uptrend" and verified.get("direction") == "short"):
        add("major", "trend", f"The trade goes against the {trend}.")
    sd = rep["similar_days"]
    if sd.get("k") and ((verified.get("direction") == "long" and sd["pct_up"] < 50) or (verified.get("direction") == "short" and sd["pct_up"] > 50)):
        add("minor", "evidence", f"Similar past days went up only {sd['pct_up']:.0f}% of the time.",
            [Evidence(test_id="similar_days", metric="pct_up", value=sd["pct_up"])])
    for l in lessons:
        add(l["severity"], "lesson", l["text"], lesson=l["key"])
    if not objs:
        add("minor", "other", "No strong objection found; the main risk is an ordinary stop-out.")
    text = " ".join(f"{o.id} ({o.severity}): {o.claim}" for o in objs)
    pm = "If this trade hits its stop, the most likely reason is the risk flagged first above."
    return BetrayerOutput(objections=objs, pre_mortem=pm), text + " Pre-mortem: " + pm


def offline_judge(verified: dict, objections: list[dict], rebuttal: list[dict]) -> tuple[Verdict, str]:
    conceded = {r["objection_id"] for r in rebuttal if r["concede"]}
    rulings = []
    for o in objections:
        unresolved = o["severity"] == "fatal" and (o["id"] in conceded or o["category"] in ("event", "lesson"))
        rulings.append(Ruling(objection_id=o["id"], status="unresolved" if unresolved or o["severity"] == "major" else "resolved",
                              reason="supported by the data" if unresolved else "acceptable with the stop in place"))
    fatal_open = sum(1 for r, o in zip(rulings, objections) if r.status == "unresolved" and o["severity"] == "fatal")
    majors = sum(1 for o in objections if o["severity"] == "major")
    if fatal_open:
        decision, trigger = "SKIP", None
    elif majors >= 2:
        decision, trigger = "WAIT", f"Wait for a close beyond {verified.get('entry')} with the setup still active."
    else:
        decision, trigger = "TAKE", None
    conf = round(min(verified.get("p_used") or 0.4, 0.7), 3)
    v = Verdict(decision=decision, rulings=rulings, scores=Scores(), confidence=conf, wait_trigger=trigger,
                summary=f"{decision}: {fatal_open} unresolved fatal and {majors} major objection(s).",
                top_risk=objections[0]["claim"] if objections else "")
    return v, v.summary + (f" Trigger: {trigger}" if trigger else "")


def _offline_qa_view(context: str, for_trade: bool) -> str:
    lines = [l for l in context.splitlines() if l.startswith("WHAT-IF")]
    base = lines[0] if lines else "No what-if numbers were computed for this question."
    return (base + " The setup's edge still holds on these numbers.") if for_trade else (base + " Check whether the extra risk is worth it.")
