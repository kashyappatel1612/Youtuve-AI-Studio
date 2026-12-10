"""Centralized configuration loaded from environment variables and `.env`."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"

# Load `.env` if present; existing OS environment variables take precedence.
if ENV_FILE.exists():
    load_dotenv(dotenv_path=ENV_FILE, override=False)

VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
VALID_AI_PROVIDERS = frozenset({"ollama", "openai", "gemini"})
VALID_TTS_PROVIDERS = frozenset({"edge_tts", "elevenlabs"})
VALID_AUTOMATION_MODES = frozenset({"manual", "hybrid", "paused"})
VALID_RENDER_BACKENDS = frozenset({"auto", "ffmpeg", "imageio", "wsl", "pyav", "opencv"})
VALID_VISUAL_MODES = frozenset({"ai_image", "stock", "hybrid", "manual"})
DEFAULT_GEMINI_IMAGE_MODEL = "gemini-3.1-flash-image"
RETIRED_IMAGE_MODEL_PREFIXES = ("imagen-3", "imagen-4")


def _parse_bool(value: str | None, default: bool = False) -> bool:
    """Parse common truthy environment strings safely."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 5) -> int:
    """Parse an integer environment setting safely with lower bound."""
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
        return parsed if parsed >= minimum else default
    except ValueError:
        return default


@dataclass(frozen=True)
class AppConfig:
    """Immutable centralized runtime settings for YouTube AI Studio."""

    app_name: str
    app_env: str
    log_level: str
    base_dir: Path
    data_dir: Path
    logs_dir: Path
    content_dir: Path
    audio_dir: Path
    subtitles_dir: Path
    assets_dir: Path
    thumbnails_dir: Path
    previews_dir: Path
    drafts_dir: Path
    credentials_dir: Path
    db_path: Path
    database_url: str
    ffmpeg_enabled: bool
    ffmpeg_path: str
    render_backend: str
    ai_provider: str
    ollama_base_url: str
    ollama_model: str
    openai_model: str
    gemini_model: str
    ai_request_timeout: int
    tts_provider: str
    tts_default_voice: str
    tts_default_rate: str
    openai_api_key_set: bool
    gemini_api_key_set: bool
    elevenlabs_api_key_set: bool
    youtube_api_key_set: bool
    youtube_channel_id: str
    youtube_client_secrets_file: str
    automation_enabled: bool
    automation_mode: str
    hybrid_require_script_approval: bool
    weekly_plan_day: str
    production_poll_minutes: int
    worker_poll_seconds: int
    default_timezone: str
    pexels_api_key_set: bool
    pixabay_api_key_set: bool
    visual_mode: str = "hybrid"
    visual_style: str = "clean modern editorial illustration, dramatic studio lighting, crisp depth"
    gemini_image_model: str = DEFAULT_GEMINI_IMAGE_MODEL
    intro_clip_path: str = ""
    outro_clip_path: str = ""


def validate_config(config: AppConfig) -> list[str]:
    """Validate centralized configuration and return any non-fatal warnings."""
    warnings: list[str] = []
    if config.log_level not in VALID_LOG_LEVELS:
        warnings.append(
            f"Unsupported LOG_LEVEL '{config.log_level}'; defaulting behavior to INFO."
        )
    if config.ai_provider not in VALID_AI_PROVIDERS:
        warnings.append(
            f"Unsupported AI_PROVIDER '{config.ai_provider}'; expected one of {sorted(VALID_AI_PROVIDERS)}."
        )
    if config.automation_mode not in VALID_AUTOMATION_MODES:
        warnings.append(
            f"Unsupported AUTOMATION_MODE '{config.automation_mode}'; expected one of {sorted(VALID_AUTOMATION_MODES)}."
        )
    if config.tts_provider not in VALID_TTS_PROVIDERS:
        warnings.append(
            f"Unsupported TTS_PROVIDER '{config.tts_provider}'; expected one of {sorted(VALID_TTS_PROVIDERS)}."
        )
    if config.render_backend not in VALID_RENDER_BACKENDS:
        warnings.append(
            f"Unsupported RENDER_BACKEND '{config.render_backend}'; expected one of {sorted(VALID_RENDER_BACKENDS)}."
        )
    if config.visual_mode not in VALID_VISUAL_MODES:
        warnings.append(
            f"Unsupported VISUAL_MODE '{config.visual_mode}'; expected one of {sorted(VALID_VISUAL_MODES)}."
        )
    if not config.db_path.name.endswith(".db"):
        warnings.append(f"SQLITE_DB_PATH '{config.db_path}' does not end with '.db'.")
    if config.ffmpeg_enabled and config.ffmpeg_path and not Path(config.ffmpeg_path).exists():
        warnings.append(f"Configured FFMPEG_PATH does not exist: {config.ffmpeg_path}")
    return warnings


