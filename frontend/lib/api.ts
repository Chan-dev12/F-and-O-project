"use client";

export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");
const TOKEN_STORAGE = "desk.token";
let memToken = "";

/** The login token (kept in this browser only). */
export function getToken(): string {
  try {
    return localStorage.getItem(TOKEN_STORAGE) || memToken;
  } catch {
    return memToken;
  }
}

export function setToken(token: string) {
  memToken = token;
  try {
    if (token) localStorage.setItem(TOKEN_STORAGE, token);
    else localStorage.removeItem(TOKEN_STORAGE);
  } catch {
    /* storage unavailable: token lives for this page only */
  }
}

export function authHeaders(): Record<string, string> {
  const t = getToken();
  return t ? { Authorization: `Bearer ${t}` } : {};
}

/** Clears the token and sends the browser to the login page. */
export function logout(reason = "") {
  setToken("");
  if (typeof window !== "undefined" && !window.location.pathname.startsWith("/login")) {
    window.location.href = `/login${reason ? `?m=${encodeURIComponent(reason)}` : ""}`;
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function api<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...authHeaders(), ...(init.headers || {}) },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* keep status text */
    }
    if (res.status === 401 && !path.startsWith("/auth/login") && !path.startsWith("/auth/setup")) logout(detail);
    throw new ApiError(res.status, detail);
  }
  return res.json() as Promise<T>;
}

export const post = <T = unknown>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export type StreamEvent = { id: number; type: string; agent: string | null; ts: string; payload: any };

/** Server-sent events over fetch (so the app key can travel in a header). Reconnects from the last id. */
export function openStream(
  path: string,
  onEvent: (name: string, data: any, id: number | null) => void,
  opts: { after?: number; onState?: (s: "open" | "retrying" | "closed") => void } = {},
): () => void {
  let stopped = false;
  let lastId = opts.after ?? 0;
  const ctrl = { current: new AbortController() };

  async function connect() {
    while (!stopped) {
      try {
        ctrl.current = new AbortController();
        const sep = path.includes("?") ? "&" : "?";
        const res = await fetch(`${API_URL}${path}${sep}after=${lastId}`, {
          headers: { ...authHeaders(), Accept: "text/event-stream" },
          signal: ctrl.current.signal,
          cache: "no-store",
        });
        if (res.status === 401) { logout("Please log in again."); break; }
        if (!res.ok || !res.body) throw new Error(`stream ${res.status}`);
        opts.onState?.("open");
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buf = "";
        let ended = false;
        while (!stopped) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const block = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            let name = "message";
            let data = "";
            let id: number | null = null;
            for (const line of block.split("\n")) {
              if (line.startsWith("event:")) name = line.slice(6).trim();
              else if (line.startsWith("data:")) data += line.slice(5).trim();
              else if (line.startsWith("id:")) id = Number(line.slice(3).trim());
            }
            if (!data) continue;
            if (id !== null) lastId = id;
            let parsed: any = data;
            try {
              parsed = JSON.parse(data);
            } catch {
              /* plain text */
            }
            onEvent(name, parsed, id);
            if (name === "end") ended = true;
          }
        }
        if (ended) break;
      } catch (err) {
        if (stopped) break;
      }
      if (stopped) break;
      opts.onState?.("retrying");
      await new Promise((r) => setTimeout(r, 2000));
    }
    opts.onState?.("closed");
  }
  connect();
  return () => {
    stopped = true;
    ctrl.current.abort();
  };
}
