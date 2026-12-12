import { useEffect } from "react";
import { Link, useSearchParams } from "react-router";
import { Film } from "lucide-react";
import { useCurrentProject } from "@/lib/currentProject";
import { useProjects } from "@/lib/queries";
import { Select } from "@/components/ui/Form";
import { Skeleton } from "@/components/ui/Skeleton";
import { EmptyState } from "@/components/ui/States";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";

/**
 * The video a studio page works on: `?video=` in the address wins, otherwise the current video
 * chosen in the top bar. Choosing here also changes the current video everywhere.
 */
export function useStudioVideo(): { id: number | null; setId: (id: number) => void } {
  const { projectId, setProjectId } = useCurrentProject();
  const [params, setParams] = useSearchParams();
  const fromUrl = Number(params.get("video"));
  const id = Number.isFinite(fromUrl) && fromUrl > 0 ? fromUrl : projectId;
  useEffect(() => {
    if (id != null && id !== projectId) setProjectId(id);
  }, [id, projectId, setProjectId]);
  const setId = (next: number) => {
    setProjectId(next);
    setParams((p) => {
      const n = new URLSearchParams(p);
      n.set("video", String(next));
      return n;
    }, { replace: true });
  };
  return { id, setId };
}

export function VideoPicker({ id, onChange }: { id: number | null; onChange: (id: number) => void }) {
  const { data, isLoading } = useProjects();
  if (isLoading) return <Skeleton className="h-9 w-72" />;
  const known = data?.some((p) => p.id === id);
  return (
    <label className="flex min-w-0 items-center gap-2 text-sm">
      <span className="shrink-0 text-xs text-faint">Video</span>
      <Select
        aria-label="Video to work on"
        className="w-full min-w-0 sm:w-80"
        value={id != null && known ? String(id) : ""}
        onChange={(e) => onChange(Number(e.target.value))}
      >
        {!known && <option value="">Choose a video…</option>}
        {data?.map((p) => (
          <option key={p.id} value={p.id}>
            #{p.id} · {p.title}
          </option>
        ))}
      </Select>
    </label>
  );
}

/** Shown when no video is chosen yet. */
export function NoVideoChosen({ what }: { what: string }) {
  const { data } = useProjects();
  return (
    <Card>
      <EmptyState
        icon={<Film className="h-5 w-5" aria-hidden />}
        title="Choose a video to start"
        description={
          data && data.length === 0
            ? `You have no videos yet. Create one, approve its topic, then come back to ${what}.`
            : `Pick a video with the selector above to ${what}.`
        }
        action={
          data && data.length === 0 ? (
            <Link to="/research">
              <Button variant="primary">Find a topic</Button>
            </Link>
          ) : undefined
        }
      />
    </Card>
  );
}
