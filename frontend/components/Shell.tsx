"use client";

import Link from "next/link";
import { ChartModal } from "@/components/PriceChart";
import { useInstall, useServiceWorker } from "@/components/InstallApp";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { API_URL, api, getToken, logout, openStream, post } from "@/lib/api";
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
  user?: Me;
  database: string;
  broker?: string;
  broker_live?: boolean;
  orders_enabled?: boolean;
  telegram?: boolean;
  tape: { key: string; name: string }[];
};
export type Me = { id: string; username: string; is_admin: boolean; has_angel_keys: boolean; orders_enabled: boolean; momentum_alerts?: boolean;
  data_mode: string; broker: string; broker_live: boolean; orders_live: boolean; telegram: boolean; tape: { key: string; name: string }[] };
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
  { href: "/analyze", label: "Analyze a call" },
  { href: "/autopilot", label: "Autopilot" },
  { href: "/account", label: "Account" },
  { href: "/journal", label: "Journal" },
  { href: "/lessons", label: "Lessons" },
  { href: "/report", label: "Report" },
  { href: "/calendar", label: "News & events" },
];

// bottom tab bar on phones (the installed web app); Lessons and Report live in the account menu there
const TABS = [
  { href: "/", label: "Explore", d: "M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z" },
  { href: "/analyze", label: "Analyze", d: "M10.5 4a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13zm5 11.5L20 20" },
  { href: "/autopilot", label: "Autopilot", d: "M12 3l2.5 5 5.5.8-4 3.9.9 5.5L12 15.6 7.1 18.2l.9-5.5-4-3.9 5.5-.8z" },
  { href: "/journal", label: "Journal", d: "M6 3h11a1 1 0 0 1 1 1v17l-3.5-2-3.5 2-3.5-2L4 21V5a2 2 0 0 1 2-2zm2 5h7M8 12h7" },
  { href: "/calendar", label: "News", d: "M4 5h16v14H4zM4 9h16M8 3v4M16 3v4M8 13h3" },
  { href: "/account", label: "Account", d: "M3 7h18v12H3zM3 11h18M16 15h2" },
];

function isCurrent(path: string, href: string) {
  return href === "/" ? path === "/" || path.startsWith("/runs") : path.startsWith(href);
}

export function marketOpen(): boolean {
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false })
    .formatToParts(new Date());
  const get = (t: string) => parts.find((p) => p.type === t)?.value || "";
  const mins = Number(get("hour")) * 60 + Number(get("minute"));
  return !["Sat", "Sun"].includes(get("weekday")) && mins >= 555 && mins < 930;
}

export default function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  useServiceWorker();
  if (path.startsWith("/login")) return <>{children}</>;
  return <Desk path={path}>{children}</Desk>;
}

