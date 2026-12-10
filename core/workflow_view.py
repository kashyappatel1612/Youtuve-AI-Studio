"""View-model helpers mapping internal 13 stages cleanly onto 8 workspace steps and 4 Home status groups."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core import database as db
from core.workflow import get_stage_index, normalize_stage_name

WORKSPACE_STEPS: tuple[dict[str, str], ...] = (
    {"key": "Topic", "label": "1. Topic", "legacy_page": "Topic Research"},
    {"key": "Script", "label": "2. Script", "legacy_page": "Script Studio"},
    {"key": "Voiceover", "label": "3. Voiceover", "legacy_page": "Voiceover Studio"},
    {"key": "Video", "label": "4. Video", "legacy_page": "Video Production"},
    {"key": "Thumbnail", "label": "5. Thumbnail", "legacy_page": "Thumbnail Studio"},
    {"key": "SEO", "label": "6. SEO", "legacy_page": "SEO Studio"},
    {"key": "Approval", "label": "7. Approval", "legacy_page": "Approval Center"},
    {"key": "Publish", "label": "8. Publish", "legacy_page": "YouTube Publishing"},
)

HOME_BUCKETS: tuple[str, ...] = ("Idea", "In production", "Ready", "Published")


@dataclass(frozen=True)
class StepState:
    """Visual state of a single step in the 8-step workspace."""

    key: str
    label: str
    legacy_page: str
    status: str  # done | current | redo | locked | issue
    approval_note: str = ""


def stage_to_workspace_step(current_stage: str) -> str:
    """Map an internal 13-stage workflow name to one of the 8 user-facing steps."""
    norm = normalize_stage_name(current_stage)
    mapping = {
        "Research": "Topic",
        "Topic Approval": "Topic",
        "Script": "Script",
        "Script Approval": "Script",
        "Voiceover": "Voiceover",
        "Visuals": "Video",
        "Video Rendering": "Video",
        "Thumbnail": "Thumbnail",
        "SEO": "SEO",
        "Final Preview": "Approval",
        "Publishing Approval": "Approval",
        "YouTube Upload": "Publish",
        "Analytics": "Publish",
    }
    return mapping.get(norm, "Topic")


def get_four_approval_checks(db_path: Path, idea: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return status of all 4 distinct approval checks and where each appears in the 8 steps."""
    idea_id = int(idea["id"])
    topic_ok, topic_row = db.has_stage_approval(db_path, idea_id, ("Topic Approval",))
    script_ok, script_row = db.has_stage_approval(db_path, idea_id, ("Script Approval",))
    preview_ok = bool(idea.get("video_preview_approved"))
    pub_ok, pub_row = db.has_stage_approval(db_path, idea_id, ("Publishing Approval", "Final Approval"))

    return {
        "topic": {
            "label": "Topic Approval",
            "step": "Topic",
            "approved": bool(topic_ok),
            "decision": (topic_row or {}).get("decision", "Pending"),
        },
        "script": {
            "label": "Script Approval",
            "step": "Script",
            "approved": bool(script_ok),
            "decision": (script_row or {}).get("decision", "Not requested"),
        },
        "preview": {
            "label": "Final Preview Approval",
            "step": "Approval",
            "approved": bool(preview_ok),
            "decision": "Approved" if preview_ok else "Pending",
        },
        "publishing": {
            "label": "Publishing Approval",
            "step": "Approval",
            "approved": bool(pub_ok),
            "decision": (pub_row or {}).get("decision", "Pending"),
        },
    }


def get_workspace_step_states(db_path: Path, idea: dict[str, Any]) -> list[StepState]:
    """Compute done / current / redo / locked / issue states across the 8 workspace steps."""
    norm_stage = normalize_stage_name(str(idea.get("current_stage") or "Research"))
    stage_status = str(idea.get("stage_status") or "In Progress")
    current_step_key = stage_to_workspace_step(norm_stage)
    current_step_idx = next(
        (i for i, s in enumerate(WORKSPACE_STEPS) if s["key"] == current_step_key),
        0,
    )
    redo_set = {str(x).strip().lower() for x in (idea.get("redo_steps") or [])}
    approvals = get_four_approval_checks(db_path, idea)

    note_by_step = {
        "Topic": "Topic check: Approved" if approvals["topic"]["approved"] else "Topic check: Needed",
        "Script": "Script check: Approved" if approvals["script"]["approved"] else "Script check: Optional / Draft",
        "Approval": (
            "Preview + Publishing: Approved"
            if (approvals["preview"]["approved"] and approvals["publishing"]["approved"])
            else "Final Preview & Publishing checks"
        ),
    }

    has_issue = stage_status in {"Failed", "Blocked", "Changes Requested"}
    is_published = norm_stage == "Analytics" or (db.has_completed_youtube_upload(db_path, int(idea["id"])) is not None)
    states: list[StepState] = []
    for idx, step in enumerate(WORKSPACE_STEPS):
        key = step["key"]
        if key.lower() in redo_set:
            st_val = "redo"
        elif is_published and not redo_set:
            st_val = "done"
        elif idx == current_step_idx:
            st_val = "issue" if has_issue else "current"
        elif idx < current_step_idx:
            st_val = "done"
        else:
            st_val = "locked"
        states.append(
            StepState(
                key=key,
                label=step["label"],
                legacy_page=step["legacy_page"],
                status=st_val,
                approval_note=note_by_step.get(key, ""),
            )
        )
    return states


