import { ExternalLink, Film, LayoutGrid, List, Plus, Search, X } from "lucide-react";
import { useMemo, useState } from "react";
import { useOutletContext, useSearchParams } from "react-router";
import { useCurrentProject } from "@/lib/currentProject";
import { useMeta, useProjects } from "@/lib/queries";
import type { Project } from "@/lib/types";
import { cn, formatDuration, timeAgo } from "@/lib/utils";
import { Badge, toneForStatus } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dialog, DialogContent } from "@/components/ui/Dialog";
import { Input, Segmented } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Progress } from "@/components/ui/Progress";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import type { ShellContext } from "@/components/shell/AppShell";

type Fmt = "" | "short" | "long";
type StatusFilter = "all" | "production" | "approval" | "published" | "attention";

const STATUS_FILTERS: { value: StatusFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "approval", label: "Waiting for you" },
  { value: "production", label: "In production" },
  { value: "published", label: "Published" },
  { value: "attention", label: "Needs attention" },
];

function matchesStatus(p: Project, f: StatusFilter) {
  const s = p.status.toLowerCase();
  if (f === "all") return true;
  if (f === "published") return p.published;
  if (f === "approval") return s.includes("pending approval");
  if (f === "attention") return s.startsWith("blocked") || s.startsWith("failed") || !!p.last_error;
  return !p.published && !s.includes("pending approval") && !["Research", "Topic Approval"].includes(p.stage);
}

