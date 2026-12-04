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
          <section className="panel">
            <h2>Real orders</h2>
            <p className="small">Orders always need a preview and the typed confirmation. They only work from the static IP registered in your SmartAPI app.</p>
            <label className="toggle">
              <input type="checkbox" checked={me.orders_enabled} disabled={!me.has_angel_keys && !me.is_admin}
                     onChange={(e) => saveSettings({ orders_enabled: e.target.checked }, e.target.checked ? "Real orders allowed for your account." : "Real orders switched off.")} />
              Allow real orders from my account {me.orders_live ? "(active)" : ""}
            </label>
          </section>
        </div>
        <div className="stack">
          <section className="panel">
            <h2>Telegram alerts</h2>
            <p className="small">Message the app's Telegram bot once, then open <code>api.telegram.org/bot&lt;token&gt;/getUpdates</code> (ask your admin for the bot) and copy your chat id. {me.telegram ? "Alerts are on." : "Alerts are off."}</p>
            <form onSubmit={(e) => { e.preventDefault(); saveSettings({ telegram_chat_id: chat.trim() }, chat.trim() ? "Telegram chat saved." : "Telegram alerts switched off."); }} style={{ display: "flex", gap: 8 }}>
              <input className="input" placeholder="Chat id, e.g. 123456789" value={chat} onChange={(e) => setChat(e.target.value.replace(/[^\d-]/g, ""))} aria-label="Telegram chat id" />
              <button className="btn">Save</button>
            </form>
          </section>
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
