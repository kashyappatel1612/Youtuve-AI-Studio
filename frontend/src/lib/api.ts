import type {
  Approvals,
  Decision,
  GateKey,
  Meta,
  Notification,
  Overview,
  Project,
  QualitySummary,
  ResearchOptions,
  ResearchRun,
  SavedTopic,
  Status,
  ScriptData,
  HookIdea,
  VoiceOptions,
  VoiceData,
  VoiceCheck,
  ProductionData,
  ThumbnailData,
  SeoData,
  SeoReview,
  SeoValues,
  AuditReport,
  QualityRow,
  PublishOverview,
  PublishDetail,
  UploadOptions,
  AnalyticsData,
  Retention,
  SettingsData,
} from "./types";

/** Error with the server's plain-language message (FastAPI's `detail`). */
export class ApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let res: Response;
  const isForm = init.body instanceof FormData; // the browser sets the multipart boundary itself
  try {
    res = await fetch(`/api${path}`, {
      ...init,
      headers: {
        ...(isForm ? {} : { "Content-Type": "application/json" }),
        // Required by the API for every write request (blocks other websites from calling it).
        "X-Studio-Client": "web",
        ...(init.headers || {}),
      },
    });
  } catch {
    throw new ApiError("Can't reach the studio server. Make sure it is running (python -m api).", 0);
  }
  if (!res.ok) {
    let detail = `Request failed (${res.status}).`;
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") detail = body.detail;
      else if (Array.isArray(body?.detail)) detail = body.detail.map((d: { msg?: string }) => d.msg).filter(Boolean).join("; ");
    } catch {
      /* keep the generic message */
    }
    throw new ApiError(detail, res.status);
  }
  return (await res.json()) as T;
}

