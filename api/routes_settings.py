"""Analytics and Settings routes.

Analytics shows only numbers YouTube reported (stored by the existing sync and report services); when
there are none it says so, and a missing number is sent as null, never 0. Settings reads and writes the
same preferences as the classic Settings page. Keys are never sent: only whether each one is set.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from api.common import get_config, iso
from core import database as db
from core.exceptions import StudioError

router = APIRouter()

MAX_MUSIC_BYTES = 60 * 1024 * 1024


def _connected(cfg) -> bool:
    from services.youtube_auth import get_auth_status

    return bool(get_auth_status(cfg).get("authenticated"))


def _require_connected(cfg) -> None:
    if not _connected(cfg):
        raise HTTPException(status_code=409, detail="YouTube is not connected. Connect it in Publishing Center first.")


# ---------------------------------------------------------------- Analytics


@router.get("/analytics")
def analytics() -> dict[str, Any]:
    from core.workflow import WORKFLOW_STAGES
    from services.api_health_service import get_api_block
    from services.channel_performance_service import build_performance_report, latest_channel_stats
    from services.youtube_client import quota_blocked_until

    cfg = get_config()
    report = build_performance_report(cfg.db_path)
    stats = latest_channel_stats(cfg.db_path)
    counts = db.get_pipeline_counts(cfg.db_path)
    ideas = {int(i["id"]): (i.get("seo_title") or i.get("title") or "") for i in db.list_video_ideas(cfg.db_path)}
    records = db.list_analytics_records(cfg.db_path, limit=60)
    block = get_api_block(cfg, "youtube_analytics")
    connected = _connected(cfg)
    summary = report.get("summary") or ""
    if not report.get("videos"):
        summary = (
            "No video statistics loaded yet. Press Refresh from YouTube to read them (read-only)."
            if connected
            else "No video statistics yet: connect YouTube first."
        )
    return {
        "connected": connected,
        "quota_blocked_until": iso(quota_blocked_until(cfg)),
        "analytics_api_blocked": block,  # {until, error} when YouTube Analytics refused (e.g. API not enabled)
        "channel": (
            {
                "title": stats.get("title") or "",
                "subscribers": stats.get("subscribers"),  # None = hidden by the channel
                "total_views": stats.get("total_views"),
                "video_count": stats.get("video_count"),
                "fetched_at": stats.get("fetched_at"),
            }
            if stats
            else None
        ),
        "summary": summary,
        "has_enough_data": bool(report.get("has_enough_data")),
        "videos": report.get("videos") or [],
        "formats": report.get("formats") or {},
        "categories": report.get("categories") or {},
        "recommendations": report.get("recommendations") or [],
        "winning_words": report.get("winning_words") or [],
        "next_topics": report.get("next_topics") or [],
        "pipeline": [{"stage": s, "count": int(counts.get(s, 0))} for s in WORKFLOW_STAGES],
        "records": [
            {
                "date": r.get("metric_date"),
                "source": r.get("source") or "",
                "window": r.get("snapshot_window") or "daily",
                "video_id": r.get("youtube_video_id") or "",
                "title": ideas.get(int(r["idea_id"]), "") if r.get("idea_id") else "",
                "views": r.get("views"),
                "avg_percentage_viewed": r.get("avg_percentage_viewed"),
                "likes": r.get("likes"),
                "comments": r.get("comments"),
                "subscribers_gained": r.get("subscribers_gained"),
                "note": r.get("status_note") or "",
            }
            for r in records
        ],
    }


@router.post("/analytics/refresh")
def analytics_refresh() -> dict[str, Any]:
    """Read channel and per-video statistics from YouTube (a few quota units; read-only)."""
    from services.channel_performance_service import sync_channel_video_stats

    cfg = get_config()
    _require_connected(cfg)
    try:
        res = sync_channel_video_stats(cfg)
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "message": f"Updated statistics for {len(res.get('videos') or [])} video(s).", **analytics()}


@router.get("/analytics/retention/{video_id}")
def analytics_retention(video_id: str, age_days: float | None = None) -> dict[str, Any]:
    from services.channel_performance_service import fetch_audience_retention

    cfg = get_config()
    _require_connected(cfg)
    if not video_id.replace("-", "").replace("_", "").isalnum() or len(video_id) > 20:
        raise HTTPException(status_code=422, detail="That isn't a YouTube video id.")
    published = (date.today() - timedelta(days=int(age_days))).isoformat() if age_days else ""
    try:
        return fetch_audience_retention(cfg, video_id, published)
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


class ReportBody(BaseModel):
    kind: Literal["channel", "video"] = "channel"
    start: date
    end: date


@router.post("/analytics/reports")
def analytics_reports(body: ReportBody) -> dict[str, Any]:
    """Fetch and save YouTube Analytics daily rows for a date range."""
    from services.youtube_analytics_service import fetch_channel_analytics_report, fetch_video_analytics_report

    cfg = get_config()
    _require_connected(cfg)
    if body.end < body.start:
        raise HTTPException(status_code=422, detail="The end date is before the start date.")
    if body.end > date.today() or (body.end - body.start).days > 366:
        raise HTTPException(status_code=422, detail="Pick dates up to today, at most a year apart.")
    fn = fetch_channel_analytics_report if body.kind == "channel" else fetch_video_analytics_report
    try:
        rows = fn(cfg, start_date=body.start.isoformat(), end_date=body.end.isoformat())
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True, "message": f"Saved {len(rows)} report row(s) from YouTube.", **analytics()}


@router.post("/analytics/monitor")
def analytics_monitor() -> dict[str, Any]:
    """Collect the Shorts snapshots that are due (1h / 3h / 6h / 24h / 48h / 7d after upload)."""
    from services.shorts_monitoring_service import run_post_publish_monitoring

    cfg = get_config()
    res = run_post_publish_monitoring(cfg, trigger_source="manual")
    return {"ok": bool(res.get("ok")), "message": str(res.get("message") or ""), **analytics()}


# ---------------------------------------------------------------- Settings


def _bool_pref(cfg, key: str, default: bool) -> bool:
    return db.get_preference(cfg.db_path, key, "true" if default else "false").lower() in {"1", "true", "yes", "on"}


def _renderer(cfg) -> dict[str, Any] | None:
    from services.renderer_backends import get_cached_probe_summary, probe_renderer_backends

    # Last full check, else a quick look that runs no program (same as the classic Settings page).
    s = get_cached_probe_summary(cfg) or probe_renderer_backends(cfg, probe_execution=False)
    if s is None:
        return None
    return {
        "selected": s.selected_backend,
        "selected_name": s.selected_display_name,
        "reason": s.plain_reason,
        "ffmpeg_enabled": bool(s.ffmpeg_enabled),
        "backends": [
            {
                "name": a.display_name or a.backend,
                "available": bool(a.available),
                "status": a.status_label,
                "reason": a.reason,
                "policy_blocked": bool(getattr(a, "is_policy_blocked", False)),
            }
            for a in s.attempts
        ],
    }


def _settings_payload(cfg) -> dict[str, Any]:
    from core.languages import CONTENT_LANGUAGES, LANGUAGE_KEYS, default_content_language
    from core.logger import redact_sensitive_text
    from core.validators import AUTHORIZED_LICENSE_STATUSES
    from services.ai_providers import SUPPORTED_PROVIDERS
    from services.auto_visuals_service import cloudflare_image_configured
    from services.capability_service import get_integration_statuses, get_local_storage_summary
    from services.log_reader_service import read_recent_log_problems
    from services.music_library_service import CC_VARIANTS, list_music_tracks
    from services.system_health_service import get_system_health

    provider = db.get_preference(cfg.db_path, "preferred_ai_provider", cfg.ai_provider).lower()
    if provider not in SUPPORTED_PROVIDERS:
        provider = SUPPORTED_PROVIDERS[0]
    models = {"ollama": cfg.ollama_model, "openai": cfg.openai_model, "gemini": cfg.gemini_model}
    try:
        health = [{"area": h.area, "status": h.status, "detail": redact_sensitive_text(h.detail), "fix": h.fix} for h in get_system_health(cfg)]
    except Exception as exc:  # noqa: BLE001 - the page must still open
        health = [{"area": "System health", "status": "warning", "detail": f"The check itself failed: {redact_sensitive_text(str(exc))}", "fix": ""}]
    storage = get_local_storage_summary(cfg)
    return {
        "preferences": {
            "ai_provider": provider,
            "niche": db.get_preference(cfg.db_path, "default_niche", ""),
            "audience": db.get_preference(cfg.db_path, "default_target_audience", ""),
            "language": default_content_language(cfg.db_path),
            "script_gate": _bool_pref(cfg, "hybrid_require_script_approval", bool(getattr(cfg, "hybrid_require_script_approval", False))),
        },
        "providers": [{"key": p, "model": models.get(p, "")} for p in SUPPORTED_PROVIDERS],
        "languages": [{"key": k, "label": CONTENT_LANGUAGES[k].label} for k in LANGUAGE_KEYS],
        "music": {
            "mode": db.get_preference(cfg.db_path, "background_music_mode", "auto"),
            "volume": float(db.get_preference(cfg.db_path, "background_music_volume", "0.15") or 0.15),
            "tracks": [
                {
                    "id": t["id"],
                    "title": t["title"],
                    "license": t["license_status"],
                    "cc_variant": t["cc_variant"],
                    "source": t["license_source"] or "",
                    "credit": t["attribution_text"] or "",
                    "mood": t["mood"],
                    "duration": t["duration_seconds"],
                    "problems": list(t["problems"]),
                }
                for t in list_music_tracks(cfg.db_path)
            ],
            "licenses": list(AUTHORIZED_LICENSE_STATUSES),
            "cc_variants": list(CC_VARIANTS),
        },
        # Only whether a key is set; never its value.
        "keys": [
            {"name": "OpenAI", "set": bool(getattr(cfg, "openai_api_key_set", False)), "env": "OPENAI_API_KEY", "use": "AI writing (optional)"},
            {"name": "Gemini", "set": bool(getattr(cfg, "gemini_api_key_set", False)), "env": "GEMINI_API_KEY", "use": "AI writing and AI pictures (optional)"},
            {"name": "Cloudflare Workers AI", "set": bool(cloudflare_image_configured()), "env": "CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN", "use": "Free AI pictures"},
            {"name": "Pexels", "set": bool(os.getenv("PEXELS_API_KEY", "").strip()), "env": "PEXELS_API_KEY", "use": "Stock photos and clips"},
            {"name": "Pixabay", "set": bool(os.getenv("PIXABAY_API_KEY", "").strip()), "env": "PIXABAY_API_KEY", "use": "Stock photos and clips"},
            {"name": "YouTube Data API", "set": bool(os.getenv("YOUTUBE_API_KEY", "").strip()), "env": "YOUTUBE_API_KEY", "use": "Topic research from YouTube (optional)"},
        ],
        "integrations": [
            {"name": i.name, "available": bool(i.available), "status": i.status_label, "details": redact_sensitive_text(i.details)}
            for i in get_integration_statuses(cfg)
        ],
        "health": health,
        "environment": [
            {"name": "AI provider (fallback)", "value": cfg.ai_provider},
            {"name": "Voice provider", "value": cfg.tts_provider},
            {"name": "Renderer", "value": cfg.render_backend},
            {"name": "FFmpeg allowed", "value": "yes" if cfg.ffmpeg_enabled else "no"},
            {"name": "Time zone", "value": os.getenv("STUDIO_TIMEZONE", "") or "not set"},
            {"name": "Mode", "value": getattr(cfg, "app_env", "")},
        ],
        "renderer": _renderer(cfg),
        "storage": {"db_size": storage.get("db_size", ""), "logs_size": storage.get("logs_size", "")},
        "log_problems": [
            {"time": r.get("Time (UTC)", ""), "level": r.get("Level", ""), "where": r.get("Where", ""), "message": r.get("Message", "")}
            for r in read_recent_log_problems(cfg.logs_dir, limit=15)  # secrets already masked
        ],
    }


@router.get("/settings")
def settings() -> dict[str, Any]:
    return _settings_payload(get_config())


class Preferences(BaseModel):
    ai_provider: str
    niche: str = Field("", max_length=80)
    audience: str = Field("", max_length=200)
    language: str
    script_gate: bool = False


@router.put("/settings/preferences")
def save_preferences(body: Preferences) -> dict[str, Any]:
    from core.languages import LANGUAGE_KEYS
    from services.ai_providers import SUPPORTED_PROVIDERS

    cfg = get_config()
    if body.ai_provider not in SUPPORTED_PROVIDERS:
        raise HTTPException(status_code=422, detail="Unknown AI provider.")
    if body.language not in LANGUAGE_KEYS:
        raise HTTPException(status_code=422, detail="Unknown language.")
    db.set_preference(cfg.db_path, "preferred_ai_provider", body.ai_provider)
    db.set_preference(cfg.db_path, "default_niche", body.niche.strip())
    db.set_preference(cfg.db_path, "default_target_audience", body.audience.strip())
    db.set_preference(cfg.db_path, "hybrid_require_script_approval", "true" if body.script_gate else "false")
    db.set_preference(cfg.db_path, "default_content_language", body.language)
    db.log_activity(cfg.db_path, "Settings", "Preferences Updated", "Updated AI provider & workspace defaults")
    return {"ok": True, "message": "Settings saved.", **_settings_payload(cfg)}


class MusicSettings(BaseModel):
    mode: Literal["auto", "off"]
    volume: float = Field(..., ge=0.05, le=0.40)


@router.put("/settings/music")
def save_music(body: MusicSettings) -> dict[str, Any]:
    cfg = get_config()
    db.set_preference(cfg.db_path, "background_music_mode", body.mode)
    db.set_preference(cfg.db_path, "background_music_volume", f"{body.volume:.2f}")
    return {"ok": True, "message": "Music settings saved.", **_settings_payload(cfg)}


@router.post("/settings/music/tracks")
async def add_track(
    file: UploadFile = File(...),
    title: str = Form("", max_length=120),
    license_status: str = Form(...),
    license_source: str = Form("", max_length=300),
    attribution_text: str = Form("", max_length=300),
    cc_variant: str = Form(""),
    mood: str = Form("", max_length=60),
) -> dict[str, Any]:
    """Add a track with its licence. add_music_track checks the licence rules and that the audio decodes."""
    from services.music_library_service import add_music_track

    cfg = get_config()
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() not in {".mp3", ".wav", ".m4a", ".ogg"}:
        raise HTTPException(status_code=422, detail="Choose an MP3, WAV, M4A or OGG file.")
    data = await file.read(MAX_MUSIC_BYTES + 1)
    if len(data) > MAX_MUSIC_BYTES:
        raise HTTPException(status_code=413, detail="That file is over 60 MB.")
    ok, msg, _ = add_music_track(cfg, name, data, title, license_status, license_source, attribution_text, cc_variant, mood)
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": True, "message": msg, **_settings_payload(cfg)}


@router.delete("/settings/music/tracks/{track_id}")
def delete_track(track_id: int) -> dict[str, Any]:
    from services.music_library_service import remove_music_track

    cfg = get_config()
    if not remove_music_track(cfg, track_id):
        raise HTTPException(status_code=404, detail="Track not found.")
    return {"ok": True, "message": "Removed from the library (videos already made keep their sound).", **_settings_payload(cfg)}


@router.post("/settings/renderers/probe")
def probe_renderers() -> dict[str, Any]:
    """Check which renderers work here. Never forces FFmpeg: it is only tried when FFMPEG_ENABLED allows it."""
    from services.renderer_backends import probe_all_renderer_backends

    cfg = get_config()
    s = probe_all_renderer_backends(cfg)
    return {"ok": bool(s.selected_backend), "message": s.plain_reason, **_settings_payload(cfg)}


@router.post("/settings/renderers/test")
def test_render() -> dict[str, Any]:
    """Make a 3-second test clip with the selected renderer."""
    from services.video_production_service import run_test_render

    cfg = get_config()
    res = run_test_render(cfg)
    if not res.get("ok"):
        raise HTTPException(status_code=502, detail=str(res.get("message") or "The test render failed."))
    return {"ok": True, "message": f"Test render worked with {res.get('backend')}.", **_settings_payload(cfg)}
