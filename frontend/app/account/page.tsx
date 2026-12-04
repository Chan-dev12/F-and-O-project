"use client";

import { useCallback, useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { compact, pnlClass, price, rupees, signedRupees, strategyLabel, when } from "@/lib/format";
import { useDesk } from "@/components/Shell";

type Account = {
  broker: string;
  live: boolean;
  orders_enabled: boolean;
  confirm_phrase: string;
  telegram: boolean;
  manager_last_tick: string | null;
  session: { open: boolean };
  errors: string[];
  funds: { available_cash: number; net: number; used_margin: number; m2m_realized: number; m2m_unrealized: number; source: string } | null;
  positions: any[];
  holdings: any[];
  open_trades: any[];
  heat: { open_risk: number; limit: number; capital: number; pct_of_capital: number | null; used_pct: number | null };
  day: { pnl: number; source: string; limit: number; locked: boolean; losing_streak: number };
  greeks: { rows: any[]; by_underlying: any[]; totals: Record<string, number> } | null;
};

export default function AccountPage() {
  const { health } = useDesk();
  const [a, setA] = useState<Account | null>(null);
  const [orders, setOrders] = useState<any>(null);
  const [err, setErr] = useState("");
  const [tab, setTab] = useState<"positions" | "holdings" | "orders">("positions");
  const [toast, setToast] = useState("");

  const load = useCallback(() => {
    api<Account>("/account").then((x) => { setA(x); setErr(""); }).catch((e) => setErr(e.message));
    api("/account/orders").then(setOrders).catch(() => {});
  }, []);
  useEffect(() => {
    if (!health) return;
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, [health, load]);

  const say = (m: string) => { setToast(m); setTimeout(() => setToast(""), 3500); };
  const testTelegram = () => post<{ ok: boolean; message: string }>("/alerts/test").then((r) => say(r.ok ? "Test message sent to Telegram." : r.message)).catch((e) => say(e.message));
  const checkNow = () => post<{ alerts: any[] }>("/manager/tick").then((r) => { say(r.alerts.length ? `${r.alerts.length} new alert(s).` : "All positions checked: nothing new."); load(); }).catch((e) => say(e.message));

  const heatPct = a?.heat.used_pct ?? 0;
  const dayPct = a ? Math.min(Math.max((-a.day.pnl / (a.day.limit || 1)) * 100, 0), 100) : 0;
  const g = a?.greeks?.totals;

  return (
    <>
      <div className="head">
        <div>
          <h1>Account</h1>
          <p className="lede">
            {a ? (a.live ? "Your Angel One account, live." : "Paper account. Connect Angel One on the backend (DATA_MODE=angelone) to see your real funds and positions.") : "Loading…"}
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <button className="btn" onClick={checkNow}>Check stops now</button>
          <button className="btn" onClick={testTelegram} disabled={!a?.telegram} title={a?.telegram ? "" : "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID on the backend"}>
            Test Telegram
          </button>
        </div>
      </div>
      {err && <div className="panel" role="alert"><p className="error-text">{err}</p></div>}
      {a?.errors?.map((e) => <p key={e} className="error-text">{e}</p>)}
      {a && (
        <>
          <div className="kpis">
            <div className="kpi">
              <div className="v num">{compact(a.funds?.available_cash)}</div>
              <div className="l">Available to trade</div>
              <div className="s">Margin used {compact(a.funds?.used_margin)}</div>
            </div>
            <div className="kpi">
              <div className={`v num ${pnlClass(a.day.pnl)}`}>{signedRupees(a.day.pnl)}</div>
              <div className="l">Today's P&amp;L</div>
              <div className="s">From {a.day.source}. Lock at −{rupees(a.day.limit)}{a.day.locked ? " · LOCKED for today" : ""}</div>
              <div className={`meter ${dayPct >= 100 ? "bad" : dayPct >= 60 ? "warn" : ""}`} aria-label="Daily loss used"><span style={{ width: `${dayPct}%` }} /></div>
            </div>
            <div className="kpi">
              <div className="v num">{rupees(a.heat.open_risk)}</div>
              <div className="l">Portfolio heat</div>
              <div className="s">Open risk to stops, {a.heat.pct_of_capital ?? 0}% of {compact(a.heat.capital)} (cap {rupees(a.heat.limit)})</div>
              <div className={`meter ${heatPct >= 100 ? "bad" : heatPct >= 70 ? "warn" : ""}`} aria-label="Heat used"><span style={{ width: `${Math.min(heatPct, 100)}%` }} /></div>
            </div>
            <div className="kpi">
              <div className={`v num ${pnlClass(g?.delta_1pct_rs)}`}>{g ? signedRupees(g.delta_1pct_rs) : "–"}</div>
              <div className="l">If the market rises 1%</div>
              <div className="s">Time decay {g ? signedRupees(g.theta_rs) : "–"}/day · vega {g ? signedRupees(g.vega_rs) : "–"} per IV point</div>
            </div>
          </div>

          <section className="panel">
            <div className="panel-title">
              <div className="seg" role="group" aria-label="View">
                {(["positions", "holdings", "orders"] as const).map((t) => (
                  <button key={t} type="button" aria-pressed={tab === t} onClick={() => setTab(t)}>
                    {t === "positions" ? "Positions" : t === "holdings" ? "Holdings" : "Orders"}
                  </button>
                ))}
              </div>
              <span className="small">
                {a.session.open ? "Market open" : "Market closed"} · trade manager checked {a.manager_last_tick ? when(a.manager_last_tick) : "–"}
              </span>
            </div>

            {tab === "positions" && (
              <>
                {a.live && a.positions.length > 0 && (
                  <div className="scroll-x" style={{ marginBottom: 18 }}>
                    <h3 style={{ marginBottom: 6 }}>Angel One positions</h3>
                    <table className="table">
                      <thead><tr><th>Instrument</th><th>Product</th><th className="r">Qty</th><th className="r">Avg</th><th className="r">LTP</th><th className="r">P&amp;L</th></tr></thead>
                      <tbody>
                        {a.positions.map((p) => (
                          <tr key={p.instrument_key + p.product}>
                            <td>{p.tradingsymbol}</td><td className="small">{p.product}</td><td className="r num">{p.net_qty}</td>
                            <td className="r num">{price(p.avg_price)}</td><td className="r num">{price(p.ltp)}</td>
                            <td className={`r num ${pnlClass(p.realized + p.unrealized)}`}>{signedRupees(p.realized + p.unrealized)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                <h3 style={{ marginBottom: 6 }}>Trades from the app</h3>
                {a.open_trades.length === 0 && <p className="empty">No open trades in your journal.</p>}
                {a.open_trades.length > 0 && (
                  <div className="scroll-x">
                    <table className="table">
                      <thead><tr><th>Trade</th><th className="r">Entry</th><th className="r">LTP</th><th className="r">Stop</th><th className="r">Target</th><th className="r">Risk</th><th className="r">P&amp;L</th></tr></thead>
                      <tbody>
                        {a.open_trades.map((t) => (
                          <tr key={t.id}>
                            <td>{t.contract}<span className="small" style={{ display: "block" }}>{strategyLabel(t.strategy)} · {t.mode} · exit by {t.time_stop_date}</span></td>
                            <td className="r num">{price(t.entry)}</td><td className="r num">{price(t.ltp)}</td>
                            <td className="r num">{price(t.stop)}</td><td className="r num">{price(t.target)}</td>
                            <td className="r num">{rupees(t.risk)}</td>
                            <td className={`r num ${pnlClass(t.pnl)}`}>{signedRupees(t.pnl)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                {a.greeks && a.greeks.by_underlying.length > 0 && (
                  <>
                    <h3 style={{ margin: "20px 0 6px" }}>Greeks by underlying</h3>
                    <div className="scroll-x">
                      <table className="table">
                        <thead><tr><th>Underlying</th><th className="r">P&amp;L if +1%</th><th className="r">Delta exposure</th><th className="r">Theta / day</th><th className="r">Vega / IV pt</th></tr></thead>
                        <tbody>
                          {a.greeks.by_underlying.map((u) => (
                            <tr key={u.underlying}>
                              <td>{u.underlying}</td>
                              <td className={`r num ${pnlClass(u.delta_1pct_rs)}`}>{signedRupees(u.delta_1pct_rs)}</td>
                              <td className="r num">{compact(u.delta_rs)}</td>
                              <td className={`r num ${pnlClass(u.theta_rs)}`}>{signedRupees(u.theta_rs)}</td>
                              <td className={`r num ${pnlClass(u.vega_rs)}`}>{signedRupees(u.vega_rs)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                )}
              </>
            )}

            {tab === "holdings" && (
              a.holdings.length === 0 ? <p className="empty">{a.live ? "No holdings in your demat." : "Holdings appear when Angel One is connected."}</p> : (
                <div className="scroll-x">
                  <table className="table">
                    <thead><tr><th>Stock</th><th className="r">Qty</th><th className="r">Avg</th><th className="r">LTP</th><th className="r">P&amp;L</th></tr></thead>
                    <tbody>
                      {a.holdings.map((h) => (
                        <tr key={h.tradingsymbol}>
                          <td>{h.tradingsymbol}</td><td className="r num">{h.quantity}</td><td className="r num">{price(h.avg_price)}</td>
                          <td className="r num">{price(h.ltp)}</td><td className={`r num ${pnlClass(h.pnl)}`}>{signedRupees(h.pnl)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )
            )}

            {tab === "orders" && (
              <>
                {!orders?.app_orders?.length && <p className="empty">No orders sent from the app yet. Use “Place order…” on a TAKE verdict.</p>}
                {orders?.app_orders?.length > 0 && (
                  <div className="scroll-x">
                    <table className="table">
                      <thead><tr><th>Time</th><th>Legs</th><th>Status</th><th>Ids</th></tr></thead>
                      <tbody>
                        {orders.app_orders.map((o: any) => (
                          <tr key={o.id}>
                            <td className="small">{when(o.created_at)}</td>
                            <td>{o.legs.map((l: any, i: number) => (
                              <div key={i}><span className={`side-tag ${l.side === "BUY" ? "buy" : "sell"}`}>{l.side}</span> {l.tradingsymbol} × {l.quantity} @ {price(l.price)}</div>
                            ))}</td>
                            <td><span className={`chip ${o.status === "placed" ? "working" : "not-working"}`}>{o.paper ? "paper " : ""}{o.status}</span>
                              <span className="small" style={{ display: "block" }}>{o.message}</span></td>
                            <td className="small">{o.order_ids.join(", ")}{o.gtt_ids.length ? ` · GTT ${o.gtt_ids.join(", ")}` : ""}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                {orders?.error && <p className="error-text">Angel One order book: {orders.error}</p>}
              </>
            )}
          </section>

          <section className="panel">
            <h2>Safety</h2>
            <ul className="insights" style={{ fontSize: 14, marginTop: 10 }}>
              <li>Real orders are <b>{a.orders_enabled ? "switched on" : "switched off"}</b>. Every order needs a preview and the typed phrase “{a.confirm_phrase}”. Only LIMIT orders are sent.</li>
              <li>Angel One accepts API orders only from the static IP registered in your SmartAPI app. Data, positions and alerts work from anywhere.</li>
              <li>The trade manager only alerts on real trades; it never sells or squares off for you. Paper trades are closed automatically at their stop, target or time stop.</li>
              <li>Telegram alerts: {a.telegram ? "on" : "off (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)"}.</li>
            </ul>
          </section>
        </>
      )}
      {toast && <div className="toast" role="status">{toast}</div>}
    </>
  );
}
