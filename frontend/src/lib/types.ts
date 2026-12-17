export type Project = {
  id: number;
  title: string;
  category: string;
  format: "short" | "long";
  language: string;
  stage: string;
  status: string;
  progress: number;
  published: boolean;
  archived: boolean;
  last_error: string;
  has_video: boolean;
  video_url: string | null;
  thumbnail_url: string | null;
  seo_title: string;
  duration_sec: number | null;
  scheduled_date: string | null;
  created_at: string | null;
  updated_at: string | null;
};

export type Meta = {
  categories: string[];
  formats: { key: string; label: string; hint: string }[];
  languages: { key: string; label: string }[];
  default_language: string;
  default_audience: string;
  stages: string[];
  classic_studio_url: string;
};

export type JobCounts = { queued: number; running: number; completed: number; dead_letter: number; cancelled: number };

export type Status = {
  youtube: { connected: boolean; client_secrets_found: boolean; channel_title: string; quota_blocked_until: string | null };
  unread_notifications: number;
  jobs: JobCounts;
};

export type Notification = {
  id: number;
  title: string;
  message: string;
  level: string;
  is_read: boolean;
  idea_id: number | null;
  created_at: string | null;
};

export type Overview = {
  counts: {
    total: number;
    published: number;
    in_production: number;
    pending_approvals: number;
    needs_attention: number;
    shorts: number;
    long: number;
  };
  channel: { title: string; subscribers: number | null; total_views: number | null; video_count: number | null; fetched_at: string | null } | null;
  pending_approvals: { id: number; idea_id: number; title: string; gate: string; requested_at: string | null }[];
  in_production: Project[];
  needs_attention: Project[];
  latest: Project[];
  stage_distribution: { stage: string; count: number }[];
  activity_by_day: { date: string; count: number }[];
  recent_activity: { id: number; idea_id: number | null; title: string; stage: string; action: string; details: string; created_at: string | null }[];
  upcoming: { id: number; idea_id: number; title: string; privacy: string; publish_at: string | null; status: string }[];
  insights: { has_enough_data: boolean; summary: string; recommendations: string[] };
  jobs: JobCounts;
  problems: Record<string, string>[];
  generated_at: string;
};

// ---- Approval Center ----
export type GateKey = "topic" | "script" | "final";

export type QualitySummary = {
  score: number | null;
  status: string;
  blocking: string[];
  recommendations: string[];
  checked_at: string | null;
};

export type ReviewItem = {
  gate: GateKey;
  gate_label: string;
  gate_number: number | null;
  request_id: number | null;
  requested_at: string | null;
  project: Project;
  details: {
    notes: string;
    target_audience: string;
    composite_score: number | null;
    scoring_rationale: string;
    claim_warnings: string;
    competing_videos_summary: string;
    references: { source: string; title: string; url: string }[];
    seo_title: string;
    seo_description: string;
    seo_hashtags: string;
    privacy: "private" | "unlisted" | "public";
    made_for_kids: boolean;
    scheduled_utc: string | null;
    script_excerpt: string;
    audio_url: string | null;
  };
  quality: QualitySummary | null;
};

export type HistoryItem = {
  id: number;
  idea_id: number;
  title: string;
  gate: GateKey;
  gate_label: string;
  decision: string;
  notes: string;
  at: string | null;
};

export type Approvals = {
  pending: ReviewItem[];
  ready_for_final: Project[];
  needs_topic: (Project & { topic_decision: string })[];
  history: HistoryItem[];
  script_gate_required: boolean;
};

export type Decision = "Approved" | "Changes Requested" | "Rejected";

// ---- Topic Research ----
export type ResearchOptions = {
  providers: { key: string; default_model: string }[];
  default_provider: string;
  youtube: { available: boolean; reason: string; quota_units_per_topic: number };
  default_seed: string;
  running: string | null;
};

export type Candidate = {
  index: number;
  title: string;
  category: string;
  target_audience: string;
  target_format: string;
  format: "short" | "long";
  angle_notes: string;
  competing_videos_summary: string;
  search_interest_summary: string;
  claim_warnings: string[];
  scores: { relevance: number; audience_interest: number; originality: number; composite: number };
  score_basis: string;
  scoring_rationale: string;
  market: {
    demand: number | null;
    competition: number | null;
    opportunity: number | null;
    sample_size: number;
    top_videos: { title: string; channel: string; views: number | null; published_at: string; url: string }[];
  } | null;
  references: { source: string; title: string; url: string; reliability: string }[];
  duplicate: { warning: string; is_duplicate: boolean } | null;
  status: "new" | "saved" | "dismissed";
  saved_idea_id: number | null;
};

