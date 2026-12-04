"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { API_URL, api, getKey, openStream, post, setKey } from "@/lib/api";
import { price, when } from "@/lib/format";
import Assistant from "./Assistant";
import { Bell, Gear, Logo, Moon, Sun } from "./Icons";

type Health = {
  ok: boolean;
  data_mode: string;
  llm_mode: string;
  models: string[];
  gemini_keys: { slot: number; key: string; state: string }[];
  auth_required: boolean;
  database: string;
  broker?: string;
  broker_live?: boolean;
  orders_enabled?: boolean;
  telegram?: boolean;
  tape: { key: string; name: string }[];
};
type Quote = { ltp: number; ts: string; prev: number | null };
type Ctx = {
  health: Health | null;
  quotes: Record<string, Quote>;
  watch: (items: { key: string; name: string }[]) => void;
  openSettings: () => void;
  runId: string | null;
  setRunId: (id: string | null) => void;
};

const DeskCtx = createContext<Ctx>({ health: null, quotes: {}, watch: () => {}, openSettings: () => {}, runId: null, setRunId: () => {} });
export const useDesk = () => useContext(DeskCtx);

const NAV = [
  { href: "/", label: "Explore" },
  { href: "/account", label: "Account" },
  { href: "/journal", label: "Journal" },
  { href: "/lessons", label: "Lessons" },
  { href: "/report", label: "Report" },
  { href: "/calendar", label: "News & events" },
];

function marketOpen(): boolean {
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false })
    .formatToParts(new Date());
  const get = (t: string) => parts.find((p) => p.type === t)?.value || "";
  const mins = Number(get("hour")) * 60 + Number(get("minute"));
  return !["Sat", "Sun"].includes(get("weekday")) && mins >= 555 && mins < 930;
}

