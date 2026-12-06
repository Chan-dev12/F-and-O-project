"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, post } from "@/lib/api";
import { clock } from "@/lib/format";

/** Recent premium spikes found by the momentum scanner, with the reason. */
export default function Movers({ isAdmin }: { isAdmin?: boolean }) {
  const [st, setSt] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const load = () => api<any>("/momentum/status").then(setSt).catch(() => {});
  useEffect(() => { load(); const t = setInterval(load, 60000); return () => clearInterval(t); }, []);

  async function scan() {
    setBusy(true); setMsg("");
    try {
      const r = await post<any>("/momentum/scan", {});
      setMsg(r.alerts.length ? `${r.alerts.length} alert(s) sent.` : "Scan done: nothing jumped enough to alert.");
      setSt(r.status);
    } catch (e: any) { setMsg(e.message); }
    setBusy(false);
  }

  if (!st || st.enabled === false) return null;
  const r = st.rules || {};
  return (
    <section className="panel" style={{ marginBottom: 16 }}>
      <div className="panel-title">
        <h2>Live movers</h2>
        <span className="small">
          {st.market_open ? (st.last_scan ? `Last scan ${clock(st.last_scan, false)}` : "Starting…") : "Market closed: scanning resumes at 9:15"}
        </span>
      </div>
      <p className="small">
        Watching near-the-money calls and puts of {st.symbols?.length || 0} symbols every minute. Alert when a premium is up
        {" "}{r.pct_5m}%+ in 5 min or {r.pct_15m}%+ in 15 min, at least ₹{r.min_premium}, with {r.min_lots}+ lots traded.
        A 9:20 opening report covers gaps and the biggest gainers. Alerts go to the bell and your Telegram.
      </p>
      {st.last_error && <p className="down small">Last problem: {st.last_error}</p>}
      {(st.recent || []).length === 0 ? <p className="small">No spikes yet today.</p> : (
        <ul className="plain">
          {st.recent.map((m: any, i: number) => (
            <li key={i}>
              <b>⚡ {m.contract}</b> <span className="up num">+{m.pct}%</span> in {Math.round(m.minutes)} min · ₹{m.ltp}
              <span className="small"> · {clock(m.at, false)}</span>
              <div className="small">
                {m.why?.type === "news"
                  ? <>Why: {m.why.label} – <a href={m.why.link} target="_blank" rel="noreferrer">{m.why.headline}</a></>
                  : <>Why: {m.why?.label}; {m.why?.detail}</>}
                {" · "}<Link href={`/analyze?q=${encodeURIComponent(`${m.symbol} ${m.strike} ${m.kind}`)}`}>Analyze</Link>
              </div>
            </li>
          ))}
        </ul>
      )}
      {isAdmin && (
        <div style={{ marginTop: 8 }}>
          <button className="btn small" disabled={busy} onClick={scan}>{busy ? "Scanning…" : "Scan now"}</button>
          {msg && <span className="small" style={{ marginLeft: 8 }}>{msg}</span>}
        </div>
      )}
    </section>
  );
}
