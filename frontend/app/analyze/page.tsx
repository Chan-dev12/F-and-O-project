"use client";

import { useEffect, useRef, useState } from "react";
import { api, post } from "@/lib/api";
import ChanceBadge from "@/components/ChanceBadge";
import { analyze, clearAll, current, getStore, remove, select, subscribe, type Entry } from "@/lib/analyzeStore";
import { pctRaw, price, rupees, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";
import PriceChart from "@/components/PriceChart";

type A = any;
const signed = (x: number) => `${x > 0 ? "+" : x < 0 ? "−" : ""}${rupees(Math.abs(x))}`;
const hrs = (h: number) => (h >= 1 ? `${Math.round(h * 10) / 10}h` : `${Math.round(h * 60)} min`);

const STALE_MS = 5 * 60 * 1000;  // older saved results get a "prices may have moved" note
const EXAMPLES = ["NIFTY 24500 CE", "BANKNIFTY PE", "RELIANCE 1400 CE 30 DEC", "HDFCBANK CALL"];

export default function AnalyzeCall() {
  const { health } = useDesk();
  const [q, setQ] = useState("");
  const [sugs, setSugs] = useState<any[]>([]);
  const [sugOpen, setSugOpen] = useState(false);
  const [sugIdx, setSugIdx] = useState(-1);
  const inputRef = useRef<HTMLInputElement>(null);
  const [autoRun, setAutoRun] = useState<string | null>(null);
  useEffect(() => { if (autoRun && health) { run(undefined, autoRun); setAutoRun(null); } }, [autoRun, health]); // eslint-disable-line react-hooks/exhaustive-deps
  const [expiry, setExpiry] = useState("");
  const [expiries, setExpiries] = useState<string[]>([]);
  const [capital, setCapital] = useState<number | "">("");
  const [inputErr, setInputErr] = useState("");
  const fromLink = useRef<string | null>(null);

  // Results live in a store outside this page, so they survive switching tabs (and a reload).
  const uid = health ? health.user?.id || "anon" : null;
  const [, rerender] = useState(0);
  useEffect(() => subscribe(() => rerender((n) => n + 1)), []);
  const store = uid ? getStore(uid) : null;
  const entry = uid ? current(uid) : null;
  const a: A | null = entry?.analysis ?? null;
  const busy = !!store?.pending;
  const err = inputErr || store?.error || "";
  const [freshId, setFreshId] = useState<string | null>(null);  // the result you just ran on this visit

  useEffect(() => {
    try {
      const f = JSON.parse(localStorage.getItem("desk.form") || "null");
      if (f?.capital) setCapital(Number(f.capital));
      fromLink.current = new URLSearchParams(window.location.search).get("q");
      const last = localStorage.getItem("desk.analyze.q");
      if (fromLink.current) { setQ(fromLink.current); setAutoRun(fromLink.current); } else if (last) setQ(last);
    } catch {}
  }, []);

  // Coming back to the tab: put the form back the way it was for the result on screen.
  useEffect(() => {
    if (!uid || fromLink.current) return;
    const s = getStore(uid);
    const e = current(uid);
    if (s.pending) { setQ(s.pending.q); setExpiry(s.pending.expiry); }
    else if (e) { setQ(e.q); setExpiry(e.expiry); if (e.capital) setCapital(e.capital); }
  }, [uid]);

  function open(e: Entry) {
    if (!uid) return;
    select(uid, e.id);
    setQ(e.q); setExpiry(e.expiry);
    if (e.capital) setCapital(e.capital);
    setFreshId(null);
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  const sym = q.trim().split(/\s+/)[0]?.toUpperCase() || "";
  useEffect(() => {
    if (!health || sym.length < 2) return;
    const t = setTimeout(() => {
      api<{ expiries: string[] }>(`/analyze/expiries?symbol=${encodeURIComponent(sym)}`)
        .then((d) => { setExpiries(d.expiries || []); if (expiry && !d.expiries?.includes(expiry)) setExpiry(""); })
        .catch(() => setExpiries([]));
    }, 400);
    return () => clearTimeout(t);
  }, [sym, health]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!health) return;
    const t = setTimeout(() => {
      api<{ items: any[] }>(`/analyze/suggest?q=${encodeURIComponent(q)}`)
        .then((d) => { setSugs(d.items || []); setSugIdx(-1); })
        .catch(() => setSugs([]));
    }, 250);
    return () => clearTimeout(t);
  }, [q, health]);

  function pick(item: any) {
    setQ(item.value);
    if (item.expiry) setExpiry(item.expiry);
    setSugOpen(item.value.endsWith(" "));  // picked a symbol: keep suggesting strikes
    inputRef.current?.focus();
  }

  function onKey(e: React.KeyboardEvent<HTMLInputElement>) {
    if (!sugOpen || !sugs.length) return;
    if (e.key === "ArrowDown") { e.preventDefault(); setSugIdx((i) => Math.min(i + 1, sugs.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setSugIdx((i) => Math.max(i - 1, -1)); }
    else if (e.key === "Enter" && sugIdx >= 0) { e.preventDefault(); pick(sugs[sugIdx]); }
    else if (e.key === "Escape") setSugOpen(false);
  }

  async function run(e?: React.FormEvent, text?: string, exp?: string) {
    e?.preventDefault();
    const query = (text ?? q).trim();
    if (!query) return setInputErr("Type an option, for example NIFTY 24500 CE.");
    if (!uid || busy) return;
    setInputErr("");
    fromLink.current = null;
    try { localStorage.setItem("desk.analyze.q", query); } catch {}
    setSugOpen(false);
    const ex = exp ?? expiry;
    if (text !== undefined) { setQ(query); setExpiry(ex); }
    await analyze(uid, query, ex, capital);
    setFreshId(current(uid)?.id ?? null);
  }

  return (
    <>
      <div className="head">
        <div>
          <h1>Analyze a call</h1>
          <p className="lede">Search any option. You get the order to place (entry, stop, targets, exit time), the odds over the next few hours,
            the chart patterns, what the strategies say, open interest, news and upcoming events, all in one place.</p>
        </div>
      </div>

      <form className="panel analyze-form" onSubmit={run}>
        <div className="field">
          <label htmlFor="aq">Option</label>
          <div className="suggest-wrap">
            <input id="aq" ref={inputRef} className="input big" placeholder="NIFTY 24500 CE" value={q} autoComplete="off"
              role="combobox" aria-expanded={sugOpen && sugs.length > 0} aria-controls="aq-list" aria-autocomplete="list"
              onChange={(e) => { setQ(e.target.value); setSugOpen(true); }} onFocus={() => setSugOpen(true)}
              onBlur={() => setTimeout(() => setSugOpen(false), 150)} onKeyDown={onKey} />
            {sugOpen && sugs.length > 0 && (
              <ul className="suggest" id="aq-list" role="listbox">
                {sugs.map((it, i) => (
                  <li key={it.label} role="option" aria-selected={i === sugIdx} className={i === sugIdx ? "on" : ""}
                    onMouseDown={(e) => { e.preventDefault(); pick(it); }}>
                    <span className="num">{it.label}</span>{it.tag && <span className="tag">{it.tag}</span>}
                  </li>
                ))}
              </ul>
            )}
          </div>
          <span className="small">Start typing a symbol and pick from the list; then a strike. Leave out the strike for at-the-money. The plan runs until 3:15 pm today (3 hours when the market is closed).</span>
        </div>
        <div className="analyze-row">
          <div className="field">
            <label htmlFor="ae">Expiry</label>
            <select id="ae" className="input" value={expiry} onChange={(e) => setExpiry(e.target.value)}>
              <option value="">{expiries.length ? `Nearest (${expiries.length} expiries)` : "Nearest (or as typed)"}</option>
              {expiries.map((x, i) => {
                const d = new Date(x + "T00:00:00");
                const next = expiries[i + 1] ? new Date(expiries[i + 1] + "T00:00:00") : null;
                const monthly = !next || next.getMonth() !== d.getMonth();
                return <option key={x} value={x}>{d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short", year: "2-digit" })}{monthly ? " · monthly" : ""}</option>;
              })}
            </select>
          </div>
          <div className="field">
            <label htmlFor="ac">Capital (optional)</label>
            <input id="ac" className="input" inputMode="numeric" value={capital} onChange={(e) => setCapital(e.target.value ? Number(e.target.value.replace(/\D/g, "")) : "")} />
          </div>
          <button className="btn primary" disabled={busy} style={{ alignSelf: "end", marginBottom: 14 }}>{busy ? "Analyzing…" : "Analyze"}</button>
        </div>
        <div className="small">Try: {EXAMPLES.map((x) => <button key={x} type="button" className="btn ghost small" onClick={() => run(undefined, x, "")}>{x}</button>)}</div>
        {err && <p className="down" role="alert">{err}</p>}
        {busy && <p className="small">Reading the chart, the option chain and the news (usually a few seconds; the very first search after the server wakes up can take up to a minute).</p>}
      </form>

      {a && entry && entry.id !== freshId && Date.now() - Date.parse(entry.at) > STALE_MS && (
        <div className="panel warn-strip saved-strip">
          <span>Saved analysis from {when(entry.at)}. Prices may have moved since.</span>
          <button type="button" className="btn small" disabled={busy} onClick={() => run(undefined, entry.q, entry.expiry)}>Re-run with live prices</button>
        </div>
      )}
      {a && entry && <Result key={entry.id} a={a} />}

      {uid && store && store.history.length > 0 && (
        <section className="panel recent-analyses">
          <div className="panel-title">
            <h2>Recent</h2>
            <button type="button" className="btn ghost small" onClick={() => clearAll(uid)}>Clear all</button>
          </div>
          <ul className="plain">
            {store.history.map((e) => {
              const v = e.analysis?.verdict;
              const tone = v === "Favourable" ? "working" : v === "Against" ? "not-working" : "weak";
              return (
                <li key={e.id} className={e.id === store.currentId ? "on" : ""}>
                  <button type="button" className="btn ghost small recent-open" onClick={() => open(e)} aria-current={e.id === store.currentId ? "true" : undefined}>
                    <b className="num">{e.analysis?.contract?.trading_symbol || e.q}</b>
                    {v && <span className={`chip ${tone}`}>{v}</span>}
                    <span className="small muted">{when(e.at)}</span>
                  </button>
                  <button type="button" className="btn ghost small" aria-label={`Remove ${e.q}`} onClick={() => remove(uid, e.id)}>×</button>
                </li>
              );
            })}
          </ul>
          <p className="small">Kept in this browser so you can switch tabs and come back. Re-run before trading: prices move.</p>
        </section>
      )}
    </>
  );
}

function Result({ a }: { a: A }) {
  const b = a.basics, p = a.plan, c = a.chart, ch = a.intraday;
  const cls = a.verdict === "Favourable" ? "take" : a.verdict === "Against" ? "skip" : "wait";
  const pctOf = (x?: number | null) => (x == null ? "–" : `${Math.round(x * 100)}%`);
  return (
    <>
      {!a.market_open && <div className="panel warn-strip">Market is closed now (NSE trades 9:15 am – 3:30 pm, Mon–Fri). Prices below are from the last session; re-run after 9:15 before you trade.</div>}

      <section className={`panel call-card verdict-${cls}`}>
        <div className="panel-title">
          <div>
            <h2>{a.contract.trading_symbol}</h2>
            <span className={`chip ${cls === "take" ? "working" : cls === "wait" ? "weak" : "bad"}`}>{a.verdict} · score {a.score > 0 ? "+" : ""}{a.score}</span>
          </div>
          <ChanceBadge p={p.prob_target1} stop={p.prob_stop} label={`hits target 1 in ${p.hours}h`} size="lg" />
        </div>
        <ul className="calls">
          <li className={`call ${cls === "take" ? "take" : cls === "skip" ? "skip" : "wait"}`}>
            <span className="tag">{a.verdict === "Against" ? "AVOID" : "BUY"}</span>
            <div>
              <b>BUY 1 lot ({b.lot_size} qty) {a.contract.trading_symbol} at ₹{price(p.entry_low)} – ₹{price(p.entry_high)} (LIMIT)</b>
              <div className="small num">Stop ₹{price(p.stop)} · Target 1 ₹{price(p.target1)} · Target 2 ₹{price(p.target2)}
                {p.exit_by ? ` · Exit by ${p.exit_by}` : ` · Exit within ${hrs(p.hours)}`}</div>
              <div className="small">{p.entry_note}</div>
            </div>
          </li>
        </ul>
        <PaperTrade a={a} />
        <p className="analyst">{a.summary}{a.summary_by === "gemini" ? <span className="small"> (written by Gemini from the numbers below)</span> : null}
          {a.brief_loading && <span className="small muted"> · Gemini is writing a short brief…</span>}</p>
        <div className="figs">
          <div><span>Premium now</span><b className="num">₹{price(b.premium)}</b></div>
          <div><span>Cost per lot</span><b className="num">{rupees(b.cost_per_lot)}</b></div>
          <div><span>Risk per lot</span><b className="num down">{rupees(p.risk_per_lot)}</b></div>
          <div><span>Reward at T1</span><b className="num up">{rupees(p.reward_per_lot)}</b></div>
          <div><span>Reward : risk</span><b className="num">{p.reward_risk ?? "–"}</b></div>
          <div><span>Odds spot hits T1 in {hrs(p.hours)}</span><b className="num">{pctOf(p.prob_target1)}</b></div>
          <div><span>Odds spot hits stop</span><b className="num">{pctOf(p.prob_stop)}</b></div>
          <div><span>Decay if flat {hrs(p.hours)}</span><b className="num">{rupees(p.decay_if_flat_per_lot)}</b></div>
        </div>
        <p className="small">Spot levels: stop {price(p.spot_stop)} · now {price(b.spot)} · T1 {price(p.spot_target1)} · T2 {price(p.spot_target2)}.
          Typical move in {hrs(p.hours)}: ±{price(p.expected_move_pts)} pts ({pctRaw(p.expected_move_pct, 2)}).
          {b.lots_you_can_buy != null ? ` Your capital buys up to ${b.lots_you_can_buy} lot(s).` : ""}</p>
      </section>

      <NewsImpact a={a} />

      <Charts a={a} />

      {a.warnings?.length > 0 && (
        <section className="panel">
          <h2>Heads up</h2>
          <ul className="plain">{a.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul>
        </section>
      )}

      <div className="grid-2">
        <section className="panel">
          <h2>Why: for and against</h2>
          {a.reasons.length === 0 && <p className="small">No strong signals either way.</p>}
          <ul className="reasons">
            {a.reasons.map((r: any, i: number) => (
              <li key={i}><b className={`num ${r.points > 0 ? "up" : "down"}`}>{r.points > 0 ? "+" : ""}{r.points}</b> {r.text}</li>
            ))}
          </ul>
        </section>

        <section className="panel">
          <h2>Contract basics</h2>
          <dl className="kv">
            <dt>Underlying</dt><dd className="num">{a.contract.symbol} {price(b.spot)}</dd>
            <dt>Strike / type</dt><dd className="num">{b.strike} {a.contract.kind} · {b.moneyness} ({pctRaw(b.moneyness_pct)})</dd>
            <dt>Expiry</dt><dd>{b.expiry} · {b.days_to_expiry} days</dd>
            <dt>Bid / Ask / LTP</dt><dd className="num">{price(b.bid)} / {price(b.ask)} / {price(b.ltp)}{b.spread_pct != null ? ` · spread ${pctRaw(b.spread_pct)}` : ""}</dd>
            <dt>Intrinsic / time value</dt><dd className="num">{price(b.intrinsic)} / {price(b.time_value)}</dd>
            <dt>Breakeven at expiry</dt><dd className="num">{price(b.breakeven_at_expiry)} ({pctRaw(b.breakeven_move_pct)} move)</dd>
            <dt>IV vs realised</dt><dd className="num">{pctRaw(b.iv)} vs {pctRaw(b.hv20)} (ratio {b.iv_hv_ratio ?? "–"})</dd>
            <dt>Delta / Gamma / Theta / Vega</dt><dd className="num">{b.delta ?? "–"} / {b.gamma ?? "–"} / {b.theta ?? "–"} / {b.vega ?? "–"}</dd>
            <dt>Open interest</dt><dd className="num">{b.oi_lots?.toLocaleString("en-IN")} lots · volume {b.volume_lots?.toLocaleString("en-IN")} lots</dd>
          </dl>
        </section>

        <section className="panel">
          <h2>Chart and patterns</h2>
          <dl className="kv">
            <dt>Daily trend</dt><dd>{c.trend.label}, {pctRaw(c.trend.ret20_pct)} in 20 days</dd>
            <dt>Intraday</dt><dd>{ch.trend === "unknown" ? ch.note : `${ch.trend}, last ${price(ch.last)} vs VWAP ${price(ch.vwap)}, ${pctRaw(ch.change_1h_pct)} in the last hour`}</dd>
            {ch.day_high != null && <><dt>Day range / prev day</dt><dd className="num">{price(ch.day_low)}–{price(ch.day_high)} · {price(ch.prev_low)}–{price(ch.prev_high)}</dd></>}
            <dt>Patterns now</dt><dd>{c.patterns.label}</dd>
            {c.patterns.lookalike_dates && <><dt>Look-alike dates</dt><dd className="small">{c.patterns.lookalike_dates.join(", ")}</dd></>}
            <dt>Similar past days</dt><dd>{c.similar_days.k ? `${Math.round(c.similar_days.pct_up)}% rose next day (avg ${pctRaw(c.similar_days.mean_fwd_ret_pct)})` : "not enough history"}</dd>
          </dl>
          <h3>Strategies on this stock</h3>
          <ul className="plain small">
            {c.fired_for.map((s: any) => <li key={s.test_id} className="up">Fired today for this trade: {s.name} ({s.verdict}, {s.n} past trades)</li>)}
            {c.fired_against.map((s: any) => <li key={s.test_id} className="down">Fired today against: {s.name} ({s.verdict})</li>)}
            {c.working_for.map((s: any) => <li key={s.test_id}>Works historically in this direction: {s.name} (grade {s.grade}, last signal {s.last_signal_date || "–"})</li>)}
            {!c.fired_for.length && !c.fired_against.length && !c.working_for.length && <li>No strategy has a good record in this direction here.</li>}
          </ul>
        </section>

        <section className="panel">
          <h2>Open interest</h2>
          <dl className="kv">
            <dt>PCR</dt><dd className="num">{a.oi.pcr ?? "–"} ({a.oi.bias})</dd>
            <dt>Max pain</dt><dd className="num">{a.oi.max_pain ?? "–"}</dd>
            <dt>Call wall (resistance)</dt><dd className="num">{a.oi.call_wall ?? "–"}</dd>
            <dt>Put wall (support)</dt><dd className="num">{a.oi.put_wall ?? "–"}</dd>
          </dl>
          {a.oi.reasons?.length > 0 && <ul className="plain small">{a.oi.reasons.map((r: string, i: number) => <li key={i}>{r}</li>)}</ul>}
        </section>

      </div>
      <p className="small" style={{ marginTop: 12 }}>Odds come from this stock&apos;s own volatility and history; they are estimates, not promises. Not financial advice. Analyzed {when(a.as_of)}.</p>
    </>
  );
}

function Charts({ a }: { a: A }) {
  const [tab, setTab] = useState<"under" | "option">("under");
  const p = a.plan, ct = a.contract;
  const under = [
    { price: p.spot_target2, label: "T2", tone: "up" as const },
    { price: p.spot_target1, label: "T1", tone: "up" as const },
    { price: p.spot_stop, label: "Stop", tone: "down" as const },
    ...(a.chart.patterns?.neckline ? [{ price: a.chart.patterns.neckline, label: "Neckline", tone: "info" as const }] : []),
    ...(a.oi.call_wall ? [{ price: a.oi.call_wall, label: "Call wall", tone: "info" as const }] : []),
    ...(a.oi.put_wall ? [{ price: a.oi.put_wall, label: "Put wall", tone: "info" as const }] : []),
  ];
  const opt = [
    { price: p.target2, label: "T2", tone: "up" as const },
    { price: p.target1, label: "T1", tone: "up" as const },
    { price: p.entry, label: "Entry", tone: "info" as const },
    { price: p.stop, label: "Stop", tone: "down" as const },
  ];
  return (
    <section className="panel">
      <div className="chart-tabs" role="tablist">
        <button role="tab" aria-selected={tab === "under"} className={`btn small ${tab === "under" ? "primary" : "ghost"}`} onClick={() => setTab("under")}>{ct.symbol} chart</button>
        <button role="tab" aria-selected={tab === "option"} className={`btn small ${tab === "option" ? "primary" : "ghost"}`} onClick={() => setTab("option")}>{ct.trading_symbol} chart</button>
      </div>
      {tab === "under"
        ? <PriceChart key="u" instrumentKey={ct.underlying_key} title={ct.symbol} levels={under} />
        : <PriceChart key="o" instrumentKey={ct.instrument_key} title={ct.trading_symbol} option levels={opt} />}
      <p className="small">Dashed lines: your stop and targets{tab === "under" ? ", the chart-pattern neckline and the biggest option walls" : " for the option premium"}.</p>
    </section>
  );
}

function NewsImpact({ a }: { a: A }) {
  const ni = a.news_impact;
  if (!ni) return null;
  const pc = (x?: number | null) => (x == null ? "–" : `${Math.round(x * 100)}%`);
  const pr = ni.prob;
  const tone = ni.verdict.startsWith("Likely to go higher") ? "working" : ni.verdict.startsWith("Likely to go lower") ? "bad" : "weak";
  const shift = pr.higher_with_news != null && pr.higher_without_news != null ? Math.round((pr.higher_with_news - pr.higher_without_news) * 100) : 0;
  const ago = (h: number | null) => (h == null ? "" : h < 1 ? `${Math.round(h * 60)} min ago` : h < 48 ? `${Math.round(h)}h ago` : `${Math.round(h / 24)}d ago`);
  return (
    <section className="panel">
      <div className="panel-title">
        <h2>News impact on this call</h2>
        <span className={`chip ${tone}`}>{ni.verdict}</span>
      </div>
      <p style={{ marginTop: 4 }}>{ni.why}</p>
      <div className="figs news-figs">
        <div><span>Premium higher at exit</span><b className="num">{pc(pr.higher_with_news)}</b>
          <small className="small">{shift === 0 ? "news adds no edge" : `news ${shift > 0 ? "adds" : "takes away"} ${Math.abs(shift)}% (${pc(pr.higher_without_news)} without news)`}</small></div>
        <div><span>Premium up 20%+</span><b className="num">{pc(pr.up_20pct)}</b></div>
        <div><span>Hits target 1</span><b className="num">{pc(pr.reach_target1)}</b></div>
        <div><span>News tilt</span><b className={ni.tilt_label === "bullish" ? "up" : ni.tilt_label === "bearish" ? "down" : ""}>{ni.tilt_label}</b>
          <small className="small num">{ni.drift_pts ? `expected nudge ${ni.drift_pts > 0 ? "+" : ""}${ni.drift_pts} pts` : "no nudge"}</small></div>
        <div><span>Break-even move</span><b className="num">{ni.prob.breakeven_move_pct != null ? pctRaw(ni.prob.breakeven_move_pct, 2) : "–"}</b>
          <small className="small">spot move needed to beat time decay</small></div>
      </div>
      <p className="small">How strong news is here: {ni.alpha_basis}.</p>

      <h3>Past news (last 48 hours)</h3>
      {ni.items.length === 0 ? <p className="small">No medium or high impact headlines found for this symbol or the market.</p> : (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>When</th><th>Headline</th><th>About</th><th>Impact</th><th>Direction</th><th className="num">Effect on 1 lot</th></tr></thead>
            <tbody>
              {ni.items.map((n: any, i: number) => (
                <tr key={i}>
                  <td className="small">{ago(n.age_hours)}</td>
                  <td><a href={n.link} target="_blank" rel="noreferrer">{n.title}</a><div className="small">{n.source}{n.why ? ` · ${n.why}` : ""}</div></td>
                  <td className="small">{n.about}</td>
                  <td>{n.impact}</td>
                  <td className={n.direction === "bullish" ? "up" : n.direction === "bearish" ? "down" : ""}>{n.direction}</td>
                  <td className={`num ${n.effect === "helps" ? "up" : n.effect === "hurts" ? "down" : ""}`}>
                    {n.premium_per_lot ? signed(n.premium_per_lot) : "–"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h3>Upcoming events (next 2 weeks)</h3>
      {ni.upcoming.length === 0 ? <p className="small">Nothing on the calendar for this symbol or the market. Add one on the News &amp; events page.</p> : (
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>Date</th><th>Event</th><th className="num">Typical move</th><th className="num">If it goes your way</th><th className="num">If it goes against</th></tr></thead>
            <tbody>
              {ni.upcoming.map((e: any, i: number) => (
                <tr key={i}>
                  <td>{e.date}{e.in_window ? <span className="chip weak" style={{ marginLeft: 6 }}>in your window</span> : e.days_away > 0 ? <div className="small">in {e.days_away} day{e.days_away > 1 ? "s" : ""}</div> : null}</td>
                  <td>{e.name}{e.note ? <div className="small">{e.note}</div> : null}{e.note_iv ? <div className="small">{e.note_iv}</div> : null}</td>
                  <td className="num">±{pctRaw(e.typical_move_pct, 2)}<div className="small">±{price(e.typical_move_pts)} pts · {e.basis}</div></td>
                  <td className="num up">{e.premium_if_up_per_lot != null ? signed(e.premium_if_up_per_lot) : "–"}</td>
                  <td className="num down">{e.premium_if_down_per_lot != null ? signed(e.premium_if_down_per_lot) : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="small">Probabilities reprice this option at the end of your window (time decay included) across the range of moves the
        price usually makes, nudged by the news. They are estimates from data, not promises.</p>
    </section>
  );
}

function PaperTrade({ a }: { a: A }) {
  const p = a.plan, b = a.basics, ct = a.contract;
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ lots: 1, entry: p.entry, stop: p.stop, target: p.target1 });
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string>("");
  const [err, setErr] = useState("");
  const risk = (f.entry - f.stop) * b.lot_size * f.lots;
  const reward = (f.target - f.entry) * b.lot_size * f.lots;
  const ok = f.lots >= 1 && f.entry > 0 && f.stop > 0 && f.stop < f.entry && f.target > f.entry;
  const exitAt = p.exit_at ? new Date(p.exit_at) : null;

  async function save() {
    setBusy(true); setErr("");
    try {
      const t = await post<any>("/trades", {
        underlying: ct.symbol, instrument_key: ct.instrument_key, contract: ct.trading_symbol,
        strategy: ct.kind === "CE" ? "BUY_CE" : "BUY_PE", mode: "paper", entry_price: Number(f.entry), lots: Number(f.lots),
        lot_size: b.lot_size, stop: Number(f.stop), target: Number(f.target), exit_at: p.exit_at,
        notes: `From Analyze a call: ${a.verdict} (score ${a.score}); news ${a.news_impact?.tilt_label ?? "n/a"}.`,
      });
      setDone(t.id); setOpen(false);
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }

  if (done) return <p className="small up" style={{ marginTop: 8 }}>Paper trade saved. It is tracked live and closes itself at the stop, target or exit time. <a href="/journal">Open Journal</a></p>;
  if (!open) return (
    <div style={{ marginTop: 8 }}>
      <button className="btn" type="button" onClick={() => setOpen(true)}>Log paper trade</button>
      <span className="small" style={{ marginLeft: 8 }}>Practise this call with paper money, no real order.</span>
    </div>
  );
  return (
    <div className="panel" style={{ marginTop: 10 }}>
      <b>Paper trade: BUY {ct.trading_symbol}</b>
      <div className="analyze-row" style={{ gridTemplateColumns: "repeat(4, minmax(0, 1fr))", marginTop: 8 }}>
        <div className="field"><label htmlFor="pl">Lots ({b.lot_size} qty each)</label>
          <input id="pl" className="input" type="number" min={1} value={f.lots} onChange={(e) => setF({ ...f, lots: Math.max(1, Number(e.target.value) || 1) })} /></div>
        <div className="field"><label htmlFor="pe">Entry ₹</label>
          <input id="pe" className="input" type="number" step="0.05" value={f.entry} onChange={(e) => setF({ ...f, entry: Number(e.target.value) })} /></div>
        <div className="field"><label htmlFor="ps">Stop ₹</label>
          <input id="ps" className="input" type="number" step="0.05" value={f.stop} onChange={(e) => setF({ ...f, stop: Number(e.target.value) })} /></div>
        <div className="field"><label htmlFor="pt">Target ₹</label>
          <input id="pt" className="input" type="number" step="0.05" value={f.target} onChange={(e) => setF({ ...f, target: Number(e.target.value) })} />
          <span className="small"><button type="button" className="btn ghost small" onClick={() => setF({ ...f, target: p.target1 })}>T1</button>
            <button type="button" className="btn ghost small" onClick={() => setF({ ...f, target: p.target2 })}>T2</button></span></div>
      </div>
      <p className="small num">
        Cost {rupees(f.entry * b.lot_size * f.lots)} · risk {rupees(risk)} · reward {rupees(reward)}
        {exitAt ? ` · exits by ${exitAt.toLocaleString("en-IN", { weekday: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" })}` : ""}
        {!a.market_open ? " · market closed: the entry is last session's price" : ""}
      </p>
      {!ok && <p className="down small">Stop must be below entry and target above entry.</p>}
      {err && <p className="down small">{err}</p>}
      <div style={{ display: "flex", gap: 8 }}>
        <button className="btn primary" type="button" disabled={!ok || busy} onClick={save}>{busy ? "Saving…" : "Save paper trade"}</button>
        <button className="btn ghost" type="button" onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </div>
  );
}
