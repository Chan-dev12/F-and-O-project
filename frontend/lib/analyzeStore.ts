"use client";

/**
 * Keeps "Analyze a call" results alive when you switch to another tab and come back.
 *
 * * The last few analyses are saved in this browser (per user), so the page reopens on the one
 *   you were looking at and lists the others under "Recent".
 * * The request itself runs here, outside the page, so an analysis (or Gemini's brief) that is
 *   still loading when you leave the tab is not lost: it lands here and shows when you return.
 */

import { post } from "@/lib/api";

export type Analysis = any;
export type Entry = { id: string; q: string; expiry: string; capital: number | ""; at: string; analysis: Analysis };
type Pending = { q: string; expiry: string };
type Store = { history: Entry[]; currentId: string | null; pending: Pending | null; error: string };

const MAX_ENTRIES = 8;
const stores: Record<string, Store> = {};
const listeners = new Set<() => void>();

const storageKey = (uid: string) => `desk.analyze.history.${uid}`;
const notify = () => listeners.forEach((fn) => fn());

export function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

export function getStore(uid: string): Store {
  if (!stores[uid]) {
    let history: Entry[] = [];
    let currentId: string | null = null;
    try {
      const raw = JSON.parse(localStorage.getItem(storageKey(uid)) || "null");
      if (Array.isArray(raw?.history)) {
        // a brief that was still loading when the page was closed will never arrive
        history = raw.history.map((e: Entry) => ({ ...e, analysis: { ...e.analysis, brief_loading: false } }));
        currentId = raw.currentId ?? null;
      }
    } catch { /* storage unavailable or corrupt: start empty */ }
    stores[uid] = { history, currentId, pending: null, error: "" };
  }
  return stores[uid];
}

export function current(uid: string): Entry | null {
  const s = getStore(uid);
  return s.history.find((e) => e.id === s.currentId) || null;
}

function persist(uid: string) {
  const s = getStore(uid);
  let history = s.history;
  // Results can be large; if the browser's storage is full, keep fewer old ones rather than none.
  for (;;) {
    try {
      localStorage.setItem(storageKey(uid), JSON.stringify({ history, currentId: s.currentId }));
      return;
    } catch {
      if (history.length <= 1) return;
      history = history.slice(0, -1);
    }
  }
}

function put(uid: string, e: Entry) {
  const s = getStore(uid);
  s.history = [e, ...s.history.filter((x) => x.id !== e.id && !(x.q === e.q && x.expiry === e.expiry))].slice(0, MAX_ENTRIES);
  s.currentId = e.id;
  persist(uid);
  notify();
}

function patch(uid: string, id: string, fn: (a: Analysis) => Analysis) {
  const s = getStore(uid);
  s.history = s.history.map((e) => (e.id === id ? { ...e, analysis: fn(e.analysis) } : e));
  persist(uid);
  notify();
}

export function select(uid: string, id: string | null) {
  getStore(uid).currentId = id;
  persist(uid);
  notify();
}

export function remove(uid: string, id: string) {
  const s = getStore(uid);
  s.history = s.history.filter((e) => e.id !== id);
  if (s.currentId === id) s.currentId = null;
  persist(uid);
  notify();
}

export function clearAll(uid: string) {
  const s = getStore(uid);
  s.history = [];
  s.currentId = null;
  persist(uid);
  notify();
}

/** Runs an analysis. Keeps going if the page is left; the result is saved and shown on return. */
export async function analyze(uid: string, q: string, expiry: string, capital: number | ""): Promise<void> {
  const s = getStore(uid);
  s.pending = { q, expiry };
  s.error = "";
  s.currentId = null;
  notify();
  try {
    const res = await post<Analysis>("/analyze/call", { q, expiry: expiry || undefined, capital: capital || undefined });
    const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
    put(uid, { id, q, expiry, capital, at: new Date().toISOString(), analysis: { ...res, brief_loading: !!res.brief_available } });
    if (res.brief_available) {
      // numbers first; Gemini's written brief follows a few seconds later
      post<{ summary: string }>("/analyze/brief", { analysis: res })
        .then((b) => patch(uid, id, (cur) => ({ ...cur, summary: b.summary || cur.summary, summary_by: b.summary ? "gemini" : cur.summary_by, brief_loading: false })))
        .catch(() => patch(uid, id, (cur) => ({ ...cur, brief_loading: false })));
    }
  } catch (e: any) {
    s.error = e?.message || "Analysis failed.";
  } finally {
    s.pending = null;
    notify();
  }
}
