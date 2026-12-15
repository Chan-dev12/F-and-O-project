"use client";

import { use, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { api, openStream, post } from "@/lib/api";
import { clock, pct, pctRaw, price, rMult, rupees, setupLabel, signedRupees, strategyLabel, strategySign } from "@/lib/format";
import BudgetFields, { Budget, budgetError } from "@/components/BudgetFields";
import Info, { InfoText, VerdictChip } from "@/components/Info";
import TradeDialog from "@/components/TradeDialog";
import ChanceBadge from "@/components/ChanceBadge";
import OrderTicket from "@/components/OrderTicket";
import { ChartModal } from "@/components/PriceChart";
import { useDesk, marketOpen } from "@/components/Shell";

type Turn = {
  id: number;
  kind: "case" | "doubt" | "rebuttal" | "judge" | "you" | "answer" | "system";
  symbol?: string;
  text: string;
  open: boolean;
  data?: any;
  verify?: any;
  lessons?: any[];
  live?: Record<string, any>;
  models?: string;
  contract?: string; // the exact contract this turn argues about
};
type S = {
  status: string;
  stage: string;
  doneStages: string[];
  funnel: any;
  budgets: Record<string, any>;
  tests: Record<string, any[]>;
  context: Record<string, any>;
  options: Record<string, any>;
  candidates: any[];
  turns: Turn[];
  results: any[];
  paused: any;
  error: string;
  lastId: number;
  inputs: any;
  noTrade: any;
  shortlist: any;
  debating: Record<string, { contracts: any[]; proposal?: string }>; // per symbol: what is on the table, what was proposed
  current?: string;
};

const init: S = { status: "running", stage: "data", doneStages: [], funnel: null, budgets: {}, tests: {}, context: {}, options: {},
  candidates: [], turns: [], results: [], paused: null, error: "", lastId: 0, inputs: null, noTrade: null, shortlist: null, debating: {} };

function describeBudget(c: Record<string, any>) {
  const parts: string[] = [];
  if (c.capital != null) parts.push(`capital ${rupees(c.capital)}`);
  if (c.risk_pct != null) parts.push(`max loss ${c.risk_pct}%`);
  if (c.target_r != null) parts.push(`target ${c.target_r}×`);
  if (c.tolerance_pct != null) parts.push(`stretch ${c.tolerance_pct}%`);
  if (c.hold_days != null) parts.push(`hold ${c.hold_days} days`);
  return parts.join(", ");
}
// readable contract name, e.g. "NIFTY 29 Dec 26500 Call" (the raw broker symbol is only a fallback)
function nameOf(x: any): string {
  return x?.label || x?.trading_symbol || x?.contract || "";
}
const OPTION_KINDS = ["CE", "PE", "SPREAD"];
// when only the cash stock or future reaches the debate, say why no option of it did
function optionsWhy(symbol: string, contracts: any[], b: any): string {
  if (!b || contracts.some((c) => OPTION_KINDS.includes(c.kind))) return "";
  const rejects = Object.entries<number>(b.rejects || {});
  const skipped = rejects.find(([k]) => k.startsWith("options"));
  if (skipped?.[0] === "options not allowed for this type") return ` No ${symbol} options: they are turned off in your settings.`;
  if (skipped) return ` No ${symbol} options were checked: ${skipped[0].replace(/^options: /, "")}.`;
  const fitting = (b.fit_list || []).filter((f: any) => OPTION_KINDS.includes(f.kind));
  if (fitting.length) return ` ${fitting.length} ${symbol} option${fitting.length === 1 ? "" : "s"} fit your budget but none was picked for this debate.`;
  const c = b.closest;
  if (c && (/ (Call|Put)$/.test(nameOf(c)) || /(CE|PE)$/.test(c.trading_symbol || ""))) {
    return ` No ${symbol} option fits your budget: the nearest, ${nameOf(c)}, is ${c.reason}.`;
  }
  const top = rejects.find(([k]) => !/^(stock|future|spread):/.test(k));
  return top ? ` No ${symbol} option passed the filter (most were dropped as: ${top[0]}).` : "";
}
function debatingLine(symbol: string, contracts: any[], b?: any): string {
  const names = contracts.map(nameOf).filter(Boolean);
  const why = optionsWhy(symbol, contracts, b);
  if (!names.length) return `Now debating ${symbol}.${why}`;
  const shown = names.slice(0, 4).join(", ");
  const more = names.length > 4 ? ` and ${names.length - 4} more` : "";
  return `Now debating ${symbol}. Contracts on the table: ${shown}${more}.${why}`;
}
const KIND: Record<string, Turn["kind"]> = { decision_maker: "case", betrayer: "doubt", rebuttal: "rebuttal", judge: "judge", qa: "answer" };
let seq = 0;

function lastOpen(turns: Turn[], kind: Turn["kind"]) {
  for (let i = turns.length - 1; i >= 0; i--) if (turns[i].kind === kind) return turns[i].open ? i : -1;
  return -1;
}

function reducer(s: S, ev: { name: string; data: any }): S {
  const { name, data } = ev;
  const p = data?.payload ?? data;
  const agent: string | undefined = data?.agent ?? p?.agent;
  const turns = [...s.turns];
  const upd = (i: number, patch: Partial<Turn>) => { turns[i] = { ...turns[i], ...patch }; };
  const ensure = (kind: Turn["kind"], symbol?: string) => {
    let i = lastOpen(turns, kind);
    if (i < 0) { turns.push({ id: ++seq, kind, symbol, text: "", open: true }); i = turns.length - 1; }
    return i;
  };
  const next = { ...s, lastId: data?.id ?? s.lastId };
  switch (name) {
    case "stage": {
      const done = p.status === "done" ? Array.from(new Set([...s.doneStages, p.stage])) : s.doneStages;
      return { ...next, stage: p.status === "done" ? s.stage : p.stage, doneStages: done, funnel: p.detail && typeof p.detail === "object" ? p.detail : s.funnel };
    }
    case "budget": return { ...next, budgets: { ...s.budgets, [p.symbol]: p.summary } };
    case "test": return { ...next, tests: { ...s.tests, [p.symbol]: [...(s.tests[p.symbol] || []), p.test] } };
    case "context": return { ...next, context: { ...s.context, [p.symbol]: { ...p.context, similar_days: p.similar_days } } };
    case "option_tests": return { ...next, options: { ...s.options, [p.symbol]: p.data } };
    case "candidates": {
      const debating = { ...s.debating };
      for (const c of p.items || []) debating[c.symbol] = { ...debating[c.symbol], contracts: c.contracts || [] };
      return { ...next, candidates: p.items, debating, stage: "debate", doneStages: Array.from(new Set([...s.doneStages, "data", "filter", "tests"])) };
    }
    case "candidate_start": {
      const contracts = p.contracts || s.debating[p.symbol]?.contracts || [];
      turns.push({ id: ++seq, kind: "system", symbol: p.symbol, text: debatingLine(p.symbol, contracts, s.budgets[p.symbol]), open: false });
      return { ...next, turns, current: p.symbol, debating: { ...s.debating, [p.symbol]: { contracts } } };
    }
    case "agent_start": {
      const k = KIND[p.agent];
      // the Decision Maker picks the contract; everyone after argues about that one
      const contract = k === "case" ? undefined : s.debating[p.symbol]?.proposal;
      turns.push({ id: ++seq, kind: k, symbol: p.symbol, text: "", open: true, contract });
      return { ...next, turns };
    }
    case "live": { const k = KIND[p.agent]; if (!k) return next; const i = ensure(k); upd(i, { live: p.prices }); return { ...next, turns }; }
    case "token": { const k = KIND[agent || ""]; if (!k) return next; const i = ensure(k); upd(i, { text: turns[i].text + (p.text || "") }); return { ...next, turns }; }
    case "token_reset": { const k = KIND[agent || ""]; const i = lastOpen(turns, k); if (i >= 0) upd(i, { text: "" }); return { ...next, turns }; }
    case "llm_used": { const k = KIND[agent || ""]; const i = lastOpen(turns, k); if (i >= 0) upd(i, { models: `${p.model} with key ${p.key}` }); return { ...next, turns }; }
    case "agent_done": { const k = KIND[p.agent]; const i = lastOpen(turns, k); if (i >= 0) upd(i, { data: p.data, open: false }); return { ...next, turns }; }
    case "agent_error": { const k = KIND[p.agent]; const i = ensure(k); upd(i, { text: turns[i].text + `\n(${p.message})` }); return { ...next, turns }; }
    case "verify": {
      const contract = p.data?.status === "PROPOSE" ? nameOf(p.data) || undefined : undefined;
      for (let i = turns.length - 1; i >= 0; i--) if (turns[i].kind === "case") { upd(i, { verify: p.data, contract: contract ?? turns[i].contract }); break; }
      const sym = p.data?.underlying || s.current;
      const debating = sym && contract ? { ...s.debating, [sym]: { ...s.debating[sym], contracts: s.debating[sym]?.contracts || [], proposal: contract } } : s.debating;
      return { ...next, turns, debating };
    }
    case "lessons": { const i = ensure("doubt"); upd(i, { lessons: p.items }); return { ...next, turns }; }
    case "qa_question": turns.push({ id: ++seq, kind: "you", text: p.question, open: false }); return { ...next, turns };
    case "qa_answer": { const i = ensure("answer"); upd(i, { open: false, data: p.item }); return { ...next, turns }; }
    case "no_trade": return { ...next, noTrade: p };
    case "shortlist": return { ...next, shortlist: p };
    case "verdict": return { ...next, results: [...s.results, p.data], stage: "verdict", turns };
    case "paused": return { ...next, status: "paused", paused: p.payload };
    case "resumed": return { ...next, status: "running", paused: null };
    case "pause_requested": return { ...next, status: "pausing" };
    case "budget_pending": turns.push({ id: ++seq, kind: "system", text: `Budget change requested: ${describeBudget(p.changed || {})}`, open: false }); return { ...next, turns };
    case "budget_changed": turns.push({ id: ++seq, kind: "system", text: `Budget updated. ${p.note || ""}`, open: false }); return { ...next, turns, inputs: p.inputs };
    case "done": return { ...next, status: "completed", doneStages: ["data", "filter", "tests", "debate", "verdict"], funnel: p.funnel || s.funnel };
    case "error": return { ...next, status: "failed", error: p.message };
    case "end": return { ...next, status: data?.status || s.status };
    default: return next;
  }
}

const STAGES = [
  ["data", "Market data"],
  ["filter", "Budget filter"],
  ["tests", "Strategy tests"],
  ["debate", "Debate"],
  ["verdict", "Verdict"],
];

export default function RunPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [s, dispatch] = useReducer(reducer, init);
  const [meta, setMeta] = useState<any>(null);
  const [run, setRun] = useState<any>(null);
  const { watch, quotes, setRunId } = useDesk();
  const inputs = s.inputs || run?.inputs;

  useEffect(() => {
    setRunId(id);
    return () => setRunId(null);
  }, [id, setRunId]);

  useEffect(() => {
    api(`/runs/${id}`).then(setRun).catch(() => {});
    api("/meta").then(setMeta).catch(() => {});
    const stop = openStream(`/runs/${id}/stream`, (name, data) => dispatch({ name, data }));
    return stop;
  }, [id]);

  // put the debated instruments on the live tape
  const watched = useMemo(() => {
    const items: { key: string; name: string }[] = s.results.filter((r) => r.instrument_key).map((r) => ({ key: r.instrument_key, name: nameOf(r) }));
    const recent: { key: string; name: string }[] = [];
    for (const t of s.turns) for (const [k, v] of Object.entries<any>(t.live || {})) recent.push({ key: k, name: v.name });
    return [...items, ...recent.slice(-6)];
  }, [s.turns, s.results]);
  useEffect(() => { if (watched.length) watch(watched.slice(0, 8)); }, [watched, watch]);
  useEffect(() => () => watch([]), [watch]);

  const symbols = Object.keys(s.tests);
  const stageIdx = STAGES.findIndex(([k]) => k === s.stage);

  return (
    <>
      <div className="head">
        <div>
          <h1>The debate</h1>
          {run?.llm_mode === "offline" && <p className="lede">Agents are in offline mode: add a Gemini key on the backend for real AI arguments.</p>}
        </div>
        {s.funnel && (
          <div className="funnel" aria-label="What the filter found">
            <span><b className="num">{s.funnel.examined ?? 0}</b>contracts checked</span>
            <span><b className="num">{s.funnel.fitting ?? 0}</b>fit your budget</span>
            <span><b className="num">{s.funnel.with_signal ?? 0}</b>with a working strategy</span>
            <span><b className="num">{s.funnel.debated ?? 0}</b>debated</span>
          </div>
        )}
      </div>

      {!marketOpen() && (
        <p className="panel warn-strip small">
          Market is closed (NSE: 9:15 am – 3:30 pm, Mon–Fri). The debate still runs on last-session prices, but treat every entry as
          a plan for the next open and re-check prices after 9:15.
        </p>
      )}

      {inputs && <BudgetBar id={id} inputs={inputs} status={s.status} meta={meta} />}

      <ol className="stages" aria-label="Progress">
        {STAGES.map(([k, label], i) => {
          const done = s.doneStages.includes(k) || (s.status === "completed");
          const now = !done && i === stageIdx;
          return (
            <li key={k} className={`stage ${done ? "done" : ""} ${now ? "now" : ""}`} aria-current={now ? "step" : undefined}>
              <span className="n">{i + 1}</span> {label}
            </li>
          );
        })}
      </ol>

      {s.status === "failed" && <div className="panel" role="alert"><h3>The run stopped</h3><p>{s.error || run?.error}</p></div>}

      <BestForTarget sl={s.shortlist} status={s.status} />
      <YourCall results={s.results} noTrade={s.noTrade} status={s.status} inputs={inputs} />

      <section className="panel">
            <div className="panel-title">
              <h2>Transcript</h2>
              <span className="small">{s.status === "running" ? "Live" : s.status === "paused" ? "Paused" : s.status === "pausing" ? "Pausing at the next turn" : "Closed"}</span>
            </div>
            {s.turns.length === 0 && (
              <p className="empty">
                {s.candidates.length === 0 && s.status === "completed"
                  ? (s.noTrade?.reason || "Nothing was debated today. See the panel above for what would let a trade in.")
                  : "The agents speak once the strategy tests finish."}
              </p>
            )}
            <div className="transcript">
              {s.turns.map((t) => <TurnView key={t.id} t={t} />)}
              {s.results.map((r) => <Seal key={r.decision_id} r={r} quotes={quotes}
                                          odds={r.odds ?? (s.shortlist?.items || []).find((x: any) => x.instrument_key === r.instrument_key)} />)}
            </div>
            {(s.status === "running" || s.status === "paused" || s.status === "pausing") && <AskBar id={id} s={s} />}
      </section>

      <div className="grid-2">
        <StrategyPanel symbols={symbols} s={s} meta={meta} />
        <BudgetPanel budgets={s.budgets} />
      </div>
    </>
  );
}

