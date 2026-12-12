import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Clapperboard,
  Clock,
  Download,
  FileText,
  Gauge,
  Mic,
  Pause,
  Play,
  RotateCcw,
  ShieldCheck,
  Subtitles,
  XCircle,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useRefreshStudio, useVoice, useVoiceOptions, useWaveform } from "@/lib/queries";
import type { SubtitleCue, VoiceCheck, VoiceData, VoiceOptions } from "@/lib/types";
import { cn, formatDuration, timeAgo } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Field, Select, Textarea } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { NoVideoChosen, useStudioVideo, VideoPicker } from "@/components/studio/VideoPicker";

const SPEEDS = [0.75, 1, 1.25, 1.5];

export default function VoiceStudio() {
  const { id, setId } = useStudioVideo();
  const q = useVoice(id);
  const opts = useVoiceOptions();
  return (
    <div>
      <PageHeader
        title="Voice Studio"
        description="Make the voiceover and its subtitles, listen to it, and check its quality."
        actions={<VideoPicker id={id} onChange={setId} />}
      />
      {id == null ? (
        <NoVideoChosen what="make its voiceover" />
      ) : q.isLoading || opts.isLoading ? (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)]">
          <Skeleton className="h-[520px]" />
          <Skeleton className="h-[520px]" />
        </div>
      ) : q.error || opts.error ? (
        <ErrorState error={q.error || opts.error} onRetry={() => (q.error ? q.refetch() : opts.refetch())} />
      ) : q.data && opts.data ? (
        <Workspace key={q.data.project.id} data={q.data} options={opts.data} />
      ) : null}
    </div>
  );
}

