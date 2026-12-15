import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useCurrentProject } from "@/lib/currentProject";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/Button";
import { Dialog, DialogClose, DialogContent } from "@/components/ui/Dialog";
import { Input } from "@/components/ui/Form";

const ROW_LABELS: Record<string, string> = {
  scripts: "script versions",
  voiceovers: "voiceovers",
  media_assets: "scene pictures and clips",
  generated_videos: "rendered videos",
  thumbnails: "thumbnails",
  approval_requests: "approvals",
  publishing_history: "publishing records",
  analytics: "analytics records",
  activity_logs: "activity log entries",
  research_references: "research sources",
  notifications: "notifications",
  pipeline_jobs: "production jobs",
  quality_reports: "quality reports",
  publish_schedule_queue: "scheduled uploads",
  asset_usage: "library usage records",
  weekly_content_plans: "weekly plan slots (kept, unlinked)",
};

function bytes(n: number): string {
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

/** Trash button + confirmation that deletes a video everywhere (database rows and files). */
export function DeleteVideoButton({ id, title, className }: { id: number; title: string; className?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOpen(true);
        }}
        aria-label={`Delete "${title}"`}
        title="Delete this video"
        className={cn(
          "grid h-7 w-7 shrink-0 place-items-center rounded-md text-muted transition-colors hover:bg-danger/15 hover:text-danger focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger",
          className,
        )}
      >
        <Trash2 className="h-3.5 w-3.5" aria-hidden />
      </button>
      {open && <DeleteVideoDialog id={id} title={title} open={open} onOpenChange={setOpen} />}
    </>
  );
}

function DeleteVideoDialog({ id, title, open, onOpenChange }: { id: number; title: string; open: boolean; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient();
  const { projectId, setProjectId } = useCurrentProject();
  const [typed, setTyped] = useState("");
  const preview = useQuery({ queryKey: ["video-delete-preview", id], queryFn: () => api.videoDeletePreview(id), staleTime: 0, gcTime: 0 });
  const del = useMutation({
    mutationFn: () => api.deleteVideo(id),
    onSuccess: (r) => {
      if (projectId === id) setProjectId(null);
      onOpenChange(false);
      qc.invalidateQueries();
      const yt = r.youtube_ids.length ? " It's still on YouTube; delete it there if you want it gone from your channel." : "";
      if (r.left_behind.length) {
        toast.warning(`Deleted "${r.title}" from the studio. ${r.left_behind.length} file(s) were in use and are left: ${r.left_behind.join(", ")}.${yt}`);
      } else {
        toast.success(`Deleted "${r.title}": ${r.rows} records and ${r.files} files (${bytes(r.bytes)}).${yt}`);
      }
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const p = preview.data;
  const ready = typed.trim().toUpperCase() === "DELETE" && !!p && !p.busy;
  return (
    <Dialog open={open} onOpenChange={(o) => !del.isPending && onOpenChange(o)}>
      <DialogContent title="Delete this video for good?" description={title}>
        {preview.isLoading ? (
          <p className="flex items-center gap-2 text-sm text-muted">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Checking what belongs to it…
          </p>
        ) : preview.isError ? (
          <p className="text-sm text-danger">{(preview.error as Error).message}</p>
        ) : p ? (
          <div className="space-y-4 text-sm">
            <div className="rounded-md border border-danger/30 bg-danger/5 p-3">
              <p className="font-medium text-text">This removes, permanently:</p>
              <ul className="mt-1.5 list-disc space-y-0.5 pl-5 text-muted">
                <li>the idea and {p.row_total - 1} linked database records</li>
                {Object.entries(p.rows).map(([k, n]) => (
                  <li key={k} className="ml-3 list-[circle] text-xs">
                    {n} {ROW_LABELS[k] || k.replace(/_/g, " ")}
                  </li>
                ))}
                <li>
                  {p.files} files and folders it made ({bytes(p.bytes)}): voiceover, captions, pictures, renders, thumbnails
                </li>
              </ul>
              <p className="mt-2 text-xs text-faint">There is no undo. Your Media and Music Library items are kept for other videos.</p>
            </div>
            {p.youtube_ids.length > 0 && (
              <p className="flex gap-2 rounded-md border border-warning/30 bg-warning/10 p-3 text-xs text-warning">
                <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
                This video was uploaded to YouTube. Deleting it here does not remove it from your channel.
              </p>
            )}
            {p.busy ? (
              <p className="text-xs text-danger">{p.busy}</p>
            ) : (
              <label className="block space-y-1.5">
                <span className="text-xs text-muted">
                  Type <span className="font-semibold text-text">DELETE</span> to confirm
                </span>
                <Input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" aria-label="Type DELETE to confirm" />
              </label>
            )}
          </div>
        ) : null}
        <div className="mt-5 flex justify-end gap-2">
          <DialogClose asChild>
            <Button variant="ghost" disabled={del.isPending}>
              Cancel
            </Button>
          </DialogClose>
          <Button variant="danger" disabled={!ready} loading={del.isPending} onClick={() => del.mutate()}>
            <Trash2 className="h-4 w-4" aria-hidden /> Delete everywhere
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
