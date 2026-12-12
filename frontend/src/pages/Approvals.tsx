import { useMutation } from "@tanstack/react-query";
import {
  ArrowRight,
  CalendarClock,
  Check,
  CheckCircle2,
  ExternalLink,
  FileText,
  Film,
  History,
  Inbox,
  Lightbulb,
  Pencil,
  RotateCcw,
  Search,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useApprovals, useRefreshStudio } from "@/lib/queries";
import type { Decision, HistoryItem, Project, ReviewItem } from "@/lib/types";
import { cn, formatDateTime, formatDuration, timeAgo } from "@/lib/utils";
import { Badge, toneForStatus, type Tone } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardBody, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog, DialogContent } from "@/components/ui/Dialog";
import { Field, Input, Select, Textarea } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { ScoreRing } from "@/components/ui/ScoreRing";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { Tabs } from "@/components/ui/Tabs";

type Tab = "pending" | "ready" | "history";
const keyOf = (i: ReviewItem) => `${i.project.id}:${i.gate}`;

export default function ApprovalsPage() {
  const { data, isLoading, error, refetch } = useApprovals();
  const [params, setParams] = useSearchParams();
  const [tab, setTab] = useState<Tab>((params.get("tab") as Tab) || "pending");
  const [selectedKey, setSelectedKey] = useState<string | null>(params.get("item"));
  const detailRef = useRef<HTMLDivElement>(null);

  const pending = data?.pending ?? [];
  const selected = pending.find((i) => keyOf(i) === selectedKey) ?? pending[0] ?? null;

  useEffect(() => {
    const next = new URLSearchParams(params);
    next.set("tab", tab);
    if (selected && tab === "pending") next.set("item", keyOf(selected));
    else next.delete("item");
    if (next.toString() !== params.toString()) setParams(next, { replace: true });
  }, [tab, selected, params, setParams]);

  const choose = (item: ReviewItem) => {
    setSelectedKey(keyOf(item));
    // On small screens the detail sits below the list: bring it into view.
    if (window.matchMedia("(max-width: 1023px)").matches) {
      requestAnimationFrame(() => detailRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }));
    }
  };

  const gate1 = pending.filter((p) => p.gate === "topic").length;
  const gate2 = pending.filter((p) => p.gate === "final").length;

  return (
    <div>
      <PageHeader
        title="Approval Center"
        description="You decide twice: whether a topic is worth making (Gate 1), and whether the finished video can go out (Gate 2). Everything in between runs on its own."
      />

      <GateFlow gate1={gate1} gate2={gate2} loading={isLoading} />

      <Tabs
        className="mb-5 mt-6"
        value={tab}
        onChange={setTab}
        tabs={[
          { value: "pending", label: "Waiting for you", count: data ? pending.length + data.needs_topic.length : undefined },
          { value: "ready", label: "Ready for Gate 2", count: data?.ready_for_final.length },
          { value: "history", label: "History", count: data ? data.history.filter((h) => h.decision !== "Pending").length : undefined },
        ]}
      />

      {error ? (
        <ErrorState error={error} onRetry={() => refetch()} />
      ) : isLoading || !data ? (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)]">
          <div className="space-y-3">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-20" />
            ))}
          </div>
          <Skeleton className="h-[480px]" />
        </div>
      ) : tab === "pending" ? (
        pending.length === 0 && data.needs_topic.length === 0 ? (
          <Card>
            <EmptyState
              icon={<Inbox className="h-5 w-5" />}
              title="Nothing is waiting for you"
              description="New topics appear here for Gate 1, and finished videos for Gate 2. Find a topic in Topic Research to start a new video."
              action={
                <Link to="/research">
                  <Button variant="primary">
                    <Search className="h-4 w-4" /> Find topics
                  </Button>
                </Link>
              }
            />
          </Card>
        ) : (
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,380px)_minmax(0,1fr)]">
            <div className="space-y-2" role="listbox" aria-label="Videos waiting for a decision">
              {pending.map((item) => (
                <QueueRow key={keyOf(item)} item={item} active={selected ? keyOf(selected) === keyOf(item) : false} onSelect={() => choose(item)} />
              ))}
              {data.needs_topic.length > 0 && <NeedsTopic items={data.needs_topic} />}
            </div>
            <div ref={detailRef} className="min-w-0 scroll-mt-20">
              {selected ? (
                <ReviewPanel key={keyOf(selected)} item={selected} />
              ) : (
                <Card>
                  <EmptyState icon={<CheckCircle2 className="h-5 w-5" />} title="No gate decisions waiting" />
                </Card>
              )}
            </div>
          </div>
        )
      ) : tab === "ready" ? (
        <ReadyForFinal items={data.ready_for_final} />
      ) : (
        <HistoryTable items={data.history.filter((h) => h.decision !== "Pending")} />
      )}
    </div>
  );
}

