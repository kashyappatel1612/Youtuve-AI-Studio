"""Approval Center routes: the two gates (Topic Approval, Final Video Approval), decisions, history.

Every decision goes through services.project_service.submit_approval_decision, the same function the
classic studio uses, so the rules (quality blocks, snapshots, stage moves) stay in one place.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.common import get_config, iso, media_url, project_summary
from core import database as db
from core.exceptions import StudioError
from core.workflow import APPROVAL_GATES

router = APIRouter()

GATE_LABELS = {
    "Topic Approval": "Topic Approval",
    "Script Approval": "Script Approval (optional)",
    "Publishing Approval": "Final Video Approval",
}
GATE_NUMBER = {"Topic Approval": 1, "Script Approval": None, "Publishing Approval": 2}
# What the person picks in the UI -> the database's stage name.
GATE_KEYS = {"topic": "Topic Approval", "script": "Script Approval", "final": "Publishing Approval"}
GATE_KEY_OF = {v: k for k, v in GATE_KEYS.items()}


def _quality(cfg, idea_id: int) -> dict[str, Any] | None:
    rep = db.get_latest_quality_report(cfg.db_path, idea_id)
    if not rep:
        return None
    payload = rep.get("optimization_payload") or {}
    return {
        "score": rep.get("score"),
        "status": rep.get("overall_status") or "",
        "blocking": list(rep.get("blocking_issues") or [])[:6],
        "recommendations": list(payload.get("recommendations") or [])[:6],
        "checked_at": iso(rep.get("created_at")),
    }


def _review_item(cfg, idea: dict[str, Any], gate: str, request: dict[str, Any] | None) -> dict[str, Any]:
    """Everything the reviewer needs to decide, for one video at one gate."""
    audio = str(idea.get("voiceover_audio_path") or "")
    references = idea.get("research_references") or []
    return {
        "gate": GATE_KEY_OF.get(gate, gate),
        "gate_label": GATE_LABELS.get(gate, gate),
        "gate_number": GATE_NUMBER.get(gate),
        "request_id": request["id"] if request else None,
        "requested_at": iso(request["requested_at"]) if request else None,
        "project": project_summary(cfg, idea),
        "details": {
            "notes": idea.get("notes") or "",
            "target_audience": idea.get("target_audience") or "",
            "composite_score": idea.get("composite_score"),
            "scoring_rationale": idea.get("scoring_rationale") or "",
            "claim_warnings": idea.get("claim_warnings") or "",
            "competing_videos_summary": idea.get("competing_videos_summary") or "",
            "references": [
                {"source": r.get("source_name") or "", "title": r.get("title") or "", "url": r.get("url") or ""}
                for r in references[:8]
            ],
            "seo_title": idea.get("seo_title") or "",
            "seo_description": (idea.get("seo_description") or "")[:1500],
            "seo_hashtags": idea.get("seo_hashtags") or "",
            "privacy": idea.get("intended_privacy") or "private",
            "made_for_kids": bool(idea.get("made_for_kids")),
            "scheduled_utc": iso(idea.get("target_publish_at_utc")),
            "script_excerpt": (idea.get("script_draft") or "")[:1200],
            "audio_url": media_url(cfg, audio) if audio and Path(audio).is_file() else None,
        },
        "quality": _quality(cfg, int(idea["id"])) if gate == "Publishing Approval" else None,
    }


@router.get("/approvals")
def approvals() -> dict[str, Any]:
    from services.project_service import _is_script_approval_required

    cfg = get_config()
    ideas = [i for i in db.list_video_ideas(cfg.db_path) if not i.get("is_archived")]
    by_id = {int(i["id"]): i for i in ideas}

    queue: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for req in db.list_pending_approval_requests(cfg.db_path, limit=100):
        idea = by_id.get(int(req["idea_id"]))
        pair = (int(req["idea_id"]), req["gate_stage"])
        if idea is None or pair in seen:
            continue
        seen.add(pair)
        queue.append(_review_item(cfg, idea, req["gate_stage"], req))
    for idea in ideas:  # videos sitting at a gate without a request row (older data)
        pair = (int(idea["id"]), str(idea.get("current_stage")))
        if pair[1] in APPROVAL_GATES and pair not in seen:
            seen.add(pair)
            queue.append(_review_item(cfg, idea, pair[1], None))

    # Finished videos waiting to be sent to Gate 2, and older videos that never had Gate 1.
    ready_for_final = [
        project_summary(cfg, i) for i in ideas if i.get("current_stage") == "Final Preview"
    ]
    needs_topic: list[dict[str, Any]] = []
    for idea in ideas:
        iid = int(idea["id"])
        if (iid, "Topic Approval") in seen or idea.get("current_stage") == "Topic Approval":
            continue
        ok, latest = db.has_stage_approval(cfg.db_path, iid, ("Topic Approval",))
        if not ok:
            item = project_summary(cfg, idea)
            item["topic_decision"] = (latest or {}).get("decision") or "Not submitted"
            needs_topic.append(item)

    history = [
        {
            "id": h["id"],
            "idea_id": h["idea_id"],
            "title": h["project_title"],
            "gate": GATE_KEY_OF.get(h["gate_stage"], h["gate_stage"]),
            "gate_label": GATE_LABELS.get(h["gate_stage"], h["gate_stage"]),
            "decision": h["decision"],
            "notes": h["reviewer_notes"] or "",
            "at": iso(h["decided_at"]),
        }
        for h in db.list_approval_requests(cfg.db_path, limit=60)
    ]
    order = {"final": 0, "topic": 1, "script": 2}
    queue.sort(key=lambda q: (order.get(q["gate"], 3), q["requested_at"] or ""))
    return {
        "pending": queue,
        "ready_for_final": ready_for_final,
        "needs_topic": needs_topic,
        "history": history,
        "script_gate_required": _is_script_approval_required(cfg.db_path),
    }


class Schedule(BaseModel):
    publish_at_utc: datetime
    mode: Literal["youtube_schedule_publishAt", "upload_at_time"] = "youtube_schedule_publishAt"


class Decision(BaseModel):
    gate: Literal["topic", "script", "final"]
    decision: Literal["Approved", "Changes Requested", "Rejected"]
    notes: str = Field("", max_length=2000)
    schedule: Schedule | None = None


def _require_idea(cfg, idea_id: int) -> dict[str, Any]:
    idea = db.get_video_idea(cfg.db_path, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Video not found.")
    return idea


@router.post("/approvals/{idea_id}/decision")
def decide(idea_id: int, body: Decision) -> dict[str, Any]:
    """Record the person's decision. Production after Gate 1 and scheduling after Gate 2 follow it."""
    from services.project_service import submit_approval_decision

    cfg = get_config()
    idea = _require_idea(cfg, idea_id)
    gate = GATE_KEYS[body.gate]
    if body.schedule and (gate != "Publishing Approval" or body.decision != "Approved"):
        raise HTTPException(status_code=422, detail="A publish time can only be set when approving the final video.")
    if body.schedule and body.schedule.publish_at_utc.astimezone(timezone.utc) <= datetime.now(timezone.utc):
        raise HTTPException(status_code=422, detail="Choose a publish time in the future.")

    ok, msg = submit_approval_decision(
        db_path=cfg.db_path,
        idea_id=idea_id,
        gate_stage=gate,
        decision=body.decision,
        reviewer_notes=body.notes,
        ffmpeg_enabled=cfg.ffmpeg_enabled,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=msg)

    messages = [msg]
    production_queued = False
    if body.decision == "Approved" and gate == "Topic Approval":
        from services.scheduler_service import queue_production_after_topic_approval

        production_queued, prod_msg = queue_production_after_topic_approval(cfg, idea_id)
        messages.append(prod_msg)
    if body.decision == "Approved" and gate == "Publishing Approval" and body.schedule:
        from services.publishing_scheduler_service import schedule_approved_publish

        try:
            _, smsg, _ = schedule_approved_publish(
                db_path=cfg.db_path,
                idea_id=idea_id,
                target_publish_at_utc=body.schedule.publish_at_utc.astimezone(timezone.utc),
                approved_privacy=idea.get("intended_privacy") or "private",
                upload_mode=body.schedule.mode,
            )
            messages.append(smsg)
        except StudioError as exc:
            messages.append(f"Approved, but the publish time wasn't saved: {exc}")
    return {
        "ok": True,
        "message": " ".join(m for m in messages if m),
        "production_queued": production_queued,
        "project": project_summary(cfg, _require_idea(cfg, idea_id)),
    }


