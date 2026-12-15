import { NavLink } from "react-router";
import { motion } from "motion/react";
import { ChevronsLeft, ChevronsRight, Plus } from "lucide-react";
import { NAV } from "@/lib/nav";
import { cn } from "@/lib/utils";
import { Tooltip } from "@/components/ui/Tooltip";
import { Logo } from "./Logo";

export function Sidebar({
  collapsed,
  onToggle,
  onNavigate,
  onNewVideo,
  mobile = false,
}: {
  collapsed: boolean;
  onToggle?: () => void;
  onNavigate?: () => void;
  onNewVideo: () => void;
  mobile?: boolean;
}) {
  const narrow = collapsed && !mobile;
  return (
    <nav aria-label="Main" className="flex h-full flex-col">
      <div className={cn("flex h-16 shrink-0 items-center gap-2.5 px-4", narrow && "justify-center px-0")}>
        <Logo compact={narrow} />
      </div>

      <div className={cn("px-3 pb-2", narrow && "px-2")}>
        <Tooltip content="New video" side="right" disabled={!narrow}>
          <button
            onClick={() => {
              onNewVideo();
              onNavigate?.();
            }}
            className={cn(
              "group flex h-10 w-full items-center gap-2 rounded-md bg-accent px-3 text-sm font-medium text-accent-fg shadow-[0_8px_24px_-12px_hsl(var(--accent))] transition hover:brightness-110",
              narrow && "justify-center px-0",
            )}
          >
            <Plus className="h-4 w-4 transition-transform group-hover:rotate-90" aria-hidden />
            {!narrow && <span>New video</span>}
            {narrow && <span className="sr-only">New video</span>}
          </button>
        </Tooltip>
      </div>

      <div className="flex-1 overflow-y-auto overflow-x-hidden px-3 pb-4">
        {NAV.map((group) => (
          <div key={group.label} className="mt-4 first:mt-2">
            {!narrow ? (
              <p className="mb-1.5 px-2.5 text-[11px] font-medium uppercase tracking-wider text-faint">{group.label}</p>
            ) : (
              <div className="mx-auto mb-2 h-px w-6 bg-border" />
            )}
            <ul className="space-y-0.5">
              {group.items.filter((item) => !item.hidden).map((item) => (
                <li key={item.path}>
                  <Tooltip content={item.label} side="right" disabled={!narrow}>
                    <NavLink
                      to={item.path}
                      end={item.path === "/"}
                      onClick={onNavigate}
                      className={({ isActive }) =>
                        cn(
                          "relative flex h-9 items-center gap-3 rounded-md px-2.5 text-sm transition-colors",
                          narrow && "justify-center px-0",
                          isActive ? "text-text" : "text-muted hover:bg-surface-2 hover:text-text",
                        )
                      }
                    >
                      {({ isActive }) => (
                        <>
                          {isActive && (
                            <motion.span
                              layoutId={mobile ? "nav-active-m" : "nav-active"}
                              className="pointer-events-none absolute inset-0 rounded-md border border-accent/25 bg-accent-soft"
                              transition={{ type: "spring", stiffness: 500, damping: 40 }}
                            />
                          )}
                          <item.icon className={cn("relative h-4 w-4 shrink-0", isActive && "text-accent")} aria-hidden />
                          {!narrow && <span className="relative truncate">{item.label}</span>}
                          {narrow && <span className="sr-only">{item.label}</span>}
                          {!narrow && item.phase && (
                            <span
                              className="relative ml-auto h-1.5 w-1.5 shrink-0 rounded-full bg-faint/60"
                              title="Being rebuilt: opens the classic version for now"
                              aria-label="classic version for now"
                            />
                          )}
                        </>
                      )}
                    </NavLink>
                  </Tooltip>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>

      {onToggle && !mobile && (
        <div className="relative z-10 border-t border-border bg-surface p-2">
          <button
            onClick={onToggle}
            className={cn(
              "flex h-9 w-full items-center gap-2 rounded-md px-2.5 text-xs text-muted transition-colors hover:bg-surface-2 hover:text-text",
              narrow && "justify-center px-0",
            )}
            aria-label={narrow ? "Expand sidebar" : "Collapse sidebar"}
          >
            {narrow ? <ChevronsRight className="h-4 w-4" /> : <ChevronsLeft className="h-4 w-4" />}
            {!narrow && "Collapse"}
          </button>
        </div>
      )}
    </nav>
  );
}
