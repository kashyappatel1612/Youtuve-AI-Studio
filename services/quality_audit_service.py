"""Unified pre-approval Quality, Copyright & Compliance Audit service."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.logger import get_logger
from services.asset_service import verify_assets_for_production
from services.audio_quality_service import check_voiceover
from services.content_checks_service import (
    Finding,
    check_av_sync,
    check_hashtag_relevance,
    check_opening_hook,
    check_scene_variety,
    check_subtitle_accuracy,
    check_thumbnail_quality,
)
from services.seo_service import main_keyword_for_titles, score_title, validate_seo_quality
from services.tts_providers import extract_spoken_narration
from services.video_production_service import parse_srt_cues, validate_rendered_video

logger = get_logger("quality_audit")

SHORTS_MAX_SECONDS = 180
SHORTS_IDEAL_SECONDS = 60


@dataclass
class QualityAuditResult:
    """Structured outcome of automated pre-publishing quality & compliance checks."""

    idea_id: int
    overall_status: str  # passed | warnings | failed
    score: float
    checks: list[dict[str, str]] = field(default_factory=list)
    blocking_issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    category_scores: dict[str, float] = field(default_factory=dict)


def _measured_aspect(video_path: str) -> str:
    """Return "9:16" / "16:9" / "1:1" from the actual MP4 frame size, or "" if it can't be read."""
    path = Path(video_path) if video_path else None
    if path is None or not path.is_file():
        return ""
    try:
        import av

        with av.open(str(path)) as container:
            stream = container.streams.video[0]
            width, height = int(stream.codec_context.width or 0), int(stream.codec_context.height or 0)
    except Exception:  # noqa: BLE001 - unreadable files are reported by the MP4 check
        return ""
    if not width or not height:
        return ""
    if height > width:
        return "9:16"
    return "1:1" if height == width else "16:9"


# Weight of each check in the score (default 1) and the area it belongs to.
_CHECK_WEIGHTS: dict[str, float] = {
    "Rendered Video MP4": 3, "Voiceover (MP3 + SRT)": 3, "Audio Quality": 3, "Copyright & Licensing": 3,
    "Background Music Licence": 2, "Opening Hook": 2, "Thumbnail Quality": 2, "Title Strength": 2,
    "Shorts Length": 2, "Shorts Aspect Ratio": 3, "Audio/Video Sync": 2, "Subtitle Accuracy": 2,
    "Real Visuals": 2, "Topic Approval Gate": 2,
}
_CATEGORIES: dict[str, str] = {
    "Topic Approval Gate": "Approvals",
    "Script Completeness": "Content", "Claim Safety Notes": "Content", "Opening Hook": "Content",
    "Repeated Scenes": "Content", "Scene Pacing": "Content",
    "Voiceover (MP3 + SRT)": "Video & Audio", "Audio Quality": "Video & Audio", "Subtitle Accuracy": "Video & Audio",
    "Shorts Length": "Video & Audio", "Shorts Aspect Ratio": "Video & Audio", "Rendered Video MP4": "Video & Audio",
    "Audio/Video Sync": "Video & Audio", "Real Visuals": "Video & Audio",
    "Copyright & Licensing": "Rights", "Background Music Licence": "Rights",
    "Thumbnail Asset": "Packaging", "Thumbnail Quality": "Packaging", "Title Strength": "Packaging",
    "SEO & Anti-Clickbait": "Packaging", "Hashtag Relevance": "Packaging", "Pinned Comment": "Packaging",
}
_POINTS = {"PASS": 1.0, "WARN": 0.6, "FAIL": 0.0}


def _score(checks: list[dict[str, str]]) -> tuple[float, dict[str, float]]:
    total = earned = 0.0
    per_cat: dict[str, list[float]] = {}
    for c in checks:
        w = float(_CHECK_WEIGHTS.get(c["Check"], 1))
        pts = _POINTS.get(c["Status"], 0.0)
        total += w
        earned += w * pts
        cat = _CATEGORIES.get(c["Check"], "Other")
        per_cat.setdefault(cat, [0.0, 0.0])
        per_cat[cat][0] += w * pts
        per_cat[cat][1] += w
    score = round(100.0 * earned / max(total, 1.0), 1)
    return score, {k: round(100.0 * v[0] / max(v[1], 1.0), 1) for k, v in per_cat.items()}


