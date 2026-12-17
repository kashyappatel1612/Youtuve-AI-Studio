"""Workflow orchestration, retry handling, notifications, and approval-safe automation."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, TypeVar


from config.settings import AppConfig
from core import database as db
from core.exceptions import AIProviderError, TTSProviderError, WorkflowPolicyError
from core.logger import get_logger
from services.ai_providers import AIProvider
from services.auto_visuals_service import run_auto_visuals_for_idea
from services.project_service import _is_script_approval_required, move_project_stage
from services.quality_audit_service import run_quality_audit
from core.languages import language_for_idea, recommended_voice
from services.script_agent import generate_hinglish_script, save_generated_script
from services.seo_service import (
    confirm_metadata_preview,
    generate_ai_seo_package,
    generate_local_seo_package,
    save_seo_package,
    seo_extras,
)
from services.shorts_optimizer_service import is_shorts_project, optimize_shorts_project
from services.thumbnail_service import create_thumbnail_variations
from services.tts_providers import TTSProvider
from services.video_production_service import (
    assemble_auto_visuals_video,
    render_video_artifact,
    save_production_plan,
)
from services.visual_sourcing_service import source_visual_assets_for_idea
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
        source_type="manual",
        target_format=plan.get("target_format", "Long-form (5-10m)"),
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


def run_automated_script_for_idea(
    config: AppConfig,
    idea_id: int,
    provider_instance: AIProvider | None = None,
    require_script_approval: bool | None = None,
) -> tuple[bool, str]:
    """Generate Hinglish script automatically after Topic Approval (honoring script gate policy)."""
    topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
    if not topic_ok:
        raise WorkflowPolicyError(
            f"Script automation blocked: Project #{idea_id} has not passed Topic Approval."
        )

    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return False, f"Project #{idea_id} not found."

    if not idea.get("script_draft"):
        fmt = idea.get("target_format") or idea.get("script_format") or "Long-form (5-10m)"
        def _do_script() -> None:
            res = generate_hinglish_script(
                config=config,
                idea=idea,
                format_type=fmt,
                provider_instance=provider_instance,
            )
            ok_s, msg_s = save_generated_script(config.db_path, idea_id, res)
            if not ok_s:
                raise AIProviderError(msg_s)

        run_step_with_retries(config, idea_id, "Script", f"AI {language_for_idea(idea).key} Script", _do_script)

    need_script_gate = _is_script_approval_required(config.db_path, require_script_approval)
    if need_script_gate:
        script_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Script Approval",))
        if not script_ok:
            move_project_stage(
                config.db_path,
                idea_id,
                "Script Approval",
                config.ffmpeg_enabled,
                require_script_approval=True,
            )
            db.create_notification(
                db_path=config.db_path,
                idea_id=idea_id,
                level="info",
                title=f"Script Ready for Approval: {idea['title']}",
                message=f"AI generated a script for Project #{idea_id}; awaiting Script Approval.",
            )
            return True, f"Script generated for Project #{idea_id}; awaiting Script Approval."

    move_project_stage(
        config.db_path,
        idea_id,
        "Voiceover",
        config.ffmpeg_enabled,
        require_script_approval=need_script_gate,
    )
    return True, f"Script ready for Project #{idea_id}; moved to Voiceover."


def run_automated_production_for_idea(
    config: AppConfig,
    idea_id: int,
    tts_provider_instance: TTSProvider | None = None,
    ai_provider_instance: AIProvider | None = None,
    use_ai_for_seo: bool = False,
    require_script_approval: bool | None = None,
    speech_rate: str | None = None,
) -> tuple[bool, str]:
    """Automate Script (when hybrid) -> Voiceover -> Visuals -> Rendering Plan -> Thumbnail -> SEO -> Final Preview -> Publishing Approval.

    CRITICAL: Never bypasses Topic Approval or Publishing Approval (and enforces Script Approval when required).
    """
    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return False, f"Project #{idea_id} not found."

    topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
    if require_script_approval is not None:
        need_script_gate = require_script_approval
    elif is_shorts_project(idea):
        # 2-gate workflow for Shorts: Topic Selection Approval -> Automatic pipeline -> Final Publishing Approval.
        need_script_gate = False
    else:
        need_script_gate = _is_script_approval_required(config.db_path, None)
    script_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Script Approval",))
    if not topic_ok or (need_script_gate and not script_ok):
        msg = (
            f"Approval gate required: Project #{idea_id} lacks Topic Approval ({topic_ok}) "
            f"or Script Approval ({script_ok}). Automation will never bypass human approval."
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=idea_id,
            stage="Topic Approval" if not topic_ok else "Script Approval",
            action="Automation Blocked (Approval Required)",
            details=msg,
        )
        raise WorkflowPolicyError(msg)

    if not idea.get("script_draft"):
        if not need_script_gate:
            ok_sc, msg_sc = run_automated_script_for_idea(
                config,
                idea_id,
                provider_instance=ai_provider_instance,
                require_script_approval=False,
            )
            if not ok_sc:
                return False, msg_sc
            idea = db.get_video_idea(config.db_path, idea_id) or idea
        else:
            return False, f"Project #{idea_id} has no script draft to produce."

    # 1. Voiceover (MP3 + SRT)
    move_project_stage(
        config.db_path,
        idea_id,
        "Voiceover",
        config.ffmpeg_enabled,
        require_script_approval=need_script_gate,
    )
    if not idea.get("voiceover_audio_path") or not Path(idea["voiceover_audio_path"]).exists():
        def _do_vo() -> None:
            ok_vo, msg_vo, _ = generate_project_voiceover(
                config=config,
                idea=idea,
                # A voice that can read the script's language (e.g. a Hindi voice for Devanagari).
                voice_name=recommended_voice(
                    language_for_idea(idea).key, idea.get("voiceover_voice") or config.tts_default_voice
                ),
                # The speed chosen when the video was started (Autopilot), else the last one used.
                speech_rate=speech_rate or idea.get("voiceover_rate") or config.tts_default_rate,
                provider_instance=tts_provider_instance,
            )
            if not ok_vo:
                raise TTSProviderError(msg_vo)

        run_step_with_retries(config, idea_id, "Voiceover", "TTS Voiceover", _do_vo)

    # 2. Visuals (Auto Visuals when VISUAL_MODE != manual, else Pillow/stock fallback)
    idea = db.get_video_idea(config.db_path, idea_id) or idea
    move_project_stage(
        config.db_path,
        idea_id,
        "Visuals",
        config.ffmpeg_enabled,
        require_script_approval=need_script_gate,
    )
    used_auto_visuals = False
    if config.visual_mode != "manual":
        allow_ext = ai_provider_instance is None or getattr(ai_provider_instance, "provider_name", "") == "gemini"
        av_res = run_auto_visuals_for_idea(
            config,
            idea,
            allow_external_apis=allow_ext,
            flag_for_approval=False,
        )
        used_auto_visuals = bool(av_res.get("ok") and av_res.get("scenes"))
    else:
        source_visual_assets_for_idea(config, idea, prefer_stock_api=True)

    # 3. Video Rendering Plan (+ live render / Auto Visuals final.mp4 if FFmpeg is enabled)
    idea = db.get_video_idea(config.db_path, idea_id) or idea
    move_project_stage(
        config.db_path,
        idea_id,
        "Video Rendering",
        config.ffmpeg_enabled,
        require_script_approval=need_script_gate,
    )
    aspect = "9:16" if (idea.get("script_format") == "Shorts (30-60s)" or idea.get("target_format") == "Shorts (30-60s)") else "16:9"
    resolution = "1080x1920" if aspect == "9:16" else "1920x1080"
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

    if not config.ffmpeg_enabled:
        reason = (
            "Video rendering is turned off (FFMPEG_ENABLED=false), so no MP4 was made and the project "
            "stopped before Final Video Approval. Set FFMPEG_ENABLED=true (the built-in PyAV renderer "
            "does not need ffmpeg.exe), or render the export package elsewhere and attach the MP4 in Videos > Video."
        )
        db.update_video_idea_fields(config.db_path, idea_id, stage_status="Blocked")
        db.log_activity(
            db_path=config.db_path,
            idea_id=idea_id,
            stage="Video Rendering",
            action="Automation Stopped (No Video)",
            details=reason,
        )
        return False, reason

    if config.ffmpeg_enabled:
        if used_auto_visuals:
            ok_asm, msg_asm, _ = assemble_auto_visuals_video(
                config=config,
                idea_id=idea_id,
                aspect_ratio=aspect,
                resolution=resolution,
                flag_for_approval=False,
            )
            if not ok_asm:
                db.update_video_idea_fields(config.db_path, idea_id, stage_status="Blocked")
                return False, f"Auto Visuals assembly failed: {msg_asm}"
        else:
            ok_prev, msg_prev, _ = render_video_artifact(
                config=config,
                idea=idea,
                aspect_ratio=aspect,
                resolution=resolution,
                transition_style="fade",
                preview_only=True,
            )
            if not ok_prev:
                return False, f"Preview render failed: {msg_prev}"
            idea = db.get_video_idea(config.db_path, idea_id) or idea
            ok_fin, msg_fin, _ = render_video_artifact(
                config=config,
                idea=idea,
                aspect_ratio=aspect,
                resolution=resolution,
                transition_style="fade",
                preview_only=False,
                allow_automated_draft=True,
            )
            if not ok_fin:
                return False, f"Draft video render failed: {msg_fin}"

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
            **seo_extras(pkg),
        )
    confirm_metadata_preview(config.db_path, idea_id)

    # 6. Quality Audit + AI Shorts Viral Optimization -> Final Preview -> Publishing Approval (Gate 2)
    qa_report = run_quality_audit(config, idea_id, save_to_db=True)
    effective_blockers = list(qa_report.blocking_issues)
    idea = db.get_video_idea(config.db_path, idea_id) or idea
    if is_shorts_project(idea):
        shorts_opt = optimize_shorts_project(
            config,
            idea_id,
            provider_instance=ai_provider_instance,
            allow_ai=(ai_provider_instance is not None),
            allow_web_research=False,
            save_to_db=True,
        )
        effective_blockers = list(dict.fromkeys([*effective_blockers, *(shorts_opt.get("critical_failures") or [])]))

    move_project_stage(
        config.db_path,
        idea_id,
        "Final Preview",
        config.ffmpeg_enabled,
        new_status="Ready" if not effective_blockers else "Blocked",
        require_script_approval=need_script_gate,
    )
    if effective_blockers:
        return False, "Quality audit failed: " + "; ".join(effective_blockers)

    move_project_stage(
        config.db_path,
        idea_id,
        "Publishing Approval",
        config.ffmpeg_enabled,
        new_status="Pending Approval",
        require_script_approval=need_script_gate,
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
