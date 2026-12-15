import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  CalendarClock,
  CheckCircle2,
  Clapperboard,
  Eye,
  Film,
  Lightbulb,
  Plus,
  RefreshCw,
  Search,
  Send,
  Sparkles,
  Users,
  Video,
} from "lucide-react";
import { motion } from "motion/react";
import { Link, useNavigate, useOutletContext } from "react-router";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useCurrentProject } from "@/lib/currentProject";
import { useOverview, useStatus } from "@/lib/queries";
import type { Overview as OverviewData, Project } from "@/lib/types";
import { useChartColors } from "@/lib/useChartColors";
import { useReducedMotion } from "@/lib/useReducedMotion";
import { formatDateTime, formatDuration, greeting, timeAgo } from "@/lib/utils";
import { Aurora } from "@/components/effects/Aurora";
import { CountUp } from "@/components/effects/CountUp";
import { SpotlightCard } from "@/components/effects/SpotlightCard";
import { Badge, toneForStatus } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardBody, CardHeader } from "@/components/ui/Card";
import { Progress } from "@/components/ui/Progress";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import type { ShellContext } from "@/components/shell/AppShell";
import { DeleteVideoButton } from "@/components/studio/DeleteVideo";

export default function OverviewPage() {
  const { data, isLoading, error, refetch } = useOverview();
  const { openNewVideo } = useOutletContext<ShellContext>();

  if (error) return <ErrorState error={error} onRetry={() => refetch()} />;
  return (
    <div className="space-y-6">
      <Hero data={data} loading={isLoading} onNew={openNewVideo} />
      <StatRow data={data} loading={isLoading} />
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-3">
        <ActivityChart data={data} loading={isLoading} className="xl:col-span-2" />
        <ChannelCard data={data} loading={isLoading} />
      </div>
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2 xl:grid-cols-3">
        <PendingApprovals data={data} loading={isLoading} />
        <InProduction data={data} loading={isLoading} />
        <Upcoming data={data} loading={isLoading} />
      </div>
      <LatestContent data={data} loading={isLoading} onNew={openNewVideo} />
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2 xl:grid-cols-3">
        <StageChart data={data} loading={isLoading} />
        <Insights data={data} loading={isLoading} />
        <QuickActions onNew={openNewVideo} />
      </div>
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-3">
        <RecentActivity data={data} loading={isLoading} className="xl:col-span-2" />
        <Attention data={data} loading={isLoading} />
      </div>
    </div>
  );
}

type P = { data?: OverviewData; loading: boolean; className?: string };

