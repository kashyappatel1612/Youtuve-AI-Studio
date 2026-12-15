import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Check,
  ExternalLink,
  FileCheck2,
  Loader2,
  Music,
  Pause,
  Play,
  Plus,
  Search,
  Star,
  Trash2,
  Upload,
  XCircle,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useMediaLibrary, useMusicLibrary } from "@/lib/queries";
import { MediaVisuals } from "@/pages/MediaVisuals";
import { Tabs } from "@/components/ui/Tabs";
import type { LibraryTrack, MusicCandidate, MusicLibrary } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog, DialogContent } from "@/components/ui/Dialog";
import { Field, Input, Select } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Progress } from "@/components/ui/Progress";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";

const ALL = "all";

function mmss(sec: number | null | undefined) {
  if (sec == null) return "—";
  const s = Math.round(sec);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** One shared audio element: starting a preview stops the previous one. */
function usePreview() {
  const audio = useRef<HTMLAudioElement | null>(null);
  const [playing, setPlaying] = useState<string | null>(null);
  const [loading, setLoading] = useState<string | null>(null);
  useEffect(() => () => audio.current?.pause(), []);
  const toggle = (key: string, url: string | null) => {
    if (!url) return;
    if (!audio.current) {
      audio.current = new Audio();
      audio.current.onended = () => setPlaying(null);
      audio.current.onplaying = () => setLoading(null);
      audio.current.onerror = () => {
        setLoading(null);
        setPlaying(null);
        toast.error("This preview couldn't be played.");
      };
    }
    const a = audio.current;
    if (playing === key) {
      a.pause();
      setPlaying(null);
      return;
    }
    a.pause();
    a.src = url;
    setLoading(key);
    setPlaying(key);
    a.play().catch(() => {
      setLoading(null);
      setPlaying(null);
    });
  };
  return { playing, loading, toggle };
}

type Preview = ReturnType<typeof usePreview>;

function PlayButton({ p, id, url, label }: { p: Preview; id: string; url: string | null; label: string }) {
  const on = p.playing === id;
  return (
    <Button size="icon" variant={on ? "primary" : "secondary"} aria-label={`${on ? "Stop" : "Play"} ${label}`} onClick={() => p.toggle(id, url)} disabled={!url}>
      {p.loading === id ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : on ? <Pause className="h-4 w-4" aria-hidden /> : <Play className="h-4 w-4" aria-hidden />}
    </Button>
  );
}

type Tab = "music" | "image" | "video";

export default function MediaLibraryPage() {
  const [tab, setTab] = useState<Tab>(() => {
    const t = new URLSearchParams(window.location.search).get("tab");
    return t === "image" || t === "video" ? t : "music";
  });
  const change = (t: Tab) => {
    setTab(t);
    const url = new URL(window.location.href);
    url.searchParams.set("tab", t);
    window.history.replaceState(null, "", url);
  };
  const music = useMusicLibrary();
  const images = useMediaLibrary("image");
  const clips = useMediaLibrary("video");
  return (
    <div>
      <PageHeader
        title="Media Library"
        description="Licensed music, pictures and stock clips, stored once with their licence proof and reused across your videos."
      />
      <div className="space-y-4">
        <Tabs
          value={tab}
          onChange={change}
          tabs={[
            { value: "music", label: "Music", count: music.data?.tracks.length },
            { value: "image", label: "Pictures", count: images.data?.assets.length },
            { value: "video", label: "Clips", count: clips.data?.assets.length },
          ]}
        />
        {tab === "music" ? <MusicTab /> : <MediaVisuals kind={tab} />}
      </div>
    </div>
  );
}

function MusicTab() {
  const q = useMusicLibrary();
  const preview = usePreview();
  const [category, setCategory] = useState(ALL);
  if (q.isLoading) return <Skeleton className="h-[520px]" />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (!q.data) return null;
  return (
    <div className="space-y-4">
      <Summary d={q.data} />
      <CategoryFilter d={q.data} value={category} onChange={setCategory} />
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
        <Tracks d={q.data} category={category} preview={preview} />
        <div className="min-w-0 space-y-4">
          <FindMusic d={q.data} category={category === ALL ? "" : category} preview={preview} />
          <ImportTrack d={q.data} category={category === ALL ? "" : category} />
        </div>
      </div>
    </div>
  );
}

function useApply() {
  const qc = useQueryClient();
  return (r: MusicLibrary & { message: string; ok?: boolean }) => {
    qc.setQueryData(["music-library"], r);
    qc.invalidateQueries({ queryKey: ["settings"] });
    (r.ok === false ? toast.info : toast.success)(r.message);
  };
}

function Summary({ d }: { d: MusicLibrary }) {
  const empty = d.categories.filter((c) => c.key !== "uncategorised" && c.count === 0);
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="text-sm font-medium text-text">
            {d.usable} of {d.target} tracks ready
          </p>
          <p className="text-xs text-muted">
            {empty.length ? `Nothing yet in: ${empty.map((c) => c.label).join(", ")}.` : "Every category has at least one track."}
          </p>
        </div>
        <div className="w-full sm:w-64">
          <Progress value={Math.min(1, d.usable / d.target)} />
        </div>
      </div>
      <p className="mt-3 text-xs text-faint">
        Only licences that allow monetised use are accepted. No licence guarantees a video won't get a Content ID claim: some artists register their music.
        The saved licence proof is what you'd use to dispute one.
      </p>
    </Card>
  );
}

