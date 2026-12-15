"""The debate as a LangGraph state machine.

prepare -> next_candidate -> [pause?] -> decision_maker (+verifier) -> [pause?] -> betrayer
        -> rebuttal (only for fatal objections) -> [review pause before verdict] -> risk_gate -> judge
        -> record -> next_candidate ... -> END

Pauses use LangGraph `interrupt()`. While paused the user can ask any number of questions
(answer node) and then continue. Every agent turn starts with a fresh live price snapshot.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any, TypedDict

import pandas as pd
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select

from ..config import Settings
from ..db import session_scope
from ..engine.target_odds import rank_fits, target_odds
from ..engine.budget import fit_row, FilterInputs, run_budget_filter
from ..engine.lab import analyze_underlying, candidate_score, flatten, option_report
from ..engine.setups import SETUP_INFO
from ..market.base import IST, MarketData, now_ist, today_ist
from ..market.live import LivePrices
from ..models import BudgetChange, CalendarEvent, Decision, IVHistory, Run, utcnow
from ..news import news_for_symbol
from ..learning import lessons as lessons_mod
from ..learning.tags import events_in_window, trade_tags
from . import prompts as P
from . import whatif
from .brains import Brains
from .llm import LLMUnavailable
from .risk_gate import check as gate_check
from .risk_gate import journal_state
from .schemas import Evidence, Objection, Thesis, Verdict
from .verifier import check_evidence, verify

log = logging.getLogger(__name__)


class DebateState(TypedDict, total=False):
    run_id: str
    user_id: str | None
    inputs: dict
    candidates: list[dict]
    queue: list[int]
    current: int | None
    verified: dict | None
    objections: list[dict]
    pre_mortem: str
    rebuttal: list[dict]
    gate: dict | None
    verdict: dict | None
    lessons: list[dict]
    tags: list[str]
    qa_log: list[dict]
    pausing: bool
    pause_action: str | None
    pending_question: str | None
    resume_to: str
    review_pending: bool
    results: list[dict]
    funnel: dict


class Services:
    """Shared pieces of the graph. Market data, live prices and the broker are per user (contexts.py)."""

    def __init__(self, settings: Settings, contexts, brains: Brains):
        self.s, self.contexts, self.brains = settings, contexts, brains
        self.gift = None  # GIFT Nifty pre-open cue, set by state.py
        self.cache: dict[str, dict] = {}  # run_id -> {"candles": {...}, "chains": {...}}

    def ctx(self, state: dict):
        return self.contexts.get(state.get("user_id"))

    def broker_state(self, C) -> dict | None:
        """Live account numbers for the risk gate (None in paper mode or if the broker is unreachable)."""
        if not (C.broker and getattr(C.broker, "live", False)):
            return None
        try:
            return {"live": True, "funds": C.broker.funds().to_dict()}
        except Exception as exc:
            log.warning("broker funds unavailable: %s", exc)
            return {"live": True, "funds": None, "error": str(exc)}

    def buildup(self, C) -> dict[str, str]:
        fn = getattr(C.md, "oi_buildup", None)
        if not fn:
            return {}
        try:
            return fn()
        except Exception as exc:
            log.info("OI build-up unavailable: %s", exc)
            return {}

    # candles/chains are kept outside the checkpointed state; rebuilt on demand after a restart
    def candles(self, C, run_id: str, symbol: str, key: str) -> pd.DataFrame:
        c = self.cache.setdefault(run_id, {"candles": {}, "chains": {}})
        if symbol not in c["candles"]:
            c["candles"][symbol] = C.md.daily_candles(key, self.s.history_years, symbol=symbol)
        return c["candles"][symbol]

    def chains(self, C, run_id: str, symbol: str, key: str, expiries: list[str]) -> dict:
        c = self.cache.setdefault(run_id, {"candles": {}, "chains": {}})
        got = c["chains"].setdefault(symbol, {})
        for e in expiries:
            if e and e not in got:
                got[e] = C.md.option_chain(symbol, key, date.fromisoformat(e))
        return got


def _emit():
    try:
        return get_stream_writer()
    except Exception:  # called outside a graph run (tests)
        return lambda _e: None


def _events_for(symbol: str, hold: int) -> list[dict]:
    with session_scope() as db:
        rows = db.scalars(select(CalendarEvent).where(CalendarEvent.date >= today_ist())).all()
        evs = [{"symbol": r.symbol, "date": r.date.isoformat(), "kind": r.kind, "note": r.note} for r in rows]
    return events_in_window(evs, symbol, today_ist(), hold)


def build_graph(svc: Services, checkpointer):
    s = svc.s

    # ------------------------------------------------------------ helpers
    def live_for(C, cand: dict, emit, agent: str) -> tuple[str, dict]:
        keys = [cand["underlying_key"]] + [f["instrument_key"] for f in cand["fits"]]
        snap = C.live.snapshot(keys)
        names = {cand["underlying_key"]: f"{cand['symbol']} spot",
                 **{f["instrument_key"]: f.get("label") or f["trading_symbol"] for f in cand["fits"]}}
        live = {k: {**v, "name": names.get(k, k)} for k, v in snap.items()}
        emit({"type": "live", "agent": agent, "prices": live})
        return P.render_live(live, cand["snapshot_prices"]), live

    def fail_soft(agent: str, exc: Exception, emit):
        msg = f"{agent} could not run: {exc}"
        log.warning(msg)
        emit({"type": "agent_error", "agent": agent, "message": str(exc)})
        return msg

    def apply_budget(state: DebateState) -> dict:
        C = svc.ctx(state)
        """Applies budget edits made while the debate runs and re-sizes the current proposal."""
        change = _pending_budget(state["run_id"])
        if not change:
            return {}
        emit = _emit()
        new = {**state["inputs"], **change}
        with session_scope() as db:
            run = db.get(Run, state["run_id"])
            if run:
                run.inputs = dict(new)
        out: dict[str, Any] = {"inputs": new}
        v = state.get("verified")
        note = "The next turns use the new budget."
        if v and v.get("thesis") and state.get("current") is not None and not state.get("verdict"):
            cand = state["candidates"][state["current"]]
            th = dict(v["thesis"])
            if "target_r" in change and v.get("kind") != "SPREAD" and v.get("entry") and v.get("stop"):
                th["target_price"] = round(v["entry"] + (v.get("sign") or 1) * new["target_r"] * abs(v["entry"] - v["stop"]), 2)
            try:
                thesis = Thesis(**{k: th[k] for k in Thesis.model_fields if k in th})
                _, live = live_for(C, cand, emit, "budget")
                v2 = verify(thesis, cand, flatten(cand), new, s, C.md, live)
                v2["underlying"] = cand["symbol"]
                out["verified"] = v2
                emit({"type": "verify", "data": {k: v2[k] for k in v2 if k != "thesis"}})
                note = (f"{cand['symbol']} re-sized: {v2.get('lots', 0)} lot(s), max loss Rs {v2.get('max_loss') or 0:,.0f}."
                        if v2.get("status") == "PROPOSE" else f"{cand['symbol']} no longer fits: " + "; ".join(v2.get("notes") or [])[:200])
            except Exception as exc:  # keep the debate going even if re-sizing fails
                note = f"Could not re-size the current proposal: {exc}"
        if "hold_days" in change:
            note += " Strategy tests keep the original holding period; start a new debate for a full re-test."
        emit({"type": "budget_changed", "inputs": new, "changed": change, "note": note})
        return out

    # ------------------------------------------------------------ nodes
    def prepare(state: DebateState) -> dict:
        C = svc.ctx(state)
        emit = _emit()
        inp = state["inputs"]
        run_id = state["run_id"]
        fi = FilterInputs(capital=inp["capital"], risk_pct=inp["risk_pct"], tolerance_pct=inp["tolerance_pct"],
                          hold_days=inp["hold_days"], allow_index_options=inp["allow_index_options"],
                          allow_stock_options=inp["allow_stock_options"], allow_futures=inp["allow_futures"],
                          allow_stocks=inp["allow_stocks"], allow_spreads=inp.get("allow_spreads", True),
                          target_r=inp.get("target_r"))
        symbols = inp["universe"]
        emit({"type": "stage", "stage": "data", "status": "start", "detail": f"Loading {len(symbols)} symbols"})
        contracts = C.md.contracts(symbols)
        today = today_ist()
        index_df = None
        idx = contracts.get(s.index_symbol) or C.md.contracts([s.index_symbol]).get(s.index_symbol) or []
        if idx:
            try:
                index_df = svc.candles(C, run_id, s.index_symbol, idx[0].underlying_key)
            except Exception as exc:
                emit({"type": "progress", "msg": f"Index candles unavailable: {exc}"})
        emit({"type": "stage", "stage": "data", "status": "done"})
        emit({"type": "stage", "stage": "filter", "status": "start", "detail": "Checking capital, risk and lot sizes"})
        built, funnel = [], {"symbols": len(symbols), "examined": 0, "fitting": 0, "with_signal": 0, "debated": 0}
        prepared, misses = [], []
        keys = {}
        for sym in symbols:
            cons = contracts.get(sym) or []
            if cons:
                keys[sym] = next((c.underlying_key for c in cons if c.instrument_type != "EQ"), cons[0].underlying_key)
        try:  # one call for every spot price; the option chains below reuse it
            C.md.ltp(list(keys.values()))
        except Exception as exc:
            log.info("spot prefetch failed: %s", exc)

        def load(sym: str):
            key = keys[sym]
            candles = svc.candles(C, run_id, sym, key)
            if len(candles) < 260:
                raise ValueError(f"only {len(candles)} daily candles")
            return key, candles, run_budget_filter(C.md, sym, contracts[sym], fi, s, today, candles)

        # load symbols side by side (each Angel One endpoint keeps its own rate limit), report them in order
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=max(1, min(s.prepare_workers, len(keys) or 1))) as pool:
            futures = {sym: pool.submit(load, sym) for sym in symbols if sym in keys}
        for sym in symbols:
            if sym not in futures:
                emit({"type": "budget", "symbol": sym, "summary": {"symbol": sym, "examined": 0, "fits": 0,
                                                                   "rejects": {"symbol not found": 1}}})
                continue
            try:
                key, candles, br = futures[sym].result()
            except Exception as exc:
                emit({"type": "budget", "symbol": sym, "summary": {"symbol": sym, "examined": 0, "fits": 0,
                                                                   "rejects": {f"data error: {exc}"[:80]: 1}}})
                continue
            svc.cache[run_id]["chains"][sym] = br.chains
            funnel["examined"] += br.examined
            funnel["fitting"] += len(br.fits)
            emit({"type": "budget", "symbol": sym, "summary": br.summary()})
            if br.closest:
                misses.append(br.closest)
            if br.fits:
                prepared.append((sym, key, candles, br))
        emit({"type": "stage", "stage": "filter", "status": "done", "detail": funnel})
        emit({"type": "stage", "stage": "tests", "status": "start", "detail": f"{len(prepared)} symbols have trades that fit"})
        buildup = svc.buildup(C) if prepared else {}
        gift = None
        if svc.gift:
            try:
                gift = svc.gift.cue_for_agents()
            except Exception as exc:
                log.info("GIFT Nifty unavailable: %s", exc)
        per_symbol: dict[str, tuple] = {}
        for sym, key, candles, br in prepared:
            try:
                per_symbol[sym] = (br.fits, target_odds(br.fits, candles, br.spot, inp["hold_days"], today, s.risk_free_rate))
            except Exception as exc:
                log.info("target odds for %s failed: %s", sym, exc)
            atm_iv = None
            for chain in br.chains.values():
                atm = chain.atm_strike()
                ce, pe = (chain.quote(atm, "CE"), chain.quote(atm, "PE")) if atm else (None, None)
                if ce and pe and ce.iv and pe.iv:
                    atm_iv = (ce.iv + pe.iv) / 2
                    break
            iv_hist = _log_iv(sym, atm_iv)
            rep = analyze_underlying(sym, candles, index_df, inp["hold_days"], emit, iv_hist, atm_iv)
            opts = option_report(rep, br, candles, today, s, inp["hold_days"], emit, buildup.get(sym), inp.get("target_r"))
            score = candidate_score(rep, opts)
            used = {t["instrument_key"] for t in opts["contracts"] + opts["futures"] + opts["spreads"]}
            fits = [f for f in br.fits if f["instrument_key"] in used]
            sym_odds = (per_symbol.get(sym) or ((), {}))[1]
            odds = {k: {"p_target": float(o["p_target"]), "p_stop": float(o["p_stop"])}  # chance of target before stop
                    for k, o in sym_odds.items() if k in used}
            cand = {"symbol": sym, "underlying_key": key, "spot": br.spot, "report": rep, "options": opts,
                    "fits": fits, "odds": odds, "score": score, "events": _events_for(sym, inp["hold_days"]),
                    "news": _news_for(sym, s.news_lookback_hours), "gift": gift,
                    "snapshot_prices": {f["instrument_key"]: f["entry_price"] for f in fits} | {key: br.spot},
                    "snapshot_ts": now_ist().isoformat(timespec="seconds")}
            if score > -99:
                funnel["with_signal"] += 1
                built.append(cand)
        built.sort(key=lambda c: -c["score"])
        top = built[: inp.get("max_candidates") or s.top_n]
        funnel["debated"] = len(top)
        emit({"type": "stage", "stage": "tests", "status": "done", "detail": funnel})
        emit({"type": "shortlist", "items": shortlist(per_symbol, {c["symbol"] for c in top}),
              "hold_days": inp["hold_days"], "target_r": inp.get("target_r") or s.target_r})
        if not top:
            emit(_no_trade(inp, funnel, misses))
        emit({"type": "candidates", "items": [{"symbol": c["symbol"], "score": c["score"], "mode": c["report"].get("mode"),
                                               "best_long": (c["report"]["best_long"] or {}).get("test_id"),
                                               "best_short": (c["report"]["best_short"] or {}).get("test_id"),
                                               "contracts": _on_the_table(c)} for c in top]})
        for c in top:
            C.live.subscribe([c["underlying_key"]] + [f["instrument_key"] for f in c["fits"]])
        return {"candidates": top, "queue": list(range(len(top))), "funnel": funnel, "results": [], "qa_log": []}

    def next_candidate(state: DebateState) -> dict:
        queue = list(state.get("queue") or [])
        if not queue:
            return {"current": None}
        cur = queue.pop(0)
        cand = state["candidates"][cur]
        _emit()({"type": "candidate_start", "index": cur, "symbol": cand["symbol"], "contracts": _on_the_table(cand)})
        return {"current": cur, "queue": queue, "verified": None, "objections": [], "rebuttal": [], "gate": None,
                "verdict": None, "lessons": [], "tags": [], "qa_log": [], "resume_to": "decision_maker",
                "review_pending": False, "pausing": False, "pre_mortem": ""}

    def check_pause(state: DebateState) -> dict:
        upd = apply_budget(state)
        requested = False
        with session_scope() as db:
            run = db.get(Run, state["run_id"])
            if run and run.pause_requested:
                run.pause_requested = False
                requested = True
        review = state.get("review_pending") and state.get("resume_to") == "risk_gate"
        return {**upd, "pausing": bool(requested or review)}

    def pause_gate(state: DebateState) -> dict:
        cand = state["candidates"][state["current"]]
        labels = {"decision_maker": "before the Decision Maker", "betrayer": "before the Betrayer",
                  "risk_gate": "before the verdict"}
        resp = interrupt({"stage": state["resume_to"], "where": labels.get(state["resume_to"], state["resume_to"]),
                          "symbol": cand["symbol"], "qa_count": len(state.get("qa_log") or []),
                          "message": "Paused. Ask the agents a question, or continue."})
        if isinstance(resp, dict) and resp.get("action") == "ask" and (resp.get("question") or "").strip():
            return {"pause_action": "ask", "pending_question": resp["question"].strip()[:500]}
        if isinstance(resp, dict) and resp.get("action") == "budget":
            return {"pause_action": "budget"}
        return {"pause_action": "continue", "pausing": False, "review_pending": False}

    def answer(state: DebateState) -> dict:
        C = svc.ctx(state)
        emit = _emit()
        run_id, cand = state["run_id"], state["candidates"][state["current"]]
        q = state["pending_question"]
        verified = state.get("verified")
        emit({"type": "qa_question", "question": q})
        candles = svc.candles(C, run_id, cand["symbol"], cand["underlying_key"])
        chains = svc.chains(C, run_id, cand["symbol"], cand["underlying_key"], [f.get("expiry") for f in cand["fits"] if f.get("kind") in ("CE", "PE")])
        wi_text, wi_data = whatif.compute(whatif.parse(q), cand, verified, state["inputs"], candles, chains, s, today_ist())
        live_text, _ = live_for(C, cand, emit, "qa")
        context = "\n\n".join(x for x in [wi_text, live_text, P.render_thesis(verified) if verified and verified.get("thesis") else "",
                                          P.render_objections(state.get("objections") or []), P.render_candidate(cand, state["inputs"])] if x)
        try:
            text = svc.brains.answer(q, context, emit)
        except LLMUnavailable as exc:
            text = fail_soft("qa", exc, emit)
        item = {"question": q, "answer": text, "what_if": wi_data, "at": now_ist().isoformat(timespec="seconds")}
        emit({"type": "qa_answer", "item": item})
        return {"qa_log": (state.get("qa_log") or []) + [item], "pending_question": None}

    def decision_maker(state: DebateState) -> dict:
        C = svc.ctx(state)
        emit = _emit()
        cand, inputs = state["candidates"][state["current"]], state["inputs"]
        emit({"type": "agent_start", "agent": "decision_maker", "symbol": cand["symbol"]})
        live_text, live = live_for(C, cand, emit, "decision_maker")
        try:
            prose, thesis = svc.brains.decision_maker(cand, inputs, live_text, emit)
        except LLMUnavailable as exc:
            fail_soft("decision_maker", exc, emit)
            thesis = Thesis(decision="NO_SETUP", no_setup_reason=f"LLM unavailable: {exc}")
        v = verify(thesis, cand, flatten(cand), inputs, s, C.md, live)
        v["underlying"] = cand["symbol"]
        emit({"type": "agent_done", "agent": "decision_maker", "data": thesis.model_dump()})
        emit({"type": "verify", "data": {k: v[k] for k in v if k != "thesis"}})
        return {"verified": v, "resume_to": "betrayer"}

    def betrayer(state: DebateState) -> dict:
        C = svc.ctx(state)
        emit = _emit()
        cand, inputs, v = state["candidates"][state["current"]], state["inputs"], state["verified"]
        emit({"type": "agent_start", "agent": "betrayer", "symbol": cand["symbol"]})
        evs = cand.get("events") or []
        tags = trade_tags(v, cand, evs)
        with session_scope() as db:
            matched = lessons_mod.matching(db, tags, state.get("user_id"))
            if matched:
                lessons_mod.mark_triggered(db, [m["id"] for m in matched])
        emit({"type": "lessons", "items": matched, "tags": tags})
        live_text, live = live_for(C, cand, emit, "betrayer")
        try:
            _, out = svc.brains.betrayer(cand, inputs, v, matched, live_text, emit)
            objections = [o.model_dump() for o in out.objections]
            pre_mortem = out.pre_mortem
        except LLMUnavailable as exc:
            fail_soft("betrayer", exc, emit)
            objections, pre_mortem = [], ""
        flat = flatten(cand)
        for o in objections:  # the Betrayer must not invent numbers either
            good, bad = check_evidence(o.get("evidence") or [], flat)
            o["evidence"], o["bad_evidence"] = good, bad
        raised = {o.get("lesson_key") for o in objections}
        for l in matched:  # never let a matching lesson slip through
            if l["key"] not in raised:
                objections.append(Objection(id=f"O{len(objections) + 1}", severity=l["severity"], category="lesson",
                                            claim=l["text"], lesson_key=l["key"]).model_dump() | {"added_by": "code"})
        px = (live.get(v["instrument_key"]) or {}).get("ltp")
        zone_lo, zone_hi = v["thesis"].get("entry_zone_low"), v["thesis"].get("entry_zone_high")
        if px and zone_lo and zone_hi and not (zone_lo <= px <= zone_hi):
            objections.append(Objection(id=f"O{len(objections) + 1}", severity="major", category="live_price",
                                        claim=f"Live price {px:.2f} is outside the entry zone {zone_lo:.2f}-{zone_hi:.2f}.",
                                        evidence=[Evidence(test_id="live", metric="ltp", value=px)]).model_dump() | {"added_by": "code"})
        emit({"type": "agent_done", "agent": "betrayer", "data": {"objections": objections, "pre_mortem": pre_mortem}})
        return {"objections": objections, "pre_mortem": pre_mortem, "lessons": matched, "tags": tags}

    def rebuttal(state: DebateState) -> dict:
        C = svc.ctx(state)
        emit = _emit()
        cand = state["candidates"][state["current"]]
        emit({"type": "agent_start", "agent": "rebuttal", "symbol": cand["symbol"]})
        live_text, _ = live_for(C, cand, emit, "rebuttal")
        try:
            _, out = svc.brains.rebuttal(cand, state["inputs"], state["verified"], state["objections"], live_text, emit)
            items = [i.model_dump() for i in out.items]
        except LLMUnavailable as exc:
            fail_soft("rebuttal", exc, emit)
            items = []
        emit({"type": "agent_done", "agent": "rebuttal", "data": {"items": items}})
        return {"rebuttal": items}

    def debate_done(state: DebateState) -> dict:
        return {"resume_to": "risk_gate", "review_pending": bool(state["inputs"].get("review_before_verdict", True))}

    def risk_gate(state: DebateState) -> dict:
        C = svc.ctx(state)
        emit = _emit()
        with session_scope() as db:
            js = journal_state(db, state.get("user_id"))
        g = gate_check(state["verified"], state["inputs"], js, s, svc.broker_state(C))
        emit({"type": "gate", "data": g})
        if not g["passed"]:
            failed = [r for r in g["rules"] if not r["ok"]]
            v = Verdict(decision="SKIP", confidence=0.0, summary="Blocked by the risk gate: " + "; ".join(f"{r['rule']} ({r['detail']})" for r in failed),
                        top_risk=failed[0]["rule"]).model_dump() | {"decided_by": "gate"}
            return {"gate": g, "verdict": v}
        return {"gate": g}

    def judge(state: DebateState) -> dict:
        C = svc.ctx(state)
        emit = _emit()
        cand, v = state["candidates"][state["current"]], state["verified"]
        emit({"type": "agent_start", "agent": "judge", "symbol": cand["symbol"]})
        live_text, live = live_for(C, cand, emit, "judge")
        try:
            _, verdict = svc.brains.judge(cand, state["inputs"], v, state["objections"], state.get("rebuttal") or [],
                                          state.get("qa_log") or [], live_text, emit)
            out = verdict.model_dump()
        except LLMUnavailable as exc:
            fail_soft("judge", exc, emit)
            out = Verdict(decision="SKIP", summary=f"Judge unavailable ({exc}); defaulting to SKIP.").model_dump()
        notes = []
        fatal_ids = {o["id"] for o in state["objections"] if o["severity"] == "fatal"}
        ruled = {r["objection_id"]: r["status"] for r in out["rulings"]}
        unresolved_fatal = [i for i in fatal_ids if ruled.get(i, "unresolved") == "unresolved"]
        if unresolved_fatal and out["decision"] != "SKIP":
            notes.append(f"Changed to SKIP: fatal objection(s) {', '.join(sorted(unresolved_fatal))} unresolved.")
            out["decision"] = "SKIP"
        px = (live.get(v["instrument_key"]) or {}).get("ltp")
        lo, hi = v["thesis"].get("entry_zone_low"), v["thesis"].get("entry_zone_high")
        if out["decision"] == "TAKE" and px and lo and hi and not (lo <= px <= hi):
            notes.append(f"Changed to WAIT: live price {px:.2f} is outside the entry zone.")
            out["decision"], out["wait_trigger"] = "WAIT", f"Price back inside {lo:.2f}-{hi:.2f}"
        if out["decision"] == "WAIT" and not out.get("wait_trigger"):
            out["wait_trigger"] = f"Price inside the entry zone {lo}-{hi} with the setup still active"
        out.update({"decided_by": "judge", "code_notes": notes, "unresolved_fatal": len(unresolved_fatal), "live_price": px})
        emit({"type": "agent_done", "agent": "judge", "data": out})
        return {"verdict": out}

    def record(state: DebateState) -> dict:
        emit = _emit()
        cand, v = state["candidates"][state["current"]], state.get("verified") or {}
        verdict = state.get("verdict")
        if v.get("status") != "PROPOSE":
            decision, by = "NO_SETUP", "decision_maker" if not v.get("notes") else "verifier"
        else:
            decision, by = verdict["decision"], verdict.get("decided_by", "judge")
        trigger = (verdict or {}).get("wait_trigger")
        if v.get("watch") and v.get("status") == "PROPOSE":
            info = SETUP_INFO.get((v.get("setup_id") or "").split(".")[1] if "." in (v.get("setup_id") or "") else "", {})
            trigger = trigger or f"Wait for the {info.get('name', v.get('setup_id'))} signal: {info.get('what', 'the setup must fire first')}"
            if decision == "TAKE":
                decision, by = "WAIT", "watch_mode"
                verdict = {**(verdict or {}), "summary": "The debate passed this trade, but its signal has not fired yet, "
                           "so it is a conditional call: place it only once the trigger below happens. "
                           + ((verdict or {}).get("summary") or "")}
        tags = state.get("tags") or (trade_tags(v, cand, cand.get("events") or []) if v.get("status") == "PROPOSE" else [])
        with session_scope() as db:
            row = Decision(
                user_id=state.get("user_id"), run_id=state["run_id"], underlying=cand["symbol"], instrument_key=v.get("instrument_key"),
                contract=v.get("contract"), strategy=v.get("strategy"), direction=v.get("direction"),
                setup_id=v.get("setup_id"), decision=decision, decided_by=by, entry=v.get("entry"), stop=v.get("stop"),
                target=v.get("target"), time_stop_days=v.get("time_stop_days"), lots=v.get("lots"),
                lot_size=v.get("lot_size"), max_loss=v.get("max_loss"), capital_used=v.get("capital_used"),
                reward_risk=v.get("reward_risk"), expected_value=v.get("expected_value"),
                confidence=(verdict or {}).get("confidence"), tags=tags,
                fatal_objections=sum(1 for o in state.get("objections") or [] if o["severity"] == "fatal"),
                objections=state.get("objections") or [], thesis=v, verdict=verdict or {}, qa_log=state.get("qa_log") or [],
                outcome_status="pending" if v.get("status") == "PROPOSE" else "na",
            )
            db.add(row)
            db.flush()
            decision_id = row.id
        result = {"decision_id": decision_id, "symbol": cand["symbol"], "decision": decision, "decided_by": by,
                  "contract": v.get("contract"), "label": v.get("label") or v.get("contract"),
                  "instrument_key": v.get("instrument_key"), "strategy": v.get("strategy"),
                  "entry": v.get("entry"), "stop": v.get("stop"), "target": v.get("target"), "lots": v.get("lots"),
                  "lot_size": v.get("lot_size"), "max_loss": v.get("max_loss"), "capital_used": v.get("capital_used"),
                  "reward_risk": v.get("reward_risk"), "expected_value": v.get("expected_value"),
                  "p_target": v.get("p_used") if v.get("status") == "PROPOSE" else None,
                  "odds": (cand.get("odds") or {}).get(v.get("instrument_key") or ""),
                  "confidence": (verdict or {}).get("confidence"), "summary": (verdict or {}).get("summary") or "; ".join(v.get("notes") or []),
                  "top_risk": (verdict or {}).get("top_risk"), "wait_trigger": trigger, "watch": bool(v.get("watch")),
                  "direction": v.get("direction"), "setup_id": v.get("setup_id"), "action": _action(v),
                  "time_stop_days": v.get("time_stop_days"), "unresolved_fatal": (verdict or {}).get("unresolved_fatal", 0),
                  "legs": v.get("legs"), "credit": v.get("credit"), "worst_case_loss": v.get("worst_case_loss"),
                  "notes": v.get("notes") or []}
        emit({"type": "verdict", "data": result})
        return {"results": (state.get("results") or []) + [result]}

    # ------------------------------------------------------------ wiring
    g = StateGraph(DebateState)
    for name, fn in [("prepare", prepare), ("next_candidate", next_candidate), ("check_pause", check_pause),
                     ("pause_gate", pause_gate), ("answer", answer), ("decision_maker", decision_maker),
                     ("betrayer", betrayer), ("rebuttal", rebuttal), ("debate_done", debate_done),
                     ("risk_gate", risk_gate), ("judge", judge), ("record", record), ("apply_budget", apply_budget)]:
        g.add_node(name, fn)
    g.add_edge(START, "prepare")
    g.add_edge("prepare", "next_candidate")
    g.add_conditional_edges("next_candidate", lambda st: END if st.get("current") is None else "check_pause")
    def resume_target(st: DebateState) -> str:
        v = st.get("verified")  # a budget edit can make the current proposal stop fitting
        if v is not None and v.get("status") != "PROPOSE" and st["resume_to"] in ("betrayer", "risk_gate"):
            return "record"
        return st["resume_to"]

    g.add_conditional_edges("check_pause", lambda st: "pause_gate" if st.get("pausing") else resume_target(st))
    g.add_conditional_edges("pause_gate", lambda st: {"ask": "answer", "budget": "apply_budget"}.get(st.get("pause_action") or "", resume_target(st)))
    g.add_edge("answer", "pause_gate")
    g.add_edge("apply_budget", "pause_gate")
    g.add_conditional_edges("decision_maker",
                            lambda st: "check_pause" if (st.get("verified") or {}).get("status") == "PROPOSE" else "record")
    g.add_conditional_edges("betrayer",
                            lambda st: "rebuttal" if any(o["severity"] == "fatal" for o in st.get("objections") or []) else "debate_done")
    g.add_edge("rebuttal", "debate_done")
    g.add_edge("debate_done", "check_pause")
    g.add_conditional_edges("risk_gate", lambda st: "record" if st.get("verdict") else "judge")
    g.add_edge("judge", "record")
    g.add_edge("record", "next_candidate")
    return g.compile(checkpointer=checkpointer)


def shortlist(per_symbol: dict, debated: set[str], limit: int = 15) -> list[dict]:
    """Contracts that fit the budget, ranked by the chance of hitting YOUR target before the stop (no strategy needed)."""
    rows = []
    for r in rank_fits(per_symbol, debated, limit):
        f, o = r["f"], r["odds"]
        rows.append({**fit_row(f), "symbol": r["symbol"], "debated": r["debated"], "stop": f.get("stop"), "target": f.get("target"),
                     "volume_lots": f.get("volume_lots"), **o})
    return rows


def _no_trade(inp: dict, funnel: dict, misses: list[dict]) -> dict:
    """Why nothing was debated, and the smallest change to your budget that would let a trade in."""
    closest = min(misses, key=lambda m: m["risk_per_lot"]) if misses else None
    out: dict[str, Any] = {"type": "no_trade", "closest": closest}
    cap = float(inp.get("capital") or 0)
    if not funnel.get("fitting"):
        out["reason"] = "No contract fits your capital and max loss today."
        if closest and cap:
            out["need_risk_pct"] = round(closest["risk_per_lot"] / cap * 100 + 0.05, 1)
            out["need_capital"] = round(closest["cost_per_lot"])
    else:
        out["reason"] = ("Some contracts fit your budget, but no strategy has a positive track record on those "
                         "symbols right now, so the agents had nothing honest to argue for.")
    return out


def _action(v: dict) -> str | None:
    """Plain-English order line, e.g. 'BUY 1 lot (75 qty) NIFTY 24500 CE @ 112.5'."""
    if not v.get("contract") or not v.get("entry"):
        return None
    strat = v.get("strategy") or ""
    side = "SELL" if strat in ("SHORT_FUT", "BULL_PUT_SPREAD", "BEAR_CALL_SPREAD") else "BUY"
    lots, ls = v.get("lots") or 1, v.get("lot_size") or 1
    return f"{side} {lots} lot{'s' if lots != 1 else ''} ({lots * ls} qty) {v.get('label') or v['contract']} @ \u20b9{v['entry']}"


def _pending_budget(run_id: str) -> dict | None:
    with session_scope() as db:
        rows = db.scalars(select(BudgetChange).where(BudgetChange.run_id == run_id, BudgetChange.applied_at.is_(None))
                          .order_by(BudgetChange.id)).all()
        if not rows:
            return None
        merged: dict = {}
        for r in rows:
            merged.update(r.inputs or {})
            r.applied_at = utcnow()
        return merged


def _on_the_table(cand: dict, limit: int = 6) -> list[dict]:
    """The contracts the agents will choose between for this symbol, so the UI can name them."""
    out = []
    for f in (cand.get("fits") or [])[:limit]:
        out.append({"instrument_key": f.get("instrument_key"), "trading_symbol": f.get("trading_symbol"),
                    "label": f.get("label"), "kind": f.get("kind"), "strategy": f.get("strategy"), "entry": f.get("entry_price"),
                    "lot_size": f.get("lot_size"), "lots": f.get("lots")})
    return out


def _news_for(symbol: str, hours: int) -> list[dict]:
    try:
        return news_for_symbol(symbol, hours)
    except Exception as exc:  # news is context, never a reason to fail a debate
        log.info("news unavailable for %s: %s", symbol, exc)
        return []


def _log_iv(symbol: str, atm_iv: float | None) -> list[float]:
    """Store today's ATM IV and return the history (for IV percentile once 60+ days exist)."""
    today = today_ist()
    with session_scope() as db:
        if atm_iv:
            row = db.scalar(select(IVHistory).where(IVHistory.day == today, IVHistory.underlying == symbol))
            if row:
                row.atm_iv = atm_iv
            else:
                db.add(IVHistory(day=today, underlying=symbol, atm_iv=atm_iv))
        rows = db.scalars(select(IVHistory.atm_iv).where(IVHistory.underlying == symbol).order_by(IVHistory.day)).all()
    return list(rows)


__all__ = ["build_graph", "Services", "DebateState"]
_ = (Any, datetime, IST)