export type ResearchRun = {
  run_id: string;
  query: string;
  category: string;
  provider: string;
  model: string;
  language: string;
  created_at: string | null;
  source_count: number;
  warnings: string[];
  candidates: Candidate[];
};

export type SavedTopic = Project & {
  composite_score: number | null;
  notes: string;
  claim_warnings: string;
  references: { source: string; title: string; url: string }[];
};

// Script Studio
export type ScriptScene = { number: number | string; time_range: string; narration: string; visuals: string; editing: string; words: number };
export type ScriptVersion = {
  id: number;
  version: number;
  title: string;
  status: string;
  word_count: number;
  format: string;
  provider: string;
  model: string;
  active: boolean;
  content: string;
  updated_at: string | null;
};
export type ScriptData = {
  project: Project;
  topic_approved: boolean;
  busy: string;
  script: {
    exists: boolean;
    content: string;
    title: string;
    format: string;
    language: string;
    version: number;
    status: string;
    provider: string;
    model: string;
    hook: string;
    conclusion: string;
    cta: string;
    duration_target: string;
    spoken_words: number;
    estimated_seconds: number;
    scenes: ScriptScene[];
  };
  voiceover_seconds: number | null;
  voiceover_outdated: { voiceover_words: number; script_words: number } | null;
  versions: ScriptVersion[];
  languages: { key: string; label: string }[];
  formats: string[];
};
export type HookIdea = { text: string; why: string; clarity: number; curiosity: number; relevance: number; overall: number };

// Voice Studio
export type VoiceProfile = { id: string; name: string; language: string; gender: string; notes: string };
export type VoiceOptions = { voices: VoiceProfile[]; rates: string[]; default_rate: string; provider: string };
export type SubtitleCue = { start: number; end: number; text: string };
export type VoiceData = {
  project: Project;
  busy: string;
  has_script: boolean;
  spoken_words: number;
  language: string;
  language_label: string;
  suggested_voices: string[];
  voice: string;
  rate: string;
  mismatch_warning: string;
  outdated: { voiceover_words: number; script_words: number } | null;
  audio: {
    url: string | null;
    download_name: string;
    duration: number | null;
    voice: string;
    rate: string;
    status: string;
    provider: string;
    updated_at: string | null;
  } | null;
  subtitles: { url: string | null; download_name: string; cues: SubtitleCue[]; word_timings: number } | null;
};
export type VoiceCheck = { passed: boolean; errors: string[]; warnings: string[]; metrics: Record<string, number | string | boolean | null> };

// Video Production
export type StageState = "done" | "warn" | "todo";
export type ProductionStage = { key: string; label: string; state: StageState; detail: string; link: string | null };
export type ProductionScene = {
  number: number;
  start: number;
  end: number;
  duration: number;
  narration: string;
  prompt: string;
  hint: string;
  provider: string;
  asset_type: string;
  asset_url: string | null;
  missing: boolean;
  text_card: boolean;
  license: string;
  license_source: string;
  safety_flagged: boolean;
  keywords: string[];
  mood: string;
  library_asset_id: number | null;
  from_library: boolean;
  match_reasons: string[];
  motion: string;
  transition: string;
  clip_fallback: boolean;
};
export type ProductionTracks = {
  duration_sec: number;
  voice_sec: number;
  voice: number[];
  music: number[] | null;
  music_title: string;
  captions: { start: number; end: number; text: string }[];
  scenes: { number: number; start: number; end: number }[];
};
export type SceneLibraryCandidate = MediaAsset & {
  score: number;
  matched: string[];
  strong_match: boolean;
  reasons: string[];
  used_in_scene: number | null;
  current: boolean;
};
export type SceneLibraryData = { keywords: string[]; category: string; candidates: SceneLibraryCandidate[] };
export type MusicPick = {
  category: string;
  moods: string[];
  track: { title: string; creator: string; mood: string; category: string; url: string | null } | null;
  reasons: string[];
};
export type AudioReport = {
  duration_sec: number;
  tail_sec: number;
  loudness_before_lufs: number | null;
  loudness_lufs: number | null;
  target_lufs: number;
  true_peak_dbtp: number | null;
  ceiling_dbtp: number;
  gain_db: number;
  limited_samples: number;
  music: string;
  gain_capped: boolean;
};
export type RenderReport = {
  resolution: string;
  resolution_reason: string;
  motion: string;
  transition: string;
  low_res_scenes: { scene: number; size: string; upscale: number }[];
  audio: Partial<AudioReport>;
  backend: string;
  qa?: RenderChecks;
};
export type RenderCheck = { key: string; label: string; status: "PASS" | "WARN" | "FAIL"; details: string; fix: string };
export type RenderChecks = { passed: boolean; fails: number; warns: number; checks: RenderCheck[] };
export type MixPreviewResult = { url: string; track: string; summary: string; report: AudioReport };
export type ProductionTask = {
  phase: "visuals" | "rendering" | "done" | "failed";
  ok: boolean | null;
  message: string;
  visuals_message?: string;
  started: number;
  finished: number | null;
  elapsed?: number;
};
export type PipelineJobRow = {
  id: number;
  type: string;
  status: string;
  attempts: number;
  max_attempts: number;
  error: string;
  created_at: string | null;
  finished_at: string | null;
};
export type LogRow = { id: number; at: string | null; stage: string; action: string; details: string };
export type ProductionData = {
  project: Project;
  busy: string;
  task: ProductionTask | null;
  render_progress: { done: number; total: number; updated: number; started: number } | null;
  stages: ProductionStage[];
  can_create: boolean;
  voiceover_outdated: { voiceover_words: number; script_words: number } | null;
  video: { url: string | null; aspect: string; duration: number | null; path_name: string };
  export_package: { exists: boolean; folder: string };
  scenes: ProductionScene[];
  scene_meta: { visual_mode: string; visual_style: string; usage: Record<string, unknown> };
  settings: {
    style: string;
    mode: string;
    music: string;
    aspect: string;
    motion: string;
    transition: string;
    voice_volume: number;
    music_volume: number;
  };
  render_report: RenderReport | null;
  options: {
    styles: string[];
    modes: { key: string; label: string }[];
    music: { key: string; label: string; url?: string | null }[];
    music_tracks: number;
    motions: { key: string; label: string }[];
    transitions: { key: string; label: string }[];
    licenses: string[];
  };
  music_pick: MusicPick;
  jobs: PipelineJobRow[];
  logs: LogRow[];
};