function CategoryFilter({ d, value, onChange }: { d: MusicLibrary; value: string; onChange: (v: string) => void }) {
  const items = [{ key: ALL, label: "All", count: d.tracks.length }, ...d.categories];
  return (
    <div role="radiogroup" aria-label="Music category" className="flex flex-wrap gap-2">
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

function Tracks({ d, category, preview }: { d: MusicLibrary; category: string; preview: Preview }) {
  const apply = useApply();
  const [text, setText] = useState("");
  const [favOnly, setFavOnly] = useState(false);
  const [remove, setRemove] = useState<LibraryTrack | null>(null);
  const [licence, setLicence] = useState<number | null>(null);
  const shown = useMemo(() => {
    const t = text.trim().toLowerCase();
    return d.tracks.filter(
      (x) =>
        (category === ALL || x.category === category) &&
        (!favOnly || x.favourite) &&
        (!t || [x.title, x.creator, x.mood, ...x.tags].some((v) => v.toLowerCase().includes(t))),
    );
  }, [d.tracks, category, text, favOnly]);
  const edit = useMutation({
    mutationFn: ({ id, body }: { id: number; body: { category?: string; favourite?: boolean } }) => api.musicEdit(id, body),
    onSuccess: apply,
    onError: (e: Error) => toast.error(e.message),
  });
  const del = useMutation({
    mutationFn: (t: LibraryTrack) => api.musicDelete(t.id, t.usage_count > 0),
    onSuccess: (r) => {
      apply(r);
      setRemove(null);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <Card className="min-w-0">
      <CardHeader icon={<Music className="h-4 w-4" aria-hidden />} title={`Your tracks · ${shown.length}`} description="Used automatically by mood and topic, least recently used first." />
      <div className="flex flex-wrap gap-2 px-4 pb-3">
        <Input aria-label="Search your tracks" placeholder="Search title, artist, tag…" value={text} onChange={(e) => setText(e.target.value)} className="min-w-0 flex-1" />
        <Button variant={favOnly ? "primary" : "secondary"} onClick={() => setFavOnly((v) => !v)} aria-pressed={favOnly}>
          <Star className="h-4 w-4" aria-hidden /> Favourites
        </Button>
      </div>
      {shown.length ? (
        <ul className="divide-y divide-border px-4 pb-2">
          {shown.map((t) => (
            <li key={t.id} className="flex items-start gap-3 py-3">
              <PlayButton p={preview} id={`lib-${t.id}`} url={t.url} label={t.title} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  {t.problems.length ? <XCircle className="h-4 w-4 shrink-0 text-danger" aria-label="Not usable" /> : null}
                  <p className="truncate text-sm font-medium text-text">{t.title}</p>
                </div>
                <p className="truncate text-xs text-muted">
                  {t.creator || "Unknown artist"} · {mmss(t.duration_seconds)} · {t.cc_variant || t.license_status}
                  {t.usage_count ? ` · used in ${t.usage_count} video${t.usage_count === 1 ? "" : "s"}` : " · not used yet"}
                </p>
                {t.problems.map((pr) => (
                  <p key={pr} className="text-xs text-danger">
                    {pr}
                  </p>
                ))}
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <Select
                    aria-label={`Category for ${t.title}`}
                    value={t.category}
                    onChange={(e) => edit.mutate({ id: t.id, body: { category: e.target.value } })}
                    className="h-8 w-auto text-xs"
                  >
                    {t.category === "uncategorised" && <option value="uncategorised">Uncategorised</option>}
                    {d.categories
                      .filter((c) => c.key !== "uncategorised")
                      .map((c) => (
                        <option key={c.key} value={c.key}>
                          {c.label}
                        </option>
                      ))}
                  </Select>
                  <Button size="sm" variant="ghost" onClick={() => setLicence(t.id)}>
                    <FileCheck2 className="h-3.5 w-3.5" aria-hidden /> Licence
                  </Button>
                </div>
              </div>
              <div className="flex shrink-0 gap-1">
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={t.favourite ? `Unfavourite ${t.title}` : `Favourite ${t.title}`}
                  aria-pressed={t.favourite}
                  onClick={() => edit.mutate({ id: t.id, body: { favourite: !t.favourite } })}
                >
                  <Star className={cn("h-4 w-4", t.favourite && "fill-warning text-warning")} aria-hidden />
                </Button>
                <Button size="icon" variant="ghost" aria-label={`Remove ${t.title}`} onClick={() => setRemove(t)}>
                  <Trash2 className="h-4 w-4" aria-hidden />
                </Button>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState
          icon={<Music className="h-5 w-5" aria-hidden />}
          title={d.tracks.length ? "No tracks match" : "No music yet"}
          description={d.tracks.length ? "Try another category or search." : "Find licensed music on the right and press Add, or import a track you already have rights to. Until then, videos are made without music."}
        />
      )}
      <ConfirmDialog
        open={remove != null}
        onOpenChange={(o) => !o && setRemove(null)}
        tone="danger"
        title={`Remove “${remove?.title || "this track"}”?`}
        description={
          remove?.usage_count
            ? `It was used in ${remove.usage_count} video${remove.usage_count === 1 ? "" : "s"}. The file and its licence proof are deleted; keep a copy of the proof if those videos stay online. Videos already made keep their sound.`
            : "The file and its licence proof are deleted. Videos already made keep their sound."
        }
        confirmLabel="Remove"
        loading={del.isPending}
        onConfirm={() => remove && del.mutate(remove)}
      />
      <LicenceDialog id={licence} onClose={() => setLicence(null)} />
    </Card>
  );
}

function LicenceDialog({ id, onClose }: { id: number | null; onClose: () => void }) {
  const q = useQuery({ queryKey: ["music-licence", id], queryFn: () => api.musicLicence(id as number), enabled: id != null });
  const t = q.data?.track;
  const rows: [string, React.ReactNode][] = t
    ? [
        ["Licence", `${t.license_status}${t.cc_variant ? ` · ${t.cc_variant}` : ""}`],
        ["Licence text", t.license_url ? <ExtLink href={t.license_url} /> : "—"],
        ["Source", t.source_url ? <ExtLink href={t.source_url} /> : t.license_source || "—"],
        ["Artist", t.creator || "—"],
        ["Credit line", t.attribution_text || "None needed"],
        ["Found through", t.provider === "openverse" ? "Openverse" : t.provider === "manual_upload" ? "Imported by you" : t.provider],
        ["Added", t.downloaded_at ? new Date(t.downloaded_at).toLocaleString() : "—"],
        ["Proof saved", t.has_license_proof ? "Yes, with the file" : "No"],
      ]
    : [];
  return (
    <Dialog open={id != null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent title={t ? t.title : "Licence"} description="What the licence said when the track was added, and where it was used." className="max-w-xl">
        {q.isLoading ? (
          <Skeleton className="h-48" />
        ) : q.error ? (
          <ErrorState error={q.error} onRetry={() => q.refetch()} />
        ) : t ? (
          <div className="space-y-4 text-sm">
            <dl className="grid grid-cols-[8rem_minmax(0,1fr)] gap-x-3 gap-y-2">
              {rows.map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-muted">{k}</dt>
                  <dd className="break-words text-text">{v}</dd>
                </div>
              ))}
            </dl>
            <div>
              <p className="mb-1 font-medium text-text">Used in</p>
              {q.data?.usage.length ? (
                <ul className="space-y-1 text-xs text-muted">
                  {q.data.usage.map((u, i) => (
                    <li key={i}>
                      {u.title} · {u.used_at ? new Date(u.used_at).toLocaleDateString() : ""}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-xs text-muted">Not used in a video yet.</p>
              )}
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function ExtLink({ href }: { href: string }) {
  return (
    <a href={href} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-1 break-all text-accent hover:underline">
      {href} <ExternalLink className="h-3 w-3 shrink-0" aria-hidden />
    </a>
  );
}

function FindMusic({ d, category, preview }: { d: MusicLibrary; category: string; preview: Preview }) {
  const apply = useApply();
  const cats = d.categories.filter((c) => c.key !== "uncategorised");
  const [cat, setCat] = useState(category || cats[0]?.key || "cinematic");
  const [words, setWords] = useState("");
  const [search, setSearch] = useState<{ cat: string; words: string; page: number } | null>(null);
  useEffect(() => {
    if (category) setCat(category);
  }, [category]);
  const results = useQuery({
    queryKey: ["music-search", search],
    queryFn: () => api.musicSearch(search!.cat, search!.words, search!.page),
    enabled: search != null,
    staleTime: 10 * 60_000,
    retry: false,
  });
  const add = useMutation({
    mutationFn: (c: MusicCandidate) => api.musicDownload(c.id, search?.cat || cat),
    onSuccess: (r) => {
      apply(r);
      results.refetch();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const label = cats.find((c) => c.key === (search?.cat || cat))?.label;
  return (
    <Card className="min-w-0">
      <CardHeader
        icon={<Search className="h-4 w-4" aria-hidden />}
        title="Find licensed music"
        description="Searches Openverse for CC0, CC BY and Public Domain music only. Preview first; Add downloads the track and saves its licence."
      />
      <form
        className="flex flex-wrap gap-2 px-4 pb-3"
        onSubmit={(e) => {
          e.preventDefault();
          setSearch({ cat, words: words.trim(), page: 1 });
        }}
      >
        <Select aria-label="Category to search" value={cat} onChange={(e) => setCat(e.target.value)} className="w-full sm:w-60">
          {cats.map((c) => (
            <option key={c.key} value={c.key}>
              {c.label}
            </option>
          ))}
        </Select>
        <Input aria-label="Your own search words (optional)" className="min-w-[10rem] flex-1" placeholder="Own words (optional), e.g. piano" maxLength={80} value={words} onChange={(e) => setWords(e.target.value)} />
        <Button type="submit" variant="primary" loading={results.isFetching && !add.isPending}>
          <Search className="h-4 w-4" aria-hidden /> Search
        </Button>
      </form>
      <div className="px-4 pb-4">
        {!search ? (
          <p className="text-xs text-faint">Pick a category and press Search. Nothing is downloaded until you press Add on a track.</p>
        ) : results.isLoading ? (
          <Skeleton className="h-56" />
        ) : results.error ? (
          <ErrorState error={results.error} onRetry={() => results.refetch()} />
        ) : results.data && results.data.results.length ? (
          <>
            <p className="mb-2 text-xs text-muted">
              {label} · page {results.data.page} · searched for {results.data.terms.map((t) => `“${t}”`).join(", ")}
            </p>
            <ul className="divide-y divide-border">
              {results.data.results.map((c) => (
                <li key={c.id} className="flex items-start gap-3 py-2.5">
                  <PlayButton p={preview} id={`ov-${c.id}`} url={c.preview_url} label={c.title} />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm text-text">{c.title}</p>
                    <p className="truncate text-xs text-muted">
                      {c.creator || "Unknown artist"} · {mmss(c.duration_seconds)} · {c.source}
                    </p>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5">
                      <Badge tone={c.needs_credit ? "info" : "success"}>{c.license}</Badge>
                      {c.needs_credit && <span className="text-[11px] text-faint">credit added to descriptions</span>}
                      {c.landing_url && (
                        <a href={c.landing_url} target="_blank" rel="noreferrer noopener" className="inline-flex items-center gap-0.5 text-[11px] text-accent hover:underline">
                          source <ExternalLink className="h-3 w-3" aria-hidden />
                        </a>
                      )}
                    </div>
                  </div>
                  {c.in_library_id ? (
                    <Badge tone="success" className="shrink-0">
                      <Check className="h-3 w-3" aria-hidden /> In library
                    </Badge>
                  ) : (
                    <Button size="sm" variant="secondary" className="shrink-0" loading={add.isPending && add.variables?.id === c.id} disabled={add.isPending} onClick={() => add.mutate(c)}>
                      <Plus className="h-3.5 w-3.5" aria-hidden /> Add
                    </Button>
                  )}
                </li>
              ))}
            </ul>
            <div className="mt-3 flex justify-between gap-2">
              <Button size="sm" variant="ghost" disabled={results.data.page <= 1} onClick={() => setSearch((s) => s && { ...s, page: s.page - 1 })}>
                Previous
              </Button>
              <Button size="sm" variant="ghost" disabled={!results.data.has_more} onClick={() => setSearch((s) => s && { ...s, page: s.page + 1 })}>
                More results
              </Button>
            </div>
          </>
        ) : (
          <p className="text-xs text-muted">No licensed tracks matched. Try other words.</p>
        )}
      </div>
    </Card>
  );
}

function ImportTrack({ d, category }: { d: MusicLibrary; category: string }) {
  const apply = useApply();
  const cats = d.categories.filter((c) => c.key !== "uncategorised");
  const blank = { title: "", creator: "", license: "", cc: "", source: "", licUrl: "", credit: "", mood: "" };
  const [f, setF] = useState(blank);
  const [cat, setCat] = useState(category || "");
  const [file, setFile] = useState<File | null>(null);
  const [formKey, setFormKey] = useState(0);
  useEffect(() => {
    if (category) setCat(category);
  }, [category]);
  const set = (k: keyof typeof blank) => (e: { target: { value: string } }) => setF((v) => ({ ...v, [k]: e.target.value }));
  const isCc = /creative commons/i.test(f.license);
  const m = useMutation({
    mutationFn: () =>
      api.musicUpload({
        file: file as File,
        title: f.title,
        creator: f.creator,
        category: cat,
        license_status: f.license,
        license_source: f.source,
        license_url: f.licUrl,
        attribution_text: f.credit,
        cc_variant: isCc ? f.cc : "",
        mood: f.mood,
      }),
    onSuccess: (r) => {
      apply(r);
      setF(blank);
      setFile(null);
      setFormKey((k) => k + 1);
    },
  });
  return (
    <Card key={formKey} className="min-w-0">
      <CardHeader
        icon={<Upload className="h-4 w-4" aria-hidden />}
        title="Import a track you have rights to"
        description="For example from the YouTube Audio Library (YouTube Studio → Audio Library → Download), which has the lowest risk of claims, or a licence you bought."
      />
      <div className="space-y-3 px-4 pb-4">
        <Field label="File (MP3, WAV, M4A or OGG, up to 40 MB)" htmlFor="im-file">
          <Input id="im-file" type="file" accept=".mp3,.wav,.m4a,.ogg" onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Title" htmlFor="im-title">
            <Input id="im-title" value={f.title} maxLength={200} onChange={set("title")} />
          </Field>
          <Field label="Artist" htmlFor="im-creator">
            <Input id="im-creator" value={f.creator} maxLength={200} onChange={set("creator")} />
          </Field>
          <Field label="Category" htmlFor="im-cat">
            <Select id="im-cat" value={cat} onChange={(e) => setCat(e.target.value)}>
              <option value="">Choose…</option>
              {cats.map((c) => (
                <option key={c.key} value={c.key}>
                  {c.label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Mood (optional)" htmlFor="im-mood">
            <Input id="im-mood" value={f.mood} maxLength={60} placeholder="calm, upbeat" onChange={set("mood")} />
          </Field>
        </div>
        <Field label="Licence" htmlFor="im-lic">
          <Select id="im-lic" value={f.license} onChange={set("license")}>
            <option value="">Choose the licence…</option>
            {d.licenses.map((l) => (
              <option key={l}>{l}</option>
            ))}
          </Select>
        </Field>
        {isCc && (
          <Field label="Creative Commons type" htmlFor="im-cc" hint="NC (non-commercial) and ND types aren't allowed on a monetised channel.">
            <Select id="im-cc" value={f.cc} onChange={set("cc")}>
              <option value="">Choose…</option>
              {d.cc_variants.map((v) => (
                <option key={v}>{v}</option>
              ))}
            </Select>
          </Field>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Where the licence comes from" htmlFor="im-src" hint="A link, licence ID or receipt number.">
            <Input id="im-src" value={f.source} maxLength={300} onChange={set("source")} />
          </Field>
          <Field label="Licence text link (optional)" htmlFor="im-licurl">
            <Input id="im-licurl" value={f.licUrl} maxLength={300} placeholder="https://…" onChange={set("licUrl")} />
          </Field>
        </div>
        <Field label="Credit text" htmlFor="im-credit" hint="Required for CC BY: it's added to the description.">
          <Input id="im-credit" value={f.credit} maxLength={500} placeholder="Track by Artist (CC BY 4.0) link" onChange={set("credit")} />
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