function Workspace({ data, options }: { data: VoiceData; options: VoiceOptions }) {
  const id = data.project.id;
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [voice, setVoice] = useState(data.voice);
  const [rate, setRate] = useState(options.rates.includes(data.rate) ? data.rate : options.default_rate);
  const [pron, setPron] = useState("");
  const [confirm, setConfirm] = useState(false);
  const [elapsed, setElapsed] = useState(0);

  const gen = useMutation({
    mutationFn: () => api.generateVoice(id, { voice, rate, pronunciation: pron }),
    onSuccess: (r) => {
      qc.setQueryData(["voice", id], r);
      qc.removeQueries({ queryKey: ["waveform", id] });
      refresh();
      toast.success(r.message);
      setConfirm(false);
    },
    onError: (e: Error) => {
      toast.error(e.message);
      setConfirm(false);
    },
  });
  useEffect(() => {
    if (!gen.isPending) return;
    setElapsed(0);
    const t = setInterval(() => setElapsed((e) => e + 1), 1000);
    return () => clearInterval(t);
  }, [gen.isPending]);

  const suited = new Set(data.suggested_voices);
  const start = () => (data.audio ? setConfirm(true) : gen.mutate());
  const blocked = !data.has_script || !!data.busy;

  return (
    <div className="space-y-4">
      {data.busy && (
        <div role="status" className="flex items-start gap-3 rounded-lg border border-warning/30 bg-warning/8 p-3 text-sm">
          <Clock className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
          <p className="text-muted">{data.busy} Making a new voiceover is paused until then.</p>
        </div>
      )}
      {data.outdated && (
        <div role="note" className="flex items-start gap-3 rounded-lg border border-warning/30 bg-warning/8 p-3 text-sm">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden />
          <p className="text-muted">
            This voiceover doesn't match the current script ({data.outdated.voiceover_words} words spoken, the script's narration has{" "}
            {data.outdated.script_words}). It was probably made from an earlier version. Make a new voiceover before rendering the video.
          </p>
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)]">
        {/* Settings */}
        <Card>
          <CardHeader
            icon={<Mic className="h-4 w-4" aria-hidden />}
            title="Voice"
            description={`Script language: ${data.language_label}. Voices marked "Suits" read it most naturally.`}
          />
          <div className="space-y-4 p-4 pt-0">
            <div role="radiogroup" aria-label="Voice" className="grid gap-2 sm:grid-cols-2 lg:grid-cols-1 xl:grid-cols-2">
              {options.voices.map((v) => (
                <label
                  key={v.id}
                  className={cn(
                    "flex cursor-pointer flex-col gap-1 rounded-md border p-3 text-left transition-colors has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-accent/40",
                    voice === v.id ? "border-accent/60 bg-accent-soft/40" : "border-border hover:border-border-strong",
                  )}
                >
                  <input type="radio" name="voice" className="sr-only" value={v.id} checked={voice === v.id} onChange={() => setVoice(v.id)} />
                  <span className="flex items-center gap-2 text-sm font-medium text-text">
                    {v.name.split(" (")[0]}
                    {suited.has(v.id) && <Badge tone="success">Suits</Badge>}
                    {data.audio?.voice === v.id && <Badge tone="neutral">In use</Badge>}
                  </span>
                  <span className="text-xs text-faint">
                    {v.gender} · {v.language}
                  </span>
                  <span className="text-xs text-muted">{v.notes}</span>
                </label>
              ))}
            </div>
            {!suited.has(voice) && (
              <p className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning/8 p-2.5 text-xs text-muted">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-hidden />
                This voice isn't the best fit for a {data.language} script; it may sound unnatural.
              </p>
            )}
            {data.mismatch_warning && voice === data.voice && (
              <p className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning/8 p-2.5 text-xs text-muted">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-warning" aria-hidden />
                {data.mismatch_warning}
              </p>
            )}
            <Field label="Speaking speed" htmlFor="vo-rate" hint="+0% is natural. Shorts often sound better at +5% to +10%.">
              <Select id="vo-rate" value={rate} onChange={(e) => setRate(e.target.value)}>
                {options.rates.map((r) => (
                  <option key={r} value={r}>
                    {r === "+0%" ? "Normal (+0%)" : r}
                  </option>
                ))}
              </Select>
            </Field>
            <details className="group rounded-md border border-border p-3">
              <summary className="cursor-pointer text-xs font-medium text-muted">Pronunciation fixes (optional)</summary>
              <div className="mt-3">
                <Field label="One per line: word = how to say it" htmlFor="vo-pron" hint='For example: GPT = G P T'>
                  <Textarea id="vo-pron" rows={3} maxLength={2000} value={pron} onChange={(e) => setPron(e.target.value)} />
                </Field>
              </div>
            </details>
            {!data.has_script ? (
              <EmptyState
                className="py-4"
                icon={<FileText className="h-5 w-5" aria-hidden />}
                title="No script yet"
                description="The voiceover reads the script, so write or generate one first."
                action={
                  <Link to={`/script?video=${id}`}>
                    <Button variant="primary">Open Script Studio</Button>
                  </Link>
                }
              />
            ) : (
              <div className="space-y-2">
                <Button variant="primary" size="lg" className="w-full" onClick={start} loading={gen.isPending} disabled={blocked}>
                  {data.audio ? <RotateCcw className="h-4 w-4" aria-hidden /> : <Mic className="h-4 w-4" aria-hidden />}
                  {data.audio ? "Make a new voiceover" : "Generate voiceover"}
                </Button>
                <p role="status" className="text-center text-xs text-faint">
                  {gen.isPending
                    ? `Recording ${data.spoken_words} words with Edge TTS and timing the subtitles… ${elapsed}s`
                    : `${data.spoken_words} spoken words · usually 10–60 seconds`}
                </p>
              </div>
            )}
          </div>
        </Card>

        {/* Output */}
        <div className="min-w-0 space-y-4">
          {data.audio?.url ? (
            <Player data={data} />
          ) : (
            <Card>
              <EmptyState
                icon={<Mic className="h-5 w-5" aria-hidden />}
                title="No voiceover yet"
                description="Pick a voice and generate it. You'll get an MP3, subtitles timed to the words, and a quality check."
              />
            </Card>
          )}
          {data.audio && <QualityCard id={id} />}
          {data.audio && (
            <Link to={`/production?video=${id}`} className="block">
              <Button variant="outline" className="w-full">
                <Clapperboard className="h-4 w-4" aria-hidden /> Next: make the video
              </Button>
            </Link>
          )}
        </div>
      </div>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Replace the current voiceover?"
        description="The new recording replaces the current MP3 and subtitles. A finished video made with the old voice will need rendering again, and any later approvals are reset."
        confirmLabel="Make new voiceover"
        loading={gen.isPending}
        onConfirm={() => gen.mutate()}
      />
    </div>
  );
}

