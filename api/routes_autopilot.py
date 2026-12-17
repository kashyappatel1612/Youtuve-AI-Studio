"""Autopilot: type a topic, the studio makes the whole video, you press "Publish on YouTube".

The two approval gates stay, but they are the person's own actions instead of Approval Center visits:

* Gate 1 (Topic Approval) is recorded when the person starts Autopilot with a topic they typed.
* Gate 2 (Final Video Approval) is recorded only when they press "Publish on YouTube" after watching the
  finished video. Nothing is ever uploaded before that click.

Production runs in a background thread with the same pipeline the worker uses
(`run_automated_production_for_idea`), so every quality, copyright and render check still applies.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.common import get_config, iso, project_summary
from core import database as db
from core.languages import LANGUAGE_KEYS
from core.validators import FOCUS_CATEGORIES, SCRIPT_FORMATS

router = APIRouter(tags=["autopilot"])

DRAFT_KEY = "Autopilot"
# What the person sees, in order, and the pipeline stages that belong to each step.
STEPS: list[tuple[str, str, tuple[str, ...]]] = [
    ("script", "Script", ("Research", "Topic Approval", "Script", "Script Approval")),
    ("voice", "Voiceover", ("Voiceover",)),
    ("visuals", "Visuals", ("Visuals",)),
    ("render", "Video", ("Video Rendering",)),
    ("thumbnail", "Thumbnail", ("Thumbnail",)),
    ("seo", "Title & description", ("SEO",)),
    ("check", "Quality check", ("Final Preview",)),
]
READY_STAGES = {"Publishing Approval", "YouTube Upload", "Analytics"}

_RUNS: dict[int, dict[str, Any]] = {}
_RUNS_LOCK = threading.Lock()


def _run_state(idea_id: int) -> dict[str, Any] | None:
    with _RUNS_LOCK:
        r = _RUNS.get(idea_id)
        return dict(r) if r else None


def _set_run(idea_id: int, **kw: Any) -> None:
    with _RUNS_LOCK:
        _RUNS.setdefault(idea_id, {}).update(kw)


def _visual_modes() -> dict[str, str]:
    from api.routes_production import VISUAL_MODES

    return VISUAL_MODES


def _is_autopilot(idea: dict[str, Any]) -> bool:
    return isinstance((idea.get("step_drafts") or {}).get(DRAFT_KEY), dict)


def _step_index(stage: str) -> int:
    if stage in READY_STAGES:
        return len(STEPS)
    for i, (_, _, stages) in enumerate(STEPS):
        if stage in stages:
            return i
    return 0


def _phase(cfg, idea: dict[str, Any]) -> tuple[str, str]:
    """(phase, message): running, failed, ready, published, stopped."""
    idea_id = int(idea["id"])
    run = _run_state(idea_id)
    if db.has_completed_youtube_upload(cfg.db_path, idea_id):
        return "published", ""
    if run and run.get("phase") == "running":
        return "running", ""
    stage = str(idea.get("current_stage") or "")
    if stage in READY_STAGES and idea.get("stage_status") not in {"Blocked", "Changes Requested"}:
        return "ready", ""
    if run and run.get("phase") == "failed":
        return "failed", str(run.get("message") or "")
    from services.job_queue_service import get_running_job_for_idea

    if get_running_job_for_idea(cfg.db_path, idea_id):
        return "running", "The background worker is making this video."
    msg = str(idea.get("last_error") or "")
    if idea.get("stage_status") == "Blocked":
        return "failed", msg or f"Stopped at {stage}."
    return "stopped", msg or "Not running. The studio may have restarted while it was working; press Try again."


def _detail(cfg, idea: dict[str, Any]) -> dict[str, Any]:
    from api.routes_publish import publishing_detail

    idea_id = int(idea["id"])
    phase, message = _phase(cfg, idea)
    stage = str(idea.get("current_stage") or "")
    at = _step_index(stage)
    steps = []
    for i, (key, label, _) in enumerate(STEPS):
        if i < at or phase in {"ready", "published"}:
            state = "done"
        elif i == at:
            state = {"running": "active", "failed": "failed"}.get(phase, "waiting")
        else:
            state = "waiting"
        steps.append({"key": key, "label": label, "state": state})
    run = _run_state(idea_id) or {}
    draft = (idea.get("step_drafts") or {}).get(DRAFT_KEY) or {}
    pub = publishing_detail(idea_id) if phase in {"ready", "published"} else None
    return {
        **project_summary(cfg, idea),
        "phase": phase,
        "message": message,
        "steps": steps,
        "visual_mode": draft.get("visual_mode") or "",
        "voice_rate": draft.get("voice_rate") or "",
        "started_at": iso(run.get("started")) if run.get("started") else draft.get("started_at"),
        "seo_description": idea.get("seo_description") or "",
        "seo_hashtags": idea.get("seo_hashtags") or "",
        "publishing": (
            {
                "connected": pub["auth"]["connected"],
                "uploaded": pub["uploaded"],
                "task": pub["task"],
                "last_failure": pub["last_failure"],
                "blockers": [c["label"] for c in pub["checklist"] if not c["ok"] and c["key"] not in {"approval", "preview"}],
            }
            if pub
            else None
        ),
    }


def _rates() -> tuple[str, ...]:
    from api.routes_studio import TTS_RATES

    return TTS_RATES


def _default_rate(cfg) -> str:
    return cfg.tts_default_rate if cfg.tts_default_rate in _rates() else "+0%"


def _pipeline(cfg, idea_id: int, voice_rate: str = "") -> None:
    from services.orchestrator_service import run_automated_production_for_idea

    try:
        ok, msg = run_automated_production_for_idea(
            cfg, idea_id, require_script_approval=False, speech_rate=voice_rate or None
        )
        if not ok:
            db.update_video_idea_fields(cfg.db_path, idea_id, stage_status="Blocked", last_error=str(msg)[:1000])
        _set_run(idea_id, phase="done" if ok else "failed", message=msg, finished=time.time())
    except Exception as exc:  # noqa: BLE001 - every failure becomes a readable message on the page
        msg = str(exc) or exc.__class__.__name__
        db.update_video_idea_fields(cfg.db_path, idea_id, stage_status="Blocked", last_error=msg[:1000])
        _set_run(idea_id, phase="failed", message=msg, finished=time.time())


def _start(cfg, idea_id: int, visual_mode: str, voice_rate: str = "") -> None:
    from api.routes_production import _busy

    busy = _busy(cfg, idea_id)
    run = _run_state(idea_id)
    if busy or (run and run.get("phase") == "running"):
        raise HTTPException(status_code=409, detail=busy or "This video is already being made.")
    run_cfg = dataclasses.replace(cfg, visual_mode=visual_mode) if visual_mode else cfg
    _set_run(idea_id, phase="running", message="", started=time.time(), finished=None)
    threading.Thread(target=_pipeline, args=(run_cfg, idea_id, voice_rate), daemon=True, name=f"autopilot-{idea_id}").start()


class StartBody(BaseModel):
    topic: str = Field(min_length=3, max_length=200)
    format: str = "Shorts (30-60s)"
    language: str = ""
    category: str = "AI"
    audience: str = Field("", max_length=200)
    notes: str = Field("", max_length=2000)
    visual_mode: str = ""
    voice_rate: str = Field("", max_length=8)


@router.get("/autopilot")
def autopilot_list() -> dict[str, Any]:
    cfg = get_config()
    runs = [
        _detail(cfg, i) for i in db.list_video_ideas(cfg.db_path)
        if _is_autopilot(i) and not i.get("is_archived")
    ]
    runs.sort(key=lambda r: r["created_at"] or "", reverse=True)
    return {
        "runs": runs[:30],
        "visual_modes": [{"key": k, "label": v} for k, v in _visual_modes().items()],
        "default_visual_mode": cfg.visual_mode,
        "voice_rates": list(_rates()),
        "default_voice_rate": _default_rate(cfg),
        "rendering_on": bool(cfg.ffmpeg_enabled),
    }


@router.post("/autopilot", status_code=201)
def autopilot_start(body: StartBody) -> dict[str, Any]:
    """Create the video, record Topic Approval (the person chose this topic) and start making it."""
    from services.project_service import create_topic_project, submit_approval_decision, submit_for_approval

    cfg = get_config()
    if body.category not in FOCUS_CATEGORIES:
        raise HTTPException(status_code=422, detail=f"Category must be one of: {', '.join(FOCUS_CATEGORIES)}.")
    if body.format not in SCRIPT_FORMATS:
        raise HTTPException(status_code=422, detail="Format must be Short or Long-form.")
    if body.language and body.language not in LANGUAGE_KEYS:
        raise HTTPException(status_code=422, detail="Unknown language.")
    if body.visual_mode and body.visual_mode not in _visual_modes():
        raise HTTPException(status_code=422, detail="Choose one of the listed visual styles.")
    if body.voice_rate and body.voice_rate not in _rates():
        raise HTTPException(status_code=422, detail="Choose one of the listed voiceover speeds.")
    voice_rate = body.voice_rate or _default_rate(cfg)
    if not cfg.ffmpeg_enabled:
        raise HTTPException(
            status_code=409,
            detail="Video rendering is turned off (FFMPEG_ENABLED=false), so Autopilot can't make the video. Turn it on in Settings.",
        )
    ok, msg, idea_id = create_topic_project(
        db_path=cfg.db_path,
        title=body.topic.strip(),
        category=body.category,
        target_audience=body.audience.strip(),
        notes=body.notes.strip(),
        target_format=body.format,
        content_language=body.language,
    )
    if not ok or idea_id is None:
        raise HTTPException(status_code=422, detail=msg or "Could not create the video.")
    db.save_step_draft(
        cfg.db_path, idea_id, DRAFT_KEY,
        {"started_at": datetime.now(timezone.utc).isoformat(), "visual_mode": body.visual_mode or cfg.visual_mode,
         "voice_rate": voice_rate},
    )
    ok_gate, gate_msg = submit_for_approval(cfg.db_path, idea_id, "Topic Approval", cfg.ffmpeg_enabled)
    if ok_gate:
        ok_gate, gate_msg = submit_approval_decision(
            db_path=cfg.db_path, idea_id=idea_id, gate_stage="Topic Approval", decision="Approved",
            reviewer_notes="Approved by the creator by typing this topic into Autopilot.",
            ffmpeg_enabled=cfg.ffmpeg_enabled,
        )
    if not ok_gate:
        raise HTTPException(status_code=409, detail=f"Created video #{idea_id}, but couldn't record the topic approval: {gate_msg}")
    db.log_activity(cfg.db_path, "Autopilot", "Autopilot Started", f"#{idea_id} {body.topic.strip()}", idea_id=idea_id)
    _start(cfg, idea_id, body.visual_mode, voice_rate)
    return _detail(cfg, db.get_video_idea(cfg.db_path, idea_id) or {"id": idea_id})


def _autopilot_idea(cfg, idea_id: int) -> dict[str, Any]:
    idea = db.get_video_idea(cfg.db_path, idea_id)
    if not idea or not _is_autopilot(idea):
        raise HTTPException(status_code=404, detail="Not an Autopilot video.")
    return idea


@router.get("/autopilot/{idea_id}")
def autopilot_get(idea_id: int) -> dict[str, Any]:
    cfg = get_config()
    return _detail(cfg, _autopilot_idea(cfg, idea_id))


@router.post("/autopilot/{idea_id}/retry")
def autopilot_retry(idea_id: int) -> dict[str, Any]:
    """Continue from the step that stopped (finished steps are kept)."""
    cfg = get_config()
    idea = _autopilot_idea(cfg, idea_id)
    phase, _ = _phase(cfg, idea)
    if phase in {"running", "ready", "published"}:
        raise HTTPException(status_code=409, detail="This video isn't stopped.")
    db.update_video_idea_fields(cfg.db_path, idea_id, stage_status="In Progress", last_error="")
    draft = (idea.get("step_drafts") or {}).get(DRAFT_KEY) or {}
    mode = str(draft.get("visual_mode") or "")
    rate = str(draft.get("voice_rate") or "")
    _start(cfg, idea_id, mode if mode in _visual_modes() else "", rate if rate in _rates() else "")
    return _detail(cfg, db.get_video_idea(cfg.db_path, idea_id) or idea)


class PublishBody(BaseModel):
    privacy: Literal["private", "unlisted", "public"] = "private"


@router.post("/autopilot/{idea_id}/publish")
def autopilot_publish(idea_id: int, body: PublishBody) -> dict[str, Any]:
    """The person pressed "Publish on YouTube" with a visibility chosen: that click is the final approval.

    The approval is recorded fresh on every click, after the chosen visibility is saved, so the approval
    snapshot always matches what is uploaded (private, unlisted or public) with no second question.
    """
    from api.routes_publish import UploadBody, publishing_upload
    from services.project_service import move_project_stage, submit_approval_decision
    from services.youtube_data_service import default_category_for_studio

    cfg = get_config()
    idea = _autopilot_idea(cfg, idea_id)
    phase, _ = _phase(cfg, idea)
    if phase != "ready":
        raise HTTPException(status_code=409, detail="The video isn't finished yet." if phase != "published" else "Already on YouTube.")
    video = str(idea.get("video_output_path") or "")
    if not video or not Path(video).is_file():
        raise HTTPException(status_code=409, detail="The finished MP4 is missing. Press Try again to make it again.")
    # Save the visibility first: the approval snapshot records it.
    db.update_video_idea_fields(cfg.db_path, idea_id, intended_privacy=body.privacy)
    if (db.get_video_idea(cfg.db_path, idea_id) or {}).get("current_stage") != "Publishing Approval":
        move_project_stage(cfg.db_path, idea_id, "Publishing Approval", cfg.ffmpeg_enabled)
    ok, msg = submit_approval_decision(
        db_path=cfg.db_path, idea_id=idea_id, gate_stage="Publishing Approval", decision="Approved",
        reviewer_notes=f"Approved by the creator by pressing Publish on YouTube ({body.privacy}) after watching the finished video.",
        ffmpeg_enabled=cfg.ffmpeg_enabled,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    publishing_upload(
        idea_id,
        UploadBody(
            privacy=body.privacy,
            category=default_category_for_studio(str(idea.get("category") or "AI")),
            upload_thumbnail=True,
            reviewed=True,
            confirm_public=body.privacy == "public",
        ),
    )
    return _detail(cfg, db.get_video_idea(cfg.db_path, idea_id) or idea)