export const api = {
  meta: () => request<Meta>("/meta"),
  status: () => request<Status>("/status"),
  overview: () => request<Overview>("/overview"),
  notifications: () => request<Notification[]>("/notifications?limit=30"),
  markAllRead: () => request<{ ok: boolean }>("/notifications/read-all", { method: "POST" }),
  projects: (params: { q?: string; fmt?: string; include_archived?: boolean } = {}) => {
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    if (params.fmt) qs.set("fmt", params.fmt);
    if (params.include_archived) qs.set("include_archived", "true");
    const s = qs.toString();
    return request<Project[]>(`/projects${s ? `?${s}` : ""}`);
  },
  createProject: (body: {
    title: string;
    category: string;
    format: string;
    language: string;
    audience: string;
    notes: string;
    submit_for_approval: boolean;
  }) => request<{ project: Project; message: string }>("/projects", { method: "POST", body: JSON.stringify(body) }),
  refreshChannelStats: () => request<{ ok: boolean; videos: number }>("/channel/refresh-stats", { method: "POST" }),

  // Approval Center
  approvals: () => request<Approvals>("/approvals"),
  decide: (id: number, body: { gate: GateKey; decision: Decision; notes: string; schedule?: { publish_at_utc: string; mode: string } | null }) =>
    request<{ ok: boolean; message: string; production_queued: boolean; project: Project }>(`/approvals/${id}/decision`, post(body)),
  submitGate: (id: number, gate: GateKey) => request<{ ok: boolean; message: string }>(`/approvals/${id}/submit`, post({ gate })),
  qualityAudit: (id: number) =>
    request<{ ok: boolean; message: string; quality: QualitySummary | null }>(`/approvals/${id}/quality-audit`, post({})),
  saveApprovalEdits: (
    id: number,
    body: { gate: GateKey; title: string; notes: string; seo_title: string; seo_description: string; seo_hashtags: string; privacy: string; made_for_kids: boolean },
  ) => request<{ ok: boolean; message: string }>(`/approvals/${id}/edits`, post(body)),

  // Topic Research
  researchOptions: () => request<ResearchOptions>("/research/options"),
  researchRuns: () => request<ResearchRun[]>("/research/runs"),
  runResearch: (body: {
    seed: string;
    category: string;
    audience: string;
    count: number;
    format: string;
    language: string;
    provider: string;
    model: string;
    use_youtube: boolean;
  }) => request<ResearchRun>("/research/run", post(body)),
  candidateAction: (run_id: string, index: number, action: "save" | "approve" | "dismiss" | "restore") =>
    request<{ ok: boolean; message: string; idea_id?: number; production_queued?: boolean; run: ResearchRun }>(
      "/research/candidate",
      post({ run_id, index, action }),
    ),
  discoverTopics: (body: { seed: string; category: string; format: string; count: number }) =>
    request<{ ok: boolean; message: string; ids: number[] }>("/research/discover", post(body)),
  savedTopics: () => request<SavedTopic[]>("/research/saved"),
  archiveSavedTopic: (id: number) => request<{ ok: boolean; message: string }>(`/research/saved/${id}/archive`, post({})),
  checkProvider: (provider: string, model: string) =>
    request<{ ok: boolean; message: string }>("/research/provider-check", post({ provider, model })),

  // Script Studio
  script: (id: number) => request<ScriptData>(`/script/${id}`),
  generateScript: (id: number, body: { format: string; language: string; tone: string; extra: string }) =>
    request<ScriptData & { message: string }>(`/script/${id}/generate`, post(body)),
  saveScript: (id: number, body: { content: string; title: string; format: string; language: string }) =>
    request<ScriptData & { message: string }>(`/script/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  restoreScript: (id: number, version_id: number) =>
    request<ScriptData & { message: string }>(`/script/${id}/restore`, post({ version_id })),
  scriptHooks: (id: number) => request<{ hooks: HookIdea[]; recommended: string; current: string }>(`/script/${id}/hooks`, post({})),

  // Voice Studio
  voiceOptions: () => request<VoiceOptions>("/voice/options"),
  voice: (id: number) => request<VoiceData>(`/voice/${id}`),
  waveform: (id: number) => request<{ peaks: number[]; duration: number }>(`/voice/${id}/waveform?bars=180`),
  checkVoice: (id: number) => request<VoiceCheck>(`/voice/${id}/check`, post({})),
  generateVoice: (id: number, body: { voice: string; rate: string; pronunciation: string }) =>
    request<VoiceData & { message: string }>(`/voice/${id}/generate`, post(body)),

  // Video Production
  production: (id: number) => request<ProductionData>(`/production/${id}`),
  createVideo: (id: number, body: { style: string; mode: string; music: string; aspect: string; force: boolean }) =>
    request<ProductionData>(`/production/${id}/create`, post(body)),
  redoScene: (id: number, scene: number, prompt: string) =>
    request<ProductionData & { message: string }>(`/production/${id}/scenes/${scene}/redo`, post({ prompt })),
  replaceScene: (id: number, scene: number, file: File, license_status: string, license_source: string) =>
    request<ProductionData & { message: string }>(`/production/${id}/scenes/${scene}/replace`, form({ file, license_status, license_source })),
  attachRender: (id: number, file: File) => request<ProductionData & { message: string }>(`/production/${id}/attach`, form({ file })),
  resumeProduction: (id: number) => request<ProductionData & { message: string }>(`/production/${id}/resume`, post({})),

  // Thumbnail Studio
  thumbnails: (id: number) => request<ThumbnailData>(`/thumbnails/${id}`),
  generateThumbnails: (
    id: number,
    body: { format: string; palette: string; brand_name: string; use_ai: boolean; ai_background: boolean; background?: File | null },
  ) => request<ThumbnailData & { message: string }>(`/thumbnails/${id}/generate`, form(body)),
  selectThumbnail: (id: number, thumbnail_id: number) =>
    request<ThumbnailData & { message: string }>(`/thumbnails/${id}/select`, post({ thumbnail_id })),
  editThumbnail: (id: number, body: { thumbnail_id: number; headline: string; highlight: string; subtext: string; palette: string }) =>
    request<ThumbnailData & { message: string }>(`/thumbnails/${id}/edit`, post(body)),
  // F5
  seo: (id: number) => request<SeoData>(`/seo/${id}`),
  seoCheck: (id: number, v: SeoValues) => request<SeoReview>(`/seo/${id}/check`, post(v)),
  seoSave: (id: number, v: SeoValues) => request<SeoData & { message: string }>(`/seo/${id}`, { method: "PUT", body: JSON.stringify(v) }),
  seoGenerate: (id: number, use_ai: boolean) => request<SeoData & { message: string }>(`/seo/${id}/generate`, post({ use_ai })),
  seoConfirm: (id: number, v: SeoValues) => request<SeoData & { message: string }>(`/seo/${id}/confirm`, post(v)),
  qualityList: () => request<{ videos: QualityRow[] }>(`/quality`),
  quality: (id: number) => request<{ project: Project; report: AuditReport | null }>(`/quality/${id}`),
  runQuality: (id: number) => request<{ message: string; project: Project; report: AuditReport | null }>(`/quality/${id}/run`, post({})),
  publishing: () => request<PublishOverview>(`/publishing`),
  publishDetail: (id: number) => request<PublishDetail>(`/publishing/${id}`),
  upload: (id: number, o: UploadOptions) => request<PublishDetail>(`/publishing/${id}/upload`, post(o)),
  schedulePublish: (id: number, o: UploadOptions & { publish_at_utc: string }) =>
    request<PublishDetail & { message: string }>(`/publishing/${id}/schedule`, post(o)),
  cancelSchedule: (queueId: number) => request<{ message: string }>(`/publishing/schedule/${queueId}/cancel`, post({})),
  requestPublic: (id: number) => request<{ message: string }>(`/publishing/${id}/request-public`, post({})),
  postComment: (id: number, text: string) => request<{ message: string }>(`/publishing/${id}/comment`, post({ text })),
  connectYouTube: (captions: boolean) => request<{ message: string }>(`/publishing/connect`, post({ captions })),
  disconnectYouTube: () => request<{ message: string }>(`/publishing/disconnect`, post({})),
  // F6
  analytics: () => request<AnalyticsData>(`/analytics`),
  refreshAnalytics: () => request<AnalyticsData & { message: string }>(`/analytics/refresh`, post({})),
  retention: (videoId: string, ageDays: number | null) =>
    request<Retention>(`/analytics/retention/${encodeURIComponent(videoId)}${ageDays ? `?age_days=${ageDays}` : ""}`),
  analyticsReports: (body: { kind: "channel" | "video"; start: string; end: string }) =>
    request<AnalyticsData & { message: string }>(`/analytics/reports`, post(body)),
  analyticsMonitor: () => request<AnalyticsData & { ok: boolean; message: string }>(`/analytics/monitor`, post({})),
  settings: () => request<SettingsData>(`/settings`),
  savePreferences: (body: SettingsData["preferences"]) =>
    request<SettingsData & { message: string }>(`/settings/preferences`, { method: "PUT", body: JSON.stringify(body) }),
  saveMusic: (body: { mode: "auto" | "off"; volume: number }) =>
    request<SettingsData & { message: string }>(`/settings/music`, { method: "PUT", body: JSON.stringify(body) }),
  addTrack: (body: { file: File; title: string; license_status: string; license_source: string; attribution_text: string; cc_variant: string; mood: string }) =>
    request<SettingsData & { message: string }>(`/settings/music/tracks`, form(body)),
  removeTrack: (id: number) => request<SettingsData & { message: string }>(`/settings/music/tracks/${id}`, { method: "DELETE" }),
  probeRenderers: () => request<SettingsData & { ok: boolean; message: string }>(`/settings/renderers/probe`, post({})),
  testRender: () => request<SettingsData & { message: string }>(`/settings/renderers/test`, post({})),
};

function form(fields: Record<string, string | boolean | File | null | undefined>): RequestInit {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) {
    if (v == null) continue;
    fd.append(k, v instanceof File ? v : String(v));
  }
  return { method: "POST", body: fd };
}

function post(body: unknown): RequestInit {
  return { method: "POST", body: JSON.stringify(body) };
}
