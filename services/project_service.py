"""Project workflow orchestration, validation, and SQLAlchemy persistence service."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core import database as db
from core.exceptions import StudioError
from core.logger import get_logger
from core.validators import (
    validate_approval_input,
    validate_optional_text,
    validate_scheduled_date,
    validate_score,
    validate_script_input,
    validate_seo_metadata,
    validate_topic_idea_input,
)
from core.workflow import (
    APPROVAL_GATES,
    get_active_approval_gates,
    get_next_stage,
    get_stage_index,
    normalize_stage_name,
    validate_stage_transition,
)

logger = get_logger("project_service")


def _optional_format_and_language(target_format: str, content_language: str) -> dict[str, str]:
    from core.languages import LANGUAGE_KEYS
    from core.validators import SCRIPT_FORMATS

    extra: dict[str, str] = {}
    if target_format in SCRIPT_FORMATS:
        extra["target_format"] = target_format
    if content_language in LANGUAGE_KEYS:
        extra["content_language"] = content_language
    return extra


def create_topic_project(
    db_path: Path,
    title: str,
    category: str = "AI",
    niche: str = "",
    target_audience: str = "",
    notes: str = "",
    scheduled_date: str | None = None,
    target_format: str = "",
    content_language: str = "",
) -> tuple[bool, str, int | None]:
    """Validate input and create a new VideoIdea in Topic Research.

    target_format: one of SCRIPT_FORMATS (anything else keeps the long-form default).
    content_language: a content language key (empty uses the channel default from Settings).
    """
    try:
        cleaned = validate_topic_idea_input(
            title=title,
            category=category,
            niche=niche,
            target_audience=target_audience,
            notes=notes,
            scheduled_date=scheduled_date,
        )
        idea_id = db.create_video_idea(
            db_path=db_path,
            title=str(cleaned["title"]),
            category=str(cleaned["category"] or "AI"),
            niche=str(cleaned["niche"] or ""),
            target_audience=str(cleaned["target_audience"] or ""),
            notes=str(cleaned["notes"] or ""),
            scheduled_date=cleaned["scheduled_date"],
            **_optional_format_and_language(target_format, content_language),
        )
        from services.topic_similarity_service import duplicate_warning, find_similar_topics

        similar = find_similar_topics(db_path, str(cleaned["title"]), exclude_id=idea_id)
        note = f" Heads-up: {duplicate_warning(similar)}" if similar else ""
        return True, f"Created project '{cleaned['title']}' at Research.{note}", idea_id
    except StudioError as exc:
        logger.warning("Topic creation failed validation/db", extra={"context": {"error": str(exc)}})
        return False, str(exc), None


def update_topic_research_details(
    db_path: Path,
    idea_id: int,
    title: str,
    category: str,
    target_audience: str,
    notes: str,
    competing_videos_summary: str,
    search_interest_summary: str,
    claim_warnings: str,
    relevance_score: float | None = None,
    audience_interest_score: float | None = None,
    originality_score: float | None = None,
) -> tuple[bool, str]:
    """Validate and update editable Topic Research fields and scores."""
    try:
        cleaned = validate_topic_idea_input(
            title=title,
            category=category,
            niche=category,
            target_audience=target_audience,
            notes=notes,
        )
        rel = validate_score(relevance_score, "Relevance score")
        aud = validate_score(audience_interest_score, "Audience interest score")
        orig = validate_score(originality_score, "Originality score")
        comp = (
            round((0.40 * rel) + (0.35 * aud) + (0.25 * orig), 2)
            if (rel is not None and aud is not None and orig is not None)
            else None
        )
        updated = db.update_video_idea_fields(
            db_path,
            idea_id,
            title=cleaned["title"],
            category=cleaned["category"],
            niche=cleaned["niche"],
            target_audience=cleaned["target_audience"],
            notes=cleaned["notes"],
            competing_videos_summary=validate_optional_text(
                competing_videos_summary, "Competing videos summary", max_length=4000
            ),
            search_interest_summary=validate_optional_text(
                search_interest_summary, "Search interest summary", max_length=4000
            ),
            claim_warnings=validate_optional_text(
                claim_warnings, "Misleading/unsupported claim warnings", max_length=4000
            ),
            relevance_score=rel,
            audience_interest_score=aud,
            originality_score=orig,
            composite_score=comp,
        )
        if not updated:
            return False, "Project not found."
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Research",
            action="Topic Edited",
            details=f"Updated topic '{cleaned['title']}'",
        )
        return True, "Topic research details saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def update_schedule_date(
    db_path: Path,
    idea_id: int,
    scheduled_date: str | None,
    stage_label: str,
) -> tuple[bool, str]:
    """Validate and update target publish date on a VideoIdea."""
    try:
        cleaned_date = validate_scheduled_date(scheduled_date)
        updated = db.update_video_idea_fields(db_path, idea_id, scheduled_date=cleaned_date)
        if not updated:
            return False, "Project not found."
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage=stage_label,
            action="Schedule Updated",
            details=f"Scheduled date set to {cleaned_date or 'Unset'}",
        )
        return True, "Schedule saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def compute_file_sha256(file_path: Path | None) -> str:
    """Return SHA-256 hex digest for an existing file, or empty string."""
    if not file_path or not file_path.exists() or not file_path.is_file():
        return ""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_approval_snapshot(project: dict[str, Any]) -> dict[str, Any]:
    """Capture immutable artifact and metadata snapshot at Publishing Approval."""
    video_path_str = (project.get("video_output_path") or "").strip()
    video_sha = compute_file_sha256(Path(video_path_str)) if video_path_str else ""
    sel_thumb = project.get("selected_thumbnail") or {}
    return {
        "script_id": project.get("script_id"),
        "script_version": project.get("script_version", 0),
        "video_output_path": video_path_str,
        "video_sha256": video_sha,
        "selected_thumbnail_id": sel_thumb.get("id"),
        "seo_title": (project.get("seo_title") or project.get("title") or "").strip(),
        "seo_description": (project.get("seo_description") or "").strip(),
        "seo_tags": (project.get("seo_tags") or "").strip(),
        "intended_privacy": project.get("intended_privacy", "private"),
        "target_publish_at_utc": project.get("target_publish_at_utc") or "",
    }


def invalidate_downstream_approvals(
    db_path: Path,
    idea_id: int,
    from_stage: str,
    reason: str,
) -> None:
    """Invalidate downstream approvals, cancel scheduled publishes, and persist Needs-redo steps in SQLite."""
    norm = normalize_stage_name(from_stage)
    idx = get_stage_index(norm)
    gates_to_supersede: list[str] = []
    for gate in ("Topic Approval", "Script Approval", "Publishing Approval"):
        if get_stage_index(gate) >= idx:
            gates_to_supersede.append(gate)
    if "Publishing Approval" in gates_to_supersede:
        gates_to_supersede.append("Final Approval")

    had_active_approval = any(db.has_stage_approval(db_path, idea_id, (gate,))[0] for gate in gates_to_supersede)

    if gates_to_supersede:
        db.supersede_approval_requests(db_path, idea_id, tuple(gates_to_supersede), reason=reason)

    # Cancel any queued/scheduled YouTube publishes whenever approvals/artifacts change upstream
    cancelled_schedules = 0
    if "Publishing Approval" in gates_to_supersede:
        cancelled_schedules = db.cancel_scheduled_publishes_for_idea(db_path, idea_id, reason=reason)

    project = db.get_video_idea(db_path, idea_id)
    was_preview_approved = bool(project and project.get("video_preview_approved")) if idx <= get_stage_index("Video Rendering") else False
    was_meta_approved = bool(project and project.get("metadata_preview_approved")) if idx <= get_stage_index("SEO") else False

    if project and (had_active_approval or cancelled_schedules > 0 or was_preview_approved or was_meta_approved):
        step_mapping: tuple[tuple[str, str, bool], ...] = (
            ("Script", "Script", bool(project.get("script_draft"))),
            ("Voiceover", "Voiceover", bool(project.get("voiceover_audio_path"))),
            ("Video Rendering", "Video", bool(project.get("video_output_path") or project.get("video_preview_path") or project.get("media_assets"))),
            ("Thumbnail", "Thumbnail", bool(project.get("thumbnails"))),
            ("SEO", "SEO", bool(project.get("seo_description") or project.get("metadata_preview_approved"))),
            ("Publishing Approval", "Approval", get_stage_index(project["current_stage"]) >= get_stage_index("Final Preview")),
            ("YouTube Upload", "Publish", get_stage_index(project["current_stage"]) >= get_stage_index("Publishing Approval")),
        )
        redo_to_mark = [
            step_label
            for stage_key, step_label, had_work in step_mapping
            if get_stage_index(stage_key) > idx and had_work
        ]
        if redo_to_mark:
            db.mark_redo_steps(db_path, idea_id, redo_to_mark)

    if idx <= get_stage_index("Video Rendering"):
        if project and project.get("video_id"):
            db.upsert_generated_video_notes(
                db_path=db_path,
                idea_id=idea_id,
                production_notes=project.get("video_notes", ""),
                aspect_ratio=project.get("video_aspect_ratio", "16:9"),
                resolution=project.get("video_resolution", "1280x720"),
                transition_style=project.get("video_transition", "fade"),
                background_music_path=project.get("video_music_path", ""),
                music_volume=float(project.get("video_music_volume", 0.15)),
                subtitle_path=project.get("video_subtitle_path", ""),
                preview_approved=False,
            )

    if idx <= get_stage_index("SEO"):
        db.update_video_idea_fields(db_path, idea_id, metadata_preview_approved=0)


def save_script(
    db_path: Path,
    idea_id: int,
    content: str,
    title: str = "",
    format_type: str = "Long-form (5-10m)",
    create_new_version: bool = False,
) -> tuple[bool, str]:
    """Validate and save a Script record for a VideoIdea, invalidating downstream approvals."""
    try:
        existing = db.get_video_idea(db_path, idea_id)
        script_already_approved, _ = db.has_stage_approval(db_path, idea_id, ("Script Approval",))
        should_version = create_new_version or script_already_approved or bool(
            existing and existing.get("script_status") in {"Generated (Editable)", "Approved"}
        )
        cleaned = validate_script_input(content=content, title=title, format_type=format_type)
        duration_target = "45 seconds (30-60s)" if cleaned["format_type"] == "Shorts (30-60s)" else "6-8 minutes (5-10m)"
        db.upsert_script(
            db_path=db_path,
            idea_id=idea_id,
            title=str(cleaned["title"]),
            content=str(cleaned["content"]),
            word_count=int(cleaned["word_count"]),
            format_type=str(cleaned["format_type"]),
            duration_target=duration_target,
            status="Edited",
            create_new_version=should_version,
        )
        invalidate_downstream_approvals(
            db_path, idea_id, "Script Approval", "Script content edited"
        )
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Script",
            action="Script Saved",
            details=f"Saved {cleaned['format_type']} script ({cleaned['word_count']} words)",
        )
        return True, "Script draft saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def save_voiceover_notes(
    db_path: Path,
    idea_id: int,
    direction_notes: str,
) -> tuple[bool, str]:
    """Validate and save Voiceover direction notes."""
    try:
        cleaned = validate_optional_text(direction_notes, "Voiceover notes", max_length=4000)
        db.upsert_voiceover(db_path=db_path, idea_id=idea_id, direction_notes=cleaned)
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Voiceover",
            action="Voiceover Notes Saved",
            details="Updated voiceover direction notes",
        )
        return True, "Voiceover notes saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def save_video_notes(
    db_path: Path,
    idea_id: int,
    production_notes: str,
) -> tuple[bool, str]:
    """Validate and save GeneratedVideo metadata notes while rendering remains disabled."""
    try:
        cleaned = validate_optional_text(production_notes, "Video production notes", max_length=4000)
        db.upsert_generated_video_notes(db_path=db_path, idea_id=idea_id, production_notes=cleaned)
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Video Rendering",
            action="Production Notes Saved",
            details="Saved shot list / editing notes (rendering disabled by policy)",
        )
        return True, "Production notes saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def save_thumbnail_info(
    db_path: Path,
    idea_id: int,
    concept_notes: str,
    overlay_text: str = "",
    width: int | None = None,
    height: int | None = None,
) -> tuple[bool, str]:
    """Validate and save Thumbnail metadata."""
    try:
        cleaned_notes = validate_optional_text(concept_notes, "Thumbnail notes", max_length=3000)
        cleaned_overlay = validate_optional_text(overlay_text, "Overlay text", max_length=120)
        db.upsert_thumbnail(
            db_path=db_path,
            idea_id=idea_id,
            concept_notes=cleaned_notes,
            overlay_text=cleaned_overlay,
            width=width,
            height=height,
        )
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Thumbnail",
            action="Thumbnail Saved",
            details="Updated thumbnail concept metadata",
        )
        return True, "Thumbnail metadata saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def save_seo_info(
    db_path: Path,
    idea_id: int,
    seo_title: str,
    seo_description: str,
    seo_tags: str,
) -> tuple[bool, str]:
    """Validate and save YouTube SEO metadata fields."""
    try:
        cleaned = validate_seo_metadata(
            seo_title=seo_title,
            seo_description=seo_description,
            seo_tags=seo_tags,
        )
        updated = db.update_video_idea_fields(db_path, idea_id, **cleaned)
        if not updated:
            return False, "Project not found."
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="SEO",
            action="SEO Metadata Saved",
            details="Updated SEO title, description, and tags",
        )
        return True, "SEO metadata saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def _is_script_approval_required(db_path: Path, override: bool | None = None) -> bool:
    """Script Approval is an optional third gate (off by default: Topic + Final Video approval only).

    The Settings toggle (studio preference) wins; without one, HYBRID_REQUIRE_SCRIPT_APPROVAL from .env
    decides, defaulting to off. This matches what the UI shows (it reads the same fallback).
    """
    if override is not None:
        return override
    env_default = os.getenv("HYBRID_REQUIRE_SCRIPT_APPROVAL", "false").strip().lower() in {"1", "true", "yes", "on"}
    pref = db.get_preference(db_path, "hybrid_require_script_approval", "true" if env_default else "false")
    return pref.strip().lower() not in {"0", "false", "no", "off"}


def _check_transition_prerequisites(
    db_path: Path,
    project: dict[str, Any],
    target_norm: str,
    ffmpeg_enabled: bool = False,
    require_script_approval: bool | None = None,
) -> tuple[bool, str]:
    """Enforce mandatory human approval gates and required production artifacts."""
    idea_id = int(project["id"])
    target_idx = get_stage_index(target_norm)
    script_gate_required = _is_script_approval_required(db_path, require_script_approval)

    required_gates: list[tuple[str, tuple[str, ...]]] = [
        ("Topic Approval", ("Topic Approval",)),
    ]
    if script_gate_required:
        required_gates.append(("Script Approval", ("Script Approval",)))
    required_gates.append(("Publishing Approval", ("Publishing Approval", "Final Approval")))

    for gate_name, gate_aliases in required_gates:
        gate_idx = get_stage_index(gate_name)
        if target_idx > gate_idx:
            approved, latest = db.has_stage_approval(db_path, idea_id, gate_aliases)
            if not approved:
                if latest and latest.get("decision") in {"Rejected", "Changes Requested"}:
                    return (
                        False,
                        f"Cannot advance to '{target_norm}': '{gate_name}' is marked "
                        f"'{latest['decision']}'. Approve it in Approval Center first.",
                    )
                return (
                    False,
                    f"Cannot advance to '{target_norm}': '{gate_name}' has not been approved yet. "
                    "Submit and approve it in Approval Center first.",
                )

    if target_norm == "Visuals":
        audio_str = (project.get("voiceover_audio_path") or "").strip()
        srt_str = (project.get("voiceover_subtitle_path") or "").strip()
        audio_path = Path(audio_str) if audio_str else None
        srt_path = Path(srt_str) if srt_str else None
        if not audio_path or not audio_path.exists() or audio_path.stat().st_size == 0:
            return (
                False,
                "Cannot advance to Visuals: MP3 voiceover file is missing or not linked. "
                "Generate MP3 + SRT voiceover first.",
            )
        if not srt_path or not srt_path.exists() or srt_path.stat().st_size == 0:
            return (
                False,
                "Cannot advance to Visuals: SRT subtitle file is missing or not linked. "
                "Generate MP3 + SRT voiceover first.",
            )

    if target_norm in {"Final Preview", "Publishing Approval"} and get_stage_index(project["current_stage"]) < target_idx:
        if not project.get("metadata_preview_approved"):
            return (
                False,
                f"Cannot advance to '{target_norm}': Confirm SEO Metadata Preview first.",
            )
        if not project.get("thumbnails"):
            return (
                False,
                f"Cannot advance to '{target_norm}': Generate at least one Thumbnail variation first.",
            )
        out_str = (project.get("video_output_path") or "").strip()
        out_path = Path(out_str) if out_str else None
        if not out_path or not out_path.is_file() or out_path.stat().st_size == 0:
            return (
                False,
                f"Cannot advance to '{target_norm}': there is no finished MP4 yet "
                "(an export package is not a finished video). Create the video or attach a rendered MP4 first.",
            )

    # Final Preview is the point at which all production artifacts are reviewed.
    # Do not let the convenience transition in Approval Center turn into a way to
    # skip the quality/compliance audit before asking for publishing sign-off.
    if target_norm == "Publishing Approval":
        report = db.get_latest_quality_report(db_path, idea_id)
        if report is None:
            return (
                False,
                "Cannot advance to 'Publishing Approval': run the Quality & Compliance Audit in Final Preview first.",
            )
        blockers = report.get("blocking_issues") or []
        if report.get("overall_status") == "failed" or blockers:
            detail = "; ".join(str(item) for item in blockers[:2])
            suffix = f" Fix: {detail}" if detail else ""
            return (
                False,
                "Cannot advance to 'Publishing Approval': the latest Quality & Compliance Audit has blocking issues."
                + suffix,
            )

    return True, ""


def move_project_stage(
    db_path: Path,
    idea_id: int,
    target_stage: str,
    ffmpeg_enabled: bool,
    new_status: str | None = None,
    require_script_approval: bool | None = None,
) -> tuple[bool, str]:
    """Transition a VideoIdea to a target workflow stage if allowed by policy."""
    project = db.get_video_idea(db_path, idea_id)
    if not project:
        return False, "Project not found."

    target_norm = normalize_stage_name(target_stage)
    current_stage = normalize_stage_name(project["current_stage"])
    allowed, message = validate_stage_transition(current_stage, target_norm, ffmpeg_enabled)
    if not allowed:
        logger.warning(
            "Blocked workflow transition",
            extra={"context": {"idea_id": idea_id, "from": current_stage, "to": target_norm}},
        )
        return False, message

    prereq_ok, prereq_msg = _check_transition_prerequisites(
        db_path,
        project,
        target_norm,
        ffmpeg_enabled=ffmpeg_enabled,
        require_script_approval=require_script_approval,
    )
    if not prereq_ok:
        logger.warning(
            "Blocked workflow transition (prerequisite)",
            extra={
                "context": {
                    "idea_id": idea_id,
                    "from": current_stage,
                    "to": target_norm,
                    "reason": prereq_msg,
                }
            },
        )
        return False, prereq_msg

    cur_idx = get_stage_index(current_stage)
    tgt_idx = get_stage_index(target_norm)
    if tgt_idx < cur_idx:
        invalidate_downstream_approvals(
            db_path,
            idea_id,
            target_norm,
            reason=f"Workflow rewound from {current_stage} to {target_norm}",
        )

    active_gates = get_active_approval_gates(_is_script_approval_required(db_path, require_script_approval))
    if new_status is None:
        if target_norm in APPROVAL_GATES:
            new_status = "Pending Approval"
        elif target_norm == "Video Rendering" and not ffmpeg_enabled:
            new_status = "Blocked"
        elif target_norm == "YouTube Upload":
            new_status = "Ready"
        else:
            new_status = "In Progress"

    if target_norm in active_gates or target_norm in APPROVAL_GATES:
        if target_norm in APPROVAL_GATES:
            db.create_pending_approval_request(db_path, idea_id, target_norm)

    if current_stage == target_norm and project.get("stage_status") == new_status:
        return True, f"Project is already at stage '{target_norm}' ({new_status})."

    db.update_video_idea_fields(
        db_path,
        idea_id,
        current_stage=target_norm,
        stage_status=new_status,
    )
    db.log_activity(
        db_path=db_path,
        idea_id=idea_id,
        stage=target_norm,
        action="Stage Transition",
        details=f"{current_stage} -> {target_norm} ({new_status})",
    )
    return True, message


def submit_for_approval(
    db_path: Path,
    idea_id: int,
    gate_stage: str = "Topic Approval",
    ffmpeg_enabled: bool = False,
) -> tuple[bool, str]:
    """Submit a project to an approval gate and persist a Pending ApprovalRequest."""
    norm_gate = normalize_stage_name(gate_stage)
    if norm_gate not in APPROVAL_GATES:
        return False, f"'{gate_stage}' is not a valid approval gate."
    return move_project_stage(
        db_path=db_path,
        idea_id=idea_id,
        target_stage=norm_gate,
        ffmpeg_enabled=ffmpeg_enabled,
        new_status="Pending Approval",
    )


def request_public_publishing_approval(
    db_path: Path,
    idea_id: int,
    ffmpeg_enabled: bool,
) -> tuple[bool, str]:
    """Replace a private/unlisted publishing approval with a fresh public one.

    This deliberately never publishes. It changes the requested privacy, supersedes
    the prior approval snapshot, and sends the project back to the human gate.
    """
    project = db.get_video_idea(db_path, idea_id)
    if not project:
        return False, "Project not found."
    if db.has_completed_youtube_upload(db_path, idea_id):
        return False, "This project was already uploaded; changing privacy must be done in YouTube Studio."

    db.update_video_idea_fields(db_path, idea_id, intended_privacy="public")
    ok, message = move_project_stage(
        db_path=db_path,
        idea_id=idea_id,
        target_stage="Publishing Approval",
        ffmpeg_enabled=ffmpeg_enabled,
        new_status="Pending Approval",
    )
    if ok:
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Publishing Approval",
            action="Public Visibility Reapproval Requested",
            details="Prior Publishing Approval superseded; public upload requires a fresh human approval.",
        )
        return True, "Public visibility requested. A fresh Publishing Approval is now required."
    return False, message


def save_approval_edits(
    db_path: Path,
    idea_id: int,
    gate_stage: str,
    title: str,
    notes: str,
    seo_title: str,
    seo_description: str,
    seo_tags: str,
    intended_privacy: str,
    script_draft: str = "",
    seo_hashtags: str | None = None,
    made_for_kids: bool | None = None,
    target_publish_at_utc: str | None = None,
) -> tuple[bool, str]:
    """Allow editing title, description, tags, hashtags, audience, privacy, schedule & script before approval."""
    try:
        clean_title = validate_optional_text(title, "Title", max_length=150)
        clean_notes = validate_optional_text(notes, "Notes", max_length=4000)
        seo_cleaned = validate_seo_metadata(seo_title, seo_description, seo_tags)
        privacy = intended_privacy if intended_privacy in {"private", "unlisted", "public"} else "private"
        updates: dict[str, Any] = {
            **seo_cleaned,
            "notes": clean_notes,
            "intended_privacy": privacy,
        }
        if clean_title:
            updates["title"] = clean_title
        if seo_hashtags is not None:
            updates["seo_hashtags"] = validate_optional_text(seo_hashtags, "Hashtags", max_length=300)
        if made_for_kids is not None:
            updates["made_for_kids"] = 1 if made_for_kids else 0
        if target_publish_at_utc is not None:
            cleaned_dt = validate_optional_text(target_publish_at_utc, "Target Publish Time", max_length=40)
            if cleaned_dt:
                parsed_dt = datetime.fromisoformat(cleaned_dt.replace("Z", "+00:00"))
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                updates["target_publish_at_utc"] = parsed_dt.astimezone(timezone.utc)
            else:
                updates["target_publish_at_utc"] = None
        db.update_video_idea_fields(db_path, idea_id, **updates)
        if script_draft.strip():
            existing = db.get_video_idea(db_path, idea_id)
            if not existing or script_draft.strip() != (existing.get("script_draft") or "").strip():
                sc = validate_script_input(script_draft, clean_title or seo_cleaned["seo_title"])
                db.upsert_script(
                    db_path=db_path,
                    idea_id=idea_id,
                    title=str(sc["title"]),
                    content=str(sc["content"]),
                    word_count=int(sc["word_count"]),
                    status="Edited Before Approval",
                    create_new_version=True,
                )
        db.supersede_approval_requests(
            db_path,
            idea_id,
            ("Publishing Approval", "Final Approval"),
            reason="Pre-approval metadata/script edited",
        )
        db.create_pending_approval_request(db_path, idea_id, normalize_stage_name(gate_stage))
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage=gate_stage,
            action="Edited Before Approval",
            details=f"Updated metadata/privacy ({privacy}) prior to decision",
        )
        return True, "Pre-approval edits saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def submit_approval_decision(
    db_path: Path,
    idea_id: int,
    gate_stage: str,
    decision: str,
    reviewer_notes: str,
    ffmpeg_enabled: bool,
) -> tuple[bool, str]:
    """Validate and record a human approval decision and update project stage."""
    norm_gate = normalize_stage_name(gate_stage)
    try:
        cleaned = validate_approval_input(norm_gate, decision, reviewer_notes)
    except StudioError as exc:
        return False, str(exc)

    project = db.get_video_idea(db_path, idea_id)
    if not project:
        return False, "Project not found."

    snapshot_json = ""
    if decision == "Approved" and norm_gate == "Publishing Approval":
        latest_qa = db.get_latest_quality_report(db_path, idea_id)
        if latest_qa is not None and (
            latest_qa.get("blocking_issues") or latest_qa.get("eligibility_status") == "blocked"
        ):
            blockers = "; ".join(str(b) for b in (latest_qa.get("blocking_issues") or [])[:3])
            return (
                False,
                "Publishing Approval blocked by unresolved critical quality or copyright failures"
                + (f": {blockers}" if blockers else "."),
            )
        snapshot_json = json.dumps(build_approval_snapshot(project), ensure_ascii=False)

    db.record_approval_decision(
        db_path=db_path,
        idea_id=idea_id,
        gate_stage=cleaned["gate_stage"],
        decision=cleaned["decision"],
        reviewer_notes=cleaned["reviewer_notes"],
        approved_snapshot_json=snapshot_json,
    )

    if decision == "Approved":
        if norm_gate == "Topic Approval":
            db.clear_redo_step(db_path, idea_id, "Topic")
        elif norm_gate == "Publishing Approval":
            db.clear_redo_step(db_path, idea_id, "Approval")
            db.clear_redo_step(db_path, idea_id, "Publish")
        if norm_gate == "Script Approval" and project.get("script_draft"):
            db.clear_redo_step(db_path, idea_id, "Script")
            db.upsert_script(
                db_path=db_path,
                idea_id=idea_id,
                title=project.get("title", ""),
                content=project.get("script_draft", ""),
                word_count=int(project.get("script_word_count") or 0),
                format_type=project.get("script_format", "Long-form (5-10m)"),
                status="Approved",
                create_new_version=False,
            )
        next_stage = get_next_stage(norm_gate)
        if next_stage:
            next_status = (
                "Blocked"
                if (next_stage == "Video Rendering" and not ffmpeg_enabled)
                else ("Ready" if next_stage == "YouTube Upload" else "In Progress")
            )
            db.update_video_idea_fields(
                db_path,
                idea_id,
                current_stage=next_stage,
                stage_status=next_status,
            )
            return True, f"Approved at {norm_gate}. Moved to {next_stage}."
        db.update_video_idea_fields(db_path, idea_id, stage_status="Approved")
        return True, f"Approved at {norm_gate}."

    if decision == "Changes Requested":
        db.update_video_idea_fields(db_path, idea_id, stage_status="Changes Requested")
        return True, f"Marked '{norm_gate}' as Changes Requested."

    if decision == "Rejected":
        db.update_video_idea_fields(db_path, idea_id, stage_status="Blocked")
        return True, f"Rejected at {norm_gate}."

    db.update_video_idea_fields(db_path, idea_id, stage_status="Pending Approval")
    return True, f"Updated approval status to {decision}."


def invalidate_if_edited_after_approval(
    db_path: Path,
    idea: dict[str, Any],
    edited_stage: str,
    reason: str,
) -> bool:
    """If an already-approved gate covers `edited_stage`, invalidate downstream approvals & mark redo."""
    norm = normalize_stage_name(edited_stage)
    idea_id = int(idea["id"])
    topic_ok, _ = db.has_stage_approval(db_path, idea_id, ("Topic Approval",))
    script_ok, _ = db.has_stage_approval(db_path, idea_id, ("Script Approval",))
    pub_ok, _ = db.has_stage_approval(db_path, idea_id, ("Publishing Approval", "Final Approval"))
    idx = get_stage_index(norm)

    needs_invalidation = False
    if idx <= get_stage_index("Topic Approval") and (topic_ok or script_ok or pub_ok or idea.get("video_preview_approved")):
        needs_invalidation = True
    elif idx <= get_stage_index("Script Approval") and (script_ok or pub_ok or idea.get("video_preview_approved")):
        needs_invalidation = True
    elif pub_ok or idea.get("video_preview_approved"):
        needs_invalidation = True

    if needs_invalidation:
        invalidate_downstream_approvals(db_path, idea_id, from_stage=norm, reason=reason)
        return True
    return False
