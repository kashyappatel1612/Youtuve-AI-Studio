import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Check,
  ClipboardCopy,
  Clock,
  Download,
  FileText,
  History,
  Lightbulb,
  ListOrdered,
  Mic,
  RotateCcw,
  Save,
  Sparkles,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useRefreshStudio, useScript } from "@/lib/queries";
import type { HookIdea, ScriptData, ScriptVersion } from "@/lib/types";
import { cn, formatDuration, timeAgo } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog, DialogContent } from "@/components/ui/Dialog";
import { Field, Input, Segmented, Select, Textarea } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { Tabs } from "@/components/ui/Tabs";
import { NoVideoChosen, useStudioVideo, VideoPicker } from "@/components/studio/VideoPicker";

const WORDS_PER_SECOND = 2.3;
const SHORT = "Shorts (30-60s)";
const SKIP = ["# ", "## ", "### ", "format:", "**suggested visuals:**", "**editing instructions:**", "suggested visuals:", "editing instructions:"];
const NARRATION_LABEL = /^\**\s*narration\s*(\([^)]*\))?\s*:\s*\**/i;

/** Words the narrator will actually say: same rules as the voiceover (headings and picture/editing notes are skipped). */
function spokenWords(text: string): number {
  let n = 0;
  for (const raw of text.split(/\r?\n/)) {
    let line = raw.trim();
    if (!line || SKIP.some((p) => line.toLowerCase().startsWith(p))) continue;
    const m = line.match(NARRATION_LABEL);
    if (m) line = line.slice(m[0].length).replace(/^\*+/, "").trim();
    n += line.split(/\s+/).filter(Boolean).length;
  }
  return n;
}