function Desk({ children, path }: { children: React.ReactNode; path: string }) {
  const app = useInstall();
  const router = useRouter();
  const [health, setHealth] = useState<Health | null>(null);
  const [healthErr, setHealthErr] = useState("");
  const [quotes, setQuotes] = useState<Record<string, Quote>>({});
  const [extra, setExtra] = useState<{ key: string; name: string }[]>([]);
  const [theme, setTheme] = useState<"light" | "dark">("light");
  const [open, setOpen] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const firstPrices = useRef<Record<string, number>>({});
  const [chartFor, setChartFor] = useState<{ key: string; name: string } | null>(null);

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
    if (!getToken()) {
      logout();
      return;
    }
    const load = () =>
      Promise.all([fetch(`${API_URL}/health`, { cache: "no-store" }).then((r) => r.json()), api<Me>("/auth/me")])
        .then(([h, me]) => {
          if (!alive) return;
          // the account you see (data source, broker, tape) is yours, not the server's
          const next = { ...h, data_mode: me.data_mode, broker: me.broker, broker_live: me.broker_live, orders_enabled: me.orders_live,
                         telegram: me.telegram, tape: me.tape, user: me };
          const sig = (x: any) => JSON.stringify({ ...x, gemini_keys: undefined });  // key cooldowns change every minute
          setHealth((prev) => (prev && sig(prev) === sig(next) ? prev : next));
          setHealthErr("");
        })
        .catch((e) => alive && setHealthErr(e?.status === 401 ? "" : "Can't reach the backend. On Render's free plan it can take about a minute to wake up."));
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
  const ctx = useMemo(() => ({ health, quotes, watch, openSettings: () => router.push("/settings"), runId, setRunId }),
    [health, quotes, watch, runId, router]);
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
              <span className={`pill session ${open ? "ok" : ""}`} title="NSE cash and F&O session, 9:15 to 15:30 IST">
                <span className={`dot ${open ? "" : "off"}`} />{open ? "Market open" : "Market closed"}
              </span>
              {health && (
                <span className={`pill source ${health.broker_live ? "ok" : "warn"}`} title={health.broker_live ? "Angel One account connected" : "Paper account"}>
                  {health.broker_live ? "Angel One" : live ? "Live data, paper account" : "Demo"}
                </span>
              )}
              <Alerts />
              <button type="button" className="icon-btn" onClick={toggleTheme} aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} mode`}>
                {theme === "dark" ? <Sun /> : <Moon />}
              </button>
              {health?.user && <UserMenu me={health.user} app={app} />}
            </div>
          </div>
        </header>
        <div className="tape" aria-label="Live prices"><div className="indices">
          {healthErr && <span className="muted">{healthErr}</span>}
          {health && <GiftTile />}
          {!healthErr && tapeItems.length === 0 && <span className="muted">Connecting to live prices…</span>}
          {tapeItems.map((i) => {
            const q = quotes[i.key];
            const base = firstPrices.current[i.key];
            const ch = q && base ? (q.ltp / base - 1) * 100 : null;
            return (
              <button type="button" className="idx" key={i.key} onClick={() => setChartFor(i)} title={`Show the ${i.name} chart`}>
                <div className="n">{i.name}</div>
                <div>
                  <span className="p num">{q ? price(q.ltp) : "…"}</span>
                  {ch !== null && (
                    <span className={`c num ${ch > 0 ? "up" : ch < 0 ? "down" : ""}`}>{ch > 0 ? "+" : ""}{ch.toFixed(2)}%</span>
                  )}
                </div>
              </button>
            );
          })}
        </div></div>
        {health?.data_mode === "demo" && (
          <div className="demo-flag">Demo data: prices, option chains and lot sizes are synthetic. Add your Angel One keys under <Link href="/settings">My settings</Link> to use your own account.</div>
        )}
        <main className="page">{children}</main>
        <nav className="tabbar" aria-label="Main">
          {TABS.map((t) => (
            <Link key={t.href} href={t.href} aria-current={isCurrent(path, t.href) ? "page" : undefined}>
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
                   strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={t.d} /></svg>
              <span>{t.label}</span>
            </Link>
          ))}
        </nav>
      </div>
      {health && <Assistant />}
      {chartFor && (
        <ChartModal instrumentKey={chartFor.key} title={chartFor.name}
          option={/\b(CE|PE)\b|CE$|PE$/.test(chartFor.name)} onClose={() => setChartFor(null)} />
      )}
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

/** GIFT Nifty (NSE IX): the earliest read on how Nifty may open. Feed if configured, else typed in. */
function GiftTile() {
  const [g, setG] = useState<any>(null);
  const load = useCallback(() => api<any>("/market/gift-nifty").then(setG).catch(() => {}), []);
  useEffect(() => {
    load();
    const t = setInterval(load, 60000);
    return () => clearInterval(t);
  }, [load]);
  const edit = async () => {
    const v = window.prompt("GIFT Nifty level (from the Angel One or NSE IX app):", g?.level ? String(g.level) : "");
    const n = Number(String(v || "").replace(/,/g, ""));
    if (n > 1000) setG(await post("/market/gift-nifty", { level: n }).catch(() => g));
  };
  const gap = g?.implied_gap_pct;
  return (
    <button type="button" className="idx" onClick={edit} style={{ textAlign: "left", cursor: "pointer", font: "inherit", color: "inherit" }}
            title={g?.level ? `GIFT Nifty ${g.source === "feed" ? "feed" : `typed by ${g.by}`}, as of ${g.as_of} IST. Click to update.` : "Click to enter the GIFT Nifty level"}>
      <div className="n">GIFT Nifty {g?.stale && g?.level ? "· old" : ""}</div>
      <div>
        <span className="p num">{g?.level ? price(g.level) : "Add"}</span>
        {gap != null && !g?.stale && <span className={`c num ${gap > 0 ? "up" : gap < 0 ? "down" : ""}`}>gap {gap > 0 ? "+" : ""}{gap.toFixed(2)}%</span>}
      </div>
    </button>
  );
}

function UserMenu({ me, app }: { me: Me; app: { canInstall: boolean; install: () => void } }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  return (
    <div ref={ref} style={{ position: "relative" }}>
      <button type="button" className="icon-btn userbtn" onClick={() => setOpen((o) => !o)} aria-expanded={open} aria-label={`Account menu for ${me.username}`}>
        {me.username.slice(0, 1).toUpperCase()}
      </button>
      {open && (
        <div className="menu" role="menu">
          <div className="menu-head"><b>{me.username}</b><span>{me.is_admin ? "Admin" : "Member"} · {me.broker_live ? "Angel One connected" : "paper account"}</span></div>
          <Link href="/settings" role="menuitem" onClick={() => setOpen(false)}><Gear size={16} /> My settings</Link>
          {me.is_admin && <Link href="/admin" role="menuitem" onClick={() => setOpen(false)}>👥 Users</Link>}
          {app.canInstall && (
            <button type="button" role="menuitem" className="menu-item" onClick={() => { setOpen(false); app.install(); }}>Install app</button>
          )}
          <Link href="/lessons" role="menuitem" className="menu-mobile" onClick={() => setOpen(false)}>Lessons</Link>
          <Link href="/report" role="menuitem" className="menu-mobile" onClick={() => setOpen(false)}>Weekly report</Link>
          <button type="button" role="menuitem" onClick={() => logout()}>↩ Log out</button>
        </div>
      )}
    </div>
  );
}
