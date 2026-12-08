# YouTube AI Studio

A lightweight, modular Python + Streamlit dashboard for AI-assisted YouTube topic research, Hinglish script generation, Edge TTS voiceovers, and faceless video production on low-resource Windows hardware (4 GB RAM, integrated graphics, 256 GB SSD).

## Key Features

- **Configurable AI Provider Architecture (`services/ai_providers.py`)**:
  - Defaults to local **Ollama** (`AI_PROVIDER=ollama`, `OLLAMA_BASE_URL=http://localhost:11434`, `OLLAMA_MODEL=llama3.2:3b`), with configurable **OpenAI** or **Gemini** support.
- **AI Research Agent (`services/research_agent.py` + `services/web_research_service.py`)**:
  - Focuses on **AI**, **Technology**, **Interesting Facts**, **Business**, and **Digital Skills**.
  - Gathers real references (Wikipedia, Hacker News, DuckDuckGo Instant Answer, optional YouTube Data API when `YOUTUBE_API_KEY` is set) without fabricating statistics.
  - Flags potentially misleading/unsupported claims and scores topics on relevance, audience interest, and originality.
- **AI Hinglish Script Agent (`services/script_agent.py`)**:
  - Generates original Hindi + English (**Hinglish**) scripts for **Shorts (30–60s)** and **Long-form (5–10m)** with hooks, scene-by-scene narration, visuals, editing instructions, conclusion, and natural CTA.
- **Configurable Voiceover Pipeline (`services/tts_providers.py` + `services/voiceover_service.py`)**:
  - Configurable `TTSProvider` interface starting with **Edge TTS** (`edge-tts`) for prototype testing.
  - Supports Hindi and English voices, speech speed (`-50%` to `+50%`), pitch, and custom pronunciation rules.
  - Generates **MP3 audio** (`content/audio/`) and **SRT subtitles** (`content/subtitles/`).
- **Faceless Video Production Pipeline (`services/video_production_service.py` + `services/asset_service.py`)**:
  - Uses **FFmpeg** filtergraphs (with optional **MoviePy** composition support when installed and FFmpeg is approved).
  - Supports **9:16 vertical Shorts** (`1080x1920`, `720x1280`) and **16:9 horizontal** (`1920x1080`, `1280x720`).
  - Synchronizes narration with visual scenes, burns SRT subtitles, applies scene transitions, and mixes ducked background music.
  - Enforces original, licensed, or authorized visual/audio assets (`MediaAsset`), validates resolution/audio/SRT/duration, requires **Production Preview** approval before marking ready, saves final drafts to `content/drafts/`, and **never publishes automatically**.
- **Professional Thumbnail & SEO System (`services/thumbnail_service.py` + `services/seo_service.py`)**:
  - Generates original thumbnail concepts (AI or local) and composes **1280x720** Long-form thumbnails & **1080x1920** Shorts vertical covers via **Pillow** with consistent channel branding, readable typography, and multiple saved variations (`content/thumbnails/`).
  - Supports manual variation selection, text/palette/layout editing, and PNG re-rendering.
  - Generates multiple non-clickbait title suggestions, descriptions, tags, hashtags, and `00:00`-anchored chapter timestamps for long videos, with anti-clickbait checks and **Metadata Preview** confirmation before Final Approval.
- **YouTube Data API v3 & Analytics API v2 (`services/youtube_auth.py`, `services/youtube_client.py`, `services/youtube_data_service.py`, `services/youtube_analytics_service.py`)**:
  - **OAuth 2.0 Desktop App** PKCE flow reading client secrets from `credentials/` and encrypting tokens at rest with **Windows DPAPI** (`credentials/youtube_token.dpapi`).
  - Read-only authenticated channel info and existing video listing.
  - **Approval-gated resumable uploads** (strictly requires a `Final Approval` `Approved` record in SQLite), defaulting to `private` (test first via `private` or `unlisted`), setting title, description, tags, category, custom thumbnail (`thumbnails.set`), and optional UTC scheduling (`publishAt`).
  - Authorized **YouTube Analytics API v2** channel and per-video reports stored in SQLite.
  - Quota error handling, transient retry backoff, and secret-redacted structured logging.
- **Complete 13-Stage Workflow & APScheduler Automation (`services/orchestrator_service.py`, `services/scheduler_service.py`)**:
  - Pipeline: `Research → Topic Approval → Script → Script Approval → Voiceover → Visuals → Video Rendering → Thumbnail → SEO → Final Preview → Publishing Approval → YouTube Upload → Analytics`.
  - Weekly content planning (`WeeklyContentPlan`), background jobs via **APScheduler**, in-app ready notifications (`Notification`), retry tracking (`retry_count`, `last_error`), and complete audit trail (`ActivityLog`, `ApprovalRequest`, `AutomationJobLog`).
  - **Strict Approval Enforcement:** Automated jobs and schedules never bypass `Topic Approval`, `Script Approval`, or `Publishing Approval`.
- **Policy & Hardware Safe**:
  - **FFmpeg is not required at startup**; live FFmpeg rendering stays gated (`FFMPEG_ENABLED=false`) while `ffmpeg.exe` is blocked by Device Guard policy.
  - **No fake analytics** and **no automatic uploads/publishing** without explicit per-video approval.

## Setup Instructions (Windows PowerShell)

1. **Create and activate a virtual environment** (if `.venv` does not already exist):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. **Install dependencies**:
   ```powershell
   .\.venv\Scripts\python.exe -m pip install --upgrade pip
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
   > **Notes for Windows Application Control / Device Guard:**
   > - If `pip.exe` is blocked by policy, invoke pip via `.\.venv\Scripts\python.exe -m pip ...`.
   > - If SQLAlchemy's compiled Cython `.pyd` extension is blocked, install SQLAlchemy in pure-Python mode:
   >   ```powershell
   >   $env:DISABLE_SQLALCHEMY_CEXT="1"
   >   .\.venv\Scripts\python.exe -m pip install --no-binary sqlalchemy --force-reinstall --no-deps sqlalchemy==2.1.10
   >   ```
   > - Keep `moviepy` uninstalled/optional until IT approves `ffmpeg.exe` (`FFMPEG_ENABLED=true`).

3. **Configure environment variables**:
   ```powershell
   Copy-Item .env.example .env
   ```

4. **Run the Streamlit dashboard**:
   ```powershell
   .\.venv\Scripts\python.exe -m streamlit run app.py
   ```

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
