# YouTube AI Studio: Upgrade Audit and Phased Plan

Status date: 2026-12-11. Branch: `review-fixes` (nothing committed yet).
This plan upgrades the existing app in place. No new project, and nothing is removed without approval.

## 1. What the app is today (audited)

- Streamlit dashboard (`app.py`), SQLite via SQLAlchemy (`core/database.py`, 20 tables, schema
  migrations in `schema_migrations`), services in `services/`, background worker in `worker/runner.py`.
- 8-step Videos workspace (`ui/pages/workspace/step_*.py`) plus 10 older "studio" pages reachable
  through "Advanced tools" (`ui/pages/*_studio.py`, `approval_center.py`, `video_production.py`, ...).
- AI providers: Ollama (default), OpenAI, Gemini, with fallback (`services/ai_providers.py`).
- Voice: Edge TTS with SRT (`services/tts_providers.py`); ElevenLabs is a stub.
- Video: Auto Visuals (scene split + images) and renderer backends ffmpeg, imageio, WSL, PyAV and
  OpenCV, with an export package when all are blocked (`services/renderer_backends.py`).
- YouTube: OAuth with DPAPI-encrypted token, approval-gated resumable upload, thumbnails, scheduling,
  Analytics API v2 (`services/youtube_*.py`).
- Approval gates today: Topic Approval, Script Approval (already optional through the
  `hybrid_require_script_approval` preference, default ON), Publishing Approval.

## 2. Already fixed in this session (verified by tests: 110+ passing)

| Area | Fix |
|---|---|
| Scheduler | `AUTOMATION_ENABLED=true` never started APScheduler; jobs duplicated on every settings change; the worker logged an empty planner row every 10 s |
| Tests | Stale stage-1 test; config test failing only because the project is in OneDrive |
| Script | Retention-focused prompt (no slow intros, open loop to payoff, TTS-friendly sentences); Shorts length guard with one rewrite; word count = spoken words only |
| Voice | Warning when a Hindi voice reads Roman Hinglish; warning when a Short's voiceover runs over 60 s |
| SEO/hashtags | Saved hashtags were never sent to YouTube; now merged into the description at upload; 3-5 focused hashtags; spam tags dropped; more than 15 blocks the upload; audio language set on upload |
| Quality audit | Shorts over 180 s or not vertical are blocked |
| Thumbnails | New "Impact" layout (2-4 huge words, highlight word); never uses text cards as the background; optional AI background; Shorts thumbnails were 16:9 from the workspace |
| Titles | 0-100 title score with reasons; options ranked best-first |
| Workspace bugs | "Generate SEO" always crashed; "Create video" never rendered the MP4; thumbnail failures reported as success |
| Visuals | Text cards were cached forever; images now retried when a source exists; zero-quota keys fail fast with a clear reason; new free Cloudflare Workers AI image provider |

## 3. Rendering limitation (FFmpeg blocked by Device Guard)

Diagnosis: `ffmpeg.exe` is blocked by Windows Application Control (WinError 4551). The app does not
need it: the in-process **PyAV** backend (`av` package, already installed) rendered your recent
videos (`Auto Visuals (pyav)` in `generated_videos`). Legitimate options, in order:

1. **PyAV in-process** (current, works): keep it as the default when ffmpeg is blocked.
2. **WSL2 ffmpeg** (`RENDER_BACKEND=wsl`) if WSL is allowed on this PC.
3. **Export package**: render elsewhere (Colab, `render_colab.py`).
4. Ask IT to allowlist a signed FFmpeg build.

No bypassing of the policy (no renaming or relocating binaries).

## 4. Gaps against the requested spec

