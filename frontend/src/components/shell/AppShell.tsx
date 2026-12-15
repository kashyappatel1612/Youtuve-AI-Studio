import * as D from "@radix-ui/react-dialog";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";
import { Outlet, useLocation, useNavigate } from "react-router";
import { findNav } from "@/lib/nav";
import { useReducedMotion } from "@/lib/useReducedMotion";
import { cn } from "@/lib/utils";
import { CommandSearch } from "./CommandSearch";
import { NewVideoDialog } from "./NewVideoDialog";
import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";

const COLLAPSE_KEY = "studio-sidebar-collapsed";

/** openNewVideo goes to Autopilot; openStepByStep is the older dialog that sends the topic to Approval Center. */
export type ShellContext = { openNewVideo: () => void; openStepByStep: () => void };

export function AppShell() {
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem(COLLAPSE_KEY) === "1");
  const [mobileOpen, setMobileOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [newOpen, setNewOpen] = useState(false);
  const location = useLocation();
  const reduced = useReducedMotion();

  useEffect(() => localStorage.setItem(COLLAPSE_KEY, collapsed ? "1" : "0"), [collapsed]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    const nav = findNav(location.pathname);
    document.title = nav ? `${nav.label} · YouTube AI Studio` : "YouTube AI Studio";
  }, [location.pathname]);

  const navigate = useNavigate();
  const openNewVideo = () => navigate("/make");
  const openStepByStep = () => setNewOpen(true);

  return (
    <div className="flex h-full">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[60] focus:rounded-md focus:bg-accent focus:px-3 focus:py-2 focus:text-accent-fg">
        Skip to content
      </a>

      <aside
        className={cn(
          "hidden shrink-0 border-r border-border bg-bg-subtle transition-[width] duration-300 ease-out lg:block",
          collapsed ? "w-[68px]" : "w-64",
        )}
      >
        <Sidebar collapsed={collapsed} onToggle={() => setCollapsed((c) => !c)} onNewVideo={openNewVideo} />
      </aside>

      <D.Root open={mobileOpen} onOpenChange={setMobileOpen}>
        <D.Portal>
          <D.Overlay className="fixed inset-0 z-40 bg-black/50 data-[state=open]:animate-fade-in lg:hidden" />
          <D.Content className="fixed inset-y-0 left-0 z-50 w-72 max-w-[85vw] border-r border-border bg-bg-subtle shadow-card data-[state=open]:animate-[slide-in_0.25s_ease-out] lg:hidden">
            <D.Title className="sr-only">Navigation</D.Title>
            <D.Description className="sr-only">Studio pages</D.Description>
            <Sidebar collapsed={false} mobile onNavigate={() => setMobileOpen(false)} onNewVideo={openNewVideo} />
          </D.Content>
        </D.Portal>
      </D.Root>
      <style>{`@keyframes slide-in{from{transform:translateX(-100%)}to{transform:none}}`}</style>

      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar onOpenSearch={() => setSearchOpen(true)} onOpenMobileNav={() => setMobileOpen(true)} />
        <main id="main" className="min-w-0 flex-1 overflow-y-auto overflow-x-hidden">
          <AnimatePresence mode="wait" initial={false}>
            <motion.div
              key={location.pathname}
              initial={reduced ? false : { opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={reduced ? undefined : { opacity: 0, y: -4 }}
              transition={{ duration: 0.2, ease: "easeOut" }}
              className="mx-auto w-full max-w-[1400px] px-4 py-6 sm:px-6 lg:px-8 lg:py-8"
            >
              <Outlet context={{ openNewVideo, openStepByStep } satisfies ShellContext} />
            </motion.div>
          </AnimatePresence>
        </main>
      </div>

      <CommandSearch open={searchOpen} onOpenChange={setSearchOpen} />
      <NewVideoDialog open={newOpen} onOpenChange={setNewOpen} />
    </div>
  );
}
