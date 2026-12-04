"use client";

import { useEffect, useState } from "react";
import { api, post } from "@/lib/api";
import { when } from "@/lib/format";
import { useDesk } from "@/components/Shell";

export default function Admin() {
  const { health } = useDesk();
  const me = health?.user;
  const [users, setUsers] = useState<any[]>([]);
  const [form, setForm] = useState({ username: "", password: "", is_admin: false });
  const [err, setErr] = useState("");
  const [toast, setToast] = useState("");
  const load = () => api<any[]>("/admin/users").then(setUsers).catch((e) => setErr(e.message));
  useEffect(() => { if (me?.is_admin) load(); }, [me?.is_admin]);
  const say = (m: string) => { setToast(m); setTimeout(() => setToast(""), 3500); };

  async function add(e: React.FormEvent) {
    e.preventDefault();
    setErr("");
    try {
      await post("/admin/users", form);
      say(`User ${form.username} created. Share the username and password with them privately.`);
      setForm({ username: "", password: "", is_admin: false });
      load();
    } catch (e2: any) { setErr(e2.message); }
  }
  async function patch(u: any, body: any, msg: string) {
    try { await api(`/admin/users/${u.id}`, { method: "PATCH", body: JSON.stringify(body) }); say(msg); load(); }
    catch (e2: any) { say(e2.message); }
  }
  function reset(u: any) {
    const pw = window.prompt(`New password for ${u.username} (8+ characters, letters and numbers):`);
    if (pw) patch(u, { password: pw }, `Password reset for ${u.username}. Their other sessions are logged out.`);
  }

  if (me && !me.is_admin) return <p className="empty">Only an admin can manage users.</p>;
  return (
    <>
      <div className="head">
        <div>
          <h1>Users</h1>
          <p className="lede">Everyone gets their own debates, journal, lessons, alerts and Angel One keys. Angel One and SEBI allow API trading only for you and your immediate family, each through their own account.</p>
        </div>
      </div>
      <div className="grid-desk">
        <form className="panel" onSubmit={add}>
          <h2 style={{ marginBottom: 12 }}>Add a user</h2>
          <div className="field"><label htmlFor="nu">Username</label><input id="nu" className="input" autoComplete="off" value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} /></div>
          <div className="field"><label htmlFor="np">Password</label><input id="np" className="input" type="password" autoComplete="new-password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
            <span className="hint">They can change it later under My settings.</span></div>
          <label className="check" style={{ marginBottom: 14 }}><input type="checkbox" checked={form.is_admin} onChange={(e) => setForm({ ...form, is_admin: e.target.checked })} /> Admin (can manage users)</label>
          {err && <p className="error-text" role="alert">{err}</p>}
          <button className="btn primary">Add user</button>
        </form>
        <section className="panel">
          <h2 style={{ marginBottom: 10 }}>Everyone</h2>
          <div className="scroll-x">
            <table className="table">
              <thead><tr><th>User</th><th>Role</th><th>Angel One</th><th className="r">Debates</th><th className="r">Trades</th><th>Last login</th><th /></tr></thead>
              <tbody>
                {users.map((u) => (
                  <tr key={u.id} style={{ opacity: u.active ? 1 : 0.55 }}>
                    <td><b>{u.username}</b>{!u.active && <span className="small"> (disabled)</span>}</td>
                    <td>{u.is_admin ? "Admin" : "Member"}</td>
                    <td>{u.has_angel_keys ? <span className="chip working">connected</span> : <span className="chip thin">paper</span>}</td>
                    <td className="r num">{u.runs}</td><td className="r num">{u.trades}</td>
                    <td className="small">{u.last_login_at ? when(u.last_login_at) : "never"}</td>
                    <td style={{ whiteSpace: "nowrap" }}>
                      <button className="btn small ghost" onClick={() => reset(u)}>Reset password</button>
                      {u.id !== me?.id && (
                        <>
                          <button className="btn small ghost" onClick={() => patch(u, { is_admin: !u.is_admin }, u.is_admin ? "Admin role removed." : "Made admin.")}>{u.is_admin ? "Remove admin" : "Make admin"}</button>
                          <button className="btn small ghost" onClick={() => patch(u, { active: !u.active }, u.active ? `${u.username} disabled.` : `${u.username} enabled.`)}>{u.active ? "Disable" : "Enable"}</button>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>
      {toast && <div className="toast" role="status">{toast}</div>}
    </>
  );
}
