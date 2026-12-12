import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CalendarClock,
  CheckCircle2,
  Circle,
  ExternalLink,
  History,
  Link2,
  Loader2,
  LogOut,
  MessageSquare,
  Send,
  Upload,
  XCircle,
  MonitorPlay,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { usePublishDetail, usePublishing, useRefreshStudio } from "@/lib/queries";
import type { PublishAuth, PublishDetail, PublishHistoryRow, PublishQueueRow, UploadOptions } from "@/lib/types";
import { cn, formatDateTime, formatDuration, timeAgo } from "@/lib/utils";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader } from "@/components/ui/Card";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Field, Input, Segmented, Select } from "@/components/ui/Form";
import { PageHeader } from "@/components/ui/PageHeader";
import { Progress } from "@/components/ui/Progress";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState, ErrorState } from "@/components/ui/States";
import { Tabs } from "@/components/ui/Tabs";
import { useStudioVideo, VideoPicker } from "@/components/studio/VideoPicker";

const PRIVACY_TEXT: Record<string, string> = {
  private: "Only you can see it",
  unlisted: "Anyone with the link",
  public: "Everyone",
};

export default function PublishingCenter() {
  const { id, setId } = useStudioVideo();
  const overview = usePublishing();
  return (
    <div>
      <PageHeader
        title="Publishing Center"
        description="Upload or schedule videos that passed Final Video Approval. Nothing is uploaded without your click."
        actions={<VideoPicker id={id} onChange={setId} />}
      />
      {overview.isLoading ? (
        <Skeleton className="mb-4 h-24" />
      ) : overview.error ? (
        <ErrorState error={overview.error} onRetry={() => overview.refetch()} />
      ) : overview.data ? (
        <div className="mb-4 grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          <AccountCard auth={overview.data.auth} />
          <Card>
            <CardHeader icon={<CheckCircle2 className="h-4 w-4" aria-hidden />} title="Approved, not uploaded yet" description="Passed Gate 2 and waiting for you." />
            <div className="p-4 pt-0">
              {overview.data.ready.length ? (
                <ul className="flex flex-wrap gap-2">
                  {overview.data.ready.map((p) => (
                    <li key={p.id}>
                      <button
                        onClick={() => setId(p.id)}
                        className={cn(
                          "max-w-[18rem] truncate rounded-md border px-2.5 py-1.5 text-left text-xs",
                          p.id === id ? "border-accent/60 bg-accent-soft/40 text-text" : "border-border text-muted hover:border-border-strong",
                        )}
                      >
                        #{p.id} {p.seo_title || p.title}
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-muted">
                  None right now. Videos appear here after you approve them at Gate 2 in the{" "}
                  <Link className="text-accent hover:underline" to="/approvals">
                    Approval Center
                  </Link>
                  .
                </p>
              )}
            </div>
          </Card>
        </div>
      ) : null}

      {id != null && <VideoPanel key={id} id={id} />}

      {overview.data && <Records queue={overview.data.queue} history={overview.data.history} />}
    </div>
  );
}

function AccountCard({ auth }: { auth: PublishAuth }) {
  const refresh = useRefreshStudio();
  const [confirmOut, setConfirmOut] = useState(false);
  const connect = useMutation({
    mutationFn: (captions: boolean) => api.connectYouTube(captions),
    onSuccess: (r) => {
      toast.info(r.message);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const out = useMutation({
    mutationFn: api.disconnectYouTube,
    onSuccess: (r) => {
      toast.success(r.message);
      setConfirmOut(false);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const waiting = auth.connect_task?.phase === "waiting";
  const last = useRef(auth.connect_task?.phase);
  useEffect(() => {
    const now = auth.connect_task?.phase;
    if (last.current === "waiting" && now === "done") toast.success("YouTube connected.");
    if (last.current === "waiting" && now === "failed") toast.error(auth.connect_task?.message || "Sign-in didn't finish.");
    last.current = now;
  }, [auth.connect_task?.phase, auth.connect_task?.message]);
  return (
    <Card>
      <CardHeader
        icon={<MonitorPlay className="h-4 w-4" aria-hidden />}
        title="YouTube account"
        description="Signed in with Google's own sign-in; the token is stored encrypted on this PC."
        action={auth.connected ? <Badge tone="success">Connected</Badge> : <Badge tone="warning">Not connected</Badge>}
      />
      <div className="space-y-3 p-4 pt-0 text-sm">
        <ul className="space-y-1 text-xs text-muted">
          <li className="flex items-center gap-2">
            {auth.captions_allowed ? <CheckCircle2 className="h-3.5 w-3.5 text-success" aria-hidden /> : <Circle className="h-3.5 w-3.5 text-faint" aria-hidden />}
            Captions and comments {auth.captions_allowed ? "allowed" : "not allowed yet"}
          </li>
          {auth.quota_blocked_until && (
            <li className="flex items-center gap-2 text-warning">
              <AlertTriangle className="h-3.5 w-3.5" aria-hidden /> YouTube's daily upload allowance is used up until {formatDateTime(auth.quota_blocked_until)}.
            </li>
          )}
          {!auth.client_secrets_found && (
            <li className="flex items-start gap-2 text-warning">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden /> Put your Google OAuth “Desktop app” client_secret file in the credentials folder first.
            </li>
          )}
        </ul>
        {waiting && (
          <p role="status" className="flex items-center gap-2 rounded-md bg-accent-soft/40 p-2.5 text-xs text-text">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" aria-hidden /> Finish signing in in the browser window that opened.
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          {!auth.connected && (
            <Button variant="primary" onClick={() => connect.mutate(false)} loading={connect.isPending || waiting} disabled={!auth.client_secrets_found}>
              <Link2 className="h-4 w-4" aria-hidden /> Connect YouTube
            </Button>
          )}
          {auth.connected && !auth.captions_allowed && (
            <Button variant="secondary" onClick={() => connect.mutate(true)} loading={connect.isPending || waiting}>
              <MessageSquare className="h-4 w-4" aria-hidden /> Allow captions and comments
            </Button>
          )}
          {auth.connected && (
            <Button variant="ghost" onClick={() => setConfirmOut(true)}>
              <LogOut className="h-4 w-4" aria-hidden /> Disconnect
            </Button>
          )}
        </div>
      </div>
      <ConfirmDialog
        open={confirmOut}
        onOpenChange={setConfirmOut}
        tone="danger"
        title="Disconnect YouTube?"
        description="The saved sign-in is deleted and revoked at Google. Scheduled uploads will fail until you connect again. Your videos on YouTube aren't touched."
        confirmLabel="Disconnect"
        loading={out.isPending}
        onConfirm={() => out.mutate()}
      />
    </Card>
  );
}

function VideoPanel({ id }: { id: number }) {
  const q = usePublishDetail(id);
  if (q.isLoading) return <Skeleton className="mb-4 h-[420px]" />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (!q.data) return null;
  const d = q.data;
  return (
    <div className="mb-4 grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
      <div className="min-w-0 space-y-4">
        <Card>
          <CardHeader title={`#${d.project.id} · what will be uploaded`} description={d.approved_at ? `Gate 2 approved ${timeAgo(d.approved_at)} as ${d.approved_privacy}` : "No Final Video Approval yet"} />
          <div className="space-y-3 p-4 pt-0">
            <div className="flex gap-3">
              <div className="aspect-video w-36 shrink-0 overflow-hidden rounded-md bg-surface-3">
                {d.thumbnail_url ? <img src={d.thumbnail_url} alt="" className="h-full w-full object-cover" /> : <span className="grid h-full place-items-center text-[11px] text-faint">No thumbnail</span>}
              </div>
              <div className="min-w-0">
                <p className="line-clamp-2 text-sm font-medium text-text">{d.title}</p>
                {d.hashtags && <p className="mt-1 truncate text-[11px] text-info">{d.hashtags}</p>}
                <p className="mt-1 text-[11px] text-faint">{d.made_for_kids ? "Made for kids" : "Not made for kids"}</p>
              </div>
            </div>
            {d.description && <p className="line-clamp-3 whitespace-pre-line text-xs text-muted">{d.description}</p>}
          </div>
        </Card>
        <Card>
          <CardHeader title="Before uploading" />
          <ul className="space-y-1.5 p-4 pt-0">
            {d.checklist.map((c) => (
              <li key={c.key} className="flex items-start gap-2 text-sm">
                {c.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-label="Done" /> : <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-label="Not done" />}
                <span className="min-w-0 flex-1">
                  <span className={c.ok ? "text-muted" : "text-text"}>{c.label}</span>
                  {c.detail && <span className="block text-xs text-faint">{c.detail}</span>}
                </span>
                {!c.ok && c.link && (
                  <Link to={`${c.link}?video=${d.project.id}`} className="text-xs text-accent hover:underline">
                    Fix
                  </Link>
                )}
              </li>
            ))}
          </ul>
        </Card>
      </div>
      <div className="min-w-0">{d.uploaded ? <Uploaded d={d} /> : <UploadCard d={d} />}</div>
    </div>
  );
}

function localInputValue(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function UploadCard({ d }: { d: PublishDetail }) {
  const id = d.project.id;
  const qc = useQueryClient();
  const refresh = useRefreshStudio();
  const [privacy, setPrivacy] = useState<UploadOptions["privacy"]>((["private", "unlisted", "public"].includes(d.approved_privacy) ? d.approved_privacy : "private") as UploadOptions["privacy"]);
  const [when, setWhen] = useState<"now" | "later">("now");
  const [at, setAt] = useState(() => {
    const t = new Date(Date.now() + 24 * 3600 * 1000);
    t.setHours(18, 0, 0, 0);
    return localInputValue(t);
  });
  const [category, setCategory] = useState(d.default_category);
  const [thumb, setThumb] = useState(!!d.thumbnail_url);
  const [captions, setCaptions] = useState(d.auth.captions_allowed);
  const [reviewed, setReviewed] = useState(false);
  const [publicOk, setPublicOk] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const task = d.task;
  const uploading = task?.phase === "uploading";
  const publicNeedsApproval = privacy === "public" && d.approved_privacy !== "public";
  const atDate = new Date(at);
  const opts: UploadOptions = { privacy, category, upload_thumbnail: thumb, upload_captions: captions, reviewed, confirm_public: publicOk };

  const last = useRef(task?.phase);
  useEffect(() => {
    if (last.current === "uploading" && task?.phase === "done") {
      toast.success("Uploaded to YouTube.");
      refresh();
    }
    if (last.current === "uploading" && task?.phase === "failed") toast.error("The upload didn't finish. See the message.");
    last.current = task?.phase;
  }, [task?.phase, refresh]);

  const up = useMutation({
    mutationFn: () =>
      when === "now" ? api.upload(id, opts) : api.schedulePublish(id, { ...opts, publish_at_utc: atDate.toISOString() }),
    onSuccess: (r) => {
      qc.setQueryData(["publish-detail", id], r);
      setConfirm(false);
      refresh();
      if ("message" in r && typeof r.message === "string") toast.success(r.message);
      else toast.info("Uploading. You can stay on this page to watch it.");
    },
    onError: (e: Error) => {
      toast.error(e.message);
      setConfirm(false);
    },
  });
  const reqPublic = useMutation({
    mutationFn: () => api.requestPublic(id),
    onSuccess: (r) => {
      toast.success(r.message);
      refresh();
    },
    onError: (e: Error) => toast.error(e.message),
  });

  const blockers = [
    !d.can_publish && "Finish the checklist first.",
    !reviewed && "Tick that you reviewed it.",
    publicNeedsApproval && "Public needs a new Gate 2 approval.",
    privacy === "public" && !publicOk && "Confirm public.",
    when === "later" && !(atDate.getTime() > Date.now() + 15 * 60_000) && "Pick a time at least 15 minutes ahead.",
  ].filter(Boolean) as string[];

  return (
    <Card>
      <CardHeader icon={<Upload className="h-4 w-4" aria-hidden />} title="Upload to YouTube" description="Resumable: a dropped connection continues where it stopped." />
      <div className="space-y-4 p-4 pt-0">
        {uploading && task && (
          <div role="status" className="space-y-2 rounded-lg border border-accent/30 bg-accent-soft/30 p-3">
            <p className="flex items-center gap-2 text-sm font-medium text-text">
              <Loader2 className="h-4 w-4 animate-spin text-accent" aria-hidden /> Uploading… {Math.round(task.progress * 100)}%
              <span className="font-normal text-muted">· {formatDuration(task.elapsed) || "0s"}</span>
            </p>
            <Progress value={task.progress} />
            <p className="text-xs text-faint">Keep the studio server running until it finishes.</p>
          </div>
        )}
        {task?.phase === "failed" && (
          <p role="alert" className="break-words rounded-md border border-danger/30 bg-danger/8 p-3 text-xs text-muted">
            <span className="block font-medium text-text">The upload didn't finish</span>
            {task.message}
          </p>
        )}
        {!task && d.last_failure && (
          <p className="break-words rounded-md border border-warning/30 bg-warning/8 p-3 text-xs text-muted">
            Last attempt {timeAgo(d.last_failure.at)} ({d.last_failure.status}): {d.last_failure.error}
          </p>
        )}

        <Field label="Who can see it">
          <Segmented
            name="pub-privacy"
            value={privacy}
            onChange={setPrivacy}
            options={[
              { value: "private", label: "Private" },
              { value: "unlisted", label: "Unlisted" },
              { value: "public", label: "Public" },
            ]}
          />
        </Field>
        <p className="-mt-2 text-xs text-faint">{PRIVACY_TEXT[privacy]}. Test a new format as private or unlisted first.</p>
        {publicNeedsApproval && (
          <div className="-mt-1 flex flex-wrap items-center gap-2 rounded-md border border-warning/30 bg-warning/8 p-3 text-xs text-muted">
            <span className="min-w-0 flex-1">It was approved as {d.approved_privacy}. Making it public needs a new Final Video Approval.</span>
            <Button size="sm" variant="secondary" onClick={() => reqPublic.mutate()} loading={reqPublic.isPending}>
              Ask Gate 2 for public
            </Button>
          </div>
        )}
        {privacy === "public" && !publicNeedsApproval && (
          <label className="flex items-start gap-2 text-xs text-muted">
            <input type="checkbox" className="mt-0.5 accent-[hsl(var(--accent))]" checked={publicOk} onChange={(e) => setPublicOk(e.target.checked)} />
            <span>I tested it as private or unlisted and want it public.</span>
          </label>
        )}

        <Field label="When">
          <Segmented
            name="pub-when"
            value={when}
            onChange={setWhen}
            options={[
              { value: "now", label: "Upload now" },
              { value: "later", label: "Schedule" },
            ]}
          />
        </Field>
        {when === "later" && (
          <Field
            label="Publish time (your time zone)"
            htmlFor="pub-at"
            hint={Number.isNaN(atDate.getTime()) ? undefined : `${atDate.toUTCString().replace("GMT", "UTC")}. The background worker or the classic app must be running then.`}
          >
            <Input id="pub-at" type="datetime-local" value={at} min={localInputValue(new Date(Date.now() + 16 * 60_000))} onChange={(e) => setAt(e.target.value)} />
          </Field>
        )}

        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="YouTube category" htmlFor="pub-cat">
            <Select id="pub-cat" value={category} onChange={(e) => setCategory(e.target.value)}>
              {d.categories.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label}
                </option>
              ))}
            </Select>
          </Field>
          <div className="space-y-2 pt-1 text-xs text-muted">
            <label className="flex items-start gap-2">
              <input type="checkbox" className="mt-0.5 accent-[hsl(var(--accent))]" checked={thumb} disabled={!d.thumbnail_url} onChange={(e) => setThumb(e.target.checked)} />
              <span>Set the chosen thumbnail (needs a phone-verified channel)</span>
            </label>
            <label className={cn("flex items-start gap-2", !d.auth.captions_allowed && "text-faint")}>
              <input type="checkbox" className="mt-0.5 accent-[hsl(var(--accent))]" checked={captions} disabled={!d.auth.captions_allowed} onChange={(e) => setCaptions(e.target.checked)} />
              <span>Upload subtitles as captions{!d.auth.captions_allowed && " (allow captions and comments first)"}</span>
            </label>
          </div>
        </div>

        <label className="flex items-start gap-2 rounded-md border border-border bg-bg-subtle p-3 text-sm text-text">
          <input type="checkbox" className="mt-1 accent-[hsl(var(--accent))]" checked={reviewed} onChange={(e) => setReviewed(e.target.checked)} />
          <span>I reviewed the title, video, thumbnail and who can see it.</span>
        </label>

        <Button variant="primary" size="lg" className="w-full" disabled={blockers.length > 0 || uploading} onClick={() => setConfirm(true)}>
          {when === "now" ? <Send className="h-4 w-4" aria-hidden /> : <CalendarClock className="h-4 w-4" aria-hidden />}
          {when === "now" ? "Upload to YouTube" : "Schedule upload"}
        </Button>
        {blockers.length > 0 && !uploading && <p className="text-center text-xs text-faint">{blockers[0]}</p>}
      </div>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={when === "now" ? "Upload this video to YouTube now?" : "Schedule this upload?"}
        description={
          when === "now"
            ? `“${d.title}” goes to your channel as ${privacy}. You can change visibility or delete it later in YouTube Studio.`
            : `“${d.title}” is uploaded as ${privacy} on ${formatDateTime(atDate.toISOString())}. You can cancel it here before then.`
        }
        confirmLabel={when === "now" ? "Upload" : "Schedule"}
        loading={up.isPending}
        onConfirm={() => up.mutate()}
      />
    </Card>
  );
}

function Uploaded({ d }: { d: PublishDetail }) {
  const id = d.project.id;
  const u = d.uploaded!;
  const [text, setText] = useState(d.pinned_comment);
  const [confirm, setConfirm] = useState(false);
  const post = useMutation({
    mutationFn: () => api.postComment(id, text),
    onSuccess: (r) => {
      toast.success(r.message);
      setConfirm(false);
    },
    onError: (e: Error) => {
      toast.error(e.message);
      setConfirm(false);
    },
  });
  return (
    <Card>
      <CardHeader icon={<CheckCircle2 className="h-4 w-4 text-success" aria-hidden />} title="On YouTube" description={`${u.status} · ${u.privacy}${u.scheduled ? ` · goes live ${formatDateTime(u.scheduled)}` : ""}`} />
      <div className="space-y-4 p-4 pt-0">
        <a href={u.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1.5 break-all text-sm text-accent hover:underline">
          {u.url} <ExternalLink className="h-3.5 w-3.5 shrink-0" aria-hidden />
        </a>
        <p className="text-xs text-muted">Change visibility, end screens and cards in YouTube Studio. The studio won't upload this video a second time.</p>
        <div className="space-y-2 border-t border-border pt-4">
          <Field label="Comment to post and pin" htmlFor="pub-comment" hint="Posted from your channel. YouTube's API can't pin it; pin it in YouTube Studio → Comments.">
            <textarea
              id="pub-comment"
              rows={3}
              maxLength={500}
              value={text}
              onChange={(e) => setText(e.target.value)}
              className="w-full rounded-md border border-border bg-surface px-3 py-2 text-sm text-text outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
            />
          </Field>
          <Button variant="secondary" disabled={!d.auth.captions_allowed || text.trim().length < 2} onClick={() => setConfirm(true)}>
            <MessageSquare className="h-4 w-4" aria-hidden /> Post comment
          </Button>
          {!d.auth.captions_allowed && <p className="text-xs text-faint">Allow captions and comments (YouTube account, above) to post from here, or copy it.</p>}
        </div>
      </div>
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Post this comment on your video?"
        description="It appears publicly under the video (if the video is public), from your channel."
        confirmLabel="Post"
        loading={post.isPending}
        onConfirm={() => post.mutate()}
      />
    </Card>
  );
}

function Records({ queue, history }: { queue: PublishQueueRow[]; history: PublishHistoryRow[] }) {
  const [tab, setTab] = useState<"queue" | "history">(queue.some((q) => q.status === "scheduled") ? "queue" : "history");
  const [cancelId, setCancelId] = useState<number | null>(null);
  const refresh = useRefreshStudio();
  const cancel = useMutation({
    mutationFn: (qid: number) => api.cancelSchedule(qid),
    onSuccess: (r) => {
      toast.success(r.message);
      setCancelId(null);
      refresh();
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
            { value: "queue", label: <span className="inline-flex items-center gap-1.5"><CalendarClock className="h-3.5 w-3.5" aria-hidden />Scheduled</span>, count: queue.filter((q) => q.status === "scheduled").length },
            { value: "history", label: <span className="inline-flex items-center gap-1.5"><History className="h-3.5 w-3.5" aria-hidden />Upload history</span>, count: history.length },
          ]}
        />
      </div>
      <div className="overflow-x-auto p-4">
        {tab === "queue" ? (
          queue.length ? (
            <table className="w-full min-w-[640px] text-left text-xs">
              <thead className="text-faint">
                <tr>
                  <th className="pb-2 font-medium">Video</th>
                  <th className="pb-2 font-medium">Goes up</th>
                  <th className="pb-2 font-medium">Visibility</th>
                  <th className="pb-2 font-medium">Status</th>
                  <th className="pb-2" />
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {queue.map((q) => (
                  <tr key={q.id}>
                    <td className="py-2 pr-3 text-text">#{q.idea_id} {q.title}</td>
                    <td className="py-2 pr-3 text-muted">{formatDateTime(q.at)}</td>
                    <td className="py-2 pr-3 text-muted">{q.privacy}</td>
                    <td className="py-2 pr-3">
                      <Badge tone={q.status === "scheduled" ? "accent" : q.status === "failed" ? "danger" : q.status === "uploaded" ? "success" : "neutral"}>{q.status}</Badge>
                      {q.error && <span className="mt-0.5 block max-w-xs truncate text-danger" title={q.error}>{q.error}</span>}
                    </td>
                    <td className="py-2 text-right">
                      {q.status === "scheduled" && (
                        <Button size="sm" variant="ghost" onClick={() => setCancelId(q.id)}>
                          Cancel
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <EmptyState title="Nothing scheduled" description="Use Schedule on an approved video above." />
          )
        ) : history.length ? (
          <table className="w-full min-w-[720px] text-left text-xs">
            <thead className="text-faint">
              <tr>
                <th className="pb-2 font-medium">When</th>
                <th className="pb-2 font-medium">Video</th>
                <th className="pb-2 font-medium">Result</th>
                <th className="pb-2 font-medium">Visibility</th>
                <th className="pb-2 font-medium">Thumbnail</th>
                <th className="pb-2 font-medium">YouTube</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {history.map((h) => (
                <tr key={h.id}>
                  <td className="py-2 pr-3 text-muted">{timeAgo(h.at)}</td>
                  <td className="py-2 pr-3 text-text">#{h.idea_id} {h.title}</td>
                  <td className="py-2 pr-3">
                    <Badge tone={h.video_id ? "success" : /quota/i.test(h.status) ? "warning" : "danger"}>{h.status}</Badge>
                    {h.error && <span className="mt-0.5 block max-w-xs truncate text-faint" title={h.error}>{h.error}</span>}
                  </td>
                  <td className="py-2 pr-3 text-muted">{h.privacy}</td>
                  <td className="py-2 pr-3 text-muted">{h.thumbnail_uploaded ? "Set" : "Not set"}</td>
                  <td className="py-2">
                    {h.url ? (
                      <a className="inline-flex items-center gap-1 text-accent hover:underline" href={h.url} target="_blank" rel="noreferrer">
                        {h.video_id} <ExternalLink className="h-3 w-3" aria-hidden />
                      </a>
                    ) : (
                      <span className="text-faint">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <EmptyState title="No uploads yet" />
        )}
      </div>
      <ConfirmDialog
        open={cancelId != null}
        onOpenChange={(o) => !o && setCancelId(null)}
        title="Cancel this scheduled upload?"
        description="Nothing is uploaded. The video stays approved, so you can schedule it again."
        confirmLabel="Cancel the upload"
        tone="danger"
        loading={cancel.isPending}
        onConfirm={() => cancelId != null && cancel.mutate(cancelId)}
      />
    </Card>
  );
}
