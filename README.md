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

## Test Render & Multi-Backend Configuration

Set `RENDER_BACKEND` in `.env` (default `auto`):

- `auto`: Tries backends in order: `ffmpeg` → `imageio` → `wsl` → `pyav` → `opencv`
- `ffmpeg`: Native `FFMPEG_PATH` / `PATH` `ffmpeg.exe`
- `imageio`: `imageio-ffmpeg` bundled binary (optional package)
- `wsl`: WSL2 `ffmpeg` (`wsl ffmpeg ...` with automatic `/mnt/<drive>/...` path conversion)
- `pyav`: In-process `av` (`PyAV`) video + audio muxing (optional package)
- `opencv`: `cv2.VideoWriter` silent MP4 renderer (optional package; audio muxing requires another backend)

Verify the selected backend with the 3-second Test Render CLI:

```powershell
.\.venv\Scripts\python.exe -m services.video_production_service --status
.\.venv\Scripts\python.exe -m services.video_production_service --test-render
```

Or click **Run Test Render (3s Sample)** on the **Video Production** or **Settings** page in Streamlit.

## Windows blocked ffmpeg (WinError 4551)

If you see `[WinError 4551] An Application Control policy has blocked this file` or `was blocked by your organization's Device Guard policy` when running `ffmpeg.exe`:

1. **Check Windows Smart App Control**:
   - Open **Windows Security → App & browser control → Smart App Control settings**. If Smart App Control is enabled in Enforcement mode on Windows 11, unsigned binaries like `C:\ffmpeg\bin\ffmpeg.exe` may be blocked.
2. **Check Windows S Mode**:
   - Open **Settings → System → About** and verify your Windows edition is not locked to **S mode**, which restricts non-Microsoft Store `.exe` binaries.
3. **Managed-PC IT Allowlist Request**:
   - On a work/school or MDM-managed PC (Windows Defender Application Control / WDAC / AppLocker), do not attempt to alter policies or rename binaries. Ask your IT administrator to allowlist `C:\ffmpeg\bin\ffmpeg.exe` (or deploy a signed organization-approved FFmpeg build).
4. **Try `imageio-ffmpeg` (if permitted by policy)**:
   - Install the optional package inside `.venv`: `.\.venv\Scripts\python.exe -m pip install imageio-ffmpeg`
   - Run Test Render with `RENDER_BACKEND=auto` (or `RENDER_BACKEND=imageio`). Note that strict WDAC policies may also block downloaded third-party binaries.
5. **Use WSL2 `ffmpeg`**:
   - If WSL2 is enabled on your PC, install FFmpeg inside Ubuntu/WSL (`sudo apt update && sudo apt install -y ffmpeg`).
   - Set `RENDER_BACKEND=wsl` (or leave `auto`); YouTube AI Studio invokes `wsl ffmpeg` and translates Windows paths (`C:\...`) to `/mnt/c/...` automatically.
6. **Use Export Package + Google Colab / Unrestricted Machine**:
   - When no local backend can execute, YouTube AI Studio does not crash: it creates a self-contained export package folder in `content/drafts/idea_<id>/` containing the voiceover `.mp3`, `.srt` subtitles, scene `.png` files, `manifest.json`, `render.bat` (for an unrestricted Windows PC), `render.sh` (for Linux/macOS/WSL2), and `render_colab.py` (for Google Colab).
   - Upload `content/drafts/idea_<id>/` to Google Colab or copy it to an unrestricted machine and run `python render_colab.py`, `bash render.sh`, or `render.bat` to produce the `.mp4`.

## Auto Visuals Pipeline Setup (`VISUAL_MODE`)

Automatically turn Voiceover MP3 + SRT + Script into an assembled `content/drafts/idea_<id>/final.mp4` with Ken Burns motion, burned-in SRT subtitles, and optional intro/outro:

1. **Configure `.env` options**:
   - `VISUAL_MODE=hybrid` (`ai_image | stock | hybrid | manual`):
     - `ai_image`: Generates 16:9 images via `GEMINI_API_KEY` + `GEMINI_IMAGE_MODEL` (default `gemini-3.1-flash-image`, "Nano Banana 2"; Imagen models are retired).
     - `stock`: Searches **Pexels** (`PEXELS_API_KEY`) and **Pixabay** (`PIXABAY_API_KEY`) for stock video clips and photos.
     - `hybrid`: Tries stock clips/photos first, falls back to AI images (and styled Studio scene cards if API keys are missing).
     - `manual`: Keeps the manual asset upload workflow without auto-generating visuals.
   - `VISUAL_STYLE`: Consistent aesthetic prompt applied across every scene (default: `clean modern editorial illustration, dramatic studio lighting, crisp depth`).
   - `INTRO_CLIP_PATH` / `OUTRO_CLIP_PATH`: Optional paths to `.png` or `.mp4` intro/outro clips.
2. **How it works**:
   - Splits SRT/script into **4–8 second** timed scenes and saves `content/drafts/idea_<id>/scenes.json`.
   - Calls Gemini for `visual_prompt`, 2–3 `stock_keywords`, and `mood`, running copyright & real-person safety screening before generation.
   - Caches downloaded/generated visuals in `content/drafts/idea_<id>/assets/` (never regenerates existing assets unless forced or regenerated per-scene in the **Video Production** storyboard UI).
   - Assembles `content/drafts/idea_<id>/final.mp4` via the active backend (`pyav`, `imageio`, `wsl`, `ffmpeg`, `opencv`) or falls back safely to the Export Package if all backends are blocked, and flags the video in **Approval Center** before upload.
3. **CLI usage**:
   ```powershell
   .\.venv\Scripts\python.exe -m services.auto_visuals_service --idea-id 1 --assemble
   .\.venv\Scripts\python.exe -m services.auto_visuals_service --idea-id 1 --regenerate-scene 2
   ```