def load_config(env_file: Path | None = None) -> AppConfig:
    """Build AppConfig from environment variables without storing secrets in SQLite."""
    if env_file is not None and env_file.exists():
        load_dotenv(dotenv_path=env_file, override=True)

    data_dir = BASE_DIR / "data"
    logs_dir = BASE_DIR / "logs"

    raw_creds = os.getenv("YOUTUBE_CREDENTIALS_DIR", "credentials").strip() or "credentials"
    credentials_dir = Path(raw_creds)
    if not credentials_dir.is_absolute():
        credentials_dir = BASE_DIR / credentials_dir

    raw_content = os.getenv("CONTENT_DIR", "content").strip() or "content"
    content_dir = Path(raw_content)
    if not content_dir.is_absolute():
        content_dir = BASE_DIR / content_dir

    raw_db_path = os.getenv("SQLITE_DB_PATH", "data/youtube_studio.db").strip() or "data/youtube_studio.db"
    db_path = Path(raw_db_path)
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    raw_log_level = (os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO")
    log_level = raw_log_level if raw_log_level in VALID_LOG_LEVELS else "INFO"

    raw_provider = os.getenv("AI_PROVIDER", "ollama").strip().lower() or "ollama"
    ai_provider = raw_provider if raw_provider in VALID_AI_PROVIDERS else "ollama"

    raw_tts = os.getenv("TTS_PROVIDER", "edge_tts").strip().lower() or "edge_tts"
    tts_provider = raw_tts if raw_tts in VALID_TTS_PROVIDERS else "edge_tts"

    # Foundation/policy rule: FFmpeg remains disabled unless explicitly approved and enabled.
    ffmpeg_enabled = _parse_bool(os.getenv("FFMPEG_ENABLED"), default=False)
    ffmpeg_path = os.getenv("FFMPEG_PATH", "").strip()
    raw_render_backend = os.getenv("RENDER_BACKEND", "auto").strip().lower() or "auto"
    render_backend = raw_render_backend if raw_render_backend in VALID_RENDER_BACKENDS else "auto"

    database_url = f"sqlite:///{db_path.as_posix()}"

    raw_automation_mode = os.getenv("AUTOMATION_MODE", "").strip().lower()
    automation_enabled = _parse_bool(os.getenv("AUTOMATION_ENABLED"), default=False)
    if raw_automation_mode in VALID_AUTOMATION_MODES:
        automation_mode = raw_automation_mode
    else:
        automation_mode = "hybrid" if automation_enabled else "manual"

    raw_visual_mode = os.getenv("VISUAL_MODE", "hybrid").strip().lower() or "hybrid"
    visual_mode = raw_visual_mode if raw_visual_mode in VALID_VISUAL_MODES else "hybrid"
    visual_style = (
        os.getenv(
            "VISUAL_STYLE",
            "clean modern editorial illustration, dramatic studio lighting, crisp depth",
        ).strip()
        or "clean modern editorial illustration, dramatic studio lighting, crisp depth"
    )
    gemini_image_model = os.getenv("GEMINI_IMAGE_MODEL", DEFAULT_GEMINI_IMAGE_MODEL).strip() or DEFAULT_GEMINI_IMAGE_MODEL
    if gemini_image_model.lower().startswith(RETIRED_IMAGE_MODEL_PREFIXES):
        # Google shut down the Imagen 3/4 endpoints (they return 404); use the current Gemini image model.
        gemini_image_model = DEFAULT_GEMINI_IMAGE_MODEL
    intro_clip_path = os.getenv("INTRO_CLIP_PATH", "").strip()
    outro_clip_path = os.getenv("OUTRO_CLIP_PATH", "").strip()

    return AppConfig(
        app_name=os.getenv("APP_NAME", "YouTube AI Studio").strip() or "YouTube AI Studio",
        app_env=os.getenv("APP_ENV", "development").strip() or "development",
        log_level=log_level,
        base_dir=BASE_DIR,
        data_dir=data_dir,
        logs_dir=logs_dir,
        content_dir=content_dir,
        audio_dir=content_dir / "audio",
        subtitles_dir=content_dir / "subtitles",
        assets_dir=content_dir / "assets",
        thumbnails_dir=content_dir / "thumbnails",
        previews_dir=content_dir / "previews",
        drafts_dir=content_dir / "drafts",
        credentials_dir=credentials_dir,
        db_path=db_path,
        database_url=database_url,
        ffmpeg_enabled=ffmpeg_enabled,
        ffmpeg_path=ffmpeg_path,
        render_backend=render_backend,
        ai_provider=ai_provider,
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip().rstrip("/")
        or "http://localhost:11434",
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2:3b").strip() or "llama3.2:3b",
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3-flash-preview").strip() or "gemini-3-flash-preview",
        ai_request_timeout=_parse_int(os.getenv("AI_REQUEST_TIMEOUT"), default=120, minimum=5),
        tts_provider=tts_provider,
        tts_default_voice=os.getenv("TTS_DEFAULT_VOICE", "en-IN-NeerjaNeural").strip()
        or "en-IN-NeerjaNeural",
        tts_default_rate=os.getenv("TTS_DEFAULT_RATE", "+0%").strip() or "+0%",
        openai_api_key_set=bool(os.getenv("OPENAI_API_KEY", "").strip()),
        gemini_api_key_set=bool(os.getenv("GEMINI_API_KEY", "").strip()),
        elevenlabs_api_key_set=bool(os.getenv("ELEVENLABS_API_KEY", "").strip()),
        youtube_api_key_set=bool(os.getenv("YOUTUBE_API_KEY", "").strip()),
        youtube_channel_id=os.getenv("YOUTUBE_CHANNEL_ID", "").strip(),
        youtube_client_secrets_file=os.getenv("YOUTUBE_CLIENT_SECRETS_FILE", "").strip(),
        automation_enabled=automation_enabled,
        automation_mode=automation_mode,
        hybrid_require_script_approval=_parse_bool(
            os.getenv("HYBRID_REQUIRE_SCRIPT_APPROVAL"), default=False
        ),
        weekly_plan_day=os.getenv("WEEKLY_PLAN_DAY", "mon").strip().lower() or "mon",
        production_poll_minutes=_parse_int(os.getenv("PRODUCTION_POLL_MINUTES"), default=15, minimum=1),
        worker_poll_seconds=_parse_int(os.getenv("WORKER_POLL_SECONDS"), default=10, minimum=2),
        default_timezone=os.getenv("STUDIO_TIMEZONE", "Asia/Kolkata").strip() or "Asia/Kolkata",
        pexels_api_key_set=bool(os.getenv("PEXELS_API_KEY", "").strip()),
        pixabay_api_key_set=bool(os.getenv("PIXABAY_API_KEY", "").strip()),
        visual_mode=visual_mode,
        visual_style=visual_style,
        gemini_image_model=gemini_image_model,
        intro_clip_path=intro_clip_path,
        outro_clip_path=outro_clip_path,
    )


def ensure_runtime_dirs(config: AppConfig) -> None:
    """Create local data, log, and content production directories if they do not exist."""
    config.data_dir.mkdir(parents=True, exist_ok=True)
    config.logs_dir.mkdir(parents=True, exist_ok=True)
    config.credentials_dir.mkdir(parents=True, exist_ok=True)
    config.db_path.parent.mkdir(parents=True, exist_ok=True)
    for folder in (
        config.content_dir,
        config.audio_dir,
        config.subtitles_dir,
        config.assets_dir,
        config.thumbnails_dir,
        config.previews_dir,
        config.drafts_dir,
    ):
        folder.mkdir(parents=True, exist_ok=True)
