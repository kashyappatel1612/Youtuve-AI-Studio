import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, motion } from "motion/react";
import {
  AlertTriangle,
  Archive,
  Bookmark,
  Check,
  ChevronDown,
  Compass,
  Copy,
  ExternalLink,
  Eye,
  Lightbulb,
  Loader2,
  Search,
  Send,
  SlidersHorizontal,
  Sparkles,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useMeta, useRefreshStudio, useResearchOptions, useResearchRuns, useSavedTopics } from "@/lib/queries";
import type { Candidate, ResearchRun, SavedTopic } from "@/lib/types";
import { useReducedMotion } from "@/lib/useReducedMotion";
import { cn, formatCompact, timeAgo } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardBody, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog, DialogContent } from "@/components/ui/Dialog";
import { Field, Input, Segmented, Select } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { ScoreBar, ScoreRing } from "@/components/ui/ScoreRing";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";

const SHORT = "Shorts (30-60s)";
const LONG = "Long-form (5-10m)";

export default function ResearchPage() {
  const meta = useMeta();
  const options = useResearchOptions();
  const runs = useResearchRuns();
  const qc = useQueryClient();
  const [runId, setRunId] = useState<string | null>(null);
  const [discoverOpen, setDiscoverOpen] = useState(false);

  const run = useMutation({
    mutationFn: api.runResearch,
    onSuccess: (r) => {
      qc.setQueryData<ResearchRun[]>(["research-runs"], (old) => [r, ...(old || []).filter((x) => x.run_id !== r.run_id)]);
      setRunId(r.run_id);
      toast.success(`Found ${r.candidates.length} topic idea${r.candidates.length === 1 ? "" : "s"} for “${r.query}”.`);
    },
    onError: (e: Error) => toast.error(e.message),
  });

  const current = runs.data?.find((r) => r.run_id === runId) ?? runs.data?.[0] ?? null;

  return (
    <div>
      <PageHeader
        title="Topic Research"
        description="Find topics worth making. Ideas are checked against real web sources, scored, and compared with what's already in your studio."
        actions={
          <Button variant="secondary" onClick={() => setDiscoverOpen(true)}>
            <Compass className="h-4 w-4" /> Auto-discover
          </Button>
        }
      />

      {meta.error || options.error ? (
        <ErrorState error={meta.error || options.error} onRetry={() => (meta.refetch(), options.refetch())} />
      ) : !meta.data || !options.data ? (
        <Skeleton className="h-56" />
      ) : (
        <ResearchForm
          key={options.data.default_provider}
          categories={meta.data.categories}
          languages={meta.data.languages}
          defaultLanguage={meta.data.default_language}
          defaultAudience={meta.data.default_audience}
          options={options.data}
          running={run.isPending}
          onRun={(body) => run.mutate(body)}
        />
      )}

      <div className="mt-8">
        {run.error && !run.isPending && (
          <div role="alert" className="mb-6 flex items-start gap-3 rounded-lg border border-danger/30 bg-danger/8 p-4 text-sm">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="font-medium text-text">Research didn't finish</p>
              <p className="mt-0.5 break-words text-xs text-muted">{run.error.message}</p>
              <p className="mt-1 text-xs text-faint">If the AI is busy or out of quota, wait a minute and try again, or pick another provider under “Audience and AI model”.</p>
            </div>
            <Button size="sm" variant="ghost" aria-label="Dismiss" onClick={() => run.reset()}>
              <X className="h-3.5 w-3.5" />
            </Button>
          </div>
        )}
        {run.isPending ? (
          <Researching seed={run.variables?.seed || ""} count={run.variables?.count || 3} youtube={!!run.variables?.use_youtube} />
        ) : runs.isLoading ? (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {Array.from({ length: 3 }).map((_, i) => (
              <Skeleton key={i} className="h-64" />
            ))}
          </div>
        ) : runs.error ? (
          <ErrorState error={runs.error} onRetry={() => runs.refetch()} />
        ) : current ? (
          <Results run={current} runs={runs.data || []} onPickRun={setRunId} />
        ) : (
          <Card>
            <EmptyState
              icon={<Lightbulb className="h-5 w-5" />}
              title="No research yet"
              description="Type a topic or keyword above, for example “free AI tools for students”, and click Research. Results stay here while the studio is running."
            />
          </Card>
        )}
      </div>

      <SavedTopics />
      {meta.data && <DiscoverDialog open={discoverOpen} onOpenChange={setDiscoverOpen} categories={meta.data.categories} />}
    </div>
  );
}

