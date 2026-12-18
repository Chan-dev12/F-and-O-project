"use client";

import { useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { when } from "@/lib/format";
import { useDesk } from "@/components/Shell";
import Movers from "@/components/Movers";
import MarketWrap from "@/components/MarketWrap";

const KINDS = [["results", "Results"], ["dividend", "Dividend / record date"], ["rbi", "RBI policy"], ["fed", "US Fed"], ["budget", "Budget"], ["expiry", "Expiry"], ["other", "Other"]];

export default function Calendar() {
  const { health } = useDesk();
  const [rows, setRows] = useState<any[]>([]);
  const [form, setForm] = useState({ symbol: "", date: "", kind: "results", note: "" });
  const [err, setErr] = useState("");
  const load = () => api<any[]>("/calendar").then(setRows).catch((e) => setErr(e.message));
  useEffect(() => { if (health) load(); }, [health]);

  async function add(e: React.FormEvent) {
    e.preventDefault();
    if (!form.date) return setErr("Pick a date.");
    try { await post("/calendar", { ...form, symbol: form.symbol.trim() || "*" }); setForm({ ...form, symbol: "", note: "" }); setErr(""); load(); }
    catch (e2: any) { setErr(e2.message); }
  }
  async function del(id: number) { await api(`/calendar/${id}`, { method: "DELETE" }); load(); }

  return (
    <>
      <div className="head">
        <div>
          <h1>Events calendar</h1>
          <p className="lede">Results dates, RBI meetings and other events. The Betrayer checks this list for anything inside your holding period, and lessons learn from it (for example, buying calls the day before results). Dated events found in web news are added automatically and marked [web].</p>
        </div>
      </div>
      {health && <MarketWrap />}
      <Movers isAdmin={!!health?.user?.is_admin} />
      <div className="grid-desk">
        <form className="panel" onSubmit={add}>
          <h2 style={{ marginBottom: 14 }}>Add an event</h2>
          <div className="field"><label htmlFor="sym">Symbol</label>
            <input id="sym" className="input" placeholder="RELIANCE, or leave empty for market-wide" value={form.symbol} onChange={(e) => setForm({ ...form, symbol: e.target.value.toUpperCase() })} /></div>
          <div className="row">
            <div className="field"><label htmlFor="d">Date</label><input id="d" type="date" className="input" value={form.date} onChange={(e) => setForm({ ...form, date: e.target.value })} /></div>
            <div className="field"><label htmlFor="k">Kind</label>
              <select id="k" className="select" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })}>{KINDS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></div>
          </div>
          <div className="field"><label htmlFor="n">Note</label><input id="n" className="input" value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></div>
          {err && <p className="error-text">{err}</p>}
          <button className="btn primary">Add event</button>
        </form>
        <section className="panel">
          <h2 style={{ marginBottom: 10 }}>Coming up</h2>
          {rows.length === 0 ? <p className="empty">No events yet. Add the results dates of the stocks you trade.</p> : (
            <table className="table"><thead><tr><th>Date</th><th>Symbol</th><th>Event</th><th /></tr></thead>
              <tbody>{rows.map((r) => (
                <tr key={r.id}><td className="num">{r.date}</td><td>{r.symbol === "*" ? "Market-wide" : r.symbol}</td>
                  <td>{KINDS.find(([v]) => v === r.kind)?.[1] ?? r.kind}{r.note ? `: ${r.note}` : ""}</td>
                  <td><button className="btn small ghost" onClick={() => del(r.id)}>Remove</button></td></tr>
              ))}</tbody></table>
          )}
        </section>
      </div>
      <News onEvents={load} />
    </>
  );
}

const DIR: Record<string, string> = { bullish: "▲ bullish", bearish: "▼ bearish", mixed: "◆ mixed", unclear: "· unclear" };

function News({ onEvents }: { onEvents: () => void }) {
  const { health } = useDesk();
  const [data, setData] = useState<any>(null);
  const [filter, setFilter] = useState<"medium" | "high" | "low">("medium");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const load = () => api<any>(`/news?hours=48&impact=${filter}`).then(setData).catch((e) => setMsg(e.message));
  useEffect(() => { if (health) load(); }, [health, filter]); // eslint-disable-line react-hooks/exhaustive-deps
  async function refresh() {
    setBusy(true);
    setMsg("Searching India and world news…");
    try {
      const r = await post<any>("/news/refresh");
      setMsg(r.ok ? `${r.new} new headline(s), ${r.events_added} event(s) added to the calendar${r.alerts ? `, ${r.alerts} alert(s)` : ""}.`
        + (r.errors?.length ? ` Some searches failed (${r.errors.length}).` : "") : r.detail);
      load();
      onEvents();
    } catch (e: any) {
      setMsg(e.message);
    }
    setBusy(false);
  }
  return (
    <section className="panel" style={{ marginTop: 18 }}>
      <div className="panel-title">
        <div>
          <h2>News that may move the market</h2>
          <p className="small" style={{ margin: "4px 0 0" }}>
            India, world and your symbols, from web headlines (last 48 hours). Rated by {data?.classifier === "gemini" ? "Gemini" : "keyword rules"};
            the agents see the high and medium ones. Updated every 30 minutes{data?.last_refresh ? `, last at ${when(data.last_refresh)}` : ""}.
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <div className="seg" role="group" aria-label="Impact filter">
            {([["high", "High"], ["medium", "High + medium"], ["low", "All"]] as const).map(([v, l]) => (
              <button key={v} type="button" aria-pressed={filter === v} onClick={() => setFilter(v)}>{l}</button>
            ))}
          </div>
          <button className="btn primary small" onClick={refresh} disabled={busy}>{busy ? "Searching…" : "Search now"}</button>
        </div>
      </div>
      {msg && <p className="note" role="status">{msg}</p>}
      {data?.last_error && <p className="small">Last problem: {data.last_error}</p>}
      {data && data.items.length === 0 && <p className="empty">No headlines yet. Click “Search now”; it also runs by itself every 30 minutes.</p>}
      <div className="news">
        {data?.items.map((n: any) => (
          <article className="news-item" key={n.id}>
            <span className={`impact ${n.impact}`}>{n.impact}</span>
            <div>
              <a href={n.link} target="_blank" rel="noopener noreferrer">{n.title}</a>
              <div className="meta">
                <span>{n.source || "web"}</span>
                <span>{when(n.published_at)}</span>
                <span className={n.direction === "bullish" ? "up" : n.direction === "bearish" ? "down" : ""}>{DIR[n.direction] || n.direction}</span>
                <span>{n.kind}</span>
                <span>{n.symbols.length ? n.symbols.join(", ") : n.region === "world" ? "world" : "market-wide"}</span>
                {n.event_date && <span>event on {n.event_date}</span>}
              </div>
              {n.why && <div className="small" style={{ marginTop: 3 }}>{n.why}</div>}
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
