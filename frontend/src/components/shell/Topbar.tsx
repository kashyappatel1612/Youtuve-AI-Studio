import * as Popover from "@radix-ui/react-popover";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Bell, Check, ChevronDown, ExternalLink, Menu as MenuIcon, Moon, Search, Settings, Sun, User, MonitorPlay } from "lucide-react";
import { useNavigate } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useCurrentProject } from "@/lib/currentProject";
import { useMeta, useNotifications, useProjects, useStatus } from "@/lib/queries";
import { useTheme } from "@/lib/theme";
import { cn, timeAgo } from "@/lib/utils";
import { Badge, toneForStatus } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Menu, MenuContent, MenuItem, MenuLabel, MenuSeparator, MenuTrigger } from "@/components/ui/Menu";
import { Skeleton } from "@/components/ui/Skeleton";
import { Tooltip } from "@/components/ui/Tooltip";

export function Topbar({ onOpenSearch, onOpenMobileNav }: { onOpenSearch: () => void; onOpenMobileNav: () => void }) {
  return (
    <header className="sticky top-0 z-30 flex h-16 shrink-0 items-center gap-2 border-b border-border bg-bg/80 px-3 backdrop-blur-md sm:gap-3 sm:px-5">
      <Button variant="ghost" size="icon" className="lg:hidden" onClick={onOpenMobileNav} aria-label="Open menu">
        <MenuIcon className="h-5 w-5" />
      </Button>

      <button
        onClick={onOpenSearch}
        className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-md border border-border bg-surface px-3 text-sm text-faint transition-colors hover:border-border-strong hover:text-muted sm:max-w-sm"
        aria-label="Search videos and pages"
      >
        <Search className="h-4 w-4 shrink-0" aria-hidden />
        <span className="truncate">Search videos and pages…</span>
        <kbd className="ml-auto hidden rounded border border-border bg-surface-2 px-1.5 text-[10px] font-medium text-muted sm:inline">Ctrl K</kbd>
      </button>

      <div className="ml-auto flex items-center gap-1 sm:gap-2">
        <ProjectSelector />
        <ChannelStatus />
        <Notifications />
        <ThemeToggle />
        <ProfileMenu />
      </div>
    </header>
  );
}