function GateFlow({ gate1, gate2, loading }: { gate1: number; gate2: number; loading: boolean }) {
  const steps = [
    { icon: Lightbulb, title: "Gate 1 · Topic", text: "You approve the idea", count: gate1, you: true },
    { icon: Sparkles, title: "Automatic production", text: "Script, voice, visuals, video, thumbnail, SEO", you: false },
    { icon: ShieldCheck, title: "Gate 2 · Final video", text: "You approve what goes out", count: gate2, you: true },
    { icon: Send, title: "Publish", text: "Only after your approval", you: false },
  ];
  return (
    <ol className="grid grid-cols-2 gap-2 md:grid-cols-4">
      {steps.map((s, i) => (
        <li
          key={s.title}
          className={cn(
            "relative flex items-start gap-3 rounded-lg border p-3",
            s.you ? "border-accent/30 bg-accent-soft/40" : "border-border bg-surface",
          )}
        >
          <div className={cn("grid h-8 w-8 shrink-0 place-items-center rounded-md", s.you ? "bg-accent text-accent-fg" : "bg-surface-2 text-muted")}>
            <s.icon className="h-4 w-4" aria-hidden />
          </div>
          <div className="min-w-0">
            <p className="flex items-center gap-2 text-sm font-medium text-text">
              {s.title}
              {s.you && typeof s.count === "number" && !loading && s.count > 0 && <Badge tone="warning">{s.count}</Badge>}
            </p>
            <p className="mt-0.5 text-xs text-muted">{s.text}</p>
          </div>
          {i < steps.length - 1 && (
            <ArrowRight className="absolute -right-2.5 top-1/2 hidden h-4 w-4 -translate-y-1/2 text-faint md:block" aria-hidden />
          )}
        </li>
      ))}
    </ol>
  );
}

const gateTone = (g: ReviewItem["gate"]): Tone => (g === "final" ? "accent" : g === "topic" ? "warning" : "neutral");

function QueueRow({ item, active, onSelect }: { item: ReviewItem; active: boolean; onSelect: () => void }) {
  const p = item.project;
  return (
    <button
      role="option"
      aria-selected={active}
      onClick={onSelect}
      className={cn(
        "card-hover flex w-full items-center gap-3 rounded-lg border p-3 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40",
        active ? "border-accent/50 bg-accent-soft/50" : "border-border bg-surface hover:border-border-strong",
      )}
    >
      <div className="relative h-14 w-14 shrink-0 overflow-hidden rounded-md border border-border bg-bg-subtle">
        {p.thumbnail_url ? (
          <img src={p.thumbnail_url} alt="" className="h-full w-full object-cover object-top" loading="lazy" />
        ) : (
          <div className="grid h-full place-items-center text-faint">
            {item.gate === "topic" ? <Lightbulb className="h-5 w-5" /> : <Film className="h-5 w-5" />}
          </div>
        )}
      </div>
      <div className="min-w-0 flex-1">
        <div className="mb-1 flex flex-wrap items-center gap-1.5">
          <Badge tone={gateTone(item.gate)}>{item.gate_number ? `Gate ${item.gate_number}` : "Optional"}</Badge>
          <span className="text-[11px] text-faint">{p.format === "short" ? "Short" : "Long-form"}</span>
        </div>
        <p className="line-clamp-2 text-sm font-medium text-text">{p.title}</p>
        <p className="mt-0.5 text-xs text-muted">
          {item.gate_label} · {timeAgo(item.requested_at || p.updated_at)}
        </p>
      </div>
    </button>
  );
}

