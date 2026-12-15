import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Circle,
  Clapperboard,
  Clock,
  Download,
  FileVideo,
  Film,
  Library,
  Music,
  ImageIcon,
  ListChecks,
  Loader2,
  PlayCircle,
  RefreshCw,
  RotateCcw,
  ScrollText,
  Upload,
  Wand2,
  XCircle,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useProduction, useRefreshStudio } from "@/lib/queries";
import type { ProductionData, ProductionScene, ProductionStage, ProductionTracks, SceneLibraryCandidate } from "@/lib/types";
import { cn, formatDuration, timeAgo } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Dialog, DialogContent } from "@/components/ui/Dialog";
import { Field, Input, Segmented, Select, Textarea } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Progress } from "@/components/ui/Progress";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { Tabs } from "@/components/ui/Tabs";
import { NoVideoChosen, useStudioVideo, VideoPicker } from "@/components/studio/VideoPicker";

export default function ProductionStudio() {
  const { id, setId } = useStudioVideo();
  const q = useProduction(id);
  return (
    <div>
      <PageHeader
        title="Video Production"
        description="Pictures for every scene, captions, music and the final MP4, timed to the voiceover."
        actions={<VideoPicker id={id} onChange={setId} />}
      />
      {id == null ? (
        <NoVideoChosen what="make its video" />
      ) : q.isLoading ? (
        <div className="space-y-4">
          <Skeleton className="h-20" />
          <div className="grid gap-4 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
            <Skeleton className="h-[460px]" />
            <Skeleton className="h-[460px]" />
          </div>
        </div>
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : q.data ? (
        <Workspace key={q.data.project.id} data={q.data} />
      ) : null}
    </div>
  );
}

function Workspace({ data }: { data: ProductionData }) {
  const id = data.project.id;
  const videoRef = useRef<HTMLVideoElement>(null);
  const [time, setTime] = useState(0);
  const [fileLength, setFileLength] = useState<number | null>(null);
  const [selected, setSelected] = useState<number | null>(data.scenes[0]?.number ?? null);
  const scene = data.scenes.find((s) => s.number === selected) || null;
  const working = data.task?.phase === "visuals" || data.task?.phase === "rendering";
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [music, setMusic] = useState(data.options.music.some((m) => m.key === data.settings.music) ? data.settings.music : "auto");
  const [voiceVol, setVoiceVol] = useState(data.settings.voice_volume);
  const [musicVol, setMusicVol] = useState(data.settings.music_volume);
  const sound: Sound = { music, setMusic, voiceVol, setVoiceVol, musicVol, setMusicVol };
  const [trackKey, setTrackKey] = useState({ music, musicVol, voiceVol });
  useEffect(() => {
    const t = setTimeout(() => setTrackKey({ music, musicVol, voiceVol }), 350); // redraw after the slider settles
    return () => clearTimeout(t);
  }, [music, musicVol, voiceVol]);
  const hasVoice = data.stages.some((s) => s.key === "voice" && s.state !== "todo");
  const tracks = useQuery({
    queryKey: ["tracks", id, trackKey, data.scenes.map((s) => `${s.number}:${s.duration}`).join(",")],
    queryFn: () => api.productionTracks(id, trackKey.music, trackKey.musicVol, trackKey.voiceVol),
    enabled: hasVoice,
    staleTime: 60_000,
    placeholderData: (prev) => prev,
  });

  // When a task finishes, refresh everything once and tell the person.
  const lastPhase = useRef(data.task?.phase);
  useEffect(() => {
    const now = data.task?.phase;
    if (lastPhase.current && lastPhase.current !== now && (now === "done" || now === "failed")) {
      refresh();
      if (now === "done") toast.success("The video is ready.");
      else toast.error("Creating the video didn't finish. See the message at the top.");
    }
    lastPhase.current = now;
  }, [data.task?.phase, refresh]);

  const jump = (s: ProductionScene) => {
    setSelected(s.number);
    const v = videoRef.current;
    if (v && data.video.url) v.currentTime = s.start;
  };
  const seek = (t: number) => {
    const hit = data.scenes.find((s) => t >= s.start && t < s.end) || data.scenes[data.scenes.length - 1];
    if (hit) setSelected(hit.number);
    const v = videoRef.current;
    if (v && data.video.url) v.currentTime = t;
    setTime(t);
  };
  const activeByTime = data.scenes.find((s) => time >= s.start && time < s.end)?.number;

  return (
    <div className="space-y-4">
      <StageStrip stages={data.stages} id={id} />
      <StatusBanner data={data} />

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        {/* Preview + timeline */}
        <Card className="min-w-0">
          <CardHeader
            icon={<Film className="h-4 w-4" aria-hidden />}
            title="Preview"
            description={
              data.video.url
                ? `${data.video.aspect}${fileLength ? ` · ${formatDuration(fileLength)}` : ""}`
                : "The finished video plays here."
            }
            action={
              data.video.url ? (
                <a href={data.video.url} download={data.video.path_name || `video-${id}.mp4`}>
                  <Button size="sm" variant="ghost">
                    <Download className="h-3.5 w-3.5" aria-hidden /> MP4
                  </Button>
                </a>
              ) : undefined
            }
          />
          <div className="space-y-4 p-4 pt-0">
            <div className="grid place-items-center overflow-hidden rounded-lg border border-border bg-black/80">
              {data.video.url ? (
                <video
                  ref={videoRef}
                  key={data.video.url}
                  src={data.video.url}
                  controls
                  preload="metadata"
                  onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
                  onLoadedMetadata={(e) => Number.isFinite(e.currentTarget.duration) && setFileLength(e.currentTarget.duration)}
                  className={cn(data.video.aspect === "9:16" ? "h-[520px] max-h-[70vh] w-auto" : "aspect-video w-full")}
                />
              ) : (
                <div className={cn("grid w-full place-items-center text-center text-sm text-faint", data.video.aspect === "9:16" ? "h-[420px]" : "aspect-video")}>
                  <div>
                    <FileVideo className="mx-auto mb-2 h-8 w-8" aria-hidden />
                    {working ? "Being made…" : "No finished video yet"}
                  </div>
                </div>
              )}
            </div>
            <StudioTimeline
              scenes={data.scenes}
              tracks={tracks.data}
              loading={tracks.isFetching}
              error={tracks.isError ? (tracks.error as Error).message : ""}
              selected={selected}
              playing={activeByTime}
              time={time}
              onPick={jump}
              onSeek={seek}
            />
          </div>
        </Card>

        {/* Create + scene inspector */}
        <div className="min-w-0 space-y-4">
          <CreateCard data={data} sound={sound} />
          {scene && <SceneInspector id={id} scene={scene} data={data} onChanged={(r) => qc.setQueryData(["production", id], r)} />}
        </div>
      </div>

      {data.scenes.length > 0 && (
        <Card>
          <CardHeader icon={<ImageIcon className="h-4 w-4" aria-hidden />} title="Scenes" description={`${data.scenes.length} scenes, one picture or clip each. Click one to inspect it.`} />
          <div className="grid grid-cols-2 gap-3 p-4 pt-0 sm:grid-cols-3 xl:grid-cols-4">
            {data.scenes.map((s) => (
              <button
                key={s.number}
                onClick={() => jump(s)}
                className={cn(
                  "group overflow-hidden rounded-md border text-left transition-colors",
                  selected === s.number ? "border-accent/60 ring-2 ring-accent/25" : "border-border hover:border-border-strong",
                )}
              >
                <SceneThumb scene={s} className="aspect-video" />
                <div className="space-y-1 p-2">
                  <div className="flex items-center gap-1.5 text-[11px] text-faint">
                    <span className="font-medium text-text">#{s.number}</span>
                    <span>{s.duration.toFixed(1)}s</span>
                    {s.text_card && <Badge tone="warning">Text slide</Badge>}
                    {s.missing && <Badge tone="danger">Missing</Badge>}
                  </div>
                  <p className="line-clamp-2 text-xs text-muted">{s.narration}</p>
                </div>
              </button>
            ))}
          </div>
        </Card>
      )}

      <ActivityCard data={data} />
    </div>
  );
}

function StageStrip({ stages, id }: { stages: ProductionStage[]; id: number }) {
  return (
    <Card>
      <ol className="grid grid-cols-2 gap-px overflow-hidden rounded-lg bg-border sm:grid-cols-5">
        {stages.map((s, i) => {
          const Icon = s.state === "done" ? CheckCircle2 : s.state === "warn" ? AlertTriangle : Circle;
          const body = (
            <div className="flex h-full items-start gap-2.5 bg-surface p-3">
              <Icon className={cn("mt-0.5 h-4 w-4 shrink-0", s.state === "done" ? "text-success" : s.state === "warn" ? "text-warning" : "text-faint")} aria-hidden />
              <div className="min-w-0">
                <p className="text-sm font-medium text-text">{s.label}</p>
                <p className="truncate text-xs text-muted">{s.detail}</p>
              </div>
            </div>
          );
          return (
            <li key={s.key} className={cn("min-w-0", i === stages.length - 1 && stages.length % 2 === 1 && "col-span-2 sm:col-span-1")}>
              {s.link && s.state !== "done" ? (
                <Link to={`${s.link}?video=${id}`} className="block h-full hover:opacity-90">
                  {body}
                </Link>
              ) : (
                body
              )}
            </li>
          );
        })}
      </ol>
    </Card>
  );
}

function StatusBanner({ data }: { data: ProductionData }) {
  const t = data.task;
  const p = data.render_progress;
  const [, tick] = useState(0);
  const working = t?.phase === "visuals" || t?.phase === "rendering";
  useEffect(() => {
    if (!working) return;
    const i = setInterval(() => tick((x) => x + 1), 1000);
    return () => clearInterval(i);
  }, [working]);
  const elapsed = t ? Math.round(((t.finished ?? Date.now() / 1000) - t.started)) : 0;

  if (working || (p && data.busy)) {
    const pct = p && p.total ? Math.min(100, (p.done / p.total) * 100) : null;
    const rate = p && p.done > 0 ? (Date.now() / 1000 - p.started) / p.done : null;
    const eta = p && rate ? Math.max(0, Math.round((p.total - p.done) * rate)) : null;
    return (
      <div role="status" className="space-y-2 rounded-lg border border-accent/30 bg-accent-soft/30 p-4">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Loader2 className="h-4 w-4 animate-spin text-accent" aria-hidden />
          <span className="font-medium text-text">
            {t?.phase === "visuals" ? "Step 1 of 2: finding and making the scene pictures" : "Step 2 of 2: rendering the video"}
          </span>
          {t && <span className="text-muted">· {formatDuration(elapsed) || "0s"} so far</span>}
          {eta != null && <span className="text-muted">· about {formatDuration(eta) || "a few seconds"} left</span>}
        </div>
        {pct != null ? (
          <>
            <Progress value={pct / 100} />
            <p className="text-xs text-faint">
              {p!.done.toLocaleString()} of {p!.total.toLocaleString()} frames ({Math.round(pct)}%). You can leave this page; it keeps going.
            </p>
          </>
        ) : (
          <p className="text-xs text-faint">
            {t?.phase === "visuals"
              ? "Each scene gets a stock photo, an AI picture or a text slide. This takes a few seconds per scene."
              : "Starting the renderer…"}{" "}
            You can leave this page; it keeps going.
          </p>
        )}
      </div>
    );
  }
  if (data.busy)
    return (
      <div role="status" className="flex items-start gap-3 rounded-lg border border-warning/30 bg-warning/8 p-3 text-sm">
        <Clock className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
        <p className="text-muted">{data.busy}</p>
      </div>
    );
  if (t?.phase === "failed")
    return (
      <div role="alert" className="flex items-start gap-3 rounded-lg border border-danger/30 bg-danger/8 p-3 text-sm">
        <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-hidden />
        <div className="min-w-0">
          <p className="font-medium text-text">The video wasn't finished</p>
          <p className="mt-0.5 break-words text-xs text-muted">{t.message || "No reason was given."}</p>
          <p className="mt-1 text-xs text-faint">Fix what it says, then press Create video again. Pictures already made are kept.</p>
        </div>
      </div>
    );
  if (t?.phase === "done")
    return (
      <div role="status" className="flex items-start gap-3 rounded-lg border border-success/30 bg-success/8 p-3 text-sm">
        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-hidden />
        <div className="min-w-0 text-xs text-muted">
          <p className="text-sm font-medium text-text">Done in {formatDuration(elapsed) || "a moment"}</p>
          {t.visuals_message && <p className="mt-0.5 break-words">{t.visuals_message}</p>}
          <p className="mt-0.5 break-words">{t.message}</p>
        </div>
      </div>
    );
  if (data.voiceover_outdated)
    return (
      <div role="note" className="flex items-start gap-3 rounded-lg border border-warning/30 bg-warning/8 p-3 text-sm">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
        <p className="text-muted">
          The voiceover doesn't match the current script ({data.voiceover_outdated.voiceover_words} vs {data.voiceover_outdated.script_words} words).
          Make a new one in{" "}
          <Link className="text-accent hover:underline" to={`/voice?video=${data.project.id}`}>
            Voice Studio
          </Link>{" "}
          before creating the video, or the video will say the old script.
        </p>
      </div>
    );
  return null;
}

type Sound = {
  music: string;
  setMusic: (v: string) => void;
  voiceVol: number;
  setVoiceVol: (v: number) => void;
  musicVol: number;
  setMusicVol: (v: number) => void;
};

function Wave({ peaks, className, label }: { peaks: number[]; className: string; label: string }) {
  const n = peaks.length;
  const d = peaks.map((p, i) => `M${i + 0.5} ${50 - Math.max(0.6, p * 48)}V${50 + Math.max(0.6, p * 48)}`).join("");
  return (
    <svg viewBox={`0 0 ${n} 100`} preserveAspectRatio="none" className={cn("h-full w-full", className)} role="img" aria-label={label}>
      <path d={d} stroke="currentColor" strokeWidth={0.7} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function StudioTimeline({
  scenes,
  tracks,
  loading,
  error,
  selected,
  playing,
  time,
  onPick,
  onSeek,
}: {
  scenes: ProductionScene[];
  tracks?: ProductionTracks;
  loading: boolean;
  error: string;
  selected: number | null;
  playing?: number;
  time: number;
  onPick: (s: ProductionScene) => void;
  onSeek: (t: number) => void;
}) {
  const [zoom, setZoom] = useState(1);
  const sceneTotal = scenes.length ? Math.max(...scenes.map((s) => s.end)) : 0;
  const total = Math.max(tracks?.duration_sec || 0, sceneTotal, 1);
  const pct = (t: number) => `${(Math.max(0, Math.min(total, t)) / total) * 100}%`;
  const step = total > 300 ? 60 : total > 120 ? 30 : total > 40 ? 10 : 5;
  const marks = Array.from({ length: Math.floor(total / step) + 1 }, (_, i) => i * step);
  if (!scenes.length)
    return <p className="rounded-md border border-dashed border-border p-4 text-center text-xs text-faint">The timeline appears after the first Create video.</p>;
  const clickTrack = (e: React.MouseEvent<HTMLDivElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    onSeek(((e.clientX - r.left) / r.width) * total);
  };
  const row = "relative h-full";
  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between text-[11px] text-faint">
        <span>
          Timeline · {formatDuration(total)}
          {tracks && tracks.duration_sec > tracks.voice_sec + 0.1 && ` (includes ${(tracks.duration_sec - tracks.voice_sec).toFixed(0)}s music tail)`}
          {loading && " · updating…"}
        </span>
        <span className="flex items-center gap-1" role="group" aria-label="Timeline zoom">
          {[1, 2, 4].map((z) => (
            <button
              key={z}
              onClick={() => setZoom(z)}
              aria-pressed={zoom === z}
              className={cn("rounded px-1.5 py-0.5", zoom === z ? "bg-accent-soft text-accent" : "hover:text-text")}
            >
              {z}×
            </button>
          ))}
        </span>
      </div>
      <div className="flex gap-2">
        <div className="grid w-14 shrink-0 grid-rows-[14px_56px_22px_36px_36px] gap-1 text-[10px] text-faint">
          <span />
          <span className="self-center">Video</span>
          <span className="self-center">Captions</span>
          <span className="self-center">Voice</span>
          <span className="self-center">Music</span>
        </div>
        <div className="min-w-0 flex-1 overflow-x-auto rounded-md border border-border bg-surface-2">
          <div className="relative grid grid-rows-[14px_56px_22px_36px_36px] gap-1 p-1" style={{ width: `${zoom * 100}%`, minWidth: "100%" }}>
            {/* ruler */}
            <div className={cn(row, "cursor-pointer")} onClick={clickTrack}>
              {marks.map((m) => (
                <span key={m} className="absolute top-0 -translate-x-1/2 text-[9px] text-faint first:translate-x-0" style={{ left: pct(m) }}>
                  {formatDuration(m) || "0s"}
                </span>
              ))}
            </div>
            {/* video */}
            <div className={row} role="list" aria-label="Scene timeline">
              {scenes.map((s) => (
                <button
                  role="listitem"
                  key={s.number}
                  onClick={() => onPick(s)}
                  title={`Scene ${s.number} · ${s.duration.toFixed(1)}s`}
                  aria-label={`Scene ${s.number}, ${s.duration.toFixed(1)} seconds`}
                  style={{ left: pct(s.start), width: `calc(${pct(s.end - s.start)} - 2px)` }}
                  className={cn(
                    "absolute inset-y-0 overflow-hidden rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-accent",
                    selected === s.number ? "ring-2 ring-inset ring-accent" : "opacity-80 hover:opacity-100",
                  )}
                >
                  <SceneThumb scene={s} className="absolute inset-0 h-full w-full" />
                  {playing === s.number && <span className="absolute inset-x-0 bottom-0 h-1 bg-accent" />}
                  <span className="absolute left-1 top-1 rounded bg-black/60 px-1 text-[10px] font-medium text-white">{s.number}</span>
                  {s.asset_type === "video" && <Film className="absolute bottom-1 right-1 h-3 w-3 text-white drop-shadow" aria-label="Clip" />}
                  {(s.text_card || s.clip_fallback) && <span className="absolute right-1 top-1 h-2 w-2 rounded-full bg-warning" aria-hidden />}
                </button>
              ))}
            </div>
            {/* captions */}
            <div className={cn(row, "cursor-pointer")} onClick={clickTrack}>
              {(tracks?.captions || []).map((c, i) => (
                <span
                  key={i}
                  title={c.text}
                  className="absolute inset-y-0 truncate rounded-sm bg-info/15 px-1 text-[10px] leading-[22px] text-info"
                  style={{ left: pct(c.start), width: `calc(${pct(c.end - c.start)} - 1px)` }}
                >
                  {c.text}
                </span>
              ))}
              {tracks && !tracks.captions.length && <span className="text-[10px] leading-[22px] text-faint">No captions file</span>}
            </div>
            {/* voice */}
            <div className={cn(row, "cursor-pointer")} onClick={clickTrack}>
              {tracks ? (
                <div className="absolute inset-y-0 left-0" style={{ width: pct(tracks.duration_sec) }}>
                  <Wave peaks={tracks.voice} className="text-accent" label="Voice waveform" />
                </div>
              ) : (
                <span className="text-[10px] leading-9 text-faint">{error || (loading ? "Loading…" : "Needs a voiceover")}</span>
              )}
            </div>
            {/* music */}
            <div className={cn(row, "cursor-pointer")} onClick={clickTrack}>
              {tracks?.music ? (
                <div className="absolute inset-y-0 left-0" style={{ width: pct(tracks.duration_sec) }} title={tracks.music_title}>
                  <Wave peaks={tracks.music} className="text-success" label={`Music waveform: ${tracks.music_title}`} />
                </div>
              ) : (
                tracks && <span className="text-[10px] leading-9 text-faint">No music</span>
              )}
            </div>
            {/* playhead */}
            <span className="pointer-events-none absolute inset-y-0 w-px bg-text/80" style={{ left: `calc(${pct(time)} + 4px)` }} aria-hidden />
          </div>
        </div>
      </div>
      <p className="text-[10px] text-faint">Click any track to jump there. Music is drawn at its real level against the voice, with the dips under speech.</p>
    </div>
  );
}

function SceneThumb({ scene, className }: { scene: ProductionScene; className?: string }) {
  if (!scene.asset_url) return <div className={cn("grid place-items-center bg-surface-3 text-faint", className)}><ImageIcon className="h-4 w-4" aria-hidden /></div>;
  if (scene.asset_type === "video") return <video src={scene.asset_url} muted preload="metadata" className={cn("object-cover", className)} />;
  return <img src={scene.asset_url} alt="" loading="lazy" className={cn("object-cover", className)} />;
}

function CreateCard({ data, sound }: { data: ProductionData; sound: Sound }) {
  const { music, setMusic, voiceVol, setVoiceVol, musicVol, setMusicVol } = sound;
  const id = data.project.id;
  const qc = useQueryClient();
  const [style, setStyle] = useState(data.settings.style);
  const [mode, setMode] = useState(data.settings.mode);
  const [aspect, setAspect] = useState(data.settings.aspect);
  const [motion, setMotion] = useState(data.settings.motion);
  const [transition, setTransition] = useState(data.settings.transition);
  const [force, setForce] = useState(false);
  const preview = useMutation({
    mutationFn: () => api.mixPreview(id, { music, voice_volume: voiceVol, music_volume: musicVol }),
    onError: (e: Error) => toast.error(e.message),
  });
  const [confirm, setConfirm] = useState(false);
  const working = data.task?.phase === "visuals" || data.task?.phase === "rendering";
  const m = useMutation({
    mutationFn: () =>
      api.createVideo(id, { style, mode, music, aspect, force, motion, transition, voice_volume: voiceVol, music_volume: musicVol }),
    onSuccess: (r) => {
      qc.setQueryData(["production", id], r);
      toast.info("Started. This page shows the progress.");
      setConfirm(false);
    },
    onError: (e: Error) => {
      toast.error(e.message);
      setConfirm(false);
    },
  });
  const start = () => (data.project.has_video ? setConfirm(true) : m.mutate());
  return (
    <Card>
      <CardHeader
        icon={<Clapperboard className="h-4 w-4" aria-hidden />}
        title={data.project.has_video ? "Make it again" : "Create video"}
        description="Pictures for each scene, then the MP4 with captions and music."
      />
      <div className="space-y-3 p-4 pt-0">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Picture style" htmlFor="pv-style">
            <Select id="pv-style" value={style} onChange={(e) => setStyle(e.target.value)}>
              {data.options.styles.map((s) => (
                <option key={s}>{s}</option>
              ))}
            </Select>
          </Field>
          <Field
            label="Where visuals come from"
            htmlFor="pv-mode"
            hint={
              mode === "clips"
                ? "3–4 longer scenes, each a moving clip (your clips first, then Wikimedia Commons). Changing this re-cuts the scenes."
                : undefined
            }
          >
            <Select id="pv-mode" value={mode} onChange={(e) => setMode(e.target.value)}>
              {data.options.modes.map((o) => (
                <option key={o.key} value={o.key}>
                  {o.label}
                </option>
              ))}
            </Select>
          </Field>
        </div>
        <Field
          label="Background music"
          htmlFor="pv-music"
          hint={
            data.options.music_tracks ? (
              "Only tracks with a checked licence are offered, best match for this video first."
            ) : (
              <>
                No licensed tracks yet. Add some in the <Link to="/media?tab=music" className="text-accent underline">Media Library</Link>.
              </>
            )
          }
        >
          <Select id="pv-music" value={music} onChange={(e) => setMusic(e.target.value)}>
            {data.options.music.map((o) => (
              <option key={o.key} value={o.key}>
                {o.label}
              </option>
            ))}
          </Select>
        </Field>
        {(() => {
          const chosen = data.options.music.find((o) => o.key === music);
          return music !== "auto" && music !== "none" && chosen?.url ? (
            <audio key={chosen.url} controls preload="none" src={chosen.url} className="h-8 w-full" aria-label={`Listen to ${chosen.label}`} />
          ) : null;
        })()}
        {music === "auto" && data.music_pick.track && (
          <div className="flex items-start gap-2 rounded-md border border-border bg-surface-2 p-2.5 text-xs">
            <Music className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" aria-hidden />
            <div className="min-w-0 space-y-0.5">
              <p className="text-text">
                Automatic will use <span className="font-medium">{data.music_pick.track.title}</span>
                {data.music_pick.track.creator && <span className="text-muted"> by {data.music_pick.track.creator}</span>}
              </p>
              <p className="text-muted">
                This video sounds {data.music_pick.category}
                {data.music_pick.reasons.length > 0 && <> · {data.music_pick.reasons.join(" · ")}</>}
              </p>
              {data.music_pick.track.url && <audio controls preload="none" src={data.music_pick.track.url} className="mt-1 h-8 w-full max-w-xs" />}
            </div>
          </div>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Camera motion" htmlFor="pv-motion" hint="Applies to pictures; clips play as filmed.">
            <Select id="pv-motion" value={motion} onChange={(e) => setMotion(e.target.value)}>
              {data.options.motions.map((o) => (
                <option key={o.key} value={o.key}>
                  {o.label}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Between scenes" htmlFor="pv-transition">
            <Select id="pv-transition" value={transition} onChange={(e) => setTransition(e.target.value)}>
              {data.options.transitions.map((o) => (
                <option key={o.key} value={o.key}>
                  {o.label}
                </option>
              ))}
            </Select>
          </Field>
        </div>
        <div className="space-y-3 rounded-md border border-border p-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={`Voice volume · ${Math.round(voiceVol * 100)}%`} htmlFor="pv-voice-vol">
              <input id="pv-voice-vol" type="range" min={0.5} max={1.5} step={0.05} value={voiceVol} onChange={(e) => setVoiceVol(Number(e.target.value))} className="w-full accent-[hsl(var(--accent))]" />
            </Field>
            <Field label={`Music volume · ${Math.round(musicVol * 100)}%`} htmlFor="pv-music-vol">
              <input
                id="pv-music-vol"
                type="range"
                min={0}
                max={0.4}
                step={0.01}
                value={musicVol}
                disabled={music === "none"}
                onChange={(e) => setMusicVol(Number(e.target.value))}
                className="w-full accent-[hsl(var(--accent))] disabled:opacity-40"
              />
            </Field>
          </div>
          <p className="text-[11px] text-faint">
            Music dips while the narrator speaks and fades out 2 s after the last word. The finished sound is levelled to YouTube's −14 LUFS with peaks kept under −1 dBTP.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => preview.mutate()} loading={preview.isPending} disabled={!data.can_create}>
              <PlayCircle className="h-4 w-4" aria-hidden /> Preview mix (20 s)
            </Button>
            {preview.data && <span className="text-xs text-muted">{preview.data.summary}{preview.data.track ? ` · ${preview.data.track}` : " · no music"}</span>}
          </div>
          {preview.data && <audio key={preview.data.url} controls autoPlay src={preview.data.url} className="h-9 w-full" />}
        </div>
        <Field label="Shape">
          <Segmented
            name="pv-aspect"
            value={aspect}
            onChange={setAspect}
            options={[
              { value: "9:16", label: "9:16 vertical" },
              { value: "16:9", label: "16:9 wide" },
            ]}
          />
        </Field>
        <label className="flex items-start gap-2 text-xs text-muted">
          <input type="checkbox" className="mt-0.5 accent-[hsl(var(--accent))]" checked={force} onChange={(e) => setForce(e.target.checked)} />
          <span>Find new pictures for every scene (otherwise pictures already made are reused, which is faster and uses less image quota).</span>
        </label>
        <Button variant="primary" size="lg" className="w-full" onClick={start} loading={m.isPending} disabled={!data.can_create || working || !!data.busy}>
          <Wand2 className="h-4 w-4" aria-hidden /> {working ? "Being made…" : data.project.has_video ? "Create video again" : "Create video"}
        </Button>
        <p className="text-center text-xs text-faint">
          {!data.can_create
            ? "Needs a script and a voiceover first."
            : "Rendering takes about half to one and a half times the video's length on this PC; finding new pictures adds time."}
        </p>
        {data.render_report && <RenderReportNote report={data.render_report} />}
      </div>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Create the video again?"
        description="The current MP4 stays until the new one is finished, then it's replaced. If the video was already approved, that approval is reset and it needs Gate 2 again."
        confirmLabel="Create again"
        loading={m.isPending}
        onConfirm={() => m.mutate()}
      />
    </Card>
  );
}

function RenderReportNote({ report }: { report: NonNullable<ProductionData["render_report"]> }) {
  const a = report.audio || {};
  return (
    <div className="space-y-1 rounded-md border border-border bg-surface-2 p-2.5 text-xs text-muted">
      <p className="font-medium text-text">Last render</p>
      <p>
        {report.resolution} ({report.resolution_reason}) · {report.motion} motion · {report.transition.replace("_", " ")}
      </p>
      {a.loudness_lufs != null && (
        <p>
          Sound {a.loudness_lufs.toFixed(1)} LUFS, peak {a.true_peak_dbtp?.toFixed(1)} dBTP{a.music ? ` · ${a.music}` : " · no music"}
          {a.gain_capped && <span className="text-warning"> · the voice is very quiet; it was raised by the 20 dB maximum</span>}
        </p>
      )}
      {report.low_res_scenes.length > 0 && !report.qa && (
        <p className="text-warning">
          <AlertTriangle className="mr-1 inline h-3 w-3" aria-hidden />
          Small pictures that look soft: scene {report.low_res_scenes.map((s) => s.scene).join(", ")}. Pick larger ones from the library.
        </p>
      )}
      {report.qa && <RenderChecksList qa={report.qa} />}
    </div>
  );
}

const CHECK_TONE = { PASS: "text-success", WARN: "text-warning", FAIL: "text-danger" } as const;

function RenderChecksList({ qa }: { qa: NonNullable<ProductionData["render_report"]>["qa"] & object }) {
  const [open, setOpen] = useState(!qa.passed || qa.warns > 0);
  return (
    <div className="pt-1">
      <button onClick={() => setOpen((o) => !o)} aria-expanded={open} className="flex w-full items-center gap-1.5 text-left font-medium text-text">
        {qa.passed ? <CheckCircle2 className="h-3.5 w-3.5 text-success" aria-hidden /> : <XCircle className="h-3.5 w-3.5 text-danger" aria-hidden />}
        {qa.passed
          ? `Checks passed (${qa.checks.length - qa.warns} of ${qa.checks.length}${qa.warns ? `, ${qa.warns} to look at` : ""})`
          : `Failed ${qa.fails} check${qa.fails > 1 ? "s" : ""}, so it isn't marked as rendered`}
        <ChevronDown className={cn("ml-auto h-3.5 w-3.5 transition-transform", open && "rotate-180")} aria-hidden />
      </button>
      {open && (
        <ul className="mt-1.5 space-y-1.5">
          {qa.checks.map((c) => (
            <li key={c.key} className="flex gap-1.5">
              <span className={cn("w-9 shrink-0 text-[10px] font-semibold", CHECK_TONE[c.status])}>{c.status}</span>
              <span>
                <span className="text-text">{c.label}.</span> {c.details}
                {c.fix && c.status !== "PASS" && <span className="block text-faint">{c.fix}</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function SceneInspector({
  id,
  scene,
  data,
  onChanged,
}: {
  id: number;
  scene: ProductionScene;
  data: ProductionData;
  onChanged: (r: ProductionData) => void;
}) {
  const refresh = useRefreshStudio();
  const [prompt, setPrompt] = useState("");
  const [replaceOpen, setReplaceOpen] = useState(false);
  const [libraryOpen, setLibraryOpen] = useState(false);
  const blocked = !!data.busy || data.task?.phase === "visuals" || data.task?.phase === "rendering";
  const redo = useMutation({
    mutationFn: () => api.redoScene(id, scene.number, prompt),
    onSuccess: (r) => {
      onChanged(r);
      refresh();
      toast.success(`${r.message} Create the video again to use it.`);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  useEffect(() => setPrompt(""), [scene.number]);
  return (
    <Card>
      <CardHeader
        icon={<ImageIcon className="h-4 w-4" aria-hidden />}
        title={`Scene ${scene.number}`}
        description={`${formatDuration(scene.start) || "0s"} – ${formatDuration(scene.end)} · ${scene.duration.toFixed(1)}s`}
      />
      <div className="space-y-3 p-4 pt-0">
        <SceneThumb scene={scene} className="aspect-video w-full rounded-md border border-border" />
        <p className="text-sm text-text">{scene.narration}</p>
        <div className="flex flex-wrap gap-1.5">
          {scene.text_card ? <Badge tone="warning">Text slide, not a real picture</Badge> : <Badge tone="success">Real {scene.asset_type === "video" ? "clip" : "picture"}</Badge>}
          {scene.clip_fallback && <Badge tone="warning">Picture: no matching clip found</Badge>}
          {scene.from_library && <Badge tone="accent">From your library</Badge>}
          {scene.provider && <Badge tone="neutral">{scene.provider.replace(/_/g, " ")}</Badge>}
          {scene.license && <Badge tone="info">{scene.license}</Badge>}
          {scene.safety_flagged && <Badge tone="danger">Prompt was toned down for safety</Badge>}
        </div>
        {scene.license_source && <p className="break-words text-[11px] text-faint">Source: {scene.license_source}</p>}
        <SceneTiming id={id} scene={scene} data={data} blocked={blocked} onChanged={onChanged} />
        {scene.keywords.length > 0 && (
          <p className="text-xs text-muted">
            Searched for: <span className="text-text">{scene.keywords.join(" · ")}</span>
            {scene.match_reasons.length > 0 && <span className="text-faint"> ({scene.match_reasons.join(", ")})</span>}
          </p>
        )}
        <Field label="Describe the picture you want (optional)" htmlFor="sc-prompt" hint="Leave empty to use the scene's own description.">
          <Textarea id="sc-prompt" rows={2} maxLength={1500} placeholder={scene.prompt.slice(0, 140)} value={prompt} onChange={(e) => setPrompt(e.target.value)} />
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" onClick={() => redo.mutate()} loading={redo.isPending} disabled={blocked}>
            <RefreshCw className="h-4 w-4" aria-hidden /> New picture
          </Button>
          <Button variant="outline" onClick={() => setLibraryOpen(true)} disabled={blocked}>
            <Library className="h-4 w-4" aria-hidden /> Pick from library
          </Button>
          <Button variant="outline" onClick={() => setReplaceOpen(true)} disabled={blocked}>
            <Upload className="h-4 w-4" aria-hidden /> Use my own file
          </Button>
        </div>
      </div>
      <LibraryPickDialog open={libraryOpen} onOpenChange={setLibraryOpen} id={id} scene={scene.number} onDone={onChanged} />
      <ReplaceDialog open={replaceOpen} onOpenChange={setReplaceOpen} id={id} scene={scene.number} licenses={data.options.licenses} onDone={onChanged} />
    </Card>
  );
}

const MOTION_LABELS: Record<string, string> = {
  auto: "Automatic (from the video's style)",
  zoom_in: "Zoom in",
  zoom_out: "Zoom out",
  pan_left: "Pan left",
  pan_right: "Pan right",
  ken_burns: "Ken Burns (zoom and drift)",
  none: "No movement",
};
const TRANSITION_LABELS: Record<string, string> = {
  auto: "Automatic (the video's setting)",
  crossfade: "Crossfade",
  fade_black: "Fade through black",
  cut: "Cut",
};

function SceneTiming({
  id,
  scene,
  data,
  blocked,
  onChanged,
}: {
  id: number;
  scene: ProductionScene;
  data: ProductionData;
  blocked: boolean;
  onChanged: (r: ProductionData) => void;
}) {
  const [length, setLength] = useState(scene.duration.toFixed(1));
  useEffect(() => setLength(scene.duration.toFixed(1)), [scene.number, scene.duration]);
  const isLast = data.scenes[data.scenes.length - 1]?.number === scene.number;
  const neighbour = isLast ? data.scenes[data.scenes.length - 2] : data.scenes[data.scenes.findIndex((s) => s.number === scene.number) + 1];
  const maxLen = neighbour ? scene.duration + neighbour.duration - 1 : scene.duration;
  const m = useMutation({
    mutationFn: (body: { motion?: string; transition?: string; duration?: number }) => api.editScene(id, scene.number, body),
    onSuccess: (r) => {
      onChanged(r);
      toast.success(`${r.message} Create the video again to see it.`);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const parsed = Number(length);
  const lengthOk = Number.isFinite(parsed) && parsed >= 1 && parsed <= maxLen + 0.001 && Math.abs(parsed - scene.duration) >= 0.05;
  return (
    <div className="space-y-3 rounded-md border border-border p-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Camera motion" htmlFor="sc-motion" hint={scene.asset_type === "video" ? "Clips play as filmed." : undefined}>
          <Select id="sc-motion" value={scene.motion} disabled={blocked || m.isPending || scene.asset_type === "video"} onChange={(e) => m.mutate({ motion: e.target.value })}>
            {Object.entries(MOTION_LABELS).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </Select>
        </Field>
        <Field label={isLast ? "Into the end" : "Into the next scene"} htmlFor="sc-transition" hint={isLast ? "The video always fades out at the end." : undefined}>
          <Select id="sc-transition" value={scene.transition} disabled={blocked || m.isPending || isLast} onChange={(e) => m.mutate({ transition: e.target.value })}>
            {Object.entries(TRANSITION_LABELS).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      {neighbour && (
        <Field
          label="Length (seconds)"
          htmlFor="sc-length"
          hint={`Moves the cut with scene ${neighbour.number}, so the video stays in time with the voice. 1.0–${maxLen.toFixed(1)} s.`}
        >
          <div className="flex gap-2">
            <Input id="sc-length" type="number" inputMode="decimal" min={1} max={maxLen} step={0.1} value={length} onChange={(e) => setLength(e.target.value)} className="w-28" />
            <Button variant="secondary" size="sm" disabled={blocked || !lengthOk} loading={m.isPending && m.variables?.duration != null} onClick={() => m.mutate({ duration: parsed })}>
              <Clock className="h-3.5 w-3.5" aria-hidden /> Set length
            </Button>
          </div>
        </Field>
      )}
    </div>
  );
}

function CandidateThumb({ c }: { c: SceneLibraryCandidate }) {
  if (c.kind === "video" && !c.thumb_url && c.url) return <video src={c.url} muted preload="metadata" className="aspect-video w-full object-cover" />;
  if (!c.thumb_url) return <div className="grid aspect-video w-full place-items-center bg-surface-3 text-faint"><ImageIcon className="h-4 w-4" aria-hidden /></div>;
  return <img src={c.thumb_url} alt="" loading="lazy" className="aspect-video w-full object-cover" />;
}

function LibraryPickDialog({
  open,
  onOpenChange,
  id,
  scene,
  onDone,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  id: number;
  scene: number;
  onDone: (r: ProductionData) => void;
}) {
  const refresh = useRefreshStudio();
  const [goodOnly, setGoodOnly] = useState(true);
  const q = useQuery({ queryKey: ["scene-library", id, scene], queryFn: () => api.sceneLibrary(id, scene), enabled: open });
  const m = useMutation({
    mutationFn: (assetId: number) => api.useSceneLibrary(id, scene, assetId),
    onSuccess: (r) => {
      onDone(r);
      refresh();
      toast.success(`${r.message} Create the video again to use it.`);
      onOpenChange(false);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const all = q.data?.candidates ?? [];
  const shown = goodOnly ? all.filter((c) => c.strong_match || c.current) : all;
  return (
    <Dialog open={open} onOpenChange={(o) => !m.isPending && onOpenChange(o)}>
      <DialogContent
        title={`Pick from your library for scene ${scene}`}
        description="Licensed pictures and clips you've added, best match for this scene first. Each item is used once per video."
        className="max-w-3xl"
      >
        <div className="space-y-3">
          {q.data && q.data.keywords.length > 0 && (
            <p className="text-xs text-muted">
              Scene keywords: <span className="text-text">{q.data.keywords.join(" · ")}</span>
            </p>
          )}
          {all.length > 0 && (
            <label className="flex items-center gap-2 text-xs text-muted">
              <input type="checkbox" className="accent-[hsl(var(--accent))]" checked={goodOnly} onChange={(e) => setGoodOnly(e.target.checked)} />
              Only items that match the scene ({all.filter((c) => c.strong_match).length} of {all.length})
            </label>
          )}
          {q.isLoading ? (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
              {Array.from({ length: 6 }).map((_, i) => (
                <Skeleton key={i} className="aspect-video w-full" />
              ))}
            </div>
          ) : q.isError ? (
            <ErrorState error={q.error} onRetry={() => q.refetch()} />
          ) : shown.length === 0 ? (
            <EmptyState
              icon={<Library className="h-5 w-5" aria-hidden />}
              title={all.length ? "Nothing matches this scene's keywords" : "Your library has no pictures or clips yet"}
              description={all.length ? "Untick the box to see everything, or add matching items in the Media Library." : "Add licensed pictures or clips in the Media Library, then pick them here."}
              action={
                <Link to="/media?tab=image" className="text-sm text-accent underline">
                  Open Media Library
                </Link>
              }
            />
          ) : (
            <ul className="grid max-h-[60vh] grid-cols-2 gap-3 overflow-y-auto pr-1 sm:grid-cols-3">
              {shown.map((c) => {
                const taken = c.used_in_scene != null;
                return (
                  <li key={c.id} className={cn("overflow-hidden rounded-md border bg-surface-2", c.current ? "border-accent" : "border-border")}>
                    <CandidateThumb c={c} />
                    <div className="space-y-1.5 p-2">
                      <p className="truncate text-xs font-medium text-text" title={c.title}>
                        {c.kind === "video" && <Film className="mr-1 inline h-3 w-3" aria-label="Clip" />}
                        {c.title}
                      </p>
                      <p className="line-clamp-2 text-[11px] text-muted">{c.reasons.slice(0, 3).join(" · ") || c.category_label}</p>
                      <p className="truncate text-[11px] text-faint">{c.license_status}{c.cc_variant ? ` · ${c.cc_variant}` : ""}</p>
                      {c.current ? (
                        <Badge tone="accent">On this scene</Badge>
                      ) : taken ? (
                        <Badge tone="neutral">In scene {c.used_in_scene}</Badge>
                      ) : (
                        <Button size="sm" variant="secondary" className="w-full" onClick={() => m.mutate(c.id)} loading={m.isPending && m.variables === c.id} disabled={m.isPending}>
                          Use
                        </Button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

function ReplaceDialog({
  open,
  onOpenChange,
  id,
  scene,
  licenses,
  onDone,
}: {
  open: boolean;
  onOpenChange: (v: boolean) => void;
  id: number;
  scene: number;
  licenses: string[];
  onDone: (r: ProductionData) => void;
}) {
  const refresh = useRefreshStudio();
  const [file, setFile] = useState<File | null>(null);
  const [license, setLicense] = useState("");
  const [source, setSource] = useState("");
  const needsSource = !!license && license !== "Original Creation";
  const m = useMutation({
    mutationFn: () => api.replaceScene(id, scene, file as File, license, source),
    onSuccess: (r) => {
      onDone(r);
      refresh();
      toast.success(`${r.message} Create the video again to use it.`);
      onOpenChange(false);
      setFile(null);
    },
  });
  return (
    <Dialog open={open} onOpenChange={(o) => !m.isPending && onOpenChange(o)}>
      <DialogContent title={`Use your own file for scene ${scene}`} description="A PNG, JPG or WEBP picture, or a short MP4 clip.">
        <div className="space-y-4">
          <Field label="File" htmlFor="rep-file">
            <Input id="rep-file" type="file" accept=".png,.jpg,.jpeg,.webp,.mp4" onChange={(e) => setFile(e.target.files?.[0] || null)} />
          </Field>
          <Field label="Who owns this file?" htmlFor="rep-lic" hint="Choose 'Original Creation' only if you made it yourself.">
            <Select id="rep-lic" value={license} onChange={(e) => setLicense(e.target.value)}>
              <option value="">Choose the licence…</option>
              {licenses.map((l) => (
                <option key={l}>{l}</option>
              ))}
            </Select>
          </Field>
          {needsSource && (
            <Field label="Where the licence comes from" htmlFor="rep-src" hint="A link, the author's name (for Creative Commons) or a receipt.">
              <Input id="rep-src" value={source} maxLength={300} onChange={(e) => setSource(e.target.value)} />
            </Field>
          )}
          {m.error && <p role="alert" className="rounded-md border border-danger/30 bg-danger/8 p-3 text-xs text-danger">{(m.error as Error).message}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={m.isPending}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => m.mutate()} loading={m.isPending} disabled={!file || !license || (needsSource && !source.trim())}>
              <Upload className="h-4 w-4" aria-hidden /> Use this file
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function ActivityCard({ data }: { data: ProductionData }) {
  const id = data.project.id;
  const qc = useQueryClient();
  const [tab, setTab] = useState<"log" | "jobs" | "export">(data.export_package.exists && !data.project.has_video ? "export" : "log");
  const failed = data.jobs.find((j) => j.status === "failed");
  const resume = useMutation({
    mutationFn: () => api.resumeProduction(id),
    onSuccess: (r) => {
      qc.setQueryData(["production", id], r);
      toast.success(r.message);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <Card>
      <div className="px-4 pt-3">
        <Tabs
          value={tab}
          onChange={setTab}
          tabs={[
            { value: "log", label: <span className="inline-flex items-center gap-1.5"><ScrollText className="h-3.5 w-3.5" aria-hidden />Production log</span> },
            { value: "jobs", label: <span className="inline-flex items-center gap-1.5"><ListChecks className="h-3.5 w-3.5" aria-hidden />Automatic production</span>, count: data.jobs.length },
            ...(data.export_package.exists ? [{ value: "export" as const, label: <span className="inline-flex items-center gap-1.5"><Upload className="h-3.5 w-3.5" aria-hidden />Export package</span> }] : []),
          ]}
        />
      </div>
      <div className="p-4">
        {tab === "log" &&
          (data.logs.length ? (
            <ol className="max-h-80 space-y-1 overflow-y-auto">
              {data.logs.map((l) => (
                <li key={l.id} className="flex gap-3 rounded-md px-2 py-1.5 text-xs hover:bg-surface-2">
                  <span className="w-20 shrink-0 text-faint">{timeAgo(l.at)}</span>
                  <span className="w-28 shrink-0 truncate text-muted">{l.stage}</span>
                  <span className="min-w-0 flex-1">
                    <span className="font-medium text-text">{l.action}</span>
                    {l.details && <span className="block break-words text-faint">{l.details}</span>}
                  </span>
                </li>
              ))}
            </ol>
          ) : (
            <EmptyState title="Nothing logged yet" />
          ))}
        {tab === "jobs" && (
          <div className="space-y-3">
            <p className="text-xs text-muted">
              After a topic is approved, automatic production makes the script, voiceover, video, thumbnail and SEO by itself and stops
              at Gate 2. It runs while the classic app or the background worker is running.
            </p>
            {failed && (
              <div role="alert" className="rounded-md border border-danger/30 bg-danger/8 p-3 text-xs">
                <p className="font-medium text-text">Job #{failed.id} failed after {failed.attempts} of {failed.max_attempts} tries</p>
                <p className="mt-1 break-words text-muted">{failed.error || "No reason was recorded."}</p>
              </div>
            )}
            {data.jobs.length > 0 ? (
              <ul className="divide-y divide-border rounded-md border border-border">
                {data.jobs.map((j) => (
                  <li key={j.id} className="flex flex-wrap items-center gap-2 px-3 py-2 text-xs">
                    <span className="font-medium text-text">#{j.id}</span>
                    <span className="text-muted">{j.type.replace(/_/g, " ")}</span>
                    <Badge tone={j.status === "completed" ? "success" : j.status === "failed" ? "danger" : j.status === "running" ? "accent" : "neutral"}>{j.status}</Badge>
                    <span className="ml-auto text-faint">{timeAgo(j.finished_at || j.created_at)}</span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-faint">No automatic production has run for this video.</p>
            )}
            <Button variant="secondary" onClick={() => resume.mutate()} loading={resume.isPending} disabled={!!data.busy}>
              <RotateCcw className="h-4 w-4" aria-hidden /> {failed ? "Try automatic production again" : "Run automatic production"}
            </Button>
          </div>
        )}
        {tab === "export" && <ExportPackage data={data} />}
      </div>
    </Card>
  );
}

function ExportPackage({ data }: { data: ProductionData }) {
  const id = data.project.id;
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [file, setFile] = useState<File | null>(null);
  const m = useMutation({
    mutationFn: () => api.attachRender(id, file as File),
    onSuccess: (r) => {
      qc.setQueryData(["production", id], r);
      refresh();
      toast.success(r.message);
      setFile(null);
    },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <div className="space-y-3 text-sm">
      <p className="text-muted">
        Every renderer on this PC was blocked once, so an export package was saved instead of a video. Render it on another computer
        (for example with <code className="rounded bg-surface-3 px-1 text-xs">render_colab.py</code>), then attach the MP4 here. It's
        checked (playable, right shape) before it counts as the video.
      </p>
      <p className="break-all rounded-md border border-border bg-bg-subtle p-2 font-mono text-xs text-faint">{data.export_package.folder}</p>
      <div className="flex flex-wrap items-end gap-2">
        <Field label="Rendered MP4" htmlFor="att-file">
          <Input id="att-file" type="file" accept=".mp4,video/mp4" onChange={(e) => setFile(e.target.files?.[0] || null)} />
        </Field>
        <Button variant="primary" onClick={() => m.mutate()} loading={m.isPending} disabled={!file || !!data.busy}>
          <PlayCircle className="h-4 w-4" aria-hidden /> Attach this video
        </Button>
      </div>
    </div>
  );
}
