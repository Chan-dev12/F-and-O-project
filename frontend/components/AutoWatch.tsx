"use client";

import { useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { price, rupees } from "@/lib/format";
import { ChartModal } from "@/components/PriceChart";
import ChanceBadge from "@/components/ChanceBadge";

type Settings = { on: boolean; capital: number; risk_pct: number; target_r: number; hold_days: number; max_ideas: number;
  min_chance: number; symbols: string; index_options: boolean; stock_options: boolean };

const STATUS: Record<string, [string, string]> = {
  watching: ["Watching", "weak"], triggered: ["Entry hit", "working"], missed: ["Fell through stop", "bad"], expired: ["Expired", ""],
};

/** Morning watch list with entry prices; Telegram alerts when a premium touches its entry. */
export default function AutoWatch() {
  const [st, setSt] = useState<{ settings: Settings; ideas: any[]; running: boolean } | null>(null);
  const [f, setF] = useState<Settings | null>(null);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");
  const [chart, setChart] = useState<{ key: string; name: string } | null>(null);
  const load = () => api<any>("/autowatch").then((d) => { setSt(d); setF((cur) => cur ?? d.settings); }).catch((e) => setMsg(e.message));
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, []);
  if (!st || !f) return null;
  const changed = JSON.stringify(f) !== JSON.stringify(st.settings);

  async function save(next?: Partial<Settings>) {
    setBusy("save"); setMsg("");
    try { const r = await api<any>("/autowatch", { method: "PUT", body: JSON.stringify({ ...f, ...(next || {}) }) }); setF(r.settings); await load(); setMsg("Saved."); }
    catch (e: any) { setMsg(e.message); }
    setBusy("");
  }
  async function planNow() {
    setBusy("plan"); setMsg("");
    try { await post("/autowatch/plan", {}); await load(); setMsg("Picked. The list was also sent to your Telegram."); }
    catch (e: any) { setMsg(e.message); }
    setBusy("");
  }
  const num = (k: keyof Settings) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: Number(e.target.value) });

  return (
    <section className="panel" style={{ marginBottom: 16 }}>
      <div className="panel-title">
        <h2>Auto watch</h2>
        <label className="toggle small"><input type="checkbox" checked={f.on} onChange={(e) => save({ on: e.target.checked })} disabled={!!busy} /> {f.on ? "On" : "Off"}</label>
      </div>
      <p className="small">
        At 9:25, 11:30 and 1:30 pm the app picks the contracts that fit this budget with the best chance of hitting your target, and
        sets an entry price a little below the current premium. You get the list on Telegram, then an <b>Entry now</b> alert the moment
        a premium touches its entry, with the exact exit prices.
      </p>
      <div className="aw-grid">
        <div className="field"><label htmlFor="aw-c">Capital ₹</label><input id="aw-c" className="input" type="number" value={f.capital} onChange={num("capital")} /></div>
        <div className="field"><label htmlFor="aw-r">Max loss per trade %</label><input id="aw-r" className="input" type="number" step="0.5" value={f.risk_pct} onChange={num("risk_pct")} /></div>
        <div className="field"><label htmlFor="aw-t">Target (× risk)</label><input id="aw-t" className="input" type="number" step="0.5" value={f.target_r} onChange={num("target_r")} /></div>
        <div className="field"><label htmlFor="aw-h">Hold up to (days)</label><input id="aw-h" className="input" type="number" value={f.hold_days} onChange={num("hold_days")} /></div>
        <div className="field"><label htmlFor="aw-n">Ideas per pick</label><input id="aw-n" className="input" type="number" value={f.max_ideas} onChange={num("max_ideas")} /></div>
        <div className="field"><label htmlFor="aw-p">Min chance of target %</label>
          <input id="aw-p" className="input" type="number" value={Math.round(f.min_chance * 100)} onChange={(e) => setF({ ...f, min_chance: Number(e.target.value) / 100 })} /></div>
      </div>
      <div className="field"><label htmlFor="aw-s">Symbols (blank = NIFTY, BANKNIFTY and your watch list)</label>
        <input id="aw-s" className="input" placeholder="NIFTY, BANKNIFTY, RELIANCE" value={f.symbols} onChange={(e) => setF({ ...f, symbols: e.target.value })} /></div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <button className="btn primary" type="button" disabled={!changed || !!busy} onClick={() => save()}>Save</button>
        <button className="btn" type="button" disabled={!!busy} onClick={planNow}>{busy === "plan" ? "Picking… (up to a minute)" : "Pick now"}</button>
        {msg && <span className="small">{msg}</span>}
      </div>

      <h3 style={{ marginTop: 18 }}>Today&apos;s list</h3>
      {st.ideas.length === 0 ? <p className="small">{f.on ? "The first pick is at 9:25 on market days. Press Pick now to see one right away." : "Turn Auto watch on to get a list every market day."}</p> : (
        <div className="scroll-x">
          <table className="table tight">
            <thead><tr><th>Contract</th><th className="r">Now</th><th className="r">Enter at</th><th className="r">Target</th><th className="r">Stop</th><th className="r">Chance</th><th>Status</th><th></th></tr></thead>
            <tbody>
              {st.ideas.map((i) => {
                const [label, chip] = STATUS[i.status] || [i.status, ""];
                return (
                  <tr key={i.id}>
                    <td><b>{i.label}</b><span className="small" style={{ display: "block" }}>{i.lots} × {i.lot_size} qty · exit by {i.exit_by}</span></td>
                    <td className="r num">{price(i.price_at_pick)}</td>
                    <td className="r num"><b>{price(i.entry)}–{price(i.entry_high)}</b></td>
                    <td className="r num up">{price(i.target)}<span className="small" style={{ display: "block" }}>+{rupees((i.target - i.entry) * i.lot_size * i.lots)}</span></td>
                    <td className="r num down">{price(i.stop)}<span className="small" style={{ display: "block" }}>−{rupees((i.entry - i.stop) * i.lot_size * i.lots)}</span></td>
                    <td className="r num"><ChanceBadge p={i.p_target} size="sm" label="" /></td>
                    <td><span className={`chip ${chip}`}>{label}</span>{i.triggered_price ? <span className="small" style={{ display: "block" }}>at ₹{i.triggered_price}</span> : null}</td>
                    <td><button className="btn ghost small" type="button" onClick={() => setChart({ key: i.instrument_key, name: i.label })}>Chart</button></td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <p className="small">Chances are estimates from how each stock or index has moved, not promises. Not financial advice.</p>
      {chart && <ChartModal instrumentKey={chart.key} title={chart.name} option onClose={() => setChart(null)} />}
    </section>
  );
}
