"use client";

import { rupees } from "@/lib/format";

export type Budget = { capital: any; risk_pct: any; tolerance_pct: any; hold_days: any; target_r: any };

/** Capital, max loss, target, stretch and holding period, with live rupee counts under each box. */
export default function BudgetFields({ value, onChange, minRR = 1.8, dailyLossPct = 3, idPrefix = "b", compact = false }: {
  value: Budget;
  onChange: (k: keyof Budget, v: string) => void;
  minRR?: number;
  dailyLossPct?: number;
  idPrefix?: string;
  compact?: boolean;
}) {
  const cap = Number(value.capital) || 0;
  const risk = Number(value.risk_pct) || 0;
  const tr = Number(value.target_r) || 0;
  const tol = Number(value.tolerance_pct) || 0;
  const maxLoss = (cap * risk) / 100;
  const target = maxLoss * tr;
  const num = (v: string) => v.replace(/[^\d.]/g, "");
  const id = (k: string) => `${idPrefix}-${k}`;
  return (
    <>
      <div className="field">
        <label htmlFor={id("capital")}>Capital</label>
        <input id={id("capital")} className={`input num ${compact ? "" : "big"}`} inputMode="numeric" value={value.capital}
               onChange={(e) => onChange("capital", num(e.target.value))} />
        <span className="hint">The money you have for this trade. With the stretch, cost can go up to {rupees(cap * (1 + tol / 100))}.</span>
      </div>
      <div className="row">
        <div className="field">
          <label htmlFor={id("risk")}>Max loss per trade (%)</label>
          <input id={id("risk")} className="input num" inputMode="decimal" value={value.risk_pct} onChange={(e) => onChange("risk_pct", num(e.target.value))} />
          <span className="count loss" aria-live="polite">−{rupees(maxLoss)} <small>at the stop</small></span>
        </div>
        <div className="field">
          <label htmlFor={id("target")}>Target (× max loss)</label>
          <input id={id("target")} className="input num" inputMode="decimal" value={value.target_r} onChange={(e) => onChange("target_r", num(e.target.value))} />
          <span className="count gain" aria-live="polite">+{rupees(target)} <small>at the target</small></span>
        </div>
      </div>
      {tr > 0 && tr < minRR && <p className="error-text" style={{ marginTop: -6 }}>The risk gate needs a target of at least {minRR}× the max loss.</p>}
      <div className="row">
        <div className="field">
          <label htmlFor={id("tol")}>Cost may go over by (%)</label>
          <input id={id("tol")} className="input num" inputMode="decimal" value={value.tolerance_pct} onChange={(e) => onChange("tolerance_pct", num(e.target.value))} />
          <span className="hint">Stretches cost, never the max loss</span>
        </div>
        <div className="field">
          <label htmlFor={id("hold")}>Holding period (days)</label>
          <input id={id("hold")} className="input num" inputMode="numeric" value={value.hold_days} onChange={(e) => onChange("hold_days", num(e.target.value))} />
          <span className="hint">Exit by then if neither stop nor target hits</span>
        </div>
      </div>
      <div className="countbar" aria-live="polite">
        <span>If it fails <b className="down num">−{rupees(maxLoss)}</b></span>
        <span>If it works <b className="up num">+{rupees(target)}</b></span>
        <span>Daily lock <b className="num">−{rupees((cap * dailyLossPct) / 100)}</b></span>
      </div>
    </>
  );
}

export function budgetError(b: Budget, minRR = 1.8): string {
  if (!(Number(b.capital) > 0)) return "Enter the capital you want to use.";
  if (!(Number(b.risk_pct) > 0 && Number(b.risk_pct) <= 10)) return "Max loss per trade must be between 0.1% and 10%.";
  if (!(Number(b.target_r) >= minRR && Number(b.target_r) <= 10)) return `Target must be between ${minRR}× and 10× the max loss.`;
  if (!(Number(b.tolerance_pct) >= 0 && Number(b.tolerance_pct) <= 50)) return "Stretch must be between 0% and 50%.";
  if (!(Number(b.hold_days) >= 1 && Number(b.hold_days) <= 20)) return "Holding period must be 1 to 20 days.";
  return "";
}
