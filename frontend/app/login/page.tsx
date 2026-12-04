"use client";

import { useEffect, useState } from "react";
import { API_URL, post, setToken } from "@/lib/api";
import { Logo } from "@/components/Icons";

export default function Login() {
  const [status, setStatus] = useState<{ needs_setup: boolean; setup_needs_app_key: boolean; temporary_database?: boolean; admin_from_env?: boolean } | null>(null);
  const [form, setForm] = useState({ username: "", password: "", password2: "", app_key: "" });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const m = new URLSearchParams(window.location.search).get("m");
    if (m && !m.toLowerCase().includes("please log in")) setErr(m);
    fetch(`${API_URL}/auth/status`, { cache: "no-store" }).then((r) => r.json()).then(setStatus)
      .catch(() => setErr("Can't reach the backend. On Render's free plan it can take about a minute to wake up; refresh in a moment."));
  }, []);

  const setup = !!status?.needs_setup;
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setErr("");
    if (setup && form.password !== form.password2) return setErr("The two passwords don't match.");
    setBusy(true);
    try {
      const r = await post<{ token: string }>(setup ? "/auth/setup" : "/auth/login",
        setup ? { username: form.username, password: form.password, app_key: form.app_key } : { username: form.username, password: form.password });
      setToken(r.token);
      window.location.href = "/";
    } catch (e2: any) {
      setErr(e2.message);
      setBusy(false);
    }
  }
  const set = (k: string, v: string) => setForm({ ...form, [k]: v });
  return (
    <main className="login-wrap">
      <form className="panel login-card" onSubmit={submit}>
        <div className="brand"><span className="mark"><Logo /></span><span>The Bench<small>Three agents argue every trade</small></span></div>
        <h1 style={{ fontSize: 22, marginBottom: 6 }}>{setup ? "Create the admin account" : "Log in"}</h1>
        <p className="small" style={{ marginTop: 0 }}>
          {setup ? "First time here: this account will manage the other users." : "Each person has their own debates, journal and Angel One account."}
        </p>
        {status?.temporary_database && (
          <div className="warn-strip panel small" role="alert" style={{ marginBottom: 12 }}>
            <b>Users are erased on every redeploy.</b> The server keeps logins in a temporary file because{" "}
            <code>DATABASE_URL</code> is not set to a Postgres database. In Render → Environment, add <code>DATABASE_URL</code>{" "}
            (your Neon connection string) so users, debates and the journal are kept.
            {!status.admin_from_env && <> Or, at least, add <code>ADMIN_USERNAME</code> and <code>ADMIN_PASSWORD</code> so the admin is recreated automatically.</>}
          </div>
        )}
        <div className="field"><label htmlFor="u">Username</label>
          <input id="u" className="input" autoComplete="username" value={form.username} onChange={(e) => set("username", e.target.value)} autoFocus /></div>
        <div className="field"><label htmlFor="p">Password</label>
          <input id="p" className="input" type="password" autoComplete={setup ? "new-password" : "current-password"} value={form.password}
                 onChange={(e) => set("password", e.target.value)} />
          {setup && <span className="hint">At least 8 characters, with letters and numbers.</span>}</div>
        {setup && (
          <>
            <div className="field"><label htmlFor="p2">Repeat password</label>
              <input id="p2" className="input" type="password" autoComplete="new-password" value={form.password2} onChange={(e) => set("password2", e.target.value)} /></div>
            {status?.setup_needs_app_key && (
              <div className="field"><label htmlFor="k">App key</label>
                <input id="k" className="input" type="password" value={form.app_key} onChange={(e) => set("app_key", e.target.value)} />
                <span className="hint">The APP_API_KEY from Render. It proves you own this server.</span></div>
            )}
          </>
        )}
        {err && <p className="error-text" role="alert">{err}</p>}
        <button className="btn primary wide" disabled={busy || !status}>{busy ? "Please wait…" : setup ? "Create admin and log in" : "Log in"}</button>
      </form>
    </main>
  );
}
