import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Check, Copy, ExternalLink, Film, ImageIcon, Plus, Search, Star, Trash2, Upload } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useMediaLibrary } from "@/lib/queries";
import type { MediaCandidate, MediaKind, MediaLibraryData } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog, DialogContent } from "@/components/ui/Dialog";
import { Field, Input, Select } from "@/components/ui/Form";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";

const ALL = "all";
const RES = [
  { value: "0", label: "Any size" },
  { value: "1280", label: "HD (1280+)" },
  { value: "1920", label: "Full HD (1920+)" },
  { value: "3840", label: "4K (3840+)" },
];
const DUR = [
  { value: "any", label: "Any length" },
  { value: "short", label: "Under 10 s" },
  { value: "mid", label: "10–30 s" },
  { value: "long", label: "Over 30 s" },
];
const ORIENT = [
  { value: "any", label: "Any shape" },
  { value: "landscape", label: "Landscape (16:9)" },
  { value: "portrait", label: "Portrait (9:16)" },
  { value: "square", label: "Square" },
];

function size(w: number | null, h: number | null) {
  return w && h ? `${w}×${h}` : "size unknown";
}

function secs(s: number | null) {
  return s == null ? "" : `${Math.round(s)}s`;
}

function noun(kind: MediaKind, n = 1) {
  return kind === "image" ? (n === 1 ? "picture" : "pictures") : n === 1 ? "clip" : "clips";
}

export function MediaVisuals({ kind }: { kind: MediaKind }) {
  const q = useMediaLibrary(kind);
  const [category, setCategory] = useState(ALL);
  if (q.isLoading) return <Skeleton className="h-[520px]" />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (!q.data) return null;
  return (
    <div className="space-y-4">
      <CategoryChips d={q.data} value={category} onChange={setCategory} />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <LibraryGrid d={q.data} kind={kind} category={category} />
        <div className="min-w-0 space-y-4">
          <FindMedia d={q.data} kind={kind} category={category === ALL ? "" : category} />
          <ImportMedia d={q.data} kind={kind} category={category === ALL ? "" : category} />
        </div>
      </div>
    </div>
  );
}

function useApply(kind: MediaKind) {
  const qc = useQueryClient();
  return (r: Partial<MediaLibraryData> & { message: string; ok?: boolean }) => {
    if (r.assets) qc.setQueryData(["media-library", kind], r);
    else qc.invalidateQueries({ queryKey: ["media-library", kind] });
    (r.ok === false ? toast.info : toast.success)(r.message);
  };
}

function CategoryChips({ d, value, onChange }: { d: MediaLibraryData; value: string; onChange: (v: string) => void }) {
  const items = [{ key: ALL, label: "All", count: d.assets.length }, ...d.categories];
  return (
    <div role="radiogroup" aria-label="Category" className="flex flex-wrap gap-2">
      {items.map((c) => (
        <button
          key={c.key}
          role="radio"
          aria-checked={value === c.key}
          onClick={() => onChange(c.key)}
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs transition-colors",
            value === c.key ? "border-accent bg-accent/15 text-text" : "border-border text-muted hover:border-border-strong hover:text-text",
          )}
        >
          {c.label}
          <span className="tabular-nums text-faint">{c.count}</span>
        </button>
      ))}
    </div>
  );
}

