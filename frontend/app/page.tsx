"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { rupees, strategyLabel, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";

type Meta = {
  universe: string[];
  defaults: Record<string, any>;
  rules: Record<string, number>;
};
type RunRow = { id: string; created_at: string; status: string; inputs: any; summary: any; error?: string };

const STATUS: Record<string, string> = {
  queued: "Starting",
  running: "Debating",
  paused: "Paused for you",
  completed: "Finished",
  failed: "Stopped",
};

export default function Desk() {
  const router = useRouter();
  const { health } = useDesk();
  const [meta, setMeta] = useState<Meta | null>(null);
  const [form, setForm] = useState<any>(null);
  const [runs, setRuns] = useState<RunRow[]>([]);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!health) return;
    api<Meta>("/meta")
      .then((m) => {
        setMeta(m);
        setForm({ ...m.defaults, universe: m.universe.join(", ") });
      })
      .catch((e) => setErr(e.message));
    api<RunRow[]>("/runs?limit=12").then(setRuns).catch(() => {});
  }, [health]);

  const set = (k: string, v: any) => setForm((f: any) => ({ ...f, [k]: v }));
  const maxLoss = form ? (Number(form.capital) * Number(form.risk_pct)) / 100 : 0;

  async function start(e: React.FormEvent) {
    e.preventDefault();
    setErr("");
    if (!(Number(form.capital) > 0)) return setErr("Enter the capital you want to use.");
    if (!(Number(form.risk_pct) > 0 && Number(form.risk_pct) <= 10)) return setErr("Max loss per trade must be between 0.1% and 10%.");
    if (!form.allow_index_options && !form.allow_stock_options && !form.allow_futures && !form.allow_stocks && !form.allow_spreads)
      return setErr("Pick at least one kind of trade.");
    setBusy(true);
    try {
      const run = await post<{ id: string }>("/runs", {
        ...form,
        capital: Number(form.capital),
        risk_pct: Number(form.risk_pct),
        tolerance_pct: Number(form.tolerance_pct),
        hold_days: Number(form.hold_days),
        universe: String(form.universe).split(/[\s,]+/).filter(Boolean),
      });
      router.push(`/runs/${run.id}`);
    } catch (e: any) {
      setErr(e.message);
      setBusy(false);
    }
  }

  return (
    <>
      <div className="head">
        <div>
          <h1>Find a trade that fits your money</h1>
          <p className="lede">
            Enter what you have and how much you can lose. The filter keeps only trades that fit, every strategy is tested,
            then the Decision Maker argues for a trade, the Betrayer argues against it, and the Judge decides.
          </p>
        </div>
      </div>

      <div className="grid-desk">
        <form className="panel" onSubmit={start} noValidate>
          {!form && <p className="small">{err || "Loading your defaults…"}</p>}
          {form && (
            <>
              <div className="field">
                <label htmlFor="capital">Capital</label>
                <input id="capital" className="input big num" inputMode="numeric" value={form.capital}
                       onChange={(e) => set("capital", e.target.value.replace(/[^\d.]/g, ""))} />
                <span className="hint">The money you have for this trade, in rupees.</span>
              </div>
              <div className="row">
                <div className="field">
                  <label htmlFor="risk">Max loss per trade (%)</label>
                  <input id="risk" className="input num" value={form.risk_pct} onChange={(e) => set("risk_pct", e.target.value)} />
                  <span className="hint">{rupees(maxLoss)} at the stop</span>
                </div>
                <div className="field">
                  <label htmlFor="tol">Cost may go over by (%)</label>
                  <input id="tol" className="input num" value={form.tolerance_pct} onChange={(e) => set("tolerance_pct", e.target.value)} />
                  <span className="hint">Stretches cost, never the max loss</span>
                </div>
              </div>
              <div className="row">
                <div className="field">
                  <label htmlFor="hold">Holding period (days)</label>
                  <input id="hold" className="input num" value={form.hold_days} onChange={(e) => set("hold_days", e.target.value)} />
                </div>
                <div className="field">
                  <label htmlFor="cands">Debate the top</label>
                  <select id="cands" className="select" value={form.max_candidates ?? 3} onChange={(e) => set("max_candidates", Number(e.target.value))}>
                    {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n} {n === 1 ? "candidate" : "candidates"}</option>)}
                  </select>
                </div>
              </div>
              <div className="field">
                <span className="label">Trades to consider</span>
                <div className="checks">
                  {[
                    ["allow_stocks", "Cash stocks (buy)"],
                    ["allow_stock_options", "Stock options"],
                    ["allow_index_options", "Index options"],
                    ["allow_futures", "Futures"],
                    ["allow_spreads", "Spreads (defined risk)"],
                  ].map(([k, l]) => (
                    <label className="check" key={k}>
                      <input type="checkbox" checked={!!form[k]} onChange={(e) => set(k, e.target.checked)} /> {l}
                    </label>
                  ))}
                </div>
              </div>
              <div className="field">
                <label htmlFor="uni">Symbols</label>
                <textarea id="uni" className="textarea" rows={3} value={form.universe} onChange={(e) => set("universe", e.target.value)} />
                <span className="hint">NSE symbols, separated by commas. Any stock works for cash; F&O needs an F&O stock or index.</span>
              </div>
              <label className="check" style={{ marginBottom: 18 }}>
                <input type="checkbox" checked={!!form.review_before_verdict} onChange={(e) => set("review_before_verdict", e.target.checked)} />
                Pause before each verdict so I can ask questions
              </label>
              {err && <p className="error-text" role="alert">{err}</p>}
              <button className="btn primary wide" disabled={busy}>{busy ? "Starting…" : "Start the debate"}</button>
              {meta && (
                <p className="small" style={{ marginTop: 14 }}>
                  House rules: stop at {meta.rules.option_stop_pct}% of premium for options, target {meta.rules.target_r}× the risk,
                  locked for the day after a {meta.rules.daily_loss_limit_pct}% loss or {meta.rules.max_consecutive_losses_per_day} losses in a row,
                  total open risk capped at {meta.rules.max_portfolio_heat_pct}% of capital, no new entries in the first {meta.rules.avoid_first_minutes} minutes
                  or after {meta.rules.no_new_trades_after}.
                </p>
              )}
            </>
          )}
        </form>

        <section className="panel">
          <div className="panel-title">
            <h2>Recent debates</h2>
          </div>
          {runs.length === 0 && (
            <div className="empty">
              <h3>No debates yet</h3>
              <p>Set your capital and start the first one. Each debate is saved with every argument and number.</p>
            </div>
          )}
          {runs.length > 0 && (
            <div className="scroll-x">
              <table className="table">
                <thead>
                  <tr><th>Started</th><th>Budget</th><th>Outcome</th><th>Status</th></tr>
                </thead>
                <tbody>
                  {runs.map((r) => {
                    const res = (r.summary?.results || []) as any[];
                    const take = res.find((x) => x.decision === "TAKE");
                    return (
                      <tr key={r.id}>
                        <td><Link href={`/runs/${r.id}`}>{when(r.created_at)}</Link></td>
                        <td className="num">{rupees(r.inputs?.capital)}, {r.inputs?.risk_pct}% risk</td>
                        <td>
                          {take ? `Take: ${strategyLabel(take.strategy)} ${take.contract}` :
                            res.length ? res.map((x) => `${x.symbol} ${x.decision.replace("_", " ").toLowerCase()}`).join(", ") :
                              r.status === "completed" ? "Nothing fit the rules" : "–"}
                        </td>
                        <td>{STATUS[r.status] || r.status}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>
    </>
  );
}
