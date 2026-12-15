import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";

export const useMeta = () => useQuery({ queryKey: ["meta"], queryFn: api.meta, staleTime: 5 * 60_000 });
export const useStatus = () => useQuery({ queryKey: ["status"], queryFn: api.status, refetchInterval: 30_000 });
export const useOverview = () => useQuery({ queryKey: ["overview"], queryFn: api.overview, refetchInterval: 30_000 });
export const useNotifications = (enabled = true) =>
  useQuery({ queryKey: ["notifications"], queryFn: api.notifications, enabled });
export const useProjects = (params: { q?: string; fmt?: string; include_archived?: boolean } = {}) =>
  useQuery({ queryKey: ["projects", params], queryFn: () => api.projects(params) });
export const useApprovals = () => useQuery({ queryKey: ["approvals"], queryFn: api.approvals, refetchInterval: 30_000 });
export const useResearchOptions = () => useQuery({ queryKey: ["research-options"], queryFn: api.researchOptions });
export const useResearchRuns = () => useQuery({ queryKey: ["research-runs"], queryFn: api.researchRuns });
export const useSavedTopics = () => useQuery({ queryKey: ["research-saved"], queryFn: api.savedTopics });
export const useScript = (id: number | null) =>
  useQuery({ queryKey: ["script", id], queryFn: () => api.script(id as number), enabled: id != null });
export const useProduction = (id: number | null) =>
  useQuery({
    queryKey: ["production", id],
    queryFn: () => api.production(id as number),
    enabled: id != null,
    // Poll while something is being made, otherwise refresh now and then.
    refetchInterval: (q) => {
      const d = q.state.data;
      return d && (d.busy || d.task?.phase === "visuals" || d.task?.phase === "rendering") ? 2000 : 30_000;
    },
  });
export const useThumbnails = (id: number | null) =>
  useQuery({ queryKey: ["thumbnails", id], queryFn: () => api.thumbnails(id as number), enabled: id != null });
export const useSeo = (id: number | null) => useQuery({ queryKey: ["seo", id], queryFn: () => api.seo(id as number), enabled: id != null });
export const useQualityList = () => useQuery({ queryKey: ["quality-list"], queryFn: api.qualityList });
export const useQuality = (id: number | null) =>
  useQuery({ queryKey: ["quality", id], queryFn: () => api.quality(id as number), enabled: id != null });
export const usePublishing = () =>
  useQuery({
    queryKey: ["publishing"],
    queryFn: api.publishing,
    refetchInterval: (q) => (q.state.data?.auth.connect_task?.phase === "waiting" ? 2000 : 30_000),
  });
export const usePublishDetail = (id: number | null) =>
  useQuery({
    queryKey: ["publish-detail", id],
    queryFn: () => api.publishDetail(id as number),
    enabled: id != null,
    refetchInterval: (q) => {
      const d = q.state.data;
      return d && (d.task?.phase === "uploading" || d.auth.connect_task?.phase === "waiting") ? 1500 : 30_000;
    },
  });
export const useAnalytics = () => useQuery({ queryKey: ["analytics"], queryFn: api.analytics });
export const useSettings = () => useQuery({ queryKey: ["settings"], queryFn: api.settings });
export const useMusicLibrary = () => useQuery({ queryKey: ["music-library"], queryFn: api.musicLibrary });
export const useMediaLibrary = (kind: "image" | "video") => useQuery({ queryKey: ["media-library", kind], queryFn: () => api.mediaLibrary(kind) });
export const useVoiceOptions = () => useQuery({ queryKey: ["voice-options"], queryFn: api.voiceOptions, staleTime: 10 * 60_000 });
export const useVoice = (id: number | null) =>
  useQuery({ queryKey: ["voice", id], queryFn: () => api.voice(id as number), enabled: id != null });
export const useWaveform = (id: number | null, key: string | null | undefined) =>
  useQuery({ queryKey: ["waveform", id, key], queryFn: () => api.waveform(id as number), enabled: id != null && !!key, staleTime: Infinity });

/** Refresh everything a decision or a new video can change. */
export function useRefreshStudio() {
  const qc = useQueryClient();
  return () =>
    Promise.all(
      ["approvals", "overview", "projects", "status", "notifications", "research-saved", "script", "voice", "production", "thumbnails", "seo", "quality", "quality-list", "publishing", "publish-detail"].map((k) =>
        qc.invalidateQueries({ queryKey: [k] }),
      ),
    );
}
