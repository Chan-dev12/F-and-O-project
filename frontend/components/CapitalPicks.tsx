"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { post } from "@/lib/api";
import { pct, price, rupees, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";
import TradeDialog from "@/components/TradeDialog";
import OrderTicket from "@/components/OrderTicket";
import ChanceBadge from "@/components/ChanceBadge";

type Pick = {
  id: string; symbol: string; instrument_key: string; label: string; kind: "CE" | "PE" | "EQ"; strategy: string;
  entry: number; stop: number; target: number; lots: number; lot_size: number; qty: number; cost: number;
  max_loss: number; reward: number; charges: number; expected: number; p_target: number; p_stop: number;
  move_to_target_pct: number; hold_days: number; exit_by: string; dte?: number | null; why_not?: string;
};
type Result = {
  items: Pick[]; not_worth: Pick[]; examined: number; fitting: number; symbols: number; skipped: string[];
  hold_days: number; target_r: number; min_chance: number; closest: any; as_of: string; data_mode: string;
  capital: number; risk_pct: number;
};

const KIND: Record<string, string> = { EQ: "Stock", CE: "Call", PE: "Put" };
const STALE_MS = 30 * 60 * 1000;  // the server keeps a list tradable for 30 minutes

// kept outside the component so the list survives switching tabs (and a request still running when you leave)
let saved: Record<string, Result | null> = {};
let inflight: Record<string, Promise<Result> | null> = {};
const key = (uid: string) => `desk.picks.${uid}`;

function load(uid: string): Result | null {
  if (!(uid in saved)) {
    try { saved[uid] = JSON.parse(localStorage.getItem(key(uid)) || "null"); } catch { saved[uid] = null; }
  }
  return saved[uid];
}

const dayLabel = (iso: string) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });

