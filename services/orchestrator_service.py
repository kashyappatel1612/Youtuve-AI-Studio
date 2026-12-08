"""Workflow orchestration, retry handling, notifications, and approval-safe automation."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

from PIL import Image, ImageDraw

from config.settings import AppConfig
from core import database as db
from core.exceptions import (
    AIProviderError,
    StudioError,
    TTSProviderError,
    WorkflowPolicyError,
)
from core.logger import get_logger
from services.ai_providers import AIProvider
from services.asset_service import save_uploaded_authorized_asset
from services.project_service import move_project_stage
from services.seo_service import (
    confirm_metadata_preview,
    generate_ai_seo_package,
    generate_local_seo_package,
    save_seo_package,
)
from services.thumbnail_service import create_thumbnail_variations
from services.tts_providers import TTSProvider
from services.video_production_service import (
    approve_production_preview,
    render_video_artifact,
    save_production_plan,
)
from services.voiceover_service import generate_project_voiceover

logger = get_logger("orchestrator")

T = TypeVar("T")


def run_step_with_retries(
    config: AppConfig,
    idea_id: int,
    stage: str,
    step_name: str,
    fn: Callable[[], T],
    max_retries: int = 2,
    retry_delay_sec: float = 0.5,
) -> T:
    """Execute a workflow step with retry tracking, status updates, and audit logging."""
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 2):
        try:
            result = fn()
            db.update_video_idea_fields(config.db_path, idea_id, retry_count=attempt - 1, last_error="")
            return result
        except (AIProviderError, TTSProviderError, OSError) as exc:
            last_exc = exc
            db.update_video_idea_fields(
                config.db_path,
                idea_id,
                stage_status="Retrying" if attempt <= max_retries else "Failed",
                retry_count=attempt,
                last_error=str(exc),
            )
            db.log_activity(
                db_path=config.db_path,
                idea_id=idea_id,
                stage=stage,
                action=f"{step_name} Retry {attempt}",
                details=str(exc),
            )
            logger.warning(
                "Workflow step transient failure",
                extra={"context": {"idea_id": idea_id, "stage": stage, "attempt": attempt, "error": str(exc)}},
            )
            if attempt <= max_retries:
                time.sleep(retry_delay_sec * attempt)
                continue
            db.create_notification(
                db_path=config.db_path,
                idea_id=idea_id,
                level="warning",
                title=f"Step Failed: {step_name}",
                message=f"Project #{idea_id} failed at {stage} after {attempt} attempt(s): {exc}",
            )
            raise
    assert last_exc is not None
    raise last_exc


def _create_default_original_scene_visual(config: AppConfig, idea: dict[str, Any]) -> None:
    """Generate a clean original branded visual card in content/assets/ when none exist yet."""
    is_shorts = idea.get("script_format") == "Shorts (30-60s)"
    w, h = (1080, 1920) if is_shorts else (1280, 720)
    img = Image.new("RGB", (w, h), (18, 28, 48))
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, w - 40, h - 40], outline=(245, 158, 11), width=6)
    tmp_path = config.assets_dir / f"_gen_scene_{idea['id']}.png"
    tmp_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(tmp_path, format="PNG")
    raw = tmp_path.read_bytes()
    tmp_path.unlink(missing_ok=True)

    save_uploaded_authorized_asset(
        config=config,
        idea_id=int(idea["id"]),
        filename=f"original_scene_{idea['id']}.png",
        raw_bytes=raw,
        asset_type="image",
        license_status="Original Creation",
        rights_notes="Studio-generated original background visual",
        scene_number=1,
    )


def create_weekly_plan_slot(
    config: AppConfig,
    week_start_date: str,
    category: str,
    topic_seed: str,
    target_format: str = "Long-form (5-10m)",
    intended_privacy: str = "private",
    auto_produce: bool = True,
    notes: str = "",
) -> tuple[bool, str, int | None]:
    """Create a weekly content plan entry and log to the audit trail."""
    if not topic_seed.strip():
        return False, "Topic seed is required for weekly planning.", None
    plan_id = db.create_weekly_plan(
        db_path=config.db_path,
        week_start_date=week_start_date,
        category=category,
        topic_seed=topic_seed.strip(),
        target_format=target_format,
        intended_privacy=intended_privacy if intended_privacy in {"private", "unlisted", "public"} else "private",
        auto_produce=auto_produce,
        notes=notes.strip(),
    )
    db.log_activity(
        db_path=config.db_path,
        stage="Research",
        action="Weekly Plan Added",
        details=f"Week {week_start_date}: {topic_seed.strip()} ({category}, {target_format})",
    )
    return True, f"Added weekly plan slot #{plan_id}.", plan_id


def queue_weekly_plan_for_approval(config: AppConfig, plan_id: int) -> tuple[bool, str, int | None]:
    """Create a VideoIdea from a WeeklyContentPlan and send it to Topic Approval (never skips approval)."""
    plans = db.list_weekly_plans(config.db_path, limit=100)
    plan = next((p for p in plans if p["id"] == plan_id), None)
    if not plan:
        return False, "Weekly plan entry not found.", None

    if plan.get("idea_id"):
        return True, f"Plan #{plan_id} already linked to Project #{plan['idea_id']}.", plan["idea_id"]

    idea_id = db.create_video_idea(
        db_path=config.db_path,
        title=plan["topic_seed"],
        category=plan["category"],
        niche=plan["category"],
        notes=plan["notes"] or f"Planned for week starting {plan['week_start_date']}",
        scheduled_date=plan["week_start_date"],
    )
    db.update_video_idea_fields(
        config.db_path,
        idea_id,
        intended_privacy=plan["intended_privacy"],
    )
    move_project_stage(config.db_path, idea_id, "Topic Approval", config.ffmpeg_enabled)
    db.update_weekly_plan(config.db_path, plan_id, idea_id=idea_id, status="Awaiting Topic Approval")
    db.create_notification(
        db_path=config.db_path,
        idea_id=idea_id,
        level="info",
        title=f"Topic Ready for Approval: {plan['topic_seed']}",
        message=f"Weekly plan #{plan_id} queued Project #{idea_id} for human Topic Approval.",
    )
    return True, f"Queued Project #{idea_id} for Topic Approval.", idea_id


def run_automated_production_for_idea(
    config: AppConfig,
    idea_id: int,
    tts_provider_instance: TTSProvider | None = None,
    ai_provider_instance: AIProvider | None = None,
    use_ai_for_seo: bool = False,
) -> tuple[bool, str]:
    """Automate Voiceover -> Visuals -> Rendering Plan -> Thumbnail -> SEO -> Final Preview -> Publishing Approval.

    CRITICAL: Never bypasses Topic Approval, Script Approval, or Publishing Approval.
    """
    topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
    script_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Script Approval",))
    if not (topic_ok and script_ok):
        msg = (
            f"Approval gate required: Project #{idea_id} lacks both Topic Approval ({topic_ok}) "
            f"and Script Approval ({script_ok}). Automation will never bypass human approval."
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=idea_id,
            stage="Topic Approval" if not topic_ok else "Script Approval",
            action="Automation Blocked (Approval Required)",
            details=msg,
        )
        raise WorkflowPolicyError(msg)

    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return False, f"Project #{idea_id} not found."

    if not idea.get("script_draft"):
        return False, f"Project #{idea_id} has no script draft to produce."

    # 1. Voiceover (MP3 + SRT)
    move_project_stage(config.db_path, idea_id, "Voiceover", config.ffmpeg_enabled)
    if not idea.get("voiceover_audio_path") or not Path(idea["voiceover_audio_path"]).exists():
        def _do_vo() -> None:
            ok_vo, msg_vo, _ = generate_project_voiceover(
                config=config,
                idea=idea,
                voice_name=idea.get("voiceover_voice") or config.tts_default_voice,
                speech_rate=idea.get("voiceover_rate") or config.tts_default_rate,
                provider_instance=tts_provider_instance,
            )
            if not ok_vo:
                raise TTSProviderError(msg_vo)

        run_step_with_retries(config, idea_id, "Voiceover", "TTS Voiceover", _do_vo)

    # 2. Visuals
    idea = db.get_video_idea(config.db_path, idea_id) or idea
    move_project_stage(config.db_path, idea_id, "Visuals", config.ffmpeg_enabled)
    visual_assets = [a for a in (idea.get("media_assets") or []) if a.get("asset_type") in {"image", "video"}]
    if not visual_assets:
        _create_default_original_scene_visual(config, idea)

    # 3. Video Rendering Plan (+ live render only if FFmpeg is approved)
    idea = db.get_video_idea(config.db_path, idea_id) or idea
    move_project_stage(config.db_path, idea_id, "Video Rendering", config.ffmpeg_enabled)
    aspect = "9:16" if idea.get("script_format") == "Shorts (30-60s)" else "16:9"
    resolution = "1080x1920" if aspect == "9:16" else "1280x720"
    ok_plan, msg_plan, _, report = save_production_plan(
        config=config,
        idea=idea,
        aspect_ratio=aspect,
        resolution=resolution,
        transition_style="fade",
        production_notes="Prepared by automated production pipeline",
    )
    if not ok_plan or not report.passed:
        return False, f"Video validation failed: {msg_plan} ({'; '.join(report.errors)})"

    if config.ffmpeg_enabled:
        render_video_artifact(
            config=config,
            idea=idea,
            aspect_ratio=aspect,
            resolution=resolution,
            transition_style="fade",
            preview_only=True,
        )
        approve_production_preview(config, idea_id)
        idea = db.get_video_idea(config.db_path, idea_id) or idea
        render_video_artifact(
            config=config,
            idea=idea,
            aspect_ratio=aspect,
            resolution=resolution,
            transition_style="fade",
            preview_only=False,
        )
    else:
        # Mark preview approved on the validated storyboard/audio plan when FFmpeg is policy-disabled
        approve_production_preview(config, idea_id)

    # 4. Thumbnail (Pillow variations)
    idea = db.get_video_idea(config.db_path, idea_id) or idea
    db.update_video_idea_fields(config.db_path, idea_id, current_stage="Thumbnail", stage_status="In Progress")
    if not idea.get("thumbnails"):
        thumb_fmt = "9:16 Shorts" if aspect == "9:16" else "16:9 Long-form"
        create_thumbnail_variations(config=config, idea=idea, format_type=thumb_fmt, use_ai_concepts=False)

    # 5. SEO
    idea = db.get_video_idea(config.db_path, idea_id) or idea
    db.update_video_idea_fields(config.db_path, idea_id, current_stage="SEO", stage_status="In Progress")
    if not idea.get("seo_description"):
        if use_ai_for_seo and ai_provider_instance is not None:
            pkg = generate_ai_seo_package(config, idea, provider_instance=ai_provider_instance)
        else:
            pkg = generate_local_seo_package(idea)
        save_seo_package(
            db_path=config.db_path,
            idea_id=idea_id,
            seo_title=pkg.selected_title,
            seo_description=pkg.description,
            seo_tags=pkg.tags,
            seo_hashtags=pkg.hashtags,
            seo_chapters=pkg.chapters,
            title_suggestions=pkg.title_suggestions,
        )
    confirm_metadata_preview(config.db_path, idea_id)

    # 6. Final Preview -> Publishing Approval (STOP here for human sign-off!)
    move_project_stage(config.db_path, idea_id, "Final Preview", config.ffmpeg_enabled, new_status="Ready")
    move_project_stage(
        config.db_path, idea_id, "Publishing Approval", config.ffmpeg_enabled, new_status="Pending Approval"
    )

    db.create_notification(
        db_path=config.db_path,
        idea_id=idea_id,
        level="success",
        title=f"Video Ready for Publishing Approval: {idea['title']}",
        message=(
            f"Project #{idea_id} completed automated preparation and is waiting in Approval Center "
            f"(privacy={idea.get('intended_privacy', 'private')})."
        ),
    )
    db.log_activity(
        db_path=config.db_path,
        idea_id=idea_id,
        stage="Publishing Approval",
        action="Automated Production Ready",
        details="Prepared Voiceover, Visuals, Render Plan, Thumbnail, SEO & Final Preview; awaiting human Publishing Approval.",
    )
    return True, f"Project #{idea_id} prepared and awaiting Publishing Approval."