| # | Requirement | Status | Gap |
|---|---|---|---|
| 1 | Research engine | Partly | Sources: Wikipedia, HN, DDG, YouTube search. Missing: real demand/competition scoring from YouTube data, duplicate detection against past topics, separate Shorts/long-form scoring |
| 2 | Scripts in Hindi / English / Hinglish | Partly | Only Hinglish is supported; needs a language option end to end (script, voice choice, audio language) |
| 3 | Voice validation | Partly | Needs duration/silence checks and SRT sync validation; graceful retry |
| 4 | Video: animated captions | Missing | Subtitles are burned in as static lines; add word/phrase pop captions |
| 4 | Background music + licensing | Missing in practice | Supported in code, never used; needs a licensed local music library with licence records |
| 4 | Never mark incomplete video done | Check | Audit status transitions for the export-package path |
| 6 | Pinned comment, keywords, thumbnail recommendations | Missing | Add to the SEO package and DB |
| 7 | Quality score covering hook, repetition, subtitle accuracy, audio | Partly | Add these checks to `quality_audit_service` |
| 8 | Two gates (Topic, Final) with auto-run after topic approval | Partly | Make "script approval off" the default, rename gate 3 to "Final Video Approval" in the UI, and trigger production automatically on topic approval |
| 9 | Duplicate-upload prevention, history | Mostly | Verify the SHA-256 guard and retries; surface history in the Publishing Center |
| 10 | Analytics-driven topic recommendations | Partly | `build_performance_recommendations` exists; connect it to topic discovery |
| 11 | Dashboard pages | Exist but split | Requested pages exist as old studio pages plus new workspace steps; unify navigation and add a Quality Audit page and a logs/errors view |
| 12 | Security and reliability | Mostly | Leased job queue, retries and secret redaction exist; `database.py` is 2,100 lines; the DB lives in OneDrive (corruption risk) |

## 4b. Phase 1 status: done (2026-12-11, 120 tests passing)

- Script Approval is off by default (Topic + Final Video Approval only); the Settings toggle still turns it on.
- Approving a topic (Videos workspace or Approval Center) queues production at once; it runs in the worker or
  the in-app scheduler and stops at Final Video Approval. AUTOMATION_MODE=manual/paused queues nothing.
- "Publishing Approval" is shown as "Final Video Approval" (stored name unchanged, so old approvals stay valid).
- No finished MP4, no Final Video Approval: rendering turned off, an export package, or a broken file now
  blocks the stage move, the audit and the workspace "Approve and continue" button.
- An MP4 rendered elsewhere from the export package can be attached in Videos > Video (fully decoded first).
- Bug fixed: saving video notes reset vertical Shorts to "16:9" and cleared music/subtitle paths.
- Your data: #3, #4 and #6 sit at Final Preview with no finished MP4; #5 is a 318 s "Short".

## 4c. Phase 2 status: done (2026-12-11, 133 tests passing)

- Languages: Hinglish (Roman), Hindi (Devanagari) or English per video (Script step), channel default in
  Settings. Drives the script prompt, the suggested/automatic voice, and the YouTube audio language.
- Long-form scripts under 600 spoken words get one expansion retry (5-10 minute target); Shorts keep the
  170-word cap.
- Real topic scoring: when YouTube is connected (or YOUTUBE_API_KEY is set), research measures demand
  (median views/day), competition (1M+ subscriber channels, 1M+ view videos) and opportunity from live
  search results, filtered to Shorts or long-form length; ~102 quota units per topic, cached 6 h.
  Without access the score is labelled "AI estimate only".
- Duplicate topics: subject-word matching across all videos incl. archived; repeats are capped at 3/10
  originality, skipped by auto-discovery, and flagged in Topic Research, the Topic step and on creation.
  Limitation: does not match across languages ("seekho" vs "learn").
- Bugs fixed: workspace "Run research" always crashed; workspace "Generate script" showed an error after
  saving; Hindi videos defaulted to an English voice; a test read the real database.
- DB migration 006 adds video_ideas.content_language and market_signals_json (checked on a copy:
  11/11 rows kept, integrity ok). Applied automatically on next app/worker start.

## 4d. Phase 3 status: done (2026-12-12, 146 tests passing)

- Voiceover: Edge TTS word timings (`*.words.json`) give subtitles cut at sentence ends and pauses with
  punctuation restored; 3 attempts with back-off; every voiceover is decoded and checked (silence,
  clipping, long pauses, speaking speed, SRT vs audio length, Short over 60 s). A failed check stops the
  pipeline instead of passing a broken voiceover on.