def run_quality_audit(
    config: AppConfig,
    idea_id: int,
    save_to_db: bool = True,
) -> QualityAuditResult:
    """Pre-publishing audit: approvals, script and hook, audio, subtitles, video, scenes, rights,
    thumbnail, title/description/hashtags. Each check says how to fix it; the score is weighted."""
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
    is_short = str(idea.get("script_format") or "").startswith("Shorts")

    def add(name: str, status: str, details: str, fix: str = "", block: str | None = None) -> None:
        checks.append({"Check": name, "Status": status, "Details": details, "How to fix": fix if status != "PASS" else ""})
        if status == "FAIL":
            blocking.append(block or f"{name}: {details}")
        elif status == "WARN":
            warnings.append(f"{name}: {details}")

    def add_finding(name: str, f: Finding) -> None:
        add(name, f.status, f.details, f.fix)

    # 1. Gate 1: Topic Approval
    topic_ok, _ = db.has_stage_approval(config.db_path, idea_id, ("Topic Approval",))
    if topic_ok:
        add("Topic Approval Gate", "PASS", "Approved")
    else:
        add("Topic Approval Gate", "FAIL", "Not approved", "Approve the topic in the Approval Center.",
            "Topic Approval is missing or superseded.")

    # 2. Script, claims and opening hook
    script_text = (idea.get("script_draft") or "").strip()
    scenes = idea.get("script_scenes") or []
    narration = extract_spoken_narration(script_text, scenes) if script_text else ""
    if script_text and len(script_text.split()) >= 15:
        add("Script Completeness", "PASS", f"{idea.get('script_word_count', 0)} words, {len(scenes)} scene(s)")
    else:
        add("Script Completeness", "FAIL", "Missing/short script", "Generate the script in the Script step.",
            "Script draft is missing or too short (<15 words).")
    if (idea.get("claim_warnings") or "").strip():
        add("Claim Safety Notes", "WARN", "Research flagged claims to verify",
            "Check the flagged facts against a reliable source, or soften them in the script.")
    else:
        add("Claim Safety Notes", "PASS", "No unresolved warnings")

    draft_dir = config.drafts_dir / f"idea_{int(idea_id)}"
    manifest_scenes: list[dict[str, Any]] = []
    try:
        manifest_scenes = list(json.loads((draft_dir / "scenes.json").read_text(encoding="utf-8")).get("scenes") or [])
    except (OSError, ValueError):
        manifest_scenes = []
    opening = str((manifest_scenes[0] if manifest_scenes else (scenes[0] if scenes else {})).get("narration") or "") or narration
    if opening:
        add_finding("Opening Hook", check_opening_hook(opening, is_short))

    # 3. Voiceover: files, audio quality, subtitles
    mp3_str = (idea.get("voiceover_audio_path") or "").strip()
    srt_str = (idea.get("voiceover_subtitle_path") or "").strip()
    mp3_ok = bool(mp3_str and Path(mp3_str).exists() and Path(mp3_str).stat().st_size > 0)
    cues = parse_srt_cues(Path(srt_str)) if srt_str else []
    srt_ok = bool(srt_str and Path(srt_str).exists() and len(cues) > 0)
    if mp3_ok and srt_ok:
        dur = float(idea.get("voiceover_duration") or 0.0)
        add("Voiceover (MP3 + SRT)", "PASS", f"{dur:.1f}s, {len(cues)} SRT cues")
        vo = check_voiceover(Path(mp3_str), Path(srt_str), spoken_word_count=len(narration.split()), is_short=is_short)
        # Length of a Short is judged once, under "Shorts Length".
        vo.warnings = [w for w in vo.warnings if "Short's voiceover" not in w]
        if vo.errors:
            add("Audio Quality", "FAIL", "; ".join(vo.errors[:2]),
                "Regenerate the voiceover in the Voiceover step (try another voice if it repeats).")
        elif vo.warnings:
            add("Audio Quality", "WARN", "; ".join(vo.warnings[:2]),
                "Usually fine to publish; regenerate the voiceover or adjust speech rate if it sounds off.")
        else:
            add("Audio Quality", "PASS", f"{vo.metrics.get('rms_db', 0):.0f} dB, {vo.metrics.get('words_per_minute', 0):.0f} words/min")
        add_finding("Subtitle Accuracy", check_subtitle_accuracy(narration, cues))
    else:
        add("Voiceover (MP3 + SRT)", "FAIL", "Missing MP3 or SRT", "Generate the voiceover in the Voiceover step.",
            "Voiceover MP3 or valid SRT subtitles missing.")

    # 3b. Shorts format: YouTube only treats vertical videos up to 3 minutes as Shorts.
    if is_short:
        short_dur = float(idea.get("voiceover_duration") or 0.0)
        # Trust the real file over the stored setting (older records could say 16:9 for a vertical video).
        aspect = (
            _measured_aspect(str(idea.get("video_output_path") or "")) or str(idea.get("video_aspect_ratio") or "")
            if idea.get("video_output_path")
            else ""
        )
        if short_dur > SHORTS_MAX_SECONDS:
            add("Shorts Length", "FAIL", f"{short_dur:.0f}s > {SHORTS_MAX_SECONDS}s",
                "Trim the script to under 60 seconds or switch the format to Long-form.",
                f"This Short is {short_dur:.0f}s; YouTube does not treat videos over {SHORTS_MAX_SECONDS}s as Shorts. "
                "Trim the script or switch the format to Long-form.")
        elif short_dur > SHORTS_IDEAL_SECONDS:
            add("Shorts Length", "WARN", f"{short_dur:.0f}s",
                f"Under {SHORTS_IDEAL_SECONDS}s usually keeps more viewers to the end: cut the weakest scene.")
        elif short_dur > 0:
            add("Shorts Length", "PASS", f"{short_dur:.0f}s")
        if aspect and aspect != "9:16":
            add("Shorts Aspect Ratio", "FAIL", aspect, "Create the video again with aspect ratio 9:16.",
                f"Shorts must be vertical 9:16; this video is {aspect}.")

    # 4. Copyright & licensing
    assets = list(idea.get("media_assets") or [])
    assets_ok, asset_errs = verify_assets_for_production(assets)
    if assets_ok:
        add("Copyright & Licensing", "PASS", f"{len(assets)} authorized asset(s)")
    else:
        checks.append({"Check": "Copyright & Licensing", "Status": "FAIL", "Details": "; ".join(asset_errs[:2]),
                       "How to fix": "Replace or re-license the listed files in the Video step."})
        blocking.extend(asset_errs)
    music_used = str(idea.get("video_music_path") or "").strip()
    if music_used:
        from services.music_library_service import music_license_check

        music_issues = music_license_check(config.db_path, idea, music_used)
        if music_issues:
            checks.append({"Check": "Background Music Licence", "Status": "FAIL", "Details": "; ".join(music_issues[:2]),
                           "How to fix": "Fix the track's licence in Settings > Music library, or pick another track."})
            blocking.extend(music_issues)
        else:
            add("Background Music Licence", "PASS", Path(music_used).name)

    # 5. Rendered video, sync and scenes
    val_rep = idea.get("video_validation_report") or {}
    out_str = (idea.get("video_output_path") or "").strip()
    out_path = Path(out_str) if out_str else None
    if out_path is not None and out_path.is_dir():
        # Export package folder: rendering was blocked locally, so there is no finished video yet.
        out_path = None
    if out_path and out_path.exists():
        expected_aspect = _measured_aspect(str(out_path)) or idea.get("video_aspect_ratio", "16:9")
        render_rep = validate_rendered_video(config, out_path, expected_aspect, strict_decode=True)
        if render_rep.passed:
            add("Rendered Video MP4", "PASS", out_path.name)
            sync = check_av_sync(str(out_path))
            if sync is not None:
                add_finding("Audio/Video Sync", sync)
        else:
            checks.append({"Check": "Rendered Video MP4", "Status": "FAIL", "Details": "; ".join(render_rep.errors),
                           "How to fix": "Click Create video in the Video step again."})
            blocking.extend(render_rep.errors)
    else:
        add("Rendered Video MP4", "FAIL", "Missing rendered MP4",
            "Click Create video in the Video step (or attach an MP4 rendered from the export package).",
            "No finished MP4 yet. Create the video in Videos > Video (or attach an MP4 rendered from the export package).")
    if not val_rep.get("passed"):
        warnings.append("Video production plan not validated yet.")
    for name, finding in check_scene_variety(manifest_scenes, is_short):
        add_finding(name, finding)

    # 6. Thumbnail
    sel_thumb = idea.get("selected_thumbnail")
    if sel_thumb and sel_thumb.get("image_path") and Path(sel_thumb["image_path"]).exists():
        add("Thumbnail Asset", "PASS", f"{sel_thumb['variant_label']} ({sel_thumb['width']}x{sel_thumb['height']})")
        thumb_short = is_short and "9:16" in str(sel_thumb.get("format_type") or "")
        add_finding("Thumbnail Quality", check_thumbnail_quality(
            str(sel_thumb["image_path"]), str(sel_thumb.get("overlay_text") or ""), is_short=thumb_short))
    else:
        add("Thumbnail Asset", "FAIL", "Missing selected PNG", "Create thumbnails in the Thumbnail step and select one.",
            "No rendered Thumbnail PNG selected.")

    # 7. Title, description, hashtags, pinned comment
    title = str(idea.get("seo_title") or idea.get("title") or "")
    keyword = (str(idea.get("seo_keywords") or "").split(",")[0].strip()
               or main_keyword_for_titles([title] + list(idea.get("seo_title_options") or []), idea.get("category") or ""))
    ts = score_title(title, keyword=keyword, is_short=is_short)
    if ts.score >= 60:
        add("Title Strength", "PASS", f"{ts.score}/100")
    else:
        _good = ("Good length", "near the start", "Specific number", "Creates curiosity", "Clear benefit")
        weak = [r for r in ts.reasons if not any(g in r for g in _good)] or ["no number, benefit or curiosity"]
        add("Title Strength", "WARN", f"{ts.score}/100: " + "; ".join(weak[:2]),
            "Pick a higher-scoring title in the SEO step: main keyword early, a number or clear benefit, under 60 characters.")
    seo_rep = validate_seo_quality(
        idea=idea,
        seo_title=title,
        seo_description=idea.get("seo_description", ""),
        seo_tags=idea.get("seo_tags", ""),
        seo_hashtags=idea.get("seo_hashtags", ""),
        seo_chapters=idea.get("seo_chapters", ""),
    )
    if seo_rep.passed and idea.get("metadata_preview_approved"):
        add("SEO & Anti-Clickbait", "PASS", "Metadata validated & confirmed")
    elif not seo_rep.passed:
        checks.append({"Check": "SEO & Anti-Clickbait", "Status": "FAIL", "Details": "; ".join(seo_rep.errors),
                       "How to fix": "Fix the listed fields in the SEO step and save."})
        blocking.extend(seo_rep.errors)
    else:
        add("SEO & Anti-Clickbait", "WARN", "Metadata preview unconfirmed", "Confirm the metadata preview in the SEO step.")
    warnings.extend(w for w in seo_rep.warnings if w not in warnings)
    context = " ".join([title, str(idea.get("title") or ""), str(idea.get("category") or ""),
                        str(idea.get("seo_tags") or ""), str(idea.get("seo_keywords") or ""), narration[:6000]])
    add_finding("Hashtag Relevance", check_hashtag_relevance(str(idea.get("seo_hashtags") or ""), context))
    if str(idea.get("seo_pinned_comment") or "").strip():
        add("Pinned Comment", "PASS", "Ready to post after upload")
    else:
        add("Pinned Comment", "WARN", "No pinned comment prepared",
            "Generate SEO again (it now suggests one) or write a question that invites replies.")

    score, category_scores = _score(checks)
    if blocking:
        score = min(score, 59.0)  # a video that can't be published must never look "good"
    overall = "failed" if blocking else ("warnings" if warnings else "passed")
    recommendations = list(dict.fromkeys(
        f"{c['Check']}: {c['How to fix']}"
        for status in ("FAIL", "WARN")
        for c in checks
        if c["Status"] == status and c.get("How to fix")
    ))

    if save_to_db:
        db.save_quality_report(
            db_path=config.db_path,
            idea_id=idea_id,
            overall_status=overall,
            score=score,
            checks=checks,
            blocking_issues=blocking,
            readiness_breakdown={"categories": category_scores},
            optimization_payload={"recommendations": recommendations},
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
        recommendations=recommendations,
        category_scores=category_scores,
    )
