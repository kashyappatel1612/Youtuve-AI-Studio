import type { HTMLAttributes } from "react";
import { cn } from "@/lib/utils";

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";

const tones: Record<Tone, string> = {
  neutral: "bg-surface-3 text-muted border-border",
  accent: "bg-accent-soft text-accent border-accent/25",
  success: "bg-success/12 text-success border-success/25",
  warning: "bg-warning/12 text-warning border-warning/25",
  danger: "bg-danger/12 text-danger border-danger/25",
  info: "bg-info/12 text-info border-info/25",
};

export function Badge({ tone = "neutral", className, ...props }: HTMLAttributes<HTMLSpanElement> & { tone?: Tone }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-medium leading-4",
        tones[tone],
        className,
      )}
      {...props}
    />
  );
}

/** Colour for a workflow status string from the backend. */
export function toneForStatus(status: string, published = false): Tone {
  const s = status.toLowerCase();
  if (published || s.startsWith("uploaded") || s.startsWith("published") || s === "approved") return "success";
  if (s.startsWith("blocked") || s.startsWith("failed") || s.startsWith("rejected")) return "danger";
  if (s.includes("pending") || s.includes("waiting")) return "warning";
  if (s.includes("progress") || s.includes("running") || s.includes("queued")) return "info";
  return "neutral";
}
