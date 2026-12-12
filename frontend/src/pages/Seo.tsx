import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ListOrdered, Save, Send, ShieldCheck, Sparkles, Tags, Wand2, XCircle } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useRefreshStudio, useSeo } from "@/lib/queries";
import type { CheckStatus, SeoData, SeoReview, SeoValues } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Field, Input, Textarea } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { ScoreRing } from "@/components/ui/ScoreRing";
import { Skeleton } from "@/components/ui/Skeleton";
import { ErrorState } from "@/components/ui/States";
import { NoVideoChosen, useStudioVideo, VideoPicker } from "@/components/studio/VideoPicker";

const FIELDS: (keyof SeoValues)[] = ["seo_title", "seo_description", "seo_tags", "seo_hashtags", "seo_chapters", "seo_keywords", "seo_pinned_comment"];

export default function SeoStudio() {
  const { id, setId } = useStudioVideo();
  const q = useSeo(id);
  return (
    <div>
      <PageHeader
        title="SEO Studio"
        description="The title, description, tags and hashtags people see on YouTube, checked before Final Video Approval."
        actions={<VideoPicker id={id} onChange={setId} />}
      />
      {id == null ? (
        <NoVideoChosen what="write its title and description" />
      ) : q.isLoading ? (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
          <Skeleton className="h-[560px]" />
          <Skeleton className="h-[560px]" />
        </div>
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : q.data ? (
        <Editor key={q.data.project.id} data={q.data} />
      ) : null}
    </div>
  );
}

function Editor({ data }: { data: SeoData }) {
  const id = data.project.id;
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [v, setV] = useState<SeoValues>(data.values);
  const [review, setReview] = useState<SeoReview>(data.review);
  const [useAi, setUseAi] = useState(true);
  const [confirmGen, setConfirmGen] = useState(false);
  const isShort = data.project.format === "short";

  // When the stored values change (after Make, Save or Confirm), show them. A plain refetch with
  // the same values must not wipe what is being typed.
  const serverKey = JSON.stringify(data.values);
  useEffect(() => {
    setV(JSON.parse(serverKey) as SeoValues);
  }, [serverKey]);

  const dirty = FIELDS.some((f) => v[f] !== data.saved[f]);
  const changedFromShown = FIELDS.some((f) => v[f] !== data.values[f]);

  // Score the edits as you type (nothing is saved).
  useEffect(() => {
    if (!changedFromShown) {
      setReview(data.review);
      return;
    }
    const t = setTimeout(() => {
      api.seoCheck(id, v).then(setReview).catch(() => undefined);
    }, 450);
    return () => clearTimeout(t);
  }, [v, id, changedFromShown, data.review]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const apply = (r: SeoData & { message: string }) => {
    qc.setQueryData(["seo", id], r);
    refresh();
    toast.success(r.message);
  };
  const save = useMutation({ mutationFn: () => api.seoSave(id, v), onSuccess: apply, onError: (e: Error) => toast.error(e.message) });
  const confirm = useMutation({ mutationFn: () => api.seoConfirm(id, v), onSuccess: apply, onError: (e: Error) => toast.error(e.message) });
  const gen = useMutation({
    mutationFn: () => api.seoGenerate(id, useAi),
    onSuccess: (r) => {
      apply(r);
      setConfirmGen(false);
    },
    onError: (e: Error) => {
      toast.error(e.message);
      setConfirmGen(false);
    },
  });
  const send = useMutation({
    mutationFn: () => api.submitGate(id, "final"),
    onSuccess: (r) => {
      refresh();
      toast.success(r.message);
    },
    onError: (e: Error) => toast.error(e.message),
  });

  const set = (k: keyof SeoValues) => (e: { target: { value: string } }) => setV((cur) => ({ ...cur, [k]: e.target.value }));
  const hasContent = !!(data.saved.seo_description || data.saved.seo_tags);
  const atGate = data.stage === "Publishing Approval";

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
      <div className="min-w-0 space-y-4">
        <Card>
          <CardHeader
            icon={<Tags className="h-4 w-4" aria-hidden />}
            title="Title and description"
            description={dirty ? "Unsaved changes" : data.metadata_confirmed ? "Saved and confirmed" : "Saved, not confirmed yet"}
            action={
              dirty ? <Badge tone="warning">Unsaved</Badge> : data.metadata_confirmed ? <Badge tone="success">Confirmed</Badge> : <Badge tone="neutral">Not confirmed</Badge>
            }
          />
          <div className="space-y-4 p-4 pt-0">
            <div className="flex items-start gap-3">
              <div className="min-w-0 flex-1">
                <Field
                  label={`Title · ${v.seo_title.length}/100`}
                  htmlFor="seo-title"
                  error={v.seo_title.length > 100 ? "YouTube allows 100 characters." : !v.seo_title.trim() ? "A title is required." : undefined}
                  hint={`About ${isShort ? 55 : 65} characters shows in full on phones. Main search phrase near the start${review.keyword ? ` (“${review.keyword}”)` : ""}.`}
                >
                  <Input id="seo-title" value={v.seo_title} maxLength={110} onChange={set("seo_title")} />
                </Field>
              </div>
              <div className="pt-6" title="Title score: how clear, searchable and clickable it is. Not a promise of views.">
                <ScoreRing value={review.title_score.score} max={100} size={52} label="Title score" />
              </div>
            </div>
            {review.title_score.reasons.length > 0 && (
              <ul className="-mt-2 flex flex-wrap gap-1.5">
                {review.title_score.reasons.slice(0, 4).map((r) => (
                  <li key={r} className="rounded-sm bg-surface-2 px-2 py-0.5 text-[11px] text-muted">
                    {r}
                  </li>
                ))}
              </ul>
            )}
            <Field
              label={`Description · ${v.seo_description.length.toLocaleString()}/5,000`}
              htmlFor="seo-desc"
              hint="The first two lines show before “more”: put the promise and the main phrase there."
              error={v.seo_description.length > 5000 ? "YouTube allows 5,000 characters." : undefined}
            >
              <Textarea id="seo-desc" rows={9} value={v.seo_description} onChange={set("seo_description")} />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field
                label={`Hashtags · ${review.hashtags.count}`}
                htmlFor="seo-hash"
                hint="3–5 about the topic, most important first. They're added to the description on upload."
                error={review.hashtags.count > 15 ? "More than 15 and YouTube ignores all of them." : undefined}
              >
                <Input id="seo-hash" value={v.seo_hashtags} onChange={set("seo_hashtags")} placeholder="#ai #coding #shorts" />
              </Field>
              <Field label="Keywords" htmlFor="seo-kw" hint="Main search phrase first, then related phrases.">
                <Input id="seo-kw" value={v.seo_keywords} onChange={set("seo_keywords")} />
              </Field>
            </div>
            {review.hashtags.status !== "PASS" && (
              <p className="-mt-2 flex items-start gap-1.5 text-xs text-warning">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
                <span>
                  {review.hashtags.details} {review.hashtags.fix}
                </span>
              </p>
            )}
            <Field label={`Tags · ${v.seo_tags.length}/500`} htmlFor="seo-tags" hint="Comma-separated. Mostly helps with misspellings; keep them on topic.">
              <Input id="seo-tags" value={v.seo_tags} onChange={set("seo_tags")} />
            </Field>
            {!isShort && (
              <Field
                label="Chapters"
                htmlFor="seo-chap"
                hint="One per line, the first at 0:00, at least three, each 10 seconds or longer."
              >
                <Textarea id="seo-chap" rows={4} className="font-mono text-xs" value={v.seo_chapters} onChange={set("seo_chapters")} />
              </Field>
            )}
            {!isShort && data.suggested_chapters && data.suggested_chapters !== v.seo_chapters && (
              <Button size="sm" variant="ghost" className="-mt-2" onClick={() => setV((c) => ({ ...c, seo_chapters: data.suggested_chapters }))}>
                <ListOrdered className="h-3.5 w-3.5" aria-hidden /> Use chapters timed from the voiceover
              </Button>
            )}
            <Field label="Comment to pin after upload" htmlFor="seo-pin" hint="A question people want to answer. You can post it from Publishing Center.">
              <Textarea id="seo-pin" rows={2} maxLength={500} value={v.seo_pinned_comment} onChange={set("seo_pinned_comment")} />
            </Field>

            <div className="flex flex-wrap items-center gap-2 border-t border-border pt-4">
              <Button variant="secondary" onClick={() => save.mutate()} loading={save.isPending} disabled={!dirty || !v.seo_title.trim()}>
                <Save className="h-4 w-4" aria-hidden /> Save
              </Button>
              <Button
                variant="primary"
                onClick={() => confirm.mutate()}
                loading={confirm.isPending}
                disabled={!review.passed || (!dirty && data.metadata_confirmed)}
                title={!review.passed ? "Fix the failed checks first." : undefined}
              >
                <ShieldCheck className="h-4 w-4" aria-hidden /> {dirty ? "Save and confirm" : "Confirm"}
              </Button>
              {data.metadata_confirmed && !dirty && !atGate && (
                <Button variant="outline" onClick={() => send.mutate()} loading={send.isPending}>
                  <Send className="h-4 w-4" aria-hidden /> Send to Final Video Approval
                </Button>
              )}
              {atGate && (
                <Link to="/approvals" className="text-xs text-accent hover:underline">
                  Waiting at Gate 2 · open Approval Center
                </Link>
              )}
            </div>
            <p className="text-xs text-faint">Saving a change resets the confirmation, and an earlier Final Video Approval, so the video is reviewed with the words it will be uploaded with.</p>
          </div>
        </Card>
      </div>

      <div className="min-w-0 space-y-4">
        <Card>
          <CardHeader icon={<Sparkles className="h-4 w-4" aria-hidden />} title="Write it for me" description="Built from what the video actually says." />
          <div className="space-y-3 p-4 pt-0">
            <label className="flex items-start gap-2 text-xs text-muted">
              <input type="checkbox" className="mt-0.5 accent-[hsl(var(--accent))]" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} />
              <span>Use AI ({data.ai_provider}). Off: the studio's own rules, no AI request.</span>
            </label>
            <Button
              variant="primary"
              className="w-full"
              onClick={() => (hasContent || dirty ? setConfirmGen(true) : gen.mutate())}
              loading={gen.isPending}
              disabled={!data.has_script}
            >
              <Wand2 className="h-4 w-4" aria-hidden /> Make title, description and hashtags
            </Button>
            {!data.has_script && (
              <p className="text-xs text-faint">
                Needs a script first.{" "}
                <Link className="text-accent hover:underline" to={`/script?video=${id}`}>
                  Open Script Studio
                </Link>
              </p>
            )}
          </div>
        </Card>

        <YouTubePreview data={data} v={v} />

        <Card>
          <CardHeader
            icon={review.passed ? <CheckCircle2 className="h-4 w-4 text-success" aria-hidden /> : <XCircle className="h-4 w-4 text-danger" aria-hidden />}
            title="Checks"
            description={review.passed ? "Nothing blocks confirming." : "Fix the failed checks to confirm."}
          />
          <ul className="space-y-1.5 p-4 pt-0">
            {review.checks.map((c) => (
              <li key={c.check} className="flex items-start gap-2 text-xs">
                <StatusIcon status={c.status} />
                <span className="min-w-0">
                  <span className="font-medium text-text">{c.check}</span> <span className="text-muted">· {c.details}</span>
                </span>
              </li>
            ))}
            {[...review.errors, ...review.warnings].map((m) => (
              <li key={m} className="rounded-md bg-surface-2 p-2 text-xs text-muted">
                {m}
              </li>
            ))}
          </ul>
        </Card>

        {review.alternatives.length > 0 && (
          <Card>
            <CardHeader title="Other titles" description="Best score first. Click one to put it in the editor." />
            <ul className="space-y-2 p-4 pt-0">
              {review.alternatives.map((a) => (
                <li key={a.title}>
                  <button
                    onClick={() => setV((c) => ({ ...c, seo_title: a.title.slice(0, 100) }))}
                    className={cn(
                      "flex w-full items-start gap-3 rounded-md border p-2.5 text-left text-sm transition-colors hover:border-border-strong",
                      a.title === v.seo_title ? "border-accent/50 bg-accent-soft/30" : "border-border",
                    )}
                  >
                    <span className="w-8 shrink-0 text-center text-xs font-semibold tabular-nums text-accent">{a.score}</span>
                    <span className="min-w-0">
                      <span className="block text-text">{a.title}</span>
                      {a.reasons[0] && <span className="block text-[11px] text-faint">{a.reasons[0]}</span>}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </Card>
        )}
      </div>

      <ConfirmDialog
        open={confirmGen}
        onOpenChange={setConfirmGen}
        title="Replace the current title and description?"
        description="The new ones replace what's here (including unsaved edits). The confirmation and any earlier Final Video Approval are reset."
        confirmLabel="Make new ones"
        loading={gen.isPending}
        onConfirm={() => gen.mutate()}
      />
    </div>
  );
}

function StatusIcon({ status }: { status: CheckStatus }) {
  if (status === "PASS") return <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" aria-label="Passed" />;
  if (status === "WARN") return <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-label="Warning" />;
  return <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-danger" aria-label="Failed" />;
}

function YouTubePreview({ data, v }: { data: SeoData; v: SeoValues }) {
  const tags = useMemo(() => (v.seo_hashtags.match(/#[^\s#]+/g) || []).slice(0, 3), [v.seo_hashtags]);
  const firstLines = v.seo_description.split("\n").filter(Boolean).slice(0, 2).join(" ");
  return (
    <Card>
      <CardHeader title="How it looks on YouTube" description="Approximate: a phone feed and the watch page." />
      <div className="space-y-4 p-4 pt-0">
        <div className="flex gap-3">
          <div className="aspect-video w-40 shrink-0 overflow-hidden rounded-md bg-surface-3">
            {data.thumbnail_url ? <img src={data.thumbnail_url} alt="" className="h-full w-full object-cover" /> : <span className="grid h-full place-items-center text-[11px] text-faint">No thumbnail</span>}
          </div>
          <div className="min-w-0">
            <p className="line-clamp-2 text-sm font-medium leading-snug text-text">{v.seo_title || "Untitled"}</p>
            <p className="mt-1 text-[11px] text-faint">{data.brand_name} · views unknown until published</p>
          </div>
        </div>
        <div className="rounded-md border border-border bg-bg-subtle p-3">
          {tags.length > 0 && <p className="text-[11px] text-info">{tags.join(" ")}</p>}
          <p className="line-clamp-2 text-sm font-semibold text-text">{v.seo_title || "Untitled"}</p>
          <p className="mt-2 line-clamp-2 text-xs text-muted">{firstLines || "No description yet."}</p>
          <p className="mt-1 text-[11px] font-medium text-faint">…more</p>
        </div>
      </div>
    </Card>
  );
}
