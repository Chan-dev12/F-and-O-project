"use client";

import { useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { price, when } from "@/lib/format";

type Wrap = { day: string; final: boolean; by: string; facts: any; text: any; updated_at?: string; sent_at?: string };

const sgn = (v?: number | null, d = 2) => (v === null || v === undefined ? "–" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}%`);
const tone = (v?: number | null) => (!v ? "" : v > 0 ? "up" : "down");
const BIAS_TONE: Record<string, string> = { bullish: "working", "mildly bullish": "working", neutral: "thin", "mildly bearish": "not-working", bearish: "not-working" };

/** Today's market wrap: what happened, what moved it up or down, and tomorrow's odds, range and levels. */
export default function MarketWrap() {
  const [w, setW] = useState<Wrap | null>(null);
  const [days, setDays] = useState<string[]>([]);
  const [busy, setBusy] = useState("");
  const [msg, setMsg] = useState("");
  const [pref, setPref] = useState<{ telegram: boolean; linked: boolean } | null>(null);

  const load = (day?: string) => api<{ wrap: Wrap | null; days: string[] }>(`/news/wrap${day ? `?day=${day}` : ""}`)
    .then((r) => { setW(r.wrap); setDays(r.days); }).catch((e) => setMsg(e.message));
  useEffect(() => { load(); api<any>("/news/wrap/prefs").then(setPref).catch(() => {}); }, []);

  async function run(name: string, fn: () => Promise<any>, ok?: string) {
    setBusy(name); setMsg("");
    try { await fn(); if (ok) setMsg(ok); } catch (e: any) { setMsg(e.message); }
    setBusy("");
  }

  const f = w?.facts || {};
  const t = w?.text || {};
  const n = f.indices?.NIFTY;
  const o = f.odds || {};
  return (
    <section className="panel wrap" aria-label="Market wrap">
      <div className="panel-title">
        <div>
          <h2>Market wrap{w ? `, ${new Date(w.day + "T00:00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })}` : ""}</h2>
          <span className="small">
            {w ? <>{w.final ? "After the close" : "So far today"} · written by {w.by === "gemini" ? "Gemini from the facts below" : "rules (Gemini unavailable)"} · {when(w.updated_at)}</>
              : "Built every weekday at 3:40 pm and sent to Telegram."}
          </span>
        </div>
        <div className="wrap-actions">
          {days.length > 1 && (
            <select className="select" aria-label="Day" value={w?.day || ""} onChange={(e) => load(e.target.value)}>
              {days.map((d) => <option key={d} value={d}>{new Date(d + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" })}</option>)}
            </select>
          )}
          <button type="button" className="btn ghost small" disabled={!!busy}
                  onClick={() => run("build", async () => { const r = await post<{ wrap: Wrap }>("/news/wrap/refresh", {}); setW(r.wrap); load(r.wrap.day); })}>
            {busy === "build" ? "Writing…" : w ? "Rebuild now" : "Build now"}
          </button>
          {w && pref?.linked && (
            <button type="button" className="btn ghost small" disabled={!!busy}
                    onClick={() => run("send", () => post("/news/wrap/send", { day: w.day }), "Sent to your Telegram.")}>Send to Telegram</button>
          )}
        </div>
      </div>
      {msg && <p className="small" role="status">{msg}</p>}
      {!w && <p className="empty">No wrap yet. It is written after the close, or press Build now for today so far.</p>}

      {w && (
        <>
          <div className="wrap-tape">
            {Object.entries(f.indices || {}).map(([k, v]: any) => (
              <div key={k}><span>{v.name}</span><b className="num">{price(v.close)}</b><span className={`num ${tone(v.change_pct)}`}>{sgn(v.change_pct)} ({v.change > 0 ? "+" : ""}{v.change?.toFixed(0)})</span></div>
            ))}
            {f.vix && <div><span>India VIX</span><b className="num">{f.vix.close}</b><span className={`num ${tone(-f.vix.change_pct)}`}>{sgn(f.vix.change_pct)}</span></div>}
            {f.nse?.breadth ? (
              <div><span>NSE stocks up / down</span><b className="num">{f.nse.breadth.up.toLocaleString("en-IN")} / {f.nse.breadth.down.toLocaleString("en-IN")}</b><span>{f.nse.breadth_source}</span></div>
            ) : f.breadth && <div><span>Stocks up / down</span><b className="num">{f.breadth.up} / {f.breadth.down}</b><span>of {f.breadth.of} tracked</span></div>}
          </div>

          <h3 className="wrap-headline">{t.headline}</h3>
          <p>{t.what_happened}</p>

          <div className="wrap-drivers">
            <div>
              <h4 className="up">What pushed it up</h4>
              {t.drivers_up?.length ? <ul>{t.drivers_up.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul> : <p className="small">Nothing stood out.</p>}
            </div>
            <div>
              <h4 className="down">What pulled it down</h4>
              {t.drivers_down?.length ? <ul>{t.drivers_down.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul> : <p className="small">Nothing stood out.</p>}
            </div>
          </div>

          {(f.sectors && Object.keys(f.sectors).length > 0) && (
            <p className="small">
              <b>Sectors:</b> {Object.entries(f.sectors).map(([k, v]: any) => <span key={k} className={tone(v)}>{k} {sgn(v)} </span>)}
              {f.gainers?.length > 0 && <> · <b>Top:</b> {f.gainers.map((g: any) => `${g.symbol} ${sgn(g.change_pct)}`).join(", ")}</>}
              {f.losers?.length > 0 && <> · <b>Bottom:</b> {f.losers.map((g: any) => `${g.symbol} ${sgn(g.change_pct)}`).join(", ")}</>}
            </p>
          )}

          {(f.nse?.gainers?.length > 0 || f.nse?.losers?.length > 0) && (
            <p className="small">
              <b>Across NSE</b> ({f.nse.movers_source}):{" "}
              {f.nse.gainers?.length > 0 && <>top <span className="up">{f.nse.gainers.map((g: any) => `${g.symbol} ${sgn(g.change_pct)}`).join(", ")}</span></>}
              {f.nse.losers?.length > 0 && <> · bottom <span className="down">{f.nse.losers.map((g: any) => `${g.symbol} ${sgn(g.change_pct)}`).join(", ")}</span></>}
            </p>
          )}

          <div className="wrap-next">
            <div className="panel-title">
              <h3>Tomorrow</h3>
              <span className={`chip ${BIAS_TONE[f.bias] || "thin"}`}>Lean: {f.bias || "neutral"}</span>
            </div>
            <p>{t.outlook}</p>
            <div className="wrap-figs">
              {o.n > 0 && (
                <div>
                  <span>Next day higher, after days like today</span>
                  <b className="num">{o.up_pct}%</b>
                  <span>{o.n} such days in {o.years} years · all days {o.base_up_pct}%</span>
                  <div className="wrap-bar" aria-hidden><i style={{ width: `${o.up_pct}%` }} /><em style={{ left: `${o.base_up_pct}%` }} /></div>
                </div>
              )}
              {f.range && n && (
                <div><span>Likely range (one typical day)</span><b className="num">{price(f.range.low)} – {price(f.range.high)}</b><span>±{f.range.sd_pts?.toFixed(0)} pts ({f.range.sd_pct}%): {f.range.note}</span></div>
              )}
              {f.levels && (
                <div><span>Levels</span>
                  <b className="num"><span className="up">S {f.levels.support?.map((x: number) => x.toFixed(0)).join(", ")}</span> · <span className="down">R {f.levels.resistance?.map((x: number) => x.toFixed(0)).join(", ")}</span></b>
                  <span>{f.levels.support_why?.[0]} / {f.levels.resistance_why?.[0]}</span></div>
              )}
              {f.oi && (
                <div><span>Nifty options ({f.oi.expiry?.slice(5)})</span><b className="num">PCR {f.oi.pcr ?? "–"}</b>
                  <span>Put wall {f.oi.put_wall ?? "–"} · call wall {f.oi.call_wall ?? "–"} · max pain {f.oi.max_pain ?? "–"}</span></div>
              )}
            </div>
            {(t.watch?.length > 0 || f.events?.length > 0) && (
              <p className="small"><b>Watch:</b> {(t.watch?.length ? t.watch : f.events.map((e: any) => `${e.kind} ${e.symbol !== "*" ? e.symbol : ""} ${e.date}`)).join(" · ")}</p>
            )}
          </div>

          {f.news?.length > 0 && (
            <details className="small">
              <summary>Today&apos;s news used ({f.news.length})</summary>
              <ul>{f.news.map((x: any, i: number) => <li key={i}><span className={x.direction === "bullish" ? "up" : x.direction === "bearish" ? "down" : ""}>{x.direction}</span> · {x.impact} · {x.title}</li>)}</ul>
            </details>
          )}
          <p className="small muted">
            Odds and ranges come from past price moves, not predictions. Not advice.
            {pref?.linked ? (
              <label className="check inline" style={{ marginLeft: 10 }}>
                <input type="checkbox" checked={pref.telegram} onChange={(e) => run("pref", async () => setPref({ ...pref, ...(await api<any>("/news/wrap/prefs", { method: "PUT", body: JSON.stringify({ telegram: e.target.checked }) })) }))} />
                {" "}Send me the wrap on Telegram every day
              </label>
            ) : " Link Telegram in My settings to get it there every day."}
          </p>
        </>
      )}
    </section>
  );
}