// Thumbnail Studio
export type ThumbnailItem = {
  id: number;
  label: string;
  format: string;
  headline: string;
  subtext: string;
  highlight: string;
  palette: string;
  notes: string;
  width: number | null;
  height: number | null;
  selected: boolean;
  url: string | null;
  download_name: string;
  quality: { status: "PASS" | "WARN" | "FAIL"; details: string; fix: string };
  created_at: string | null;
};
export type ThumbnailData = {
  project: Project;
  thumbnails: ThumbnailItem[];
  default_format: string;
  brand_name: string;
  default_palette: string;
  palettes: { name: string; bg: string; bg2: string; accent: string; text: string }[];
  ai_image_ready: boolean;
  seo_thumbnail_text: string;
};

// ---------------------------------------------------------------- F5: SEO, Quality Audit, Publishing

export type SeoValues = {
  seo_title: string;
  seo_description: string;
  seo_tags: string;
  seo_hashtags: string;
  seo_chapters: string;
  seo_keywords: string;
  seo_pinned_comment: string;
};
export type CheckStatus = "PASS" | "WARN" | "FAIL" | string;
export type SeoReview = {
  keyword: string;
  title_score: { score: number; reasons: string[] };
  alternatives: { title: string; score: number; reasons: string[] }[];
  checks: { check: string; status: CheckStatus; details: string }[];
  errors: string[];
  warnings: string[];
  passed: boolean;
  hashtags: { count: number; status: CheckStatus; details: string; fix: string };
  lengths: { title: number; description: number; tags: number };
};
export type SeoData = {
  project: Project;
  values: SeoValues;
  saved: SeoValues;
  review: SeoReview;
  metadata_confirmed: boolean;
  has_script: boolean;
  thumbnail_text: string;
  thumbnail_url: string | null;
  brand_name: string;
  suggested_chapters: string;
  stage: string;
  ai_provider: string;
};

export type AuditReport = {
  score: number;
  status: "passed" | "warnings" | "failed" | string;
  checked_at: string | null;
  maybe_outdated: boolean;
  categories: { name: string; score: number }[];
  blocking: string[];
  recommendations: string[];
  checks: { check: string; status: CheckStatus; details: string; fix: string; category: string }[];
};
export type QualityRow = { project: Project; score: number | null; status: string | null; blocking: number; checked_at: string | null };

