"""Project workflow orchestration, validation, and SQLAlchemy persistence service."""

from __future__ import annotations

from pathlib import Path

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
    get_next_stage,
    normalize_stage_name,
    validate_stage_transition,
)

logger = get_logger("project_service")


def create_topic_project(
    db_path: Path,
    title: str,
    category: str = "AI",
    niche: str = "",
    target_audience: str = "",
    notes: str = "",
    scheduled_date: str | None = None,
) -> tuple[bool, str, int | None]:
    """Validate input and create a new VideoIdea in Topic Research."""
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
        )
        return True, f"Created project '{cleaned['title']}' at Research.", idea_id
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


def save_script(
    db_path: Path,
    idea_id: int,
    content: str,
    title: str = "",
    format_type: str = "Long-form (5-10m)",
) -> tuple[bool, str]:
    """Validate and save a Script record for a VideoIdea."""
    try:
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


def move_project_stage(
    db_path: Path,
    idea_id: int,
    target_stage: str,
    ffmpeg_enabled: bool,
    new_status: str | None = None,
) -> tuple[bool, str]:
    """Transition a VideoIdea to a target workflow stage if allowed by policy."""
    project = db.get_video_idea(db_path, idea_id)
    if not project:
        return False, "Project not found."

    target_norm = normalize_stage_name(target_stage)
    current_stage = project["current_stage"]
    allowed, message = validate_stage_transition(current_stage, target_norm, ffmpeg_enabled)
    if not allowed:
        logger.warning(
            "Blocked workflow transition",
            extra={"context": {"idea_id": idea_id, "from": current_stage, "to": target_norm}},
        )
        return False, message

    if new_status is None:
        if target_norm in APPROVAL_GATES:
            new_status = "Pending Approval"
        elif target_norm == "Video Rendering" and not ffmpeg_enabled:
            new_status = "Blocked"
        elif target_norm == "YouTube Upload":
            new_status = "Ready"
        else:
            new_status = "In Progress"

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
) -> tuple[bool, str]:
    """Allow editing video title, description, tags, privacy, and script directly before approval."""
    try:
        clean_title = validate_optional_text(title, "Title", max_length=150)
        clean_notes = validate_optional_text(notes, "Notes", max_length=4000)
        seo_cleaned = validate_seo_metadata(seo_title, seo_description, seo_tags)
        privacy = intended_privacy if intended_privacy in {"private", "unlisted", "public"} else "private"
        updates: dict[str, str] = {
            **seo_cleaned,
            "notes": clean_notes,
            "intended_privacy": privacy,
        }
        if clean_title:
            updates["title"] = clean_title
        db.update_video_idea_fields(db_path, idea_id, **updates)
        if script_draft.strip():
            sc = validate_script_input(script_draft, clean_title or seo_cleaned["seo_title"])
            db.upsert_script(
                db_path=db_path,
                idea_id=idea_id,
                title=str(sc["title"]),
                content=str(sc["content"]),
                word_count=int(sc["word_count"]),
                status="Edited Before Approval",
            )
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

    db.record_approval_decision(
        db_path=db_path,
        idea_id=idea_id,
        gate_stage=cleaned["gate_stage"],
        decision=cleaned["decision"],
        reviewer_notes=cleaned["reviewer_notes"],
    )

    if decision == "Approved":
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
