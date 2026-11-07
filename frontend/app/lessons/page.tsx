"use client";

import { useEffect, useState } from "react";
import { api, ApiError, post } from "@/lib/api";
import { pct, rMult, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";

export default function Lessons() {
  const { health } = useDesk();
  const [rows, setRows] = useState<any[]>([]);
  const [msg, setMsg] = useState("");
  const load = () => api<any[]>("/lessons").then(setRows).catch((e) => setMsg(e.message));
  useEffect(() => { if (health) load(); }, [health]);

  async function recompute() { await post("/lessons/recompute"); load(); setMsg("Lessons recomputed from your journal."); }
  async function seed() {
    try { const r = await post<any>("/demo/seed"); setMsg(`Added ${r.trades} demo trades; ${r.lessons.length} lessons found.`); load(); }
    catch (e) { setMsg((e as ApiError).message); }
  }
  async function toggle(l: any) {
    await api(`/lessons/${l.id}`, { method: "PATCH", body: JSON.stringify({ muted: !l.muted }) });
    load();
  }
  const active = rows.filter((r) => r.active);
  const retired = rows.filter((r) => !r.active);

  return (
    <>
      <div className="head">
        <div>
          <h1>Lessons from losses</h1>
          <p className="lede">
            Patterns where you keep losing, found from your closed trades and the scored calls you didn't record.
            The Betrayer must raise every lesson that matches a new trade, and strong lessons count as fatal objections.
          </p>
        </div>
        <div style={{ display: "flex", gap: 10 }}>
          {health?.data_mode === "demo" && <button className="btn" onClick={seed}>Add demo history</button>}
          <button className="btn primary" onClick={recompute}>Recompute</button>
        </div>
      </div>
      {msg && <p className="small" role="status">{msg}</p>}

      <section className="panel">
        {active.length === 0 ? (
          <div className="empty">
            <h3>No lessons yet</h3>
            <p>A lesson appears once a pattern has lost at least 4 times with a loss rate of 70% or more, clearly worse than your average.
              Record trades from verdicts and close them to build the journal.</p>
          </div>
        ) : (
          <div className="scroll-x"><table className="table">
            <thead><tr><th>Lesson</th><th>Weight</th><th className="r">Times</th><th className="r">Lost</th><th className="r">Avg</th><th className="r">Raised</th><th /></tr></thead>
            <tbody>{active.map((l) => (
              <tr key={l.id} style={{ opacity: l.muted ? 0.55 : 1 }}>
                <td style={{ fontFamily: "var(--serif)", fontSize: 17 }}>{l.text}
                  <div className="small">{l.condition.join(", ")}. Since {when(l.first_seen)}</div></td>
                <td><span className={`chip ${l.severity === "fatal" ? "not-working" : "weak"}`}>{l.severity === "fatal" ? "fatal" : "major"}</span></td>
                <td className="r num">{l.n}</td><td className="r num">{pct(l.loss_rate)}</td>
                <td className="r num down">{rMult(l.avg_r)}</td><td className="r num">{l.times_triggered}</td>
                <td><button className="btn small" onClick={() => toggle(l)}>{l.muted ? "Unmute" : "Mute"}</button></td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>
      {retired.length > 0 && (
        <section className="panel">
          <h3 style={{ marginBottom: 8 }}>Retired lessons</h3>
          <p className="small">These patterns no longer meet the bar, usually because later trades went better.</p>
          <ul>{retired.map((l) => <li key={l.id} className="small">{l.text}</li>)}</ul>
        </section>
      )}
    </>
  );
}
