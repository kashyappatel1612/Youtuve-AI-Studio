"""Core routes: app metadata, top-bar status, notifications, projects, search and the Overview."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from api.common import get_config, iso, is_published, project_summary
from core import database as db
from core.languages import CONTENT_LANGUAGES, LANGUAGE_KEYS
from core.logger import redact_sensitive_text
from core.validators import FOCUS_CATEGORIES, SCRIPT_FORMATS
from core.workflow import WORKFLOW_STAGES

router = APIRouter()

CLASSIC_STUDIO_URL = "http://localhost:8501"
# Gate names as the person sees them (the database keeps the original stage names).
GATE_LABELS = {
    "Topic Approval": "Topic Approval",
    "Publishing Approval": "Final Video Approval",
    "Script Approval": "Script Approval (optional)",
}
PRODUCTION_STAGES = set(WORKFLOW_STAGES[WORKFLOW_STAGES.index("Script") : WORKFLOW_STAGES.index("Publishing Approval")])


def _gate_label(stage: str) -> str:
    return GATE_LABELS.get(stage, stage)


@router.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True}


@router.get("/meta")
def meta() -> dict[str, Any]:
    """Options the forms need, so the frontend never hard-codes backend lists."""
    cfg = get_config()
    default_lang = db.get_preference(cfg.db_path, "default_content_language", "Hinglish")
    return {
        "categories": list(FOCUS_CATEGORIES),
        "formats": [
            {"key": "Shorts (30-60s)", "label": "Short", "hint": "30-60 seconds, vertical 9:16"},
            {"key": "Long-form (5-10m)", "label": "Long-form", "hint": "5-10 minutes, horizontal 16:9"},
        ],
        "languages": [{"key": k, "label": CONTENT_LANGUAGES[k].label} for k in LANGUAGE_KEYS],
        "default_language": default_lang if default_lang in LANGUAGE_KEYS else LANGUAGE_KEYS[0],
        "default_audience": db.get_preference(cfg.db_path, "default_target_audience", "Students and creators"),
        "stages": list(WORKFLOW_STAGES),
        "classic_studio_url": CLASSIC_STUDIO_URL,
    }


@router.get("/status")
def status() -> dict[str, Any]:
    """Top-bar status: YouTube connection, unread notifications, background jobs."""
    from services.channel_performance_service import latest_channel_stats
    from services.job_queue_service import get_queue_summary
    from services.youtube_auth import get_auth_status
    from services.youtube_client import quota_blocked_until

    cfg = get_config()
    auth = get_auth_status(cfg)  # only flags are returned below; token paths and scopes stay server-side
    stats = latest_channel_stats(cfg.db_path) or {}
    channel = stats.get("channel") if isinstance(stats.get("channel"), dict) else stats
    blocked = quota_blocked_until(cfg)
    return {
        "youtube": {
            "connected": bool(auth.get("authenticated")),
            "client_secrets_found": bool(auth.get("client_secrets_found")),
            "channel_title": (channel or {}).get("title") or "",
            "quota_blocked_until": iso(blocked) if blocked else None,
        },
        "unread_notifications": len(db.list_notifications(cfg.db_path, unread_only=True, limit=99)),
        "jobs": get_queue_summary(cfg.db_path),
    }


@router.get("/notifications")
def notifications(limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[dict[str, Any]]:
    cfg = get_config()
    return [
        {
            "id": n["id"],
            "title": n.get("title") or "",
            "message": redact_sensitive_text(str(n.get("message") or "")),
            "level": n.get("level") or "info",
            "is_read": bool(n.get("is_read")),
            "idea_id": n.get("idea_id"),
            "created_at": iso(n.get("created_at")),
        }
        for n in db.list_notifications(cfg.db_path, limit=limit)
    ]


@router.post("/notifications/read-all")
def notifications_read_all() -> dict[str, Any]:
    db.mark_all_notifications_read(get_config().db_path)
    return {"ok": True}


@router.get("/projects")
def list_projects(
    include_archived: bool = False,
    q: Annotated[str, Query(max_length=200)] = "",
    fmt: Annotated[str, Query(pattern="^(|short|long)$")] = "",
) -> list[dict[str, Any]]:
    cfg = get_config()
    items = [project_summary(cfg, i) for i in db.list_video_ideas(cfg.db_path, include_archived=include_archived)]
    needle = q.strip().lower()
    if needle:
        items = [p for p in items if needle in p["title"].lower() or needle in p["seo_title"].lower()]
    if fmt:
        items = [p for p in items if p["format"] == fmt]
    items.sort(key=lambda p: p["updated_at"] or "", reverse=True)
    return items


@router.get("/projects/{idea_id}")
def get_project(idea_id: int) -> dict[str, Any]:
    cfg = get_config()
    idea = db.get_video_idea(cfg.db_path, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail=f"Video #{idea_id} not found.")
    return project_summary(cfg, idea)


class NewProject(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    category: str = "AI"
    format: str = "Shorts (30-60s)"
    language: str = ""
    audience: str = Field("", max_length=200)
    notes: str = Field("", max_length=2000)
    submit_for_approval: bool = True


@router.post("/projects", status_code=201)
def create_project(body: NewProject) -> dict[str, Any]:
    """Create a video at Research (same service as the classic Home page) and optionally send it to Gate 1."""
    from services.project_service import create_topic_project, submit_for_approval

    cfg = get_config()
    if body.category not in FOCUS_CATEGORIES:
        raise HTTPException(status_code=422, detail=f"Category must be one of: {', '.join(FOCUS_CATEGORIES)}.")
    if body.format not in SCRIPT_FORMATS:
        raise HTTPException(status_code=422, detail="Format must be Short or Long-form.")
    if body.language and body.language not in LANGUAGE_KEYS:
        raise HTTPException(status_code=422, detail="Unknown language.")
    ok, msg, idea_id = create_topic_project(
        db_path=cfg.db_path,
        title=body.title.strip(),
        category=body.category,
        target_audience=body.audience.strip(),
        notes=body.notes.strip(),
        target_format=body.format,
        content_language=body.language,
    )
    if not ok or idea_id is None:
        raise HTTPException(status_code=422, detail=msg or "Could not create the video.")
    gate_msg = ""
    if body.submit_for_approval:
        ok_gate, gate_msg = submit_for_approval(cfg.db_path, idea_id, "Topic Approval", cfg.ffmpeg_enabled)
        if not ok_gate:
            gate_msg = f"Created, but it could not be sent for Topic Approval: {gate_msg}"
    idea = db.get_video_idea(cfg.db_path, idea_id)
    return {"project": project_summary(cfg, idea), "message": f"{msg} {gate_msg}".strip()}


@router.post("/channel/refresh-stats")
def refresh_channel_stats() -> dict[str, Any]:
    """Pull real channel and video statistics from YouTube (about 3 quota units)."""
    from services.channel_performance_service import sync_channel_video_stats
    from services.youtube_auth import get_auth_status

    cfg = get_config()
    if not get_auth_status(cfg).get("authenticated"):
        raise HTTPException(status_code=409, detail="YouTube is not connected. Connect it in Publishing Center first.")
    result = sync_channel_video_stats(cfg)
    return {"ok": True, "videos": len(result.get("videos") or []), "channel": result.get("channel") or {}}


def _read_log_problems(limit: int) -> list[dict[str, str]]:
    from services.log_reader_service import read_recent_log_problems

    return read_recent_log_problems(get_config().logs_dir, limit=limit)


@router.get("/overview")
def overview() -> dict[str, Any]:
    """Everything on the Overview dashboard, read from the studio's own records (no sample data)."""
    from services.channel_performance_service import build_performance_report, latest_channel_stats
    from services.job_queue_service import get_queue_summary
    from services.publishing_scheduler_service import list_scheduled_publishes

    cfg = get_config()
    ideas = db.list_video_ideas(cfg.db_path)
    projects = [project_summary(cfg, i) for i in ideas]
    pending = db.list_pending_approval_requests(cfg.db_path, limit=50)

    published = [p for p in projects if p["published"]]
    in_production = [p for p in projects if not p["published"] and p["stage"] in PRODUCTION_STAGES]
    needs_attention = [
        p for p in projects if p["status"].lower().startswith(("blocked", "failed")) or p["last_error"]
    ]

    stage_counts = Counter(p["stage"] for p in projects)
    stage_distribution = [{"stage": s, "count": stage_counts.get(s, 0)} for s in WORKFLOW_STAGES if stage_counts.get(s)]

    # Studio activity per day for the last 14 days (from the activity log).
    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=d) for d in range(13, -1, -1)]
    activity = db.list_recent_activity(cfg.db_path, limit=1000)
    per_day = Counter()
    for a in activity:
        ts = a.get("created_at")
        if isinstance(ts, str):
            try:
                ts = datetime.fromisoformat(ts)
            except ValueError:
                ts = None
        if isinstance(ts, datetime):
            per_day[ts.date()] += 1
    activity_by_day = [{"date": d.isoformat(), "count": per_day.get(d, 0)} for d in days]

    now_iso = datetime.now(timezone.utc).isoformat()
    upcoming = [
        {
            "id": s["id"],
            "idea_id": s["idea_id"],
            "title": s.get("project_title") or "",
            "privacy": s.get("approved_privacy") or "",
            "publish_at": s.get("target_publish_at_utc"),
            "status": s.get("status") or "",
        }
        for s in list_scheduled_publishes(cfg.db_path, limit=20)
        if str(s.get("status") or "").lower() in {"scheduled", "queued", "pending"}
        and str(s.get("target_publish_at_utc") or "") >= now_iso[:19]
    ][:6]

    stats = latest_channel_stats(cfg.db_path)
    channel = None
    if stats:
        ch = stats.get("channel") if isinstance(stats.get("channel"), dict) else stats
        channel = {
            "title": ch.get("title") or "",
            "subscribers": ch.get("subscribers"),  # None = hidden by the channel, not zero
            "total_views": ch.get("total_views"),
            "video_count": ch.get("video_count"),
            "fetched_at": ch.get("fetched_at"),
        }

    report = build_performance_report(cfg.db_path)
    return {
        "counts": {
            "total": len(projects),
            "published": len(published),
            "in_production": len(in_production),
            "pending_approvals": len(pending),
            "needs_attention": len(needs_attention),
            "shorts": sum(1 for p in projects if p["format"] == "short"),
            "long": sum(1 for p in projects if p["format"] == "long"),
        },
        "channel": channel,
        "pending_approvals": [
            {
                "id": a["id"],
                "idea_id": a["idea_id"],
                "title": a.get("project_title") or "",
                "gate": _gate_label(str(a.get("gate_stage") or "")),
                "requested_at": iso(a.get("requested_at")),
            }
            for a in pending[:6]
        ],
        "in_production": in_production[:6],
        "needs_attention": needs_attention[:5],
        "latest": sorted(projects, key=lambda p: p["updated_at"] or "", reverse=True)[:6],
        "stage_distribution": stage_distribution,
        "activity_by_day": activity_by_day,
        "recent_activity": [
            {
                "id": a["id"],
                "idea_id": a.get("idea_id"),
                "title": a.get("project_title") or "",
                "stage": a.get("stage") or "",
                "action": a.get("action") or "",
                "details": redact_sensitive_text(str(a.get("details") or ""))[:240],
                "created_at": iso(a.get("created_at")),
            }
            for a in activity[:10]
        ],
        "upcoming": upcoming,
        "insights": {
            "has_enough_data": bool(report.get("has_enough_data")),
            "summary": report.get("summary") or "",
            "recommendations": list(report.get("recommendations") or [])[:5],
        },
        "jobs": get_queue_summary(cfg.db_path),
        "problems": _read_log_problems(5),
        "generated_at": now_iso,
    }
