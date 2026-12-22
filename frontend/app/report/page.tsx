"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { pct, rMult, rupees, setupLabel } from "@/lib/format";
import { Calibration, EquityLine, RBars } from "@/components/Charts";
import Info from "@/components/Info";
import { useDesk } from "@/components/Shell";

const HELP = {
  win: { name: "Win rate", what: "Share of closed trades (paper and real) opened in this period that made money after charges." },
  avg: { name: "Average R", what: "Average profit per unit of risk. +1R means you made what you risked; −1R means the stop was hit." },
  lift: { name: "Judge lift", what: "Average R of the Judge's TAKE calls minus the average R of every proposal, using scored outcomes.", use: "Positive means the Judge picks better trades than taking everything the Decision Maker proposes." },
  betrayer: { name: "Betrayer accuracy", what: "When the Betrayer raised a fatal objection, how often the trade would have lost.", use: "High accuracy means its warnings are worth listening to." },
};

const ALL = "all";
const weekName = (w: string) => new Date(w).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

export default function Report() {
  const { health } = useDesk();
  const [weeks, setWeeks] = useState<string[]>([]);
  const [week, setWeek] = useState("");
  const [rep, setRep] = useState<any>(null);
  const [err, setErr] = useState("");

  useEffect(() => { if (health) api<string[]>("/reports/weeks").then((w) => { setWeeks(w); setWeek(w[0] || ""); }).catch((e) => setErr(e.message)); }, [health]);
  useEffect(() => {
    if (!week) return;
    setRep(null);
    setErr("");
    api(week === ALL ? "/reports/weekly?overall=true" : `/reports/weekly?week_start=${week}`).then(setRep).catch((e) => setErr(e.message));
  }, [week]);
  const overall = week === ALL;
  const span = overall ? "so far" : "this week";

  return (
    <>
      <div className="head">
        <div>
          <h1>{overall ? "Overall report" : "Weekly report"}</h1>
          <p className="lede">How your trades went, whether the Judge and the Betrayer earn their place, and which strategies are working.
            {overall && rep ? ` Everything since ${weekName(rep.week_start)}.` : ""}</p>
        </div>
        {weeks.length > 0 && (
          <select className="select" style={{ width: "auto" }} value={week} onChange={(e) => setWeek(e.target.value)} aria-label="Report period">
            <option value={ALL}>Overall (all time)</option>
            <optgroup label="By week">
              {weeks.map((w, i) => <option key={w} value={w}>{i === 0 ? "This week" : `Week of ${new Date(w).toLocaleDateString("en-IN", { day: "numeric", month: "short" })}`}</option>)}
            </optgroup>
          </select>
        )}
      </div>
      {err && <p className="error-text">{err}</p>}
      {!rep && !err && <p className="small">Building the report…</p>}
      {rep && (
        <>
          <div className="kpis">
            <div className="kpi"><div className="v num">{pct(rep.trades.win_rate)}</div><div className="l">Win rate <Info info={HELP.win} /></div>
              <div className="s">{rep.trades.wins} won, {rep.trades.losses} lost</div></div>
            <div className="kpi"><div className={`v num ${rep.trades.avg_r > 0 ? "up" : rep.trades.avg_r < 0 ? "down" : ""}`}>{rMult(rep.trades.avg_r)}</div>
              <div className="l">Average per trade <Info info={HELP.avg} /></div><div className="s">{rupees(rep.trades.pnl)} net P&L</div></div>
            <div className="kpi"><div className={`v num ${rep.judge.lift_r > 0 ? "up" : rep.judge.lift_r < 0 ? "down" : ""}`}>{rMult(rep.judge.lift_r)}</div>
              <div className="l">Judge lift <Info info={HELP.lift} /></div><div className="s">{rep.judge.n_take} taken of {rep.judge.n_all} scored</div></div>
            <div className="kpi"><div className="v num">{pct(rep.betrayer.accuracy)}</div><div className="l">Betrayer accuracy <Info info={HELP.betrayer} /></div>
              <div className="s">{rep.betrayer.fatal_right} of {rep.betrayer.fatal_raised} fatal warnings right</div></div>
          </div>

          <div className="grid-2">
            <div className="stack">
              <section className="panel">
                <div className="panel-title"><h2>{overall ? "What it all says" : "What the week says"}</h2></div>
                <ul className="insights">{rep.insights.map((s: string) => <li key={s}>{s}</li>)}</ul>
                {rep.lessons_new.length > 0 && (
                  <div className="lesson-hit" style={{ maxWidth: "none" }}>
                    <b>{overall ? "Lessons learned:" : "New lessons this week:"}</b>
                    <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>{rep.lessons_new.map((l: any) => <li key={l.text}>{l.text}</li>)}</ul>
                  </div>
                )}
              </section>
              {overall && <WeekByWeek rows={rep.by_week} open={(w: string) => setWeek(w)} known={weeks} />}
              <section className="panel">
                <div className="panel-title"><h2>Cumulative result</h2><span className="small">Closed trades, in R</span></div>
                <EquityLine points={rep.equity} />
              </section>
              <section className="panel">
                <div className="panel-title"><h2>Which strategies are working</h2><span className="small">All scored calls; number of calls in brackets</span></div>
                {rep.setups.length === 0 ? <p className="small">Strategies appear once calls are scored.</p> : (
                  <>
                    <RBars rows={rep.setups.map((s: any) => ({ label: setupLabel(s.setup_id), value: s.all_avg_r, n: s.all_proposals }))} />
                    <div className="scroll-x" style={{ marginTop: 14 }}>
                      <table className="table">
                        <thead><tr><th>Strategy</th>{overall ? <th className="r">Calls</th> : <th className="r">This week</th>}<th className="r">Win rate</th><th className="r">All time</th><th>Status</th></tr></thead>
                        <tbody>{rep.setups.map((s: any) => (
                          <tr key={s.setup_id}><td>{setupLabel(s.setup_id)}</td>
                            <td className="r num">{overall ? s.all_proposals : `${rMult(s.week_avg_r)} (${s.week_proposals})`}</td>
                            <td className="r num">{pct(s.all_win_rate)}</td><td className="r num">{rMult(s.all_avg_r)}</td><td>{s.status}</td></tr>
                        ))}</tbody>
                      </table>
                    </div>
                  </>
                )}
              </section>
            </div>
            <div className="stack">
              <section className="panel">
                <div className="panel-title"><h2>Calls {span}</h2></div>
                <div className="facts" style={{ maxWidth: "none" }}>
                  {["TAKE", "WAIT", "SKIP", "NO_SETUP"].map((k) => (
                    <div key={k}><span>{k.replace("_", " ").toLowerCase()}</span><b style={{ fontFamily: "var(--serif)", fontSize: 24, fontWeight: 500 }}>{rep.decisions[k]}</b></div>
                  ))}
                </div>
                <p className="note">{rep.judge.skip_n ? `${pct(rep.judge.skip_saved_rate)} of skipped calls would have lost.` : "No skipped calls scored yet."}
                  {rep.discipline.overrides ? ` You overrode the Judge ${rep.discipline.overrides} time(s), averaging ${rMult(rep.discipline.override_avg_r)}.` : ""}</p>
              </section>
              <section className="panel">
                <div className="panel-title"><h2>Betrayer by kind of warning</h2></div>
                {rep.betrayer.by_category.length === 0 ? <p className="small">No scored warnings yet.</p> : (
                  <table className="table"><thead><tr><th>Warning</th><th className="r">Raised</th><th className="r">Right</th></tr></thead>
                    <tbody>{rep.betrayer.by_category.map((c: any) => (
                      <tr key={c.category}><td>{c.category.replace("_", " ")}</td><td className="r num">{c.raised}</td><td className="r num">{pct(c.accuracy)}</td></tr>
                    ))}</tbody></table>
                )}
              </section>
              <section className="panel">
                <div className="panel-title"><h2>Is the Judge's confidence honest?</h2></div>
                <Calibration buckets={rep.calibration} />
              </section>
            </div>
          </div>
        </>
      )}
    </>
  );
}

