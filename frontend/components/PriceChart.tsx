"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "@/lib/api";
import { clock, parseTs, price, timePrefs } from "@/lib/format";

type Candle = { t: string; o: number; h: number; l: number; c: number; v: number };
export type Level = { price: number; label: string; tone?: "up" | "down" | "info" };

const INDEX_RANGES = ["1D", "5D", "1M", "6M", "1Y", "5Y"];
const OPTION_RANGES = ["1D", "5D", "1M"];

/** Candlestick chart of past prices, with range buttons, a hover read-out and optional price lines. */
export default function PriceChart({ instrumentKey, title, option = false, levels = [], initial }:
  { instrumentKey: string; title?: string; option?: boolean; levels?: Level[]; initial?: string }) {
  const ranges = option ? OPTION_RANGES : INDEX_RANGES;
  const [range, setRange] = useState(initial && ranges.includes(initial) ? initial : option ? "5D" : "6M");
  const [data, setData] = useState<{ interval: string; candles: Candle[] } | null>(null);
  const [err, setErr] = useState("");
  const [hover, setHover] = useState<number | null>(null);
  const [kind, setKind] = useState<"candle" | "line">("candle");
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(720);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(Math.max(280, el.clientWidth)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    let alive = true;
    setErr(""); setData(null); setHover(null);
    api<{ interval: string; candles: Candle[] }>(`/chart?key=${encodeURIComponent(instrumentKey)}&range=${range}${option ? "&option=true" : ""}`)
      .then((d) => alive && setData(d))
      .catch((e) => alive && setErr(e.message));
    return () => { alive = false; };
  }, [instrumentKey, range, option]);

  const H = 300, padL = 8, padR = 104, padT = 12, padB = 26;
  const cs = data?.candles || [];
  const geo = useMemo(() => {
    if (!cs.length) return null;
    const lv = levels.map((l) => l.price).filter((p) => Number.isFinite(p));
    const lows = cs.map((c) => c.l), highs = cs.map((c) => c.h);
    let lo = Math.min(...lows), hi = Math.max(...highs);
    // include price lines only if they are reasonably close, so one far target doesn't squash the chart
    for (const p of lv) if (p > lo - (hi - lo) * 0.6 && p < hi + (hi - lo) * 0.6) { lo = Math.min(lo, p); hi = Math.max(hi, p); }
    const pad = (hi - lo) * 0.06 || hi * 0.01 || 1;
    lo -= pad; hi += pad;
    const plotW = width - padL - padR, plotH = H - padT - padB;
    const step = plotW / cs.length;
    const x = (i: number) => padL + step * (i + 0.5);
    const y = (p: number) => padT + (hi - p) / (hi - lo) * plotH;
    const ticks = Array.from({ length: 5 }, (_, i) => lo + (hi - lo) * (i / 4));
    return { lo, hi, step, x, y, ticks, plotW, plotH };
  }, [cs, width, levels]);

  const intraday = data?.interval === "15m";
  const label = (t: string) => {
    const d = parseTs(t);
    if (intraday) return clock(d, false);
    const tz = timePrefs().tz;
    return d.toLocaleDateString("en-IN", { day: "numeric", month: "short", ...(range === "5Y" || range === "1Y" ? { year: "2-digit" } : {}), timeZone: tz === "device" ? undefined : tz });
  };
  const first = cs[0], last = cs[cs.length - 1];
  const chg = first && last ? (last.c / first.o - 1) * 100 : null;
  const h = hover !== null ? cs[hover] : null;

  function onMove(e: React.MouseEvent<SVGSVGElement>) {
    if (!geo) return;
    const r = e.currentTarget.getBoundingClientRect();
    const i = Math.floor((e.clientX - r.left - padL) / geo.step);
    setHover(i >= 0 && i < cs.length ? i : null);
  }

  return (
    <div className="pchart" ref={box}>
      <div className="pchart-top">
        <div>
          {title && <b>{title}</b>}
          {last && (
            <span className="small num"> {price(last.c)}{chg !== null && <span className={chg >= 0 ? "up" : "down"}> {chg >= 0 ? "+" : ""}{chg.toFixed(2)}% in {range}</span>}</span>
          )}
        </div>
        <div className="seg" role="group" aria-label="Chart range">
          {ranges.map((r) => <button key={r} type="button" className={`btn small ${r === range ? "primary" : "ghost"}`} onClick={() => setRange(r)}>{r}</button>)}
          <button type="button" className="btn small ghost" onClick={() => setKind(kind === "candle" ? "line" : "candle")}>{kind === "candle" ? "Line" : "Candles"}</button>
        </div>
      </div>
      <div className="pchart-read small num">
        {h ? <>
          {label(h.t)}{intraday ? "" : ""} · O {price(h.o)} H {price(h.h)} L {price(h.l)} C <b className={h.c >= h.o ? "up" : "down"}>{price(h.c)}</b>
          {h.v ? ` · Vol ${Math.round(h.v).toLocaleString("en-IN")}` : ""}
        </> : <span className="muted">{intraday ? "15-minute candles" : "Daily candles"}. Hover for prices.</span>}
      </div>
      {err && <p className="down small">{err}</p>}
      {!data && !err && <div className="pchart-empty small">Loading chart…</div>}
      {data && !cs.length && <div className="pchart-empty small">No candles for this range yet{option ? " (the option may be new or not traded)" : ""}.</div>}
      {geo && (
        <svg width={width} height={H} role="img" aria-label={`${title || "Price"} chart, ${range}`} onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
          {geo.ticks.map((p, i) => (
            <g key={i}>
              <line x1={padL} x2={width - padR} y1={geo.y(p)} y2={geo.y(p)} className="grid" />
              <text x={width - padR + 6} y={geo.y(p) + 4} className="axis">{axisPrice(p)}</text>
            </g>
          ))}
          {[0, Math.floor(cs.length / 3), Math.floor((2 * cs.length) / 3), cs.length - 1].filter((v, i, a) => a.indexOf(v) === i).map((i) => (
            <text key={i} x={Math.min(Math.max(geo.x(i), padL + 20), width - padR - 20)} y={H - 8} className="axis" textAnchor="middle">{label(cs[i].t)}</text>
          ))}
          {kind === "line" ? (
            <polyline fill="none" className="lineplot" points={cs.map((c, i) => `${geo.x(i)},${geo.y(c.c)}`).join(" ")} />
          ) : cs.map((c, i) => {
            const up = c.c >= c.o;
            const bw = Math.max(1, geo.step * 0.66);
            const top = geo.y(Math.max(c.o, c.c)), bot = geo.y(Math.min(c.o, c.c));
            return (
              <g key={i} className={up ? "cup" : "cdn"}>
                <line x1={geo.x(i)} x2={geo.x(i)} y1={geo.y(c.h)} y2={geo.y(c.l)} />
                <rect x={geo.x(i) - bw / 2} y={top} width={bw} height={Math.max(1, bot - top)} />
              </g>
            );
          })}
          {placeLabels(levels.filter((l) => l.price >= geo.lo && l.price <= geo.hi), geo.y, padT + 10, H - padB - 2).map((l, i) => (
            <g key={i} className={`lvl ${l.tone || "info"}`}>
              <line x1={padL} x2={width - padR} y1={geo.y(l.price)} y2={geo.y(l.price)} />
              <rect x={width - padR + 2} y={l.ly - 10} width={padR - 4} height={14} rx={3} className="lvl-tag" />
              <text x={width - padR + 6} y={l.ly + 1}>{l.label} {axisPrice(l.price)}</text>
            </g>
          ))}
          {hover !== null && <line x1={geo.x(hover)} x2={geo.x(hover)} y1={padT} y2={H - padB} className="cross" />}
        </svg>
      )}
    </div>
  );
}

