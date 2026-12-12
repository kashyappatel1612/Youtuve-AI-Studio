import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

const KEY = "studio-current-project";
const Ctx = createContext<{ projectId: number | null; setProjectId: (id: number | null) => void } | null>(null);

/** The video the person is working on; studio pages open on it. Saved between visits. */
export function CurrentProjectProvider({ children }: { children: ReactNode }) {
  const [projectId, setProjectId] = useState<number | null>(() => {
    const raw = localStorage.getItem(KEY);
    const n = raw ? Number(raw) : NaN;
    return Number.isFinite(n) ? n : null;
  });
  useEffect(() => {
    if (projectId == null) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, String(projectId));
  }, [projectId]);
  return <Ctx.Provider value={{ projectId, setProjectId }}>{children}</Ctx.Provider>;
}

export function useCurrentProject() {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useCurrentProject must be used inside CurrentProjectProvider");
  return ctx;
}