/** Overall view: one row per week, newest first; click a week to open its report. */
function WeekByWeek({ rows, open, known }: { rows: any[]; open: (w: string) => void; known: string[] }) {
  if (!rows?.length) return null;
  return (
    <section className="panel">
      <div className="panel-title"><h2>Week by week</h2><span className="small">Closed trades and calls per week</span></div>
      <div className="scroll-x">
        <table className="table">
          <thead><tr><th>Week of</th><th className="r">Trades</th><th className="r">Win rate</th><th className="r">Avg R</th><th className="r">Net P&amp;L</th><th className="r">Calls (taken)</th></tr></thead>
          <tbody>{rows.map((w) => (
            <tr key={w.week_start}>
              <td>{known.includes(w.week_start)
                ? <button type="button" className="linkish" onClick={() => open(w.week_start)}>{weekName(w.week_start)}</button>
                : weekName(w.week_start)}</td>
              <td className="r num">{w.trades}</td>
              <td className="r num">{pct(w.win_rate)}</td>
              <td className={`r num ${w.avg_r > 0 ? "up" : w.avg_r < 0 ? "down" : ""}`}>{rMult(w.avg_r)}</td>
              <td className={`r num ${w.pnl > 0 ? "up" : w.pnl < 0 ? "down" : ""}`}>{rupees(w.pnl)}</td>
              <td className="r num">{w.calls} ({w.taken})</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </section>
  );
}
