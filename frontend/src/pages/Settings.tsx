import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  Cpu,
  Info,
  KeyRound,
  Library,
  Music,
  PlayCircle,
  Plug,
  Save,
  ScrollText,
  SlidersHorizontal,
  XCircle,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useSettings } from "@/lib/queries";
import type { SettingsData } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Field, Input, Segmented, Select } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Skeleton } from "@/components/ui/Skeleton";
import { ErrorState } from "@/components/ui/States";
import { Tabs } from "@/components/ui/Tabs";

type Tab = "general" | "music" | "connections" | "system";

export default function SettingsPage() {
  const q = useSettings();
  const [tab, setTab] = useState<Tab>(() => (new URLSearchParams(window.location.search).get("tab") as Tab) || "general");
  const problems = q.data?.health.filter((h) => h.status === "warning" || h.status === "error").length || 0;
  return (
    <div>
      <PageHeader title="Settings" description="Defaults for new videos, background music, connections and how this PC is doing. Keys stay in .env." />
      {q.isLoading ? (
        <Skeleton className="h-[480px]" />
      ) : q.error ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : q.data ? (
        <div className="space-y-4">
          <Tabs
            value={tab}
            onChange={setTab}
            tabs={[
              { value: "general", label: "General" },
              { value: "music", label: "Music", count: q.data.music.tracks.length },
              { value: "connections", label: "Connections" },
              { value: "system", label: "System", count: problems || undefined },
            ]}
          />
          {tab === "general" && <General d={q.data} />}
          {tab === "music" && <MusicTab d={q.data} />}
          {tab === "connections" && <Connections d={q.data} />}
          {tab === "system" && <System d={q.data} />}
        </div>
      ) : null}
    </div>
  );
}

function useApply() {
  const qc = useQueryClient();
  return (r: SettingsData & { message: string; ok?: boolean }) => {
    qc.setQueryData(["settings"], r);
    qc.invalidateQueries({ queryKey: ["meta"] });
    qc.invalidateQueries({ queryKey: ["research-options"] });
    (r.ok === false ? toast.warning : toast.success)(r.message);
  };
}

