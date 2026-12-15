"use client";

/**
 * The chance a trade succeeds (reaches its target before its stop), shown in the top-right corner of a trade box.
 * Green from 50%, amber from 30%, red below. Renders nothing when there is no estimate.
 */
export default function ChanceBadge({ p, stop, label = "chance of target", title, size = "md" }: {
  p?: number | null; stop?: number | null; label?: string; title?: string; size?: "sm" | "md" | "lg";
}) {
  if (p === null || p === undefined || Number.isNaN(p)) return null;
  const v = Math.max(0, Math.min(1, p));
  const tone = v >= 0.5 ? "good" : v >= 0.3 ? "fair" : "low";
  const tip = title || `Estimated chance of reaching the target before the stop: ${Math.round(v * 100)}%`
    + (stop != null ? `; chance of hitting the stop: ${Math.round(stop * 100)}%` : "") + ". An estimate from past price moves, not a promise.";
  return (
    <div className={`chance-badge ${tone} ${size}`} title={tip} aria-label={tip} role="img">
      <b className="num">{Math.round(v * 100)}%</b>
      <span>{label}</span>
      {stop != null && size !== "sm" && <span className="stop">stop {Math.round(stop * 100)}%</span>}
    </div>
  );
}
