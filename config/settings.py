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
VALID_VISUAL_MODES = frozenset({"ai_image", "stock", "hybrid", "clips", "manual"})
VALID_SYNTHETIC_MEDIA_MODES = frozenset({"auto", "always", "never"})
VALID_WEEKDAYS = frozenset({"mon", "tue", "wed", "thu", "fri", "sat", "sun"})
DEFAULT_GEMINI_IMAGE_MODEL = "gemini-3.1-flash-image"
RETIRED_IMAGE_MODEL_PREFIXES = ("imagen-3", "imagen-4")


def _parse_bool(value: str | None, default: bool = False) -> bool:
    """Parse common truthy environment strings safely."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 5) -> int:
    """Parse an integer environment setting safely; values below `minimum` are raised to it."""
    if value is None or not value.strip():
        return default
    try:
        return max(minimum, int(value.strip()))
    except ValueError:
        return default


def _choice(
    env_name: str,
    default: str,
    valid: frozenset[str],
    warnings: list[str],
    *,
    lower: bool = True,
) -> str:
    """Read an enum-like setting; record a visible warning instead of silently replacing a typo."""
    raw = (os.getenv(env_name, default) or "").strip()
    value = raw.lower() if lower else raw.upper()
    if not value:
        return default
    if value not in valid:
        warnings.append(
            f"{env_name}='{raw}' is not valid (expected one of {sorted(valid)}); using '{default}'."
        )
        return default
    return value


def find_duplicate_env_keys(env_file: Path = ENV_FILE) -> list[str]:
    """Return keys defined more than once in `.env` (the last one silently wins, which is easy to misread)."""
    if not env_file.exists():
        return []
    seen: set[str] = set()
    dupes: list[str] = []
    for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if key in seen and key not in dupes:
            dupes.append(key)
        seen.add(key)
    return dupes


def is_cloud_synced_path(path: Path) -> bool:
    """True when `path` sits inside a OneDrive / Dropbox / Google Drive synced folder."""
    parts = [p.lower() for p in Path(path).resolve().parts]
    return any(p.startswith("onedrive") or p in {"dropbox", "google drive", "my drive", "icloud drive"} for p in parts)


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
    declare_synthetic_media: str = "auto"
    log_retention_days: int = 90
    load_warnings: tuple[str, ...] = ()


def validate_config(config: AppConfig) -> list[str]:
    """Validate centralized configuration and return any non-fatal warnings."""
    warnings: list[str] = list(config.load_warnings)
    dupes = find_duplicate_env_keys(config.base_dir / ".env")
    if dupes:
        warnings.append(
            ".env defines these keys more than once (the last value wins): " + ", ".join(dupes)
        )
    if is_cloud_synced_path(config.db_path):
        warnings.append(
            f"The SQLite database ({config.db_path}) is inside a cloud-synced folder such as OneDrive. "
            "Syncing a live SQLite/WAL database can corrupt it: set SQLITE_DB_PATH (and ideally CONTENT_DIR) "
            "to a local folder outside OneDrive, e.g. C:\\StudioData\\youtube_studio.db."
        )
    if config.automation_enabled and config.automation_mode == "paused":
        warnings.append("AUTOMATION_ENABLED=true but AUTOMATION_MODE=paused: background jobs will skip all work.")
    # Catch invalid values on configs built directly (load_config already reports .env typos above).
    for env_name, value, valid in (
        ("LOG_LEVEL", config.log_level, VALID_LOG_LEVELS),
        ("AI_PROVIDER", config.ai_provider, VALID_AI_PROVIDERS),
        ("AUTOMATION_MODE", config.automation_mode, VALID_AUTOMATION_MODES),
        ("TTS_PROVIDER", config.tts_provider, VALID_TTS_PROVIDERS),
        ("RENDER_BACKEND", config.render_backend, VALID_RENDER_BACKENDS),
        ("VISUAL_MODE", config.visual_mode, VALID_VISUAL_MODES),
        ("DECLARE_SYNTHETIC_MEDIA", config.declare_synthetic_media, VALID_SYNTHETIC_MEDIA_MODES),
    ):
        if value not in valid:
            warnings.append(f"Unsupported {env_name} '{value}'; expected one of {sorted(valid)}.")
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

    load_warnings: list[str] = []
    log_level = _choice("LOG_LEVEL", "INFO", VALID_LOG_LEVELS, load_warnings, lower=False)
    ai_provider = _choice("AI_PROVIDER", "ollama", VALID_AI_PROVIDERS, load_warnings)
    tts_provider = _choice("TTS_PROVIDER", "edge_tts", VALID_TTS_PROVIDERS, load_warnings)

    # Foundation/policy rule: FFmpeg remains disabled unless explicitly approved and enabled.
    ffmpeg_enabled = _parse_bool(os.getenv("FFMPEG_ENABLED"), default=False)
    ffmpeg_path = os.getenv("FFMPEG_PATH", "").strip()
    render_backend = _choice("RENDER_BACKEND", "auto", VALID_RENDER_BACKENDS, load_warnings)

    database_url = f"sqlite:///{db_path.as_posix()}"

    raw_automation_mode = os.getenv("AUTOMATION_MODE", "").strip().lower()
    automation_enabled = _parse_bool(os.getenv("AUTOMATION_ENABLED"), default=False)
    if raw_automation_mode in VALID_AUTOMATION_MODES:
        automation_mode = raw_automation_mode
    else:
        if raw_automation_mode:
            load_warnings.append(
                f"AUTOMATION_MODE='{raw_automation_mode}' is not valid "
                f"(expected one of {sorted(VALID_AUTOMATION_MODES)})."
            )
        automation_mode = "hybrid" if automation_enabled else "manual"

    visual_mode = _choice("VISUAL_MODE", "hybrid", VALID_VISUAL_MODES, load_warnings)
    declare_synthetic_media = _choice(
        "DECLARE_SYNTHETIC_MEDIA", "auto", VALID_SYNTHETIC_MEDIA_MODES, load_warnings
    )
    weekly_plan_day = _choice("WEEKLY_PLAN_DAY", "mon", VALID_WEEKDAYS, load_warnings)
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
        weekly_plan_day=weekly_plan_day,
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
        declare_synthetic_media=declare_synthetic_media,
        log_retention_days=_parse_int(os.getenv("LOG_RETENTION_DAYS"), default=90, minimum=7),
        load_warnings=tuple(load_warnings),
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
