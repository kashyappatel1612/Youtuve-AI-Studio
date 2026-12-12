import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ChevronRight, Clock, Lightbulb, PlayCircle, ShieldCheck, XCircle } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useQuality, useQualityList, useRefreshStudio } from "@/lib/queries";
import type { AuditReport, Project, QualityRow } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { Segmented } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { ScoreRing } from "@/components/ui/ScoreRing";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { useStudioVideo, VideoPicker } from "@/components/studio/VideoPicker";

const RESULT: Record<string, { label: string; tone: "success" | "warning" | "danger" }> = {
  passed: { label: "Passed", tone: "success" },
  warnings: { label: "Warnings", tone: "warning" },
  failed: { label: "Blocked", tone: "danger" },
};

/** Where each kind of problem is fixed. */
function fixLink(check: string, id: number): { to: string; label: string } | null {
  const c = check.toLowerCase();
  const at = (path: string, label: string) => ({ to: `${path}?video=${id}`, label });
  if (/thumbnail/.test(c)) return at("/thumbnails", "Thumbnail Studio");
  if (/seo|title|hashtag|description|metadata|tag/.test(c)) return at("/seo", "SEO Studio");
  if (/audio|voice|loud|silence|subtitle|caption|speech/.test(c)) return at("/voice", "Voice Studio");
  if (/script|hook|claim|cta|length|word/.test(c)) return at("/script", "Script Studio");
  if (/video|render|aspect|scene|visual|picture|rights|licen|asset|music|resolution|duration/.test(c)) return at("/production", "Video Production");
  if (/approval|gate/.test(c)) return { to: "/approvals", label: "Approval Center" };
  return null;
}

export default function QualityAudit() {
  const { id, setId } = useStudioVideo();
  const list = useQualityList();
  return (
    <div>
      <PageHeader
        title="Quality Audit"
        description="Checks the real video, sound, subtitles, rights, thumbnail and SEO before Final Video Approval. It reads the files; it changes nothing."
        actions={<VideoPicker id={id} onChange={setId} />}
      />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)]">
        <Card className="min-w-0">
          <CardHeader title="All videos" description="Latest audit of each. Click one to see its checks." />
          <div className="p-2 pt-0">
            {list.isLoading ? (
              <div className="space-y-2 p-2">
                {Array.from({ length: 6 }).map((_, i) => (
                  <Skeleton key={i} className="h-12" />
                ))}
              </div>
            ) : list.error ? (
              <ErrorState error={list.error} onRetry={() => list.refetch()} />
            ) : list.data?.videos.length ? (
              <ul className="max-h-[640px] space-y-1 overflow-y-auto">
                {list.data.videos.map((r) => (
                  <Row key={r.project.id} row={r} active={r.project.id === id} onPick={() => setId(r.project.id)} />
                ))}
              </ul>
            ) : (
              <EmptyState title="No videos yet" description="Approve a topic first." />
            )}
          </div>
        </Card>
        <div className="min-w-0">{id == null ? <Card><EmptyState className="py-16" title="Choose a video" description="Pick one on the left to see its audit." /></Card> : <Detail id={id} />}</div>
      </div>
    </div>
  );
}

