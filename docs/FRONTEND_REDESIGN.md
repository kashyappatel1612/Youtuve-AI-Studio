# YouTube AI Studio: frontend redesign (React)

## 1. What exists today

The studio has no React/Vite frontend and no HTTP API. The whole interface is **Streamlit**: Python
pages drawn by the server, which call the Python services directly.

- Entry point: `app.py` (sidebar radio over `SIDEBAR_KEYS` in `ui/layout.py`).
- 27 UI files, about 7,000 lines.

### Page inventory

| Streamlit page | File | New route | Phase |
|---|---|---|---|
| Home | `ui/pages/home.py` | merged into `/` Overview | F1 |
| Overview Dashboard | `ui/pages/overview.py` | `/` | F1 |
| Videos (8-step workspace) | `ui/pages/videos.py`, `ui/pages/workspace/*` | `/library` + per-video pages | F1 (list), F2–F5 (steps) |
| Topic Research | `ui/pages/topic_research.py` | `/research` | F2 |
| Approval Center | `ui/pages/approval_center.py` | `/approvals` | F2 |
| Script Studio | `ui/pages/script_studio.py` | `/script` | F3 |
| Voice Studio | `ui/pages/voiceover_studio.py` | `/voice` | F3 |
| Video Production | `ui/pages/video_production.py` | `/production` | F4 |
| Thumbnail Studio | `ui/pages/thumbnail_studio.py` | `/thumbnails` | F4 |
| SEO Studio | `ui/pages/seo_studio.py` | `/seo` | F5 |
| Quality Audit | `ui/pages/quality_audit.py` | `/quality` | F5 |
| Publishing Center | `ui/pages/youtube_publishing.py` | `/publishing` | F5 |
| Calendar | `ui/pages/content_calendar.py` | part of `/publishing` | F5 |
| Analytics | `ui/pages/analytics.py` | `/analytics` | F6 |
| Settings | `ui/pages/settings.py` | `/settings` | F6 |

### Design problems in the Streamlit UI

- **Layout:** every page is a long vertical stack of widgets, with no app shell, no top bar, no global search and no project switcher.
- **Navigation:** a 15-item radio list with no icons, no collapse and a poor mobile layout.
- **Theme:** dark only; Streamlit's look cannot be changed much (no real cards, dialogs, menus or toasts).
- **Responsiveness:** every click reloads the whole page, so it feels slow and loses scroll position.
- **Duplication:** the same jobs exist twice, in the old studio pages and in the newer 8-step workspace.

## 2. New architecture

```
frontend/  (React 19 + Vite + TypeScript + Tailwind v4)
   │  fetch /api/*  (same origin in production; Vite proxy in development)
api/       (FastAPI, 127.0.0.1 only)  ── thin routes, no business logic
   │  direct Python calls
core/ + services/  (unchanged: database, AI providers, Edge TTS, renderer, YouTube OAuth)
```

- **The API layer only translates.** Each route validates input and calls the existing service function that the Streamlit page calls today. Workflows, approval gates, the database schema and `.env` are untouched.
- **Both apps share one SQLite database and one set of services,** so they can run side by side. The classic Streamlit app keeps working until every page is replaced.
- **Security:**
  - the API binds to `127.0.0.1` only;
  - API keys and OAuth tokens never reach the browser (routes return status flags only);
  - write requests must carry the `X-Studio-Client` header and come from an allowed origin, which blocks other websites from making the browser send requests to the local API;
  - media files are served only from inside `content/`.
- **Running it:**
  - production: `python -m api` serves the built app and the API at http://127.0.0.1:8765;
  - development: `npm run dev` in `frontend/` (port 5173), with `/api` proxied to the API.

### Frontend structure

