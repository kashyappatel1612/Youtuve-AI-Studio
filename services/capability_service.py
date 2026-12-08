"""Environment capability and policy status checks (no security bypasses)."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from config.settings import AppConfig
from services.ai_providers import get_ai_provider
from services.tts_providers import get_tts_provider
from services.youtube_auth import get_auth_status


@dataclass(frozen=True)
class CapabilityStatus:
    """Represents readiness of an external tool or API integration."""

    name: str
    available: bool
    status_label: str
    details: str


def resolve_ffmpeg_binary(config: AppConfig) -> str:
    """Return configured or PATH ffmpeg executable path without executing it."""
    if config.ffmpeg_path:
        return config.ffmpeg_path
    return shutil.which("ffmpeg") or ""


def is_moviepy_installed() -> bool:
    """Return True if MoviePy is installed in the active Python environment."""
    return importlib.util.find_spec("moviepy") is not None


def get_ffmpeg_status(config: AppConfig, probe_execution: bool = False) -> CapabilityStatus:
    """Return FFmpeg readiness without bypassing Device Guard policy."""
    if not config.ffmpeg_enabled:
        return CapabilityStatus(
            name="FFmpeg Video Engine",
            available=False,
            status_label="Disabled (Policy)",
            details=(
                "Live video rendering is disabled until FFmpeg is approved under "
                "organization Device Guard policy (FFMPEG_ENABLED=false)."
            ),
        )

    detected_path = resolve_ffmpeg_binary(config)
    if not detected_path or not Path(detected_path).exists():
        return CapabilityStatus(
            name="FFmpeg Video Engine",
            available=False,
            status_label="Missing Binary",
            details="FFMPEG_ENABLED=true, but no valid FFmpeg binary path was found.",
        )

    if probe_execution:
        try:
            proc = subprocess.run(
                [detected_path, "-version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode != 0:
                return CapabilityStatus(
                    name="FFmpeg Video Engine",
                    available=False,
                    status_label="Blocked by Policy",
                    details=(
                        f"FFmpeg at '{detected_path}' failed to execute "
                        f"(code {proc.returncode}): {(proc.stderr or proc.stdout).strip()[:200]}"
                    ),
                )
        except OSError as exc:
            return CapabilityStatus(
                name="FFmpeg Video Engine",
                available=False,
                status_label="Blocked by Policy",
                details=f"OS/Application Control blocked FFmpeg execution: {exc}",
            )

    return CapabilityStatus(
        name="FFmpeg Video Engine",
        available=True,
        status_label="Enabled",
        details=f"Approved FFmpeg binary ready: {detected_path}",
    )


def get_ai_provider_status(config: AppConfig) -> CapabilityStatus:
    """Return active AI provider readiness (Ollama default, configurable)."""
    provider = get_ai_provider(config)
    ok, msg = provider.is_configured()
    return CapabilityStatus(
        name=f"Active AI Provider ({provider.provider_name.title()})",
        available=ok,
        status_label="Configured" if ok else "Needs Config",
        details=msg,
    )


def get_tts_provider_status(config: AppConfig) -> CapabilityStatus:
    """Return active TTS provider readiness (Edge TTS default)."""
    provider = get_tts_provider(config)
    ok, msg = provider.is_configured()
    return CapabilityStatus(
        name=f"Active TTS Provider ({provider.provider_name})",
        available=ok,
        status_label="Ready" if ok else "Not Configured",
        details=msg,
    )


def get_integration_statuses(config: AppConfig) -> list[CapabilityStatus]:
    """Summarize external API/tool readiness using environment flags only."""
    ffmpeg_status = get_ffmpeg_status(config, probe_execution=False)
    active_ai = get_ai_provider_status(config)
    active_tts = get_tts_provider_status(config)
    moviepy_ready = is_moviepy_installed()

    return [
        active_ai,
        active_tts,
        CapabilityStatus(
            name="Ollama (Default Local AI)",
            available=True,
            status_label="Default Provider",
            details=f"Endpoint: {config.ollama_base_url} | Model: {config.ollama_model}",
        ),
        CapabilityStatus(
            name="OpenAI API (Optional Provider)",
            available=config.openai_api_key_set,
            status_label="Configured (Env)" if config.openai_api_key_set else "Not Configured",
            details=f"Model: {config.openai_model}",
        ),
        CapabilityStatus(
            name="Gemini API (Optional Provider)",
            available=config.gemini_api_key_set,
            status_label="Configured (Env)" if config.gemini_api_key_set else "Not Configured",
            details=f"Model: {config.gemini_model}",
        ),
        ffmpeg_status,
        CapabilityStatus(
            name="MoviePy (Optional Composition)",
            available=moviepy_ready,
            status_label="Installed" if moviepy_ready else "Optional (Not Installed)",
            details="Used for complex composition only when installed and FFmpeg is approved.",
        ),
        CapabilityStatus(
            name="YouTube Data & Analytics OAuth",
            available=bool(get_auth_status(config)["authenticated"]),
            status_label=(
                "Authenticated (DPAPI)"
                if get_auth_status(config)["authenticated"]
                else ("Client Secret Ready" if get_auth_status(config)["client_secrets_found"] else "Credentials Needed")
            ),
            details=(
                f"Credentials dir: {config.credentials_dir}. "
                "Uploads require explicit Final Approval; existing videos/settings stay read-only."
            ),
        ),
    ]


def get_local_storage_summary(config: AppConfig) -> dict[str, str]:
    """Return lightweight local disk usage stats for SQLite DB and logs."""
    db_size_kb = (
        f"{config.db_path.stat().st_size / 1024:.1f} KB"
        if config.db_path.exists()
        else "0.0 KB (uninitialized)"
    )
    log_bytes = 0
    if config.logs_dir.exists():
        for file_path in config.logs_dir.glob("*.log*"):
            if file_path.is_file():
                log_bytes += file_path.stat().st_size
    log_size_kb = f"{log_bytes / 1024:.1f} KB"

    return {
        "db_path": str(config.db_path),
        "db_size": db_size_kb,
        "logs_dir": str(config.logs_dir),
        "logs_size": log_size_kb,
    }
