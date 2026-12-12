import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BarChart3, CalendarRange, Eye, Lightbulb, LineChart as LineIcon, RefreshCw, Search, Users, Video } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";
import { Bar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis } from "recharts";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useAnalytics } from "@/lib/queries";
import type { AnalyticsData, FormatSummary, PerfVideo, Retention } from "@/lib/types";
import { useChartColors } from "@/lib/useChartColors";
import { cn, formatDateTime, timeAgo } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { Field, Input, Segmented, Select } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { Tabs } from "@/components/ui/Tabs";

/** A number YouTube reported, or a clear "not reported" (never shown as 0). */
function n(v: number | null | undefined, suffix = "", digits = 0): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return `${v.toLocaleString(undefined, { maximumFractionDigits: digits })}${suffix}`;
}

export default function Analytics() {
  const q = useAnalytics();
  const qc = useQueryClient();
  const refresh = useMutation({
    mutationFn: api.refreshAnalytics,
    onSuccess: (r) => {
      qc.setQueryData(["analytics"], r);
      toast.success(r.message);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const d = q.data;
  return (
    <div>
      <PageHeader
        title="Analytics"
        description="Only numbers YouTube reported. A dash means YouTube hasn't reported it, not zero."
        actions={
          d?.connected ? (
            <Button variant="primary" onClick={() => refresh.mutate()} loading={refresh.isPending} title="Reads your channel from YouTube (read-only, a few quota units)">
              <RefreshCw className="h-4 w-4" aria-hidden /> Refresh from YouTube
            </Button>
          ) : undefined
        }
      />
      {q.isLoading ? (
        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-3">
            <Skeleton className="h-24" />
            <Skeleton className="h-24" />
            <Skeleton className="h-24" />
          </div>
          <Skeleton className="h-80" />
        </div>
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : d ? (
        <Body d={d} />
      ) : null}
    </div>
  );
}

function Body({ d }: { d: AnalyticsData }) {
  return (
    <div className="space-y-4">
      {!d.connected && (
        <Card>
          <EmptyState
            className="py-12"
            icon={<BarChart3 className="h-5 w-5" aria-hidden />}
            title="YouTube isn't connected"
            description="Views, subscribers and retention come only from YouTube, so nothing is shown until you connect."
            action={
              <Link to="/publishing">
                <Button variant="primary">Connect in Publishing Center</Button>
              </Link>
            }
          />
        </Card>
      )}
      {d.quota_blocked_until && (
        <Notice>YouTube's daily API allowance is used up until {formatDateTime(d.quota_blocked_until)}. Refreshing waits until then.</Notice>
      )}
      {d.analytics_api_blocked && (
        <Notice>
          YouTube Analytics refused requests, so retention and snapshots are paused until {formatDateTime(d.analytics_api_blocked.until)}. Usually the
          “YouTube Analytics API” isn't enabled in your Google Cloud project. ({d.analytics_api_blocked.error.slice(0, 160)})
        </Notice>
      )}

      {d.connected && <ChannelTiles d={d} />}
      <Performance d={d} />
      {d.connected && d.videos.length > 0 && <RetentionCard videos={d.videos} />}
      <NextCard d={d} />
      <ReportsCard d={d} />
    </div>
  );
}

function Notice({ children }: { children: React.ReactNode }) {
  return (
    <p role="note" className="flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/8 p-3 text-sm text-muted">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
      <span>{children}</span>
    </p>
  );
}

function ChannelTiles({ d }: { d: AnalyticsData }) {
  const c = d.channel;
  if (!c)
    return (
      <Card className="p-4 text-sm text-muted">
        Channel numbers haven't been loaded yet. Press <span className="font-medium text-text">Refresh from YouTube</span> (read-only).
      </Card>
    );
  const tiles = [
    { label: "Subscribers", value: c.subscribers == null ? "Hidden" : n(c.subscribers), note: c.subscribers == null ? "The channel hides its count" : undefined, icon: Users },
    { label: "Total views", value: n(c.total_views), icon: Eye },
    { label: "Videos on the channel", value: n(c.video_count), icon: Video },
  ];
  return (
    <div>
      <div className="grid gap-4 sm:grid-cols-3">
        {tiles.map((t) => (
          <Card key={t.label} className="p-4">
            <p className="flex items-center gap-1.5 text-xs text-muted">
              <t.icon className="h-3.5 w-3.5" aria-hidden /> {t.label}
            </p>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-text">{t.value}</p>
            {t.note && <p className="mt-0.5 text-[11px] text-faint">{t.note}</p>}
          </Card>
        ))}
      </div>
      <p className="mt-1.5 text-right text-[11px] text-faint">
        {c.title} · from YouTube {timeAgo(c.fetched_at)}
      </p>
    </div>
  );
}

function BarTip({ active, payload }: { active?: boolean; payload?: { payload: PerfVideo }[] }) {
  if (!active || !payload?.length) return null;
  const v = payload[0].payload;
  return (
    <div className="max-w-xs rounded-md border border-border bg-surface-3 px-2.5 py-1.5 text-xs shadow-card">
      <p className="line-clamp-2 text-text">{v.title}</p>
      <p className="mt-0.5 text-muted">
        {n(v.views_per_day, "", 1)} views/day · {n(v.views)} views in {n(v.age_days, " days", 0)}
      </p>
    </div>
  );
}

function Performance({ d }: { d: AnalyticsData }) {
  const colors = useChartColors();
  const [view, setView] = useState<"chart" | "table">("chart");
  const top = useMemo(
    () => d.videos.filter((v) => v.views_per_day != null).slice(0, 10).map((v) => ({ ...v, short: v.title.length > 34 ? `${v.title.slice(0, 33)}…` : v.title })),
    [d.videos],
  );
  return (
    <Card>
      <CardHeader
        icon={<BarChart3 className="h-4 w-4" aria-hidden />}
        title="How your videos are doing"
        description={d.summary}
        action={
          d.videos.length > 0 ? (
            <Segmented
              name="perf-view"
              value={view}
              onChange={setView}
              options={[
                { value: "chart", label: "Chart" },
                { value: "table", label: "Table" },
              ]}
            />
          ) : undefined
        }
      />
      {d.videos.length === 0 ? (
        <p className="px-4 pb-4 text-sm text-faint">No video statistics yet.</p>
      ) : (
        <div className="space-y-4 p-4 pt-0">
          {view === "chart" && top.length > 0 ? (
            <div>
              <p className="mb-2 text-xs text-muted">Views per day since upload, top {top.length}</p>
              <div style={{ height: Math.max(160, top.length * 30) }}>
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={top} layout="vertical" margin={{ top: 0, right: 16, left: 0, bottom: 0 }} barCategoryGap={2}>
                    <CartesianGrid stroke={colors.grid} horizontal={false} />
                    <XAxis type="number" tick={{ fill: colors.faint, fontSize: 11 }} tickLine={false} axisLine={false} />
                    <YAxis type="category" dataKey="short" width={190} tick={{ fill: colors.text, fontSize: 11 }} tickLine={false} axisLine={false} />
                    <RTooltip content={<BarTip />} cursor={{ fill: colors.grid, opacity: 0.4 }} />
                    <Bar dataKey="views_per_day" fill={colors.accent} radius={[0, 4, 4, 0]} barSize={14} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          ) : (
            <VideoTable videos={d.videos} />
          )}
          {Object.keys(d.formats).length > 0 && (
            <div>
              <p className="mb-2 text-xs text-muted">Shorts and long-form, each on its own numbers</p>
              <div className="grid gap-3 sm:grid-cols-2">
                {Object.entries(d.formats).map(([fmt, s]) => (
                  <FormatCard key={fmt} name={fmt} s={s} />
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

function VideoTable({ videos }: { videos: PerfVideo[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[720px] text-left text-xs">
        <thead className="text-faint">
          <tr>
            <th className="pb-2 font-medium">Video</th>
            <th className="pb-2 font-medium">Format</th>
            <th className="pb-2 text-right font-medium">Views</th>
            <th className="pb-2 text-right font-medium">Views/day</th>
            <th className="pb-2 text-right font-medium">Like rate</th>
            <th className="pb-2 text-right font-medium">Comments</th>
            <th className="pb-2 text-right font-medium">Avg % watched</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border tabular-nums">
          {videos.map((v) => (
            <tr key={v.video_id}>
              <td className="max-w-[18rem] truncate py-2 pr-3 text-text" title={v.title}>
                {v.idea_id ? <Link className="hover:underline" to={`/production?video=${v.idea_id}`}>{v.title}</Link> : v.title}
              </td>
              <td className="py-2 pr-3 text-muted">{v.format}</td>
              <td className="py-2 pr-3 text-right text-text">{n(v.views)}</td>
              <td className="py-2 pr-3 text-right text-muted">{n(v.views_per_day, "", 1)}</td>
              <td className="py-2 pr-3 text-right text-muted">{n(v.like_rate_pct, "%", 2)}</td>
              <td className="py-2 pr-3 text-right text-muted">{n(v.comments)}</td>
              <td className="py-2 text-right text-muted">{n(v.avg_percentage_viewed, "%")}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-[11px] text-faint">— means YouTube hasn't reported that number yet.</p>
    </div>
  );
}

function FormatCard({ name, s }: { name: string; s: FormatSummary }) {
  const rows = [
    ["Videos", n(s.videos)],
    ["Median views", n(s.median_views)],
    ["Median views/day", n(s.median_views_per_day, "", 1)],
    ["Average % watched", s.avg_percent_viewed == null ? "not reported yet" : n(s.avg_percent_viewed, "%")],
    ["Median like rate", n(s.median_like_rate_pct, "%", 2)],
  ];
  return (
    <div className="rounded-md border border-border p-3">
      <p className="mb-2 text-sm font-medium text-text">{name}</p>
      <dl className="space-y-1 text-xs">
        {rows.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-2">
            <dt className="text-muted">{k}</dt>
            <dd className="tabular-nums text-text">{v}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function LineTip({ active, payload }: { active?: boolean; payload?: { payload: Retention["curve"][number] }[] }) {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  return (
    <div className="rounded-md border border-border bg-surface-3 px-2.5 py-1.5 text-xs shadow-card">
      <p className="text-faint">{p.position_pct}% into the video</p>
      <p className="font-medium text-text">{p.still_watching_pct}% still watching</p>
    </div>
  );
}

function RetentionCard({ videos }: { videos: PerfVideo[] }) {
  const colors = useChartColors();
  const [vid, setVid] = useState(videos[0]?.video_id || "");
  const meta = videos.find((v) => v.video_id === vid);
  const m = useMutation({ mutationFn: () => api.retention(vid, meta?.age_days ?? null), onError: (e: Error) => toast.error(e.message) });
  const data = m.data && m.data.video_id === vid ? m.data : null;
  return (
    <Card>
      <CardHeader icon={<LineIcon className="h-4 w-4" aria-hidden />} title="Where viewers stop watching" description="Audience retention for one video, from YouTube Analytics." />
      <div className="space-y-4 p-4 pt-0">
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-0 flex-1">
            <Field label="Video" htmlFor="ret-vid">
              <Select id="ret-vid" value={vid} onChange={(e) => setVid(e.target.value)}>
                {videos.map((v) => (
                  <option key={v.video_id} value={v.video_id}>
                    {v.title.slice(0, 80)}
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          <Button variant="secondary" onClick={() => m.mutate()} loading={m.isPending} disabled={!vid}>
            Load retention
          </Button>
        </div>
        {data && (
          <>
            {data.curve.length > 0 && (
              <div className="h-56" role="img" aria-label="Retention curve: percent still watching across the video">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart data={data.curve} margin={{ top: 8, right: 12, left: -12, bottom: 0 }}>
                    <CartesianGrid stroke={colors.grid} strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="position_pct" type="number" domain={[0, 100]} unit="%" tick={{ fill: colors.faint, fontSize: 11 }} tickLine={false} axisLine={false} />
                    <YAxis domain={[0, "auto"]} unit="%" tick={{ fill: colors.faint, fontSize: 11 }} tickLine={false} axisLine={false} width={48} />
                    <RTooltip content={<LineTip />} cursor={{ stroke: colors.faint }} />
                    <Line type="monotone" dataKey="still_watching_pct" stroke={colors.accent} strokeWidth={2} dot={false} activeDot={{ r: 4 }} />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            )}
            <ul className="list-disc space-y-1 pl-5 text-sm text-muted">
              {data.summary.map((s) => (
                <li key={s}>{s}</li>
              ))}
            </ul>
          </>
        )}
      </div>
    </Card>
  );
}

function NextCard({ d }: { d: AnalyticsData }) {
  return (
    <Card>
      <CardHeader icon={<Lightbulb className="h-4 w-4" aria-hidden />} title="What to make next" description="Patterns in your own numbers. Suggestions, not promises of views." />
      <div className="space-y-3 p-4 pt-0">
        {!d.has_enough_data ? (
          <p className="text-sm text-faint">Suggestions appear once enough of your videos have real views to compare.</p>
        ) : (
          <>
            <ul className="list-disc space-y-1 pl-5 text-sm text-muted">
              {(d.recommendations.length ? d.recommendations : ["No clear pattern yet: your videos perform about the same."]).map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
            {d.next_topics.length > 0 && (
              <ul className="space-y-2">
                {d.next_topics.map((t) => (
                  <li key={t.seed} className="flex flex-wrap items-center gap-2 rounded-md border border-border p-2.5">
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm text-text">More like: {t.seed.slice(0, 90)}</span>
                      <span className="block text-[11px] text-faint">
                        {t.why} · {t.format}
                      </span>
                    </span>
                    <Link to={`/research?seed=${encodeURIComponent(t.seed.slice(0, 200))}`}>
                      <Button size="sm" variant="secondary">
                        <Search className="h-3.5 w-3.5" aria-hidden /> Research ideas
                      </Button>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </div>
    </Card>
  );
}

function ReportsCard({ d }: { d: AnalyticsData }) {
  const qc = useQueryClient();
  const today = new Date().toISOString().slice(0, 10);
  const [start, setStart] = useState(new Date(Date.now() - 28 * 86400_000).toISOString().slice(0, 10));
  const [end, setEnd] = useState(today);
  const [kind, setKind] = useState<"channel" | "video">("channel");
  const [tab, setTab] = useState<"records" | "studio">("records");
  const done = (r: AnalyticsData & { message: string; ok?: boolean }) => {
    qc.setQueryData(["analytics"], r);
    (r.ok === false ? toast.warning : toast.success)(r.message);
  };
  const fetchRep = useMutation({ mutationFn: () => api.analyticsReports({ kind, start, end }), onSuccess: done, onError: (e: Error) => toast.error(e.message) });
  const monitor = useMutation({ mutationFn: api.analyticsMonitor, onSuccess: done, onError: (e: Error) => toast.error(e.message) });
  return (
    <Card>
      <div className="px-4 pt-3">
        <Tabs
          value={tab}
          onChange={setTab}
          tabs={[
            { value: "records", label: "YouTube report rows", count: d.records.length },
            { value: "studio", label: "Videos by stage" },
          ]}
        />
      </div>
      <div className="space-y-4 p-4">
        {tab === "records" ? (
          <>
            {d.connected && (
              <div className="flex flex-wrap items-end gap-2">
                <Field label="Report">
                  <Segmented
                    name="rep-kind"
                    value={kind}
                    onChange={setKind}
                    options={[
                      { value: "channel", label: "Channel" },
                      { value: "video", label: "Per video" },
                    ]}
                  />
                </Field>
                <Field label="From" htmlFor="rep-start">
                  <Input id="rep-start" type="date" value={start} max={end} onChange={(e) => setStart(e.target.value)} />
                </Field>
                <Field label="To" htmlFor="rep-end">
                  <Input id="rep-end" type="date" value={end} min={start} max={today} onChange={(e) => setEnd(e.target.value)} />
                </Field>
                <Button variant="secondary" onClick={() => fetchRep.mutate()} loading={fetchRep.isPending}>
                  <CalendarRange className="h-4 w-4" aria-hidden /> Get report
                </Button>
                <Button variant="ghost" onClick={() => monitor.mutate()} loading={monitor.isPending} title="Saves the 1h / 3h / 6h / 24h / 48h / 7d numbers for recent Shorts that are due">
                  Collect due Shorts snapshots
                </Button>
              </div>
            )}
            {d.records.length ? (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[760px] text-left text-xs">
                  <thead className="text-faint">
                    <tr>
                      <th className="pb-2 font-medium">Date</th>
                      <th className="pb-2 font-medium">Video</th>
                      <th className="pb-2 font-medium">Kind</th>
                      <th className="pb-2 text-right font-medium">Views</th>
                      <th className="pb-2 text-right font-medium">Avg % watched</th>
                      <th className="pb-2 text-right font-medium">Likes</th>
                      <th className="pb-2 text-right font-medium">Comments</th>
                      <th className="pb-2 text-right font-medium">Subs +</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border tabular-nums">
                    {d.records.map((r, i) => (
                      <tr key={`${r.date}-${r.video_id}-${r.window}-${i}`}>
                        <td className="py-1.5 pr-3 text-muted">{r.date}</td>
                        <td className="max-w-[16rem] truncate py-1.5 pr-3 text-text" title={r.note || undefined}>
                          {r.title || r.video_id || "Whole channel"}
                        </td>
                        <td className="py-1.5 pr-3">
                          <Badge tone="neutral">{r.window}</Badge>
                        </td>
                        <td className="py-1.5 pr-3 text-right text-text">{n(r.views)}</td>
                        <td className="py-1.5 pr-3 text-right text-muted">{n(r.avg_percentage_viewed, "%")}</td>
                        <td className="py-1.5 pr-3 text-right text-muted">{n(r.likes)}</td>
                        <td className="py-1.5 pr-3 text-right text-muted">{n(r.comments)}</td>
                        <td className="py-1.5 text-right text-muted">{n(r.subscribers_gained)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="mt-2 text-[11px] text-faint">— means YouTube didn't report that number for the row.</p>
              </div>
            ) : (
              <p className="text-sm text-faint">No YouTube report rows saved yet.</p>
            )}
          </>
        ) : (
          <ul className="grid gap-x-6 gap-y-1.5 sm:grid-cols-2">
            {d.pipeline.map((p) => (
              <li key={p.stage} className="flex justify-between gap-2 border-b border-border/60 py-1 text-sm">
                <span className="text-muted">{p.stage}</span>
                <span className={cn("tabular-nums", p.count ? "text-text" : "text-faint")}>{p.count}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  );
}