function General({ d }: { d: SettingsData }) {
  const apply = useApply();
  const [p, setP] = useState(d.preferences);
  useEffect(() => setP(d.preferences), [d.preferences]);
  const dirty = JSON.stringify(p) !== JSON.stringify(d.preferences);
  const save = useMutation({ mutationFn: () => api.savePreferences(p), onSuccess: apply, onError: (e: Error) => toast.error(e.message) });
  const test = useMutation({
    mutationFn: () => api.checkProvider(p.ai_provider, ""),
    onSuccess: (r) => (r.ok ? toast.success : toast.warning)(r.message),
    onError: (e: Error) => toast.error(e.message),
  });
  const model = d.providers.find((x) => x.key === p.ai_provider)?.model;
  return (
    <Card>
      <CardHeader icon={<SlidersHorizontal className="h-4 w-4" aria-hidden />} title="Defaults" description="Used for new videos and by the AI writer. Each video can still be changed on its own." />
      <div className="space-y-4 p-4 pt-0">
        <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end">
          <Field label="AI writer" htmlFor="st-ai">
            <Select id="st-ai" value={p.ai_provider} onChange={(e) => setP({ ...p, ai_provider: e.target.value })}>
              {d.providers.map((x) => (
                <option key={x.key} value={x.key}>
                  {x.key}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Model (set in .env)" htmlFor="st-model">
            <Input id="st-model" value={model || "—"} disabled readOnly />
          </Field>
          <Button variant="secondary" onClick={() => test.mutate()} loading={test.isPending}>
            Test connection
          </Button>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Default category or niche" htmlFor="st-niche">
            <Input id="st-niche" value={p.niche} maxLength={80} onChange={(e) => setP({ ...p, niche: e.target.value })} />
          </Field>
          <Field label="Default audience" htmlFor="st-aud">
            <Input id="st-aud" value={p.audience} maxLength={200} onChange={(e) => setP({ ...p, audience: e.target.value })} />
          </Field>
        </div>
        <Field label="Default video language" htmlFor="st-lang" hint="New videos start with this; change it per video in Script Studio.">
          <Select id="st-lang" value={p.language} onChange={(e) => setP({ ...p, language: e.target.value })}>
            {d.languages.map((l) => (
              <option key={l.key} value={l.key}>
                {l.label}
              </option>
            ))}
          </Select>
        </Field>
        <label className="flex items-start gap-2 rounded-md border border-border bg-bg-subtle p-3 text-sm">
          <input type="checkbox" className="mt-1 accent-[hsl(var(--accent))]" checked={p.script_gate} onChange={(e) => setP({ ...p, script_gate: e.target.checked })} />
          <span>
            <span className="text-text">Also require Script Approval</span>
            <span className="block text-xs text-muted">An optional third gate. Off keeps the two mandatory gates: Topic Approval and Final Video Approval.</span>
          </span>
        </label>
        <div className="flex items-center gap-2">
          <Button variant="primary" onClick={() => save.mutate()} loading={save.isPending} disabled={!dirty}>
            <Save className="h-4 w-4" aria-hidden /> Save
          </Button>
          {dirty && <Badge tone="warning">Unsaved</Badge>}
        </div>
      </div>
    </Card>
  );
}

function MusicTab({ d }: { d: SettingsData }) {
  const apply = useApply();
  const [mode, setMode] = useState(d.music.mode);
  const [vol, setVol] = useState(d.music.volume);
  const saveM = useMutation({ mutationFn: () => api.saveMusic({ mode, volume: vol }), onSuccess: apply, onError: (e: Error) => toast.error(e.message) });
  const dirty = mode !== d.music.mode || Math.abs(vol - d.music.volume) > 0.001;
  const usable = d.music.tracks.filter((t) => !t.problems.length).length;
  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="min-w-0 space-y-4">
        <Card>
          <CardHeader icon={<Music className="h-4 w-4" aria-hidden />} title="Background music" description="Mixed quietly under the voice and turned down further while the narrator speaks." />
          <div className="space-y-4 p-4 pt-0">
            <Field label="Add music to new videos automatically">
              <Segmented
                name="mus-mode"
                value={mode}
                onChange={setMode}
                options={[
                  { value: "auto", label: "Yes, a licensed track" },
                  { value: "off", label: "No" },
                ]}
              />
            </Field>
            <Field label={`Volume under the voice · ${Math.round(vol * 100)}%`} htmlFor="mus-vol">
              <input id="mus-vol" type="range" min={0.05} max={0.4} step={0.01} value={vol} onChange={(e) => setVol(Number(e.target.value))} className="w-full accent-[hsl(var(--accent))]" />
            </Field>
            <Button variant="secondary" onClick={() => saveM.mutate()} loading={saveM.isPending} disabled={!dirty}>
              <Save className="h-4 w-4" aria-hidden /> Save music settings
            </Button>
          </div>
        </Card>
      </div>
      <Card className="min-w-0">
        <CardHeader icon={<Library className="h-4 w-4" aria-hidden />} title={`Track library · ${usable} ready`} description="Tracks are found, imported, sorted by category and removed in the Media Library, with each track's licence proof." />
        <div className="space-y-3 p-4 pt-0 text-sm">
          <p className="text-muted">
            {d.music.tracks.length
              ? `${d.music.tracks.length} track${d.music.tracks.length === 1 ? "" : "s"} in the library; ${usable} can be used.`
              : "No tracks yet. Videos are made without music until you add one."}
          </p>
          <Link to="/media">
            <Button variant="secondary">
              <Music className="h-4 w-4" aria-hidden /> Open Media Library
            </Button>
          </Link>
        </div>
      </Card>
    </div>
  );
}

function Connections({ d }: { d: SettingsData }) {
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader icon={<KeyRound className="h-4 w-4" aria-hidden />} title="Keys" description="Set in the .env file next to the app; this page only shows whether each is there." />
        <ul className="divide-y divide-border p-4 pt-0">
          {d.keys.map((k) => (
            <li key={k.name} className="flex items-start gap-3 py-2.5 text-sm">
              {k.set ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-label="Set" /> : <Info className="mt-0.5 h-4 w-4 shrink-0 text-faint" aria-label="Not set" />}
              <div className="min-w-0 flex-1">
                <p className="text-text">{k.name}</p>
                <p className="text-xs text-muted">{k.use}</p>
                <p className="break-all font-mono text-[11px] text-faint">{k.env}</p>
              </div>
              <Badge tone={k.set ? "success" : "neutral"}>{k.set ? "Set" : "Not set"}</Badge>
            </li>
          ))}
        </ul>
        <p className="px-4 pb-4 text-xs text-faint">After changing .env, restart the studio (and the classic app) so it's read again.</p>
      </Card>
      <Card>
        <CardHeader icon={<Plug className="h-4 w-4" aria-hidden />} title="Integrations" />
        <ul className="divide-y divide-border p-4 pt-0">
          {d.integrations.map((i) => (
            <li key={i.name} className="py-2.5 text-sm">
              <div className="flex items-center gap-2">
                <span className="min-w-0 flex-1 text-text">{i.name}</span>
                <Badge tone={i.available ? "success" : "neutral"}>{i.status}</Badge>
              </div>
              <p className="mt-0.5 break-words text-xs text-muted">{i.details}</p>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

function HealthIcon({ status }: { status: string }) {
  if (status === "ok") return <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-label="OK" />;
  if (status === "error") return <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-label="Problem" />;
  if (status === "warning") return <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-label="Needs attention" />;
  return <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" aria-label="Note" />;
}

function System({ d }: { d: SettingsData }) {
  const apply = useApply();
  const [confirmProbe, setConfirmProbe] = useState(false);
  const probe = useMutation({
    mutationFn: api.probeRenderers,
    onSuccess: (r) => {
      apply(r);
      setConfirmProbe(false);
    },
    onError: (e: Error) => {
      toast.error(e.message);
      setConfirmProbe(false);
    },
  });
  const test = useMutation({ mutationFn: api.testRender, onSuccess: apply, onError: (e: Error) => toast.error(e.message) });
  const r = d.renderer;
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader title="System health" description="Configuration, worker, queue and licences." />
        <ul className="space-y-2.5 p-4 pt-0">
          {d.health.map((h) => (
            <li key={h.area} className="flex items-start gap-2.5 text-sm">
              <HealthIcon status={h.status} />
              <div className="min-w-0">
                <p className="text-text">{h.area}</p>
                <p className="break-words text-xs text-muted">{h.detail}</p>
                {h.fix && h.status !== "ok" && <p className="mt-0.5 break-words text-xs text-faint">How to fix: {h.fix}</p>}
              </div>
            </li>
          ))}
        </ul>
      </Card>
      <Card>
        <CardHeader icon={<Cpu className="h-4 w-4" aria-hidden />} title="Video renderers" description={r?.reason || "Not checked yet."} />
        <div className="space-y-3 p-4 pt-0">
          {r && (
            <ul className="space-y-1.5">
              {r.backends.map((b) => (
                <li key={b.name} className="flex items-start gap-2 text-xs">
                  {b.available ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-success" aria-hidden /> : <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-faint" aria-hidden />}
                  <span className="min-w-0">
                    <span className={cn(b.available ? "text-text" : "text-muted")}>{b.name}</span>
                    {b.policy_blocked && <Badge tone="warning" className="ml-1.5">Blocked by Windows</Badge>}
                    <span className="block break-words text-faint">{b.reason}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
          <p className="text-xs text-faint">
            FFmpeg is tried only when FFMPEG_ENABLED allows it. If Windows blocks it, the studio uses PyAV; nothing tries to get around the block.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={() => setConfirmProbe(true)} loading={probe.isPending}>
              Check renderers
            </Button>
            <Button variant="ghost" onClick={() => test.mutate()} loading={test.isPending}>
              <PlayCircle className="h-4 w-4" aria-hidden /> 3-second test video
            </Button>
          </div>
        </div>
      </Card>
      <Card>
        <CardHeader icon={<ScrollText className="h-4 w-4" aria-hidden />} title="Recent warnings and errors" description={`From the studio log (secrets masked) · database ${d.storage.db_size} · logs ${d.storage.logs_size}`} />
        <ul className="max-h-80 space-y-1 overflow-y-auto p-4 pt-0">
          {d.log_problems.map((l, i) => (
            <li key={i} className="rounded-md px-2 py-1.5 text-xs hover:bg-surface-2">
              <span className="flex flex-wrap items-center gap-2">
                <Badge tone={l.level === "WARNING" ? "warning" : "danger"}>{l.level.toLowerCase()}</Badge>
                <span className="text-faint">{l.time} UTC</span>
                <span className="text-muted">{l.where}</span>
              </span>
              <span className="mt-0.5 block break-words text-text">{l.message}</span>
            </li>
          ))}
          {!d.log_problems.length && <li className="py-6 text-center text-sm text-faint">No warnings or errors logged recently.</li>}
        </ul>
      </Card>
      <Card>
        <CardHeader title="Environment" description="From .env, read-only." />
        <dl className="space-y-1.5 p-4 pt-0 text-sm">
          {d.environment.map((e) => (
            <div key={e.name} className="flex justify-between gap-3 border-b border-border/60 pb-1.5">
              <dt className="text-muted">{e.name}</dt>
              <dd className="font-mono text-xs text-text">{e.value}</dd>
            </div>
          ))}
        </dl>
      </Card>
      <ConfirmDialog
        open={confirmProbe}
        onOpenChange={setConfirmProbe}
        title="Check the renderers now?"
        description="Each allowed renderer is started once to see if it works. If FFmpeg is allowed in .env and Windows blocks it, Windows may show a notice; that is expected and the studio keeps using PyAV."
        confirmLabel="Check"
        loading={probe.isPending}
        onConfirm={() => probe.mutate()}
      />
    </div>
  );
}