- Animated captions (services/caption_service.py): 2-4 words at a time, bold white with outline, the
  spoken word in yellow, short slide-in; above the Shorts UI on 9:16, lower third on 16:9. Older
  voiceovers without word timings use timings spread across SRT cues. Hindi (Devanagari) captions are
  not burned in on this PC (Pillow has no text shaping, letters would be jumbled); the render message
  says so. Fix later by uploading the SRT as YouTube captions (Phase 5).
- Background music (services/music_library_service.py, Settings > Music library): add tracks with their
  licence; CC NC/ND refused, CC BY needs credit text, paid/royalty-free needs a source. Mixed in Python
  (works with PyAV): ducked under speech, faded, same length as the voice. Automatic choice per video or
  pick one in the Video step. Unlicensed music blocks the render and the quality audit; CC credits are
  added to the uploaded description. No music is downloaded automatically.
- Full HD by default: Shorts 1080x1920, long-form 1920x1080. Real PyAV test: 10 s of 1080x1920 rendered
  in 10.5 s (about real time) with audio, captions and music; decoded and validated.
- No database migration: music tracks are media_assets rows without a video; settings are preferences.

## 4e. Phase 4 status: done (2026-12-12, 157 tests passing)

- Quality audit rewritten (services/quality_audit_service.py + services/content_checks_service.py):
  weighted 0-100 score (capped at 59 while anything blocks), category scores (Approvals, Content,
  Video & Audio, Rights, Packaging) and a "How to fix" note on every failed/warned check, listed as
  recommendations in the Approval step and Approval Center. New checks: opening hook (greeting
  openers, no question/number/"you", too long), audio quality (re-decoded), subtitle accuracy vs the
  current script and reading speed, audio/video length inside the MP4, repeated pictures/lines,
  share of text slides, over-long still shots, thumbnail quality (2 MB limit, size/ratio, darkness,
  contrast, word count, unreadable Hindi letters), title strength, hashtag relevance, pinned comment.
- SEO: keywords, pinned-comment suggestion and thumbnail-text recommendation (AI and local), in the
  video's language. Off-topic hashtags are dropped at generation and flagged in the SEO step; links
  in AI pinned comments are replaced; #YouTubeIndia removed and #Hinglish only for Hinglish videos.
- Thumbnails: the SEO thumbnail text is used as the main hook; Hindi letters are never drawn when this
  PC can't shape them (English letters or the category instead, and a clear error if typed); files
  over YouTube's 2 MB limit are reduced; the Thumbnail step shows up to 6 options, a quality line for
  the selected one and an editor (text, coloured word, small text, colours, re-render).
- DB migration 007 adds video_ideas.seo_keywords, seo_pinned_comment, seo_thumbnail_text (checked on a
  copy: 11/11 rows kept, integrity ok). Audit categories/recommendations reuse existing
  quality_reports columns.
- Real data (copy, not saved): #3, #4, #6 still have no MP4 and #5 is a 318 s Short (blocked); the rest
  score 88-98 with warnings mostly for dark old-style thumbnails, text slides and missing pinned comments.

## 4f. Phase 5 status: done (2026-12-12, 168 tests passing)

- Quota: when YouTube reports the daily Data API quota used up, the studio remembers the reset time
  (midnight US Pacific) and stops calling the Data API until then, with a clear message on the Publish,
  YouTube Publishing and Analytics pages. Scheduled uploads wait instead of failing; temporary YouTube
  errors retry up to 3 times. The Analytics API (separate quota) is not blocked.
- Uploads: failed and quota-blocked attempts are written to the upload history with the error; the
  video id is saved the moment YouTube confirms the upload (before thumbnail/captions), so a crash
  can't cause a second upload; a new upload is refused when the channel already has a recent video
  with exactly the same title.
- Captions and comments (optional extra permission, "Allow captions & comments" in YouTube Publishing;
  the existing sign-in is unchanged until you click it): the voiceover SRT is uploaded as a caption track
  in the video's language (the way Hindi videos get readable subtitles), and the prepared pinned
  comment can be posted from the Publish step with one click. YouTube's API can't pin; you pin it in Studio.
- Analytics (services/channel_performance_service.py, Analytics page): real subscriber/view/video
  totals and lifetime stats of recent uploads (~3 quota units per refresh), per-video table (views/day,
  like rate, comments, % viewed when YouTube reports it), Shorts vs long-form compared separately,
  audience-retention curve with plain findings, and "what to make next" (stronger formats/categories,
  words in better-performing titles, "more like this" research from your best videos). Nothing is
  estimated: hidden/unreported values show as unknown, and comparisons wait until videos have real views.