function debatedLabel(sym: string, s: S): string {
  if (!s.candidates.some((c) => c.symbol === sym)) return "";
  const d = s.debating[sym];
  if (d?.proposal) return ` (debated: ${d.proposal})`;
  const first = d?.contracts?.[0] ? nameOf(d.contracts[0]) : "";
  return first ? ` (debating: ${first}${d.contracts.length > 1 ? ` +${d.contracts.length - 1}` : ""})` : " (debated)";
}

function StrategyPanel({ symbols, s, meta }: { symbols: string[]; s: S; meta: any }) {
  const [pick, setPick] = useState<string>("");
  const sym = pick || s.candidates[0]?.symbol || symbols[0];
  const rows = (s.tests[sym] || []) as any[];
  const ctx = s.context[sym];
  const info = meta?.strategy_info || {};
  const tinfo: Record<string, InfoText> = meta?.test_info || {};
  const counts = rows.reduce((a: any, r: any) => ({ ...a, [r.verdict]: (a[r.verdict] || 0) + 1 }), {});
  return (
    <section className="panel">
      <div className="panel-title">
        <h2>Every strategy, verified <Info info={tinfo.verdict} label="strategy verdicts" /></h2>
        {symbols.length > 0 && (
          <select className="select" style={{ width: "auto" }} value={sym} onChange={(e) => setPick(e.target.value)} aria-label="Symbol">
            {symbols.map((x) => <option key={x} value={x}>{x}{debatedLabel(x, s)}</option>)}
          </select>
        )}
      </div>
      {rows.length === 0 && <p className="small">Backtests appear here as each one finishes.</p>}
      {rows.length > 0 && (
        <>
          <p className="small" style={{ marginTop: -6 }}>
            {sym}: {counts["working"] || 0} working, {counts["weak"] || 0} weak, {counts["not working"] || 0} not working,
            {" "}{counts["not enough trades"] || 0} with too few trades. Each is tested long and short over {rows[0]?.hold_days} days.
          </p>
          <div className="scroll-x">
            <table className="table tight">
              <thead>
                <tr><th>Strategy</th><th>Result</th><th className="r">Grade</th><th className="r">Trades</th><th className="r">Win rate</th><th className="r">Avg R</th><th className="r">Recent R</th></tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.test_id} className={r.signal_active ? "active" : ""}>
                    <td className="strat-name">
                      {r.name}<Info info={info[r.setup]} label={r.name} />
                      <span className="small">{r.direction === "long" ? "Long (buy)" : "Short (sell)"}</span>
                      {r.signal_active && <div className="live-flag">Signal today</div>}
                    </td>
                    <td><VerdictChip verdict={r.verdict} /></td>
                    <td className="r grade">{r.grade}</td>
                    <td className="r num">{r.n}</td>
                    <td className="r num">{pct(r.win_rate)}</td>
                    <td className={`r num ${r.avg_r > 0 ? "up" : r.avg_r < 0 ? "down" : ""}`}>{rMult(r.avg_r)}</td>
                    <td className={`r num ${r.oos_avg_r > 0 ? "up" : r.oos_avg_r < 0 ? "down" : ""}`}>{rMult(r.oos_avg_r)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {ctx && (
        <div className="facts" style={{ maxWidth: "none", marginTop: 18 }}>
          <div><span>Trend <Info info={tinfo["context.trend"]} /></span>{ctx.trend.label}, {pctRaw(ctx.trend.ret20_pct)} in 20 days</div>
          <div><span>Volatility <Info info={tinfo["context.volatility"]} /></span>{ctx.volatility.label}, HV20 {pctRaw(ctx.volatility.hv20_pct)}</div>
          <div><span>Gap risk <Info info={tinfo["context.gaps"]} /></span>{pctRaw(ctx.gaps.gap_days_pct, 0)} of days gap over 1%</div>
          <div><span>Vs Nifty <Info info={tinfo["context.relative"]} /></span>{ctx.relative.label}</div>
          {ctx.patterns && <div><span>Chart patterns <Info info={tinfo["context.patterns"]} /></span>{ctx.patterns.label}</div>}
          <div><span>Similar past days <Info info={tinfo["similar_days"]} /></span>
            {ctx.similar_days.k ? `${pctRaw(ctx.similar_days.pct_up, 0)} went up, avg ${pctRaw(ctx.similar_days.mean_fwd_ret_pct)}` : "not enough history"}</div>
        </div>
      )}
      {s.options[sym]?.contracts?.length > 0 && (
        <>
          <h3 style={{ marginTop: 22, marginBottom: 6 }}>Option contracts tested <Info info={tinfo["option.contract"]} /></h3>
          <div className="scroll-x">
            <table className="table">
              <thead><tr><th>Contract</th><th className="r">Premium</th><th className="r">Lots</th><th className="r">Odds of target</th><th className="r">Time decay</th><th className="r">IV ÷ HV</th></tr></thead>
              <tbody>
                {s.options[sym].contracts.map((t: any) => (
                  <tr key={t.instrument_key}>
                    <td>{nameOf(t)}</td><td className="r num">{price(t.entry)}</td><td className="r num">{t.lots}</td>
                    <td className="r num">{pct(t.hist_prob_target)}</td><td className="r num">{pctRaw(t.theta_burn_pct, 0)}</td>
                    <td className="r num">{t.iv_hv_ratio?.toFixed(2) ?? "–"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {s.options[sym]?.spreads?.length > 0 && (
        <>
          <h3 style={{ marginTop: 22, marginBottom: 6 }}>Spreads tested <Info info={tinfo["spread"]} label="spreads" /></h3>
          <p className="small" style={{ marginTop: 0 }}>
            Options are {s.options[sym].prefer_credit ? "expensive: credit spreads preferred" : "fairly priced: debit spreads or plain buys preferred"}
            {s.options[sym].atm_iv_hv_ratio ? ` (IV ÷ HV ${s.options[sym].atm_iv_hv_ratio.toFixed(2)})` : ""}.
          </p>
          <div className="scroll-x">
            <table className="table">
              <thead><tr><th>Spread</th><th className="r">Net</th><th className="r">Max profit / lot</th><th className="r">Max loss / lot</th><th className="r">Odds past breakeven</th><th className="r">Lots</th></tr></thead>
              <tbody>
                {s.options[sym].spreads.map((t: any) => (
                  <tr key={t.instrument_key}>
                    <td>{strategyLabel(t.strategy)}<span className="small" style={{ display: "block" }}>{nameOf(t)}</span></td>
                    <td className="r num">{price(t.entry)} {t.credit ? "cr" : "dr"}</td>
                    <td className="r num up">{rupees(t.max_profit_per_lot)}</td>
                    <td className="r num down">{rupees(t.max_loss_per_lot)}</td>
                    <td className="r num">{pct(t.hist_prob_breakeven)}</td>
                    <td className="r num">{t.lots}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {s.options[sym]?.oi?.some((o: any) => o.pcr != null) && <OIView oi={s.options[sym].oi.filter((o: any) => o.pcr != null)} info={tinfo["oi"]} />}
    </section>
  );
}

function OIView({ oi, info }: { oi: any[]; info?: InfoText }) {
  return (
    <>
      <h3 style={{ marginTop: 22, marginBottom: 8 }}>Open interest <Info info={info} label="open interest" /></h3>
      {oi.map((o) => (
        <div key={o.test_id} style={{ marginBottom: 12 }}>
          <div className="small" style={{ marginBottom: 6 }}>
            Expiry {o.expiry} · reading <b className={o.bias === "bullish" ? "up" : o.bias === "bearish" ? "down" : ""}>{o.bias}</b>
            {o.futures_buildup !== "n/a" ? ` · futures: ${o.futures_buildup}` : ""}
          </div>
          <div className="facts" style={{ maxWidth: "none", marginTop: 0 }}>
            <div><span>PCR (OI)</span>{o.pcr?.toFixed(2)}</div>
            <div><span>Max pain</span>{o.max_pain} ({pctRaw(o.max_pain_dist_pct)})</div>
            <div><span>Call wall (resistance)</span>{o.call_wall ?? "–"} <span className="small">+{pctRaw(o.call_wall_dist_pct)}</span></div>
            <div><span>Put wall (support)</span>{o.put_wall ?? "–"} <span className="small">−{pctRaw(o.put_wall_dist_pct)}</span></div>
          </div>
          {o.reasons?.length > 0 && <p className="note">{o.reasons.join("; ")}.</p>}
        </div>
      ))}
    </>
  );
}

function fitKind(f: any): string {
  if (f.kind === "CE") return "Call";
  if (f.kind === "PE") return "Put";
  if (f.kind === "FUT") return "Future";
  if (f.kind === "EQ") return "Stock";
  if (f.kind === "SPREAD") return f.strategy ? strategyLabel(f.strategy) : "Spread";
  return f.kind || "";
}

function BudgetPanel({ budgets }: { budgets: Record<string, any> }) {
  const list = Object.values<any>(budgets);
  if (!list.length) return null;
  const fitting = list.flatMap((b) => (b.fit_list || []).map((f: any) => ({ ...f, symbol: b.symbol })));
  const shown = fitting.length;
  const total = list.reduce((a, b) => a + (b.fits || 0), 0);
  return (
    <section className="panel">
      <div className="panel-title"><h2>Budget filter</h2><span className="small">Capital, max loss and lot size, checked first</span></div>
      <table className="table">
        <thead><tr><th>Symbol</th><th className="r">Checked</th><th className="r">Fit</th><th>Main reason others were dropped</th></tr></thead>
        <tbody>
          {list.map((b) => {
            const top = Object.entries<number>(b.rejects || {})[0];
            return (
              <tr key={b.symbol}>
                <td>{b.symbol}</td><td className="r num">{b.examined}</td><td className="r num">{b.fits}</td>
                <td className="small">
                  {top ? `${top[0]} (${top[1]})` : "–"}
                  {!b.fits && b.closest && (
                    <span style={{ display: "block" }}>Nearest: {nameOf(b.closest)}, {rupees(b.closest.cost_per_lot)} a lot ({b.closest.reason})</span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>

      <h3 style={{ marginTop: 22, marginBottom: 6 }}>Contracts that fit your budget</h3>
      {shown === 0 ? (
        <p className="small">Nothing fits your capital and max loss yet. The reasons above say what dropped each symbol.</p>
      ) : (
        <>
          <p className="small" style={{ marginTop: 0 }}>
            {total > shown ? `Showing ${shown} of ${total}, most liquid first.` : `${shown} contract${shown === 1 ? "" : "s"}, most liquid first.`}
            {" "}Price is per share; cost and risk are for the lots shown.
          </p>
          <div className="scroll-x">
            <table className="table tight">
              <thead>
                <tr><th>Contract</th><th>Type</th><th className="r">Price</th><th className="r">Lots</th><th className="r">Cost</th><th className="r">Max loss</th></tr>
              </thead>
              <tbody>
                {fitting.map((f) => (
                  <tr key={`${f.symbol}-${f.instrument_key}`}>
                    <td>{nameOf(f)}{f.dte != null && <span className="small" style={{ display: "block" }}>{f.dte} days to expiry</span>}</td>
                    <td>{fitKind(f)}</td>
                    <td className="r num">{price(f.entry)}</td>
                    <td className="r num">{f.lots} × {f.lot_size}</td>
                    <td className="r num">{rupees(f.capital_used ?? f.cost_per_lot)}</td>
                    <td className="r num down">{rupees(f.max_loss ?? f.risk_per_lot)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

const WHO: Record<string, [string, string]> = {
  case: ["Decision Maker", "argues for the trade"],
  doubt: ["Betrayer", "argues against it"],
  rebuttal: ["Decision Maker", "answers the fatal points"],
  judge: ["Judge", "decides"],
  you: ["You", "asked during the pause"],
  answer: ["Both agents", "answer with recalculated numbers"],
};

function TurnView({ t }: { t: Turn }) {
  if (t.kind === "system") return <div className="turn"><div className="speaker" /><h3>{t.text}</h3></div>;
  const [who, role] = WHO[t.kind];
  const cls = t.kind === "rebuttal" ? "case" : t.kind === "answer" ? "you" : t.kind;
  return (
    <div className={`turn ${cls}`}>
      <div className="speaker"><b>{who}</b>{role}</div>
      <div>
        {t.contract && <div className="small debating-on">Debating: <b>{t.contract}</b></div>}
        <div className={`speech ${t.open ? "caret" : ""}`}>{t.text.trim() || (t.open ? "" : "–")}</div>
        {t.live && Object.keys(t.live).length > 0 && (
          <div className="saw">
            Saw live: {Object.values<any>(t.live).map((q) => (
              <span key={q.name} className="num">{q.name} {price(q.ltp)}</span>
            ))}
            <span>at {clock(Object.values<any>(t.live)[0].ts)}</span>
          </div>
        )}
        {t.verify && <VerifyView v={t.verify} />}
        {t.kind === "doubt" && t.lessons && t.lessons.length > 0 && (
          <div className="lesson-hit">
            <b>Your own lessons match this trade:</b>
            <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>{t.lessons.map((l) => <li key={l.key}>{l.text}</li>)}</ul>
          </div>
        )}
        {t.kind === "doubt" && t.data?.objections?.map((o: any) => (
          <div key={o.id} className={`objection ${o.severity}`}>
            <span className="sev">{o.id}, {o.severity}</span> ({o.category.replace("_", " ")}): {o.claim}
            {o.evidence?.length > 0 && <div className="ev">{o.evidence.map((e: any) => `${e.metric.replaceAll("_", " ")} ${e.value}`).join(", ")}</div>}
            {o.bad_evidence?.length > 0 && <div className="ev">Dropped {o.bad_evidence.length} number(s) that did not match the report.</div>}
          </div>
        ))}
        {t.kind === "doubt" && t.data?.pre_mortem && <p className="note"><b>Pre-mortem:</b> {t.data.pre_mortem}</p>}
        {t.kind === "rebuttal" && t.data?.items?.map((i: any) => (
          <p className="note" key={i.objection_id}><b>{i.objection_id}:</b> {i.concede ? "Conceded. " : ""}{i.response}</p>
        ))}
        {t.kind === "judge" && t.data?.rulings?.length > 0 && (
          <p className="note">{t.data.rulings.map((r: any) => `${r.objection_id} ${r.status}`).join(", ")}
            {t.data.code_notes?.length ? `. ${t.data.code_notes.join(" ")}` : ""}</p>
        )}
        {t.models && <p className="note">Answered by {t.models}</p>}
      </div>
    </div>
  );
}

function VerifyView({ v }: { v: any }) {
  if (v.status !== "PROPOSE") return <p className="note">Verifier: {v.notes?.join(" ") || "no trade proposed."}</p>;
  return (
    <>
      <div className="facts">
        <div><span>Instrument</span>{nameOf(v)}</div>
        <div><span>Strategy</span>{strategyLabel(v.strategy)}</div>
        <div><span>Setup</span>{setupLabel(v.setup_id)}</div>
        <div><span>Entry, stop, target</span><span className="num" style={{ display: "inline", color: "inherit", fontSize: 13.5 }}>{price(v.entry)}, {price(v.stop)}, {price(v.target)}</span></div>
        <div><span>Size</span>{v.lots} × {v.lot_size}</div>
        <div><span>Max loss</span>{rupees(v.max_loss)}</div>
        <div><span>Reward : risk</span>{v.reward_risk}</div>
        <div><span>Expected value</span>{rupees(v.expected_value)}{v.charges_estimated ? " (est. charges)" : ""}</div>
        {v.worst_case_loss != null && <div><span>Worst case</span>{rupees(v.worst_case_loss)}</div>}
        {v.credit && <div><span>Odds of profit (history)</span>{pct(v.pop)}</div>}
      </div>
      {v.legs && <Legs legs={v.legs} />}
      <p className="note">Checked by code: {v.good_evidence?.length || 0} cited numbers verified{v.bad_evidence?.length ? `, ${v.bad_evidence.length} dropped` : ""}. {v.notes?.join(" ")}</p>
    </>
  );
}

function Legs({ legs }: { legs: any[] }) {
  return (
    <div className="legs">
      {legs.map((l) => (
        <div className="leg" key={l.instrument_key}>
          <span className={`side-tag ${l.side === "BUY" ? "buy" : "sell"}`}>{l.side}</span>
          <span>{nameOf(l)}</span>
          <span className="num muted">@ {price(l.live ?? l.price)}</span>
        </div>
      ))}
    </div>
  );
}

function BudgetBar({ id, inputs, status, meta }: { id: string; inputs: any; status: string; meta: any }) {
  const router = useRouter();
  const [edit, setEdit] = useState(false);
  const [b, setB] = useState<Budget>({ capital: "", risk_pct: "", tolerance_pct: "", hold_days: "", target_r: "" });
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const minRR = meta?.rules?.min_reward_risk ?? 1.8;
  const finished = status === "completed" || status === "failed";
  const tr = inputs.target_r ?? meta?.rules?.target_r ?? 2;
  const maxLoss = (inputs.capital * inputs.risk_pct) / 100;
  const open = () => {
    setB({ capital: String(inputs.capital), risk_pct: String(inputs.risk_pct), tolerance_pct: String(inputs.tolerance_pct ?? 10),
           hold_days: String(inputs.hold_days), target_r: String(tr) });
    setMsg("");
    setEdit(true);
  };
  async function apply(e: React.FormEvent) {
    e.preventDefault();
    const bad = budgetError(b, minRR);
    if (bad) return setMsg(bad);
    const body = { capital: Number(b.capital), risk_pct: Number(b.risk_pct), tolerance_pct: Number(b.tolerance_pct),
                   hold_days: Number(b.hold_days), target_r: Number(b.target_r) };
    setBusy(true);
    try {
      if (finished) {
        const r = await post<{ id: string }>("/runs", { ...inputs, ...body });
        router.push(`/runs/${r.id}`);
        return;
      }
      const r = await post<{ applied: string }>(`/runs/${id}/budget`, body);
      setMsg(r.applied === "now" ? "Applied. The current proposal is being re-sized." : r.applied === "nothing changed" ? "Nothing changed." : "Saved. It applies before the next agent speaks.");
      setEdit(false);
    } catch (err: any) {
      setMsg(err.message);
    }
    setBusy(false);
  }
  return (
    <section className="panel" style={{ marginBottom: 16 }} aria-label="Budget">
      {!edit ? (
        <div className="budgetbar">
          <div className="item"><span>Capital</span><b className="num">{rupees(inputs.capital)}</b></div>
          <div className="item"><span>Max loss ({inputs.risk_pct}%)</span><b className="num down">−{rupees(maxLoss)}</b></div>
          <div className="item"><span>Target ({tr}×)</span><b className="num up">+{rupees(maxLoss * tr)}</b></div>
          <div className="item"><span>Stretch</span><b className="num">{inputs.tolerance_pct ?? 10}%</b></div>
          <div className="item"><span>Holding</span><b className="num">{inputs.hold_days} days</b></div>
          <button type="button" className="btn small" onClick={open}>{finished ? "Change budget and re-run" : "Edit budget"}</button>
        </div>
      ) : (
        <form onSubmit={apply} noValidate className="budget-form">
          <div className="panel-title">
            <h3>{finished ? "New budget for a fresh debate" : "Edit the budget while the agents debate"}</h3>
            <span className="small">{finished ? "Starts a new debate with the same symbols." : "Applied before the next agent turn; the current proposal is re-sized."}</span>
          </div>
          <BudgetFields value={b} onChange={(k, v) => setB({ ...b, [k]: v })} minRR={minRR}
                        dailyLossPct={meta?.rules?.daily_loss_limit_pct ?? 3} idPrefix="run" compact />
          <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
            <button type="button" className="btn ghost" onClick={() => setEdit(false)}>Cancel</button>
            <button className="btn primary" disabled={busy}>{busy ? "Applying…" : finished ? "Start new debate" : "Apply to this debate"}</button>
          </div>
        </form>
      )}
      {msg && <p className={msg.startsWith("Applied") || msg.startsWith("Saved") || msg === "Nothing changed." ? "note" : "error-text"} role="status">{msg}</p>}
    </section>
  );
}

/** Live count between the stop (max loss) and the target, for the proposed size. */
function LiveMeter({ r, live }: { r: any; live: number | null | undefined }) {
  if (live == null || r.entry == null || r.stop == null || r.target == null || !r.lots) return null;
  const sign = strategySign(r.strategy);
  const qty = r.lots * r.lot_size;
  const pnl = sign * (live - r.entry) * qty;
  const toStop = sign * (live - r.stop) * qty;
  const toTarget = sign * (r.target - live) * qty;
  const span = r.target - r.stop;
  const frac = span ? Math.min(Math.max((live - r.stop) / span, 0), 1) : 0.5;
  const entryFrac = span ? Math.min(Math.max((r.entry - r.stop) / span, 0), 1) : 0.5;
  const lossAtStop = sign * (r.stop - r.entry) * qty;
  const gainAtTarget = sign * (r.target - r.entry) * qty;
  return (
    <div className="livemeter" aria-label="Live profit and loss for the proposed size">
      <div className="track">
        <span className="entry" style={{ left: `${entryFrac * 100}%` }} title="Entry" />
        <span className="knob" style={{ left: `${frac * 100}%`, background: pnl >= 0 ? "var(--gain)" : "var(--loss)" }} />
      </div>
      <div className="ends">
        <span>Stop {price(r.stop)} · <b className="down num">{signedRupees(lossAtStop)}</b></span>
        <span>Target {price(r.target)} · <b className="up num">{signedRupees(gainAtTarget)}</b></span>
      </div>
      <div className="now">
        Live count if entered at {price(r.entry)}: <b className={`num ${pnl > 0 ? "up" : pnl < 0 ? "down" : ""}`}>{signedRupees(pnl)}</b>
        <span className="small"> · {rupees(Math.max(toStop, 0))} of room before the stop · {rupees(Math.max(toTarget, 0))} more to the target</span>
      </div>
    </div>
  );
}

function callLine(r: any): string {
  if (r.action) return r.action;
  if (!r.contract) return "";
  return `${strategyLabel(r.strategy)} ${r.lots ?? 1} × ${r.lot_size ?? 1} ${nameOf(r)} @ ${price(r.entry)}`;
}

function YourCall({ results, noTrade, status, inputs }: { results: any[]; noTrade: any; status: string; inputs: any }) {
  const done = status === "completed";
  const [chart, setChart] = useState<{ key: string; name: string } | null>(null);
  if (!results.length && !noTrade) {
    if (!done) return null;
    return (
      <section className="panel call-card" aria-label="Your call">
        <h2>Your call</h2>
        <p>No trade today. Nothing reached the debate.</p>
      </section>
    );
  }
  const order = { TAKE: 0, WAIT: 1, SKIP: 2, NO_SETUP: 3 } as Record<string, number>;
  const rows = [...results].sort((a, b) => (order[a.decision] ?? 9) - (order[b.decision] ?? 9));
  const c = noTrade?.closest;
  return (
    <section className="panel call-card" aria-label="Your call">
      <div className="panel-title">
        <h2>Your call</h2>
        <span className="small">{done ? "Final" : "Updating as each debate ends"}</span>
      </div>
      {rows.length > 0 && (
        <ul className="calls">
          {rows.map((r) => (
            <li key={r.decision_id} className={`call ${String(r.decision).toLowerCase()}`}>
              <span className="tag">{r.decision === "NO_SETUP" ? "NO TRADE" : r.decision}</span>
              <div>
                {r.decision === "TAKE" && r.contract && <b>{callLine(r)}</b>}
                {r.decision === "WAIT" && r.contract && (
                  <>
                    <b>If triggered: {callLine(r)}</b>
                    {r.wait_trigger && <div className="small">Trigger: {r.wait_trigger}</div>}
                  </>
                )}
                {(r.decision === "SKIP" || r.decision === "NO_SETUP" || !r.contract) && (
                  <b>{r.symbol}: no trade{r.contract ? ` (rejected ${callLine(r)})` : ""}</b>
                )}
                {r.contract && r.decision !== "NO_SETUP" && (
                  <div className="small num">
                    Stop {price(r.stop)} · Target {price(r.target)} · Max loss {rupees(r.max_loss)}
                    {r.time_stop_days ? ` · Exit within ${r.time_stop_days} days` : ""}
                  </div>
                )}
                {(r.decision === "SKIP" || r.decision === "NO_SETUP") && (r.top_risk || r.summary) && (
                  <div className="small">{r.top_risk || r.summary}</div>
                )}
                {r.instrument_key && (
                  <button type="button" className="btn ghost small" onClick={() => setChart({ key: r.instrument_key, name: r.contract || r.symbol })}>
                    Show chart
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
      {chart && <ChartModal instrumentKey={chart.key} title={chart.name} option={/(CE|PE)/.test(chart.name)} onClose={() => setChart(null)} />}
      {noTrade && (
        <div className="no-trade">
          <p><b>No trade today.</b> {noTrade.reason}</p>
          {c && (
            <p className="small">
              Closest idea: {nameOf(c)} at {price(c.entry)} ({c.lot_size} qty per lot) costs {rupees(c.cost_per_lot)} and risks {rupees(c.risk_per_lot)} per lot
              {noTrade.need_risk_pct ? `. With your capital${inputs?.capital ? ` of ${rupees(inputs.capital)}` : ""}, it needs a max loss of about ${noTrade.need_risk_pct}% per trade` : ""}.
              {" "}You can raise it with “Edit budget” above or start a new run; only do that if you can really afford that loss.
            </p>
          )}
        </div>
      )}
    </section>
  );
}

function Seal({ r, quotes, odds }: { r: any; quotes: Record<string, any>; odds?: any }) {
  // same odds model as every other trade box; the debate's own (often rosier) estimate goes in the tooltip
  const chance = odds?.p_target ?? r.p_target;
  const chanceTip = odds?.p_target != null && r.p_target != null && Math.abs(odds.p_target - r.p_target) >= 0.1
    ? `Odds model: ${Math.round(odds.p_target * 100)}% chance of reaching the target before the stop. The debate assumed `
      + `${Math.round(r.p_target * 100)}% from the strategy's track record. Estimates from past price moves, not promises.`
    : undefined;
  const [dialog, setDialog] = useState<null | "paper" | "real">(null);
  const [ticket, setTicket] = useState(false);
  const word = r.decision === "NO_SETUP" ? "No trade" : r.decision;
  const live = r.instrument_key ? quotes[r.instrument_key]?.ltp : null;
  return (
    <div className={`seal ${r.decision.toLowerCase()}`} aria-live="polite">
      {r.contract && r.decision !== "NO_SETUP" && <ChanceBadge p={chance} stop={odds?.p_stop} size="lg" title={chanceTip} />}
      <div className="word">{word}</div>
      <div>
        <div className="what">{r.symbol}{r.contract ? `: ${strategyLabel(r.strategy)} ${nameOf(r)}` : ""}</div>
        <div className="small">{r.summary}</div>
        {r.legs && <Legs legs={r.legs} />}
        {r.contract && (
          <div className="figs">
            <div><span>Entry</span><b className="num">{price(r.entry)}</b></div>
            <div><span>Live now</span><b className="num">{live ? price(live) : "…"}</b></div>
            <div><span>Stop</span><b className="num">{price(r.stop)}</b></div>
            <div><span>Target</span><b className="num">{price(r.target)}</b></div>
            <div><span>Size</span><b className="num">{r.lots} × {r.lot_size}</b></div>
            <div><span>{r.legs ? "Max loss (worst case)" : "Max loss"}</span><b className="num">{rupees(r.max_loss)}</b></div>
            <div><span>Confidence</span><b className="num">{pct(r.confidence)}</b></div>
            <div><span>Time stop</span><b className="num">{r.time_stop_days} days</b></div>
          </div>
        )}
        {r.contract && r.decision !== "NO_SETUP" && <LiveMeter r={r} live={live} />}
        {r.wait_trigger && <p className="note"><b>Wait for:</b> {r.wait_trigger}</p>}
        {r.top_risk && <p className="note"><b>Biggest risk:</b> {r.top_risk}</p>}
        {r.contract && (
          <div className="actions" style={{ marginTop: 12 }}>
            {r.decision !== "NO_SETUP" && r.decision !== "SKIP" && (
              <button className={`btn ${r.decision === "TAKE" ? "primary" : ""}`} onClick={() => setTicket(true)}>Place order…</button>
            )}
            <button className="btn" onClick={() => setDialog("paper")}>Log paper trade</button>
            <button className="btn ghost" onClick={() => setDialog("real")}>Log a trade I placed myself</button>
          </div>
        )}
      </div>
      {dialog && <TradeDialog mode={dialog} r={r} live={live} onClose={() => setDialog(null)} />}
      {ticket && <OrderTicket decisionId={r.decision_id} onClose={() => setTicket(false)} />}
    </div>
  );
}

function AskBar({ id, s }: { id: string; s: S }) {
  const [q, setQ] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const paused = s.status === "paused";
  useEffect(() => { if (paused) input.current?.focus(); }, [paused]);
  const call = async (body: any) => {
    setBusy(true);
    setErr("");
    try { await post(`/runs/${id}/resume`, body); setQ(""); } catch (e: any) { setErr(e.message); }
    setBusy(false);
  };
  async function ask(e: React.FormEvent) {
    e.preventDefault();
    if (!q.trim()) return setErr("Type a question first.");
    await call({ action: "ask", question: q.trim() });
  }
  if (!paused) {
    return (
      <div className="askbar">
        <div className="status">
          {s.status === "pausing" ? "The debate will pause at the next turn." : "Want to question the agents? Pause the debate first."}
        </div>
        <button className="btn" disabled={s.status === "pausing"} onClick={() => post(`/runs/${id}/pause`).catch((e) => setErr(e.message))}>Pause and ask</button>
        {err && <p className="error-text">{err}</p>}
      </div>
    );
  }
  return (
    <div className="askbar paused">
      <div className="status"><span className="dot" /> Paused {s.paused?.where} on {s.paused?.symbol}. Ask anything, or continue.</div>
      <form onSubmit={ask}>
        <input ref={input} className="input" value={q} onChange={(e) => { setQ(e.target.value); setErr(""); }}
               placeholder="What if I hold for 5 days?" aria-label="Your question" maxLength={500} />
        <button className="btn primary" disabled={busy}>Ask</button>
        <button type="button" className="btn" disabled={busy} onClick={() => call({ action: "continue" })}>Continue</button>
      </form>
      {err && <p className="error-text">{err}</p>}
      <div className="suggest">
        {["What if I hold for 5 days?", "What if I risk 1%?", "What if the target is 3R?", "Why not the stock instead?"].map((x) => (
          <button key={x} type="button" onClick={() => setQ(x)}>{x}</button>
        ))}
      </div>
    </div>
  );
}

function BestForTarget({ sl, status }: { sl: any; status: string }) {
  const [chart, setChart] = useState<{ key: string; name: string } | null>(null);
  if (!sl) {
    return status === "running" || status === "queued"
      ? <section className="panel call-card"><h2>Best contracts for your target</h2><p className="small">Checking every contract that fits your budget…</p></section>
      : null;
  }
  const items: any[] = sl.items || [];
  const pc = (x?: number) => (x == null ? "–" : `${Math.round(x * 100)}%`);
  const q = (f: any) => {
    if (f.kind !== "CE" && f.kind !== "PE") return f.symbol;
    const d = new Date(String(f.expiry).slice(0, 10) + "T00:00:00");
    return `${f.symbol} ${f.strike} ${f.kind} ${d.getDate()} ${d.toLocaleString("en-IN", { month: "short" }).toUpperCase()}`;
  };
  return (
    <section className="panel call-card" aria-label="Best contracts for your target">
      <div className="panel-title">
        <h2>Best contracts for your target</h2>
        <span className="small">Fit your budget · ranked by the chance of hitting your target first · hold {sl.hold_days} day{sl.hold_days > 1 ? "s" : ""}</span>
      </div>
      {items.length === 0 ? (
        <p className="small">Nothing fits your capital and max loss. See the Budget filter below for what dropped each symbol.</p>
      ) : (
        <div className="scroll-x">
          <table className="table tight">
            <thead>
              <tr><th>Buy</th><th className="r">Price</th><th className="r">Lots</th><th className="r">Target</th><th className="r">Stop</th>
                <th className="r">Hits target</th><th className="r">Hits stop</th><th className="r">Avg result / lot</th><th></th></tr>
            </thead>
            <tbody>
              {items.map((f, i) => (
                <tr key={f.instrument_key}>
                  <td><b>{f.label || f.trading_symbol}</b>{i === 0 && <span className="chip working" style={{ marginLeft: 6 }}>best odds</span>}
                    <span className="small" style={{ display: "block" }}>{f.dte} days to expiry · needs {f.move_to_target_pct > 0 ? "+" : ""}{f.move_to_target_pct}% in {f.symbol}{f.debated ? " · debated below" : ""}</span></td>
                  <td className="r num">{price(f.entry)}</td>
                  <td className="r num">{f.lots} × {f.lot_size}</td>
                  <td className="r num up">{price(f.target)}<span className="small" style={{ display: "block" }}>+{rupees(f.reward_lot)}/lot</span></td>
                  <td className="r num down">{price(f.stop)}<span className="small" style={{ display: "block" }}>−{rupees(f.risk_lot)}/lot</span></td>
                  <td className="r num"><ChanceBadge p={f.p_target} size="sm" label="" /></td>
                  <td className="r num">{pc(f.p_stop)}</td>
                  <td className={`r num ${f.exp_pnl_lot >= 0 ? "up" : "down"}`}>{f.exp_pnl_lot >= 0 ? "+" : "−"}{rupees(Math.abs(f.exp_pnl_lot))}</td>
                  <td className="r" style={{ whiteSpace: "nowrap" }}>
                    <a className="btn ghost small" href={`/analyze?q=${encodeURIComponent(q(f))}`}>Analyze</a>
                    <button className="btn ghost small" type="button" onClick={() => setChart({ key: f.instrument_key, name: f.label || f.trading_symbol })}>Chart</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="small">Chances come from 1,500 price paths drawn from how each stock or index really moves; if neither level is hit,
        you exit at the end of the hold. They are estimates, not promises. Not financial advice.</p>
      {chart && <ChartModal instrumentKey={chart.key} title={chart.name} option={/Call|Put|CE|PE/.test(chart.name)} onClose={() => setChart(null)} />}
    </section>
  );
}
