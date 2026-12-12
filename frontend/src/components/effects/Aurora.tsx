import { useReducedMotion } from "@/lib/useReducedMotion";
import { cn } from "@/lib/utils";

/** Soft violet/blue light behind hero areas. Pure CSS, GPU-cheap, static when motion is reduced. */
export function Aurora({ className }: { className?: string }) {
  const reduced = useReducedMotion();
  return (
    <div aria-hidden className={cn("pointer-events-none absolute inset-0 overflow-hidden", className)}>
      <div
        className={cn(
          "absolute -left-1/4 -top-1/2 h-[140%] w-[80%] rounded-full opacity-[0.22] blur-3xl dark:opacity-30",
          !reduced && "animate-[aurora_18s_ease-in-out_infinite_alternate]",
        )}
        style={{ background: "radial-gradient(closest-side, hsl(var(--accent)), transparent)" }}
      />
      <div
        className={cn(
          "absolute -right-1/4 -top-1/3 h-[120%] w-[70%] rounded-full opacity-[0.16] blur-3xl dark:opacity-25",
          !reduced && "animate-[aurora_22s_ease-in-out_infinite_alternate-reverse]",
        )}
        style={{ background: "radial-gradient(closest-side, hsl(var(--accent-2)), transparent)" }}
      />
      <div
        className="absolute inset-0 opacity-[0.35] dark:opacity-[0.5]"
        style={{
          backgroundImage:
            "linear-gradient(hsl(var(--border) / 0.5) 1px, transparent 1px), linear-gradient(90deg, hsl(var(--border) / 0.5) 1px, transparent 1px)",
          backgroundSize: "44px 44px",
          maskImage: "radial-gradient(ellipse at 30% 0%, black, transparent 70%)",
        }}
      />
      <style>{`@keyframes aurora{0%{transform:translate3d(0,0,0) scale(1)}100%{transform:translate3d(8%,6%,0) scale(1.12)}}`}</style>
    </div>
  );
}