function ProjectSelector() {
  const { projectId, setProjectId } = useCurrentProject();
  const { data, isLoading } = useProjects();
  const current = data?.find((p) => p.id === projectId);
  return (
    <Popover.Root>
      <Popover.Trigger asChild>
        <button className="hidden h-9 max-w-56 items-center gap-2 rounded-md border border-border bg-surface px-3 text-sm text-text transition-colors hover:border-border-strong md:flex">
          <span className="text-xs text-faint">Video</span>
          <span className="truncate">{current ? current.title : "Choose a video"}</span>
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted" aria-hidden />
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align="end" sideOffset={8} className="z-50 w-80 rounded-md border border-border bg-surface p-1 shadow-card data-[state=open]:animate-fade-in">
          <p className="px-2.5 py-2 text-[11px] font-medium uppercase tracking-wide text-faint">Current video</p>
          <div className="max-h-80 overflow-y-auto">
            {isLoading && <Skeleton className="m-2 h-10" />}
            {data?.length === 0 && <p className="px-2.5 py-3 text-sm text-muted">No videos yet.</p>}
            {data?.map((p) => (
              <Popover.Close asChild key={p.id}>
                <button
                  onClick={() => setProjectId(p.id)}
                  className="flex w-full items-center gap-2 rounded-sm px-2.5 py-2 text-left text-sm hover:bg-surface-2"
                >
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-text">{p.title}</span>
                    <span className="block text-xs text-faint">
                      #{p.id} · {p.stage}
                    </span>
                  </span>
                  {p.id === projectId && <Check className="h-4 w-4 text-accent" aria-hidden />}
                </button>
              </Popover.Close>
            ))}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

function ChannelStatus() {
  const { data } = useStatus();
  const yt = data?.youtube;
  const connected = !!yt?.connected;
  const label = !data
    ? "Checking YouTube…"
    : connected
      ? `YouTube connected${yt?.channel_title ? `: ${yt.channel_title}` : ""}${yt?.quota_blocked_until ? " (daily quota used up)" : ""}`
      : yt?.client_secrets_found
        ? "YouTube not connected. Connect it in Publishing Center."
        : "YouTube sign-in file missing (see Settings).";
  return (
    <Tooltip content={label}>
      <div
        className="hidden h-9 items-center gap-2 rounded-md border border-border bg-surface px-2.5 text-xs text-muted sm:flex"
        aria-label={label}
        role="status"
      >
        <MonitorPlay className="h-4 w-4" aria-hidden />
        <span className={cn("h-2 w-2 rounded-full", !data ? "bg-faint" : connected ? (yt?.quota_blocked_until ? "bg-warning" : "bg-success") : "bg-danger")} />
        <span className="hidden xl:inline">{!data ? "Checking…" : connected ? "Connected" : "Not connected"}</span>
      </div>
    </Tooltip>
  );
}

function Notifications() {
  const qc = useQueryClient();
  const { data: status } = useStatus();
  const { data, isLoading, refetch } = useNotifications();
  const unread = status?.unread_notifications ?? 0;
  const markAll = useMutation({
    mutationFn: api.markAllRead,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["notifications"] });
      qc.invalidateQueries({ queryKey: ["status"] });
      toast.success("All notifications marked as read");
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <Popover.Root onOpenChange={(o) => o && refetch()}>
      <Popover.Trigger asChild>
        <Button variant="ghost" size="icon" className="relative" aria-label={`Notifications${unread ? `, ${unread} unread` : ""}`}>
          <Bell className="h-[18px] w-[18px]" />
          {unread > 0 && (
            <span className="absolute right-1.5 top-1.5 grid h-4 min-w-4 place-items-center rounded-full bg-accent px-1 text-[10px] font-semibold text-accent-fg">
              {unread > 9 ? "9+" : unread}
            </span>
          )}
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align="end" sideOffset={8} className="z-50 w-[22rem] max-w-[calc(100vw-1.5rem)] rounded-md border border-border bg-surface shadow-card data-[state=open]:animate-fade-in">
          <div className="flex items-center justify-between border-b border-border px-4 py-3">
            <p className="text-sm font-semibold">Notifications</p>
            <Button size="sm" variant="ghost" onClick={() => markAll.mutate()} disabled={!unread} loading={markAll.isPending}>
              Mark all read
            </Button>
          </div>
          <div className="max-h-96 overflow-y-auto p-1">
            {isLoading && <Skeleton className="m-2 h-14" />}
            {data?.length === 0 && <p className="px-3 py-8 text-center text-sm text-muted">You're all caught up.</p>}
            {data?.map((n) => (
              <div key={n.id} className={cn("rounded-sm px-3 py-2.5", !n.is_read && "bg-accent-soft/60")}>
                <div className="flex items-start gap-2">
                  <span className={cn("mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full", n.is_read ? "bg-transparent" : "bg-accent")} />
                  <div className="min-w-0">
                    <p className="text-sm text-text">{n.title}</p>
                    {n.message && <p className="mt-0.5 line-clamp-2 text-xs text-muted">{n.message}</p>}
                    <p className="mt-1 text-[11px] text-faint">{timeAgo(n.created_at)}</p>
                  </div>
                </div>
              </div>
            ))}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

function ThemeToggle() {
  const { theme, toggle } = useTheme();
  const next = theme === "dark" ? "light" : "dark";
  return (
    <Tooltip content={`Switch to ${next} theme`}>
      <Button variant="ghost" size="icon" onClick={toggle} aria-label={`Switch to ${next} theme`}>
        {theme === "dark" ? <Sun className="h-[18px] w-[18px]" /> : <Moon className="h-[18px] w-[18px]" />}
      </Button>
    </Tooltip>
  );
}

function ProfileMenu() {
  const navigate = useNavigate();
  const { data: meta } = useMeta();
  const { data: status } = useStatus();
  return (
    <Menu>
      <MenuTrigger asChild>
        <button
          className="grid h-9 w-9 place-items-center rounded-full border border-border bg-gradient-to-br from-accent/30 to-accent-2/30 text-text transition hover:border-border-strong"
          aria-label="Profile menu"
        >
          <User className="h-4 w-4" aria-hidden />
        </button>
      </MenuTrigger>
      <MenuContent>
        <MenuLabel>Local studio</MenuLabel>
        <div className="px-2.5 pb-2 text-xs text-muted">
          {status?.youtube.channel_title || (status?.youtube.connected ? "YouTube connected" : "YouTube not connected")}
        </div>
        <MenuSeparator />
        <MenuItem onSelect={() => navigate("/settings")}>
          <Settings className="h-4 w-4 text-muted" /> Settings
        </MenuItem>
        <MenuItem onSelect={() => window.open(meta?.classic_studio_url || "http://localhost:8501", "_blank", "noopener")}>
          <ExternalLink className="h-4 w-4 text-muted" /> Open classic studio
        </MenuItem>
        <MenuItem onSelect={() => window.open("/api/docs", "_blank", "noopener")}>
          <ExternalLink className="h-4 w-4 text-muted" /> API reference
        </MenuItem>
        {status && status.jobs.running + status.jobs.queued > 0 && (
          <>
            <MenuSeparator />
            <div className="flex items-center justify-between px-2.5 py-2 text-xs text-muted">
              Background jobs
              <Badge tone={toneForStatus("running")}>
                {status.jobs.running} running · {status.jobs.queued} queued
              </Badge>
            </div>
          </>
        )}
      </MenuContent>
    </Menu>
  );
}