function Hero({ data, loading, onNew }: P & { onNew: () => void }) {
  const reduced = useReducedMotion();
  const c = data?.counts;
  const line = !c
    ? "Loading your studio…"
    : c.total === 0
      ? "Start with a topic. The studio writes, voices, renders and prepares it for you to approve."
      : [
          c.pending_approvals ? `${c.pending_approvals} waiting for your approval` : null,
          c.in_production ? `${c.in_production} in production` : null,
          c.needs_attention ? `${c.needs_attention} need${c.needs_attention === 1 ? "s" : ""} attention` : null,
        ]
          .filter(Boolean)
          .join(" · ") || "Everything is up to date.";
  return (
    <section className="relative overflow-hidden rounded-xl border border-border bg-surface px-6 py-7 shadow-card sm:px-8 sm:py-9">
      <Aurora />
      <div className="relative flex flex-col gap-6 md:flex-row md:items-end md:justify-between">
        <div className="max-w-2xl">
          <motion.p
            initial={reduced ? false : { opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            className="mb-2 inline-flex items-center gap-1.5 rounded-full border border-accent/25 bg-accent-soft px-2.5 py-1 text-xs font-medium text-accent"
          >
            <Sparkles className="h-3.5 w-3.5" aria-hidden /> Overview
          </motion.p>
          <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">
            <span className="text-gradient">{greeting()}</span>
          </h1>
          <p className="mt-2 text-sm text-muted sm:text-base">{loading ? <Skeleton className="h-5 w-72" /> : line}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" size="lg" onClick={onNew}>
            <Plus className="h-4 w-4" aria-hidden /> Create new video
          </Button>
          {!!c?.pending_approvals && (
            <Link to="/approvals">
              <Button size="lg" variant="secondary">
                Review approvals <ArrowRight className="h-4 w-4" aria-hidden />
              </Button>
            </Link>
          )}
        </div>
      </div>
    </section>
  );
}

function StatRow({ data, loading }: P) {
  const c = data?.counts;
  const items = [
    { label: "Total videos", value: c?.total, icon: Film, hint: c ? `${c.shorts} Shorts · ${c.long} long-form` : "" },
    { label: "Published", value: c?.published, icon: Send, hint: "Uploaded to YouTube" },
    { label: "In production", value: c?.in_production, icon: Clapperboard, hint: "Script to final preview" },
    { label: "Pending approvals", value: c?.pending_approvals, icon: CheckCircle2, hint: "Waiting for your decision" },
  ];
  return (
    <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
      {items.map((it, i) => (
        <motion.div key={it.label} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * 0.05 }}>
          <SpotlightCard className="h-full p-4 sm:p-5">
            <div className="flex items-center justify-between">
              <p className="text-xs font-medium text-muted">{it.label}</p>
              <span className="grid h-8 w-8 place-items-center rounded-md bg-accent-soft text-accent">
                <it.icon className="h-4 w-4" aria-hidden />
              </span>
            </div>
            <p className="mt-3 text-2xl font-semibold tracking-tight sm:text-3xl">{loading ? <Skeleton className="h-8 w-16" /> : <CountUp value={it.value} />}</p>
            <p className="mt-1 truncate text-xs text-faint">{it.hint}</p>
          </SpotlightCard>
        </motion.div>
      ))}
    </div>
  );
}

function ChannelCard({ data, loading }: P) {
  const qc = useQueryClient();
  const { data: status } = useStatus();
  const refresh = useMutation({
    mutationFn: api.refreshChannelStats,
    onSuccess: (r) => {
      toast.success("Channel stats updated", { description: `${r.videos} uploads read from YouTube.` });
      qc.invalidateQueries({ queryKey: ["overview"] });
      qc.invalidateQueries({ queryKey: ["status"] });
    },
    onError: (e: Error) => toast.error("Couldn't refresh stats", { description: e.message }),
  });
  const ch = data?.channel;
  const connected = !!status?.youtube.connected;
  return (
    <Card>
      <CardHeader
        icon={<Users className="h-4 w-4" />}
        title={ch?.title || "YouTube channel"}
        description={ch?.fetched_at ? `Updated ${timeAgo(ch.fetched_at)}` : "Real numbers from YouTube"}
        action={
          connected && (
            <Button size="sm" variant="ghost" onClick={() => refresh.mutate()} loading={refresh.isPending} aria-label="Refresh channel stats">
              {!refresh.isPending && <RefreshCw className="h-3.5 w-3.5" aria-hidden />} Refresh
            </Button>
          )
        }
      />
      <CardBody>
        {loading ? (
          <Skeleton className="h-24" />
        ) : ch ? (
          <div className="grid grid-cols-3 gap-3">
            <Metric label="Subscribers" value={ch.subscribers} note={ch.subscribers == null ? "Hidden by channel" : undefined} />
            <Metric label="Total views" value={ch.total_views} />
            <Metric label="Videos" value={ch.video_count} />
          </div>
        ) : (
          <EmptyState
            className="py-6"
            icon={<Eye className="h-5 w-5" />}
            title={connected ? "No channel stats yet" : "YouTube isn't connected"}
            description={
              connected
                ? "Read your real subscribers and views from YouTube. Uses about 3 of your 10,000 daily quota units."
                : "Connect your channel in Publishing Center to see real subscribers and views."
            }
            action={
              connected ? (
                <Button size="sm" variant="primary" onClick={() => refresh.mutate()} loading={refresh.isPending}>
                  Get channel stats
                </Button>
              ) : (
                <Link to="/publishing">
                  <Button size="sm">Open Publishing Center</Button>
                </Link>
              )
            }
          />
        )}
      </CardBody>
    </Card>
  );
}

