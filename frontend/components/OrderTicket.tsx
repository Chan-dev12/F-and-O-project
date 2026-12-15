"use client";

import { useEffect, useState } from "react";
import { post } from "@/lib/api";
import { price, rupees, strategyLabel } from "@/lib/format";

/** Preview -> type the confirm phrase -> place. Nothing is sent before the phrase is typed. */
export default function OrderTicket({ decisionId, pickId, onClose }: { decisionId?: string; pickId?: string; onClose: () => void }) {
  const [pv, setPv] = useState<any>(null);
  const [lots, setLots] = useState<string>("");
  const [confirm, setConfirm] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<any>(null);
  const [left, setLeft] = useState(0);

  async function preview(l?: number) {
    setErr("");
    setBusy(true);
    try {
      const p = await post<any>("/orders/preview", { ...(pickId ? { pick_id: pickId } : { decision_id: decisionId }), ...(l ? { lots: l } : {}) });
      setPv(p);
      setLots(String(p.lots));
      setLeft(p.expires_in);
    } catch (e: any) {
      setErr(e.message);
    }
    setBusy(false);
  }
  useEffect(() => { preview(); }, [decisionId, pickId]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!pv || done) return;
    const t = setInterval(() => setLeft((x) => Math.max(x - 1, 0)), 1000);
    return () => clearInterval(t);
  }, [pv, done]);

  async function place(e: React.FormEvent) {
    e.preventDefault();
    setErr("");
    setBusy(true);
    try {
      setDone(await post("/orders/place", { token: pv.token, confirm }));
    } catch (e2: any) {
      setErr(e2.message);
    }
    setBusy(false);
  }

  const failing = (pv?.checks || []).filter((c: any) => !c.ok);
  return (
    <div className="dialog-back" role="dialog" aria-modal="true" aria-labelledby="ticket-title" onClick={onClose}>
      <form className="dialog wide" onClick={(e) => e.stopPropagation()} onSubmit={place}>
        <h2 id="ticket-title">{pv?.live ? "Place order on Angel One" : "Place paper order"}</h2>
        {!pv && !err && <p className="small">Checking live prices, margin and risk rules…</p>}
        {pv && (
          <>
            <p className="small">{strategyLabel(pv.strategy)} · {pv.contract} · {pv.live ? "real money, LIMIT orders only" : "practice: no real order is sent"}</p>
            <div className="scroll-x">
              <table className="table">
                <thead><tr><th>Side</th><th>Contract</th><th className="r">Qty</th><th className="r">Limit</th><th>Product</th></tr></thead>
                <tbody>
                  {pv.legs.map((l: any, i: number) => (
                    <tr key={i}>
                      <td><span className={`side-tag ${l.side === "BUY" ? "buy" : "sell"}`}>{l.side}</span></td>
                      <td>{l.tradingsymbol}</td><td className="r num">{l.quantity}</td><td className="r num">{price(l.price)}</td>
                      <td className="small">{l.product === "CARRYFORWARD" ? "NRML (carry forward)" : l.product === "DELIVERY" ? "Delivery" : l.product}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="row" style={{ marginTop: 10 }}>
              <div className="field">
                <label htmlFor="tlots">Lots (lot size {pv.lot_size})</label>
                <div style={{ display: "flex", gap: 8 }}>
                  <input id="tlots" className="input num" value={lots} onChange={(e) => setLots(e.target.value.replace(/\D/g, ""))} />
                  <button type="button" className="btn small" disabled={busy || !Number(lots)} onClick={() => preview(Number(lots))}>Update</button>
                </div>
              </div>
              <div className="field">
                <span className="label">Value · margin</span>
                <span className="num" style={{ fontWeight: 700 }}>{rupees(pv.value)} · {pv.margin != null ? rupees(pv.margin) : "–"}</span>
                <span className="hint">Stop {price(pv.stop)} · target {price(pv.target)}{pv.gtt ? ` · GTT stop-loss at ${price(pv.gtt.trigger)}` : ""}</span>
              </div>
            </div>
            <ul className="checklist" aria-label="Checks">
              {pv.checks.map((c: any) => (
                <li key={c.check} className={c.ok ? "ok" : c.blocking ? "no" : "soft"}>
                  <span className="ic" aria-hidden>{c.ok ? "✓" : c.blocking ? "✕" : "!"}</span>
                  <span><b>{c.check}</b><span className="d">{c.detail}</span></span>
                </li>
              ))}
            </ul>
            {pv.notes?.map((n: string) => <p key={n} className="note">{n}</p>)}
            {done ? (
              <div className="confirm-box" role="status">
                <b className={done.ok ? "up" : "down"}>{done.ok ? "Done." : "Failed."}</b> {done.message}
                {done.order_ids?.length > 0 && <div className="small">Order ids: {done.order_ids.join(", ")}{done.gtt_ids?.length ? ` · GTT ${done.gtt_ids.join(", ")}` : ""}</div>}
                {done.trade_id && <div className="small">Added to your journal; the trade manager now watches its stop and target.</div>}
              </div>
            ) : pv.blocking ? (
              <p className="error-text" role="alert">Blocked by {failing.filter((c: any) => c.blocking).map((c: any) => c.check).join(", ")}. Nothing can be placed.</p>
            ) : (
              <div className="confirm-box">
                <label htmlFor="confirm" className="small">Type <b>{pv.confirm_phrase}</b> to {pv.live ? "send the order" : "record the paper order"} ({left}s left)</label>
                <input id="confirm" className="input" style={{ marginTop: 6 }} value={confirm} onChange={(e) => setConfirm(e.target.value)}
                       autoComplete="off" autoFocus />
              </div>
            )}
          </>
        )}
        {err && <p className="error-text" role="alert">{err}</p>}
        <div style={{ display: "flex", gap: 10, justifyContent: "flex-end", marginTop: 14 }}>
          <button type="button" className="btn ghost" onClick={onClose}>{done ? "Close" : "Cancel"}</button>
          {pv && !done && left === 0 && <button type="button" className="btn" onClick={() => preview(Number(lots) || undefined)}>Refresh prices</button>}
          {pv && !done && !pv.blocking && left > 0 && (
            <button className={`btn ${pv.legs[0]?.side === "SELL" && pv.legs.length === 1 ? "sell" : "primary"}`}
                    disabled={busy || confirm.trim().toUpperCase() !== String(pv.confirm_phrase).toUpperCase()}>
              {busy ? "Sending…" : pv.live ? "Place order" : "Record paper order"}
            </button>
          )}
        </div>
      </form>
    </div>
  );
}