function LibraryGrid({ d, kind, category }: { d: MediaLibraryData; kind: MediaKind; category: string }) {
  const apply = useApply(kind);
  const [text, setText] = useState("");
  const [orient, setOrient] = useState("any");
  const [minRes, setMinRes] = useState("0");
  const [dur, setDur] = useState("any");
  const [flag, setFlag] = useState<"" | "fav" | "unused" | "dup">("");
  const [open, setOpen] = useState<number | null>(null);
  const [unused, setUnused] = useState<number | null>(null);
  const shown = useMemo(() => {
    const t = text.trim().toLowerCase();
    return d.assets.filter((a) => {
      const long = Math.max(a.width || 0, a.height || 0);
      const s = a.duration_seconds || 0;
      return (
        (category === ALL || a.category === category) &&
        (orient === "any" || a.orientation === orient) &&
        long >= Number(minRes) &&
        (kind === "image" || dur === "any" || (dur === "short" ? s < 10 : dur === "mid" ? s >= 10 && s <= 30 : s > 30)) &&
        (flag !== "fav" || a.favourite) &&
        (flag !== "unused" || a.usage_count === 0) &&
        (flag !== "dup" || a.duplicate_of != null) &&
        (!t || [a.title, a.creator, ...a.tags].some((v) => v.toLowerCase().includes(t)))
      );
    });
  }, [d.assets, category, orient, minRes, dur, flag, text, kind]);
  const checkUnused = useMutation({
    mutationFn: () => api.mediaUnused(kind, category === ALL ? "" : category, false),
    onSuccess: (r) => (r.count ? setUnused(r.count) : toast.info(`No unused ${noun(kind, 2)} to remove (favourites are always kept).`)),
    onError: (e: Error) => toast.error(e.message),
  });
  const delUnused = useMutation({
    mutationFn: () => api.mediaUnused(kind, category === ALL ? "" : category, true),
    onSuccess: (r) => {
      apply(r);
      setUnused(null);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const dupes = d.assets.filter((a) => a.duplicate_of != null).length;
  const Icon = kind === "image" ? ImageIcon : Film;
  return (
    <Card className="min-w-0">
      <CardHeader
        icon={<Icon className="h-4 w-4" aria-hidden />}
        title={`Your ${noun(kind, 2)} · ${shown.length}${shown.length !== d.assets.length ? ` of ${d.assets.length}` : ""}`}
        description={kind === "image" ? "Stored once and reused by scene. Click one for its licence and details." : "Stock footage stored once and reused by scene. Click one to play it."}
        action={
          d.assets.length ? (
            <Button size="sm" variant="ghost" onClick={() => checkUnused.mutate()} loading={checkUnused.isPending}>
              <Trash2 className="h-3.5 w-3.5" aria-hidden /> Delete unused…
            </Button>
          ) : undefined
        }
      />
      <div className="grid gap-2 px-4 pb-3 sm:grid-cols-2 lg:grid-cols-4">
        <Input aria-label={`Search your ${noun(kind, 2)}`} placeholder="Title, creator, tag…" value={text} onChange={(e) => setText(e.target.value)} />
        <Select aria-label="Shape" value={orient} onChange={(e) => setOrient(e.target.value)}>
          {ORIENT.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </Select>
        <Select aria-label="Minimum size" value={minRes} onChange={(e) => setMinRes(e.target.value)}>
          {RES.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </Select>
        {kind === "video" ? (
          <Select aria-label="Length" value={dur} onChange={(e) => setDur(e.target.value)}>
            {DUR.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
        ) : (
          <Select aria-label="Show" value={flag} onChange={(e) => setFlag(e.target.value as typeof flag)}>
            <option value="">Show all</option>
            <option value="fav">Favourites</option>
            <option value="unused">Not used yet</option>
            <option value="dup">Possible duplicates ({dupes})</option>
          </Select>
        )}
        {kind === "video" && (
          <Select aria-label="Show" value={flag} onChange={(e) => setFlag(e.target.value as typeof flag)} className="sm:col-span-2 lg:col-span-1">
            <option value="">Show all</option>
            <option value="fav">Favourites</option>
            <option value="unused">Not used yet</option>
            <option value="dup">Possible duplicates ({dupes})</option>
          </Select>
        )}
      </div>
      {shown.length ? (
        <ul className="grid grid-cols-2 gap-3 px-4 pb-4 sm:grid-cols-3 2xl:grid-cols-4">
          {shown.map((a) => (
            <li key={a.id}>
              <button
                onClick={() => setOpen(a.id)}
                className="group block w-full overflow-hidden rounded-lg border border-border bg-surface-2 text-left transition-colors hover:border-border-strong focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
                aria-label={`${a.title}, ${size(a.width, a.height)}${a.duration_seconds ? `, ${secs(a.duration_seconds)}` : ""}`}
              >
                <div className="relative aspect-video bg-black/40">
                  {a.thumb_url ? <img src={a.thumb_url} alt="" loading="lazy" className="h-full w-full object-contain" /> : null}
                  {a.favourite && <Star className="absolute right-1.5 top-1.5 h-4 w-4 fill-warning text-warning" aria-hidden />}
                  {kind === "video" && a.duration_seconds != null && (
                    <span className="absolute bottom-1.5 right-1.5 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-white tabular-nums">{secs(a.duration_seconds)}</span>
                  )}
                </div>
                <div className="space-y-1 p-2">
                  <p className="truncate text-xs text-text">{a.title}</p>
                  <div className="flex flex-wrap gap-1">
                    <Badge tone={a.low_res ? "warning" : "neutral"}>{size(a.width, a.height)}</Badge>
                    {a.duplicate_of != null && <Badge tone="warning">Duplicate?</Badge>}
                    {a.problems.length > 0 && <Badge tone="danger">Licence issue</Badge>}
                    {a.usage_count > 0 && <Badge tone="info">Used {a.usage_count}×</Badge>}
                  </div>
                </div>
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState
          icon={<Icon className="h-5 w-5" aria-hidden />}
          title={d.assets.length ? `No ${noun(kind, 2)} match` : `No ${noun(kind, 2)} yet`}
          description={
            d.assets.length
              ? "Try another category or filter."
              : `Search on the right and press Add, or import your own. Videos keep using AI pictures until the library has ${noun(kind, 2)} that fit.`
          }
        />
      )}
      <AssetDialog id={open} kind={kind} d={d} onClose={() => setOpen(null)} />
      <ConfirmDialog
        open={unused != null}
        onOpenChange={(o) => !o && setUnused(null)}
        tone="danger"
        title={`Delete ${unused} unused ${noun(kind, unused || 0)}?`}
        description={`${category === ALL ? "All categories" : d.categories.find((c) => c.key === category)?.label}: every ${noun(kind)} no video has used, with its file and licence proof. Favourites are kept. This can't be undone.`}
        confirmLabel="Delete"
        loading={delUnused.isPending}
        onConfirm={() => delUnused.mutate()}
      />
    </Card>
  );
}

function AssetDialog({ id, kind, d, onClose }: { id: number | null; kind: MediaKind; d: MediaLibraryData; onClose: () => void }) {
  const apply = useApply(kind);
  const q = useQuery({ queryKey: ["media-detail", id], queryFn: () => api.mediaDetail(id as number), enabled: id != null });
  const [tags, setTags] = useState("");
  const [confirm, setConfirm] = useState(false);
  const a = q.data?.asset;
  useEffect(() => setTags(a ? a.tags.join(", ") : ""), [a]);
  const edit = useMutation({
    mutationFn: (body: Parameters<typeof api.mediaEdit>[1]) => api.mediaEdit(id as number, body),
    onSuccess: (r) => {
      apply(r);
      q.refetch();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const del = useMutation({
    mutationFn: () => api.mediaDelete(id as number, (a?.usage_count || 0) > 0),
    onSuccess: (r) => {
      apply(r);
      setConfirm(false);
      onClose();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const rows: [string, React.ReactNode][] = a
    ? [
        ["Licence", `${a.license_status}${a.cc_variant ? ` · ${a.cc_variant}` : ""}`],
        ["Licence text", a.license_url ? <Ext href={a.license_url} /> : "—"],
        ["Source", a.source_url ? <Ext href={a.source_url} /> : a.license_source || "—"],
        ["Creator", a.creator || "—"],
        ["Credit line", a.attribution_text || "None needed"],
        ["Size", `${size(a.width, a.height)} · ${a.orientation}${a.low_res ? " · small for 1080p" : ""}${a.duration_seconds ? ` · ${secs(a.duration_seconds)}` : ""}`],
        ["Added", a.downloaded_at ? new Date(a.downloaded_at).toLocaleString() : "—"],
        ["Proof saved", a.has_license_proof ? "Yes, with the file" : "No"],
      ]
    : [];
  return (
    <Dialog open={id != null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent title={a?.title || (kind === "image" ? "Picture" : "Clip")} className="max-w-2xl">
        {q.isLoading ? (
          <Skeleton className="h-72" />
        ) : q.error ? (
          <ErrorState error={q.error} onRetry={() => q.refetch()} />
        ) : a ? (
          <div className="space-y-4 text-sm">
            <div className="overflow-hidden rounded-lg bg-black">
              {kind === "image" ? (
                a.url ? <img src={a.url} alt={a.title} className="mx-auto max-h-[45vh] object-contain" /> : null
              ) : a.url ? (
                <video src={a.url} poster={a.thumb_url || undefined} controls preload="metadata" className="mx-auto max-h-[45vh] w-full" />
              ) : null}
            </div>
            {a.problems.map((p) => (
              <p key={p} className="text-xs text-danger">
                {p}
              </p>
            ))}
            {a.duplicate_of != null && (
              <div className="flex flex-wrap items-center gap-2 rounded-md border border-warning/30 bg-warning/8 p-2.5 text-xs text-text">
                <Copy className="h-4 w-4 text-warning" aria-hidden />
                Looks very like #{a.duplicate_of} in your library.
                <Button size="sm" variant="ghost" onClick={() => edit.mutate({ not_duplicate: true })}>
                  It's different
                </Button>
              </div>
            )}
            <dl className="grid grid-cols-[7.5rem_minmax(0,1fr)] gap-x-3 gap-y-2">
              {rows.map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-muted">{k}</dt>
                  <dd className="break-words text-text">{v}</dd>
                </div>
              ))}
            </dl>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="Category" htmlFor="as-cat">
                <Select id="as-cat" value={a.category} onChange={(e) => edit.mutate({ category: e.target.value })}>
                  {a.category === "uncategorised" && <option value="uncategorised">Uncategorised</option>}
                  {d.categories.map((c) => (
                    <option key={c.key} value={c.key}>
                      {c.label}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Tags (comma-separated)" htmlFor="as-tags">
                <div className="flex gap-2">
                  <Input id="as-tags" value={tags} onChange={(e) => setTags(e.target.value)} maxLength={500} />
                  <Button
                    variant="secondary"
                    disabled={tags === a.tags.join(", ")}
                    onClick={() => edit.mutate({ tags: tags.split(",").map((t) => t.trim()).filter(Boolean) })}
                  >
                    Save
                  </Button>
                </div>
              </Field>
            </div>
            <div>
              <p className="mb-1 font-medium text-text">Used in</p>
              {q.data?.usage.length ? (
                <ul className="space-y-1 text-xs text-muted">
                  {q.data.usage.map((u, i) => (
                    <li key={i}>
                      {u.title}
                      {u.scene_number != null ? ` · scene ${u.scene_number}` : ""}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-xs text-muted">Not used in a video yet.</p>
              )}
            </div>
            <div className="flex flex-wrap justify-between gap-2 border-t border-border pt-4">
              <Button variant="secondary" onClick={() => edit.mutate({ favourite: !a.favourite })} aria-pressed={a.favourite}>
                <Star className={cn("h-4 w-4", a.favourite && "fill-warning text-warning")} aria-hidden /> {a.favourite ? "Favourite" : "Add to favourites"}
              </Button>
              <Button variant="ghost" onClick={() => setConfirm(true)}>
                <Trash2 className="h-4 w-4" aria-hidden /> Remove
              </Button>
            </div>
            <ConfirmDialog
              open={confirm}
              onOpenChange={setConfirm}
              tone="danger"
              title={`Remove “${a.title}”?`}
              description={
                a.usage_count
                  ? `It's used in ${a.usage_count} scene(s). The file and its licence proof are deleted; keep a copy of the proof if those videos stay online.`
                  : "The file, its preview and its licence proof are deleted."
              }
              confirmLabel="Remove"
              loading={del.isPending}
              onConfirm={() => del.mutate()}
            />
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function Ext({ href }: { href: string }) {
  return (
    <a href={href} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 break-all text-accent hover:underline">
      {href} <ExternalLink className="h-3 w-3 shrink-0" aria-hidden />
    </a>
  );
}

function FindMedia({ d, kind, category }: { d: MediaLibraryData; kind: MediaKind; category: string }) {
  const apply = useApply(kind);
  const ready = d.providers.filter((p) => p.ready);
  const missing = d.providers.filter((p) => !p.ready);
  const [provider, setProvider] = useState(ready[0]?.key || "");
  const [cat, setCat] = useState(category || d.categories[0]?.key || "technology");
  const [orient, setOrient] = useState("any");
  const [words, setWords] = useState("");
  const [search, setSearch] = useState<{ provider: string; category: string; q: string; orientation: string; page: number } | null>(null);
  const [playing, setPlaying] = useState<string | null>(null);
  useEffect(() => {
    if (category) setCat(category);
  }, [category]);
  const results = useQuery({
    queryKey: ["media-search", kind, search],
    queryFn: () => api.mediaSearch({ ...search!, kind }),
    enabled: search != null,
    staleTime: 10 * 60_000,
    retry: false,
  });
  const add = useMutation({
    mutationFn: (c: MediaCandidate) => api.mediaDownload({ provider: c.provider, kind, id: c.id, category: search?.category || cat }),
    onSuccess: (r) => {
      apply(r);
      results.refetch();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const keyNote = missing.length ? (
    <p className="text-xs text-faint">
      {missing.map((p) => p.label).join(" and ")} {missing.length === 1 ? "needs" : "need"} a free API key: add {missing.map((p) => p.env).join(" or ")} to .env and restart the studio.
    </p>
  ) : null;
  return (
    <Card className="min-w-0">
      <CardHeader
        icon={<Search className="h-4 w-4" aria-hidden />}
        title={`Find ${noun(kind, 2)}`}
        description={
          kind === "image"
            ? "Large photos only. Openverse results are limited to CC0, CC BY and Public Domain; Pexels and Pixabay use their own free licences. Add downloads it and saves the licence."
            : "Footage from Wikimedia Commons (no key needed; only CC0, CC BY and Public Domain, news and violent footage left out), and from Pexels and Pixabay when they have a key. Add downloads the clip (up to 1080p, converted to MP4) and saves the licence."
        }
      />
      {!ready.length ? (
        <div className="px-4 pb-4">
          <EmptyState
            icon={<AlertTriangle className="h-5 w-5" aria-hidden />}
            title="No clip source is set up"
            description="Stock clips come from Pexels or Pixabay, which need a free API key in .env (PEXELS_API_KEY or PIXABAY_API_KEY). Until then, scenes use pictures with slow motion."
          />
        </div>
      ) : (
        <>
          <form
            className="grid gap-2 px-4 pb-3 sm:grid-cols-2"
            onSubmit={(e) => {
              e.preventDefault();
              setSearch({ provider, category: cat, q: words.trim(), orientation: orient, page: 1 });
            }}
          >
            <Select aria-label="Source" value={provider} onChange={(e) => setProvider(e.target.value)}>
              {ready.map((p) => (
                <option key={p.key} value={p.key}>
                  {p.label}
                </option>
              ))}
            </Select>
            <Select aria-label="Category to search" value={cat} onChange={(e) => setCat(e.target.value)}>
              {d.categories.map((c) => (
                <option key={c.key} value={c.key}>
                  {c.label}
                </option>
              ))}
            </Select>
            <Select aria-label="Shape to search" value={orient} onChange={(e) => setOrient(e.target.value)}>
              {ORIENT.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </Select>
            <Input aria-label="Your own search words (optional)" placeholder="Own words (optional)" maxLength={80} value={words} onChange={(e) => setWords(e.target.value)} />
            <Button type="submit" variant="primary" className="sm:col-span-2" loading={results.isFetching && !add.isPending}>
              <Search className="h-4 w-4" aria-hidden /> Search
            </Button>
          </form>
          <div className="space-y-3 px-4 pb-4">
            {keyNote}
            {!search ? (
              <p className="text-xs text-faint">Nothing is downloaded until you press Add.</p>
            ) : results.isLoading ? (
              <Skeleton className="h-56" />
            ) : results.error ? (
              <ErrorState error={results.error} onRetry={() => results.refetch()} />
            ) : results.data && results.data.results.length ? (
              <>
                <p className="text-xs text-muted">
                  Page {results.data.page} · searched for {results.data.terms.map((t) => `“${t}”`).join(", ")}
                </p>
                <ul className="grid grid-cols-2 gap-3">
                  {results.data.results.map((c) => (
                    <li key={`${c.provider}-${c.id}`} className="overflow-hidden rounded-lg border border-border bg-surface-2">
                      <div className="relative aspect-video bg-black/40">
                        {kind === "video" && playing === c.id ? (
                          <video src={c.preview_url} poster={c.thumb_url} controls autoPlay muted className="h-full w-full object-contain" />
                        ) : c.thumb_url ? (
                          <button className="h-full w-full" onClick={() => kind === "video" && setPlaying(c.id)} aria-label={kind === "video" ? `Play preview of ${c.title}` : c.title} disabled={kind !== "video"}>
                            <img src={c.thumb_url} alt="" loading="lazy" className="h-full w-full object-contain" />
                          </button>
                        ) : null}
                        {kind === "video" && c.duration_seconds != null && playing !== c.id && (
                          <span className="pointer-events-none absolute bottom-1.5 right-1.5 rounded bg-black/70 px-1.5 py-0.5 text-[10px] text-white">{secs(c.duration_seconds)}</span>
                        )}
                      </div>
                      <div className="space-y-1.5 p-2">
                        <p className="truncate text-xs text-text" title={c.title}>
                          {c.title}
                        </p>
                        <p className="truncate text-[11px] text-muted">
                          {size(c.width, c.height)} · {c.creator || c.source}
                        </p>
                        <div className="flex flex-wrap items-center gap-1">
                          <Badge tone={c.needs_credit ? "info" : "success"}>{c.license}</Badge>
                          {c.landing_url && (
                            <a href={c.landing_url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-0.5 text-[11px] text-accent hover:underline">
                              source <ExternalLink className="h-3 w-3" aria-hidden />
                            </a>
                          )}
                        </div>
                        {c.in_library_id ? (
                          <Badge tone="success">
                            <Check className="h-3 w-3" aria-hidden /> In library
                          </Badge>
                        ) : (
                          <Button size="sm" variant="secondary" className="w-full" loading={add.isPending && add.variables?.id === c.id} disabled={add.isPending} onClick={() => add.mutate(c)}>
                            <Plus className="h-3.5 w-3.5" aria-hidden /> Add
                          </Button>
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
                <div className="flex justify-between gap-2">
                  <Button size="sm" variant="ghost" disabled={results.data.page <= 1} onClick={() => setSearch((s) => s && { ...s, page: s.page - 1 })}>
                    Previous
                  </Button>
                  <Button size="sm" variant="ghost" disabled={!results.data.has_more} onClick={() => setSearch((s) => s && { ...s, page: s.page + 1 })}>
                    More results
                  </Button>
                </div>
              </>
            ) : (
              <p className="text-xs text-muted">Nothing matched. Try other words or another shape.</p>
            )}
          </div>
        </>
      )}
    </Card>
  );
}

function ImportMedia({ d, kind, category }: { d: MediaLibraryData; kind: MediaKind; category: string }) {
  const apply = useApply(kind);
  const blank = { title: "", creator: "", license: "", cc: "", source: "", licUrl: "", credit: "", tags: "" };
  const [f, setF] = useState(blank);
  const [cat, setCat] = useState(category);
  const [file, setFile] = useState<File | null>(null);
  const [formKey, setFormKey] = useState(0);
  useEffect(() => {
    if (category) setCat(category);
  }, [category]);
  const set = (k: keyof typeof blank) => (e: { target: { value: string } }) => setF((v) => ({ ...v, [k]: e.target.value }));
  const isCc = /creative commons/i.test(f.license);
  const accept = kind === "image" ? ".jpg,.jpeg,.png,.webp" : ".mp4,.mov,.webm,.m4v";
  const m = useMutation({
    mutationFn: () =>
      api.mediaUpload({
        file: file as File,
        title: f.title,
        creator: f.creator,
        category: cat,
        license_status: f.license,
        license_source: f.source,
        license_url: f.licUrl,
        attribution_text: f.credit,
        cc_variant: isCc ? f.cc : "",
        tags: f.tags,
      }),
    onSuccess: (r) => {
      apply(r);
      setF(blank);
      setFile(null);
      setFormKey((k) => k + 1);
    },
  });
  const id = `im-${kind}`;
  return (
    <Card key={formKey} className="min-w-0">
      <CardHeader
        icon={<Upload className="h-4 w-4" aria-hidden />}
        title={`Import your own ${noun(kind)}`}
        description={kind === "image" ? "Your photos, bought stock, or pictures you have permission to use. Up to 30 MB; larger than 4K is scaled down." : "Your own footage or licensed clips. MP4, MOV or WEBM, up to 150 MB."}
      />
      <div className="space-y-3 px-4 pb-4">
        <Field label="File" htmlFor={`${id}-file`}>
          <Input id={`${id}-file`} type="file" accept={accept} onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Title" htmlFor={`${id}-title`}>
            <Input id={`${id}-title`} value={f.title} maxLength={200} onChange={set("title")} />
          </Field>
          <Field label="Category" htmlFor={`${id}-cat`}>
            <Select id={`${id}-cat`} value={cat} onChange={(e) => setCat(e.target.value)}>
              <option value="">Choose…</option>
              {d.categories.map((c) => (
                <option key={c.key} value={c.key}>
                  {c.label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Creator" htmlFor={`${id}-creator`}>
            <Input id={`${id}-creator`} value={f.creator} maxLength={200} onChange={set("creator")} />
          </Field>
          <Field label="Licence" htmlFor={`${id}-lic`}>
            <Select id={`${id}-lic`} value={f.license} onChange={set("license")}>
              <option value="">Choose the licence…</option>
              {d.licenses.map((l) => (
                <option key={l}>{l}</option>
              ))}
            </Select>
          </Field>
        </div>
        {isCc && (
          <Field label="Creative Commons type" htmlFor={`${id}-cc`} hint="NC (non-commercial) and ND types aren't allowed on a monetised channel.">
            <Select id={`${id}-cc`} value={f.cc} onChange={set("cc")}>
              <option value="">Choose…</option>
              {d.cc_variants.map((v) => (
                <option key={v}>{v}</option>
              ))}
            </Select>
          </Field>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Where the licence comes from" htmlFor={`${id}-src`} hint="A link, licence ID or receipt. Not needed for your own work.">
            <Input id={`${id}-src`} value={f.source} maxLength={300} onChange={set("source")} />
          </Field>
          <Field label="Tags (comma-separated)" htmlFor={`${id}-tags`}>
            <Input id={`${id}-tags`} value={f.tags} maxLength={500} placeholder="robot, laptop, office" onChange={set("tags")} />
          </Field>
        </div>
        <Field label="Credit text" htmlFor={`${id}-credit`} hint="Required for CC BY: it's added to the description.">
          <Input id={`${id}-credit`} value={f.credit} maxLength={500} onChange={set("credit")} />
        </Field>
        {m.error && (
          <p role="alert" className="rounded-md border border-danger/30 bg-danger/8 p-3 text-xs text-danger">
            {(m.error as Error).message}
          </p>
        )}
        <Button variant="primary" onClick={() => m.mutate()} loading={m.isPending} disabled={!file || !f.license || !cat}>
          <Upload className="h-4 w-4" aria-hidden /> Import to library
        </Button>
      </div>
    </Card>
  );
}