function Player({ data }: { data: VoiceData }) {
  const id = data.project.id;
  const audioRef = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [speed, setSpeed] = useState(1);
  const [duration, setDuration] = useState(data.audio?.duration || 0);
  const wave = useWaveform(id, data.audio?.url);
  const cues = data.subtitles?.cues || [];
  const active = cues.findIndex((c) => time >= c.start && time < c.end);

  useEffect(() => {
    if (audioRef.current) audioRef.current.playbackRate = speed;
  }, [speed]);

  const toggle = () => {
    const a = audioRef.current;
    if (!a) return;
    if (a.paused) a.play().catch((e: Error) => toast.error(`Can't play the audio: ${e.message}`));
    else a.pause();
  };
  const seek = (t: number) => {
    const a = audioRef.current;
    if (!a) return;
    a.currentTime = Math.max(0, Math.min(duration || a.duration || 0, t));
    setTime(a.currentTime);
  };

  return (
    <Card>
      <CardHeader
        icon={<Mic className="h-4 w-4" aria-hidden />}
        title="Voiceover"
        description={
          <>
            {data.audio?.voice?.replace(/Neural$/, "")} · {data.audio?.rate || "+0%"}
            {data.audio?.updated_at ? ` · made ${timeAgo(data.audio.updated_at)}` : ""}
          </>
        }
        action={
          <div className="flex gap-1">
            {data.audio?.url && (
              <a href={data.audio.url} download={data.audio.download_name}>
                <Button size="sm" variant="ghost">
                  <Download className="h-3.5 w-3.5" aria-hidden /> MP3
                </Button>
              </a>
            )}
            {data.subtitles?.url && (
              <a href={data.subtitles.url} download={data.subtitles.download_name}>
                <Button size="sm" variant="ghost">
                  <Download className="h-3.5 w-3.5" aria-hidden /> SRT
                </Button>
              </a>
            )}
          </div>
        }
      />
      <div className="space-y-4 p-4 pt-0">
        <audio
          ref={audioRef}
          src={data.audio?.url || undefined}
          preload="metadata"
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onEnded={() => setPlaying(false)}
          onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
          onLoadedMetadata={(e) => {
            if (Number.isFinite(e.currentTarget.duration)) setDuration(e.currentTarget.duration);
            e.currentTarget.playbackRate = speed;
          }}
          onError={() => toast.error("The audio file couldn't be loaded.")}
        />
        <Waveform peaks={wave.data?.peaks} loading={wave.isLoading} error={!!wave.error} progress={duration ? time / duration : 0} onSeek={(f) => seek(f * duration)} cues={cues} duration={duration} />
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary" size="icon" onClick={toggle} aria-label={playing ? "Pause" : "Play"} className="h-11 w-11 rounded-full">
            {playing ? <Pause className="h-5 w-5" aria-hidden /> : <Play className="h-5 w-5 translate-x-px" aria-hidden />}
          </Button>
          <span className="font-mono text-sm tabular-nums text-text">
            {clock(time)} <span className="text-faint">/ {clock(duration)}</span>
          </span>
          <div className="ml-auto flex items-center gap-1" role="group" aria-label="Playback speed">
            <Gauge className="mr-1 h-4 w-4 text-faint" aria-hidden />
            {SPEEDS.map((s) => (
              <button
                key={s}
                onClick={() => setSpeed(s)}
                aria-pressed={speed === s}
                className={cn(
                  "h-7 rounded-sm px-2 text-xs transition-colors",
                  speed === s ? "bg-surface-3 text-text" : "text-muted hover:bg-surface-2 hover:text-text",
                )}
              >
                {s}×
              </button>
            ))}
          </div>
        </div>
        <SubtitleList cues={cues} active={active} onSeek={seek} wordTimings={data.subtitles?.word_timings || 0} />
      </div>
    </Card>
  );
}