def get_home_bucket(db_path: Path, idea: dict[str, Any]) -> str:
    """Group a VideoIdea cleanly into Idea, In production, Ready, or Published."""
    norm = normalize_stage_name(str(idea.get("current_stage") or "Research"))
    status = str(idea.get("stage_status") or "")
    idea_id = int(idea["id"])
    redo_steps = list(idea.get("redo_steps") or [])

    uploaded = db.has_completed_youtube_upload(db_path, idea_id)
    if norm == "Analytics" or (norm == "YouTube Upload" and ("Uploaded" in status or uploaded is not None)):
        return "Published"

    pub_ok, _ = db.has_stage_approval(db_path, idea_id, ("Publishing Approval", "Final Approval"))
    if pub_ok and not redo_steps and norm in {"Publishing Approval", "YouTube Upload"}:
        return "Ready"

    stage_idx = get_stage_index(norm)
    if stage_idx <= get_stage_index("Topic Approval"):
        return "Idea"

    return "In production"


def get_action_item_for_video(db_path: Path, idea: dict[str, Any]) -> dict[str, Any] | None:
    """Return prioritized action card metadata if this video needs user action right now."""
    norm = normalize_stage_name(str(idea.get("current_stage") or "Research"))
    status = str(idea.get("stage_status") or "")
    redo_steps = list(idea.get("redo_steps") or [])
    idea_id = int(idea["id"])
    page_by_step = {s["key"]: s["legacy_page"] for s in WORKSPACE_STEPS}

    if redo_steps:
        first_redo = redo_steps[0]
        return {
            "priority": 1,
            "reason": f"Needs redo after earlier edit ({', '.join(redo_steps)})",
            "step_key": first_redo,
            "legacy_page": page_by_step.get(first_redo, "Video Production"),
            "cta_label": f"Redo {first_redo}",
            "badge_kind": "warn",
        }

    if status in {"Failed", "Blocked", "Changes Requested"}:
        step_key = stage_to_workspace_step(norm)
        return {
            "priority": 1,
            "reason": f"{status} at {step_key}" + (f" — {idea['last_error'][:90]}" if idea.get("last_error") else ""),
            "step_key": step_key,
            "legacy_page": page_by_step.get(step_key, "Video Production"),
            "cta_label": f"Fix {step_key}",
            "badge_kind": "blocked" if status in {"Failed", "Blocked"} else "warn",
        }

    if norm == "Topic Approval":
        return {
            "priority": 2,
            "reason": "Waiting for Topic Approval before writing & production",
            "step_key": "Approval",
            "legacy_page": "Approval Center",
            "cta_label": "Approve topic",
            "badge_kind": "warn",
        }

    if norm == "Script Approval" and status == "Pending Approval":
        return {
            "priority": 2,
            "reason": "Waiting for Script Approval",
            "step_key": "Approval",
            "legacy_page": "Approval Center",
            "cta_label": "Review script",
            "badge_kind": "warn",
        }

    if norm in {"Final Preview", "Publishing Approval"}:
        return {
            "priority": 2,
            "reason": "Waiting for Final Preview & Publishing Approval",
            "step_key": "Approval",
            "legacy_page": "Approval Center",
            "cta_label": "Review & approve",
            "badge_kind": "warn",
        }

    pub_ok, _ = db.has_stage_approval(db_path, idea_id, ("Publishing Approval", "Final Approval"))
    uploaded = db.has_completed_youtube_upload(db_path, idea_id)
    if pub_ok and not uploaded and norm == "YouTube Upload" and "Uploaded" not in status:
        return {
            "priority": 3,
            "reason": "Approved and ready to upload to YouTube",
            "step_key": "Publish",
            "legacy_page": "YouTube Publishing",
            "cta_label": "Publish now",
            "badge_kind": "ok",
        }

    return None


def is_short_video(idea: dict[str, Any]) -> bool:
    fmt = str(idea.get("script_format") or idea.get("target_format") or "").lower()
    return "short" in fmt or idea.get("video_aspect_ratio") == "9:16"
