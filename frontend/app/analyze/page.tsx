"use client";

import { useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { pctRaw, price, rupees, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";

type A = any;

const EXAMPLES = ["NIFTY 24500 CE", "BANKNIFTY PE", "RELIANCE 1400 CE 30 DEC", "HDFCBANK CALL"];

export default function AnalyzeCall() {
  const { health } = useDesk();
  const [q, setQ] = useState("");
  const [hours, setHours] = useState(3);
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

  async function run(e?: React.FormEvent, text?: string) {
    e?.preventDefault();
    const query = (text ?? q).trim();
    if (!query) return setErr("Type an option, for example NIFTY 24500 CE.");
    setBusy(true); setErr(""); setA(null);
    try { localStorage.setItem("desk.analyze.q", query); } catch {}
    try {
      const res = await post<A>("/analyze/call", { q: query, hours, expiry: expiry || undefined, capital: capital || undefined });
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
          <input id="aq" className="input big" placeholder="NIFTY 24500 CE" value={q} onChange={(e) => setQ(e.target.value)} autoComplete="off" />
          <span className="small">Symbol, strike (leave out for at-the-money), CE or PE, and optionally the expiry like “30 DEC”.</span>
        </div>
        <div className="analyze-row">
          <div className="field">
            <label htmlFor="ah">Hold for</label>
            <select id="ah" className="input" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              {[1, 2, 3, 4, 5, 6].map((h) => <option key={h} value={h}>{h} hour{h > 1 ? "s" : ""}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="ae">Expiry</label>
            <select id="ae" className="input" value={expiry} onChange={(e) => setExpiry(e.target.value)}>
              <option value="">Nearest (or as typed)</option>
              {expiries.map((x) => <option key={x} value={x}>{new Date(x).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "2-digit" })}</option>)}
            </select>
          </div>
          <div className="field">
            <label htmlFor="ac">Capital (optional)</label>
            <input id="ac" className="input" inputMode="numeric" value={capital} onChange={(e) => setCapital(e.target.value ? Number(e.target.value.replace(/\D/g, "")) : "")} />
          </div>
          <button className="btn primary" disabled={busy} style={{ alignSelf: "end", marginBottom: 14 }}>{busy ? "Analyzing…" : "Analyze"}</button>
        </div>
        <div className="small">Try: {EXAMPLES.map((x) => <button key={x} type="button" className="btn ghost small" onClick={() => { setQ(x); run(undefined, x); }}>{x}</button>)}</div>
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
                {p.exit_by ? ` · Exit by ${p.exit_by}` : ` · Exit within ${p.hours} hours`}</div>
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
          <div><span>Odds spot hits T1 in {p.hours}h</span><b className="num">{pctOf(p.prob_target1)}</b></div>
          <div><span>Odds spot hits stop</span><b className="num">{pctOf(p.prob_stop)}</b></div>
          <div><span>Decay if flat {p.hours}h</span><b className="num">{rupees(p.decay_if_flat_per_lot)}</b></div>
        </div>
        <p className="small">Spot levels: stop {price(p.spot_stop)} · now {price(b.spot)} · T1 {price(p.spot_target1)} · T2 {price(p.spot_target2)}.
          Typical move in {p.hours}h: ±{price(p.expected_move_pts)} pts ({pctRaw(p.expected_move_pct, 2)}).
          {b.lots_you_can_buy != null ? ` Your capital buys up to ${b.lots_you_can_buy} lot(s).` : ""}</p>
      </section>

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
