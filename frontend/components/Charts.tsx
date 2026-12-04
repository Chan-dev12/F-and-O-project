"use client";

import { useRef, useState } from "react";
import { rMult } from "@/lib/format";

/* Single-series line of cumulative R with a crosshair tooltip. One axis, recessive grid. */
export function EquityLine({ points }: { points: { at: string; r: number; cum_r: number; contract: string }[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  if (points.length < 2) return <p className="small">The equity line appears after two closed trades this week.</p>;
  const W = 640, H = 220, L = 44, R = 12, T = 12, B = 28;
  const ys = [0, ...points.map((p) => p.cum_r)];
  const lo = Math.min(...ys), hi = Math.max(...ys);
  const pad = (hi - lo) * 0.12 || 1;
  const y = (v: number) => T + (H - T - B) * (1 - (v - (lo - pad)) / (hi - lo + 2 * pad));
  const x = (i: number) => L + ((W - L - R) * i) / (points.length - 1);
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.cum_r).toFixed(1)}`).join(" ");
  const ticks = niceTicks(lo - pad, hi + pad, 4);
  function move(e: React.MouseEvent<SVGSVGElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * W;
    const i = Math.round(((px - L) / (W - L - R)) * (points.length - 1));
    setHover(Math.max(0, Math.min(points.length - 1, i)));
  }
  const h = hover !== null ? points[hover] : null;
  return (
    <div ref={box} style={{ position: "relative" }}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Cumulative R over the week's closed trades"
           onMouseMove={move} onMouseLeave={() => setHover(null)} style={{ display: "block" }}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} style={{ stroke: t === 0 ? "var(--line-2)" : "var(--line)" }} strokeWidth={1} />
            <text x={L - 8} y={y(t) + 4} textAnchor="end" fontSize="11" style={{ fill: "var(--text-3)" }}>{t > 0 ? "+" : ""}{t}R</text>
          </g>
        ))}
        <path d={path} fill="none" style={{ stroke: "var(--brand)" }} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {hover !== null && (
          <>
            <line x1={x(hover)} x2={x(hover)} y1={T} y2={H - B} style={{ stroke: "var(--line-2)" }} strokeDasharray="3 3" />
            <circle cx={x(hover)} cy={y(points[hover].cum_r)} r={4.5} style={{ fill: "var(--brand)", stroke: "var(--card)" }} strokeWidth={2} />
          </>
        )}
        <text x={L} y={H - 8} fontSize="11" style={{ fill: "var(--text-3)" }}>first trade</text>
        <text x={W - R} y={H - 8} fontSize="11" style={{ fill: "var(--text-3)" }} textAnchor="end">latest</text>
      </svg>
      {h && hover !== null && (
        <div className="tooltip" style={{ left: `${(x(hover) / W) * 100}%`, top: 0, transform: "translateX(-50%)" }}>
          <b>{rMult(h.cum_r)}</b> total, this trade {rMult(h.r)}<br />{h.contract}
        </div>
      )}
    </div>
  );
}

/* Diverging horizontal bars around zero: blue = gain, rust = loss, sign shown in the label too. */
export function RBars({ rows }: { rows: { label: string; value: number | null; n: number }[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const vals = rows.map((r) => Math.abs(r.value ?? 0));
  const max = Math.max(0.5, ...vals);
  return (
    <div role="img" aria-label="Average R per strategy">
      {rows.map((r, i) => {
        const v = r.value ?? 0;
        const w = (Math.abs(v) / max) * 50;
        return (
          <div key={r.label} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}
               style={{ display: "grid", gridTemplateColumns: "minmax(140px, 1fr) 2fr 64px", gap: 12, alignItems: "center", padding: "5px 0",
                        background: hover === i ? "var(--card-2)" : undefined }}>
            <span style={{ fontSize: 13.5 }}>{r.label} <span className="small">({r.n})</span></span>
            <span style={{ position: "relative", height: 14 }}>
              <span style={{ position: "absolute", left: "50%", top: -3, bottom: -3, width: 1, background: "var(--line-2)" }} />
              <span style={{ position: "absolute", top: 0, height: 14, borderRadius: v >= 0 ? "0 4px 4px 0" : "4px 0 0 4px",
                             left: v >= 0 ? "50%" : `${50 - w}%`, width: `${w}%`, background: v >= 0 ? "var(--gain)" : "var(--loss)" }} />
            </span>
            <span className={`num ${v > 0 ? "up" : v < 0 ? "down" : ""}`} style={{ textAlign: "right", fontSize: 13.5 }}>{rMult(r.value)}</span>
          </div>
        );
      })}
    </div>
  );
}

/* Calibration: predicted confidence vs actual win rate per bucket, against the diagonal. */
export function Calibration({ buckets }: { buckets: { bucket: string; n: number; predicted: number; actual: number }[] }) {
  const [hover, setHover] = useState<number | null>(null);
  if (!buckets.length) return <p className="small">Calibration appears once some TAKE calls have been scored.</p>;
  const S = 230, P = 38;
  const sc = (v: number) => P + (S - 2 * P) * v;
  return (
    <div style={{ position: "relative", maxWidth: 300 }}>
      <svg viewBox={`0 0 ${S} ${S}`} width="100%" role="img" aria-label="Judge confidence against actual win rate">
        {[0, 0.5, 1].map((t) => (
          <g key={t}>
            <line x1={sc(t)} x2={sc(t)} y1={P} y2={S - P} style={{ stroke: "var(--line)" }} />
            <line y1={S - sc(t)} y2={S - sc(t)} x1={P} x2={S - P} style={{ stroke: "var(--line)" }} />
            <text x={sc(t)} y={S - 10} fontSize="10" textAnchor="middle" style={{ fill: "var(--text-3)" }}>{t * 100}%</text>
            <text x={P - 6} y={S - sc(t) + 3} fontSize="10" textAnchor="end" style={{ fill: "var(--text-3)" }}>{t * 100}%</text>
          </g>
        ))}
        <line x1={sc(0)} y1={S - sc(0)} x2={sc(1)} y2={S - sc(1)} style={{ stroke: "var(--line-2)" }} strokeDasharray="4 4" />
        {buckets.map((b, i) => (
          <circle key={b.bucket} cx={sc(b.predicted)} cy={S - sc(b.actual)} r={Math.min(4 + b.n, 11)} style={{ fill: "var(--amber)", stroke: "var(--card)" }}
                  strokeWidth={2} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} />
        ))}
      </svg>
      {hover !== null && (
        <div className="tooltip" style={{ left: `${(sc(buckets[hover].predicted) / S) * 100}%`, top: `${((S - sc(buckets[hover].actual)) / S) * 100 - 22}%` }}>
          Said {Math.round(buckets[hover].predicted * 100)}%, won {Math.round(buckets[hover].actual * 100)}% ({buckets[hover].n} calls)
        </div>
      )}
      <p className="small">Dots on the dashed line mean the Judge's confidence matches reality. Below it means overconfident.</p>
    </div>
  );
}

function niceTicks(lo: number, hi: number, n: number) {
  const span = hi - lo;
  const step0 = span / n;
  const mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= step0) || step0;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(Number(v.toFixed(4)));
  if (!out.includes(0) && lo < 0 && hi > 0) out.push(0);
  return out.sort((a, b) => a - b);
}
