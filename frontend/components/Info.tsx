"use client";

import { useEffect, useId, useRef, useState } from "react";

export type InfoText = { name?: string; what?: string; use?: string; rules?: string };

/** The small (i) button: explains what a strategy or test is and when it is used. */
export default function Info({ info, label }: { info?: InfoText | null; label?: string }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLSpanElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent | KeyboardEvent) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);
  if (!info) return null;
  return (
    <span className="info" ref={ref}>
      <button type="button" aria-expanded={open} aria-controls={id} aria-label={`About ${label || info.name || "this"}`}
              onClick={() => setOpen((o) => !o)}>i</button>
      {open && (
        <span className="pop" id={id} role="note">
          {info.name && <h4>{info.name}</h4>}
          {info.what && <p><span className="k">What it is. </span>{info.what}</p>}
          {info.use && <p><span className="k">When it's used. </span>{info.use}</p>}
          {info.rules && <p><span className="k">How it's tested. </span>{info.rules}</p>}
        </span>
      )}
    </span>
  );
}

export function VerdictChip({ verdict }: { verdict: string }) {
  const cls = verdict === "working" ? "working" : verdict === "weak" ? "weak" : verdict === "not working" ? "not-working" : "thin";
  const glyph = verdict === "working" ? "✓" : verdict === "weak" ? "~" : verdict === "not working" ? "✕" : "·";
  const text = verdict === "not enough trades" ? "too few trades" : verdict;
  return (
    <span className={`chip ${cls}`}>
      <span className="glyph" aria-hidden>{glyph}</span>
      {text}
    </span>
  );
}