- Fixed: the old Analytics totals added every saved report row together (double counting); the old
  recommendations assumed 50% "viewed" when YouTube hadn't reported it.
- Checked against the real channel (read-only, into a database copy): 7 uploads synced; all are 0-3 days
  old with 0-2 views, so the report correctly says it's too early to compare.
- No database migration: channel totals are stored as a preference; stats use the existing analytics table.

## 4g. Phase 6 status: done (2026-12-12, 174 tests passing)

- Sidebar: all sections one click away, grouped Studio / Create / Grow: Home, Overview Dashboard, Videos
  (workspace), Topic Research, Approval Center, Script Studio, Voice Studio, Video Production, Thumbnail
  Studio, SEO Studio, Quality Audit, Publishing Center, YouTube Analytics, Calendar, Settings. Pages opened
  from a workspace step show "Back to video workspace". No page was removed.
- Overview Dashboard (rewritten): videos, waiting-for-approval and needs-attention counts, a progress bar
  and last error per video, background jobs with errors, YouTube quota state, and the newest warnings and
  errors from logs/studio.log (secrets masked). All read from the studio's own records.
- Quality Audit page (new): latest audit score for every video, run the audit for any video, category
  scores, blocking issues, "How to improve" and every check with its fix.
- Security: the app now listens only on this PC (`.streamlit/config.toml` server.address = localhost;
  before, anyone on the same Wi-Fi could open it); uploaded file names are cleaned before they become
  file paths (no "../" escapes); Google OAuth access/refresh tokens are now masked in logs and on-screen
  error details, like API keys already were. Checked: no keys or tokens in the logs or the database,
  none shown in the UI, and .env / credentials / database are git-ignored.

## 5. Phased plan

**Phase 1: Workflow and bugs**
- Two-gate workflow: script approval off by default; Final Video Approval gate; production
  auto-queued on topic approval (worker or in-app scheduler).
- Verify every status transition, including that export-package-only results never count as "video ready".
- Move the DB/content out of OneDrive (config only; the user moves the files).

**Phase 2: Research and scripts**
- Language option: Hindi (Devanagari), English, Hinglish, flowing into voice and upload language.
- Topic scoring from real YouTube search data (result counts, recency, competitor views) and a
  duplicate check against past topics (normalized-title similarity).

**Phase 3: Voice, visuals, rendering**
- Voice checks: duration versus script, silence, SRT timing coverage.
- Animated captions (2-3 word pop captions) in the PyAV renderer.
- Background music from a local licensed library (`content/music/` plus licence records); auto-duck.

**Phase 4: Thumbnails, SEO, quality audit**
- SEO: keywords list, pinned comment suggestion, thumbnail text recommendation.
- Audit: hook strength, repeated scenes, subtitle/script match, audio level, overall score with actions.

**Phase 5: Publishing and analytics**
- Publishing Center: history, retries, quota status, duplicate guard surfaced.
- Analytics: per-format performance; topic recommendations from real channel data (no dummy data).

**Phase 6: Dashboard, security, tests**
- One navigation with the requested pages (reusing existing pages, not deleting them), a Quality
  Audit page, and a jobs/errors/logs view.
- Split `core/database.py`; add tests per phase; `.gitattributes`.

## 6. Database changes expected

- `video_ideas`: `content_language` (Hindi/English/Hinglish).
- `seo`: `seo_keywords`, `pinned_comment`, `thumbnail_recommendation`.
- New `music_tracks` table (path, title, licence, source URL, attribution).
- `quality_reports`: per-check scores and recommendations JSON.
- All added via the existing `schema_migrations` mechanism, with a DB backup before each migration.

## 7. Decisions needed from you

1. Old studio pages: keep them as the requested Studio pages (recommended) rather than deleting.
2. Background music source: a local folder of tracks you are licensed to use (e.g. YouTube Audio
   Library downloads), recorded with their licence.
3. Image source: Cloudflare (free, set up by you) and/or Gemini billing.
