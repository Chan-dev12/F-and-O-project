"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { API_URL, api, getKey, openStream, setKey } from "@/lib/api";
import { price } from "@/lib/format";

type Health = {
  ok: boolean;
  data_mode: string;
  llm_mode: string;
  models: string[];
  gemini_keys: { slot: number; key: string; state: string }[];
  auth_required: boolean;
  database: string;
  tape: { key: string; name: string }[];
};
type Quote = { ltp: number; ts: string; prev: number | null };
type Ctx = {
  health: Health | null;
  quotes: Record<string, Quote>;
  watch: (items: { key: string; name: string }[]) => void;
  openSettings: () => void;
};

const DeskCtx = createContext<Ctx>({ health: null, quotes: {}, watch: () => {}, openSettings: () => {} });
export const useDesk = () => useContext(DeskCtx);

const NAV = [
  { href: "/", label: "Desk" },
  { href: "/journal", label: "Journal" },
  { href: "/lessons", label: "Lessons" },
  { href: "/report", label: "Weekly report" },
  { href: "/calendar", label: "Events calendar" },
];

export default function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const [health, setHealth] = useState<Health | null>(null);
  const [healthErr, setHealthErr] = useState("");
  const [quotes, setQuotes] = useState<Record<string, Quote>>({});
  const [extra, setExtra] = useState<{ key: string; name: string }[]>([]);
  const [settings, setSettings] = useState(false);
  const firstPrices = useRef<Record<string, number>>({});

  useEffect(() => {
    let alive = true;
    const load = () =>
      fetch(`${API_URL}/health`, { cache: "no-store" })
        .then((r) => r.json())
        .then((h) => {
          if (!alive) return;
          setHealth(h);
          setHealthErr("");
          if (h.auth_required && !getKey()) setSettings(true);
        })
        .catch(() => alive && setHealthErr("Can't reach the backend. On Render's free plan it can take about a minute to wake up."));
    load();
    const t = setInterval(load, 60000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);

  const tapeItems = useMemo(() => {
    const all = [...(health?.tape || []), ...extra];
    const seen = new Set<string>();
    return all.filter((i) => (seen.has(i.key) ? false : (seen.add(i.key), true))).slice(0, 14);
  }, [health, extra]);

  const keyList = tapeItems.map((i) => i.key).join(",");
  useEffect(() => {
    if (!keyList || !health) return;
    const stop = openStream(`/quotes/stream?keys=${encodeURIComponent(keyList)}`, (name, data) => {
      if (name !== "quotes") return;
      for (const [k, v] of Object.entries<Quote>(data)) if (!(k in firstPrices.current)) firstPrices.current[k] = v.prev ?? v.ltp;
      setQuotes((q) => ({ ...q, ...data }));
    });
    return stop;
  }, [keyList, health]);

  const watch = useCallback((items: { key: string; name: string }[]) => setExtra(items), []);
  const ctx = useMemo(() => ({ health, quotes, watch, openSettings: () => setSettings(true) }), [health, quotes, watch]);

  return (
    <DeskCtx.Provider value={ctx}>
      <div className="shell">
        <aside className="side">
          <div className="brand">
            The Bench
            <small>Three agents argue every trade</small>
          </div>
          <nav className="nav" aria-label="Main">
            {NAV.map((n) => (
              <Link key={n.href} href={n.href} aria-current={(n.href === "/" ? path === "/" || path.startsWith("/runs") : path.startsWith(n.href)) ? "page" : undefined}>
                {n.label}
              </Link>
            ))}
          </nav>
          <div className="side-foot">
            {health && (
              <>
                <div className="mode">
                  <span className={`dot ${health.data_mode === "upstox" ? "" : "off"}`} />
                  {health.data_mode === "upstox" ? "Live Upstox data" : "Demo data"}
                </div>
                <div className="mode">
                  <span className={`dot ${health.llm_mode === "gemini" ? "" : "off"}`} />
                  {health.llm_mode === "gemini"
                    ? `Gemini, ${health.gemini_keys.filter((k) => k.state === "ready").length} of ${health.gemini_keys.length} keys ready`
                    : "Offline agents (no Gemini key)"}
                </div>
              </>
            )}
            <button type="button" onClick={() => setSettings(true)}>Settings</button>
          </div>
        </aside>
        <div className="main">
          <div className="tape" aria-label="Live prices">
            {healthErr && <span className="muted">{healthErr}</span>}
            {!healthErr && tapeItems.length === 0 && <span className="muted">Connecting to live prices…</span>}
            {tapeItems.map((i) => {
              const q = quotes[i.key];
              const base = firstPrices.current[i.key];
              const ch = q && base ? (q.ltp / base - 1) * 100 : null;
              return (
                <span className="q" key={i.key}>
                  <span>{i.name}</span>
                  <b className="num">{q ? price(q.ltp) : "…"}</b>
                  {ch !== null && Math.abs(ch) > 0.0001 && (
                    <span className={`num ${ch > 0 ? "up" : "down"}`}>{ch > 0 ? "▲" : "▼"} {Math.abs(ch).toFixed(2)}%</span>
                  )}
                </span>
              );
            })}
            {Object.values(quotes)[0] && <span className="muted">as of {new Date(Object.values(quotes)[0].ts).toLocaleTimeString("en-IN")}</span>}
          </div>
          {health?.data_mode === "demo" && (
            <div className="demo-flag">Demo data: prices, option chains and lot sizes are synthetic. Set DATA_MODE=upstox on the backend for real markets.</div>
          )}
          <main className="page">{children}</main>
        </div>
      </div>
      {settings && <SettingsDialog health={health} onClose={() => setSettings(false)} />}
    </DeskCtx.Provider>
  );
}

function SettingsDialog({ health, onClose }: { health: Health | null; onClose: () => void }) {
  const [key, setK] = useState(getKey());
  const [msg, setMsg] = useState("");
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setKey(key.trim());
    try {
      await api("/meta");
      setMsg("Connected.");
      setTimeout(onClose, 600);
    } catch (err: any) {
      setMsg(err.message);
    }
  }
  return (
    <div className="dialog-back" role="dialog" aria-modal="true" aria-labelledby="settings-title" onClick={onClose}>
      <form className="dialog" onClick={(e) => e.stopPropagation()} onSubmit={save}>
        <h2 id="settings-title">Settings</h2>
        <p className="small">Backend: {API_URL}</p>
        <div className="field">
          <label htmlFor="appkey">App key</label>
          <input id="appkey" className="input" type="password" value={key} onChange={(e) => setK(e.target.value)} autoFocus
                 placeholder="The APP_API_KEY you set on Render" />
          <span className="hint">Saved in this browser only.</span>
        </div>
        {health && health.gemini_keys.length > 0 && (
          <div className="field">
            <span className="label">Gemini keys (tried in order)</span>
            {health.gemini_keys.map((k) => (
              <span className="small" key={k.slot}>Key {k.slot} {k.key}: {k.state}</span>
            ))}
          </div>
        )}
        {msg && <p className={msg === "Connected." ? "small" : "error-text"}>{msg}</p>}
        <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
          <button type="button" className="btn ghost" onClick={onClose}>Close</button>
          <button className="btn primary">Save key</button>
        </div>
      </form>
    </div>
  );
}