function Row({ row, active, onPick }: { row: QualityRow; active: boolean; onPick: () => void }) {
  const res = row.status ? RESULT[row.status] : null;
  return (
    <li>
      <button
        onClick={onPick}
        aria-current={active || undefined}
        className={cn(
          "flex w-full items-center gap-3 rounded-md px-2.5 py-2 text-left transition-colors",
          active ? "bg-accent-soft/50" : "hover:bg-surface-2",
        )}
      >
        <span className={cn("w-9 shrink-0 text-center text-sm font-semibold tabular-nums", row.score == null ? "text-faint" : row.score >= 80 ? "text-success" : row.score >= 60 ? "text-warning" : "text-danger")}>
          {row.score == null ? "—" : Math.round(row.score)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm text-text">
            #{row.project.id} {row.project.seo_title || row.project.title}
          </span>
          <span className="block truncate text-[11px] text-faint">
            {row.project.format === "short" ? "Short" : "Long-form"} · {row.checked_at ? `audited ${timeAgo(row.checked_at)}` : "not audited yet"}
          </span>
        </span>
        {res ? <Badge tone={res.tone}>{row.blocking ? `${row.blocking} blocking` : res.label}</Badge> : <Badge tone="neutral">Not audited</Badge>}
        <ChevronRight className="h-4 w-4 shrink-0 text-faint" aria-hidden />
      </button>
    </li>
  );
}

function Detail({ id }: { id: number }) {
  const q = useQuality(id);
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const run = useMutation({
    mutationFn: () => api.runQuality(id),
    onSuccess: (r) => {
      qc.setQueryData(["quality", id], { project: r.project, report: r.report });
      refresh();
      (r.report?.status === "failed" ? toast.warning : toast.success)(r.message);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  if (q.isLoading) return <Skeleton className="h-[520px]" />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (!q.data) return null;
  const { project, report } = q.data;
  const runButton = (
    <Button variant={report ? "secondary" : "primary"} onClick={() => run.mutate()} loading={run.isPending}>
      <PlayCircle className="h-4 w-4" aria-hidden /> {report ? "Audit again" : "Run the audit"}
    </Button>
  );
  if (!report)
    return (
      <Card>
        <EmptyState
          className="py-16"
          icon={<ShieldCheck className="h-5 w-5" aria-hidden />}
          title={`#${project.id} hasn't been audited`}
          description="The audit checks the finished files. It takes a few seconds and changes nothing."
          action={runButton}
        />
      </Card>
    );
  return <Report project={project} report={report} runButton={runButton} running={run.isPending} />;
}

function Report({ project, report, runButton, running }: { project: Project; report: AuditReport; runButton: React.ReactNode; running: boolean }) {
  const [show, setShow] = useState<"problems" | "all">("problems");
  const res = RESULT[report.status] || { label: report.status, tone: "warning" as const };
  const problems = report.checks.filter((c) => c.status !== "PASS");
  const shown = show === "all" ? report.checks : problems;
  return (
    <div className={cn("space-y-4 transition-opacity", running && "opacity-60")}>
      <Card>
        <div className="flex flex-wrap items-center gap-4 p-4">
          <ScoreRing value={report.score} max={100} size={72} label="Quality score" />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-base font-semibold text-text">#{project.id} {project.seo_title || project.title}</h2>
              <Badge tone={res.tone}>{res.label}</Badge>
            </div>
            <p className="mt-1 flex items-center gap-1.5 text-xs text-faint">
              <Clock className="h-3.5 w-3.5" aria-hidden /> Audited {timeAgo(report.checked_at)} · {report.checks.length} checks, {problems.length} to look at
            </p>
            {report.status === "failed" && <p className="mt-1 text-xs text-muted">While anything blocks, the score is capped at 59 and Final Video Approval is refused.</p>}
          </div>
          {runButton}
        </div>
        {report.maybe_outdated && (
          <p role="note" className="mx-4 mb-4 flex items-start gap-2 rounded-md border border-warning/30 bg-warning/8 p-2.5 text-xs text-muted">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-hidden />
            The video file was made again after this audit. Audit again so the result matches the current video.
          </p>
        )}
      </Card>

      {report.blocking.length > 0 && (
        <Card className="border-danger/30">
          <CardHeader icon={<XCircle className="h-4 w-4 text-danger" aria-hidden />} title="Must be fixed" description="These stop Final Video Approval." />
          <ul className="space-y-2 p-4 pt-0">
            {report.blocking.map((b) => {
              const link = fixLink(b, project.id);
              return (
                <li key={b} className="flex flex-wrap items-start gap-2 rounded-md bg-danger/8 p-2.5 text-sm text-text">
                  <span className="min-w-0 flex-1">{b}</span>
                  {link && (
                    <Link to={link.to} className="text-xs text-accent hover:underline">
                      Fix in {link.label}
                    </Link>
                  )}
                </li>
              );
            })}
          </ul>
        </Card>
      )}

      {report.categories.length > 0 && (
        <Card>
          <CardHeader title="Scores by area" description="Out of 100." />
          <div className="grid gap-3 p-4 pt-0 sm:grid-cols-2">
            {report.categories.map((c) => (
              <div key={c.name}>
                <div className="mb-1 flex items-baseline justify-between text-xs">
                  <span className="text-muted">{c.name}</span>
                  <span className="font-medium tabular-nums text-text">{Math.round(c.score)}</span>
                </div>
                <div className="h-1.5 overflow-hidden rounded-full bg-surface-3">
                  <div
                    className={cn("h-full rounded-full", c.score >= 80 ? "bg-success" : c.score >= 60 ? "bg-warning" : "bg-danger")}
                    style={{ width: `${Math.max(2, Math.min(100, c.score))}%` }}
                  />
                </div>
              </div>
            ))}
          </div>
        </Card>
      )}

      {report.recommendations.length > 0 && (
        <Card>
          <CardHeader icon={<Lightbulb className="h-4 w-4" aria-hidden />} title="How to improve" description="Suggestions, not guarantees of more views." />
          <ul className="list-disc space-y-1.5 p-4 pl-9 pt-0 text-sm text-muted">
            {report.recommendations.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </Card>
      )}

      <Card>
        <CardHeader
          title="Checks"
          action={
            <Segmented
              name="qa-show"
              value={show}
              onChange={setShow}
              options={[
                { value: "problems", label: `Problems (${problems.length})` },
                { value: "all", label: `All (${report.checks.length})` },
              ]}
            />
          }
        />
        <ul className="divide-y divide-border p-4 pt-0">
          {shown.map((c, i) => {
            const link = c.status !== "PASS" ? fixLink(c.check, project.id) : null;
            return (
              <li key={`${c.check}-${i}`} className="flex items-start gap-3 py-2.5 text-sm">
                {c.status === "PASS" ? (
                  <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-label="Passed" />
                ) : c.status === "WARN" ? (
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-label="Warning" />
                ) : (
                  <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-label="Failed" />
                )}
                <div className="min-w-0 flex-1">
                  <p className="font-medium text-text">{c.check}</p>
                  <p className="break-words text-xs text-muted">{c.details}</p>
                  {c.fix && c.status !== "PASS" && <p className="mt-0.5 break-words text-xs text-faint">How to fix: {c.fix}</p>}
                </div>
                {link && (
                  <Link to={link.to} className="shrink-0 text-xs text-accent hover:underline">
                    {link.label}
                  </Link>
                )}
              </li>
            );
          })}
          {!shown.length && <li className="py-6 text-center text-sm text-muted">Nothing to look at. Every check passed.</li>}
        </ul>
      </Card>
    </div>
  );
}