function axisPrice(p: number): string {
  return p >= 10000 ? Math.round(p).toLocaleString("en-IN") : price(p);
}

/** Keep price-line labels at least 14px apart so close levels stay readable. */
function placeLabels(ls: Level[], y: (p: number) => number, top: number, bottom: number): (Level & { ly: number })[] {
  const out = ls.map((l) => ({ ...l, ly: y(l.price) })).sort((a, b) => a.ly - b.ly);
  for (let i = 0; i < out.length; i++) {
    out[i].ly = Math.max(out[i].ly, top, i ? out[i - 1].ly + 14 : top);
  }
  for (let i = out.length - 1; i >= 0; i--) {
    out[i].ly = Math.min(out[i].ly, bottom, i < out.length - 1 ? out[i + 1].ly - 14 : bottom);
  }
  return out;
}

export function ChartModal({ instrumentKey, title, option, onClose }: { instrumentKey: string; title: string; option?: boolean; onClose: () => void }) {
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  return (
    <div className="dialog-back" role="dialog" aria-modal="true" aria-label={`${title} chart`} onClick={onClose}>
      <div className="dialog chart-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="panel-title">
          <h2>{title}</h2>
          <button className="btn ghost small" onClick={onClose} aria-label="Close chart">Close</button>
        </div>
        <PriceChart instrumentKey={instrumentKey} option={option} />
      </div>
    </div>
  );
}
