import { useMemo } from "react";
import { useTheme } from "./theme";

/** SVG attributes can't read CSS variables, so charts get the resolved token colours for the current theme. */
export function useChartColors() {
  const { theme } = useTheme();
  return useMemo(() => {
    const s = getComputedStyle(document.documentElement);
    const v = (name: string) => `hsl(${s.getPropertyValue(name).trim()})`;
    return {
      accent: v("--accent"),
      accent2: v("--accent-2"),
      grid: v("--border"),
      text: v("--muted"),
      faint: v("--faint"),
      surface: v("--surface-3"),
      success: v("--success"),
      warning: v("--warning"),
      danger: v("--danger"),
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [theme]);
}