function Waveform({
  peaks,
  loading,
  error,
  progress,
  onSeek,
  cues,
  duration,
}: {
  peaks?: number[];
  loading: boolean;
  error: boolean;
  progress: number;
  onSeek: (fraction: number) => void;
  cues: SubtitleCue[];
  duration: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const pick = (clientX: number) => {
    const r = ref.current?.getBoundingClientRect();
    if (r) onSeek(Math.max(0, Math.min(1, (clientX - r.left) / r.width)));
  };
  if (loading) return <Skeleton className="h-24" />;
  if (error || !peaks?.length)
    return <p className="rounded-md border border-border p-4 text-center text-xs text-faint">The waveform couldn't be drawn, but the audio still plays.</p>;
  return (
    <div
      ref={ref}
      role="slider"
      tabIndex={0}
      aria-label="Position in voiceover"
      aria-valuemin={0}
      aria-valuemax={Math.round(duration)}
      aria-valuenow={Math.round(progress * duration)}
      onClick={(e) => pick(e.clientX)}
      onKeyDown={(e) => {
        if (e.key === "ArrowRight") onSeek(Math.min(1, progress + 5 / (duration || 1)));
        if (e.key === "ArrowLeft") onSeek(Math.max(0, progress - 5 / (duration || 1)));
      }}
      className="relative h-24 cursor-pointer select-none rounded-md bg-bg-subtle px-1 outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
    >
      {/* subtitle segments as faint bands */}
      {duration > 0 &&
        cues.map((c, i) => (
          <span
            key={i}
            className="absolute bottom-0 h-1 rounded-full bg-accent/25"
            style={{ left: `${(c.start / duration) * 100}%`, width: `${Math.max(0.3, ((c.end - c.start) / duration) * 100 - 0.3)}%` }}
          />
        ))}
      <div className="flex h-full items-center gap-[2px]">
        {peaks.map((p, i) => (
          <span
            key={i}
            className={cn("flex-1 rounded-full transition-colors", i / peaks.length <= progress ? "bg-accent" : "bg-border-strong")}
            style={{ height: `${Math.max(6, p * 92)}%` }}
          />
        ))}
      </div>
    </div>
  );
}

function SubtitleList({ cues, active, onSeek, wordTimings }: { cues: SubtitleCue[]; active: number; onSeek: (t: number) => void; wordTimings: number }) {
  const listRef = useRef<HTMLOListElement>(null);
  useEffect(() => {
    if (active < 0) return;
    const el = listRef.current?.children[active] as HTMLElement | undefined;
    const box = listRef.current;
    if (el && box) box.scrollTo({ top: el.offsetTop - box.clientHeight / 2 + el.clientHeight / 2, behavior: "smooth" });
  }, [active]);
  return (
    <div>
      <div className="mb-2 flex items-center gap-2 text-xs text-muted">
        <Subtitles className="h-3.5 w-3.5" aria-hidden />
        <span className="font-medium text-text">Subtitles</span>
        <span>{cues.length} lines</span>
        {wordTimings > 0 ? <Badge tone="success">Word-timed captions</Badge> : <Badge tone="neutral">Line timing only</Badge>}
      </div>
      {cues.length === 0 ? (
        <p className="text-xs text-faint">No subtitles were found for this voiceover.</p>
      ) : (
        <ol ref={listRef} className="relative max-h-64 space-y-1 overflow-y-auto pr-1">
          {cues.map((c, i) => (
            <li key={i}>
              <button
                onClick={() => onSeek(c.start)}
                className={cn(
                  "flex w-full gap-3 rounded-md px-2.5 py-1.5 text-left text-sm transition-colors",
                  i === active ? "bg-accent-soft text-text" : "text-muted hover:bg-surface-2 hover:text-text",
                )}
              >
                <span className="w-11 shrink-0 font-mono text-[11px] tabular-nums text-faint">{clock(c.start)}</span>
                <span>{c.text}</span>
              </button>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function QualityCard({ id }: { id: number }) {
  const m = useMutation({ mutationFn: () => api.checkVoice(id), onError: (e: Error) => toast.error(e.message) });
  const r: VoiceCheck | undefined = m.data;
  const metrics = useMemo(() => (r ? describeMetrics(r.metrics) : []), [r]);
  return (
    <Card>
      <CardHeader
        icon={<ShieldCheck className="h-4 w-4" aria-hidden />}
        title="Quality check"
        description="Measures the actual file: length, silence, loudness, clipping and subtitle timing."
        action={
          <Button size="sm" variant="secondary" onClick={() => m.mutate()} loading={m.isPending}>
            {r ? "Check again" : "Run check"}
          </Button>
        }
      />
      {r && (
        <div className="space-y-3 p-4 pt-0">
          <p className={cn("flex items-center gap-2 text-sm font-medium", r.passed ? "text-success" : "text-danger")}>
            {r.passed ? <CheckCircle2 className="h-4 w-4" aria-hidden /> : <XCircle className="h-4 w-4" aria-hidden />}
            {r.passed ? (r.warnings.length ? "Usable, with things worth fixing" : "Looks good") : "Not usable as it is"}
          </p>
          {[...r.errors.map((t) => ({ t, tone: "danger" as const })), ...r.warnings.map((t) => ({ t, tone: "warning" as const }))].map((x) => (
            <p key={x.t} className={cn("flex items-start gap-2 rounded-md border p-2.5 text-xs text-muted", x.tone === "danger" ? "border-danger/30 bg-danger/8" : "border-warning/30 bg-warning/8")}>
              <AlertTriangle className={cn("mt-0.5 h-3.5 w-3.5 shrink-0", x.tone === "danger" ? "text-danger" : "text-warning")} aria-hidden />
              {x.t}
            </p>
          ))}
          {metrics.length > 0 && (
            <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
              {metrics.map(([k, v]) => (
                <div key={k} className="rounded-md border border-border p-2">
                  <dt className="text-[11px] text-faint">{k}</dt>
                  <dd className="text-sm font-medium tabular-nums text-text">{v}</dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      )}
    </Card>
  );
}

const METRIC_LABELS: Record<string, [string, (v: number) => string]> = {
  duration_sec: ["Length", (v) => formatDuration(v) || "0s"],
  words_per_minute: ["Speaking pace", (v) => `${Math.round(v)} words/min`],
  speech_ratio: ["Speech (not silence)", (v) => `${Math.round(v * 100)}%`],
  longest_silence_sec: ["Longest pause", (v) => `${v.toFixed(1)}s`],
  rms_db: ["Average loudness", (v) => `${v.toFixed(1)} dB`],
  clipped_ratio: ["Clipping", (v) => `${(v * 100).toFixed(2)}%`],
  subtitle_cues: ["Subtitle lines", (v) => String(v)],
  subtitle_end_sec: ["Subtitles end at", (v) => formatDuration(v) || "0s"],
};

function describeMetrics(m: VoiceCheck["metrics"]): [string, string][] {
  return Object.entries(m)
    .filter(([k, v]) => k in METRIC_LABELS && typeof v === "number")
    .map(([k, v]) => [METRIC_LABELS[k][0], METRIC_LABELS[k][1](v as number)]);
}

function clock(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) sec = 0;
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}