function ReviewPanel({ item }: { item: ReviewItem }) {
  const p = item.project;
  const d = item.details;
  const refresh = useRefreshStudio();
  const [notes, setNotes] = useState("");
  const [scheduleOn, setScheduleOn] = useState(false);
  const [when, setWhen] = useState(() => {
    const t = new Date(Date.now() + 24 * 3600_000);
    t.setMinutes(0, 0, 0);
    return toLocalInput(t);
  });
  const [confirm, setConfirm] = useState<Decision | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [quality, setQuality] = useState(item.quality);
  const isFinal = item.gate === "final";
  const blocked = isFinal && !!quality && quality.blocking.length > 0;

  const decide = useMutation({
    mutationFn: (decision: Decision) =>
      api.decide(p.id, {
        gate: item.gate,
        decision,
        notes,
        schedule: isFinal && decision === "Approved" && scheduleOn ? { publish_at_utc: new Date(when).toISOString(), mode: "youtube_schedule_publishAt" } : null,
      }),
    onSuccess: (res) => {
      toast.success(res.message);
      setConfirm(null);
      refresh();
    },
    onError: (e: Error) => {
      toast.error(e.message);
      setConfirm(null);
    },
  });
  const audit = useMutation({
    mutationFn: () => api.qualityAudit(p.id),
    onSuccess: (res) => {
      setQuality(res.quality);
      toast.success(res.message);
    },
    onError: (e: Error) => toast.error(e.message),
  });

  const confirmCopy: Record<Decision, { title: string; text: string; label: string; tone: "primary" | "danger" }> = {
    Approved: isFinal
      ? {
          title: "Approve the final video?",
          text: scheduleOn
            ? `It will be scheduled to publish on YouTube at ${new Date(when).toLocaleString()} (${d.privacy}).`
            : `It becomes ready to upload as ${d.privacy}. Nothing is uploaded until you click Upload in the Publishing Center.`,
          label: scheduleOn ? "Approve and schedule" : "Approve video",
          tone: "primary",
        }
      : {
          title: "Approve this topic?",
          text: "Production starts automatically: script, voiceover, visuals, video, thumbnail and SEO. It stops at Gate 2 for your final approval.",
          label: "Approve topic",
          tone: "primary",
        },
    "Changes Requested": {
      title: "Ask for changes?",
      text: "The video stays at this gate, marked as needing changes. Add a note so you remember what to fix.",
      label: "Request changes",
      tone: "primary",
    },
    Rejected: {
      title: "Reject this?",
      text: "The video is stopped and marked as rejected. It isn't deleted; you can send it back for approval later.",
      label: "Reject",
      tone: "danger",
    },
  };

  return (
    <Card className="overflow-hidden">
      <div className="border-b border-border px-5 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={gateTone(item.gate)}>{item.gate_label}</Badge>
          <Badge tone={toneForStatus(p.status)}>{p.status}</Badge>
          <span className="text-xs text-faint">
            #{p.id} · {p.category} · {p.language || "—"} · {p.format === "short" ? "Short" : "Long-form"}
          </span>
        </div>
        <h2 className="mt-2 text-lg font-semibold leading-snug text-text">{p.title}</h2>
        {item.requested_at && <p className="mt-0.5 text-xs text-muted">Waiting since {formatDateTime(item.requested_at)}</p>}
      </div>

      <div className="space-y-6 p-5">
        {isFinal ? (
          <>
            <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
              <div>
                <p className="mb-2 text-xs font-medium text-muted">Video</p>
                {p.video_url ? (
                  <video
                    src={p.video_url}
                    controls
                    preload="metadata"
                    className={cn("w-full rounded-md border border-border bg-black", p.format === "short" ? "mx-auto max-h-[420px] w-auto" : "aspect-video")}
                  />
                ) : (
                  <div className="grid aspect-video place-items-center rounded-md border border-dashed border-border text-center text-xs text-muted">
                    <div>
                      <Film className="mx-auto mb-2 h-5 w-5" />
                      No finished video file yet
                      {d.audio_url && <audio src={d.audio_url} controls className="mx-auto mt-3 w-56" />}
                    </div>
                  </div>
                )}
                {p.duration_sec ? <p className="mt-1.5 text-xs text-faint">Length {formatDuration(p.duration_sec)}</p> : null}
              </div>
              <div>
                <p className="mb-2 text-xs font-medium text-muted">Thumbnail</p>
                {p.thumbnail_url ? (
                  <img src={p.thumbnail_url} alt={`Thumbnail for ${p.title}`} className="mx-auto max-h-[420px] w-auto max-w-full rounded-md border border-border object-contain" />
                ) : (
                  <div className="grid aspect-video place-items-center rounded-md border border-dashed border-border text-xs text-muted">No thumbnail selected</div>
                )}
              </div>
            </div>

            <section>
              <div className="mb-2 flex items-center justify-between">
                <p className="text-xs font-medium text-muted">What YouTube will show</p>
                <Button size="sm" variant="ghost" onClick={() => setEditOpen(true)}>
                  <Pencil className="h-3.5 w-3.5" /> Edit
                </Button>
              </div>
              <div className="space-y-2 rounded-md border border-border bg-bg-subtle p-4">
                <p className="text-sm font-medium text-text">{d.seo_title || p.title}</p>
                {d.seo_hashtags && <p className="text-xs text-info">{d.seo_hashtags}</p>}
                {d.seo_description ? (
                  <p className="line-clamp-6 whitespace-pre-line text-xs leading-relaxed text-muted">{d.seo_description}</p>
                ) : (
                  <p className="text-xs text-warning">No description yet.</p>
                )}
                <div className="flex flex-wrap gap-1.5 pt-1">
                  <Badge>{d.privacy}</Badge>
                  <Badge>{d.made_for_kids ? "Made for kids" : "Not made for kids"}</Badge>
                  {d.scheduled_utc && (
                    <Badge tone="info">
                      <CalendarClock className="h-3 w-3" /> {formatDateTime(d.scheduled_utc)}
                    </Badge>
                  )}
                </div>
              </div>
            </section>

            <QualityBox quality={quality} running={audit.isPending} onRun={() => audit.mutate()} />
          </>
        ) : (
          <TopicDetails item={item} onEdit={() => setEditOpen(true)} />
        )}

        <section className="rounded-lg border border-border bg-surface-2/40 p-4">
          <Field label="Your note (optional)" htmlFor="review-notes" hint="Saved with the decision in the history.">
            <Textarea
              id="review-notes"
              value={notes}
              maxLength={2000}
              onChange={(e) => setNotes(e.target.value)}
              placeholder={isFinal ? "e.g. Good to go, or what to fix" : "e.g. Focus on free tools only"}
              className="min-h-16"
            />
          </Field>

          {isFinal && (
            <div className="mt-4">
              <label className="flex cursor-pointer items-center gap-2 text-sm text-text">
                <input type="checkbox" className="h-4 w-4 accent-[hsl(var(--accent))]" checked={scheduleOn} onChange={(e) => setScheduleOn(e.target.checked)} />
                Schedule the YouTube publish time
              </label>
              {scheduleOn && (
                <div className="mt-3 max-w-xs">
                  <Field label="Publish at (your local time)" htmlFor="publish-at">
                    <Input id="publish-at" type="datetime-local" value={when} min={toLocalInput(new Date())} onChange={(e) => setWhen(e.target.value)} />
                  </Field>
                </div>
              )}
            </div>
          )}

          {blocked && (
            <p className="mt-4 flex items-start gap-2 rounded-md border border-danger/30 bg-danger/8 p-3 text-xs text-text">
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
              The quality check found problems that must be fixed before this video can be approved. Fix them, then run the check again.
            </p>
          )}

          <div className="mt-4 flex flex-col gap-2 sm:flex-row sm:justify-end">
            <Button variant="ghost" onClick={() => setConfirm("Rejected")} disabled={decide.isPending}>
              <X className="h-4 w-4" /> Reject
            </Button>
            <Button variant="outline" onClick={() => setConfirm("Changes Requested")} disabled={decide.isPending}>
              <RotateCcw className="h-4 w-4" /> Request changes
            </Button>
            <Button variant="primary" onClick={() => setConfirm("Approved")} disabled={decide.isPending || blocked}>
              <Check className="h-4 w-4" /> {isFinal ? "Approve video" : "Approve topic"}
            </Button>
          </div>
        </section>
      </div>

      {confirm && (
        <ConfirmDialog
          open
          onOpenChange={(v) => !v && setConfirm(null)}
          title={confirmCopy[confirm].title}
          description={confirmCopy[confirm].text}
          confirmLabel={confirmCopy[confirm].label}
          tone={confirmCopy[confirm].tone}
          loading={decide.isPending}
          onConfirm={() => decide.mutate(confirm)}
        >
          {notes.trim() && <p className="rounded-md bg-bg-subtle p-3 text-xs text-muted">Note: {notes.trim()}</p>}
        </ConfirmDialog>
      )}
      <EditDialog open={editOpen} onOpenChange={setEditOpen} item={item} />
    </Card>
  );
}

