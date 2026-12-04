const inr0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const inr2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export const rupees = (v?: number | null) => (v === null || v === undefined || Number.isNaN(v) ? "–" : `₹${inr0.format(v)}`);
export const price = (v?: number | null) => (v === null || v === undefined ? "–" : inr2.format(v));
export const pct = (v?: number | null, digits = 0) => (v === null || v === undefined ? "–" : `${(v * 100).toFixed(digits)}%`);
export const pctRaw = (v?: number | null, digits = 1) => (v === null || v === undefined ? "–" : `${v.toFixed(digits)}%`);
export const rMult = (v?: number | null) =>
  v === null || v === undefined ? "–" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(2)}R`;
export const signed = (v?: number | null, digits = 2) =>
  v === null || v === undefined ? "–" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(digits)}`;

// ---- time display (user can change these under Settings → Time and clock)
export type TimePrefs = { tz: string; hour12: boolean };
export const TIME_DEFAULTS: TimePrefs = { tz: "Asia/Kolkata", hour12: true };

export function timePrefs(): TimePrefs {
  try {
    const raw = JSON.parse(localStorage.getItem("desk.time") || "null");
    return { ...TIME_DEFAULTS, ...(raw || {}) };
  } catch {
    return TIME_DEFAULTS;
  }
}

export function saveTimePrefs(p: TimePrefs) {
  try { localStorage.setItem("desk.time", JSON.stringify(p)); } catch {}
}

/** Server timestamps without an offset are UTC: parse them as UTC, not as the browser's local time. */
export function parseTs(iso: string): Date {
  const hasTime = /T\d/.test(iso) || / \d{2}:/.test(iso);
  const hasZone = /([zZ]|[+-]\d{2}:?\d{2})$/.test(iso.trim());
  return new Date(hasTime && !hasZone ? iso.trim().replace(" ", "T") + "Z" : iso);
}

function fmt(d: Date, opts: Intl.DateTimeFormatOptions): string {
  const p = timePrefs();
  const tz = p.tz === "device" ? undefined : p.tz;
  try {
    return d.toLocaleString("en-IN", { ...opts, timeZone: tz, hour12: p.hour12 });
  } catch {
    return d.toLocaleString("en-IN", { ...opts, timeZone: "Asia/Kolkata", hour12: p.hour12 });
  }
}

export function when(iso?: string | null) {
  if (!iso) return "–";
  const d = parseTs(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return fmt(d, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function clock(iso?: string | Date | null, seconds = true) {
  if (!iso) return "–";
  const d = iso instanceof Date ? iso : parseTs(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return fmt(d, { hour: "2-digit", minute: "2-digit", ...(seconds ? { second: "2-digit" } : {}) });
}

export function strategyLabel(s?: string | null) {
  return (
    {
      BUY_CE: "Buy call",
      BUY_PE: "Buy put",
      LONG_FUT: "Long future",
      SHORT_FUT: "Short future",
      BUY_STOCK: "Buy stock",
      BULL_CALL_SPREAD: "Bull call spread",
      BEAR_PUT_SPREAD: "Bear put spread",
      BULL_PUT_SPREAD: "Bull put spread (credit)",
      BEAR_CALL_SPREAD: "Bear call spread (credit)",
    } as Record<string, string>
  )[s || ""] || s || "–";
}

export function setupLabel(id?: string | null) {
  if (!id) return "–";
  const [, name, dir] = id.split(".");
  const names: Record<string, string> = {
    ema_cross: "EMA 20/50 crossover",
    breakout_20d: "20-day breakout",
    rsi_reversal: "RSI reversal",
    macd_trend: "MACD with trend filter",
    supertrend_flip: "Supertrend flip",
    squeeze_breakout: "Bollinger squeeze breakout",
    chart_patterns: "Classic chart patterns",
    candle_patterns: "Reversal candles",
    pattern_match: "Look-alike past charts",
  };
  return `${names[name] || name} (${dir})`;
}

export const compact = (v?: number | null) => {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const a = Math.abs(v);
  const sign = v < 0 ? "−" : "";
  if (a >= 1e7) return `${sign}₹${(a / 1e7).toFixed(2)} Cr`;
  if (a >= 1e5) return `${sign}₹${(a / 1e5).toFixed(2)} L`;
  return `${sign}₹${inr0.format(a)}`;
};
export const pnlClass = (v?: number | null) => (v === null || v === undefined || v === 0 ? "" : v > 0 ? "up" : "down");
export const signedRupees = (v?: number | null) =>
  v === null || v === undefined ? "–" : `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${inr0.format(Math.abs(v))}`;
/** +1 for trades that profit when the price rises; -1 for short futures and credit spreads (their price must fall). */
export const strategySign = (s?: string | null) => (s === "SHORT_FUT" || s === "BULL_PUT_SPREAD" || s === "BEAR_CALL_SPREAD" ? -1 : 1);