/** Calls for your capital: the ranked list of contracts that fit the budget; click one to paper trade or trade for real. */
export default function CapitalPicks({ form, onError }: { form: any; onError?: (m: string) => void }) {
  const { health } = useDesk();
  const uid = health ? health.user?.id || "anon" : null;
  const [res, setRes] = useState<Result | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [chosen, setChosen] = useState<Pick | null>(null);

  useEffect(() => {
    if (!uid) return;
    setRes(load(uid));
    const p = inflight[uid];
    if (p) { setBusy(true); p.then(setRes).catch((e) => setErr(e.message)).finally(() => setBusy(false)); }
  }, [uid]);

  async function find() {
    if (!uid || !form) return;
    const capital = Number(form.capital), risk_pct = Number(form.risk_pct);
    if (!(capital > 0) || !(risk_pct > 0)) return setErr("Enter your capital and max loss % below first.");
    setErr(""); setBusy(true);
    const body = {
      capital, risk_pct, target_r: Number(form.target_r) || 2, hold_days: Number(form.hold_days) || 3,
      tolerance_pct: Number(form.tolerance_pct) || 0, allow_stocks: !!form.allow_stocks,
      allow_stock_options: !!form.allow_stock_options, allow_index_options: !!form.allow_index_options,
      universe: String(form.universe || "").split(/[\s,]+/).filter(Boolean),
    };
    const p = post<Result>("/picks", body).then((r) => {
      const full = { ...r, capital, risk_pct };
      saved[uid] = full;
      try { localStorage.setItem(key(uid), JSON.stringify(full)); } catch { /* storage full: keep in memory */ }
      return full;
    });
    inflight[uid] = p;
    try { setRes(await p); }
    catch (e: any) { setErr(e.message); onError?.(e.message); }
    finally { inflight[uid] = null; setBusy(false); }
  }

  const old = res ? Date.now() - Date.parse(res.as_of) > STALE_MS : false;
  return (
    <section className="panel picks" aria-label="Calls for your capital">
      <div className="panel-title">
        <div>
          <h2>Calls for your capital</h2>
          <span className="small">
            Every contract that fits your capital and max loss, ranked by the chance of hitting your target before the stop.
            Charges are taken off. Click a call to paper trade it or place it for real.
          </span>
        </div>
        <button type="button" className="btn primary" onClick={find} disabled={busy || !form}>
          {busy ? "Checking every contract…" : res ? "Refresh" : "Show my calls"}
        </button>
      </div>
      {err && <p className="error-text" role="alert">{err}</p>}

      {res && (
        <p className="small">
          For {rupees(res.capital)} with {res.risk_pct}% max loss ({rupees(res.capital * res.risk_pct / 100)}), target {res.target_r}× the risk,
          hold {res.hold_days} day{res.hold_days > 1 ? "s" : ""} · checked {res.examined} contracts on {res.symbols} symbols, {res.fitting} fit ·{" "}
          {when(res.as_of)}{res.data_mode === "demo" ? " · demo data" : ""}
        </p>
      )}
      {res && old && (
        <p className="warn-strip panel">This list is more than 30 minutes old. Refresh before trading: prices have moved.</p>
      )}

      {res && res.items.length > 0 && (
        <ul className="pick-list" role="list">
          {res.items.map((p, i) => (
            <li key={p.id}>
              <button type="button" className="pick" onClick={() => setChosen(p)} aria-label={`Trade ${p.label}`}>
                <span className="pick-rank num">{i + 1}</span>
                <span className="pick-name">
                  <b>{p.label}</b>
                  <span className="small">
                    <span className={`chip ${p.kind === "PE" ? "not-working" : p.kind === "CE" ? "working" : "thin"}`}>{KIND[p.kind]}</span>{" "}
                    Buy {p.lots > 1 || p.lot_size > 1 ? `${p.lots} × ${p.lot_size} = ${p.qty} qty` : `${p.qty} qty`} at {price(p.entry)} · cost {rupees(p.cost)}
                  </span>
                </span>
                <span className="pick-fig"><span>Target</span><b className="num up">{price(p.target)}</b><span className="num up">+{rupees(p.reward)}</span></span>
                <span className="pick-fig"><span>Stop</span><b className="num down">{price(p.stop)}</b><span className="num down">−{rupees(p.max_loss)}</span></span>
                <span className="pick-fig"><span>Avg after charges</span><b className="num up">+{rupees(p.expected)}</b><span>exit by {dayLabel(p.exit_by)}</span></span>
                <ChanceBadge p={p.p_target} stop={p.p_stop} />
                <span className="btn small pick-go">Trade…</span>
              </button>
            </li>
          ))}
        </ul>
      )}

      {res && res.items.length === 0 && (
        <div className="empty">
          <h3>Nothing worth trading with {rupees(res.capital)} right now</h3>
          {res.fitting === 0 ? (
            <p>No contract fits your capital and max loss today.
              {res.closest && <> The cheapest is <b>{res.closest.label || res.closest.trading_symbol}</b>: it needs about {rupees(res.closest.need_capital)} capital
                {res.closest.need_risk_pct ? <> or a {res.closest.need_risk_pct}% max loss</> : null} ({res.closest.reason}).</>}
            </p>
          ) : (
            <p>{res.fitting} contract{res.fitting === 1 ? "" : "s"} fit your budget, but none has at least a {pct(res.min_chance)} chance of the target
              AND a positive average after charges. Below is why. A bigger capital, a longer hold or a smaller target (Target × risk) changes this.</p>
          )}
        </div>
      )}

      {res && res.not_worth.length > 0 && (
        <details className="not-worth" open={res.items.length === 0}>
          <summary>Fit your budget but not worth it ({res.not_worth.length})</summary>
          <div className="scroll-x">
            <table className="table tight">
              <thead><tr><th>Contract</th><th className="r">Cost</th><th className="r">Hits target</th><th className="r">Charges</th><th className="r">Avg after charges</th><th>Why not</th></tr></thead>
              <tbody>
                {res.not_worth.map((p) => (
                  <tr key={p.id}>
                    <td><b>{p.label}</b></td>
                    <td className="r num">{rupees(p.cost)}</td>
                    <td className="r num">{pct(p.p_target)}</td>
                    <td className="r num">{rupees(p.charges)}</td>
                    <td className={`r num ${p.expected > 0 ? "up" : "down"}`}>{p.expected > 0 ? "+" : "−"}{rupees(Math.abs(p.expected))}</td>
                    <td className="small">{p.why_not}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}

      {res && (
        <p className="small" style={{ marginTop: 10 }}>
          Chances come from 1,500 price paths based on how each stock or index really moves. They are estimates, not promises. Not financial advice.
          {res.skipped.length > 0 && <> Skipped (no data): {res.skipped.join(", ")}.</>}
        </p>
      )}

      {chosen && <TradeChooser p={chosen} old={old} onClose={() => setChosen(null)} />}
    </section>
  );
}

/** Asks how to take the call: paper (practice) or a real Angel One order. */
function TradeChooser({ p, old, onClose }: { p: Pick; old: boolean; onClose: () => void }) {
  const { health } = useDesk();
  const [step, setStep] = useState<"choose" | "paper" | "real" | "self">("choose");
  const brokerLive = !!health?.broker_live;
  const ordersOn = !!health?.orders_enabled;
  const canReal = brokerLive && ordersOn;
  const r = {
    decision: "PICK", symbol: p.symbol, instrument_key: p.instrument_key, contract: p.label, strategy: p.strategy,
    entry: p.entry, lots: p.lots, lot_size: p.lot_size, stop: p.stop, target: p.target, time_stop_days: p.hold_days,
  };

  if (step === "paper") return <TradeDialog mode="paper" r={r} onClose={onClose} />;
  if (step === "self") return <TradeDialog mode="real" r={r} onClose={onClose} />;
  if (step === "real") return <OrderTicket pickId={p.id} onClose={onClose} />;

  return (
    <div className="dialog-back" role="dialog" aria-modal="true" aria-labelledby="choose-title" onClick={onClose}>
      <div className="dialog chooser" onClick={(e) => e.stopPropagation()}>
        <div className="chooser-head">
          <h2 id="choose-title">{p.label}</h2>
          <ChanceBadge p={p.p_target} stop={p.p_stop} />
        </div>
        <p className="small">
          Buy {p.qty} qty at {price(p.entry)} (cost {rupees(p.cost)}). Target {price(p.target)} (+{rupees(p.reward)}), stop {price(p.stop)} (−{rupees(p.max_loss)}),
          exit by {dayLabel(p.exit_by)}. {pct(p.p_target)} chance of the target first; average after charges +{rupees(p.expected)}.
        </p>
        {old && <p className="error-text">This list is more than 30 minutes old: refresh it for live prices first.</p>}
        <h3 className="chooser-q">How do you want to take this call?</h3>
        <div className="chooser-options">
          <button type="button" className="choice" onClick={() => setStep("paper")} autoFocus>
            <b>Paper trade</b>
            <span>Practice with pretend money. It goes in your journal and is tracked to the target, stop or exit date. No real order.</span>
          </button>
          <button type="button" className="choice real" onClick={() => setStep("real")} disabled={!canReal || old}>
            <b>Real trade</b>
            <span>
              {canReal
                ? "Places a LIMIT order on your Angel One account. You see live checks and type the confirm phrase before anything is sent."
                : brokerLive
                  ? "Real orders are off. Turn on 'Allow real orders' in My settings (the server also needs ORDERS_ENABLED=true)."
                  : "Connect your Angel One account in My settings to place real orders from here."}
            </span>
          </button>
        </div>
        {!canReal && (
          <p className="small" style={{ marginTop: 10 }}>
            <Link href="/settings">Open My settings</Link> · Already bought it in the Angel One app?{" "}
            <button type="button" className="linklike" onClick={() => setStep("self")}>Log it as a real trade</button>
          </p>
        )}
        <div style={{ display: "flex", justifyContent: "flex-end", marginTop: 14 }}>
          <button type="button" className="btn ghost" onClick={onClose}>Cancel</button>
        </div>
      </div>
    </div>
  );
}
