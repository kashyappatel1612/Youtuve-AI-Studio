"""Shared helpers for API routes: config, JSON-safe values, media URLs, project summaries."""

from __future__ import annotations

from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

from config.settings import AppConfig, ensure_runtime_dirs, load_config
from core import database as db
from core.workflow import WORKFLOW_STAGES, get_stage_index


@lru_cache(maxsize=1)
def _config_cached() -> AppConfig:
    cfg = load_config()
    ensure_runtime_dirs(cfg)
    db.init_db(cfg.db_path)
    return cfg


def get_config() -> AppConfig:
    return _config_cached()


def iso(value: Any) -> str | None:
    """Datetimes as ISO-8601 UTC strings (naive values in the DB are UTC)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def media_url(config: AppConfig, path: str | Path | None) -> str | None:
    """URL for a file inside content/, or None when it is missing or outside content/."""
    if not path:
        return None
    try:
        p = Path(path)
        if not p.is_absolute():
            p = Path(config.base_dir) / p if hasattr(config, "base_dir") else p.resolve()
        p = p.resolve()
        rel = p.relative_to(Path(config.content_dir).resolve())
    except (OSError, ValueError):
        return None
    if not p.is_file():
        return None
    return f"/api/media/{quote(rel.as_posix())}?v={int(p.stat().st_mtime)}"


def stage_progress(stage: str) -> float:
    try:
        return round((get_stage_index(stage) + 1) / len(WORKFLOW_STAGES), 3)
    except Exception:  # noqa: BLE001
        return 0.0


PUBLISHED_STAGES = {"YouTube Upload", "Analytics"}
DONE_STATUSES_PREFIX = ("Uploaded", "Published", "Scheduled")


def is_published(idea: dict[str, Any]) -> bool:
    status = str(idea.get("stage_status") or "")
    return idea.get("current_stage") in PUBLISHED_STAGES and status.startswith(DONE_STATUSES_PREFIX)


def selected_thumbnail_path(idea: dict[str, Any]) -> str | None:
    thumbs = list(idea.get("thumbnails") or [])
    chosen = next((t for t in thumbs if t.get("is_selected")), thumbs[0] if thumbs else None)
    return (chosen or {}).get("image_path") or None


def is_short(idea: dict[str, Any]) -> bool:
    fmt = str(idea.get("script_format") or idea.get("target_format") or "")
    return fmt.lower().startswith("short") or idea.get("video_aspect_ratio") == "9:16"


def project_summary(config: AppConfig, idea: dict[str, Any]) -> dict[str, Any]:
    """The fields list views need, without scripts, timelines or other heavy data."""
    video_path = str(idea.get("video_output_path") or "")
    has_video = bool(video_path) and video_path.lower().endswith(".mp4") and Path(video_path).is_file()
    return {
        "id": int(idea["id"]),
        "title": idea.get("title") or "",
        "category": idea.get("category") or "",
        "format": "short" if is_short(idea) else "long",
        "language": idea.get("content_language") or "",
        "stage": idea.get("current_stage") or "",
        "status": idea.get("stage_status") or "",
        "progress": stage_progress(str(idea.get("current_stage") or "")),
        "published": is_published(idea),
        "archived": bool(idea.get("is_archived")),
        "last_error": idea.get("last_error") or "",
        "has_video": has_video,
        "video_url": media_url(config, video_path) if has_video else None,
        "thumbnail_url": media_url(config, selected_thumbnail_path(idea)),
        "seo_title": idea.get("seo_title") or "",
        "duration_sec": idea.get("voiceover_duration") or idea.get("video_duration") or None,
        "scheduled_date": iso(idea.get("scheduled_date")),
        "created_at": iso(idea.get("created_at")),
        "updated_at": iso(idea.get("updated_at")),
    }