type RunBody = Parameters<typeof api.runResearch>[0];

function ResearchForm({
  categories,
  languages,
  defaultLanguage,
  defaultAudience,
  options,
  running,
  onRun,
}: {
  categories: string[];
  languages: { key: string; label: string }[];
  defaultLanguage: string;
  defaultAudience: string;
  options: NonNullable<ReturnType<typeof useResearchOptions>["data"]>;
  running: boolean;
  onRun: (b: RunBody) => void;
}) {
  // "Research ideas like this" links from Analytics pass ?seed=.
  const [seed, setSeed] = useState(() => new URLSearchParams(window.location.search).get("seed")?.slice(0, 200) || options.default_seed);
  const [category, setCategory] = useState(categories[0] || "AI");
  const [format, setFormat] = useState<string>(SHORT);
  const [language, setLanguage] = useState(defaultLanguage);
  const [count, setCount] = useState("3");
  const [audience, setAudience] = useState(defaultAudience);
  const [useYoutube, setUseYoutube] = useState(options.youtube.available);
  const [advanced, setAdvanced] = useState(false);
  const [provider, setProvider] = useState(options.default_provider);
  const [model, setModel] = useState(options.providers.find((p) => p.key === options.default_provider)?.default_model || "");
  const [error, setError] = useState("");
  const check = useMutation({
    mutationFn: () => api.checkProvider(provider, model),
    onSuccess: (r) => (r.ok ? toast.success(r.message) : toast.warning(r.message)),
    onError: (e: Error) => toast.error(e.message),
  });
  const quota = options.youtube.quota_units_per_topic * Number(count);

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (seed.trim().length < 2) {
      setError("Type a topic or keyword to research.");
      return;
    }
    setError("");
    onRun({ seed: seed.trim(), category, audience, count: Number(count), format, language, provider, model, use_youtube: useYoutube && options.youtube.available });
  };

  return (
    <Card className="relative overflow-clip">
      <div aria-hidden className="pointer-events-none absolute -right-24 -top-24 h-64 w-64 rounded-full bg-accent/10 blur-3xl" />
      <form onSubmit={submit} className="relative space-y-5 p-5">
        <div>
          <label htmlFor="seed" className="mb-1.5 block text-xs font-medium text-muted">
            Topic, keyword or trend
          </label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <div className="relative flex-1">
              <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-faint" />
              <Input
                id="seed"
                value={seed}
                onChange={(e) => setSeed(e.target.value)}
                maxLength={200}
                placeholder="e.g. free AI tools for students, UPI scams, local LLMs"
                className="h-12 pl-10 text-base"
                aria-invalid={!!error}
              />
            </div>
            <Button type="submit" variant="primary" size="lg" className="h-12 sm:w-40" loading={running}>
              {!running && <Sparkles className="h-4 w-4" />} {running ? "Researching" : "Research"}
            </Button>
          </div>
          {error && <p className="mt-1.5 text-xs text-danger">{error}</p>}
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Format">
            <Segmented
              name="research-format"
              value={format}
              onChange={setFormat}
              options={[
                { value: SHORT, label: "Short" },
                { value: LONG, label: "Long-form" },
              ]}
            />
          </Field>
          <Field label="Category" htmlFor="r-cat">
            <Select id="r-cat" value={category} onChange={(e) => setCategory(e.target.value)}>
              {categories.map((c) => (
                <option key={c}>{c}</option>
              ))}
            </Select>
          </Field>
          <Field label="Language" htmlFor="r-lang">
            <Select id="r-lang" value={language} onChange={(e) => setLanguage(e.target.value)}>
              {languages.map((l) => (
                <option key={l.key} value={l.key}>
                  {l.label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Ideas">
            <Segmented name="research-count" value={count} onChange={setCount} options={["1", "3", "5"].map((v) => ({ value: v, label: v }))} />
          </Field>
        </div>

        <label className={cn("flex items-start gap-3 rounded-md border border-border p-3", options.youtube.available ? "cursor-pointer" : "opacity-70")}>
          <input
            type="checkbox"
            className="mt-0.5 h-4 w-4 accent-[hsl(var(--accent))]"
            checked={useYoutube && options.youtube.available}
            disabled={!options.youtube.available}
            onChange={(e) => setUseYoutube(e.target.checked)}
          />
          <span className="text-sm">
            <span className="font-medium text-text">Score with real YouTube data</span>
            <span className="block text-xs text-muted">
              {options.youtube.available
                ? `Measures demand and competition from the videos YouTube ranks for each idea. Uses about ${quota} of your 10,000 daily quota units.`
                : options.youtube.reason || "Connect YouTube in Settings to use real search data."}
            </span>
          </span>
        </label>

        <div>
          <button
            type="button"
            onClick={() => setAdvanced((v) => !v)}
            className="flex items-center gap-1.5 text-xs font-medium text-muted hover:text-text"
            aria-expanded={advanced}
          >
            <SlidersHorizontal className="h-3.5 w-3.5" /> Audience and AI model
            <ChevronDown className={cn("h-3.5 w-3.5 transition-transform", advanced && "rotate-180")} />
          </button>
          {advanced && (
            <div className="mt-3 grid grid-cols-1 gap-4 md:grid-cols-[2fr_1fr_1.4fr_auto] md:items-end">
              <Field label="Who it's for" htmlFor="r-aud">
                <Input id="r-aud" value={audience} maxLength={300} onChange={(e) => setAudience(e.target.value)} />
              </Field>
              <Field label="AI provider" htmlFor="r-prov">
                <Select
                  id="r-prov"
                  value={provider}
                  onChange={(e) => {
                    setProvider(e.target.value);
                    setModel(options.providers.find((p) => p.key === e.target.value)?.default_model || "");
                  }}
                >
                  {options.providers.map((p) => (
                    <option key={p.key} value={p.key}>
                      {p.key[0].toUpperCase() + p.key.slice(1)}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Model" htmlFor="r-model">
                <Input id="r-model" value={model} maxLength={100} onChange={(e) => setModel(e.target.value)} />
              </Field>
              <Button type="button" variant="outline" loading={check.isPending} onClick={() => check.mutate()}>
                Test
              </Button>
            </div>
          )}
        </div>
      </form>
    </Card>
  );
}

function Researching({ seed, count, youtube }: { seed: string; count: number; youtube: boolean }) {
  const [secs, setSecs] = useState(0);
  const reduced = useReducedMotion();
  useEffect(() => {
    const t = setInterval(() => setSecs((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, []);
  // Honest progress: what is happening, not a made-up percentage.
  const steps = ["Gathering sources from the web", "Writing topic ideas with the AI", ...(youtube ? ["Measuring YouTube demand and competition"] : []), "Checking for topics you already have"];
  const active = Math.min(steps.length - 1, Math.floor(secs / 12));
  return (
    <Card aria-live="polite">
      <CardBody className="flex flex-col items-center gap-5 py-10 text-center">
        <div className="relative grid h-14 w-14 place-items-center">
          {!reduced && <span className="absolute inset-0 animate-ping rounded-full bg-accent/20" />}
          <span className="relative grid h-14 w-14 place-items-center rounded-full bg-accent-soft text-accent">
            <Sparkles className="h-6 w-6" />
          </span>
        </div>
        <div>
          <p className="text-base font-medium text-text">Researching “{seed}”</p>
          <p className="mt-1 text-xs text-muted">
            {count} idea{count === 1 ? "" : "s"} · {secs}s so far. This usually takes under a minute; a local AI can be slower.
          </p>
        </div>
        <ol className="w-full max-w-sm space-y-2 text-left">
          {steps.map((s, i) => (
            <li key={s} className={cn("flex items-center gap-2.5 text-sm", i < active ? "text-muted" : i === active ? "text-text" : "text-faint")}>
              {i < active ? (
                <Check className="h-4 w-4 text-success" />
              ) : i === active ? (
                <Loader2 className="h-4 w-4 animate-spin text-accent" />
              ) : (
                <span className="h-4 w-4 rounded-full border border-border" />
              )}
              {s}
            </li>
          ))}
        </ol>
      </CardBody>
    </Card>
  );
}

type Filter = "all" | "new" | "saved" | "dismissed";

function Results({ run, runs, onPickRun }: { run: ResearchRun; runs: ResearchRun[]; onPickRun: (id: string) => void }) {
  const [filter, setFilter] = useState<Filter>("all");
  const [fmt, setFmt] = useState<"" | "short" | "long">("");
  const [open, setOpen] = useState<Candidate | null>(null);
  const items = useMemo(
    () =>
      run.candidates
        .filter((c) => (filter === "all" ? c.status !== "dismissed" : c.status === filter) && (!fmt || c.format === fmt))
        .sort((a, b) => b.scores.composite - a.scores.composite),
    [run, filter, fmt],
  );
  const openFresh = open ? run.candidates.find((c) => c.index === open.index) || null : null;
  const counts = {
    new: run.candidates.filter((c) => c.status === "new").length,
    saved: run.candidates.filter((c) => c.status === "saved").length,
    dismissed: run.candidates.filter((c) => c.status === "dismissed").length,
  };

  return (
    <section aria-label="Research results">
      <div className="mb-4 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold text-text">Ideas for “{run.query}”</h2>
          <p className="text-xs text-muted">
            {run.category} · {run.language || "default language"} · {run.source_count} web sources · {run.provider}:{run.model} · {timeAgo(run.created_at)}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {runs.length > 1 && (
            <Select value={run.run_id} onChange={(e) => onPickRun(e.target.value)} className="h-9 w-auto max-w-[220px] text-xs" aria-label="Earlier research">
              {runs.map((r) => (
                <option key={r.run_id} value={r.run_id}>
                  {r.query} · {timeAgo(r.created_at)}
                </option>
              ))}
            </Select>
          )}
          <Select value={fmt} onChange={(e) => setFmt(e.target.value as typeof fmt)} className="h-9 w-auto text-xs" aria-label="Format filter">
            <option value="">All formats</option>
            <option value="short">Shorts</option>
            <option value="long">Long-form</option>
          </Select>
          <div className="flex rounded-md border border-border p-0.5 text-xs" role="group" aria-label="Status filter">
            {(["all", "new", "saved", "dismissed"] as Filter[]).map((f) => (
              <button
                key={f}
                onClick={() => setFilter(f)}
                aria-pressed={filter === f}
                className={cn("rounded-sm px-2.5 py-1 capitalize", filter === f ? "bg-surface-3 text-text" : "text-muted hover:text-text")}
              >
                {f}
                {f !== "all" && counts[f] > 0 ? ` ${counts[f]}` : ""}
              </button>
            ))}
          </div>
        </div>
      </div>

      {run.warnings.length > 0 && (
        <details className="mb-4 rounded-md border border-border bg-surface px-4 py-2.5 text-xs text-muted">
          <summary className="cursor-pointer">Notes from the source lookup ({run.warnings.length})</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            {run.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </details>
      )}

      {items.length === 0 ? (
        <Card>
          <EmptyState icon={<Search className="h-5 w-5" />} title="No ideas match this filter" />
        </Card>
      ) : (
        <motion.div layout className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          <AnimatePresence initial={false}>
            {items.map((c) => (
              <CandidateCard key={`${run.run_id}-${c.index}`} run={run} c={c} onOpen={() => setOpen(c)} />
            ))}
          </AnimatePresence>
        </motion.div>
      )}
      {openFresh && <CandidateDetail run={run} c={openFresh} onClose={() => setOpen(null)} />}
    </section>
  );
}

function useCandidateAction(run: ResearchRun) {
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  return useMutation({
    mutationFn: ({ index, action }: { index: number; action: "save" | "approve" | "dismiss" | "restore" }) => api.candidateAction(run.run_id, index, action),
    onSuccess: (r) => {
      qc.setQueryData<ResearchRun[]>(["research-runs"], (old) => (old || []).map((x) => (x.run_id === r.run.run_id ? r.run : x)));
      toast.success(r.message);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });
}

function CandidateCard({ run, c, onOpen }: { run: ResearchRun; c: Candidate; onOpen: () => void }) {
  const act = useCandidateAction(run);
  const [confirmApprove, setConfirmApprove] = useState(false);
  const busy = act.isPending;
  return (
    <motion.div layout initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, scale: 0.97 }} transition={{ duration: 0.2 }}>
      <Card className={cn("card-hover flex h-full flex-col", c.status === "dismissed" && "opacity-60")}>
        <div className="flex items-start gap-3 p-5 pb-3">
          <ScoreRing value={c.scores.composite} label="Topic score" />
          <div className="min-w-0 flex-1">
            <div className="mb-1 flex flex-wrap gap-1.5">
              <Badge tone={c.format === "short" ? "accent" : "info"}>{c.format === "short" ? "Short" : "Long-form"}</Badge>
              {c.status === "saved" && <Badge tone="success">Saved #{c.saved_idea_id}</Badge>}
              {c.market ? <Badge tone="success">Real YouTube data</Badge> : <Badge>AI estimate</Badge>}
            </div>
            <button onClick={onOpen} className="text-left text-sm font-semibold leading-snug text-text hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40">
              {c.title}
            </button>
          </div>
        </div>

        <div className="flex-1 space-y-3 px-5">
          {c.duplicate && (
            <p className={cn("flex items-start gap-1.5 rounded-md p-2 text-xs", c.duplicate.is_duplicate ? "bg-danger/10 text-danger" : "bg-warning/10 text-warning")}>
              <Copy className="mt-0.5 h-3.5 w-3.5 shrink-0" /> {c.duplicate.warning}
            </p>
          )}
          {c.market ? (
            <div className="grid grid-cols-3 gap-2">
              <Signal label="Demand" value={c.market.demand} hint="Median views per day of the videos YouTube ranks for this title" />
              <Signal label="Competition" value={c.market.competition} hint="Share of top results from very large channels" invert />
              <Signal label="Opportunity" value={c.market.opportunity} />
            </div>
          ) : (
            <div className="space-y-2">
              <ScoreBar label="Relevance" value={c.scores.relevance} />
              <ScoreBar label="Audience interest" value={c.scores.audience_interest} />
              <ScoreBar label="Originality" value={c.scores.originality} />
            </div>
          )}
          {c.angle_notes && <p className="line-clamp-3 text-xs leading-relaxed text-muted">{c.angle_notes}</p>}
          {c.claim_warnings.length > 0 && (
            <p className="flex items-center gap-1.5 text-xs text-warning">
              <AlertTriangle className="h-3.5 w-3.5" /> {c.claim_warnings.length} claim{c.claim_warnings.length === 1 ? "" : "s"} to verify
            </p>
          )}
        </div>

        <div className="mt-4 flex items-center gap-2 border-t border-border p-3">
          <Button size="sm" variant="ghost" onClick={onOpen}>
            <Eye className="h-3.5 w-3.5" /> Details
          </Button>
          <div className="ml-auto flex gap-2">
            {c.status === "dismissed" ? (
              <Button size="sm" variant="ghost" loading={busy} onClick={() => act.mutate({ index: c.index, action: "restore" })}>
                Restore
              </Button>
            ) : c.status === "new" ? (
              <>
                <Button size="sm" variant="ghost" aria-label="Dismiss idea" title="Dismiss" disabled={busy} onClick={() => act.mutate({ index: c.index, action: "dismiss" })}>
                  <X className="h-3.5 w-3.5" />
                </Button>
                <Button size="sm" variant="secondary" loading={busy && act.variables?.action === "save"} disabled={busy} onClick={() => act.mutate({ index: c.index, action: "save" })}>
                  <Bookmark className="h-3.5 w-3.5" /> Save
                </Button>
                <Button size="sm" variant="primary" disabled={busy} onClick={() => setConfirmApprove(true)}>
                  <Check className="h-3.5 w-3.5" /> Approve
                </Button>
              </>
            ) : (
              <Link to={`/library?video=${c.saved_idea_id}`}>
                <Button size="sm" variant="secondary">
                  Open video
                </Button>
              </Link>
            )}
          </div>
        </div>
      </Card>
      <ApproveConfirm
        open={confirmApprove}
        onOpenChange={setConfirmApprove}
        title={c.title}
        duplicate={c.duplicate?.warning}
        loading={busy && act.variables?.action === "approve"}
        onConfirm={() => act.mutate({ index: c.index, action: "approve" }, { onSettled: () => setConfirmApprove(false) })}
      />
    </motion.div>
  );
}

function ApproveConfirm({
  open,
  onOpenChange,
  title,
  duplicate,
  loading,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  title: string;
  duplicate?: string;
  loading: boolean;
  onConfirm: () => void;
}) {
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={onOpenChange}
      title="Approve this topic? (Gate 1)"
      description="It is saved as a new video and production starts automatically: script, voiceover, visuals, video, thumbnail and SEO. Nothing is published; it stops at Gate 2 for your final approval."
      confirmLabel="Approve and start production"
      loading={loading}
      onConfirm={onConfirm}
    >
      <p className="rounded-md bg-bg-subtle p-3 text-sm font-medium text-text">{title}</p>
      {duplicate && (
        <p className="mt-3 flex items-start gap-1.5 text-xs text-warning">
          <Copy className="mt-0.5 h-3.5 w-3.5 shrink-0" /> {duplicate}
        </p>
      )}
    </ConfirmDialog>
  );
}

function Signal({ label, value, hint, invert }: { label: string; value: number | null; hint?: string; invert?: boolean }) {
  const has = typeof value === "number";
  const good = has && (invert ? (value as number) <= 4 : (value as number) >= 6);
  const bad = has && (invert ? (value as number) >= 7 : (value as number) <= 3);
  return (
    <div className="rounded-md border border-border bg-bg-subtle p-2 text-center" title={hint}>
      <p className="text-[11px] text-muted">{label}</p>
      <p className={cn("text-sm font-semibold tabular-nums", !has ? "text-faint" : good ? "text-success" : bad ? "text-danger" : "text-text")}>
        {has ? `${value}/10` : "—"}
      </p>
    </div>
  );
}

function CandidateDetail({ run, c, onClose }: { run: ResearchRun; c: Candidate; onClose: () => void }) {
  const act = useCandidateAction(run);
  const [confirmApprove, setConfirmApprove] = useState(false);
  return (
    <Dialog open onOpenChange={(v) => !v && onClose()}>
      <DialogContent title={c.title} description={`${c.category} · ${c.target_format} · for ${c.target_audience || "your audience"}`} className="max-w-3xl">
        <div className="space-y-6">
          <div className="flex flex-wrap items-center gap-4">
            <ScoreRing value={c.scores.composite} size={60} label="Topic score" />
            <div className="min-w-0 flex-1">
              <p className="text-xs font-medium text-muted">Why this score</p>
              <p className="text-sm text-text">{c.scoring_rationale || "—"}</p>
              <p className="mt-1 text-xs text-faint">Based on: {c.score_basis}</p>
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            <ScoreBar label="Relevance" value={c.scores.relevance} />
            <ScoreBar label="Audience interest" value={c.scores.audience_interest} />
            <ScoreBar label="Originality" value={c.scores.originality} />
          </div>
          {c.duplicate && (
            <p className={cn("flex items-start gap-1.5 rounded-md p-3 text-sm", c.duplicate.is_duplicate ? "bg-danger/10 text-danger" : "bg-warning/10 text-warning")}>
              <Copy className="mt-0.5 h-4 w-4 shrink-0" /> {c.duplicate.warning}
            </p>
          )}
          {c.angle_notes && (
            <section>
              <h3 className="mb-1.5 text-xs font-medium text-muted">Angle</h3>
              <p className="whitespace-pre-line text-sm leading-relaxed text-text">{c.angle_notes}</p>
            </section>
          )}
          <div className="grid gap-4 md:grid-cols-2">
            <section>
              <h3 className="mb-1.5 text-xs font-medium text-muted">Competing videos</h3>
              <p className="text-sm leading-relaxed text-muted">{c.competing_videos_summary || "No competitor data was found."}</p>
            </section>
            <section>
              <h3 className="mb-1.5 text-xs font-medium text-muted">Search interest</h3>
              <p className="text-sm leading-relaxed text-muted">{c.search_interest_summary || "Not measured."}</p>
            </section>
          </div>

          {c.market && (
            <section>
              <h3 className="mb-2 text-xs font-medium text-muted">
                Top YouTube results for this title (measured, {c.market.sample_size} videos)
              </h3>
              <div className="grid grid-cols-3 gap-2">
                <Signal label="Demand" value={c.market.demand} />
                <Signal label="Competition" value={c.market.competition} invert />
                <Signal label="Opportunity" value={c.market.opportunity} />
              </div>
              <ul className="mt-3 divide-y divide-border rounded-md border border-border">
                {c.market.top_videos.map((v) => (
                  <li key={v.url || v.title} className="flex items-center gap-3 p-2.5 text-xs">
                    <div className="min-w-0 flex-1">
                      {v.url ? (
                        <a href={v.url} target="_blank" rel="noreferrer noopener" className="line-clamp-1 text-text hover:text-accent hover:underline">
                          {v.title}
                        </a>
                      ) : (
                        <p className="line-clamp-1 text-text">{v.title}</p>
                      )}
                      <p className="text-faint">
                        {v.channel} · {v.published_at}
                      </p>
                    </div>
                    <span className="shrink-0 tabular-nums text-muted">{formatCompact(v.views)} views</span>
                  </li>
                ))}
              </ul>
            </section>
          )}

          {c.claim_warnings.length > 0 && (
            <section className="rounded-md border border-warning/30 bg-warning/8 p-3">
              <h3 className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-warning">
                <AlertTriangle className="h-3.5 w-3.5" /> Claims to verify before making this
              </h3>
              <ul className="list-disc space-y-1 pl-5 text-xs text-text">
                {c.claim_warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </section>
          )}

          <section>
            <h3 className="mb-2 text-xs font-medium text-muted">Sources ({c.references.length})</h3>
            {c.references.length === 0 ? (
              <p className="text-xs text-faint">No web sources were attached to this idea.</p>
            ) : (
              <ul className="space-y-2">
                {c.references.map((r) => (
                  <li key={r.url || r.title} className="text-xs">
                    <div className="flex items-start gap-2">
                      <Badge className="shrink-0">{r.source || "Source"}</Badge>
                      {r.url ? (
                        <a href={r.url} target="_blank" rel="noreferrer noopener" className="text-text hover:text-accent hover:underline">
                          {r.title || r.url} <ExternalLink className="inline h-3 w-3 text-faint" />
                        </a>
                      ) : (
                        <span className="text-text">{r.title}</span>
                      )}
                    </div>
                    {r.reliability && <p className="ml-1 mt-0.5 text-faint">{r.reliability}</p>}
                  </li>
                ))}
              </ul>
            )}
          </section>

          {c.status === "new" && (
            <div className="flex flex-col gap-2 border-t border-border pt-4 sm:flex-row sm:justify-end">
              <Button variant="ghost" disabled={act.isPending} onClick={() => act.mutate({ index: c.index, action: "dismiss" }, { onSuccess: onClose })}>
                <X className="h-4 w-4" /> Dismiss
              </Button>
              <Button variant="secondary" loading={act.isPending && act.variables?.action === "save"} onClick={() => act.mutate({ index: c.index, action: "save" })}>
                <Bookmark className="h-4 w-4" /> Save for later
              </Button>
              <Button variant="primary" disabled={act.isPending} onClick={() => setConfirmApprove(true)}>
                <Check className="h-4 w-4" /> Approve topic
              </Button>
            </div>
          )}
        </div>
        <ApproveConfirm
          open={confirmApprove}
          onOpenChange={setConfirmApprove}
          title={c.title}
          duplicate={c.duplicate?.warning}
          loading={act.isPending && act.variables?.action === "approve"}
          onConfirm={() => act.mutate({ index: c.index, action: "approve" }, { onSettled: () => setConfirmApprove(false) })}
        />
      </DialogContent>
    </Dialog>
  );
}

function SavedTopics() {
  const { data, isLoading, error, refetch } = useSavedTopics();
  const refresh = useRefreshStudio();
  const [reject, setReject] = useState<SavedTopic | null>(null);
  const submit = useMutation({
    mutationFn: (id: number) => api.submitGate(id, "topic"),
    onSuccess: (r) => (toast.success(r.message), refresh()),
    onError: (e: Error) => toast.error(e.message),
  });
  const archive = useMutation({
    mutationFn: (id: number) => api.archiveSavedTopic(id),
    onSuccess: (r) => (toast.success(r.message), setReject(null), refresh()),
    onError: (e: Error) => toast.error(e.message),
  });
  if (!isLoading && !error && (data || []).length === 0) return null;
  return (
    <Card className="mt-8">
      <CardHeader
        icon={<Bookmark className="h-4 w-4" />}
        title="Saved ideas"
        description="Saved from research but not sent for approval yet. Send one to Gate 1 when you're ready."
      />
      <CardBody>
        {error ? (
          <ErrorState error={error} onRetry={() => refetch()} />
        ) : isLoading ? (
          <Skeleton className="h-24" />
        ) : (
          <ul className="divide-y divide-border">
            {(data || []).map((t) => (
              <li key={t.id} className="flex flex-col gap-3 py-3 sm:flex-row sm:items-center">
                <ScoreRing value={t.composite_score} size={40} label="Topic score" />
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-text">{t.title}</p>
                  <p className="text-xs text-muted">
                    #{t.id} · {t.category} · {t.format === "short" ? "Short" : "Long-form"} · {t.references.length} sources · saved {timeAgo(t.created_at)}
                  </p>
                </div>
                <div className="flex gap-2">
                  <Button size="sm" variant="ghost" onClick={() => setReject(t)}>
                    <Archive className="h-3.5 w-3.5" /> Reject
                  </Button>
                  <Button size="sm" variant="primary" loading={submit.isPending && submit.variables === t.id} onClick={() => submit.mutate(t.id)}>
                    <Send className="h-3.5 w-3.5" /> Send to Gate 1
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </CardBody>
      <ConfirmDialog
        open={!!reject}
        onOpenChange={(v) => !v && setReject(null)}
        title="Reject this idea?"
        description="It is archived, not deleted. You can restore it later from the classic studio."
        confirmLabel="Reject idea"
        tone="danger"
        loading={archive.isPending}
        onConfirm={() => reject && archive.mutate(reject.id)}
      >
        {reject && <p className="rounded-md bg-bg-subtle p-3 text-sm text-text">{reject.title}</p>}
      </ConfirmDialog>
    </Card>
  );
}

function DiscoverDialog({ open, onOpenChange, categories }: { open: boolean; onOpenChange: (v: boolean) => void; categories: string[] }) {
  const refresh = useRefreshStudio();
  const [seed, setSeed] = useState("");
  const [category, setCategory] = useState(categories[0] || "AI");
  const [format, setFormat] = useState<string>(SHORT);
  const [count, setCount] = useState("2");
  const discover = useMutation({
    mutationFn: () => api.discoverTopics({ seed, category, format, count: Number(count) }),
    onSuccess: (r) => {
      (r.ids.length ? toast.success : toast.info)(r.message);
      if (r.ids.length) onOpenChange(false);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        title="Auto-discover topics"
        description="The studio researches on its own, skips anything you already have, and sends new topics to the Approval Center (Gate 1). Nothing is produced until you approve one."
      >
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            discover.mutate();
          }}
        >
          <Field label="Starting keyword (optional)" htmlFor="d-seed">
            <Input id="d-seed" value={seed} maxLength={200} onChange={(e) => setSeed(e.target.value)} placeholder="Leave empty to use your channel's niche" />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Category" htmlFor="d-cat">
              <Select id="d-cat" value={category} onChange={(e) => setCategory(e.target.value)}>
                {categories.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </Select>
            </Field>
            <Field label="How many">
              <Segmented name="d-count" value={count} onChange={setCount} options={["1", "2", "3", "5"].map((v) => ({ value: v, label: v }))} />
            </Field>
          </div>
          <Field label="Format">
            <Segmented
              name="d-format"
              value={format}
              onChange={setFormat}
              options={[
                { value: SHORT, label: "Short" },
                { value: LONG, label: "Long-form" },
              ]}
            />
          </Field>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" loading={discover.isPending}>
              <Compass className="h-4 w-4" /> Discover
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
