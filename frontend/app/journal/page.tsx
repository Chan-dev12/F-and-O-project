"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { price, rMult, rupees, strategyLabel, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";

export default function Journal() {
  const { health, quotes, watch } = useDesk();
  const [trades, setTrades] = useState<any[]>([]);
  const [decisions, setDecisions] = useState<any[]>([]);
  const [closing, setClosing] = useState<any>(null);
  const [toast, setToast] = useState("");
  const [err, setErr] = useState("");

  const load = () => {
    api<any[]>("/trades").then(setTrades).catch((e) => setErr(e.message));
    api<any[]>("/decisions?limit=60").then(setDecisions).catch(() => {});
  };
  useEffect(() => { if (health) load(); }, [health]);
  const open = trades.filter((t) => t.status === "open");
  const closed = trades.filter((t) => t.status === "closed");
  useEffect(() => {
    watch(open.filter((t) => t.instrument_key).map((t) => ({ key: t.instrument_key, name: t.contract })));
    return () => watch([]);
  }, [trades.length]); // eslint-disable-line react-hooks/exhaustive-deps

  async function score() {
    const r = await post<{ evaluated: number }>("/decisions/evaluate");
    setToast(`Scored ${r.evaluated} finished call(s).`);
    setTimeout(() => setToast(""), 2500);
    load();
  }

  return (
    <>
      <div className="head">
        <div>
          <h1>Journal</h1>
          <p className="lede">Trades you recorded, and every call the agents made, including the ones they skipped. Skipped calls are scored too, so you can see if the Judge was right.</p>
        </div>
        <button className="btn" onClick={score}>Score finished calls</button>
      </div>
      {err && <p className="error-text">{err}</p>}

      <section className="panel">
        <div className="panel-title"><h2>Open trades</h2><span className="small">Live prices update every few seconds</span></div>
        {open.length === 0 ? <p className="empty">No open trades. Record one from a verdict on the debate page.</p> : (
          <div className="scroll-x"><table className="table">
            <thead><tr><th>Contract</th><th>Kind</th><th className="r">Entry</th><th className="r">Live</th><th className="r">P&L now</th><th className="r">Stop / target</th><th>Time stop</th><th /></tr></thead>
            <tbody>{open.map((t) => {
              const ltp = t.instrument_key ? quotes[t.instrument_key]?.ltp : null;
              const sign = t.strategy === "SHORT_FUT" ? -1 : 1;
              const pnl = ltp ? sign * (ltp - t.entry_price) * t.lots * t.lot_size : null;
              const due = t.time_stop_date && new Date(t.time_stop_date) <= new Date();
              return (
                <tr key={t.id}>
                  <td>{t.contract}<div className="small">{t.mode}{t.overrode_verdict ? `, overrode ${t.overrode_verdict}` : ""}</div></td>
                  <td>{strategyLabel(t.strategy)}</td>
                  <td className="r num">{price(t.entry_price)}</td>
                  <td className="r num">{ltp ? price(ltp) : "…"}</td>
                  <td className={`r num ${pnl && pnl > 0 ? "up" : pnl && pnl < 0 ? "down" : ""}`}>{pnl === null ? "–" : rupees(pnl)}</td>
                  <td className="r num">{price(t.stop)} / {price(t.target)}</td>
                  <td>{t.time_stop_date}{due && <div className="error-text">Time stop reached</div>}</td>
                  <td><button className="btn small" onClick={() => setClosing({ ...t, ltp })}>Close</button></td>
                </tr>
              );
            })}</tbody>
          </table></div>
        )}
      </section>

      <section className="panel">
        <div className="panel-title"><h2>Closed trades</h2></div>
        {closed.length === 0 ? <p className="empty">Closed trades show here with their result in R. Lessons are found from these.</p> : (
          <div className="scroll-x"><table className="table">
            <thead><tr><th>Closed</th><th>Contract</th><th className="r">Entry → exit</th><th className="r">P&L</th><th className="r">Result</th><th>Why it closed</th></tr></thead>
            <tbody>{closed.map((t) => (
              <tr key={t.id}>
                <td>{when(t.exit_time)}</td><td>{t.contract}<div className="small">{t.mode}</div></td>
                <td className="r num">{price(t.entry_price)} → {price(t.exit_price)}</td>
                <td className={`r num ${t.pnl > 0 ? "up" : "down"}`}>{rupees(t.pnl)}</td>
                <td className={`r num ${t.r_multiple > 0 ? "up" : "down"}`}>{rMult(t.r_multiple)}</td>
                <td>{t.exit_reason}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>

      <section className="panel">
        <div className="panel-title"><h2>Every call the agents made</h2></div>
        {decisions.length === 0 ? <p className="empty">Run a debate to see calls here.</p> : (
          <div className="scroll-x"><table className="table">
            <thead><tr><th>When</th><th>Symbol</th><th>Call</th><th>Trade</th><th className="r">Fatal objections</th><th className="r">What happened</th></tr></thead>
            <tbody>{decisions.map((d) => (
              <tr key={d.id}>
                <td>{d.run_id ? <Link href={`/runs/${d.run_id}`}>{when(d.created_at)}</Link> : when(d.created_at)}</td>
                <td>{d.underlying}</td>
                <td><b>{d.decision.replace("_", " ")}</b><div className="small">by {d.decided_by}</div></td>
                <td>{d.contract ? `${strategyLabel(d.strategy)} ${d.contract}` : "–"}</td>
                <td className="r num">{d.fatal_objections}</td>
                <td className="r num">{d.outcome_status === "evaluated" ? rMult(d.outcome_r) : d.outcome_status === "pending" ? "after time stop" : "–"}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>

      {closing && <CloseDialog t={closing} onClose={() => setClosing(null)} onDone={(n) => { setClosing(null); load(); setToast(n ? `Closed. ${n} active lesson(s).` : "Closed."); setTimeout(() => setToast(""), 2500); }} />}
      {toast && <div className="toast" role="status">{toast}</div>}
    </>
  );
}

function CloseDialog({ t, onClose, onDone }: { t: any; onClose: () => void; onDone: (lessons: number) => void }) {
  const [px, setPx] = useState(String(t.ltp ?? ""));
  const [reason, setReason] = useState("manual");
  const [err, setErr] = useState("");
  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!(Number(px) > 0)) return setErr("Enter the exit price.");
    try {
      const r = await post<any>(`/trades/${t.id}/close`, { exit_price: Number(px), exit_reason: reason });
      onDone(r.active_lessons);
    } catch (e2: any) { setErr(e2.message); }
  }
  return (
    <div className="dialog-back" role="dialog" aria-modal="true" aria-labelledby="close-title" onClick={onClose}>
      <form className="dialog" onClick={(e) => e.stopPropagation()} onSubmit={save}>
        <h2 id="close-title">Close trade</h2>
        <p className="small">{t.contract}, entered at {price(t.entry_price)}</p>
        <div className="row">
          <div className="field"><label htmlFor="xp">Exit price</label><input id="xp" className="input num" value={px} onChange={(e) => setPx(e.target.value)} autoFocus /></div>
          <div className="field"><label htmlFor="xr">Reason</label>
            <select id="xr" className="select" value={reason} onChange={(e) => setReason(e.target.value)}>
              <option value="target">Hit target</option><option value="stop">Hit stop</option><option value="time">Time stop</option><option value="manual">Closed by me</option>
            </select></div>
        </div>
        <p className="small">Charges are worked out by the backend (Upstox charges API, or an estimate).</p>
        {err && <p className="error-text">{err}</p>}
        <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
          <button type="button" className="btn ghost" onClick={onClose}>Cancel</button>
          <button className="btn primary">Close trade</button>
        </div>
      </form>
    </div>
  );
}