```
frontend/src/
  lib/api.ts          typed fetch client (adds the security header, readable errors)
  lib/theme.tsx       dark/light theme, saved in localStorage, respects the OS setting on first run
  components/ui/      design-system pieces: Button, Card, Badge, Skeleton, EmptyState, ErrorState,
                      Dialog, DropdownMenu, Tooltip, Stat, ProgressBar, PageHeader
  components/shell/   Sidebar (collapsible, tooltips when collapsed, mobile drawer), Topbar
                      (search, project selector, notifications, channel status, theme, profile)
  components/effects/ small animation pieces adapted from ReactBits patterns (count-up numbers,
                      animated aurora background), all switched off under prefers-reduced-motion
  pages/              one file per route
```

### Dependencies (chosen to avoid overlap)

| Need | Library |
|---|---|
| UI framework and build | react 19, react-dom, vite, typescript |
| Styling | tailwindcss v4 (`@tailwindcss/vite`), clsx, tailwind-merge |
| Routing | react-router |
| Server data, loading and error states | @tanstack/react-query |
| Accessible menus, dialogs and tooltips (the base of 21st.dev/shadcn components) | @radix-ui/react-dialog, -dropdown-menu, -tooltip, -popover |
| Animation (what ReactBits uses) | motion |
| Icons | lucide-react |
| Charts | recharts |
| Toasts | sonner |
| Font (bundled, no external CDN) | @fontsource-variable/inter |

New Python dependency: `fastapi`. `uvicorn` is already installed.

## 3. Phases

| Phase | Scope |
|---|---|
| F1 | API foundation, design system, app shell, Overview, Content Library, New video dialog, search, notifications, themes |
| F2 | Topic Research, Approval Center (Gate 1 Topic, Gate 2 Final Video) |
| F3 | Script Studio, Voice Studio |
| F4 | Video Production, Thumbnail Studio |
| F5 | SEO Studio, Quality Audit, Publishing Center |
| F6 | Analytics, Settings, mobile polish, make the new UI the default launcher |

Pages that aren't built yet show a short note with a link to the same page in the classic studio.
Nothing is a mock.

## 4. Status

- **F1: done.**
  - API foundation: `api/`, with routes for meta, status, notifications, projects, search, the Overview and channel stats refresh.
  - Design system, app shell (collapsible sidebar, mobile drawer, top bar, Ctrl+K search, project picker, notifications, YouTube status, theme, profile menu).
  - Overview dashboard and Content Library, both on real data.
  - New video dialog, dark/light themes and reduced-motion support.
- **F2: done.**
  - Approval Center (`/approvals`):
    - the two-gate flow, a queue with a full review panel (video, thumbnail, YouTube text, quality check, research sources, claims to check);
    - approve / request changes / reject, each confirmed first, with an optional publish time at Gate 2;
    - edit before approving, "Ready for Gate 2" and searchable history.
  - Topic Research (`/research`):
    - research form (format, category, language, number of ideas, real YouTube data, AI provider and model);
    - honest progress while researching;
    - idea cards with scores, duplicate warnings, real-or-estimate labels and a detail view with sources and competitors;
    - save / approve / dismiss, saved ideas (send to Gate 1 or reject = archive) and auto-discover.
  - API: `api/routes_approvals.py`, `api/routes_research.py`. Decisions go through the same service functions as the classic studio.
- **F3: done.**
  - Script Studio (`/script`): editor with format and language, live spoken-word count and length estimate (same rules as the voiceover), save, AI generate/regenerate (old script kept), copy and export, scene breakdown, scored hook suggestions, version history with view and restore (restore adds a version, nothing is overwritten), and a warning when the voiceover was made from a different script.
  - Voice Studio (`/voice`): voice cards with "Suits" for the script's language, speed, pronunciation fixes, generate/replace (confirmed), player with the real waveform (click or arrow keys to seek), playback speed, subtitle list that follows the audio and jumps on click, MP3/SRT download, and a quality check that measures the file.
  - API: `api/routes_studio.py`, using `services.script_agent`, `services.project_service` and `services.voiceover_service`. Edits are refused while automatic production or a render is working on the video.
