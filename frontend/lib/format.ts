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

export function when(iso?: string | null) {
  if (!iso) return "–";
  const d = new Date(iso);
  return d.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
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
