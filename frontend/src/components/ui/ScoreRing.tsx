import { motion } from "motion/react";
import { useReducedMotion } from "@/lib/useReducedMotion";
import { cn } from "@/lib/utils";

/** A score out of `max` as a ring. `null` shows a dash: no score is never drawn as zero. */
export function ScoreRing({
  value,
  max = 10,
  size = 48,
  label,
  className,
}: {
  value: number | null | undefined;
  max?: number;
  size?: number;
  label?: string;
  className?: string;
}) {
  const reduced = useReducedMotion();
  const has = typeof value === "number" && Number.isFinite(value);
  const pct = has ? Math.max(0, Math.min(1, (value as number) / max)) : 0;
  const stroke = 4;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const tone = !has ? "text-faint" : pct >= 0.7 ? "text-success" : pct >= 0.5 ? "text-warning" : "text-danger";
  const shown = has ? (max === 100 ? Math.round(value as number) : (value as number).toFixed(1).replace(/\.0$/, "")) : "—";
  return (
    <div
      className={cn("relative inline-grid shrink-0 place-items-center", className)}
      style={{ width: size, height: size }}
      role="img"
      aria-label={label ? `${label}: ${has ? `${shown} out of ${max}` : "not scored"}` : undefined}
    >
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth={stroke} className="stroke-surface-3" />
        {has && (
          <motion.circle
            cx={size / 2}
            cy={size / 2}
            r={r}
            fill="none"
            strokeWidth={stroke}
            strokeLinecap="round"
            className={cn("stroke-current", tone)}
            strokeDasharray={c}
            initial={{ strokeDashoffset: reduced ? c * (1 - pct) : c }}
            animate={{ strokeDashoffset: c * (1 - pct) }}
            transition={{ duration: reduced ? 0 : 0.9, ease: "easeOut" }}
          />
        )}
      </svg>
      <span className={cn("absolute text-xs font-semibold tabular-nums", has ? "text-text" : "text-faint")}>{shown}</span>
    </div>
  );
}

/** One labelled 0-10 bar, for sub-scores. */
export function ScoreBar({ label, value, hint }: { label: string; value: number | null | undefined; hint?: string }) {
  const has = typeof value === "number";
  const pct = has ? Math.max(0, Math.min(100, (value as number) * 10)) : 0;
  return (
    <div title={hint}>
      <div className="mb-1 flex items-baseline justify-between text-xs">
        <span className="text-muted">{label}</span>
        <span className="font-medium tabular-nums text-text">{has ? `${(value as number).toFixed(1).replace(/\.0$/, "")}/10` : "—"}</span>
      </div>
      <div className="h-1.5 overflow-hidden rounded-full bg-surface-3">
        <div className="h-full rounded-full bg-accent transition-[width] duration-700" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}