function TopicDetails({ item, onEdit }: { item: ReviewItem; onEdit: () => void }) {
  const d = item.details;
  const claims = d.claim_warnings
    .split(/\n+/)
    .map((c) => c.replace(/^[-•*]\s*/, "").trim())
    .filter(Boolean);
  return (
    <div className="space-y-5">
      <div className="flex items-start gap-4">
        <ScoreRing value={d.composite_score} label="Topic score" size={56} />
        <div className="min-w-0 flex-1">
          <p className="text-xs font-medium text-muted">Topic score</p>
          <p className="mt-0.5 text-sm text-text">
            {d.composite_score == null ? "Not scored. It was added by hand." : d.scoring_rationale || "Scored by the Research Agent."}
          </p>
          {d.target_audience && <p className="mt-1 text-xs text-muted">For: {d.target_audience}</p>}
        </div>
        <Button size="sm" variant="ghost" onClick={onEdit}>
          <Pencil className="h-3.5 w-3.5" /> Edit
        </Button>
      </div>
      {d.notes && (
        <section>
          <p className="mb-1.5 text-xs font-medium text-muted">Angle and notes</p>
          <p className="whitespace-pre-line text-sm leading-relaxed text-text">{d.notes}</p>
        </section>
      )}
      {d.competing_videos_summary && (
        <section>
          <p className="mb-1.5 text-xs font-medium text-muted">What already exists on YouTube</p>
          <p className="text-sm leading-relaxed text-muted">{d.competing_videos_summary}</p>
        </section>
      )}
      {claims.length > 0 && (
        <section className="rounded-md border border-warning/30 bg-warning/8 p-3">
          <p className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-warning">
            <ShieldAlert className="h-3.5 w-3.5" /> Claims to check before you approve
          </p>
          <ul className="list-disc space-y-1 pl-5 text-xs text-text">
            {claims.slice(0, 6).map((c) => (
              <li key={c}>{c}</li>
            ))}
          </ul>
        </section>
      )}
      {d.script_excerpt && (
        <section>
          <p className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-muted">
            <FileText className="h-3.5 w-3.5" /> Script so far
          </p>
          <p className="line-clamp-6 whitespace-pre-line rounded-md bg-bg-subtle p-3 text-xs leading-relaxed text-muted">{d.script_excerpt}</p>
        </section>
      )}
      <section>
        <p className="mb-1.5 text-xs font-medium text-muted">Research sources ({d.references.length})</p>
        {d.references.length === 0 ? (
          <p className="text-xs text-faint">No sources were saved with this topic.</p>
        ) : (
          <ul className="space-y-1.5">
            {d.references.map((r) => (
              <li key={r.url || r.title} className="flex items-start gap-2 text-xs">
                <Badge className="shrink-0">{r.source || "Source"}</Badge>
                {r.url ? (
                  <a href={r.url} target="_blank" rel="noreferrer noopener" className="line-clamp-1 text-text hover:text-accent hover:underline">
                    {r.title || r.url} <ExternalLink className="inline h-3 w-3 text-faint" />
                  </a>
                ) : (
                  <span className="text-text">{r.title}</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function QualityBox({
  quality,
  running,
  onRun,
}: {
  quality: ReviewItem["quality"];
  running: boolean;
  onRun: () => void;
}) {
  return (
    <section className="rounded-lg border border-border p-4">
      <div className="flex items-start gap-4">
        <ScoreRing value={quality?.score ?? null} max={100} size={56} label="Quality score" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-text">Quality check</p>
          <p className="mt-0.5 text-xs text-muted">
            {quality
              ? `${quality.status === "passed" ? "Passed" : quality.status === "failed" ? "Failed" : "Passed with warnings"} · checked ${timeAgo(quality.checked_at)}`
              : "Not checked yet. The check reads the real video, audio, subtitles and thumbnail."}
          </p>
        </div>
        <Button size="sm" variant="secondary" loading={running} onClick={onRun}>
          {quality ? "Check again" : "Run check"}
        </Button>
      </div>
      {quality && quality.blocking.length > 0 && (
        <ul className="mt-3 space-y-1.5">
          {quality.blocking.map((b) => (
            <li key={b} className="flex items-start gap-2 text-xs text-text">
              <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-danger" /> {b}
            </li>
          ))}
        </ul>
      )}
      {quality && quality.recommendations.length > 0 && (
        <div className="mt-3">
          <p className="mb-1 text-xs font-medium text-muted">How to improve</p>
          <ul className="list-disc space-y-1 pl-5 text-xs text-muted">
            {quality.recommendations.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

function EditDialog({ open, onOpenChange, item }: { open: boolean; onOpenChange: (v: boolean) => void; item: ReviewItem }) {
  const p = item.project;
  const d = item.details;
  const refresh = useRefreshStudio();
  const [form, setForm] = useState({
    title: p.title,
    notes: d.notes,
    seo_title: d.seo_title || p.title,
    seo_description: d.seo_description,
    seo_hashtags: d.seo_hashtags,
    privacy: d.privacy,
    made_for_kids: d.made_for_kids,
  });
  const set = <K extends keyof typeof form>(k: K, v: (typeof form)[K]) => setForm((f) => ({ ...f, [k]: v }));
  const save = useMutation({
    mutationFn: () => api.saveApprovalEdits(p.id, { gate: item.gate, ...form }),
    onSuccess: (r) => {
      toast.success(r.message);
      onOpenChange(false);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const isFinal = item.gate === "final";
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        title={isFinal ? "Edit before approving" : "Edit topic"}
        description={isFinal ? "Changes go to YouTube when the video is uploaded. Saving sends it back to this gate for a fresh decision." : undefined}
        className="max-w-xl"
      >
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <Field label="Working title" htmlFor="ed-title">
            <Input id="ed-title" value={form.title} maxLength={150} onChange={(e) => set("title", e.target.value)} required minLength={3} />
          </Field>
          <Field label="Angle and notes" htmlFor="ed-notes">
            <Textarea id="ed-notes" value={form.notes} maxLength={4000} onChange={(e) => set("notes", e.target.value)} />
          </Field>
          {isFinal && (
            <>
              <Field label="YouTube title" htmlFor="ed-seo-title" hint={`${form.seo_title.length}/100`}>
                <Input id="ed-seo-title" value={form.seo_title} maxLength={100} onChange={(e) => set("seo_title", e.target.value)} />
              </Field>
              <Field label="Description" htmlFor="ed-desc" hint={`${form.seo_description.length}/5000`}>
                <Textarea id="ed-desc" value={form.seo_description} maxLength={5000} onChange={(e) => set("seo_description", e.target.value)} className="min-h-32" />
              </Field>
              <Field label="Hashtags" htmlFor="ed-tags" hint="Up to 5 relevant hashtags work best.">
                <Input id="ed-tags" value={form.seo_hashtags} maxLength={300} onChange={(e) => set("seo_hashtags", e.target.value)} />
              </Field>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Visibility" htmlFor="ed-priv">
                  <Select id="ed-priv" value={form.privacy} onChange={(e) => set("privacy", e.target.value as typeof form.privacy)}>
                    <option value="private">Private</option>
                    <option value="unlisted">Unlisted</option>
                    <option value="public">Public</option>
                  </Select>
                </Field>
                <label className="mt-6 flex cursor-pointer items-center gap-2 text-sm text-text">
                  <input type="checkbox" className="h-4 w-4 accent-[hsl(var(--accent))]" checked={form.made_for_kids} onChange={(e) => set("made_for_kids", e.target.checked)} />
                  Made for kids
                </label>
              </div>
            </>
          )}
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" loading={save.isPending}>
              Save changes
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function NeedsTopic({ items }: { items: (Project & { topic_decision: string })[] }) {
  const refresh = useRefreshStudio();
  const submit = useMutation({
    mutationFn: (id: number) => api.submitGate(id, "topic"),
    onSuccess: (r) => {
      toast.success(r.message);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <Card className="mt-4">
      <CardHeader title="Older videos without Topic Approval" description="Send them to Gate 1 to bring them into the normal flow." />
      <CardBody className="space-y-2">
        {items.map((p) => (
          <div key={p.id} className="flex items-center gap-3 rounded-md border border-border p-2.5">
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm text-text">{p.title}</p>
              <p className="text-xs text-muted">
                {p.stage} · {p.topic_decision}
              </p>
            </div>
            <Button size="sm" loading={submit.isPending && submit.variables === p.id} onClick={() => submit.mutate(p.id)}>
              Send to Gate 1
            </Button>
          </div>
        ))}
      </CardBody>
    </Card>
  );
}

function ReadyForFinal({ items }: { items: Project[] }) {
  const refresh = useRefreshStudio();
  const send = useMutation({
    mutationFn: (id: number) => api.submitGate(id, "final"),
    onSuccess: (r) => {
      toast.success(r.message);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  if (items.length === 0) {
    return (
      <Card>
        <EmptyState
          icon={<Film className="h-5 w-5" />}
          title="No finished videos waiting"
          description="When production finishes a video, it shows here so you can send it to Final Video Approval."
        />
      </Card>
    );
  }
  return (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
      {items.map((p) => (
        <Card key={p.id} className="card-hover overflow-hidden">
          <div className="relative aspect-video bg-bg-subtle">
            {p.thumbnail_url ? (
              <img src={p.thumbnail_url} alt="" className="h-full w-full object-cover object-top" loading="lazy" />
            ) : (
              <div className="grid h-full place-items-center text-faint">
                <Film className="h-6 w-6" />
              </div>
            )}
            <Badge className="absolute left-2 top-2" tone={p.has_video ? "success" : "danger"}>
              {p.has_video ? "Video ready" : "No video file"}
            </Badge>
          </div>
          <CardBody className="pt-3">
            <p className="line-clamp-2 text-sm font-medium text-text">{p.title}</p>
            <p className="mt-1 text-xs text-muted">
              #{p.id} · {p.format === "short" ? "Short" : "Long-form"} · {p.status}
            </p>
            {p.last_error && <p className="mt-2 line-clamp-2 text-xs text-danger">{p.last_error}</p>}
            <Button
              className="mt-3 w-full"
              variant={p.has_video ? "primary" : "secondary"}
              disabled={!p.has_video}
              title={p.has_video ? undefined : "Create the video first (Video Production)"}
              loading={send.isPending && send.variables === p.id}
              onClick={() => send.mutate(p.id)}
            >
              Send to Final Video Approval
            </Button>
          </CardBody>
        </Card>
      ))}
    </div>
  );
}

const decisionTone = (d: string): Tone =>
  d === "Approved" ? "success" : d === "Rejected" ? "danger" : d === "Changes Requested" ? "warning" : "neutral";

function HistoryTable({ items }: { items: HistoryItem[] }) {
  const [q, setQ] = useState("");
  const [decision, setDecision] = useState("all");
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return items.filter((h) => (decision === "all" || h.decision === decision) && (!needle || h.title.toLowerCase().includes(needle) || h.notes.toLowerCase().includes(needle)));
  }, [items, q, decision]);
  return (
    <Card>
      <div className="flex flex-col gap-3 border-b border-border p-4 sm:flex-row">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-faint" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search by title or note" className="pl-9" aria-label="Search history" />
        </div>
        <Select value={decision} onChange={(e) => setDecision(e.target.value)} className="sm:w-48" aria-label="Filter by decision">
          <option value="all">All decisions</option>
          <option value="Approved">Approved</option>
          <option value="Changes Requested">Changes requested</option>
          <option value="Rejected">Rejected</option>
        </Select>
      </div>
      {rows.length === 0 ? (
        <EmptyState icon={<History className="h-5 w-5" />} title={items.length ? "No decisions match" : "No decisions yet"} />
      ) : (
        <>
          <table className="hidden w-full text-left text-sm md:table">
            <thead className="text-xs text-muted">
              <tr className="border-b border-border">
                <th className="px-4 py-2.5 font-medium">When</th>
                <th className="px-4 py-2.5 font-medium">Video</th>
                <th className="px-4 py-2.5 font-medium">Gate</th>
                <th className="px-4 py-2.5 font-medium">Decision</th>
                <th className="px-4 py-2.5 font-medium">Note</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((h) => (
                <tr key={h.id} className="border-b border-border/60 last:border-0 hover:bg-surface-2/50">
                  <td className="whitespace-nowrap px-4 py-2.5 text-xs text-muted" title={formatDateTime(h.at)}>
                    {timeAgo(h.at)}
                  </td>
                  <td className="max-w-xs px-4 py-2.5">
                    <Link to={`/library?video=${h.idea_id}`} className="line-clamp-1 text-text hover:text-accent">
                      #{h.idea_id} {h.title}
                    </Link>
                  </td>
                  <td className="whitespace-nowrap px-4 py-2.5 text-xs text-muted">{h.gate_label}</td>
                  <td className="px-4 py-2.5">
                    <Badge tone={decisionTone(h.decision)}>{h.decision}</Badge>
                  </td>
                  <td className="max-w-xs px-4 py-2.5 text-xs text-muted">
                    <span className="line-clamp-2">{h.notes || "—"}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <ul className="divide-y divide-border md:hidden">
            {rows.map((h) => (
              <li key={h.id} className="space-y-1 p-4">
                <div className="flex items-center justify-between gap-2">
                  <Badge tone={decisionTone(h.decision)}>{h.decision}</Badge>
                  <span className="text-xs text-faint">{timeAgo(h.at)}</span>
                </div>
                <p className="text-sm text-text">
                  #{h.idea_id} {h.title}
                </p>
                <p className="text-xs text-muted">
                  {h.gate_label}
                  {h.notes ? ` · ${h.notes}` : ""}
                </p>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

function toLocalInput(d: Date) {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