class SubmitGate(BaseModel):
    gate: Literal["topic", "script", "final"]


@router.post("/approvals/{idea_id}/submit")
def submit(idea_id: int, body: SubmitGate) -> dict[str, Any]:
    """Send a video to a gate (for example an older video that never had Topic Approval)."""
    from services.project_service import move_project_stage, submit_for_approval

    cfg = get_config()
    _require_idea(cfg, idea_id)
    gate = GATE_KEYS[body.gate]
    if gate == "Publishing Approval":
        ok, msg = move_project_stage(cfg.db_path, idea_id, "Publishing Approval", cfg.ffmpeg_enabled)
    else:
        ok, msg = submit_for_approval(cfg.db_path, idea_id, gate, cfg.ffmpeg_enabled)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"ok": True, "message": msg}


@router.post("/approvals/{idea_id}/quality-audit")
def quality_audit(idea_id: int) -> dict[str, Any]:
    """Run the pre-publishing audit now (reads the real files; can take a little while)."""
    from services.quality_audit_service import run_quality_audit

    cfg = get_config()
    _require_idea(cfg, idea_id)
    try:
        result = run_quality_audit(cfg, idea_id, save_to_db=True)
    except StudioError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "ok": True,
        "message": f"Quality score {result.score:.0f}/100 ({result.overall_status}).",
        "quality": _quality(cfg, idea_id),
    }


class Edits(BaseModel):
    gate: Literal["topic", "script", "final"]
    title: str = Field(..., min_length=3, max_length=200)
    notes: str = Field("", max_length=4000)
    seo_title: str = Field("", max_length=100)
    seo_description: str = Field("", max_length=5000)
    seo_hashtags: str = Field("", max_length=300)
    privacy: Literal["private", "unlisted", "public"] = "private"
    made_for_kids: bool = False


@router.post("/approvals/{idea_id}/edits")
def save_edits(idea_id: int, body: Edits) -> dict[str, Any]:
    """Fix the title, description, hashtags or privacy before deciding."""
    from services.project_service import save_approval_edits

    cfg = get_config()
    idea = _require_idea(cfg, idea_id)
    ok, msg = save_approval_edits(
        db_path=cfg.db_path,
        idea_id=idea_id,
        gate_stage=GATE_KEYS[body.gate],
        title=body.title,
        notes=body.notes,
        seo_title=body.seo_title or body.title,
        seo_description=body.seo_description,
        seo_tags=idea.get("seo_tags") or "",
        intended_privacy=body.privacy,
        script_draft=idea.get("script_draft") or "",
        seo_hashtags=body.seo_hashtags,
        made_for_kids=body.made_for_kids,
    )
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": True, "message": msg}