function Metric({ label, value, note }: { label: string; value: number | null | undefined; note?: string }) {
  return (
    <div className="rounded-md border border-border bg-bg-subtle p-3">
      <p className="text-[11px] text-faint">{label}</p>
      <p className="mt-1 text-xl font-semibold tabular-nums">
        <CountUp value={value ?? null} />
      </p>
      {note && <p className="mt-0.5 text-[10px] text-faint">{note}</p>}
    </div>
  );
}

function ChartTooltip({ active, payload, label }: { active?: boolean; payload?: { value: number }[]; label?: string }) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-md border border-border bg-surface-3 px-2.5 py-1.5 text-xs shadow-card">
      <p className="text-faint">{label}</p>
      <p className="font-medium text-text">{payload[0].value} actions</p>
    </div>
  );
}

function ActivityChart({ data, loading, className }: P) {
  const colors = useChartColors();
  const rows = (data?.activity_by_day || []).map((d) => ({
    ...d,
    label: new Date(d.date + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" }),
  }));
  const total = rows.reduce((s, r) => s + r.count, 0);
  return (
    <Card className={className}>
      <CardHeader
        icon={<Activity className="h-4 w-4" />}
        title="Studio activity"
        description={loading ? "Last 14 days" : `${total} recorded actions in the last 14 days`}
      />
      <CardBody className="h-64 pt-2">
        {loading ? (
          <Skeleton className="h-full" />
        ) : total === 0 ? (
          <EmptyState title="No activity in the last 14 days" description="Approvals, renders and uploads appear here as they happen." />
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={rows} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
              <defs>
                <linearGradient id="act" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={colors.accent} stopOpacity={0.45} />
                  <stop offset="100%" stopColor={colors.accent} stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid stroke={colors.grid} strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="label" tick={{ fill: colors.faint, fontSize: 11 }} tickLine={false} axisLine={false} interval="preserveStartEnd" minTickGap={24} />
              <YAxis allowDecimals={false} tick={{ fill: colors.faint, fontSize: 11 }} tickLine={false} axisLine={false} width={40} />
              <RTooltip content={<ChartTooltip />} cursor={{ stroke: colors.grid }} />
              <Area type="monotone" dataKey="count" stroke={colors.accent} strokeWidth={2} fill="url(#act)" />
            </AreaChart>
          </ResponsiveContainer>
        )}
      </CardBody>
    </Card>
  );
}

function StageChart({ data, loading }: P) {
  const colors = useChartColors();
  const rows = data?.stage_distribution || [];
  return (
    <Card>
      <CardHeader icon={<Video className="h-4 w-4" />} title="Videos by stage" description="Where every active video is right now" />
      <CardBody className="h-64 pt-2">
        {loading ? (
          <Skeleton className="h-full" />
        ) : rows.length === 0 ? (
          <EmptyState title="No videos yet" />
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={rows} layout="vertical" margin={{ top: 0, right: 12, left: 0, bottom: 0 }}>
              <XAxis type="number" hide allowDecimals={false} />
              <YAxis type="category" dataKey="stage" width={120} tick={{ fill: colors.text, fontSize: 11 }} tickLine={false} axisLine={false} />
              <RTooltip
                cursor={{ fill: colors.surface, opacity: 0.4 }}
                contentStyle={{ background: colors.surface, border: `1px solid ${colors.grid}`, borderRadius: 8, fontSize: 12 }}
                formatter={(v) => [`${v} video${v === 1 ? "" : "s"}`, ""]}
              />
              <Bar dataKey="count" fill={colors.accent} radius={[0, 6, 6, 0]} barSize={14} />
            </BarChart>
          </ResponsiveContainer>
        )}
      </CardBody>
    </Card>
  );
}

function ListSkeleton() {
  return (
    <div className="space-y-2">
      {[0, 1, 2].map((i) => (
        <Skeleton key={i} className="h-12" />
      ))}
    </div>
  );
}

function PendingApprovals({ data, loading }: P) {
  const items = data?.pending_approvals || [];
  return (
    <Card>
      <CardHeader
        icon={<CheckCircle2 className="h-4 w-4" />}
        title="Waiting for your approval"
        description="Gate 1 Topic · Gate 2 Final Video"
        action={
          <Link to="/approvals" className="text-xs text-accent hover:underline">
            Open
          </Link>
        }
      />
      <CardBody>
        {loading ? (
          <ListSkeleton />
        ) : items.length === 0 ? (
          <EmptyState className="py-6" icon={<CheckCircle2 className="h-5 w-5" />} title="Nothing to approve" description="New topics and finished videos show up here." />
        ) : (
          <ul className="space-y-1">
            {items.map((a) => (
              <li key={a.id} className="flex items-center gap-1">
                <Link to="/approvals" className="flex min-w-0 flex-1 items-center gap-3 rounded-md px-2 py-2 transition-colors hover:bg-surface-2">
                  <Badge tone={a.gate.startsWith("Final") ? "accent" : "warning"}>{a.gate.startsWith("Final") ? "Gate 2" : "Gate 1"}</Badge>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm">{a.title}</span>
                    <span className="block text-xs text-faint">
                      {a.gate} · {timeAgo(a.requested_at)}
                    </span>
                  </span>
                </Link>
                <DeleteVideoButton id={a.idea_id} title={a.title} />
              </li>
            ))}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

function InProduction({ data, loading }: P) {
  const items = data?.in_production || [];
  const { setProjectId } = useCurrentProject();
  const navigate = useNavigate();
  return (
    <Card>
      <CardHeader icon={<Clapperboard className="h-4 w-4" />} title="In production" description="Live progress through the pipeline" />
      <CardBody>
        {loading ? (
          <ListSkeleton />
        ) : items.length === 0 ? (
          <EmptyState className="py-6" icon={<Clapperboard className="h-5 w-5" />} title="Nothing in production" description="Approve a topic and production starts automatically." />
        ) : (
          <ul className="space-y-3">
            {items.map((p) => (
              <li key={p.id} className="flex items-start gap-1">
                <button
                  className="min-w-0 flex-1 rounded-md px-2 py-1.5 text-left transition-colors hover:bg-surface-2"
                  onClick={() => {
                    setProjectId(p.id);
                    navigate(`/library?video=${p.id}`);
                  }}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-sm">{p.title}</span>
                    <Badge tone={toneForStatus(p.status)}>{p.stage}</Badge>
                  </div>
                  <Progress value={p.progress} tone={toneForStatus(p.status) === "danger" ? "danger" : "accent"} className="mt-2" />
                  <p className="mt-1 truncate text-[11px] text-faint">{p.last_error || p.status}</p>
                </button>
                <DeleteVideoButton id={p.id} title={p.title} className="mt-1" />
              </li>
            ))}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

function Upcoming({ data, loading }: P) {
  const items = data?.upcoming || [];
  return (
    <Card>
      <CardHeader icon={<CalendarClock className="h-4 w-4" />} title="Upcoming uploads" description="Scheduled after your final approval" />
      <CardBody>
        {loading ? (
          <ListSkeleton />
        ) : items.length === 0 ? (
          <EmptyState className="py-6" icon={<CalendarClock className="h-5 w-5" />} title="No uploads scheduled" description="Approve a finished video and choose a time in Publishing Center." />
        ) : (
          <ul className="space-y-1">
            {items.map((u) => (
              <li key={u.id} className="flex items-center gap-3 rounded-md px-2 py-2">
                <div className="grid h-10 w-10 shrink-0 place-items-center rounded-md border border-border bg-bg-subtle text-center leading-none">
                  <span className="text-[10px] uppercase text-faint">{u.publish_at ? new Date(u.publish_at).toLocaleDateString(undefined, { month: "short" }) : ""}</span>
                  <span className="text-sm font-semibold">{u.publish_at ? new Date(u.publish_at).getDate() : "?"}</span>
                </div>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm">{u.title}</span>
                  <span className="block text-xs text-faint">
                    {formatDateTime(u.publish_at)} · {u.privacy}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

function VideoTile({ p }: { p: Project }) {
  const { setProjectId } = useCurrentProject();
  const navigate = useNavigate();
  return (
    <div className="group relative">
      <button
        onClick={() => {
          setProjectId(p.id);
          navigate(`/library?video=${p.id}`);
        }}
        className="w-full text-left"
      >
      <div className="relative aspect-[3/4] overflow-hidden rounded-md border border-border bg-bg-subtle">
        {p.thumbnail_url ? (
          <img src={p.thumbnail_url} alt="" loading="lazy" className="h-full w-full object-cover object-top transition-transform duration-500 group-hover:scale-[1.03]" />
        ) : (
          <div className="grid h-full place-items-center text-faint">
            <Film className="h-6 w-6" aria-hidden />
          </div>
        )}
        <div className="absolute left-2 top-2 flex gap-1">
          <Badge tone={p.format === "short" ? "accent" : "info"} className="bg-black/50 backdrop-blur">
            {p.format === "short" ? "Short" : "Long"}
          </Badge>
        </div>
        {p.duration_sec ? (
          <span className="absolute bottom-2 right-2 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-white">{formatDuration(p.duration_sec)}</span>
        ) : null}
      </div>
      <p className="mt-2 line-clamp-2 text-sm leading-snug group-hover:text-accent">{p.seo_title || p.title}</p>
      <p className="mt-0.5 text-xs text-faint">
        {p.published ? "Published" : p.stage} · {timeAgo(p.updated_at)}
      </p>
      </button>
      <DeleteVideoButton
        id={p.id}
        title={p.seo_title || p.title}
        className="absolute right-2 top-2 bg-black/55 text-white backdrop-blur hover:bg-danger hover:text-white sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100"
      />
    </div>
  );
}

function LatestContent({ data, loading, onNew }: P & { onNew: () => void }) {
  const items = data?.latest || [];
  return (
    <Card>
      <CardHeader
        icon={<Film className="h-4 w-4" />}
        title="Latest content"
        description="Most recently updated videos"
        action={
          <Link to="/library" className="text-xs text-accent hover:underline">
            View library
          </Link>
        }
      />
      <CardBody>
        {loading ? (
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-6">
            {Array.from({ length: 6 }).map((_, i) => (
              <Skeleton key={i} className="aspect-[3/4]" />
            ))}
          </div>
        ) : items.length === 0 ? (
          <EmptyState icon={<Film className="h-5 w-5" />} title="No videos yet" description="Create your first video to see it here." action={<Button variant="primary" onClick={onNew}>Create new video</Button>} />
        ) : (
          <div className="grid grid-cols-2 items-start gap-4 sm:grid-cols-3 lg:grid-cols-6">
            {items.map((p) => (
              <VideoTile key={p.id} p={p} />
            ))}
          </div>
        )}
      </CardBody>
    </Card>
  );
}

function Insights({ data, loading }: P) {
  const ins = data?.insights;
  return (
    <Card>
      <CardHeader icon={<Lightbulb className="h-4 w-4" />} title="AI recommendations" description="Based only on your channel's real results" />
      <CardBody>
        {loading ? (
          <ListSkeleton />
        ) : !ins?.has_enough_data || ins.recommendations.length === 0 ? (
          <div className="rounded-md border border-dashed border-border p-4">
            <p className="text-sm text-text">Not enough data yet</p>
            <p className="mt-1 text-xs leading-relaxed text-muted">{ins?.summary || "Recommendations appear once a few videos have real views."}</p>
          </div>
        ) : (
          <ul className="space-y-2.5">
            {ins.recommendations.map((r, i) => (
              <li key={i} className="flex gap-2.5 text-sm">
                <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-accent" aria-hidden />
                <span className="text-muted">{r}</span>
              </li>
            ))}
          </ul>
        )}
      </CardBody>
    </Card>
  );
}

function QuickActions({ onNew }: { onNew: () => void }) {
  const actions = [
    { label: "Create new video", desc: "Start from a topic", icon: Plus, onClick: onNew },
    { label: "Find topics", desc: "Research what to make next", icon: Search, to: "/research" },
    { label: "Review approvals", desc: "Gate 1 and Gate 2", icon: CheckCircle2, to: "/approvals" },
    { label: "Publishing Center", desc: "Upload and schedule", icon: Send, to: "/publishing" },
  ];
  return (
    <Card>
      <CardHeader icon={<Sparkles className="h-4 w-4" />} title="Quick actions" />
      <CardBody className="grid grid-cols-2 gap-2">
        {actions.map((a) => {
          const inner = (
            <div className="flex h-full flex-col gap-2 rounded-md border border-border bg-bg-subtle p-3 transition-colors hover:border-accent/40 hover:bg-accent-soft">
              <a.icon className="h-4 w-4 text-accent" aria-hidden />
              <div>
                <p className="text-sm font-medium">{a.label}</p>
                <p className="text-[11px] text-faint">{a.desc}</p>
              </div>
            </div>
          );
          return a.to ? (
            <Link key={a.label} to={a.to}>
              {inner}
            </Link>
          ) : (
            <button key={a.label} onClick={a.onClick} className="text-left">
              {inner}
            </button>
          );
        })}
      </CardBody>
    </Card>
  );
}

function RecentActivity({ data, loading, className }: P) {
  const items = data?.recent_activity || [];
  return (
    <Card className={className}>
      <CardHeader icon={<Activity className="h-4 w-4" />} title="Recent production activity" />
      <CardBody>
        {loading ? (
          <ListSkeleton />
        ) : items.length === 0 ? (
          <EmptyState title="No activity yet" />
        ) : (
          <ol className="relative space-y-4 border-l border-border pl-5">
            {items.map((a) => (
              <li key={a.id} className="relative">
                <span className="absolute -left-[25px] top-1.5 h-2 w-2 rounded-full bg-accent ring-4 ring-surface" />
                <p className="text-sm">
                  <span className="font-medium text-text">{a.action}</span>
                  {a.title && <span className="text-muted"> · {a.title}</span>}
                </p>
                {a.details && <p className="mt-0.5 line-clamp-2 text-xs text-faint">{a.details}</p>}
                <p className="mt-0.5 text-[11px] text-faint">
                  {a.stage} · {timeAgo(a.created_at)}
                </p>
              </li>
            ))}
          </ol>
        )}
      </CardBody>
    </Card>
  );
}

function Attention({ data, loading }: P) {
  const vids = data?.needs_attention || [];
  const probs = data?.problems || [];
  const jobs = data?.jobs;
  return (
    <Card>
      <CardHeader icon={<AlertTriangle className="h-4 w-4" />} title="Needs attention" description="Blocked videos and recent errors" />
      <CardBody className="space-y-4">
        {loading ? (
          <ListSkeleton />
        ) : (
          <>
            {jobs && (
              <div className="flex flex-wrap gap-1.5">
                <Badge tone={jobs.running ? "info" : "neutral"}>{jobs.running} running</Badge>
                <Badge tone="neutral">{jobs.queued} queued</Badge>
                {jobs.dead_letter > 0 && <Badge tone="danger">{jobs.dead_letter} failed jobs</Badge>}
              </div>
            )}
            {vids.length === 0 && probs.length === 0 ? (
              <EmptyState className="py-4" icon={<CheckCircle2 className="h-5 w-5" />} title="All clear" description="No blocked videos or recent errors." />
            ) : (
              <>
                {vids.map((p) => (
                  <div key={p.id} className="rounded-md border border-danger/25 bg-danger/6 p-3">
                    <p className="truncate text-sm font-medium">
                      #{p.id} {p.title}
                    </p>
                    <p className="mt-0.5 text-xs text-muted">
                      {p.stage} · {p.last_error || p.status}
                    </p>
                  </div>
                ))}
                {probs.slice(0, 4).map((pr, i) => (
                  <div key={i} className="text-xs">
                    <p className="flex items-center gap-1.5">
                      <Badge tone={pr.Level === "WARNING" ? "warning" : "danger"}>{pr.Level === "WARNING" ? "Warning" : "Error"}</Badge>
                      <span className="text-faint">{pr["Time (UTC)"]} UTC</span>
                    </p>
                    <p className="mt-1 line-clamp-2 text-muted">{pr.Message}</p>
                  </div>
                ))}
              </>
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}


