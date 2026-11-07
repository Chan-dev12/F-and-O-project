"use client";

import { useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { useDesk } from "@/components/Shell";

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
          <p className="lede">Results dates, RBI meetings and other events. The Betrayer checks this list for anything inside your holding period, and lessons learn from it (for example, buying calls the day before results).</p>
        </div>
      </div>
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
                  <td>{KINDS.find(([v]) => v === r.kind)?.[1]}{r.note ? `: ${r.note}` : ""}</td>
                  <td><button className="btn small ghost" onClick={() => del(r.id)}>Remove</button></td></tr>
              ))}</tbody></table>
          )}
        </section>
      </div>
    </>
  );
}