export default function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const [health, setHealth] = useState<Health | null>(null);
  const [healthErr, setHealthErr] = useState("");
  const [quotes, setQuotes] = useState<Record<string, Quote>>({});
  const [extra, setExtra] = useState<{ key: string; name: string }[]>([]);
  const [settings, setSettings] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [open, setOpen] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const firstPrices = useRef<Record<string, number>>({});

  useEffect(() => {
    setTheme((document.documentElement.dataset.theme as "light" | "dark") || "light");
    setOpen(marketOpen());
    const t = setInterval(() => setOpen(marketOpen()), 60000);
    return () => clearInterval(t);
  }, []);
  const toggleTheme = () => {
    const next = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("desk.theme", next); } catch { /* private mode */ }
  };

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
    return all.filter((i) => (seen.has(i.key) ? false : (seen.add(i.key), true))).slice(0, 12);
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
  const ctx = useMemo(() => ({ health, quotes, watch, openSettings: () => setSettings(true), runId, setRunId }),
    [health, quotes, watch, runId]);
  const live = health?.data_mode === "angelone" || health?.data_mode === "upstox";

  return (
    <DeskCtx.Provider value={ctx}>
      <div className="shell">
        <header className="topbar">
          <div className="topbar-in">
            <Link href="/" className="brand" aria-label="The Bench home">
              <span className="mark"><Logo /></span>
              <span>The Bench<small>Three agents argue every trade</small></span>
            </Link>
            <nav className="nav" aria-label="Main">
              {NAV.map((n) => (
                <Link key={n.href} href={n.href}
                      aria-current={(n.href === "/" ? path === "/" || path.startsWith("/runs") : path.startsWith(n.href)) ? "page" : undefined}>
                  {n.label}
                </Link>
              ))}
            </nav>
            <div className="top-actions">
              <span className={`pill ${open ? "ok" : ""}`} title="NSE cash and F&O session, 9:15 to 15:30 IST">
                <span className={`dot ${open ? "" : "off"}`} />{open ? "Market open" : "Market closed"}
              </span>
              {health && (
                <span className={`pill ${health.broker_live ? "ok" : "warn"}`} title={health.broker_live ? "Angel One account connected" : "Paper account"}>
                  {health.broker_live ? "Angel One" : live ? "Live data, paper account" : "Demo"}
                </span>
              )}
              <Alerts />
              <button type="button" className="icon-btn" onClick={toggleTheme} aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}>
                {theme === "dark" ? <Sun /> : <Moon />}
              </button>
              <button type="button" className="icon-btn" onClick={() => setSettings(true)} aria-label="Settings"><Gear /></button>
            </div>
          </div>
        </header>
        <div className="indices" aria-label="Live prices">
          {healthErr && <span className="muted">{healthErr}</span>}
          {!healthErr && tapeItems.length === 0 && <span className="muted">Connecting to live prices…</span>}
          {tapeItems.map((i) => {
            const q = quotes[i.key];
            const base = firstPrices.current[i.key];
            const ch = q && base ? (q.ltp / base - 1) * 100 : null;
            return (
              <div className="idx" key={i.key}>
                <div className="n">{i.name}</div>
                <div>
                  <span className="p num">{q ? price(q.ltp) : "…"}</span>
                  {ch !== null && (
                    <span className={`c num ${ch > 0 ? "up" : ch < 0 ? "down" : ""}`}>{ch > 0 ? "+" : ""}{ch.toFixed(2)}%</span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
        {health?.data_mode === "demo" && (
          <div className="demo-flag">Demo data: prices, option chains and lot sizes are synthetic. Set DATA_MODE=angelone on the backend to use your Angel One account.</div>
        )}
        <main className="page">{children}</main>
      </div>
      {settings && <SettingsDialog health={health} onClose={() => setSettings(false)} />}
      {health && <Assistant />}
    </DeskCtx.Provider>
  );
}

function Alerts() {
  const [data, setData] = useState<{ items: any[]; unread: number } | null>(null);
  const [show, setShow] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let alive = true;
    const load = () => api<{ items: any[]; unread: number }>("/alerts?limit=15").then((d) => alive && setData(d)).catch(() => {});
    load();
    const t = setInterval(load, 30000);
    return () => { alive = false; clearInterval(t); };
  }, []);
  useEffect(() => {
    if (!show) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setShow(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [show]);
  const toggle = () => {
    setShow((s) => !s);
    if (!show && data?.unread) post("/alerts/read").then(() => setData((d) => (d ? { ...d, unread: 0 } : d))).catch(() => {});
  };
  return (
    <div ref={ref} style={{ position: "relative" }}>
      <button type="button" className="icon-btn" onClick={toggle} aria-label={`Alerts${data?.unread ? `, ${data.unread} new` : ""}`} aria-expanded={show}>
        <Bell />
        {!!data?.unread && <span className="badge">{data.unread > 9 ? "9+" : data.unread}</span>}
      </button>
      {show && (
        <div className="info" style={{ position: "absolute", right: 0, top: 44 }}>
          <div className="pop" style={{ left: "auto", right: 0, top: 0, width: 340, maxHeight: 420, overflow: "auto" }}>
            <h4>Alerts</h4>
            {!data?.items.length && <p>No alerts yet. Stops, targets, trailing-stop hints and WAIT triggers show up here (and on Telegram if set up).</p>}
            {data?.items.map((a) => (
              <p key={a.id} style={{ borderTop: "1px solid var(--line)", paddingTop: 8 }}>
                <b className={a.level === "danger" ? "down" : a.level === "good" ? "up" : ""}>{a.title}</b><br />
                {a.message}<br /><span className="small">{when(a.created_at)}{a.telegram === "sent" ? " · sent to Telegram" : ""}</span>
              </p>
            ))}
          </div>
        </div>
      )}
    </div>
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
        {health && (
          <div className="field">
            <span className="label">Connections</span>
            <span className="small">Data: {health.data_mode} · Account: {health.broker_live ? "Angel One (live)" : "paper"} ·
              Real orders: {health.orders_enabled ? "on" : "off"} · Telegram: {health.telegram ? "on" : "off"} · Agents: {health.llm_mode}</span>
          </div>
        )}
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
