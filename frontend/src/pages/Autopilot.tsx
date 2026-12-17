import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Circle, ExternalLink, Loader2, RotateCcw, Send, Sparkles } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useOutletContext, useSearchParams } from "react-router";
import { toast } from "sonner";
import type { ShellContext } from "@/components/shell/AppShell";
import { DeleteVideoButton } from "@/components/studio/DeleteVideo";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardBody, CardHeader } from "@/components/ui/Card";
import { Field, Input, Segmented, Select, Textarea } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Progress } from "@/components/ui/Progress";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { api } from "@/lib/api";
import { useMeta } from "@/lib/queries";
import type { AutopilotData, AutopilotRun } from "@/lib/types";
import { cn } from "@/lib/utils";

type Privacy = "private" | "unlisted" | "public";

const PHASE: Record<AutopilotRun["phase"], { label: string; tone: "accent" | "danger" | "warning" | "success" | "info" }> = {
  running: { label: "Making…", tone: "accent" },
  failed: { label: "Stopped", tone: "danger" },
  stopped: { label: "Not running", tone: "warning" },
  ready: { label: "Ready to publish", tone: "success" },
  published: { label: "On YouTube", tone: "info" },
};

export default function AutopilotPage() {
  const [params, setParams] = useSearchParams();
  const selected = Number(params.get("video")) || null;
  const q = useQuery({
    queryKey: ["autopilot"],
    queryFn: api.autopilot,
    refetchInterval: (query) => {
      const runs = (query.state.data as AutopilotData | undefined)?.runs || [];
      const busy = runs.some((r) => r.phase === "running" || r.publishing?.task?.phase === "uploading");
      return busy ? 3000 : false;
    },
  });
  const runs = q.data?.runs || [];
  const current = runs.find((r) => r.id === selected) || runs[0] || null;
  const select = (id: number) => setParams({ video: String(id) }, { replace: true });

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Autopilot"
        title="Make a video"
        description="Type a topic. The studio writes the script, records the voice, finds the visuals, renders the video and writes the title and description. Nothing goes to YouTube until you press Publish."
      />
      <div className="grid gap-6 xl:grid-cols-[minmax(0,380px)_minmax(0,1fr)]">
        <div className="space-y-6">
          <StartForm data={q.data} onStarted={(id) => select(id)} />
          <RunList runs={runs} loading={q.isLoading} current={current?.id ?? null} onSelect={select} />
        </div>
        <div>
          {q.isError ? (
            <ErrorState error={q.error} onRetry={() => q.refetch()} />
          ) : q.isLoading ? (
            <Skeleton className="h-96" />
          ) : current ? (
            <RunDetail run={current} />
          ) : (
            <Card>
              <EmptyState
                icon={<Sparkles className="h-5 w-5" aria-hidden />}
                title="No Autopilot videos yet"
                description="Type a topic on the left and press Make video. You'll see each step here as it runs."
              />
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}

function StartForm({ data, onStarted }: { data: AutopilotData | undefined; onStarted: (id: number) => void }) {
  const { data: meta } = useMeta();
  const { openStepByStep } = useOutletContext<ShellContext>();
  const qc = useQueryClient();
  const [topic, setTopic] = useState("");
  const [format, setFormat] = useState("Shorts (30-60s)");
  const [category, setCategory] = useState("AI");
  const [language, setLanguage] = useState("");
  const [visual, setVisual] = useState("");
  const [rate, setRate] = useState("");
  const [audience, setAudience] = useState("");
  const [notes, setNotes] = useState("");
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (meta && !language) setLanguage(meta.default_language);
    if (meta && !audience) setAudience(meta.default_audience);
  }, [meta]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (data && !visual) setVisual(data.default_visual_mode);
    if (data && !rate) setRate(data.default_voice_rate);
  }, [data]); // eslint-disable-line react-hooks/exhaustive-deps

  const start = useMutation({
    mutationFn: api.autopilotStart,
    onSuccess: (run) => {
      setTopic("");
      setNotes("");
      qc.invalidateQueries({ queryKey: ["autopilot"] });
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
      toast.success(`Making video #${run.id}`, { description: "This takes about 5–15 minutes. You can leave this page." });
      onStarted(run.id);
    },
    onError: (e: Error) => setError(e.message),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (topic.trim().length < 3) {
      setError("Type a topic (at least 3 characters).");
      return;
    }
    setError("");
    start.mutate({ topic: topic.trim(), format, category, language, audience, notes, visual_mode: visual, voice_rate: rate });
  };

  if (!meta || !data) {
    return (
      <Card>
        <CardBody className="space-y-3">
          <Skeleton className="h-10" />
          <Skeleton className="h-10" />
          <Skeleton className="h-10" />
        </CardBody>
      </Card>
    );
  }
  return (
    <Card>
      <CardHeader title="New video" icon={<Sparkles className="h-4 w-4" aria-hidden />} />
      <CardBody>
        <form onSubmit={submit} className="space-y-4">
          <Field label="Topic" htmlFor="ap-topic" error={error || undefined} hint="Specific works best, e.g. “3 phone settings that save battery”.">
            <Input id="ap-topic" value={topic} onChange={(e) => setTopic(e.target.value)} maxLength={200} placeholder="What is the video about?" autoFocus />
          </Field>
          <Field label="Format">
            <Segmented name="ap-format" value={format} onChange={setFormat} options={meta.formats.map((f) => ({ value: f.key, label: f.label }))} />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Language" htmlFor="ap-lang">
              <Select id="ap-lang" value={language} onChange={(e) => setLanguage(e.target.value)}>
                {meta.languages.map((l) => (
                  <option key={l.key} value={l.key}>
                    {l.label}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="Category" htmlFor="ap-cat">
              <Select id="ap-cat" value={category} onChange={(e) => setCategory(e.target.value)}>
                {meta.categories.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </Select>
            </Field>
          </div>
          <Field label="Where visuals come from" htmlFor="ap-visual">
            <Select id="ap-visual" value={visual} onChange={(e) => setVisual(e.target.value)}>
              {data.visual_modes.map((m) => (
                <option key={m.key} value={m.key}>
                  {m.label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Voiceover speed" htmlFor="ap-rate" hint="+0% is natural. Shorts often sound better at +5% to +10%.">
            <Select id="ap-rate" value={rate} onChange={(e) => setRate(e.target.value)}>
              {data.voice_rates.map((r) => (
                <option key={r} value={r}>
                  {r === "+0%" ? "Normal (+0%)" : `${r.startsWith("-") ? "Slower" : "Faster"} (${r})`}
                </option>
              ))}
            </Select>
          </Field>
          <button type="button" className="text-xs text-accent hover:underline" onClick={() => setMore((m) => !m)} aria-expanded={more}>
            {more ? "Fewer options" : "Audience and notes (optional)"}
          </button>
          {more && (
            <div className="space-y-4">
              <Field label="Audience" htmlFor="ap-aud">
                <Input id="ap-aud" value={audience} onChange={(e) => setAudience(e.target.value)} maxLength={200} />
              </Field>
              <Field label="Notes for the AI" htmlFor="ap-notes">
                <Textarea id="ap-notes" value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={2000} placeholder="Angle, points to cover, things to avoid…" />
              </Field>
            </div>
          )}
          {!data.rendering_on && (
            <p className="rounded-md border border-warning/30 bg-warning/10 p-3 text-xs text-warning">
              Video rendering is turned off in Settings, so Autopilot can't make videos until it's on.
            </p>
          )}
          <Button type="submit" variant="primary" className="w-full" loading={start.isPending} disabled={!data.rendering_on}>
            <Sparkles className="h-4 w-4" aria-hidden /> Make video
          </Button>
          <p className="text-center text-xs text-faint">
            Want to check the topic and script yourself first?{" "}
            <button type="button" className="text-accent hover:underline" onClick={openStepByStep}>
              Make it step by step
            </button>
          </p>
        </form>
      </CardBody>
    </Card>
  );
}

function RunList({ runs, loading, current, onSelect }: { runs: AutopilotRun[]; loading: boolean; current: number | null; onSelect: (id: number) => void }) {
  if (loading) return <Skeleton className="h-40" />;
  if (!runs.length) return null;
  return (
    <Card>
      <CardHeader title="Your Autopilot videos" />
      <CardBody className="p-2">
        <ul className="space-y-1">
          {runs.map((r) => (
            <li key={r.id}>
              <button
                type="button"
                onClick={() => onSelect(r.id)}
                className={cn(
                  "flex w-full items-center justify-between gap-3 rounded-md px-3 py-2 text-left text-sm transition-colors",
                  r.id === current ? "bg-surface-3 text-text" : "text-muted hover:bg-surface-2 hover:text-text",
                )}
                aria-current={r.id === current || undefined}
              >
                <span className="min-w-0 truncate">
                  <span className="text-faint">#{r.id}</span> {r.seo_title || r.title}
                </span>
                <Badge tone={PHASE[r.phase].tone} className="shrink-0">
                  {PHASE[r.phase].label}
                </Badge>
              </button>
            </li>
          ))}
        </ul>
      </CardBody>
    </Card>
  );
}

function RunDetail({ run }: { run: AutopilotRun }) {
  const qc = useQueryClient();
  const done = run.steps.filter((s) => s.state === "done").length;
  const retry = useMutation({
    mutationFn: () => api.autopilotRetry(run.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["autopilot"] });
      toast.success("Continuing from where it stopped");
    },
    onError: (e: Error) => toast.error(e.message),
  });

  return (
    <Card>
      <CardHeader
        title={
          <span className="flex flex-wrap items-center gap-2">
            <span className="text-faint">#{run.id}</span> {run.seo_title || run.title}
            <Badge tone={PHASE[run.phase].tone}>{PHASE[run.phase].label}</Badge>
          </span>
        }
        description={`${run.format === "short" ? "Short" : "Long-form"} · ${run.language || "default language"}${run.voice_rate ? ` · voice ${run.voice_rate}` : ""}`}
        action={<DeleteVideoButton id={run.id} title={run.title} />}
      />
      <CardBody className="space-y-5">
        <div className="space-y-3">
          <Progress value={(done / run.steps.length) * 100} tone={run.phase === "failed" ? "danger" : run.phase === "ready" || run.phase === "published" ? "success" : "accent"} />
          <ol className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
            {run.steps.map((s) => (
              <li key={s.key} className="flex items-center gap-2 text-sm">
                {s.state === "done" ? (
                  <CheckCircle2 className="h-4 w-4 text-success" aria-hidden />
                ) : s.state === "active" ? (
                  <Loader2 className="h-4 w-4 animate-spin text-accent" aria-hidden />
                ) : s.state === "failed" ? (
                  <AlertTriangle className="h-4 w-4 text-danger" aria-hidden />
                ) : (
                  <Circle className="h-4 w-4 text-faint" aria-hidden />
                )}
                <span className={s.state === "waiting" ? "text-faint" : "text-text"}>{s.label}</span>
                <span className="sr-only">({s.state})</span>
              </li>
            ))}
          </ol>
        </div>

        {run.phase === "running" && (
          <p className="text-sm text-muted">Working on it. Shorts take about 5–15 minutes; you can leave this page and come back.</p>
        )}
        {(run.phase === "failed" || run.phase === "stopped") && (
          <div className="space-y-3 rounded-md border border-danger/30 bg-danger/5 p-4">
            <p className="text-sm text-text">{run.message || "It stopped before the video was finished."}</p>
            <div className="flex flex-wrap gap-2">
              <Button variant="primary" onClick={() => retry.mutate()} loading={retry.isPending}>
                <RotateCcw className="h-4 w-4" aria-hidden /> Try again
              </Button>
              <Link to={`/production?video=${run.id}`} className="inline-flex h-9 items-center px-3 text-sm text-accent hover:underline">
                Open in Video Production
              </Link>
            </div>
            <p className="text-xs text-faint">Try again continues from the step that stopped; finished steps are kept.</p>
          </div>
        )}
        {(run.phase === "ready" || run.phase === "published") && <Finished run={run} />}
      </CardBody>
    </Card>
  );
}

function Finished({ run }: { run: AutopilotRun }) {
  const qc = useQueryClient();
  const [privacy, setPrivacy] = useState<Privacy>("private");
  const pub = run.publishing;
  const task = pub?.task;
  const uploading = task?.phase === "uploading";
  const publish = useMutation({
    mutationFn: () => api.autopilotPublish(run.id, { privacy }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["autopilot"] });
      toast.success("Uploading to YouTube");
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const blocked = !pub?.connected || (pub?.blockers.length ?? 0) > 0;

  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,280px)_minmax(0,1fr)]">
      <div>
        {run.video_url ? (
          <video
            src={run.video_url}
            controls
            preload="metadata"
            poster={run.thumbnail_url || undefined}
            className={cn("w-full rounded-md border border-border bg-black", run.format === "short" ? "aspect-[9/16]" : "aspect-video")}
          />
        ) : (
          <p className="text-sm text-muted">The video file is missing.</p>
        )}
      </div>
      <div className="min-w-0 space-y-4">
        <div className="space-y-1">
          <p className="text-xs font-medium text-muted">Title</p>
          <p className="text-sm text-text">{run.seo_title || run.title}</p>
        </div>
        <div className="space-y-1">
          <p className="text-xs font-medium text-muted">Description</p>
          <p className="max-h-40 overflow-y-auto whitespace-pre-line text-sm text-text">{run.seo_description || "—"}</p>
        </div>
        {run.seo_hashtags && <p className="text-sm text-accent">{run.seo_hashtags}</p>}
        <Link to={`/seo?video=${run.id}`} className="inline-block text-xs text-accent hover:underline">
          Edit title or description
        </Link>

        <div className="space-y-3 border-t border-border pt-4">
          {pub?.uploaded ? (
            <div className="space-y-2">
              <p className="flex items-center gap-2 text-sm text-success">
                <CheckCircle2 className="h-4 w-4" aria-hidden /> On YouTube as {pub.uploaded.privacy || "uploaded"}.
              </p>
              <a href={`https://www.youtube.com/watch?v=${pub.uploaded.video_id}`} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sm text-accent hover:underline">
                Open on YouTube <ExternalLink className="h-3.5 w-3.5" aria-hidden />
              </a>
            </div>
          ) : (
            <>
              <Field label="Who can see it">
                <Segmented<Privacy>
                  name={`ap-privacy-${run.id}`}
                  value={privacy}
                  onChange={setPrivacy}
                  options={[
                    { value: "private", label: "Private" },
                    { value: "unlisted", label: "Unlisted" },
                    { value: "public", label: "Public" },
                  ]}
                />
              </Field>
              {!pub?.connected && (
                <p className="text-xs text-warning">
                  YouTube isn't connected. <Link to="/publishing" className="text-accent hover:underline">Connect it in Publishing Center</Link>.
                </p>
              )}
              {!!pub?.blockers.length && <p className="text-xs text-warning">Can't publish yet: {pub.blockers.join("; ")}.</p>}
              {task?.phase === "failed" && <p className="text-xs text-danger">Upload failed: {task.message}</p>}
              {uploading ? (
                <div className="space-y-2">
                  <Progress value={(task?.progress || 0) * 100} />
                  <p className="text-xs text-muted">Uploading… {Math.round((task?.progress || 0) * 100)}%</p>
                </div>
              ) : (
                <Button variant="primary" className="w-full sm:w-auto" onClick={() => publish.mutate()} loading={publish.isPending} disabled={blocked}>
                  <Send className="h-4 w-4" aria-hidden /> Publish on YouTube
                </Button>
              )}
              <p className="text-xs text-faint">Pressing Publish is your final approval. It uploads only this video, with the settings above.</p>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
