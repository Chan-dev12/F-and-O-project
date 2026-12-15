"use client";

import { useState } from "react";
import { post } from "@/lib/api";
import { rupees } from "@/lib/format";

export default function TradeDialog({ mode, r, live, onClose }: { mode: "paper" | "real"; r: any; live?: number | null; onClose: () => void }) {
  const [entry, setEntry] = useState(String(live ?? r.entry ?? ""));
  const [lots, setLots] = useState(String(r.lots ?? 1));
  const [err, setErr] = useState("");
  const [done, setDone] = useState(false);
  const qty = Number(lots) * (r.lot_size || 1);
  const risk = Math.abs(Number(entry) - (r.stop ?? 0)) * qty;

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!(Number(entry) > 0)) return setErr("Enter the price you got filled at.");
    if (!(Number(lots) >= 1)) return setErr("Lots must be at least 1.");
    try {
      await post("/trades", {
        decision_id: r.decision_id, underlying: r.symbol, instrument_key: r.instrument_key, contract: r.contract,
        strategy: r.strategy, mode, entry_price: Number(entry), lots: Number(lots), lot_size: r.lot_size || 1,
        stop: r.stop, target: r.target, time_stop_days: r.time_stop_days,
      });
      setDone(true);
      setTimeout(onClose, 900);
    } catch (e2: any) {
      setErr(e2.message);
    }
  }

  return (
    <div className="dialog-back" role="dialog" aria-modal="true" aria-labelledby="trade-title" onClick={onClose}>
      <form className="dialog" onClick={(e) => e.stopPropagation()} onSubmit={save}>
        <h2 id="trade-title">Record {mode} trade</h2>
        <p className="small">{r.contract}. This only logs the trade in your journal; no order is placed.</p>
        {r.decision && r.decision !== "TAKE" && r.decision !== "PICK" && (
          <p className="error-text">The Judge said {r.decision}. Recording it marks this as an override, and lessons will track how overrides go.</p>
        )}
        <div className="row">
          <div className="field">
            <label htmlFor="fill">Fill price</label>
            <input id="fill" className="input num" value={entry} onChange={(e) => setEntry(e.target.value)} autoFocus />
          </div>
          <div className="field">
            <label htmlFor="lots">Lots</label>
            <input id="lots" className="input num" value={lots} onChange={(e) => setLots(e.target.value)} />
          </div>
        </div>
        <p className="small">Loss at the stop: {rupees(risk)}</p>
        {err && <p className="error-text" role="alert">{err}</p>}
        <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", marginTop: 14 }}>
          <button type="button" className="btn ghost" onClick={onClose}>Cancel</button>
          <button className="btn primary" disabled={done}>{done ? "Recorded" : "Record trade"}</button>
        </div>
      </form>
    </div>
  );
}
