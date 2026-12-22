"use client";

import { useEffect, useState } from "react";
import { api, post, setToken } from "@/lib/api";
import { useDesk } from "@/components/Shell";
import { saveTimePrefs, timePrefs, TIME_DEFAULTS, type TimePrefs } from "@/lib/format";

export default function MySettings() {
  const { health } = useDesk();
  const me = health?.user;
  const [toast, setToast] = useState("");
  const say = (m: string) => { setToast(m); setTimeout(() => setToast(""), 4000); };
  const reload = () => setTimeout(() => window.location.reload(), 900);

  // password
  const [pw, setPw] = useState({ current: "", new: "", again: "" });
  const [pwErr, setPwErr] = useState("");
  async function changePw(e: React.FormEvent) {
    e.preventDefault();
    setPwErr("");
    if (pw.new !== pw.again) return setPwErr("The new passwords don't match.");
    try {
      const r = await post<{ token: string }>("/auth/password", { current: pw.current, new: pw.new });
      setToken(r.token);
      setPw({ current: "", new: "", again: "" });
      say("Password changed. Other devices are logged out.");
    } catch (e2: any) { setPwErr(e2.message); }
  }

  // Angel One keys
  const [k, setK] = useState({ angel_api_key: "", angel_client_code: "", angel_mpin: "", angel_totp_secret: "" });
  const [kErr, setKErr] = useState("");
  const [busy, setBusy] = useState(false);
  async function saveKeys(e: React.FormEvent) {
    e.preventDefault();
    setKErr("");
    setBusy(true);
    try {
      await api("/me/broker", { method: "PUT", body: JSON.stringify({ ...k, test_login: true }) });
      setK({ angel_api_key: "", angel_client_code: "", angel_mpin: "", angel_totp_secret: "" });
      say("Angel One connected. Your account now uses your own data and funds.");
      reload();
    } catch (e2: any) { setKErr(e2.message); }
    setBusy(false);
  }
  async function removeKeys() {
    if (!window.confirm("Remove your Angel One keys from this app?")) return;
    await api("/me/broker", { method: "DELETE" });
    say("Angel One keys removed.");
    reload();
  }

  // telegram + orders
  const [chat, setChat] = useState("");
  useEffect(() => { setChat(""); }, [me?.id]);
  async function saveSettings(body: any, msg: string) {
    try {
      const r = await api<any>("/me/settings", { method: "PUT", body: JSON.stringify(body) });
      say(body.orders_enabled && !r.server_orders_enabled ? "Saved, but real orders are also switched off on the server (ORDERS_ENABLED)." : msg);
      reload();
    } catch (e2: any) { say(e2.message); }
  }

  if (!me) return <p className="small">Loading…</p>;
  return (
    <>
      <div className="head">
        <div>
          <h1>My settings</h1>
          <p className="lede">Logged in as <b>{me.username}</b>{me.is_admin ? " (admin)" : ""}. Your debates, journal, lessons, alerts and broker account are yours only.</p>
        </div>
      </div>
      <div className="grid-2">
        <div className="stack">
          <TimeSettings onSaved={() => { say("Time settings saved."); reload(); }} />
          <NseCheck />
          <section className="panel">
            <h2>Angel One account</h2>
            <p className="small">
              {me.has_angel_keys ? "Connected with your own keys (stored encrypted; never shown again)."
                : me.is_admin ? "Not saved here: you use the server's Angel One settings from Render."
                : "Not connected: you see demo data and a paper account."}
            </p>
            <form onSubmit={saveKeys} noValidate>
              <div className="row">
                <div className="field"><label htmlFor="ak">API key</label><input id="ak" className="input" autoComplete="off" value={k.angel_api_key} onChange={(e) => setK({ ...k, angel_api_key: e.target.value })} /></div>
                <div className="field"><label htmlFor="cc">Client code</label><input id="cc" className="input" autoComplete="off" value={k.angel_client_code} onChange={(e) => setK({ ...k, angel_client_code: e.target.value.toUpperCase() })} /></div>
              </div>
              <div className="row">
                <div className="field"><label htmlFor="mp">MPIN</label><input id="mp" className="input" type="password" autoComplete="off" value={k.angel_mpin} onChange={(e) => setK({ ...k, angel_mpin: e.target.value })} /></div>
                <div className="field"><label htmlFor="ts">TOTP secret</label><input id="ts" className="input" type="password" autoComplete="off" value={k.angel_totp_secret} onChange={(e) => setK({ ...k, angel_totp_secret: e.target.value })} /></div>
              </div>
              <span className="hint">From smartapi.angelone.in: the app's API key, your client ID, your 4-digit MPIN, and the text secret under the TOTP QR code. The app logs in once to check them before saving.</span>
              {kErr && <p className="error-text" role="alert">{kErr}</p>}
              <div style={{ display: "flex", gap: 10, marginTop: 12 }}>
                <button className="btn primary" disabled={busy || Object.values(k).some((v) => !v.trim())}>{busy ? "Checking with Angel One…" : me.has_angel_keys ? "Replace keys" : "Connect Angel One"}</button>
                {me.has_angel_keys && <button type="button" className="btn ghost" onClick={removeKeys}>Remove keys</button>}
              </div>
            </form>
          </section>
          <RealOrders me={me} serverOn={!!health?.orders_enabled}
            save={(on) => saveSettings({ orders_enabled: on }, on ? "Saved: real orders allowed for your account." : "Saved: real orders switched off.")} />
        </div>
        <div className="stack">
          <TelegramPanel chat={chat} setChat={setChat} onSaved={(msg) => say(msg)}
            saveChat={(v, msg) => saveSettings({ telegram_chat_id: v }, msg)}
            momentum={me.momentum_alerts !== false}
            setMomentum={(on) => saveSettings({ momentum_alerts: on }, on ? "Momentum and opening alerts on." : "Momentum and opening alerts off.")} />
          <form className="panel" onSubmit={changePw}>
            <h2 style={{ marginBottom: 12 }}>Change password</h2>
            <div className="field"><label htmlFor="c">Current password</label><input id="c" className="input" type="password" autoComplete="current-password" value={pw.current} onChange={(e) => setPw({ ...pw, current: e.target.value })} /></div>
            <div className="row">
              <div className="field"><label htmlFor="n">New password</label><input id="n" className="input" type="password" autoComplete="new-password" value={pw.new} onChange={(e) => setPw({ ...pw, new: e.target.value })} /></div>
              <div className="field"><label htmlFor="a">Repeat</label><input id="a" className="input" type="password" autoComplete="new-password" value={pw.again} onChange={(e) => setPw({ ...pw, again: e.target.value })} /></div>
            </div>
            {pwErr && <p className="error-text" role="alert">{pwErr}</p>}
            <button className="btn primary">Change password</button>
          </form>
        </div>
      </div>
      {toast && <div className="toast" role="status">{toast}</div>}
    </>
  );
}