export type PublishAuth = {
  connected: boolean;
  client_secrets_found: boolean;
  captions_allowed: boolean;
  quota_blocked_until: string | null;
  connect_task: { phase: "waiting" | "done" | "failed"; message: string; started: number; finished: number | null } | null;
};
export type PublishHistoryRow = {
  id: number;
  idea_id: number;
  title: string;
  video_id: string;
  url: string | null;
  privacy: string;
  scheduled: string;
  thumbnail_uploaded: boolean;
  status: string;
  error: string;
  at: string | null;
};
export type PublishQueueRow = {
  id: number;
  idea_id: number;
  title: string;
  privacy: string;
  at: string | null;
  mode: string;
  status: string;
  retries: number;
  error: string;
};
export type UploadTask = {
  phase: "uploading" | "done" | "failed";
  progress: number;
  message: string;
  started: number;
  finished: number | null;
  elapsed?: number;
  result: { video_id: string; url: string; thumbnail_error: string } | null;
};
export type PublishOverview = { auth: PublishAuth; ready: Project[]; queue: PublishQueueRow[]; history: PublishHistoryRow[] };
export type PublishDetail = {
  project: Project;
  auth: PublishAuth;
  checklist: { key: string; label: string; ok: boolean; detail?: string; link: string | null }[];
  can_publish: boolean;
  approved_at: string | null;
  approved_privacy: string;
  privacy: string;
  made_for_kids: boolean;
  title: string;
  description: string;
  hashtags: string;
  thumbnail_url: string | null;
  categories: { id: string; label: string }[];
  default_category: string;
  uploaded: { video_id: string; url: string; privacy: string; status: string; scheduled: string } | null;
  pinned_comment: string;
  last_failure: PublishHistoryRow | null;
  task: UploadTask | null;
  queue: PublishQueueRow[];
  history: PublishHistoryRow[];
};
export type UploadOptions = {
  privacy: "private" | "unlisted" | "public";
  category: string;
  upload_thumbnail: boolean;
  upload_captions: boolean;
  reviewed: boolean;
  confirm_public: boolean;
};

// ---------------------------------------------------------------- F6: Analytics, Settings

export type PerfVideo = {
  video_id: string;
  title: string;
  idea_id: number | null;
  category: string;
  format: "Shorts" | "Long-form";
  views: number;
  likes: number | null;
  comments: number | null;
  age_days: number | null;
  views_per_day: number | null;
  like_rate_pct: number | null;
  avg_percentage_viewed: number | null;
  hook: string;
};
export type FormatSummary = {
  videos: number;
  median_views: number;
  median_views_per_day: number | null;
  avg_percent_viewed: number | null;
  median_like_rate_pct: number | null;
};
export type AnalyticsData = {
  connected: boolean;
  quota_blocked_until: string | null;
  analytics_api_blocked: { until: string; error: string } | null;
  channel: { title: string; subscribers: number | null; total_views: number | null; video_count: number | null; fetched_at: string | null } | null;
  summary: string;
  has_enough_data: boolean;
  videos: PerfVideo[];
  formats: Record<string, FormatSummary>;
  categories: Record<string, FormatSummary>;
  recommendations: string[];
  winning_words: string[];
  next_topics: { seed: string; why: string; format: string; category: string }[];
  pipeline: { stage: string; count: number }[];
  records: {
    date: string | null;
    source: string;
    window: string;
    video_id: string;
    title: string;
    views: number | null;
    avg_percentage_viewed: number | null;
    likes: number | null;
    comments: number | null;
    subscribers_gained: number | null;
    note: string;
  }[];
};
export type Retention = {
  video_id: string;
  curve: { position_pct: number; still_watching_pct: number; vs_similar_videos: number | null }[];
  summary: string[];
};

export type MusicTrack = {
  id: number;
  title: string;
  license: string;
  cc_variant: string;
  source: string;
  credit: string;
  mood: string;
  duration: number | null;
  problems: string[];
};
export type SettingsData = {
  preferences: { ai_provider: string; niche: string; audience: string; language: string; script_gate: boolean };
  providers: { key: string; model: string }[];
  languages: { key: string; label: string }[];
  music: { mode: "auto" | "off"; volume: number; tracks: MusicTrack[]; licenses: string[]; cc_variants: string[] };
  keys: { name: string; set: boolean; env: string; use: string }[];
  integrations: { name: string; available: boolean; status: string; details: string }[];
  health: { area: string; status: "ok" | "info" | "warning" | "error" | string; detail: string; fix: string }[];
  environment: { name: string; value: string }[];
  renderer: {
    selected: string | null;
    selected_name: string;
    reason: string;
    ffmpeg_enabled: boolean;
    backends: { name: string; available: boolean; status: string; reason: string; policy_blocked: boolean }[];
  } | null;
  storage: { db_size: string; logs_size: string };
  log_problems: { time: string; level: string; where: string; message: string }[];
};

export type MusicCategory = { key: string; label: string; count: number };