export default function ScriptStudio() {
  const { id, setId } = useStudioVideo();
  const q = useScript(id);
  return (
    <div>
      <PageHeader
        title="Script Studio"
        description="Write or generate the script. Every save keeps the earlier version in history."
        actions={<VideoPicker id={id} onChange={setId} />}
      />
      {id == null ? (
        <NoVideoChosen what="write its script" />
      ) : q.isLoading ? (
        <div className="grid gap-4 lg:grid-cols-[1.4fr_1fr]">
          <Skeleton className="h-[560px]" />
          <Skeleton className="h-[560px]" />
        </div>
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : q.data ? (
        // Re-mount the editor when the video or the saved version changes, so it starts from what's saved.
        <Workspace key={`${id}-${q.data.script.version}-${q.data.script.status}`} data={q.data} />
      ) : null}
    </div>
  );
}

function Workspace({ data }: { data: ScriptData }) {
  const id = data.project.id;
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const s = data.script;
  const [content, setContent] = useState(s.content);
  const [title, setTitle] = useState(s.title);
  const [format, setFormat] = useState(s.format === SHORT ? SHORT : data.formats.find((f) => f !== SHORT) || s.format);
  const [language, setLanguage] = useState(s.language);
  const [side, setSide] = useState<"scenes" | "hooks" | "history">("scenes");
  const [genOpen, setGenOpen] = useState(false);

  const dirty = content !== s.content || title !== s.title || format !== s.format || language !== s.language;
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const afterChange = (r: ScriptData & { message: string }) => {
    qc.setQueryData(["script", id], r);
    refresh();
    toast.success(r.message);
  };
  const save = useMutation({
    mutationFn: () => api.saveScript(id, { content, title, format, language }),
    onSuccess: afterChange,
    onError: (e: Error) => toast.error(e.message),
  });

  const allWords = useMemo(() => content.split(/\s+/).filter(Boolean).length, [content]);
  const spoken = useMemo(() => (dirty ? spokenWords(content) : s.spoken_words), [content, dirty, s.spoken_words]);
  const isShort = format === SHORT;
  const est = Math.round(spoken / WORDS_PER_SECOND);
  const tooLongShort = isShort && est > 60;

  const copy = async () => {
    await navigator.clipboard.writeText(content);
    toast.success("Script copied.");
  };
  const exportTxt = () => {
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `video-${id}-script-v${s.version || 1}.txt`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  return (
    <div className="space-y-4">
      {data.busy && (
        <div role="status" className="flex items-start gap-3 rounded-lg border border-warning/30 bg-warning/8 p-3 text-sm">
          <Clock className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
          <p className="text-muted">{data.busy} Saving and generating are paused until then.</p>
        </div>
      )}
      {!data.topic_approved && (
        <div role="note" className="flex items-start gap-3 rounded-lg border border-info/30 bg-info/8 p-3 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-info" aria-hidden />
          <p className="text-muted">
            This topic isn't approved yet. You can draft the script, but automatic production starts only after{" "}
            <Link className="text-accent underline-offset-2 hover:underline" to="/approvals">
              Gate 1
            </Link>
            .
          </p>
        </div>
      )}

      {data.voiceover_outdated && (
        <div role="note" className="flex flex-wrap items-start gap-3 rounded-lg border border-warning/30 bg-warning/8 p-3 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
          <p className="min-w-[14rem] flex-1 text-muted">
            The voiceover doesn't match this script: its subtitles have {data.voiceover_outdated.voiceover_words} words, the script's
            narration has {data.voiceover_outdated.script_words}. It was probably made from another version. Make a new voiceover so
            the video says what the script says.
          </p>
          <Link to={`/voice?video=${id}`}>
            <Button size="sm" variant="secondary">
              <Mic className="h-3.5 w-3.5" aria-hidden /> Open Voice Studio
            </Button>
          </Link>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1.45fr)_minmax(0,1fr)]">
        {/* Editor */}
        <Card className="flex min-h-[560px] flex-col">
          <div className="flex flex-wrap items-center gap-2 border-b border-border px-4 py-3">
            <FileText className="h-4 w-4 text-accent" aria-hidden />
            <span className="text-sm font-medium">{s.exists ? `Version ${s.version}` : "New script"}</span>
            {s.exists && <Badge tone={s.status.startsWith("Generated") ? "accent" : "neutral"}>{s.status}</Badge>}
            {s.exists && s.provider && s.provider !== "manual" && (
              <span className="text-xs text-faint">
                by {s.provider}
                {s.model ? ` · ${s.model}` : ""}
              </span>
            )}
            {dirty && <Badge tone="warning">Unsaved changes</Badge>}
            <div className="ml-auto flex gap-1">
              <Button size="sm" variant="ghost" onClick={copy} disabled={!content} aria-label="Copy script">
                <ClipboardCopy className="h-3.5 w-3.5" aria-hidden /> Copy
              </Button>
              <Button size="sm" variant="ghost" onClick={exportTxt} disabled={!content} aria-label="Download script as text">
                <Download className="h-3.5 w-3.5" aria-hidden /> Export
              </Button>
            </div>
          </div>

          <div className="grid gap-3 border-b border-border p-4 sm:grid-cols-2">
            <Field label="Format">
              <Segmented
                name="script-format"
                value={isShort ? "short" : "long"}
                onChange={(v) => setFormat(v === "short" ? SHORT : data.formats.find((f) => f !== SHORT) || format)}
                options={[
                  { value: "short", label: "Short · 30–60s" },
                  { value: "long", label: "Long · 5–10 min" },
                ]}
              />
            </Field>
            <Field label="Language" htmlFor="script-lang" hint="Also sets the suggested voice.">
              <Select id="script-lang" value={language} onChange={(e) => setLanguage(e.target.value)}>
                {data.languages.map((l) => (
                  <option key={l.key} value={l.key}>
                    {l.label}
                  </option>
                ))}
              </Select>
            </Field>
            <div className="sm:col-span-2">
              <Field label="Script heading" htmlFor="script-title">
                <Input id="script-title" value={title} maxLength={150} onChange={(e) => setTitle(e.target.value)} />
              </Field>
            </div>
          </div>

          <div className="flex flex-1 flex-col p-4">
            {!s.exists && !content ? (
              <EmptyState
                className="flex-1"
                icon={<Sparkles className="h-5 w-5" aria-hidden />}
                title="No script yet"
                description="Generate one with the AI (it writes a hook, scenes, an ending and a call to action), or start typing below."
                action={
                  <Button variant="primary" onClick={() => setGenOpen(true)} disabled={!!data.busy}>
                    <Sparkles className="h-4 w-4" aria-hidden /> Generate script
                  </Button>
                }
              />
            ) : null}
            <label htmlFor="script-body" className="sr-only">
              Script text
            </label>
            <Textarea
              id="script-body"
              value={content}
              onChange={(e) => setContent(e.target.value)}
              placeholder="Write your opening hook and narration…"
              spellCheck
              className={cn("min-h-[320px] flex-1 font-mono text-[13px] leading-relaxed", !s.exists && !content && "min-h-[120px]")}
            />
          </div>

          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-border px-4 py-3 text-xs text-muted">
            <span>
              <strong className="text-text">{allWords}</strong> words in editor
            </span>
            <span>
              <strong className="text-text">{spoken}</strong> spoken
            </span>
            <span className={cn(tooLongShort && "text-warning")}>
              ≈ <strong className={cn("text-text", tooLongShort && "text-warning")}>{formatDuration(est) || "0s"}</strong> spoken
            </span>
            {data.voiceover_seconds != null && (
              <span>
                Voiceover: <strong className="text-text">{formatDuration(data.voiceover_seconds)}</strong>
              </span>
            )}
            {tooLongShort && <span className="text-warning">Over 60s: viewers often swipe away.</span>}
            <div className="ml-auto flex gap-2">
              <Button variant="secondary" onClick={() => setGenOpen(true)} disabled={!!data.busy}>
                <Sparkles className="h-4 w-4" aria-hidden /> {s.exists ? "Regenerate" : "Generate"}
              </Button>
              <Button variant="primary" onClick={() => save.mutate()} loading={save.isPending} disabled={!dirty || !content.trim() || !!data.busy}>
                <Save className="h-4 w-4" aria-hidden /> Save
              </Button>
            </div>
          </div>
        </Card>

        {/* Side panel */}
        <Card className="flex min-h-[560px] flex-col">
          <div className="px-4 pt-3">
            <Tabs
              value={side}
              onChange={setSide}
              tabs={[
                { value: "scenes", label: <span className="inline-flex items-center gap-1.5"><ListOrdered className="h-3.5 w-3.5" aria-hidden />Scenes</span>, count: s.scenes.length },
                { value: "hooks", label: <span className="inline-flex items-center gap-1.5"><Lightbulb className="h-3.5 w-3.5" aria-hidden />Hooks</span> },
                { value: "history", label: <span className="inline-flex items-center gap-1.5"><History className="h-3.5 w-3.5" aria-hidden />History</span>, count: data.versions.length },
              ]}
            />
          </div>
          <div className="flex-1 overflow-y-auto p-4">
            {side === "scenes" && <Scenes data={data} />}
            {side === "hooks" && <Hooks id={id} current={s.hook} onInsert={(t) => setContent((c) => `${t}\n\n${c}`)} />}
            {side === "history" && <VersionHistory id={id} versions={data.versions} busy={!!data.busy} dirty={dirty} />}
          </div>
          {s.exists && (
            <div className="border-t border-border p-4">
              <Link to={`/voice?video=${id}`}>
                <Button variant="outline" className="w-full" disabled={dirty}>
                  <Mic className="h-4 w-4" aria-hidden /> {dirty ? "Save first, then make the voiceover" : "Next: make the voiceover"}
                </Button>
              </Link>
            </div>
          )}
        </Card>
      </div>

      <GenerateDialog
        open={genOpen}
        onOpenChange={setGenOpen}
        id={id}
        format={format}
        language={language}
        hasScript={s.exists}
        dirty={dirty}
        onDone={afterChange}
      />
    </div>
  );
}

function Scenes({ data }: { data: ScriptData }) {
  const s = data.script;
  if (!s.scenes.length)
    return (
      <EmptyState
        icon={<ListOrdered className="h-5 w-5" aria-hidden />}
        title="No scene breakdown"
        description="AI-generated scripts come split into scenes with narration and picture ideas. Scripts typed by hand don't have one."
      />
    );
  return (
    <ol className="space-y-3">
      {s.hook && (
        <li className="rounded-md border border-accent/25 bg-accent-soft/40 p-3">
          <p className="text-[11px] font-medium uppercase tracking-wide text-accent">Opening hook</p>
          <p className="mt-1 text-sm text-text">{s.hook}</p>
        </li>
      )}
      {s.scenes.map((sc, i) => (
        <li key={i} className="rounded-md border border-border bg-surface-2/50 p-3">
          <div className="flex items-center gap-2 text-xs">
            <span className="grid h-5 w-5 place-items-center rounded-full bg-surface-3 font-medium text-text">{sc.number}</span>
            {sc.time_range && <span className="text-faint">{sc.time_range}</span>}
            <span className="ml-auto text-faint">{sc.words} words</span>
          </div>
          <p className="mt-2 text-sm text-text">{sc.narration}</p>
          {sc.visuals && (
            <p className="mt-2 text-xs text-muted">
              <span className="font-medium text-faint">Picture: </span>
              {sc.visuals}
            </p>
          )}
          {sc.editing && (
            <p className="mt-1 text-xs text-muted">
              <span className="font-medium text-faint">Editing: </span>
              {sc.editing}
            </p>
          )}
        </li>
      ))}
      {(s.conclusion || s.cta) && (
        <li className="rounded-md border border-border p-3 text-sm">
          {s.conclusion && (
            <>
              <p className="text-[11px] font-medium uppercase tracking-wide text-faint">Ending</p>
              <p className="mt-1 text-text">{s.conclusion}</p>
            </>
          )}
          {s.cta && (
            <>
              <p className="mt-3 text-[11px] font-medium uppercase tracking-wide text-faint">Call to action</p>
              <p className="mt-1 text-text">{s.cta}</p>
            </>
          )}
        </li>
      )}
    </ol>
  );
}

function Hooks({ id, current, onInsert }: { id: number; current: string; onInsert: (t: string) => void }) {
  const m = useMutation({ mutationFn: () => api.scriptHooks(id), onError: (e: Error) => toast.error(e.message) });
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted">
        The first 2–3 seconds decide whether people keep watching. Get three opening lines scored for clarity, curiosity and
        relevance. Uses one AI request; if the AI isn't available you get simpler built-in suggestions.
      </p>
      {current && (
        <div className="rounded-md border border-border p-3">
          <p className="text-[11px] font-medium uppercase tracking-wide text-faint">Current hook</p>
          <p className="mt-1 text-sm">{current}</p>
        </div>
      )}
      <Button variant="secondary" onClick={() => m.mutate()} loading={m.isPending} className="w-full">
        <Lightbulb className="h-4 w-4" aria-hidden /> {m.data ? "Suggest again" : "Suggest hooks"}
      </Button>
      {m.data?.hooks.map((h: HookIdea) => (
        <div key={h.text} className={cn("rounded-md border p-3", h.text === m.data.recommended ? "border-accent/40" : "border-border")}>
          <div className="flex items-start gap-2">
            <p className="flex-1 text-sm text-text">{h.text}</p>
            {h.text === m.data.recommended && <Badge tone="accent">Best</Badge>}
          </div>
          {h.why && <p className="mt-1 text-xs text-muted">{h.why}</p>}
          <div className="mt-2 flex flex-wrap items-center gap-3 text-[11px] text-faint">
            <span>Clarity {h.clarity}</span>
            <span>Curiosity {h.curiosity}</span>
            <span>Relevance {h.relevance}</span>
            <div className="ml-auto flex gap-1">
              <Button
                size="sm"
                variant="ghost"
                onClick={async () => {
                  await navigator.clipboard.writeText(h.text);
                  toast.success("Hook copied.");
                }}
              >
                <ClipboardCopy className="h-3.5 w-3.5" aria-hidden /> Copy
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  onInsert(h.text);
                  toast.info("Added to the top of the script. Edit it in, then Save.");
                }}
              >
                Use
              </Button>
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}

function VersionHistory({ id, versions, busy, dirty }: { id: number; versions: ScriptVersion[]; busy: boolean; dirty: boolean }) {
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [view, setView] = useState<ScriptVersion | null>(null);
  const [confirm, setConfirm] = useState<ScriptVersion | null>(null);
  const restore = useMutation({
    mutationFn: (v: ScriptVersion) => api.restoreScript(id, v.id),
    onSuccess: (r) => {
      qc.setQueryData(["script", id], r);
      refresh();
      toast.success(r.message);
      setConfirm(null);
      setView(null);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  if (!versions.length)
    return <EmptyState icon={<History className="h-5 w-5" aria-hidden />} title="No versions yet" description="Each save or AI generation adds one." />;
  return (
    <>
      <ul className="space-y-2">
        {versions.map((v) => (
          <li key={v.id} className="flex items-center gap-3 rounded-md border border-border p-3">
            <div className="min-w-0 flex-1">
              <p className="flex items-center gap-2 text-sm font-medium">
                Version {v.version} {v.active && <Badge tone="success"><Check className="h-3 w-3" aria-hidden /> Current</Badge>}
              </p>
              <p className="truncate text-xs text-faint">
                {v.status} · {v.word_count} words · {v.provider === "manual" ? "edited by you" : v.provider} · {timeAgo(v.updated_at)}
              </p>
            </div>
            <Button size="sm" variant="ghost" onClick={() => setView(v)}>
              View
            </Button>
          </li>
        ))}
      </ul>
      <Dialog open={!!view} onOpenChange={(o) => !o && setView(null)}>
        {view && (
          <DialogContent title={`Version ${view.version}`} description={`${view.status} · ${view.word_count} words`} className="max-w-2xl">
            <pre className="max-h-[50vh] overflow-auto whitespace-pre-wrap rounded-md border border-border bg-bg-subtle p-3 font-mono text-xs leading-relaxed">
              {view.content}
            </pre>
            {!view.active && (
              <div className="mt-4 flex justify-end">
                <Button variant="primary" onClick={() => setConfirm(view)} disabled={busy || dirty}>
                  <RotateCcw className="h-4 w-4" aria-hidden /> {dirty ? "Save or undo your edits first" : "Restore this version"}
                </Button>
              </div>
            )}
          </DialogContent>
        )}
      </Dialog>
      <ConfirmDialog
        open={!!confirm}
        onOpenChange={(o) => !o && setConfirm(null)}
        title={`Restore version ${confirm?.version}?`}
        description="It becomes a new version; nothing is deleted. If this video already has a voiceover or finished video, those need redoing to match, and any later approvals are reset."
        confirmLabel="Restore"
        loading={restore.isPending}
        onConfirm={() => confirm && restore.mutate(confirm)}
      />
    </>
  );
}

function GenerateDialog({
  open,
  onOpenChange,
  id,
  format,
  language,
  hasScript,
  dirty,
  onDone,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  id: number;
  format: string;
  language: string;
  hasScript: boolean;
  dirty: boolean;
  onDone: (r: ScriptData & { message: string }) => void;
}) {
  const [tone, setTone] = useState("Clear, energetic, practical, zero clickbait");
  const [extra, setExtra] = useState("");
  const [elapsed, setElapsed] = useState(0);
  const m = useMutation({
    mutationFn: () => api.generateScript(id, { format, language, tone, extra }),
    onSuccess: (r) => {
      onDone(r);
      onOpenChange(false);
    },
  });
  useEffect(() => {
    if (!m.isPending) return;
    setElapsed(0);
    const t = setInterval(() => setElapsed((e) => e + 1), 1000);
    return () => clearInterval(t);
  }, [m.isPending]);
  return (
    <Dialog open={open} onOpenChange={(o) => !m.isPending && onOpenChange(o)}>
      <DialogContent
        title={hasScript ? "Write a new script with AI" : "Generate script"}
        description={`${format === SHORT ? "Short, 30–60 seconds" : "Long-form, 5–10 minutes"} · ${language}. Usually 20–60 seconds.`}
      >
        <div className="space-y-4">
          <Field label="Tone and style" htmlFor="gen-tone">
            <Input id="gen-tone" value={tone} maxLength={200} onChange={(e) => setTone(e.target.value)} />
          </Field>
          <Field label="Extra instructions (optional)" htmlFor="gen-extra" hint="For example: mention the free plan limits, end with a question.">
            <Textarea id="gen-extra" value={extra} maxLength={1000} rows={3} onChange={(e) => setExtra(e.target.value)} />
          </Field>
          {hasScript && (
            <p className="rounded-md border border-border bg-surface-2/60 p-3 text-xs text-muted">
              The current script stays in History, so you can restore it. A new script means the voiceover and video need redoing,
              and later approvals are reset.
              {dirty && <strong className="mt-1 block text-warning">Your unsaved edits in the editor will be replaced.</strong>}
            </p>
          )}
          {m.isPending && (
            <p role="status" className="text-xs text-muted">
              Writing the script… {elapsed}s
            </p>
          )}
          {m.error && (
            <p role="alert" className="rounded-md border border-danger/30 bg-danger/8 p-3 text-xs text-danger">
              {(m.error as Error).message}
            </p>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={m.isPending}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => m.mutate()} loading={m.isPending}>
              <Sparkles className="h-4 w-4" aria-hidden /> {hasScript ? "Write new script" : "Generate"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