const ZONES: [string, string][] = [
  ["Asia/Kolkata", "India (IST, UTC+5:30)"],
  ["device", "This device's time zone"],
  ["UTC", "UTC"],
  ["Asia/Dubai", "Dubai (UTC+4)"],
  ["Asia/Singapore", "Singapore (UTC+8)"],
  ["Europe/London", "London"],
  ["America/New_York", "New York"],
];

function TimeSettings({ onSaved }: { onSaved: () => void }) {
  const [p, setP] = useState<TimePrefs>(TIME_DEFAULTS);
  const [now, setNow] = useState(new Date());
  useEffect(() => { setP(timePrefs()); }, []);
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 1000); return () => clearInterval(t); }, []);
  const preview = (() => {
    const tz = p.tz === "device" ? undefined : p.tz;
    try { return now.toLocaleString("en-IN", { timeZone: tz, hour12: p.hour12, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }); }
    catch { return now.toString(); }
  })();
  return (
    <section className="panel">
      <h2>Time and clock</h2>
      <p className="small">Every time in the app (debates, journal, news, alerts, live prices) is shown in this time zone. Market hours always follow IST.</p>
      <div className="field">
        <label htmlFor="tz">Time zone</label>
        <select id="tz" className="input" value={p.tz} onChange={(e) => setP({ ...p, tz: e.target.value })}>
          {ZONES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </div>
      <div className="field">
        <label htmlFor="clk">Clock</label>
        <select id="clk" className="input" value={p.hour12 ? "12" : "24"} onChange={(e) => setP({ ...p, hour12: e.target.value === "12" })}>
          <option value="12">12-hour (10:30 pm)</option>
          <option value="24">24-hour (22:30)</option>
        </select>
      </div>
      <p className="small">Preview, right now: <b className="num">{preview}</b></p>
      <div className="actions">
        <button className="btn primary" onClick={() => { saveTimePrefs(p); onSaved(); }}>Save</button>
        <button className="btn ghost" onClick={() => { setP(TIME_DEFAULTS); saveTimePrefs(TIME_DEFAULTS); onSaved(); }}>Reset to IST</button>
      </div>
    </section>
  );
}

