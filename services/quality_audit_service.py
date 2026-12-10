"""Unified pre-approval Quality, Copyright & Compliance Audit service."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.logger import get_logger
from services.asset_service import verify_assets_for_production
from services.seo_service import validate_seo_quality
from services.video_production_service import parse_srt_cues, validate_rendered_video

logger = get_logger("quality_audit")


@dataclass
class QualityAuditResult:
    """Structured outcome of automated pre-publishing quality & compliance checks."""

    idea_id: int
    overall_status: str  # passed | warnings | failed
    score: float
    checks: list[dict[str, str]] = field(default_factory=list)
    blocking_issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def run_quality_audit(
    config: AppConfig,
    idea_id: int,
    save_to_db: bool = True,
) -> QualityAuditResult:
    """Audit approvals, script, voiceover, licensing, video render, thumbnail, and SEO."""
    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        return QualityAuditResult(
            idea_id=idea_id,
            overall_status="failed",
            score=0.0,
            checks=[{"Check": "Project Lookup", "Status": "FAIL", "Details": "Project not found"}],
            blocking_issues=[f"VideoIdea #{idea_id} not found."],
        )

    checks: list[dict[str, str]] = []
    blocking: list[str] = []
    warnings: list[str] = []

    # 1. Gate 1: Topic Approval
    topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
    if topic_ok:
        checks.append({"Check": "Topic Approval Gate", "Status": "PASS", "Details": "Approved"})
    else:
        blocking.append("Topic Approval is missing or superseded.")
        checks.append({"Check": "Topic Approval Gate", "Status": "FAIL", "Details": "Not approved"})

    # 2. Script & Claim Safety
    script_text = (idea.get("script_draft") or "").strip()
    scenes = idea.get("script_scenes") or []
    if script_text and len(script_text.split()) >= 15:
        checks.append(
            {
                "Check": "Script Completeness",
                "Status": "PASS",
                "Details": f"{idea.get('script_word_count', 0)} words, {len(scenes)} scene(s)",
            }
        )
    else:
        blocking.append("Script draft is missing or too short (<15 words).")
        checks.append({"Check": "Script Completeness", "Status": "FAIL", "Details": "Missing/short script"})

    if (idea.get("claim_warnings") or "").strip():
        warnings.append("Research flagged claims requiring verification before final sign-off.")
        checks.append({"Check": "Claim Safety Notes", "Status": "WARN", "Details": "Claim warnings attached"})
    else:
        checks.append({"Check": "Claim Safety Notes", "Status": "PASS", "Details": "No unresolved warnings"})

    # 3. Voiceover MP3 + SRT
    mp3_str = (idea.get("voiceover_audio_path") or "").strip()
    srt_str = (idea.get("voiceover_subtitle_path") or "").strip()
    mp3_ok = bool(mp3_str and Path(mp3_str).exists() and Path(mp3_str).stat().st_size > 0)
    cues = parse_srt_cues(Path(srt_str)) if srt_str else []
    srt_ok = bool(srt_str and Path(srt_str).exists() and len(cues) > 0)
    if mp3_ok and srt_ok:
        dur = float(idea.get("voiceover_duration") or 0.0)
        checks.append({"Check": "Voiceover (MP3 + SRT)", "Status": "PASS", "Details": f"{dur:.1f}s, {len(cues)} SRT cues"})
    else:
        blocking.append("Voiceover MP3 or valid SRT subtitles missing.")
        checks.append({"Check": "Voiceover (MP3 + SRT)", "Status": "FAIL", "Details": "Missing MP3 or SRT"})

    # 4. Copyright & Asset Licensing
    assets = list(idea.get("media_assets") or [])
    assets_ok, asset_errs = verify_assets_for_production(assets)
    if assets_ok:
        checks.append({"Check": "Copyright & Licensing", "Status": "PASS", "Details": f"{len(assets)} authorized asset(s)"})
    else:
        blocking.extend(asset_errs)
        checks.append({"Check": "Copyright & Licensing", "Status": "FAIL", "Details": "; ".join(asset_errs[:2])})

    # 5. Video Render / Timeline Validation
    val_rep = idea.get("video_validation_report") or {}
    if config.ffmpeg_enabled:
        out_str = (idea.get("video_output_path") or "").strip()
        out_path = Path(out_str) if out_str else None
        if out_path and out_path.exists():
            render_rep = validate_rendered_video(config, out_path, idea.get("video_aspect_ratio", "16:9"))
            if render_rep.passed:
                checks.append({"Check": "Rendered Video MP4", "Status": "PASS", "Details": out_path.name})
            else:
                blocking.extend(render_rep.errors)
                checks.append({"Check": "Rendered Video MP4", "Status": "FAIL", "Details": "; ".join(render_rep.errors)})
        else:
            blocking.append("FFmpeg is enabled, but final rendered MP4 is missing in content/drafts/.")
            checks.append({"Check": "Rendered Video MP4", "Status": "FAIL", "Details": "Missing rendered MP4"})
    else:
        if val_rep.get("passed"):
            checks.append({"Check": "Video Plan & Sync", "Status": "PASS", "Details": "Validated (FFmpeg policy gated)"})
        else:
            warnings.append("Video production plan not validated yet.")
            checks.append({"Check": "Video Plan & Sync", "Status": "WARN", "Details": "Plan not validated"})

    # 6. Thumbnail Check
    sel_thumb = idea.get("selected_thumbnail")
    if sel_thumb and sel_thumb.get("image_path") and Path(sel_thumb["image_path"]).exists():
        checks.append(
            {
                "Check": "Thumbnail Asset",
                "Status": "PASS",
                "Details": f"{sel_thumb['variant_label']} ({sel_thumb['width']}x{sel_thumb['height']})",
            }
        )
    else:
        blocking.append("No rendered Thumbnail PNG selected.")
        checks.append({"Check": "Thumbnail Asset", "Status": "FAIL", "Details": "Missing selected PNG"})

    # 7. SEO & Anti-Clickbait Check
    seo_rep = validate_seo_quality(
        idea=idea,
        seo_title=idea.get("seo_title", "") or idea.get("title", ""),
        seo_description=idea.get("seo_description", ""),
        seo_tags=idea.get("seo_tags", ""),
        seo_hashtags=idea.get("seo_hashtags", ""),
        seo_chapters=idea.get("seo_chapters", ""),
    )
    if seo_rep.passed and idea.get("metadata_preview_approved"):
        checks.append({"Check": "SEO & Anti-Clickbait", "Status": "PASS", "Details": "Metadata validated & confirmed"})
    elif not seo_rep.passed:
        blocking.extend(seo_rep.errors)
        checks.append({"Check": "SEO & Anti-Clickbait", "Status": "FAIL", "Details": "; ".join(seo_rep.errors)})
    else:
        warnings.append("SEO metadata preview not confirmed yet.")
        checks.append({"Check": "SEO & Anti-Clickbait", "Status": "WARN", "Details": "Metadata preview unconfirmed"})

    warnings.extend(seo_rep.warnings)

    total_checks = max(1, len(checks))
    passed_pts = sum(1.0 if c["Status"] == "PASS" else (0.6 if c["Status"] == "WARN" else 0.0) for c in checks)
    score = round((passed_pts / total_checks) * 100.0, 1)
    overall = "failed" if blocking else ("warnings" if warnings else "passed")

    if save_to_db:
        db.save_quality_report(
            db_path=config.db_path,
            idea_id=idea_id,
            overall_status=overall,
            score=score,
            checks=checks,
            blocking_issues=blocking,
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=idea_id,
            stage="Final Preview",
            action="Quality Audit Completed",
            details=f"status={overall}, score={score}/100, blockers={len(blocking)}",
        )

    logger.info(
        "Quality audit finished",
        extra={"context": {"idea_id": idea_id, "status": overall, "score": score, "blockers": len(blocking)}},
    )
    return QualityAuditResult(
        idea_id=idea_id,
        overall_status=overall,
        score=score,
        checks=checks,
        blocking_issues=blocking,
        warnings=warnings,
    )
