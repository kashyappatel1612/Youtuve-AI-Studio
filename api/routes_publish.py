"""SEO Studio, Quality Audit and Publishing Center routes.

Every rule stays in the services the classic studio uses: save_seo_package / confirm_metadata_preview,
run_quality_audit, upload_approved_video (which refuses anything without a Final Video Approval) and
schedule_approved_publish. Uploading and signing in take a while, so they run in a thread of this
server and the page polls for their state. Nothing here uploads or posts without the person's click.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.common import get_config, iso, media_url, project_summary, selected_thumbnail_path
from core import database as db
from core.exceptions import StudioError

router = APIRouter()

SEO_FIELDS = ("seo_title", "seo_description", "seo_tags", "seo_hashtags", "seo_chapters", "seo_keywords", "seo_pinned_comment")

# Background work per video ("upload") and for the account ("connect").
_TASKS: dict[str, dict[str, Any]] = {}
_TASKS_LOCK = threading.Lock()


def _idea(cfg, idea_id: int) -> dict[str, Any]:
    idea = db.get_video_idea(cfg.db_path, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Video not found.")
    return idea


def _task(key: str) -> dict[str, Any] | None:
    with _TASKS_LOCK:
        t = _TASKS.get(key)
        return dict(t) if t else None


def _set_task(key: str, **values: Any) -> None:
    with _TASKS_LOCK:
        _TASKS.setdefault(key, {}).update(values)


def _is_short(idea: dict[str, Any]) -> bool:
    from core.workflow_view import is_short_video

    return bool(is_short_video(idea))


# ---------------------------------------------------------------- SEO Studio


class SeoFields(BaseModel):
    seo_title: str = Field("", max_length=100)
    seo_description: str = Field("", max_length=5000)
    seo_tags: str = Field("", max_length=500)
    seo_hashtags: str = Field("", max_length=300)
    seo_chapters: str = Field("", max_length=3000)
    seo_keywords: str = Field("", max_length=300)
    seo_pinned_comment: str = Field("", max_length=500)


def _seo_values(idea: dict[str, Any]) -> dict[str, str]:
    """What the editor shows: the saved draft first, then the stored SEO, then sensible fallbacks."""
    drafts = dict((idea.get("step_drafts") or {}).get("SEO") or {})
    out = {}
    for f in SEO_FIELDS:
        val = drafts.get(f)
        out[f] = str(val if val is not None and val != "" else (idea.get(f) or ""))
    if not out["seo_title"]:
        out["seo_title"] = str(idea.get("title") or "")[:100]
    return out


def _seo_review(idea: dict[str, Any], v: dict[str, str]) -> dict[str, Any]:
    """Title score, the anti-clickbait / length checks and hashtag relevance, for these values."""
    from services.content_checks_service import check_hashtag_relevance
    from services.seo_service import count_hashtags, main_keyword_for_titles, rank_titles, score_title, validate_seo_quality

    short = _is_short(idea)
    options = list(idea.get("seo_title_options") or [])
    keyword = main_keyword_for_titles([v["seo_title"], *options], fallback=str(idea.get("category") or ""))
    ts = score_title(v["seo_title"], keyword, is_short=short)
    report = validate_seo_quality(
        idea=idea, seo_title=v["seo_title"], seo_description=v["seo_description"], seo_tags=v["seo_tags"],
        seo_hashtags=v["seo_hashtags"], seo_chapters=v["seo_chapters"],
    )
    relevance = check_hashtag_relevance(
        v["seo_hashtags"],
        " ".join([v["seo_title"], str(idea.get("title") or ""), str(idea.get("category") or ""), v["seo_tags"],
                  str(idea.get("script_draft") or "")[:6000]]),
    )
    return {
        "keyword": keyword,
        "title_score": {"score": ts.score, "reasons": list(ts.reasons)},
        "alternatives": [
            {"title": t.title, "score": t.score, "reasons": list(t.reasons)[:3]}
            for t in rank_titles(options, keyword=keyword, is_short=short)[:6]
        ],
        "checks": [
            {"check": c.get("Check", ""), "status": c.get("Status", ""), "details": c.get("Details", "")}
            for c in report.checks
        ],
        "errors": list(report.errors),
        "warnings": list(report.warnings),
        "passed": bool(report.passed),
        "hashtags": {
            "count": count_hashtags(v["seo_hashtags"]),
            "status": relevance.status,
            "details": relevance.details,
            "fix": relevance.fix,
        },
        "lengths": {
            "title": len(v["seo_title"]),
            "description": len(v["seo_description"]),
            "tags": len(v["seo_tags"]),
        },
    }


def _seo_payload(cfg, idea_id: int) -> dict[str, Any]:
    from services.seo_service import build_chapter_timestamps
    from services.thumbnail_service import load_brand_profile

    idea = _idea(cfg, idea_id)
    values = _seo_values(idea)
    thumb = selected_thumbnail_path(idea)
    try:
        chapters = build_chapter_timestamps(idea) if not _is_short(idea) else ""
    except Exception:  # noqa: BLE001 - a suggestion only
        chapters = ""
    return {
        "project": project_summary(cfg, idea),
        "values": values,
        "saved": {f: str(idea.get(f) or "") for f in SEO_FIELDS},
        "review": _seo_review(idea, values),
        "metadata_confirmed": bool(idea.get("metadata_preview_approved")),
        "has_script": bool(str(idea.get("script_draft") or "").strip()),
        "thumbnail_text": str(idea.get("seo_thumbnail_text") or ""),
        "thumbnail_url": media_url(cfg, thumb),
        "brand_name": load_brand_profile(cfg.db_path).brand_name,
        "suggested_chapters": chapters,
        "stage": idea.get("current_stage") or "",
        "ai_provider": db.get_preference(cfg.db_path, "preferred_ai_provider", "").strip().lower() or cfg.ai_provider,
    }


@router.get("/seo/{idea_id}")
def seo(idea_id: int) -> dict[str, Any]:
    return _seo_payload(get_config(), idea_id)


@router.post("/seo/{idea_id}/check")
def seo_check(idea_id: int, body: SeoFields) -> dict[str, Any]:
    """Score unsaved edits (nothing is stored)."""
    cfg = get_config()
    return _seo_review(_idea(cfg, idea_id), body.model_dump())


def _store_seo(cfg, idea: dict[str, Any], values: dict[str, str], reason: str, **extra: Any) -> str:
    from services.project_service import invalidate_if_edited_after_approval
    from services.seo_service import save_seo_package

    idea_id = int(idea["id"])
    ok, msg = save_seo_package(
        cfg.db_path, idea_id=idea_id, seo_title=values["seo_title"], seo_description=values["seo_description"],
        seo_tags=values["seo_tags"], seo_hashtags=values["seo_hashtags"], seo_chapters=values["seo_chapters"],
        seo_keywords=values["seo_keywords"], seo_pinned_comment=values["seo_pinned_comment"], **extra,
    )
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    db.save_step_draft(cfg.db_path, idea_id, "SEO", values)
    invalidate_if_edited_after_approval(cfg.db_path, idea, "SEO", reason)
    return msg


@router.put("/seo/{idea_id}")
def seo_save(idea_id: int, body: SeoFields) -> dict[str, Any]:
    """Save the edits. A saved change needs the metadata preview confirmed again (and resets an earlier Gate 2)."""
    cfg = get_config()
    idea = _idea(cfg, idea_id)
    _store_seo(cfg, idea, body.model_dump(), "SEO metadata updated")
    return {"ok": True, "message": "Saved. Confirm the preview again before Final Video Approval.", **_seo_payload(cfg, idea_id)}


class SeoGenerate(BaseModel):
    use_ai: bool = True


@router.post("/seo/{idea_id}/generate")
def seo_generate(idea_id: int, body: SeoGenerate) -> dict[str, Any]:
    """Make a full SEO package from the real script (AI, or the local rules when AI is off)."""
    from services.seo_service import generate_ai_seo_package, generate_local_seo_package, seo_extras

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    if not str(idea.get("script_draft") or "").strip():
        raise HTTPException(status_code=409, detail="Write the script first: the SEO is built from what the video says.")
    try:
        if body.use_ai:
            provider = db.get_preference(cfg.db_path, "preferred_ai_provider", "").strip().lower() or cfg.ai_provider
            pkg = generate_ai_seo_package(cfg, idea, provider_override=provider)
        else:
            pkg = generate_local_seo_package(idea)
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=f"{exc} Try again, or turn off AI to use the local rules.") from exc
    values = {
        "seo_title": pkg.selected_title, "seo_description": pkg.description, "seo_tags": pkg.tags,
        "seo_hashtags": pkg.hashtags, "seo_chapters": pkg.chapters, "seo_keywords": pkg.keywords,
        "seo_pinned_comment": pkg.pinned_comment,
    }
    extras = seo_extras(pkg)
    _store_seo(cfg, idea, values, "Generated new SEO package", title_suggestions=pkg.title_suggestions,
               seo_thumbnail_text=extras.get("seo_thumbnail_text"))
    db.clear_redo_step(cfg.db_path, idea_id, "SEO")
    return {"ok": True, "message": "New title, description, tags and hashtags are ready. Check them, then confirm.", **_seo_payload(cfg, idea_id)}


@router.post("/seo/{idea_id}/confirm")
def seo_confirm(idea_id: int, body: SeoFields) -> dict[str, Any]:
    """Save, run the checks, and mark the metadata preview as confirmed (needed before Gate 2)."""
    from services.project_service import move_project_stage
    from services.seo_service import confirm_metadata_preview

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    values = body.model_dump()
    if any(values[f] != str(idea.get(f) or "") for f in SEO_FIELDS):
        _store_seo(cfg, idea, values, "SEO metadata updated")
    ok, msg = confirm_metadata_preview(cfg.db_path, idea_id)
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    db.clear_redo_step(cfg.db_path, idea_id, "SEO")
    idea = _idea(cfg, idea_id)
    from core.workflow import get_stage_index

    if get_stage_index(idea["current_stage"]) < get_stage_index("Final Preview"):
        move_project_stage(cfg.db_path, idea_id, "Final Preview", cfg.ffmpeg_enabled)
    return {"ok": True, "message": msg, **_seo_payload(cfg, idea_id)}


# ---------------------------------------------------------------- Quality Audit


def _report(cfg, idea: dict[str, Any]) -> dict[str, Any] | None:
    rep = db.get_latest_quality_report(cfg.db_path, int(idea["id"]), audit_kind="standard")
    if not rep:
        return None
    cats = dict((rep.get("readiness_breakdown") or {}).get("categories") or {})
    payload = rep.get("optimization_payload") or {}
    checked = rep.get("created_at")
    # The video file was made again after this audit: its result may no longer be true.
    stale = False
    video = str(idea.get("video_output_path") or "")
    try:
        if checked and video and Path(video).is_file():
            made = datetime.fromtimestamp(Path(video).stat().st_mtime, tz=timezone.utc)
            when = datetime.fromisoformat(str(iso(checked)))
            stale = made > when + timedelta(seconds=5)
    except (OSError, ValueError):
        stale = False
    return {
        "score": float(rep.get("score") or 0),
        "status": str(rep.get("overall_status") or ""),
        "checked_at": iso(checked),
        "maybe_outdated": stale,
        "categories": [{"name": k, "score": float(v)} for k, v in cats.items()],
        "blocking": [str(x) for x in rep.get("blocking_issues") or []],
        "recommendations": [str(x) for x in payload.get("recommendations") or []],
        "checks": [
            {
                "check": c.get("Check", ""),
                "status": str(c.get("Status", "")).upper(),
                "details": c.get("Details", ""),
                "fix": c.get("How to fix", "") or c.get("Fix", ""),
                "category": c.get("Category", ""),
            }
            for c in rep.get("checks") or []
            if isinstance(c, dict)
        ],
    }


@router.get("/quality")
def quality_list() -> dict[str, Any]:
    cfg = get_config()
    rows = []
    for idea in db.list_video_ideas(cfg.db_path):
        if idea.get("is_archived"):
            continue
        rep = db.get_latest_quality_report(cfg.db_path, int(idea["id"]), audit_kind="standard")
        rows.append(
            {
                "project": project_summary(cfg, idea),
                "score": float(rep["score"]) if rep else None,
                "status": str(rep.get("overall_status") or "") if rep else None,
                "blocking": len(rep.get("blocking_issues") or []) if rep else 0,
                "checked_at": iso(rep.get("created_at")) if rep else None,
            }
        )
    return {"videos": rows}


@router.get("/quality/{idea_id}")
def quality_detail(idea_id: int) -> dict[str, Any]:
    cfg = get_config()
    idea = _idea(cfg, idea_id)
    return {"project": project_summary(cfg, idea), "report": _report(cfg, idea)}


@router.post("/quality/{idea_id}/run")
def quality_run(idea_id: int) -> dict[str, Any]:
    """Run the pre-publishing audit now on the real files (reads only; saves the report)."""
    from services.quality_audit_service import run_quality_audit

    cfg = get_config()
    _idea(cfg, idea_id)
    try:
        res = run_quality_audit(cfg, idea_id, save_to_db=True)
    except StudioError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    idea = _idea(cfg, idea_id)
    verdict = {"passed": "passed", "warnings": "passed with warnings", "failed": "blocked"}.get(res.overall_status, res.overall_status)
    return {
        "ok": True,
        "message": f"Audit finished: {res.score:.0f}/100, {verdict}.",
        "project": project_summary(cfg, idea),
        "report": _report(cfg, idea),
    }


# ---------------------------------------------------------------- Publishing Center


def _auth(cfg) -> dict[str, Any]:
    from services.youtube_auth import FORCE_SSL_SCOPE, get_auth_status, has_scope
    from services.youtube_client import quota_blocked_until

    st = get_auth_status(cfg)  # names and flags only, never token values
    quota = quota_blocked_until(cfg)
    connect = _task("connect")
    return {
        "connected": bool(st["authenticated"]),
        "client_secrets_found": bool(st["client_secrets_found"]),
        "captions_allowed": bool(st["authenticated"] and has_scope(cfg, FORCE_SSL_SCOPE)),
        "quota_blocked_until": iso(quota),
        "connect_task": connect,
    }


def _upload_task(idea_id: int) -> dict[str, Any] | None:
    t = _task(f"upload:{idea_id}")
    if t and t.get("started"):
        t["elapsed"] = round((t.get("finished") or time.time()) - t["started"], 1)
    return t


def _history(cfg, idea_id: int | None = None, limit: int = 25) -> list[dict[str, Any]]:
    rows = db.list_publishing_history(cfg.db_path, limit=200 if idea_id else limit)
    if idea_id:
        rows = [r for r in rows if int(r["idea_id"]) == idea_id][:limit]
    return [
        {
            "id": r["id"],
            "idea_id": r["idea_id"],
            "title": r.get("project_title") or "",
            "video_id": r.get("youtube_video_id") or "",
            "url": f"https://www.youtube.com/watch?v={r['youtube_video_id']}" if r.get("youtube_video_id") else None,
            "privacy": r.get("privacy_status") or "",
            "scheduled": r.get("scheduled_publish_at") or "",
            "thumbnail_uploaded": bool(r.get("thumbnail_uploaded")),
            "status": r.get("status") or "",
            "error": (r.get("error_message") or "")[:400],
            "at": iso(r.get("attempted_at")),
        }
        for r in rows
    ]


def _queue(cfg, idea_id: int | None = None) -> list[dict[str, Any]]:
    from services.publishing_scheduler_service import list_scheduled_publishes

    rows = list_scheduled_publishes(cfg.db_path, limit=100)
    if idea_id:
        rows = [r for r in rows if int(r["idea_id"]) == idea_id]
    return [
        {
            "id": r["id"],
            "idea_id": r["idea_id"],
            "title": r.get("project_title") or "",
            "privacy": r.get("approved_privacy") or "",
            "at": iso(r.get("target_publish_at_utc")),
            "mode": r.get("upload_mode") or "",
            "status": r.get("status") or "",
            "retries": r.get("retry_count") or 0,
            "error": (r.get("last_error") or "")[:300],
        }
        for r in rows
    ]


@router.get("/publishing")
def publishing_overview() -> dict[str, Any]:
    cfg = get_config()
    ready = []
    for idea in db.list_video_ideas(cfg.db_path):
        if idea.get("is_archived"):
            continue
        approved, _ = db.has_final_approval(cfg.db_path, int(idea["id"]))
        if approved and not db.has_completed_youtube_upload(cfg.db_path, int(idea["id"])):
            ready.append(project_summary(cfg, idea))
    return {"auth": _auth(cfg), "ready": ready, "queue": _queue(cfg), "history": _history(cfg)}


@router.get("/publishing/{idea_id}")
def publishing_detail(idea_id: int) -> dict[str, Any]:
    from services.youtube_data_service import YOUTUBE_CATEGORIES, default_category_for_studio

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    approved, info = db.has_final_approval(cfg.db_path, idea_id)
    snapshot = (info or {}).get("approved_snapshot") or {}
    video = str(idea.get("video_output_path") or "")
    thumb = selected_thumbnail_path(idea)
    uploaded = db.has_completed_youtube_upload(cfg.db_path, idea_id)
    redo = list(idea.get("redo_steps") or [])
    auth = _auth(cfg)
    checklist = [
        {"key": "approval", "label": "Final Video Approval (Gate 2)", "ok": bool(approved), "link": "/approvals"},
        {"key": "redo", "label": "No steps waiting to be redone", "ok": not redo, "detail": ", ".join(redo), "link": None},
        {"key": "preview", "label": "Video preview approved", "ok": bool(idea.get("video_preview_approved")), "link": "/approvals"},
        {"key": "metadata", "label": "Title and description confirmed", "ok": bool(idea.get("metadata_preview_approved")), "link": "/seo"},
        {"key": "video", "label": "Final MP4 exists", "ok": bool(video) and Path(video).is_file(), "link": "/production"},
        {"key": "thumbnail", "label": "Thumbnail chosen", "ok": bool(thumb) and Path(thumb).is_file(), "link": "/thumbnails"},
        {"key": "youtube", "label": "YouTube account connected", "ok": auth["connected"], "link": None},
    ]
    must = {"approval", "redo", "preview", "metadata", "video", "youtube"}
    last_fail = next((h for h in _history(cfg, idea_id) if not h["video_id"] and h["error"]), None)
    task = _upload_task(idea_id)
    return {
        "project": project_summary(cfg, idea),
        "auth": auth,
        "checklist": checklist,
        "can_publish": all(c["ok"] for c in checklist if c["key"] in must) and not uploaded and not auth["quota_blocked_until"]
        and not (task and task.get("phase") == "uploading"),
        "approved_at": iso((info or {}).get("decided_at")) if approved else None,
        "approved_privacy": str(snapshot.get("intended_privacy") or idea.get("intended_privacy") or "private"),
        "privacy": idea.get("intended_privacy") or "private",
        "made_for_kids": bool(idea.get("made_for_kids")),
        "title": idea.get("seo_title") or idea.get("title") or "",
        "description": (idea.get("seo_description") or "")[:600],
        "hashtags": idea.get("seo_hashtags") or "",
        "thumbnail_url": media_url(cfg, thumb),
        "categories": [{"id": k, "label": v} for k, v in YOUTUBE_CATEGORIES.items()],
        "default_category": default_category_for_studio(str(idea.get("category") or "AI")),
        "uploaded": (
            {"video_id": uploaded.get("youtube_video_id"), "url": f"https://www.youtube.com/watch?v={uploaded.get('youtube_video_id')}",
             "privacy": uploaded.get("privacy_status") or "", "status": uploaded.get("status") or "",
             "scheduled": uploaded.get("scheduled_publish_at") or ""}
            if uploaded else None
        ),
        "pinned_comment": idea.get("seo_pinned_comment") or "",
        "last_failure": last_fail,
        "task": task,
        "queue": _queue(cfg, idea_id),
        "history": _history(cfg, idea_id, limit=10),
    }


class UploadBody(BaseModel):
    privacy: Literal["private", "unlisted", "public"] = "private"
    category: str = Field("28", max_length=4)
    upload_thumbnail: bool = True
    upload_captions: bool = False
    reviewed: bool = False  # "I reviewed the title, video, thumbnail and visibility"
    confirm_public: bool = False


def _check_upload_body(body: UploadBody) -> None:
    from services.youtube_data_service import YOUTUBE_CATEGORIES

    if not body.reviewed:
        raise HTTPException(status_code=422, detail="Tick 'I reviewed the title, video, thumbnail and visibility' first.")
    if body.category not in YOUTUBE_CATEGORIES:
        raise HTTPException(status_code=422, detail="Unknown YouTube category.")


@router.post("/publishing/{idea_id}/upload")
def publishing_upload(idea_id: int, body: UploadBody) -> dict[str, Any]:
    """Upload now. upload_approved_video re-checks Gate 2, rights, SEO and privacy before sending anything."""
    from services.youtube_auth import FORCE_SSL_SCOPE, has_scope
    from services.youtube_data_service import upload_approved_video

    cfg = get_config()
    _idea(cfg, idea_id)
    _check_upload_body(body)
    approved, _ = db.has_final_approval(cfg.db_path, idea_id)
    if not approved:
        raise HTTPException(status_code=409, detail="Upload blocked: this video has no Final Video Approval (Gate 2).")
    if db.has_completed_youtube_upload(cfg.db_path, idea_id):
        raise HTTPException(status_code=409, detail="This video is already on YouTube.")
    if body.privacy == "public" and not body.confirm_public:
        raise HTTPException(status_code=422, detail="Confirm that you want it public (test it as private or unlisted first).")
    key = f"upload:{idea_id}"
    with _TASKS_LOCK:
        cur = _TASKS.get(key)
        if cur and cur.get("phase") == "uploading":
            raise HTTPException(status_code=409, detail="This video is already uploading.")
        _TASKS[key] = {"phase": "uploading", "progress": 0.0, "message": "", "started": time.time(), "finished": None, "result": None}
    captions = bool(body.upload_captions and has_scope(cfg, FORCE_SSL_SCOPE))

    def run() -> None:
        try:
            res = upload_approved_video(
                config=cfg, idea_id=idea_id, privacy_status=body.privacy, youtube_category_id=body.category,
                upload_thumbnail=body.upload_thumbnail, allow_public_override=(body.privacy == "public" and body.confirm_public),
                upload_captions=captions, progress_callback=lambda f: _set_task(key, progress=float(f)),
            )
            db.clear_redo_step(cfg.db_path, idea_id, "Publish")
            notes = " ".join(x for x in (res.get("captions") or "", f"Thumbnail not set: {res['thumbnail_error']}" if res.get("thumbnail_error") else "") if x)
            _set_task(key, phase="done", progress=1.0, finished=time.time(),
                      message=f"Uploaded as {res.get('privacy_status')}. {notes}".strip(),
                      result={"video_id": res.get("video_id"), "url": res.get("url"), "thumbnail_error": res.get("thumbnail_error") or ""})
        except Exception as exc:  # noqa: BLE001 - shown to the person; upload_approved_video records YouTube failures
            _set_task(key, phase="failed", finished=time.time(), message=str(exc)[:1500])

    threading.Thread(target=run, name=f"upload-{idea_id}", daemon=True).start()
    return publishing_detail(idea_id)


class ScheduleBody(UploadBody):
    publish_at_utc: datetime


@router.post("/publishing/{idea_id}/schedule")
def publishing_schedule(idea_id: int, body: ScheduleBody) -> dict[str, Any]:
    """Book a publish time. The background worker uploads it then (still only with Gate 2)."""
    from core.exceptions import WorkflowPolicyError
    from services.publishing_scheduler_service import UPLOAD_MODES, schedule_approved_publish

    cfg = get_config()
    _idea(cfg, idea_id)
    _check_upload_body(body)
    when = body.publish_at_utc if body.publish_at_utc.tzinfo else body.publish_at_utc.replace(tzinfo=timezone.utc)
    when = when.astimezone(timezone.utc)
    if when < datetime.now(timezone.utc) + timedelta(minutes=15):
        raise HTTPException(status_code=422, detail="Pick a time at least 15 minutes from now.")
    if when > datetime.now(timezone.utc) + timedelta(days=180):
        raise HTTPException(status_code=422, detail="Pick a time within the next 6 months.")
    try:
        ok, msg, _ = schedule_approved_publish(
            db_path=cfg.db_path, idea_id=idea_id, target_publish_at_utc=when, approved_privacy=body.privacy,
            upload_mode=UPLOAD_MODES[0], youtube_category_id=body.category,
        )
    except (WorkflowPolicyError, StudioError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    db.clear_redo_step(cfg.db_path, idea_id, "Publish")
    return {"ok": True, "message": msg, **publishing_detail(idea_id)}


@router.post("/publishing/schedule/{queue_id}/cancel")
def publishing_cancel(queue_id: int) -> dict[str, Any]:
    from services.publishing_scheduler_service import cancel_scheduled_publish

    cfg = get_config()
    if not cancel_scheduled_publish(cfg.db_path, queue_id):
        raise HTTPException(status_code=409, detail="Only a booked time that hasn't started uploading can be cancelled.")
    db.log_activity(cfg.db_path, "YouTube Publishing", "Scheduled Publish Cancelled", f"queue_id={queue_id}")
    return {"ok": True, "message": "Cancelled. The video stays approved; nothing was uploaded."}


@router.post("/publishing/{idea_id}/request-public")
def publishing_request_public(idea_id: int) -> dict[str, Any]:
    """The approval was for private/unlisted: ask Gate 2 again for a public release."""
    from services.project_service import request_public_publishing_approval

    cfg = get_config()
    _idea(cfg, idea_id)
    ok, msg = request_public_publishing_approval(cfg.db_path, idea_id, cfg.ffmpeg_enabled)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"ok": True, "message": msg}


class CommentBody(BaseModel):
    text: str = Field(..., min_length=2, max_length=500)


@router.post("/publishing/{idea_id}/comment")
def publishing_comment(idea_id: int, body: CommentBody) -> dict[str, Any]:
    """Post the prepared comment under your own uploaded video (YouTube's API can't pin it)."""
    from services.youtube_auth import FORCE_SSL_SCOPE, has_scope
    from services.youtube_data_service import post_comment_on_own_video

    cfg = get_config()
    _idea(cfg, idea_id)
    uploaded = db.has_completed_youtube_upload(cfg.db_path, idea_id)
    if not uploaded or not uploaded.get("youtube_video_id"):
        raise HTTPException(status_code=409, detail="Upload the video first.")
    if not has_scope(cfg, FORCE_SSL_SCOPE):
        raise HTTPException(status_code=409, detail="Allow captions & comments first (Publishing Center → YouTube account).")
    vid = str(uploaded["youtube_video_id"])
    try:
        post_comment_on_own_video(cfg, vid, body.text.strip())
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.log_activity(cfg.db_path, "YouTube Publishing", "Comment Posted", f"video_id={vid}", idea_id=idea_id)
    return {"ok": True, "message": "Posted. Now pin it in YouTube Studio → Comments → ⋮ → Pin (YouTube's API can't pin)."}


class ConnectBody(BaseModel):
    captions: bool = False


@router.post("/publishing/connect")
def publishing_connect(body: ConnectBody) -> dict[str, Any]:
    """Open Google's sign-in in this PC's browser (the same OAuth flow and encrypted token store as the classic studio)."""
    from services.youtube_auth import authenticate_desktop_app, find_client_secrets_file

    cfg = get_config()
    if find_client_secrets_file(cfg) is None:
        raise HTTPException(status_code=409, detail=f"Put your Google OAuth 'Desktop app' client_secret_*.json file in {cfg.credentials_dir.name}/ first.")
    with _TASKS_LOCK:
        cur = _TASKS.get("connect")
        if cur and cur.get("phase") == "waiting":
            raise HTTPException(status_code=409, detail="Already waiting for you to sign in in the browser.")
        _TASKS["connect"] = {"phase": "waiting", "message": "", "started": time.time(), "finished": None}

    def run() -> None:
        try:
            authenticate_desktop_app(cfg, include_captions_scope=True if body.captions else None)
            _set_task("connect", phase="done", finished=time.time(), message="YouTube connected.")
        except Exception as exc:  # noqa: BLE001
            _set_task("connect", phase="failed", finished=time.time(), message=str(exc)[:600])

    threading.Thread(target=run, name="youtube-connect", daemon=True).start()
    return {"ok": True, "message": "A Google sign-in page opened in your browser. Finish there; this page updates by itself."}


@router.post("/publishing/disconnect")
def publishing_disconnect() -> dict[str, Any]:
    from services.youtube_auth import clear_tokens

    cfg = get_config()
    clear_tokens(cfg, revoke_remote=True)
    db.log_activity(cfg.db_path, "YouTube Publishing", "Disconnected", "Cleared the saved YouTube sign-in")
    return {"ok": True, "message": "Disconnected. Uploads need you to connect again."}
