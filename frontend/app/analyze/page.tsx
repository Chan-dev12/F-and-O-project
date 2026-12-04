"use client";

import { useEffect, useRef, useState } from "react";
import { api, post } from "@/lib/api";
import { pctRaw, price, rupees, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";
import PriceChart from "@/components/PriceChart";

type A = any;
const hrs = (h: number) => (h >= 1 ? `${Math.round(h * 10) / 10}h` : `${Math.round(h * 60)} min`);

const EXAMPLES = ["NIFTY 24500 CE", "BANKNIFTY PE", "RELIANCE 1400 CE 30 DEC", "HDFCBANK CALL"];

export default function AnalyzeCall() {
  const { health } = useDesk();
  const [q, setQ] = useState("");
  const [sugs, setSugs] = useState<any[]>([]);
  const [sugOpen, setSugOpen] = useState(false);
  const [sugIdx, setSugIdx] = useState(-1);
  const inputRef = useRef<HTMLInputElement>(null);
  const [expiry, setExpiry] = useState("");
  const [expiries, setExpiries] = useState<string[]>([]);
  const [capital, setCapital] = useState<number | "">("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [a, setA] = useState<A | null>(null);

  useEffect(() => {
    try {
      const f = JSON.parse(localStorage.getItem("desk.form") || "null");
      if (f?.capital) setCapital(Number(f.capital));
      const last = localStorage.getItem("desk.analyze.q");
      if (last) setQ(last);
    } catch {}
  }, []);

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

  async function run(e?: React.FormEvent, text?: string) {
    e?.preventDefault();
    const query = (text ?? q).trim();
    if (!query) return setErr("Type an option, for example NIFTY 24500 CE.");
    setBusy(true); setErr(""); setA(null);
    try { localStorage.setItem("desk.analyze.q", query); } catch {}
    try {
      setSugOpen(false);
      const res = await post<A>("/analyze/call", { q: query, expiry: expiry || undefined, capital: capital || undefined });
      setA(res);
    } catch (e2: any) { setErr(e2.message); }
    setBusy(false);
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
        <div className="small">Try: {EXAMPLES.map((x) => <button key={x} type="button" className="btn ghost small" onClick={() => { setQ(x); setExpiry(""); run(undefined, x); }}>{x}</button>)}</div>
        {err && <p className="down" role="alert">{err}</p>}
        {busy && <p className="small">Reading the chart, the option chain and the news. This takes 5-20 seconds.</p>}
      </form>

      {a && <Result a={a} />}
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
          <h2>{a.contract.trading_symbol}</h2>
          <span className={`chip ${cls === "take" ? "working" : cls === "wait" ? "weak" : "bad"}`}>{a.verdict} · score {a.score > 0 ? "+" : ""}{a.score}</span>
        </div>
        <ul className="calls">
          <li className={`call ${cls === "take" ? "take" : "wait"}`}>
            <span className="tag">{a.verdict === "Against" ? "AVOID" : "BUY"}</span>
            <div>
              <b>BUY 1 lot ({b.lot_size} qty) {a.contract.trading_symbol} at ₹{price(p.entry_low)} – ₹{price(p.entry_high)} (LIMIT)</b>
              <div className="small num">Stop ₹{price(p.stop)} · Target 1 ₹{price(p.target1)} · Target 2 ₹{price(p.target2)}
                {p.exit_by ? ` · Exit by ${p.exit_by}` : ` · Exit within ${hrs(p.hours)}`}</div>
              <div className="small">{p.entry_note}</div>
            </div>
          </li>
        </ul>
        <p className="analyst">{a.summary}{a.summary_by === "gemini" ? <span className="small"> (written by Gemini from the numbers below)</span> : null}</p>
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

        <section className="panel">
          <h2>News (last 48 hours)</h2>
          {a.news.length === 0 && <p className="small">No important headlines found. Use “Refresh news” on the News & events page if it has been a while.</p>}
          <ul className="plain">
            {a.news.map((n: any) => (
              <li key={n.id}>
                <a href={n.link} target="_blank" rel="noreferrer">{n.title}</a>
                <div className="small">{n.source} · {when(n.published_at)} · {n.impact} impact · {n.direction}</div>
              </li>
            ))}
          </ul>
        </section>

        <section className="panel">
          <h2>Upcoming events</h2>
          {a.events.length === 0 ? <p className="small">Nothing on the calendar for the next 3 trading days.</p> : (
            <ul className="plain">{a.events.map((e: any, i: number) => <li key={i}><b>{e.date}</b> {e.kind} {e.note ? `– ${e.note}` : ""}</li>)}</ul>
          )}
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