export type LibraryTrack = {
  id: number;
  url: string | null;
  title: string;
  creator: string;
  category: string;
  category_label: string;
  mood: string;
  cc_variant: string;
  license_status: string;
  license_source: string;
  license_url: string;
  source_url: string;
  attribution_text: string;
  provider: string;
  external_id: string;
  duration_seconds: number | null;
  file_size: number | null;
  favourite: boolean;
  has_license_proof: boolean;
  downloaded_at: string | null;
  usage_count: number;
  last_used_at: string | null;
  tags: string[];
  problems: string[];
};

export type MusicLibrary = {
  categories: MusicCategory[];
  tracks: LibraryTrack[];
  usable: number;
  target: number;
  licenses: string[];
  cc_variants: string[];
};

export type MusicCandidate = {
  id: string;
  title: string;
  creator: string;
  creator_url: string;
  duration_seconds: number | null;
  license: string;
  license_url: string;
  source: string;
  landing_url: string;
  preview_url: string;
  genres: string[];
  tags: string[];
  attribution: string;
  needs_credit: boolean;
  in_library_id: number | null;
};

export type MusicSearch = {
  category: string;
  terms: string[];
  page: number;
  has_more: boolean;
  result_count: number;
  results: MusicCandidate[];
};

export type MusicLicence = {
  track: LibraryTrack;
  proof: Record<string, unknown> | null;
  usage: { idea_id: number | null; used_at: string | null; role: string; title: string }[];
};

export type MediaKind = "image" | "video";

export type MediaAsset = {
  id: number;
  kind: MediaKind;
  url: string | null;
  thumb_url: string | null;
  title: string;
  creator: string;
  category: string;
  category_label: string;
  width: number | null;
  height: number | null;
  orientation: "landscape" | "portrait" | "square" | "unknown";
  low_res: boolean;
  duration_seconds: number | null;
  file_size: number | null;
  provider: string;
  external_id: string;
  source_url: string;
  license_status: string;
  cc_variant: string;
  license_url: string;
  license_source: string;
  attribution_text: string;
  has_license_proof: boolean;
  favourite: boolean;
  duplicate_of: number | null;
  downloaded_at: string | null;
  usage_count: number;
  last_used_at: string | null;
  tags: string[];
  problems: string[];
};

export type MediaProvider = { key: string; label: string; ready: boolean; env: string; licence: string };

export type MediaLibraryData = {
  kind: MediaKind;
  categories: MusicCategory[];
  assets: MediaAsset[];
  providers: MediaProvider[];
  licenses: string[];
  cc_variants: string[];
};

export type MediaCandidate = {
  id: string;
  provider: string;
  kind: MediaKind;
  title: string;
  creator: string;
  width: number | null;
  height: number | null;
  duration_seconds: number | null;
  thumb_url: string;
  preview_url: string;
  license: string;
  license_url: string;
  landing_url: string;
  source: string;
  needs_credit: boolean;
  tags: string[];
  in_library_id: number | null;
};

export type MediaSearch = {
  provider: string;
  kind: MediaKind;
  category: string;
  terms: string[];
  page: number;
  has_more: boolean;
  results: MediaCandidate[];
};

export type MediaDetail = {
  asset: MediaAsset;
  proof: Record<string, unknown> | null;
  usage: { idea_id: number | null; scene_number: number | null; used_at: string | null; title: string }[];
};

export type VideoDeletePreview = {
  id: number;
  title: string;
  rows: Record<string, number>;
  row_total: number;
  files: number;
  bytes: number;
  youtube_ids: string[];
  busy: string;
};
export type VideoDeleteResult = {
  id: number;
  title: string;
  rows: number;
  files: number;
  bytes: number;
  left_behind: string[];
  youtube_ids: string[];
};

// Autopilot: topic in, finished video out, then one Publish click.
export type AutopilotStep = { key: string; label: string; state: "done" | "active" | "failed" | "waiting" };
export type AutopilotRun = Project & {
  phase: "running" | "failed" | "stopped" | "ready" | "published";
  message: string;
  steps: AutopilotStep[];
  visual_mode: string;
  voice_rate: string;
  started_at: string | null;
  seo_description: string;
  seo_hashtags: string;
  publishing: {
    connected: boolean;
    uploaded: PublishDetail["uploaded"];
    task: UploadTask | null;
    last_failure: PublishHistoryRow | null;
    blockers: string[];
  } | null;
};
export type AutopilotData = {
  runs: AutopilotRun[];
  visual_modes: { key: string; label: string }[];
  default_visual_mode: string;
  voice_rates: string[];
  default_voice_rate: string;
  rendering_on: boolean;
};