- **F4: done.**
  - Video Production (`/production`): stage strip (script, voiceover, subtitles, pictures, video file) with links to fix each; Create video (style, picture source, licensed music, shape, refresh pictures) running in the background with a real frame-by-frame progress bar and time left; preview player; scene timeline that follows playback and jumps on click; scene cards; scene inspector with new picture (optional description) and use-my-own-file (licence required); production log; automatic-production jobs with failures and a retry; export-package MP4 attach.
  - Thumbnail Studio (`/thumbnails`): large preview with phone-size previews, quality check with the fix, option gallery, choose (confirmed), PNG download, make new options (size, colour theme, badge, own background, AI words, AI background), and an editor for the words, coloured word and colours.
  - API: `api/routes_production.py`. "Create video" runs in a thread of the API server using `run_auto_visuals_for_idea` + `assemble_auto_visuals_video` (same one-render-per-video lock). The PyAV renderer now writes `.render.progress.json` in the video's drafts folder while it works.
- **F5: done.**
  - SEO Studio (`/seo`): title with a live 0–100 score and reasons, description, hashtags (count and relevance), keywords, tags, chapters (with voiceover-timed suggestion for long videos), comment to pin; checks scored as you type without saving; other titles ranked by score; YouTube-style preview; Make with AI or the local rules; Save; Save and confirm; Send to Final Video Approval.
  - Quality Audit (`/quality`): every video's latest audit, score ring, blocking issues, scores by area, suggestions, all checks with how to fix and a link to the page that fixes each; warns when the video file is newer than the audit; Run / Audit again.
  - Publishing Center (`/publishing`): YouTube account (connect, allow captions and comments, disconnect, quota); approved-not-uploaded list; per-video checklist with fix links; upload now or schedule (visibility, category, thumbnail, captions, "I reviewed it" tick, explicit public confirmation, asking Gate 2 again for public); live upload progress; posting the pinned comment on an uploaded video; scheduled queue with cancel; upload history.
  - API: `api/routes_publish.py`. The upload uses `upload_approved_video`, which re-checks Gate 2, rights, SEO and privacy; the route also refuses without Gate 2 or the tick. Uploads and Google sign-in run in a thread of the API server.
- **F6: done.** Every sidebar page now runs in the new studio.
  - Analytics (`/analytics`): channel tiles (subscribers shown as "Hidden" when the channel hides them), how each video is doing (views per day chart with a table view), Shorts vs long-form, retention curve for one video with plain findings, "what to make next" only once there is enough real data (with a link that opens Topic Research with that seed), YouTube report rows with a date range and the due Shorts snapshots, videos by stage. Numbers YouTube didn't report are null and shown as "—", never 0.
  - Settings (`/settings`, tabs General · Music · Connections · System): AI writer with a connection test, defaults (niche, audience, language, optional Script Approval gate); music mode, volume, licensed track library (add with licence rules, remove with a warning); keys shown only as set / not set; integrations; system health; renderers (quick status that runs nothing, a "Check renderers" probe behind a confirm, a 3-second test); recent log warnings with secrets masked; read-only environment.
  - API: `api/routes_settings.py`.
- The classic Streamlit studio still works and uses the same database and settings. The "classic version for now" page (`ClassicPage.tsx`) is no longer linked from the sidebar; it stays for any future page that isn't ready.

## 5. How to run

One-time build:

```
cd frontend
npm install
npm run build
```

Start the studio:

```
.venv\Scripts\python.exe -m api
```

Then open http://127.0.0.1:8765.

For frontend development, with instant reload:
1. Run `python -m api --reload` in one terminal.
2. Run `npm run dev` in `frontend/` in another.
3. Open http://127.0.0.1:5173.

Automation (production jobs, scheduled uploads) still runs inside the classic app or the background worker
(`python -m worker.runner`). Keep one of them running until F6 moves that into the new launcher.
