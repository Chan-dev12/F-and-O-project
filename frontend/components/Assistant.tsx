"use client";

import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { API_URL, getKey } from "@/lib/api";
import { useDesk } from "./Shell";
import { Chat, Close, Send, Spark } from "./Icons";

type Msg = { role: "user" | "assistant"; content: string; error?: boolean };

const STARTERS = [
  "How is my account doing today?",
  "Explain the last verdict simply",
  "What is my biggest risk right now?",
  "Explain a bull put spread",
];

/** Floating Gemini assistant: the round button at the bottom right opens a chat panel on every page. */
export default function Assistant() {
  const { health, runId } = useDesk();
  const path = usePathname();
  const [open, setOpen] = useState(false);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const body = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const abort = useRef<AbortController | null>(null);

  useEffect(() => {
    try {
      const saved = sessionStorage.getItem("desk.chat");
      if (saved) setMsgs(JSON.parse(saved));
    } catch { /* ignore */ }
  }, []);
  useEffect(() => {
    try { sessionStorage.setItem("desk.chat", JSON.stringify(msgs.slice(-30))); } catch { /* ignore */ }
    body.current?.scrollTo({ top: body.current.scrollHeight });
  }, [msgs]);
  useEffect(() => { if (open) input.current?.focus(); }, [open]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, []);

  async function send(q: string) {
    const question = q.trim();
    if (!question || busy) return;
    const history: Msg[] = [...msgs.filter((m) => !m.error), { role: "user", content: question }];
    setMsgs([...history, { role: "assistant", content: "" }]);
    setText("");
    setBusy(true);
    const ctrl = new AbortController();
    abort.current = ctrl;
    const append = (t: string, reset = false) =>
      setMsgs((m) => {
        const copy = [...m];
        const last = copy[copy.length - 1];
        copy[copy.length - 1] = { ...last, content: reset ? "" : last.content + t };
        return copy;
      });
    try {
      const res = await fetch(`${API_URL}/assistant/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-App-Key": getKey(), Accept: "text/event-stream" },
        body: JSON.stringify({ messages: history.slice(-12).map(({ role, content }) => ({ role, content: content.slice(0, 2000) })),
                               page: path, run_id: runId }),
        signal: ctrl.signal,
      });
      if (!res.ok || !res.body) throw new Error(res.status === 401 ? "The app key is missing or wrong (Settings)." : `Error ${res.status}`);
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const block = buf.slice(0, i);
          buf = buf.slice(i + 2);
          const ev = block.match(/^event: (.*)$/m)?.[1];
          const data = block.match(/^data: (.*)$/m)?.[1];
          if (!ev || !data) continue;
          const p = JSON.parse(data);
          if (ev === "token") append(p.text || "");
          else if (ev === "token_reset") append("", true);
          else if (ev === "error") throw new Error(p.message);
        }
      }
    } catch (e: any) {
      if (e.name !== "AbortError")
        setMsgs((m) => [...m.slice(0, -1), ...(m[m.length - 1]?.content ? [m[m.length - 1]] : []), { role: "assistant", content: e.message, error: true }]);
    } finally {
      setBusy(false);
      abort.current = null;
    }
  }

  return (
    <>
      {open && (
        <section className="chat" role="dialog" aria-label="Assistant">
          <div className="chat-head">
            <span className="av"><Spark /></span>
            <div>
              <b>Assistant</b>
              <span>{health?.llm_mode === "gemini" ? "Gemini · reads your live app data" : "Offline · add a Gemini key for real answers"}</span>
            </div>
            {msgs.length > 0 && <button type="button" className="btn ghost small" onClick={() => { abort.current?.abort(); setMsgs([]); }}>Clear</button>}
            <button type="button" className="icon-btn" style={{ marginLeft: msgs.length ? 0 : "auto" }} onClick={() => setOpen(false)} aria-label="Close assistant">
              <Close size={16} />
            </button>
          </div>
          <div className="chat-body" ref={body} aria-live="polite">
            {msgs.length === 0 && (
              <div className="bubble bot">
                Hi! Ask me about your account, open trades, the latest debate, or any F&amp;O idea. I use your live app data and I
                can explain, check and compare. I never place orders.
              </div>
            )}
            {msgs.map((m, i) => (
              <div key={i} className={`bubble ${m.error ? "err" : m.role === "user" ? "me" : "bot"} ${busy && i === msgs.length - 1 ? "caret" : ""}`}>
                {m.content || (busy && i === msgs.length - 1 ? "" : "–")}
              </div>
            ))}
          </div>
          {msgs.length === 0 && (
            <div className="chat-sugg">
              {STARTERS.map((s) => <button key={s} type="button" onClick={() => send(s)}>{s}</button>)}
            </div>
          )}
          <form className="chat-foot" onSubmit={(e) => { e.preventDefault(); send(text); }}>
            <input ref={input} className="input" value={text} onChange={(e) => setText(e.target.value)} maxLength={2000}
                   placeholder="Ask anything… (English or Tamil)" aria-label="Message" />
            <button className="btn primary" disabled={busy || !text.trim()} aria-label="Send"><Send size={16} /></button>
          </form>
          <div className="chat-note">Information only, not investment advice. Markets can't be predicted.</div>
        </section>
      )}
      <button type="button" className="fab" onClick={() => setOpen((o) => !o)} aria-label={open ? "Close assistant" : "Open assistant"} aria-expanded={open}>
        {open ? <Close size={24} /> : <Chat />}
      </button>
    </>
  );
}
