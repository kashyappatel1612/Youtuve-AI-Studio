import { animate, useInView } from "motion/react";
import { useEffect, useRef, useState } from "react";
import { useReducedMotion } from "@/lib/useReducedMotion";
import { formatCompact } from "@/lib/utils";

/** Counts up to a real value once it scrolls into view (ReactBits-style). Null renders "—". */
export function CountUp({ value, duration = 1.1 }: { value: number | null | undefined; duration?: number }) {
  const ref = useRef<HTMLSpanElement>(null);
  const inView = useInView(ref, { once: true });
  const reduced = useReducedMotion();
  const [shown, setShown] = useState<number | null>(value == null ? null : reduced ? value : 0);

  useEffect(() => {
    if (value == null) {
      setShown(null);
      return;
    }
    if (reduced || !inView) {
      if (reduced) setShown(value);
      return;
    }
    const controls = animate(0, value, {
      duration,
      ease: [0.16, 1, 0.3, 1],
      onUpdate: (v) => setShown(Math.round(v)),
    });
    return () => controls.stop();
  }, [value, inView, reduced, duration]);

  return (
    <span ref={ref} className="tabular-nums">
      {formatCompact(shown)}
    </span>
  );
}