export default function LibraryPage() {
  const { openNewVideo } = useOutletContext<ShellContext>();
  const [params, setParams] = useSearchParams();
  const [q, setQ] = useState("");
  const [fmt, setFmt] = useState<Fmt>("");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [view, setView] = useState<"grid" | "list">(() => (localStorage.getItem("studio-library-view") as "grid" | "list") || "grid");
  const [archived, setArchived] = useState(false);
  const { data, isLoading, error, refetch } = useProjects({ include_archived: archived });

  const items = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (data || []).filter(
      (p) =>
        (!fmt || p.format === fmt) &&
        matchesStatus(p, status) &&
        (!needle || p.title.toLowerCase().includes(needle) || p.seo_title.toLowerCase().includes(needle) || `#${p.id}` === needle),
    );
  }, [data, q, fmt, status]);

  const selectedId = Number(params.get("video")) || null;
  const selected = data?.find((p) => p.id === selectedId) || null;

  const setV = (v: "grid" | "list") => {
    setView(v);
    localStorage.setItem("studio-library-view", v);
  };

  return (
    <div>
      <PageHeader
        title="Content Library"
        description="Every video in the studio, where it is in production and its finished files."
        actions={
          <Button variant="primary" onClick={openNewVideo}>
            <Plus className="h-4 w-4" aria-hidden /> New video
          </Button>
        }
      />

      <Card className="mb-5 p-3">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint" aria-hidden />
            <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by title or #id" className="pl-9" aria-label="Search videos" />
          </div>
          <div className="w-full lg:w-80">
            <Segmented<Fmt>
              name="lib-fmt"
              value={fmt}
              onChange={setFmt}
              options={[
                { value: "", label: "All" },
                { value: "short", label: "Shorts" },
                { value: "long", label: "Long-form" },
              ]}
            />
          </div>
          <div className="flex items-center gap-1 rounded-md border border-border bg-bg-subtle p-1" role="group" aria-label="View">
            <Button size="icon" variant={view === "grid" ? "secondary" : "ghost"} className="h-8 w-8" onClick={() => setV("grid")} aria-label="Grid view" aria-pressed={view === "grid"}>
              <LayoutGrid className="h-4 w-4" />
            </Button>
            <Button size="icon" variant={view === "list" ? "secondary" : "ghost"} className="h-8 w-8" onClick={() => setV("list")} aria-label="List view" aria-pressed={view === "list"}>
              <List className="h-4 w-4" />
            </Button>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          {STATUS_FILTERS.map((f) => (
            <button
              key={f.value}
              onClick={() => setStatus(f.value)}
              aria-pressed={status === f.value}
              className={cn(
                "rounded-full border px-3 py-1 text-xs transition-colors",
                status === f.value ? "border-accent/40 bg-accent-soft text-accent" : "border-border text-muted hover:text-text",
              )}
            >
              {f.label}
            </button>
          ))}
          <label className="ml-auto flex cursor-pointer items-center gap-2 text-xs text-muted">
            <input type="checkbox" checked={archived} onChange={(e) => setArchived(e.target.checked)} className="accent-[hsl(var(--accent))]" />
            Show archived
          </label>
        </div>
      </Card>

      {error ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
          {Array.from({ length: 10 }).map((_, i) => (
            <Skeleton key={i} className="aspect-[4/5]" />
          ))}
        </div>
      ) : items.length === 0 ? (
        <Card>
          <EmptyState
            icon={<Film className="h-5 w-5" />}
            title={data?.length ? "No videos match these filters" : "No videos yet"}
            description={data?.length ? "Try a different search or filter." : "Create your first video and it will appear here."}
            action={
              data?.length ? (
                <Button
                  size="sm"
                  onClick={() => {
                    setQ("");
                    setFmt("");
                    setStatus("all");
                  }}
                >
                  Clear filters
                </Button>
              ) : (
                <Button variant="primary" onClick={openNewVideo}>
                  Create new video
                </Button>
              )
            }
          />
        </Card>
      ) : view === "grid" ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
          {items.map((p) => (
            <GridCard key={p.id} p={p} onOpen={() => setParams({ video: String(p.id) })} />
          ))}
        </div>
      ) : (
        <Card className="overflow-hidden">
          <ul className="divide-y divide-border">
            {items.map((p) => (
              <li key={p.id}>
                <button onClick={() => setParams({ video: String(p.id) })} className="flex w-full items-center gap-4 px-4 py-3 text-left transition-colors hover:bg-surface-2">
                  <Thumb p={p} className="h-12 w-20 shrink-0" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{p.seo_title || p.title}</span>
                    <span className="block truncate text-xs text-faint">
                      #{p.id} · {p.category} · {p.format === "short" ? "Short" : "Long-form"} · updated {timeAgo(p.updated_at)}
                    </span>
                  </span>
                  <span className="hidden w-40 md:block">
                    <Progress value={p.progress} tone={p.published ? "success" : "accent"} />
                    <span className="mt-1 block text-[11px] text-faint">{p.stage}</span>
                  </span>
                  <Badge tone={toneForStatus(p.status, p.published)}>{p.published ? "Published" : p.status}</Badge>
                </button>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <VideoDetail project={selected} onClose={() => setParams({})} />
    </div>
  );
}

function Thumb({ p, className }: { p: Project; className?: string }) {
  return (
    <div className={cn("relative overflow-hidden rounded-md border border-border bg-bg-subtle", className)}>
      {p.thumbnail_url ? (
        <img src={p.thumbnail_url} alt="" loading="lazy" className="h-full w-full object-cover" />
      ) : (
        <div className="grid h-full place-items-center text-faint">
          <Film className="h-5 w-5" aria-hidden />
        </div>
      )}
    </div>
  );
}

function GridCard({ p, onOpen }: { p: Project; onOpen: () => void }) {
  return (
    <button onClick={onOpen} className="group card-hover rounded-lg border border-border bg-surface p-2 text-left shadow-card">
      <div className="relative">
        <Thumb p={p} className="aspect-video" />
        <div className="absolute left-2 top-2">
          <Badge tone={p.format === "short" ? "accent" : "info"} className="bg-black/55 backdrop-blur">
            {p.format === "short" ? "Short" : "Long"}
          </Badge>
        </div>
        {p.duration_sec ? <span className="absolute bottom-2 right-2 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-white">{formatDuration(p.duration_sec)}</span> : null}
      </div>
      <div className="px-1 pb-1 pt-2.5">
        <p className="line-clamp-2 min-h-10 text-sm leading-snug group-hover:text-accent">{p.seo_title || p.title}</p>
        <Progress value={p.progress} tone={p.published ? "success" : toneForStatus(p.status) === "danger" ? "danger" : "accent"} className="mt-2.5" />
        <div className="mt-2 flex items-center justify-between gap-2">
          <span className="truncate text-[11px] text-faint">{p.stage}</span>
          <Badge tone={toneForStatus(p.status, p.published)}>{p.published ? "Published" : shortStatus(p.status)}</Badge>
        </div>
      </div>
    </button>
  );
}

function shortStatus(s: string) {
  if (s.toLowerCase().includes("pending approval")) return "Needs you";
  return s.length > 14 ? s.slice(0, 13) + "…" : s;
}

function VideoDetail({ project: p, onClose }: { project: Project | null; onClose: () => void }) {
  const { setProjectId } = useCurrentProject();
  const { data: meta } = useMeta();
  return (
    <Dialog open={!!p} onOpenChange={(o) => !o && onClose()}>
      {p && (
        <DialogContent title={p.seo_title || p.title} description={`Video #${p.id} · ${p.category} · ${p.format === "short" ? "Short" : "Long-form"}`} className="max-w-3xl">
          <div className="grid gap-5 md:grid-cols-[1.1fr_1fr]">
            <div>
              {p.video_url ? (
                <video src={p.video_url} poster={p.thumbnail_url || undefined} controls preload="metadata" className={cn("w-full rounded-md border border-border bg-black", p.format === "short" ? "mx-auto aspect-[9/16] max-h-[60vh] w-auto" : "aspect-video")} />
              ) : p.thumbnail_url ? (
                <img src={p.thumbnail_url} alt="Thumbnail" className="w-full rounded-md border border-border" />
              ) : (
                <div className="grid aspect-video place-items-center rounded-md border border-dashed border-border text-sm text-faint">No video or thumbnail yet</div>
              )}
            </div>
            <div className="space-y-4 text-sm">
              <div>
                <p className="text-xs text-faint">Stage</p>
                <div className="mt-1 flex items-center gap-2">
                  <span className="font-medium">{p.stage}</span>
                  <Badge tone={toneForStatus(p.status, p.published)}>{p.published ? "Published" : p.status}</Badge>
                </div>
                <Progress value={p.progress} className="mt-2" tone={p.published ? "success" : "accent"} />
              </div>
              {p.last_error && (
                <div className="rounded-md border border-danger/30 bg-danger/8 p-3 text-xs">
                  <p className="font-medium text-danger">Last error</p>
                  <p className="mt-1 text-muted">{p.last_error}</p>
                </div>
              )}
              <dl className="grid grid-cols-2 gap-3 text-xs">
                <div>
                  <dt className="text-faint">Language</dt>
                  <dd className="mt-0.5">{p.language || "—"}</dd>
                </div>
                <div>
                  <dt className="text-faint">Length</dt>
                  <dd className="mt-0.5">{formatDuration(p.duration_sec) || "—"}</dd>
                </div>
                <div>
                  <dt className="text-faint">Created</dt>
                  <dd className="mt-0.5">{p.created_at ? new Date(p.created_at).toLocaleDateString() : "—"}</dd>
                </div>
                <div>
                  <dt className="text-faint">Updated</dt>
                  <dd className="mt-0.5">{timeAgo(p.updated_at)}</dd>
                </div>
              </dl>
              {p.seo_title && p.seo_title !== p.title && (
                <div>
                  <p className="text-xs text-faint">Working topic</p>
                  <p className="mt-0.5 text-xs text-muted">{p.title}</p>
                </div>
              )}
              <div className="flex flex-wrap gap-2 pt-1">
                <Button variant="primary" size="sm" onClick={() => setProjectId(p.id)}>
                  Make current video
                </Button>
                <a href={meta?.classic_studio_url || "http://localhost:8501"} target="_blank" rel="noopener noreferrer">
                  <Button size="sm">
                    Open in classic studio <ExternalLink className="h-3.5 w-3.5" aria-hidden />
                  </Button>
                </a>
                <Button size="sm" variant="ghost" onClick={onClose}>
                  <X className="h-3.5 w-3.5" aria-hidden /> Close
                </Button>
              </div>
            </div>
          </div>
        </DialogContent>
      )}
    </Dialog>
  );
}
