import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, CheckCircle2, Download, ImageIcon, Pencil, Sparkles, Tags, XCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useRefreshStudio, useThumbnails } from "@/lib/queries";
import type { ThumbnailData, ThumbnailItem } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Field, Input, Segmented } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { NoVideoChosen, useStudioVideo, VideoPicker } from "@/components/studio/VideoPicker";

export default function ThumbnailStudio() {
  const { id, setId } = useStudioVideo();
  const q = useThumbnails(id);
  return (
    <div>
      <PageHeader
        title="Thumbnail Studio"
        description="Make a few options, pick the one people will click, and fix its words if needed."
        actions={<VideoPicker id={id} onChange={setId} />}
      />
      {id == null ? (
        <NoVideoChosen what="make its thumbnail" />
      ) : q.isLoading ? (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
          <Skeleton className="h-[480px]" />
          <Skeleton className="h-[480px]" />
        </div>
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : q.data ? (
        <Workspace key={q.data.project.id} data={q.data} />
      ) : null}
    </div>
  );
}

function Workspace({ data }: { data: ThumbnailData }) {
  const id = data.project.id;
  const chosen = data.thumbnails.find((t) => t.selected) || null;
  const [focus, setFocus] = useState<number | null>(chosen?.id ?? data.thumbnails[0]?.id ?? null);
  const current = data.thumbnails.find((t) => t.id === focus) || chosen || data.thumbnails[0] || null;
  useEffect(() => {
    if (!data.thumbnails.some((t) => t.id === focus)) setFocus(chosen?.id ?? data.thumbnails[0]?.id ?? null);
  }, [data.thumbnails, focus, chosen]);

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
      <div className="min-w-0 space-y-4">
        {current ? <Preview id={id} item={current} /> : (
          <Card>
            <EmptyState
              className="py-16"
              icon={<ImageIcon className="h-5 w-5" aria-hidden />}
              title="No thumbnails yet"
              description="Use Make thumbnails on the right. You get three options built from the title, with big readable words."
            />
          </Card>
        )}
        {data.thumbnails.length > 0 && (
          <Card>
            <CardHeader title="All options" description={`${data.thumbnails.length} made · the chosen one is uploaded with the video`} />
            <div className="grid grid-cols-2 gap-3 p-4 pt-0 sm:grid-cols-3">
              {data.thumbnails.map((t) => (
                <button
                  key={t.id}
                  onClick={() => setFocus(t.id)}
                  className={cn(
                    "group overflow-hidden rounded-md border text-left transition-colors",
                    current?.id === t.id ? "border-accent/60 ring-2 ring-accent/25" : "border-border hover:border-border-strong",
                  )}
                >
                  <div className={cn("relative bg-black/60", t.format.includes("9:16") ? "aspect-[9/16]" : "aspect-video")}>
                    {t.url ? <img src={t.url} alt={t.headline} loading="lazy" className="h-full w-full object-cover" /> : <span className="grid h-full place-items-center text-xs text-faint">Image missing</span>}
                    {t.selected && (
                      <span className="absolute left-1.5 top-1.5 inline-flex items-center gap-1 rounded bg-success px-1.5 py-0.5 text-[10px] font-semibold text-white">
                        <Check className="h-3 w-3" aria-hidden /> Chosen
                      </span>
                    )}
                    <QualityDot status={t.quality.status} className="absolute right-1.5 top-1.5" />
                  </div>
                  <div className="p-2">
                    <p className="truncate text-xs font-medium text-text">{t.headline || t.label}</p>
                    <p className="truncate text-[11px] text-faint">{t.label}</p>
                  </div>
                </button>
              ))}
            </div>
          </Card>
        )}
      </div>
      <div className="min-w-0 space-y-4">
        <GenerateCard data={data} />
        {current && <EditCard id={id} item={current} data={data} />}
      </div>
    </div>
  );
}