function TelegramPanel({ chat, setChat, saveChat, onSaved, momentum, setMomentum }: {
  chat: string; setChat: (v: string) => void; saveChat: (v: string, msg: string) => void; onSaved: (msg: string) => void;
  momentum: boolean; setMomentum: (on: boolean) => void;
}) {
  const [st, setSt] = useState<{ server_token: boolean; linked: boolean; bot: string | null; problem: string | null } | null>(null);
  const [link, setLink] = useState<{ url: string; code: string; bot: string } | null>(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const load = () => api<any>("/telegram/status").then(setSt).catch((e) => setMsg(e.message));
  useEffect(() => { load(); }, []);

  async function connect() {
    setMsg(""); setBusy(true);
    try { const l = await post<any>("/telegram/link", {}); setLink(l); window.open(l.url, "_blank"); }
    catch (e: any) { setMsg(e.message); }
    setBusy(false);
  }
  async function check() {
    if (!link) return;
    setBusy(true); setMsg("");
    try {
      const r = await post<any>(`/telegram/link/${link.code}`, {});
      if (r.linked) { setLink(null); setChat(r.chat_id); onSaved(r.test_sent ? "Telegram connected. A test message was sent." : `Linked, but sending failed: ${r.message}`); load(); }
      else setMsg(r.message);
    } catch (e: any) { setMsg(e.message); }
    setBusy(false);
  }
  async function test() {
    setBusy(true); setMsg("");
    try { const r = await post<any>("/alerts/test", {}); setMsg(r.ok ? "Test message sent. Check Telegram." : r.message); }
    catch (e: any) { setMsg(e.message); }
    setBusy(false);
  }

  return (
    <section className="panel">
      <h2>Telegram</h2>
      <p className="small">Get each debate's calls, entry-zone alerts, stop/target hits and important news on your phone.</p>
      {st && !st.server_token && (
        <p className="warn-strip panel small">Not set up on the server yet: add <code>TELEGRAM_BOT_TOKEN</code> (from @BotFather) in Render → Environment, then redeploy.</p>
      )}
      {st?.problem && st.server_token && <p className="down small" role="alert">{st.problem}</p>}
      {st?.server_token && !st.problem && (
        <p className="small">Bot: <b>@{st.bot}</b> · {st.linked ? <span className="up">connected to your Telegram</span> : <span>not connected yet</span>}</p>
      )}
      <div className="actions" style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button className="btn primary" type="button" disabled={busy || !st?.server_token || !!st?.problem} onClick={connect}>
          {st?.linked ? "Reconnect Telegram" : "Connect Telegram"}
        </button>
        {st?.linked && <button className="btn" type="button" disabled={busy} onClick={test}>Send test message</button>}
        {st?.linked && <button className="btn ghost" type="button" disabled={busy} onClick={() => { saveChat("", "Telegram switched off."); setTimeout(load, 500); }}>Disconnect</button>}
      </div>
      {link && (
        <div className="panel small" style={{ marginTop: 10 }}>
          1. In the Telegram window that opened (or <a href={link.url} target="_blank" rel="noreferrer">tap here</a>), press <b>Start</b>.<br />
          2. Come back and press <button className="btn small primary" type="button" disabled={busy} onClick={check}>I pressed Start</button>
        </div>
      )}
      {msg && <p className="small" role="status" style={{ marginTop: 8 }}>{msg}</p>}
      <label className="check" style={{ marginTop: 12, display: "flex", gap: 8, alignItems: "flex-start" }}>
        <input type="checkbox" checked={momentum} onChange={(e) => setMomentum(e.target.checked)} />
        <span>
          <b>Momentum and opening alerts</b>
          <span className="small" style={{ display: "block" }}>
            A 9:20 opening report (gaps and the biggest option gainers, with the news behind them), and an alert whenever a
            near-the-money option jumps 15%+ in 5 minutes (or 25%+ in 15) with real lots traded, saying why.
          </span>
        </span>
      </label>
      <details style={{ marginTop: 10 }}>
        <summary className="small">Enter a chat id by hand</summary>
        <form onSubmit={(e) => { e.preventDefault(); saveChat(chat.trim(), chat.trim() ? "Telegram chat saved." : "Telegram switched off."); setTimeout(load, 500); }} style={{ display: "flex", gap: 8, marginTop: 8 }}>
          <input className="input" placeholder="Chat id, e.g. 123456789" value={chat} onChange={(e) => setChat(e.target.value.replace(/[^\d-]/g, ""))} aria-label="Telegram chat id" />
          <button className="btn">Save</button>
        </form>
      </details>
    </section>
  );
}

function RealOrders({ me, serverOn, save }: { me: any; serverOn: boolean; save: (on: boolean) => void }) {
  const [on, setOn] = useState<boolean>(!!me.orders_enabled);
  const [confirm, setConfirm] = useState("");
  useEffect(() => { setOn(!!me.orders_enabled); }, [me.orders_enabled]);
  const canUse = me.has_angel_keys || me.is_admin;
  const changed = on !== !!me.orders_enabled;
  const needsWord = changed && on;
  return (
    <section className="panel">
      <h2>Real orders</h2>
      <p className="small">When this is on, the <b>Place order</b> button on a debate sends a real LIMIT order to your Angel One account
        (always after a preview and a typed confirmation). When it is off, orders are recorded as paper trades.
        Real orders only work from the static IP registered in your SmartAPI app.</p>
      {!canUse && <p className="small warn-strip panel">Connect your Angel One keys above first.</p>}
      <label className="toggle">
        <input type="checkbox" checked={on} disabled={!canUse} onChange={(e) => { setOn(e.target.checked); setConfirm(""); }} />
        Allow real orders from my account
      </label>
      <p className="small" style={{ marginTop: 6 }}>
        Now: <b className={me.orders_live ? "down" : ""}>{me.orders_live ? "REAL orders active" : me.orders_enabled ? "allowed, but not active" : "paper only"}</b>
        {me.orders_enabled && !serverOn && <> · the server also needs <code>ORDERS_ENABLED=true</code> in Render → Environment</>}
      </p>
      {needsWord && (
        <div className="field" style={{ marginTop: 8 }}>
          <label htmlFor="rc">Type <b>REAL</b> to confirm you understand real money will be used</label>
          <input id="rc" className="input" value={confirm} onChange={(e) => setConfirm(e.target.value.toUpperCase())} autoComplete="off" />
        </div>
      )}
      <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
        <button className="btn primary" type="button" disabled={!changed || (needsWord && confirm !== "REAL")} onClick={() => save(on)}>Save</button>
        {changed && <button className="btn ghost" type="button" onClick={() => { setOn(!!me.orders_enabled); setConfirm(""); }}>Cancel</button>}
      </div>
    </section>
  );
}


/** Can the backend reach NSE's official MCP servers (read-only NSE data)? Shows the tools it found. */
function NseCheck() {
  const [st, setSt] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  async function check() {
    setBusy(true); setErr("");
    try { setSt(await api<any>("/nse/status")); } catch (e: any) { setErr(e.message); }
    setBusy(false);
  }
  return (
    <section className="panel">
      <div className="panel-title">
        <h2>NSE data (official)</h2>
        <button type="button" className="btn ghost small" onClick={check} disabled={busy}>{busy ? "Checking…" : "Check connection"}</button>
      </div>
      <p className="small">
        NSE&apos;s free MCP servers: end-of-day history, market breadth and corporate actions, plus a cash-market snapshot 1-3 minutes
        behind. No F&amp;O data, and NSE allows it for information only, so the app uses it to fix price history for splits and
        bonuses and for NSE-wide breadth in the market wrap. Trades never depend on it.
      </p>
      {err && <p className="error-text">{err}</p>}
      {st && (
        <>
          <p className={st.reachable ? "up" : "down"}><b>{st.reachable ? "Connected" : "Not reachable from the server"}</b>{st.hint ? `: ${st.hint}` : ""}</p>
          {st.corporate_fixes?.length > 0 && (
            <p className="small">Price history fixed for splits and bonuses: {st.corporate_fixes.map((f: any) => `${f.symbol} ${f.text} (ex ${f.ex_date})`).join(" · ")}</p>
          )}
          {Object.entries(st.servers || {}).map(([name, v]: any) => (
            <details key={name} className="small">
              <summary>{name}: {v.ok ? `${v.tools.length} tools, ${v.ms} ms` : v.error}</summary>
              {v.ok && <ul>{v.tools.map((t: any) => <li key={t.name}><code>{t.name}</code>({t.inputs.join(", ")}){t.description ? ` · ${t.description}` : ""}</li>)}</ul>}
            </details>
          ))}
        </>
      )}
    </section>
  );
}
