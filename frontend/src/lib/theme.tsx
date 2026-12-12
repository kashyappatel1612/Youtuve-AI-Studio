import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

type Theme = "dark" | "light";
const KEY = "studio-theme";
const ThemeCtx = createContext<{ theme: Theme; toggle: () => void; setTheme: (t: Theme) => void } | null>(null);

function initialTheme(): Theme {
  const attr = document.documentElement.dataset.theme;
  return attr === "light" ? "light" : "dark";
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setThemeState] = useState<Theme>(initialTheme);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem(KEY, theme);
    } catch {
      /* private mode: theme just won't persist */
    }
  }, [theme]);

  // Apply the attribute before React re-renders, so components that read CSS colours
  // (charts) see the new theme on the same render.
  const apply = (t: Theme) => {
    document.documentElement.dataset.theme = t;
    return t;
  };
  const setTheme = useCallback((t: Theme) => setThemeState(apply(t)), []);
  const toggle = useCallback(() => setThemeState((t) => apply(t === "dark" ? "light" : "dark")), []);
  return <ThemeCtx.Provider value={{ theme, toggle, setTheme }}>{children}</ThemeCtx.Provider>;
}

export function useTheme() {
  const ctx = useContext(ThemeCtx);
  if (!ctx) throw new Error("useTheme must be used inside ThemeProvider");
  return ctx;
}