function QualityDot({ status, className }: { status: ThumbnailItem["quality"]["status"]; className?: string }) {
  const Icon = status === "PASS" ? CheckCircle2 : status === "WARN" ? AlertTriangle : XCircle;
  return (
    <span className={cn("grid h-5 w-5 place-items-center rounded-full bg-black/60", className)} title={status === "PASS" ? "Passes the checks" : status === "WARN" ? "Worth improving" : "Fails a check"}>
      <Icon className={cn("h-3.5 w-3.5", status === "PASS" ? "text-success" : status === "WARN" ? "text-warning" : "text-danger")} aria-hidden />
    </span>
  );
}

function Preview({ id, item }: { id: number; item: ThumbnailItem }) {
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [confirm, setConfirm] = useState(false);
  const pick = useMutation({
    mutationFn: () => api.selectThumbnail(id, item.id),
    onSuccess: (r) => {
      qc.setQueryData(["thumbnails", id], r);
      refresh();
      toast.success(r.message);
      setConfirm(false);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const tall = item.format.includes("9:16");
  const q = item.quality;
  return (
    <Card>
      <CardHeader
        icon={<ImageIcon className="h-4 w-4" aria-hidden />}
        title={item.label || "Thumbnail"}
        description={`${item.width ?? "?"}×${item.height ?? "?"} · ${item.palette} · made ${timeAgo(item.created_at)}`}
        action={
          <div className="flex gap-1">
            {item.url && (
              <a href={item.url} download={item.download_name}>
                <Button size="sm" variant="ghost">
                  <Download className="h-3.5 w-3.5" aria-hidden /> PNG
                </Button>
              </a>
            )}
          </div>
        }
      />
      <div className="space-y-4 p-4 pt-0">
        <div className="grid place-items-center overflow-hidden rounded-lg border border-border bg-black/70">
          {item.url ? (
            <img src={item.url} alt={item.headline} className={cn(tall ? "max-h-[520px] w-auto" : "w-full")} />
          ) : (
            <p className="p-10 text-sm text-faint">The image file is missing. Make thumbnails again.</p>
          )}
        </div>
        {/* How it looks at the size people actually see it */}
        {item.url && !tall && (
          <div className="flex flex-wrap items-end gap-4 rounded-md border border-border bg-bg-subtle p-3">
            <div>
              <p className="mb-1 text-[11px] text-faint">Phone feed size</p>
              <img src={item.url} alt="" className="w-[168px] rounded-md" />
            </div>
            <div>
              <p className="mb-1 text-[11px] text-faint">Suggested-videos size</p>
              <img src={item.url} alt="" className="w-[120px] rounded" />
            </div>
            <p className="min-w-[10rem] flex-1 text-xs text-muted">If you can't read the words at these sizes, shorten them to 2–4 words.</p>
          </div>
        )}
        <div
          className={cn(
            "flex items-start gap-2 rounded-md border p-3 text-xs",
            q.status === "PASS" ? "border-success/30 bg-success/8" : q.status === "WARN" ? "border-warning/30 bg-warning/8" : "border-danger/30 bg-danger/8",
          )}
        >
          <QualityDot status={q.status} className="bg-transparent" />
          <div className="min-w-0 text-muted">
            <p className="text-text">{q.details}</p>
            {q.fix && q.status !== "PASS" && <p className="mt-0.5">{q.fix}</p>}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {item.selected ? (
            <Badge tone="success">
              <Check className="h-3 w-3" aria-hidden /> This is the chosen thumbnail
            </Badge>
          ) : (
            <Button variant="primary" onClick={() => setConfirm(true)} disabled={!item.url}>
              <Check className="h-4 w-4" aria-hidden /> Use this thumbnail
            </Button>
          )}
          <Link to={`/seo?video=${id}`} className="ml-auto">
            <Button variant="ghost" size="sm">
              <Tags className="h-3.5 w-3.5" aria-hidden /> Next: title and description
            </Button>
          </Link>
        </div>
      </div>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Use this thumbnail?"
        description="It becomes the one uploaded with the video. If the video already passed Gate 2, that approval is reset so you can review it with the new thumbnail."
        confirmLabel="Use this one"
        loading={pick.isPending}
        onConfirm={() => pick.mutate()}
      />
    </Card>
  );
}

function GenerateCard({ data }: { data: ThumbnailData }) {
  const id = data.project.id;
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [format, setFormat] = useState(data.default_format);
  const [palette, setPalette] = useState(data.palettes.some((p) => p.name === data.default_palette) ? data.default_palette : data.palettes[0]?.name);
  const [brand, setBrand] = useState(data.brand_name);
  const [useAi, setUseAi] = useState(false);
  const [aiBg, setAiBg] = useState(false);
  const [bg, setBg] = useState<File | null>(null);
  const m = useMutation({
    mutationFn: () => api.generateThumbnails(id, { format, palette, brand_name: brand, use_ai: useAi, ai_background: aiBg && !bg, background: bg }),
    onSuccess: (r) => {
      qc.setQueryData(["thumbnails", id], r);
      refresh();
      if (/fail/i.test(r.message)) toast.warning(r.message);
      else toast.success(r.message);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <Card>
      <CardHeader icon={<Sparkles className="h-4 w-4" aria-hidden />} title={data.thumbnails.length ? "Make new options" : "Make thumbnails"} description="Three options: a big hook, the same in another colour, and a second angle." />
      <div className="space-y-3 p-4 pt-0">
        <Field label="Size">
          <Segmented
            name="th-format"
            value={format}
            onChange={setFormat}
            options={[
              { value: "16:9 Long-form", label: "16:9 · 1280×720" },
              { value: "9:16 Shorts", label: "9:16 · Shorts" },
            ]}
          />
        </Field>
        <Field label="Colour theme">
          <div role="radiogroup" aria-label="Colour theme" className="grid grid-cols-2 gap-2">
            {data.palettes.map((p) => (
              <label
                key={p.name}
                className={cn(
                  "flex cursor-pointer items-center gap-2 rounded-md border p-2 text-xs has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-accent/40",
                  palette === p.name ? "border-accent/60 bg-accent-soft/40 text-text" : "border-border text-muted hover:border-border-strong",
                )}
              >
                <input type="radio" name="th-palette" className="sr-only" checked={palette === p.name} onChange={() => setPalette(p.name)} />
                <span className="flex h-5 w-8 shrink-0 overflow-hidden rounded-sm border border-border">
                  <span className="flex-1" style={{ background: p.bg }} />
                  <span className="flex-1" style={{ background: p.accent }} />
                </span>
                <span className="truncate">{p.name}</span>
              </label>
            ))}
          </div>
        </Field>
        <Field label="Channel badge" htmlFor="th-brand">
          <Input id="th-brand" value={brand} maxLength={40} onChange={(e) => setBrand(e.target.value)} />
        </Field>
        <Field label="Background picture (optional)" htmlFor="th-bg" hint="Your own photo is used first. Otherwise a picture from the video's scenes.">
          <Input id="th-bg" type="file" accept=".png,.jpg,.jpeg,.webp" onChange={(e) => setBg(e.target.files?.[0] || null)} />
        </Field>
        <label className="flex items-start gap-2 text-xs text-muted">
          <input type="checkbox" className="mt-0.5 accent-[hsl(var(--accent))]" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} />
          <span>Let the AI suggest the words (one AI request). Otherwise they come from the title{data.seo_thumbnail_text ? ` and the SEO suggestion “${data.seo_thumbnail_text}”` : ""}.</span>
        </label>
        <label className={cn("flex items-start gap-2 text-xs", data.ai_image_ready ? "text-muted" : "text-faint")}>
          <input type="checkbox" className="mt-0.5 accent-[hsl(var(--accent))]" checked={aiBg && !bg} disabled={!data.ai_image_ready || !!bg} onChange={(e) => setAiBg(e.target.checked)} />
          <span>
            Make an AI background picture (uses one image from your Cloudflare or Gemini allowance).
            {!data.ai_image_ready && " Not set up: add Cloudflare or Gemini image keys in .env."}
            {bg && " Not needed: you uploaded your own picture."}
          </span>
        </label>
        <Button variant="primary" size="lg" className="w-full" onClick={() => m.mutate()} loading={m.isPending}>
          <Sparkles className="h-4 w-4" aria-hidden /> {data.thumbnails.length ? "Make new options" : "Make thumbnails"}
        </Button>
        <p className="text-center text-xs text-faint">Earlier options are kept. Takes a few seconds{aiBg || useAi ? ", longer with AI" : ""}.</p>
      </div>
    </Card>
  );
}

function EditCard({ id, item, data }: { id: number; item: ThumbnailItem; data: ThumbnailData }) {
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [headline, setHeadline] = useState(item.headline);
  const [highlight, setHighlight] = useState(item.highlight);
  const [subtext, setSubtext] = useState(item.subtext);
  const [palette, setPalette] = useState(item.palette);
  useEffect(() => {
    setHeadline(item.headline);
    setHighlight(item.highlight);
    setSubtext(item.subtext);
    setPalette(item.palette);
  }, [item.id, item.headline, item.highlight, item.subtext, item.palette]);
  const words = headline.trim().split(/\s+/).filter(Boolean);
  const badHighlight = !!highlight.trim() && !headline.toLowerCase().includes(highlight.trim().toLowerCase());
  const changed = headline !== item.headline || highlight !== item.highlight || subtext !== item.subtext || palette !== item.palette;
  const m = useMutation({
    mutationFn: () => api.editThumbnail(id, { thumbnail_id: item.id, headline, highlight, subtext, palette }),
    onSuccess: (r) => {
      qc.setQueryData(["thumbnails", id], r);
      refresh();
      toast.success(r.message);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <Card>
      <CardHeader icon={<Pencil className="h-4 w-4" aria-hidden />} title="Edit this option" description="Change the words or colours and draw it again." />
      <div className="space-y-3 p-4 pt-0">
        <Field
          label={`Big text · ${words.length} word${words.length === 1 ? "" : "s"}`}
          htmlFor="ed-head"
          error={words.length > 5 ? "More than 5 words is hard to read on a phone." : undefined}
          hint="2–4 words work best. Don't repeat the title; add curiosity."
        >
          <Input id="ed-head" value={headline} maxLength={80} onChange={(e) => setHeadline(e.target.value)} />
        </Field>
        <Field label="Word to colour" htmlFor="ed-hl" error={badHighlight ? "Must be one of the words in the big text." : undefined}>
          <div className="flex flex-wrap gap-1.5">
            {words.map((w) => (
              <button
                key={w}
                type="button"
                onClick={() => setHighlight(highlight === w ? "" : w)}
                aria-pressed={highlight.toLowerCase() === w.toLowerCase()}
                className={cn(
                  "rounded-sm border px-2 py-1 text-xs",
                  highlight.toLowerCase() === w.toLowerCase() ? "border-accent bg-accent-soft text-text" : "border-border text-muted hover:border-border-strong",
                )}
              >
                {w}
              </button>
            ))}
            {!words.length && <span className="text-xs text-faint">Type the big text first.</span>}
          </div>
        </Field>
        <Field label="Small text (optional)" htmlFor="ed-sub">
          <Input id="ed-sub" value={subtext} maxLength={80} onChange={(e) => setSubtext(e.target.value)} />
        </Field>
        <Field label="Colours">
          <div className="flex flex-wrap gap-2">
            {data.palettes.map((p) => (
              <button
                key={p.name}
                type="button"
                title={p.name}
                aria-label={p.name}
                aria-pressed={palette === p.name}
                onClick={() => setPalette(p.name)}
                className={cn("flex h-7 w-10 overflow-hidden rounded-sm border-2", palette === p.name ? "border-accent" : "border-transparent")}
              >
                <span className="flex-1" style={{ background: p.bg }} />
                <span className="flex-1" style={{ background: p.accent }} />
              </button>
            ))}
          </div>
        </Field>
        <Button variant="secondary" className="w-full" onClick={() => m.mutate()} loading={m.isPending} disabled={!changed || !headline.trim() || badHighlight}>
          <Pencil className="h-4 w-4" aria-hidden /> Draw it again
        </Button>
        {item.selected && <p className="text-center text-xs text-faint">This is the chosen thumbnail; if the video already passed Gate 2, editing resets that approval.</p>}
      </div>
    </Card>
  );
}
