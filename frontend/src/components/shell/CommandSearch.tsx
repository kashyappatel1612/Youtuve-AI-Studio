import * as D from "@radix-ui/react-dialog";
import { useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { CornerDownLeft, Film, Search } from "lucide-react";
import { NAV_ITEMS } from "@/lib/nav";
import { useCurrentProject } from "@/lib/currentProject";
import { useProjects } from "@/lib/queries";
import { cn } from "@/lib/utils";

type Result = { key: string; label: string; sub: string; icon: React.ReactNode; run: () => void };

/** Ctrl/Cmd+K palette: jump to a page or a video. Videos come from the real project list. */
export function CommandSearch({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const navigate = useNavigate();
  const { setProjectId } = useCurrentProject();
  const [q, setQ] = useState("");
  const dq = useDeferredValue(q.trim().toLowerCase());
  const { data: projects } = useProjects();
  const [active, setActive] = useState(0);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) setQ("");
    setActive(0);
  }, [open, dq]);

  const results = useMemo<Result[]>(() => {
    const pages = NAV_ITEMS.filter((i) => !dq || i.label.toLowerCase().includes(dq) || i.description.toLowerCase().includes(dq)).map((i) => ({
      key: `p${i.path}`,
      label: i.label,
      sub: i.description,
      icon: <i.icon className="h-4 w-4" />,
      run: () => navigate(i.path),
    }));
    const vids = (projects || [])
      .filter((p) => !dq || p.title.toLowerCase().includes(dq) || String(p.id) === dq.replace("#", ""))
      .slice(0, 8)
      .map((p) => ({
        key: `v${p.id}`,
        label: p.title,
        sub: `#${p.id} · ${p.stage} · ${p.status}`,
        icon: <Film className="h-4 w-4" />,
        run: () => {
          setProjectId(p.id);
          navigate(`/library?video=${p.id}`);
        },
      }));
    return [...vids, ...pages];
  }, [dq, projects, navigate, setProjectId]);

  const choose = (r: Result | undefined) => {
    if (!r) return;
    r.run();
    onOpenChange(false);
  };

  return (
    <D.Root open={open} onOpenChange={onOpenChange}>
      <D.Portal>
        <D.Overlay className="fixed inset-0 z-50 bg-black/50 backdrop-blur-[2px] data-[state=open]:animate-fade-in" />
        <D.Content
          className="fixed left-1/2 top-[12vh] z-50 w-[calc(100vw-2rem)] max-w-xl -translate-x-1/2 overflow-hidden rounded-xl border border-border bg-surface shadow-card data-[state=open]:animate-fade-in"
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") {
              e.preventDefault();
              setActive((a) => Math.min(results.length - 1, a + 1));
            } else if (e.key === "ArrowUp") {
              e.preventDefault();
              setActive((a) => Math.max(0, a - 1));
            } else if (e.key === "Enter") {
              e.preventDefault();
              choose(results[active]);
            }
          }}
        >
          <D.Title className="sr-only">Search</D.Title>
          <D.Description className="sr-only">Search videos and pages. Use arrow keys and Enter.</D.Description>
          <div className="flex items-center gap-3 border-b border-border px-4">
            <Search className="h-4 w-4 text-muted" aria-hidden />
            <input
              autoFocus
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Search videos by title or #id, or jump to a page…"
              className="h-14 flex-1 bg-transparent text-sm text-text placeholder:text-faint focus:outline-none"
              aria-label="Search"
            />
          </div>
          <div ref={listRef} className="max-h-[50vh] overflow-y-auto p-1.5" role="listbox">
            {results.length === 0 && <p className="px-3 py-8 text-center text-sm text-muted">Nothing matches “{q}”.</p>}
            {results.map((r, i) => (
              <button
                key={r.key}
                role="option"
                aria-selected={i === active}
                onMouseEnter={() => setActive(i)}
                onClick={() => choose(r)}
                className={cn("flex w-full items-center gap-3 rounded-md px-3 py-2.5 text-left", i === active ? "bg-surface-2" : "")}
              >
                <span className={cn("text-muted", i === active && "text-accent")}>{r.icon}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm text-text">{r.label}</span>
                  <span className="block truncate text-xs text-faint">{r.sub}</span>
                </span>
                {i === active && <CornerDownLeft className="h-3.5 w-3.5 text-faint" aria-hidden />}
              </button>
            ))}
          </div>
        </D.Content>
      </D.Portal>
    </D.Root>
  );
}
