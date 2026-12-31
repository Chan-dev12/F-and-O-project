"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { API_URL, api, post } from "@/lib/api";
import { clock, pct, price, rupees, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";

type Day = { date: string; capital: number; sl_pct: number; target_pct: number; hold_days: number; max_loss: number;
  target_rupees: number; target_r: number; planned_slots: string[]; plan_info?: PlanInfo | null };
type PlanInfo = {
  slot: string; at: string; symbols?: number; examined?: number; fitting?: number; recommended: number; chosen: number;
  blocked: Record<string, number>; budget_rejects: Record<string, number>; event_skips?: string[];
  left_out?: { label: string; symbol: string; why: string; kind: string }[];
  suggestions: { change: string; hold_days: number; target_pct: number; calls: number; best: string; chance: number; expected: number }[];
};
type Call = {
  id: string; symbol: string; label: string; kind: string; direction: number; qty: number; lots: number; lot_size: number;
  entry: number; stop: number; target: number; p_target: number; expected: number; charges: number; max_loss: number; cost: number;
  exit_by?: string; status: string; note: string; chart: any; review: any; deep?: Deep | null; mode?: string; order_id?: string; updated_at?: string;
};
type Odds = { win: number; loss: number; time: number; n?: number; from?: string };
type Deep = {
  at: string; estimate: Odds; basis: string; win_loss_ratio: number | null; for: string[]; against: string[];
  model: Odds; history: Odds | null; history_recent: Odds | null;
  greeks: any; expiry: any; candles: any; news_tilt: { for: number; against: number; neutral: number };
  news: { title: string; link: string; source: string; published_at: string; impact: string; direction: string; why?: string; scope: string }[];
  web: { summary: string; stance: string; headline: string; risks: string[]; sources: { title: string; url: string; domain: string }[] } | null;
};
type State = {
  settings: any; today: Day | null; last_plan: Day | null; calls: Call[];
  events: { at: string; kind: string; level: string; message: string }[];
  record: { trades: number; needed: number; net_pnl: number; wins: number; win_rate: number | null; target_rate: number | null;
    avg_chance: number | null; unlocked: boolean; demo_trades: number };
  real: { ready: boolean; reason: string; broker_live: boolean; orders_enabled: boolean };
  open_trades: { id: string; contract: string; mode: string; entry: number; stop: number; target: number; qty: number; exit_by?: string }[];
  running: boolean; last_tick?: string; started_at?: string; last_error?: string; market: { open: boolean; data_mode: string };
  rules: { min_reward_risk: number; last_entry: string; plan_slots: string[]; scan_minutes?: number; option_stop_pct: number; stock_stop_atr: number;
    unlock_trades: number; order_minutes: number };
};

const STATUS: Record<string, [string, string]> = {
  watching: ["Watching the chart", "weak"], entered: ["Entered", "working"], ordered: ["Order sent", "working"],
  skipped: ["Skipped", "thin"], expired: ["Expired", "thin"], failed: ["Failed", "not-working"],
};
const KIND: Record<string, string> = { EQ: "Stock", CE: "Call", PE: "Put" };

export default function Autopilot() {
  const { health } = useDesk();
  const [st, setSt] = useState<State | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const [form, setForm] = useState<{ capital: string; sl_pct: string; target_pct: string; hold_days: string } | null>(null);
  const [editing, setEditing] = useState(false);

  const load = () => api<State>("/autopilot").then((s) => { setSt(s); setErr(""); }).catch((e) => setErr(e.message));
  useEffect(() => {
    if (!health) return;
    load();
    const t = setInterval(load, 20000);
    return () => clearInterval(t);
  }, [health]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!st || form) return;
    const d = st.today || st.last_plan;
    let cap = d?.capital;
    if (!cap) try { cap = Number(JSON.parse(localStorage.getItem("desk.form") || "null")?.capital) || undefined; } catch { /* ignore */ }
    setForm({ capital: String(cap ?? 100000), sl_pct: String(d?.sl_pct ?? 2), target_pct: String(d?.target_pct ?? 4), hold_days: String(d?.hold_days ?? 3) });
  }, [st, form]);

  async function act(name: string, fn: () => Promise<State>) {
    setBusy(name); setErr("");
    try { setSt(await fn()); } catch (e: any) { setErr(e.message); }
    setBusy("");
  }

  if (!st || !form) {
    const old = /not found/i.test(err);
    return <p className={err ? "error-text" : "small"}>{old ? "The backend is running an older version without the autopilot. Redeploy the backend on Render (Manual Deploy → Deploy latest commit), then reload this page." : err || "Loading the autopilot…"}</p>;
  }
  const cap = Number(form.capital), sl = Number(form.sl_pct), tp = Number(form.target_pct);
  const minR = st.rules.min_reward_risk;
  const formErr = !(cap > 0) ? "Enter your capital." : !(sl > 0 && sl <= 10) ? "Stop loss must be between 0 and 10% of capital."
    : !(tp >= minR * sl - 1e-9) ? `Target must be at least ${minR}× the stop loss: ${+(minR * sl).toFixed(2)}% or more.` : "";
  const s = st.settings;
  const setSetting = (patch: any) => act("settings", () => api<State>("/autopilot/settings", { method: "PUT", body: JSON.stringify(patch) }));
  const showForm = !st.today || editing;
  const rec = st.record;
  const status = !s.on ? ["Off", ""] : s.paused ? ["Paused", "bad"] : !st.today ? ["Skipping today", "warn"] : ["On", "ok"];

  return (
    <>
      <div className="head">
        <div>
          <h1>Autopilot</h1>
          <p className="lede">
            Each morning, set your capital, stop loss and target. The autopilot finds the calls that fit, waits for the chart to
            confirm (support and resistance, fair value gaps, volume), asks the AI to check the news and the market, and then trades
            within your guardrails.
          </p>
        </div>
        <div className="ap-pills">
          <span className={`pill ${status[1]}`}>{status[0]}</span>
          <span className={`pill ${s.mode === "real" ? "bad" : ""}`}>{s.mode === "real" ? "REAL money" : "Paper"}</span>
          {st.market.data_mode === "demo" && <span className="pill warn">Demo data</span>}
        </div>
      </div>
      {err && <p className="error-text" role="alert">{err}</p>}
      <EngineHealth st={st} />

      <div className="grid-2">
        <div>
          {/* ---------------- today's numbers */}
          <section className="panel ap-today" aria-label="Today's numbers">
            <div className="panel-title">
              <h2>Today, {new Date().toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })}</h2>
              {st.today && !editing && <button className="btn ghost small" type="button" onClick={() => setEditing(true)}>Change</button>}
            </div>
            {!showForm && st.today && (
              <>
                <div className="ap-figs">
                  <div><span>Capital</span><b className="num">{rupees(st.today.capital)}</b></div>
                  <div><span>Stop loss</span><b className="num down">{st.today.sl_pct}% · {rupees(st.today.max_loss)}</b></div>
                  <div><span>Target</span><b className="num up">{st.today.target_pct}% · {rupees(st.today.target_rupees)}</b></div>
                  <div><span>Hold up to</span><b className="num">{st.today.hold_days} day{st.today.hold_days > 1 ? "s" : ""}</b></div>
                </div>
                <p className="small">
                  Each trade risks at most {rupees(st.today.max_loss)} to aim for {rupees(st.today.target_rupees)} ({st.today.target_r}× the risk).
                  Looks for calls every {st.rules.scan_minutes || 5} minutes from {st.rules.plan_slots[0]}
                  {st.today.planned_slots.length ? ` (last check ${st.today.planned_slots[st.today.planned_slots.length - 1]}, ${st.today.planned_slots.length} today)` : ""};
                  no new entries after {st.rules.last_entry}.
                </p>
                <button className="btn ghost small" type="button" disabled={!!busy}
                        onClick={() => act("clear", () => api<State>("/autopilot/today", { method: "DELETE" }))}>Don&apos;t trade today</button>
              </>
            )}
            {showForm && (
              <form noValidate onSubmit={(e) => {
                e.preventDefault();
                if (formErr) return setErr(formErr);
                act("today", () => post<State>("/autopilot/today", { capital: cap, sl_pct: sl, target_pct: tp, hold_days: Number(form.hold_days) || 3 }))
                  .then(() => setEditing(false));
              }}>
                {!st.today && <p className="warn-strip panel">Not set for today: the autopilot is skipping today until you set your numbers.</p>}
                <div className="row">
                  <div className="field">
                    <label htmlFor="ap-cap">Capital (₹)</label>
                    <input id="ap-cap" className="input num big" inputMode="numeric" value={form.capital} onChange={(e) => setForm({ ...form, capital: e.target.value })} />
                  </div>
                  <div className="field">
                    <label htmlFor="ap-hold">Hold a trade up to (days)</label>
                    <input id="ap-hold" className="input num" inputMode="numeric" value={form.hold_days} onChange={(e) => setForm({ ...form, hold_days: e.target.value })} />
                  </div>
                </div>
                <div className="row">
                  <div className="field">
                    <label htmlFor="ap-sl">Stop loss (% of capital)</label>
                    <input id="ap-sl" className="input num" inputMode="decimal" value={form.sl_pct} onChange={(e) => setForm({ ...form, sl_pct: e.target.value })} />
                    <span className="hint">Most you can lose on one trade: {cap > 0 && sl > 0 ? rupees(cap * sl / 100) : "–"}</span>
                  </div>
                  <div className="field">
                    <label htmlFor="ap-tp">Target (% of capital)</label>
                    <input id="ap-tp" className="input num" inputMode="decimal" value={form.target_pct} onChange={(e) => setForm({ ...form, target_pct: e.target.value })} />
                    <span className="hint">Profit to aim for: {cap > 0 && tp > 0 ? rupees(cap * tp / 100) : "–"}{sl > 0 && tp > 0 ? ` (${(tp / sl).toFixed(1)}× the risk)` : ""}</span>
                  </div>
                </div>
                {formErr && <p className="error-text">{formErr}</p>}
                <div style={{ display: "flex", gap: 10 }}>
                  <button className="btn primary" disabled={!!busy || !!formErr}>{busy === "today" ? "Saving…" : st.today ? "Update today" : "Start today's autopilot"}</button>
                  {editing && <button type="button" className="btn ghost" onClick={() => setEditing(false)}>Cancel</button>}
                </div>
                <p className="small" style={{ marginTop: 10 }}>
                  Where the stop sits on the chart: options exit if the premium falls {st.rules.option_stop_pct}%, stocks {st.rules.stock_stop_atr}
                  daily ranges below the entry. The size is set so hitting it loses no more than your stop loss.
                </p>
              </form>
            )}
          </section>

          {/* ---------------- today's calls */}
          <section className="panel" aria-label="Today's calls">
            <div className="panel-title">
              <h2>Today&apos;s calls</h2>
              {(st.market.open || st.market.data_mode === "demo") && st.today && s.on && !s.paused && (
                <button className="btn ghost small" type="button" disabled={!!busy} onClick={() => act("run", () => post<State>("/autopilot/run", {}))}>
                  {busy === "run" ? "Checking…" : "Check now"}
                </button>
              )}
            </div>
            {st.calls.length === 0 && (
              <p className="small">{st.today ? (st.today.planned_slots.length ? ((st.today.plan_info?.recommended ?? 0) > 0
                  ? "A call passed the checks but was left out: see why below."
                  : "Nothing worth trading for today's numbers yet: see why below.")
                : `Looks for calls every ${st.rules.scan_minutes || 5} minutes from ${st.rules.plan_slots[0]}${st.market.open ? " (within a minute now)" : ""}.`) : "Set today's numbers to start."}</p>
            )}
            <div className="ap-calls">
              {st.calls.map((c) => <CallCard key={c.id} c={c}
                refresh={() => act(`deep-${c.id}`, () => post<State>(`/autopilot/calls/${c.id}/deep`, {}))} busy={busy === `deep-${c.id}`} />)}
            </div>
            {st.today && <WhyNoTrade st={st} busy={!!busy}
              apply={(hold: number, target: number) => act("today", () => post<State>("/autopilot/today", {
                capital: st.today!.capital, sl_pct: st.today!.sl_pct, target_pct: target, hold_days: hold }))} />}
          </section>

          {st.open_trades.length > 0 && (
            <section className="panel" aria-label="Open autopilot trades">
              <div className="panel-title"><h2>Open autopilot trades</h2><Link className="small" href="/journal">Journal</Link></div>
              <div className="scroll-x">
                <table className="table tight">
                  <thead><tr><th>Contract</th><th>Mode</th><th className="r">Qty</th><th className="r">Entry</th><th className="r">Stop</th><th className="r">Target</th><th>Exit by</th></tr></thead>
                  <tbody>
                    {st.open_trades.map((t) => (
                      <tr key={t.id}>
                        <td><b>{t.contract}</b></td><td>{t.mode === "real" ? <span className="chip not-working">Real</span> : <span className="chip thin">Paper</span>}</td>
                        <td className="r num">{t.qty}</td><td className="r num">{price(t.entry)}</td>
                        <td className="r num down">{price(t.stop)}</td><td className="r num up">{price(t.target)}</td>
                        <td>{t.exit_by ? new Date(t.exit_by + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "–"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>

        <div>
          {/* ---------------- guardrails */}
          <section className="panel" aria-label="Guardrails">
            <div className="panel-title">
              <h2>Guardrails</h2>
              {s.on && (
                <button type="button" className={`btn small ${s.paused ? "primary" : "danger"}`} disabled={!!busy}
                        onClick={() => act("pause", () => post<State>("/autopilot/pause", { paused: !s.paused }))}>
                  {s.paused ? "Resume" : "Pause autopilot"}
                </button>
              )}
            </div>
            <label className="check" style={{ marginBottom: 12 }}>
              <input type="checkbox" checked={!!s.on} onChange={(e) => setSetting({ on: e.target.checked })} /> Autopilot on
            </label>
            <div className="field">
              <span className="label">Mode</span>
              <div className="seg" role="group" aria-label="Mode">
                <button type="button" aria-pressed={s.mode === "paper"} onClick={() => setSetting({ mode: "paper" })}>Paper</button>
                <button type="button" aria-pressed={s.mode === "real"} disabled={!st.real.ready && s.mode !== "real"}
                        onClick={() => { if (confirm("Switch to REAL orders on your Angel One account? The autopilot will place LIMIT orders with real money.")) setSetting({ mode: "real" }); }}>
                  {st.real.ready || s.mode === "real" ? "Real" : "Real 🔒"}
                </button>
              </div>
              {!st.real.ready && <span className="hint">Real orders: {st.real.reason}.</span>}
            </div>
            <div className="row">
              <div className="field">
                <label htmlFor="ap-max">Trades per day</label>
                <select id="ap-max" className="select" value={s.max_trades_per_day} onChange={(e) => setSetting({ max_trades_per_day: Number(e.target.value) })}>
                  {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </div>
              <div className="field">
                <label htmlFor="ap-open">Open at once</label>
                <select id="ap-open" className="select" value={s.max_open} onChange={(e) => setSetting({ max_open: Number(e.target.value) })}>
                  {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </div>
            </div>
            <div className="field">
              <span className="label">Trades to consider</span>
              <div className="checks">
                {[["allow_stocks", "Cash stocks"], ["allow_stock_options", "Stock options"], ["allow_index_options", "Index options"], ["ai_review", "AI review before orders"]].map(([k, l]) => (
                  <label className="check" key={k}><input type="checkbox" checked={!!s[k]} onChange={(e) => setSetting({ [k]: e.target.checked })} /> {l}</label>
                ))}
              </div>
            </div>
            <SymbolsField value={s.symbols} onSave={(v) => setSetting({ symbols: v })} />
            <p className="small">
              Always on: the risk gate (daily loss lock, losing-streak lock, total open risk, no doubling up), no new entries in the first
              15 minutes or after {st.rules.last_entry}, and no trades in names with results or RBI/Fed/Budget inside the hold.
              Pausing stops new entries; open trades keep their stops and exits.
            </p>
          </section>

          {/* ---------------- paper record */}
          <section className="panel" aria-label="Paper record">
            <div className="panel-title"><h2>Paper record</h2><span className="small">unlocks real orders</span></div>
            <div className="ap-progress" role="progressbar" aria-valuemin={0} aria-valuemax={rec.needed} aria-valuenow={Math.min(rec.trades, rec.needed)}>
              <span style={{ width: `${Math.min(rec.trades / rec.needed, 1) * 100}%` }} />
            </div>
            <div className="ap-figs">
              <div><span>Paper trades</span><b className="num">{rec.trades} / {rec.needed}</b></div>
              <div><span>Net after charges</span><b className={`num ${rec.net_pnl > 0 ? "up" : rec.net_pnl < 0 ? "down" : ""}`}>{rec.net_pnl >= 0 ? "+" : "−"}{rupees(Math.abs(rec.net_pnl))}</b></div>
              <div><span>Hit target</span><b className="num">{pct(rec.target_rate)}</b></div>
              <div><span>Predicted</span><b className="num">{pct(rec.avg_chance)}</b></div>
            </div>
            <p className="small">
              {rec.unlocked ? "Unlocked: switch the mode to Real when Angel One is connected and real orders are allowed."
                : `Real orders unlock after ${rec.needed} autopilot paper trades on live data that made money after charges.`}
              {" "}Compare "Hit target" with "Predicted": if the real hit rate is far below what was predicted, the odds are too optimistic.
              {rec.demo_trades > 0 && ` ${rec.demo_trades} trade(s) on demo data don't count.`}
            </p>
          </section>

          {/* ---------------- activity */}
          <section className="panel" aria-label="Activity">
            <div className="panel-title">
              <h2>Activity</h2>
              <span className="small">{st.running ? `engine running${st.last_tick ? ` · ${clock(st.last_tick, false)}` : ""}` : "engine not running on this server"}</span>
            </div>
            {st.last_error && <p className="error-text small">Last error: {st.last_error}</p>}
            {st.events.length === 0 && <p className="small">Nothing yet.</p>}
            <ul className="plain ap-log">
              {st.events.map((e, i) => (
                <li key={i} className={`lvl-${e.level}`}>
                  <span className="small num">{when(e.at)}</span>
                  <span>{e.message}</span>
                </li>
              ))}
            </ul>
          </section>
        </div>
      </div>
    </>
  );
}

function OddsBar({ o }: { o: Odds }) {
  const w = Math.round(o.win * 100), l = Math.round(o.loss * 100), t = Math.max(0, 100 - w - l);
  return (
    <div className="odds" aria-label={`Win ${w}%, loss ${l}%, time-out ${t}%`}>
      <div className="odds-bar">
        <span className="win" style={{ width: `${w}%` }} /><span className="loss" style={{ width: `${l}%` }} /><span className="time" style={{ width: `${t}%` }} />
      </div>
      <div className="odds-legend small">
        <span><i className="win" />Win <b className="num">{w}%</b></span>
        <span><i className="loss" />Loss <b className="num">{l}%</b></span>
        <span><i className="time" />Time-out <b className="num">{t}%</b></span>
      </div>
    </div>
  );
}

const fmtPct = (x?: number | null) => (x == null ? "–" : `${Math.round(x * 100)}%`);

/** Deep analysis of one call: the win/loss estimate and why, web research, news, Greeks, expiry and candles. */
function DeepPanel({ d, kind, refresh, busy }: { d: Deep; kind: string; refresh: () => void; busy: boolean }) {
  const g = d.greeks, e = d.expiry, cd = d.candles;
  const rows: [string, Odds | null | undefined, string][] = [
    ["Estimate", d.estimate, d.basis],
    ["Odds model", d.model, "simulated price paths with time decay"],
    ["Stock's own record", d.history, d.history ? `${d.history.n} past entries since ${d.history.from}` : "not enough candles"],
    ["Last ~6 months", d.history_recent, d.history_recent ? `${d.history_recent.n} entries` : ""],
  ];
  return (
    <div className="ap-deep">
      <div className="ap-deep-head">
        <b>Deep analysis</b>
        <span className="small muted">as of {new Date(d.at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}</span>
        <button type="button" className="btn ghost small" onClick={refresh} disabled={busy}>{busy ? "Refreshing…" : "Refresh"}</button>
      </div>

      <table className="table small">
        <thead><tr><th>Win / loss %</th><th className="r">Win</th><th className="r">Loss</th><th className="r">Time-out</th><th>Based on</th></tr></thead>
        <tbody>{rows.filter(([, o]) => o).map(([name, o, why]) => (
          <tr key={name}><td>{name === "Estimate" ? <b>{name}</b> : name}</td><td className="r num up">{fmtPct(o!.win)}</td>
            <td className="r num down">{fmtPct(o!.loss)}</td><td className="r num">{fmtPct(o!.time)}</td><td className="muted">{why}</td></tr>
        ))}</tbody>
      </table>
      {d.win_loss_ratio != null && <p className="small">Win : loss ratio <b className="num">{d.win_loss_ratio}</b> (1 or more means it wins at least as often as it loses). The target pays about 1.8× or more what the stop costs, so it can still pay with fewer wins.</p>}

      <div className="ap-deep-cols">
        {d.for.length > 0 && <div><h4 className="up">For the trade</h4><ul className="small">{d.for.map((x, i) => <li key={i}>{x}</li>)}</ul></div>}
        {d.against.length > 0 && <div><h4 className="down">Against the trade</h4><ul className="small">{d.against.map((x, i) => <li key={i}>{x}</li>)}</ul></div>}
      </div>

      {d.web && (
        <section>
          <h4>Web research <span className={`chip ${d.web.stance === "supports" ? "working" : d.web.stance === "against" ? "not-working" : "thin"}`}>{d.web.stance}</span></h4>
          {d.web.headline && <p className="small"><b>{d.web.headline}</b></p>}
          <p className="small ap-web">{d.web.summary}</p>
          {d.web.risks?.length > 0 && <ul className="small muted">{d.web.risks.map((x, i) => <li key={i}>Risk: {x}</li>)}</ul>}
          {d.web.sources?.length > 0 && (
            <p className="small muted">Sources: {d.web.sources.map((x, i) => <span key={x.url}>{i ? " · " : ""}<a href={x.url} target="_blank" rel="noreferrer">{x.domain || x.title}</a></span>)}</p>
          )}
        </section>
      )}

      <section>
        <h4>News (3 days) <span className="small muted">{d.news_tilt.for} for · {d.news_tilt.against} against · {d.news_tilt.neutral} neutral</span></h4>
        {d.news.length === 0 ? <p className="small muted">No headlines found for this stock.</p> : (
          <ul className="small ap-news">{d.news.map((n, i) => (
            <li key={i}><span className={n.direction === "bullish" ? "up" : n.direction === "bearish" ? "down" : "muted"}>{n.direction || "neutral"}</span>
              {" · "}<a href={n.link} target="_blank" rel="noreferrer">{n.title}</a> <span className="muted">({n.source}{n.scope === "market" ? ", market-wide" : ""})</span></li>
          ))}</ul>
        )}
      </section>

      {g && (
        <section>
          <h4>Greeks <span className="small muted">for the whole position · {g.moneyness}</span></h4>
          <div className="ap-greeks small">
            <span>Delta <b className="num">{g.delta}</b><i>₹{Math.abs(g.delta_rupees)} per ₹1 move</i></span>
            <span>Theta <b className="num">₹{g.theta_day}</b><i>per day</i></span>
            <span>Vega <b className="num">₹{g.vega_point}</b><i>per 1 IV point</i></span>
            <span>Gamma <b className="num">{g.gamma}</b></span>
            <span>IV <b className="num">{g.iv ?? "–"}%</b><i>stock&apos;s own {g.hv ?? "–"}%</i></span>
            <span>Decay over hold <b className="num">₹{g.decay_over_hold}</b><i>{g.decay_vs_reward != null ? `${Math.round(g.decay_vs_reward * 100)}% of target` : ""}</i></span>
          </div>
        </section>
      )}
      {e && (
        <p className="small"><b>Expiry:</b> {new Date(e.expiry + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" })} ({e.type}),
          {" "}{e.dte} days away{e.days_left_at_exit != null ? `; ${e.days_left_at_exit} days left at the latest exit` : ""}.
          {e.notes.map((n: string) => ` ${n}`)}</p>
      )}
      {cd && (
        <p className="small"><b>Candles (daily):</b> trend {cd.trend}, RSI {cd.rsi}, {cd.up_candles_last5}/5 green last week
          {cd.return_5d_pct != null ? `, ${cd.return_5d_pct > 0 ? "+" : ""}${cd.return_5d_pct}% in 5 days` : ""}. {cd.pattern}.</p>
      )}
      {kind === "EQ" && <p className="small muted">Cash stock: no Greeks or expiry.</p>}
      <p className="small muted">Estimates, not promises: the past and a model can both miss news, gaps and sudden volatility.</p>
    </div>
  );
}

/** Why the autopilot has no trade yet: what the last pick looked at, why each contract was turned down, and settings that would work. */
function WhyNoTrade({ st, busy, apply }: { st: State; busy: boolean; apply: (hold: number, target: number) => void }) {
  const d = st.today!, info = d.plan_info;
  const entered = st.calls.some((c) => ["entered", "ordered"].includes(c.status)) || st.open_trades.length > 0;
  if (entered || !info) return null;
  const reasons = Object.entries(info.blocked || {});
  const budget = Object.entries(info.budget_rejects || {});
  const waiting = st.calls.filter((c) => c.status === "watching");
  const skipped = st.calls.filter((c) => ["skipped", "expired", "failed"].includes(c.status));
  return (
    <div className="ap-why" aria-label="Why no trade yet">
      <h3>Why no trade yet</h3>
      <p className="small">
        Last check at {info.slot}: {info.symbols ?? "?"} symbols, {info.examined ?? "?"} contracts checked,
        {" "}{info.fitting ?? 0} fit {rupees(d.capital)} with a {rupees(d.max_loss)} stop loss, <b>{info.recommended}</b> passed the safety checks
        {info.chosen ? `, ${info.chosen} on the watch list` : ""}.
      </p>
      {info.recommended === 0 && reasons.length > 0 && (
        <ul className="small">
          {reasons.map(([k, n]) => <li key={k}><b>{n}</b> {WHY[k] || k}</li>)}
        </ul>
      )}
      {info.fitting === 0 && budget.length > 0 && (
        <ul className="small">{budget.map(([k, n]) => <li key={k}><b>{n}</b> {k}</li>)}</ul>
      )}
      {(info.left_out?.length ?? 0) > 0 && (
        <>
          <p className="small">{info.left_out!.length === info.recommended ? (info.recommended === 1 ? "It was" : "They were") : "Some were"} left out on purpose:</p>
          <ul className="small">{info.left_out!.map((x) => <li key={x.label}><b>{x.label}</b>: {x.why}</li>)}</ul>
        </>
      )}
      {waiting.length > 0 && <p className="small">{waiting.length} call{waiting.length > 1 ? "s are" : " is"} waiting for the chart to confirm an entry (see each card&apos;s note).</p>}
      {skipped.length > 0 && <p className="small">{skipped.length} call{skipped.length > 1 ? "s were" : " was"} dropped: {skipped.map((c) => c.note).filter(Boolean)[0]}</p>}
      {info.suggestions?.length > 0 && (
        <>
          <p className="small">With different numbers, today&apos;s market has calls that pass:</p>
          <div className="ap-suggest">
            {info.suggestions.map((g) => (
              <div key={g.change} className="ap-suggest-row">
                <span><b>{g.change}</b>: {g.calls} call{g.calls > 1 ? "s" : ""}, best {g.best} ({pct(g.chance)} chance, {rupees(g.expected)} expected)</span>
                <button className="btn ghost small" type="button" disabled={busy} onClick={() => apply(g.hold_days, g.target_pct)}>Use this</button>
              </div>
            ))}
          </div>
        </>
      )}
      {info.recommended === 0 && !info.suggestions?.length && (
        <p className="small">Nothing nearby passes either. A larger capital or a wider stop loss lets more contracts fit; otherwise the autopilot is right to sit out today.</p>
      )}
      {st.settings.mode === "real" && !st.real.ready && <p className="small">Real orders: {st.real.reason}</p>}
    </div>
  );
}

const WHY: Record<string, string> = {
  "under the minimum chance": "had under a 25% chance of reaching the target before the stop",
  "charges eat the profit": "would make money on average, but brokerage and taxes eat it",
  "loses money on average": "lose money on average (target too far for the time you allow)",
  "worst case over the limit": "could lose more than 5% of capital in a gap, even with 1 lot",
  "lower chance (not checked)": "lower-chance contracts were not checked",
};

/** Says plainly when the engine could not have been trading: off, not set today, or a server that was asleep. */
function EngineHealth({ st }: { st: State }) {
  if (!st.market.open || !st.settings.on || st.settings.paused || !st.today) return null;
  const now = Date.now();
  const mins = (iso?: string) => (iso ? (now - Date.parse(iso)) / 60000 : Infinity);
  const open = new Date(); open.setHours(9, 30, 0, 0);
  if (!st.running) {
    return <p className="warn-strip panel" role="alert">The autopilot engine is not running on the server (AUTOPILOT_ENABLED may be false). No trades can be taken.</p>;
  }
  const wokeLate = st.started_at && Date.parse(st.started_at) > open.getTime() && mins(st.started_at) < 20;
  const stale = mins(st.last_tick) > 5 && mins(st.started_at) > 3;
  if (!wokeLate && !stale) return null;
  return (
    <p className="warn-strip panel" role="alert">
      {stale ? `The engine hasn't checked the market since ${st.last_tick ? clock(st.last_tick, false) : "the server started"}. `
        : `The server was asleep and only woke up at ${clock(st.started_at!, false)}, so the autopilot missed the market before that. `}
      On Render&apos;s free plan the backend sleeps after about 15 minutes with no visitors, and nothing trades while it sleeps.
      The backend now keeps itself awake once it is up, but it needs one outside wake-up after each restart. GitHub&apos;s scheduled
      keep-awake job is not reliable for this (GitHub runs it hours late). Add a free job at <b>cron-job.org</b> that calls
      {" "}<code>{API_URL}/health</code> every 10 minutes.
    </p>
  );
}

function SymbolsField({ value, onSave }: { value: string; onSave: (v: string) => void }) {
  const [v, setV] = useState(value || "");
  useEffect(() => setV(value || ""), [value]);
  return (
    <div className="field">
      <label htmlFor="ap-syms">Symbols (optional)</label>
      <textarea id="ap-syms" className="textarea" rows={2} value={v} placeholder="Leave empty for the default list, or e.g. NIFTY, BANKNIFTY, RELIANCE, ITC"
                onChange={(e) => setV(e.target.value)} onBlur={() => v !== (value || "") && onSave(v)} />
    </div>
  );
}

function CallCard({ c, refresh, busy }: { c: Call; refresh: () => void; busy: boolean }) {
  const [open, setOpen] = useState(false);
  const [deepOpen, setDeepOpen] = useState(false);
  const [label, tone] = STATUS[c.status] || [c.status, ""];
  const ch = c.chart || {};
  const dec = ch.decision || {};
  const rv = c.review || {};
  return (
    <article className={`ap-call ${c.status}`}>
      <div className="ap-call-head">
        <div>
          <b>{c.label}</b>
          <div className="small">
            <span className={`chip ${c.kind === "PE" ? "not-working" : c.kind === "CE" ? "working" : "thin"}`}>{KIND[c.kind] || c.kind}</span>{" "}
            <span className={`chip ${tone}`}>{label}{c.mode ? ` · ${c.mode}` : ""}</span>
          </div>
        </div>
        <div className="ap-chance" title="Chance of hitting the target before the stop">
          <b className="num">{pct(c.p_target)}</b><span>chance</span>
        </div>
      </div>
      <p className="small ap-plan">
        Buy {c.qty} qty at about {price(c.entry)} · stop {price(c.stop)} (−{rupees(c.max_loss)}) · target {price(c.target)} ·
        avg after charges {c.expected >= 0 ? "+" : "−"}{rupees(Math.abs(c.expected))}
        {c.exit_by ? ` · exit by ${new Date(c.exit_by + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" })}` : ""}
      </p>
      {c.deep ? (
        <div className="ap-odds">
          <OddsBar o={c.deep.estimate} />
          <button type="button" className="linklike small" onClick={() => setDeepOpen(!deepOpen)} aria-expanded={deepOpen}>
            {deepOpen ? "Hide" : "Show"} deep analysis
          </button>
        </div>
      ) : c.status === "watching" ? <p className="small muted">Deep analysis running: web, news, Greeks, expiry, candles…</p> : null}
      {deepOpen && c.deep && <DeepPanel d={c.deep} kind={c.kind} refresh={refresh} busy={busy} />}
      <p className="ap-note">{c.note}</p>
      {(ch.ok || rv.decision) && (
        <button type="button" className="linklike small" onClick={() => setOpen(!open)} aria-expanded={open}>
          {open ? "Hide" : "Show"} chart reading{rv.decision ? " and AI review" : ""}
        </button>
      )}
      {open && (
        <div className="ap-detail">
          {ch.ok && (
            <>
              <p className="small"><b>Chart ({ch.bar}):</b> price {price(ch.price)}, trend {ch.trend}, VWAP {price(ch.vwap)}
                {ch.volume?.rvol != null ? `, last bar ${ch.volume.rvol}× normal volume` : ""}{ch.volume?.source === "futures" ? " (volume from futures)" : ""}.</p>
              <ul className="small ap-levels">
                {(ch.resistances || []).slice(0, 2).reverse().map((l: any) => <li key={`r${l.price}`}><span className="down">Resistance {l.price}</span> · {l.sources.join(", ")}</li>)}
                {(ch.supports || []).slice(0, 2).map((l: any) => <li key={`s${l.price}`}><span className="up">Support {l.price}</span> · {l.sources.join(", ")}</li>)}
                {(ch.gaps || []).slice(0, 3).map((g: any, i: number) => (
                  <li key={`g${i}`}><span className={g.side === "bull" ? "up" : "down"}>{g.side === "bull" ? "Bullish" : "Bearish"} FVG {g.low}–{g.high}</span> · formed {g.formed}{g.rvol ? ` on ${g.rvol}× volume` : ""}{g.filled_pct ? `, ${g.filled_pct}% filled` : ""}</li>
                ))}
              </ul>
              {dec.reasons && <ul className="small ap-reasons">{dec.reasons.map((r: string, i: number) => <li key={i}>{r}</li>)}</ul>}
            </>
          )}
          {rv.decision && (
            <div className={`ap-review ${rv.decision === "TAKE" ? "take" : "skip"}`}>
              <b>AI review: {rv.decision === "TAKE" ? "take it" : "skip"}</b>
              <span className="small"> · {rv.by === "gemini" ? "Gemini" : "rules (no AI available)"} · market {rv.market_type} · confidence {pct(rv.confidence)}</span>
              <ul className="small">{(rv.reasons || []).map((r: string, i: number) => <li key={i}>{r}</li>)}</ul>
              {rv.risks?.length > 0 && <ul className="small muted">{rv.risks.map((r: string, i: number) => <li key={i}>Risk: {r}</li>)}</ul>}
            </div>
          )}
        </div>
      )}
    </article>
  );
}
