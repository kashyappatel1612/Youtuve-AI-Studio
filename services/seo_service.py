"""YouTube SEO metadata generator, chapter timestamp builder, and anti-clickbait validator."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.exceptions import AIProviderError, StudioError
from core.logger import get_logger
from core.validators import validate_optional_text, validate_seo_metadata
from services.ai_providers import AIProvider, get_ai_provider, parse_json_response

logger = get_logger("seo_service")

_CLICKBAIT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b100%\s*guaranteed\b", re.IGNORECASE),
    re.compile(r"\bget\s+rich\s+(?:fast|quick|overnight)\b", re.IGNORECASE),
    re.compile(r"\bsecret\s+they\s+(?:don't|do not)\s+want\b", re.IGNORECASE),
    re.compile(r"\byou\s+won't\s+believe\b", re.IGNORECASE),
    re.compile(r"\binstant\s+millionaire\b", re.IGNORECASE),
    re.compile(r"!{2,}"),
)


@dataclass
class SEOPackage:
    """Complete YouTube SEO metadata bundle grounded in actual video content."""

    title_suggestions: list[str]
    selected_title: str
    description: str
    tags: str
    hashtags: str
    chapters: str


@dataclass
class SEOQualityReport:
    """Result of anti-clickbait and YouTube SEO guideline validation."""

    passed: bool
    checks: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _format_mm_ss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def build_chapter_timestamps(idea: dict[str, Any]) -> str:
    """Generate accurate MM:SS chapter timestamps for long-form videos from scenes/timeline."""
    if idea.get("script_format") == "Shorts (30-60s)":
        return ""

    timeline_scenes = (idea.get("video_timeline_plan") or {}).get("scenes") or []
    script_scenes = idea.get("script_scenes") or []

    if timeline_scenes:
        lines: list[str] = []
        for idx, t_scene in enumerate(timeline_scenes):
            start_sec = 0.0 if idx == 0 else float(t_scene.get("start_sec", 0.0))
            label = ""
            if idx < len(script_scenes):
                raw_nar = str(script_scenes[idx].get("narration") or "").strip()
                words = raw_nar.split()
                label = " ".join(words[:6]).rstrip(".,!?:;")
            if not label:
                label = f"Part {idx + 1}"
            lines.append(f"{_format_mm_ss(start_sec)} {label}")
        return "\n".join(lines)

    if script_scenes:
        total_dur = float(idea.get("voiceover_duration") or 0.0)
        if total_dur <= 0:
            total_dur = max(300.0, float(idea.get("script_word_count") or 700) / 2.3)
        weights = [max(10, len(str(s.get("narration", "")).split())) for s in script_scenes]
        total_w = sum(weights) or len(script_scenes)
        cursor = 0.0
        lines = []
        for idx, s in enumerate(script_scenes):
            raw_nar = str(s.get("narration") or "").strip()
            label = " ".join(raw_nar.split()[:6]).rstrip(".,!?:;") or f"Section {idx + 1}"
            lines.append(f"{_format_mm_ss(0.0 if idx == 0 else cursor)} {label}")
            cursor += (weights[idx] / total_w) * total_dur
        return "\n".join(lines)

    return "00:00 Introduction\n01:00 Main Explanation\n04:30 Conclusion & Key Takeaways"


def validate_seo_quality(
    idea: dict[str, Any],
    seo_title: str,
    seo_description: str,
    seo_tags: str,
    seo_hashtags: str,
    seo_chapters: str,
) -> SEOQualityReport:
    """Validate SEO fields for clickbait avoidance, lengths, keywords, and chapters."""
    checks: list[dict[str, str]] = []
    warnings: list[str] = []
    errors: list[str] = []

    title_clean = (seo_title or "").strip()
    if not title_clean:
        errors.append("SEO Title is required.")
        checks.append({"Check": "SEO Title", "Status": "FAIL", "Details": "Empty title"})
    elif len(title_clean) > 100:
        errors.append("SEO Title exceeds 100-character YouTube limit.")
        checks.append({"Check": "SEO Title", "Status": "FAIL", "Details": f"{len(title_clean)}/100 chars"})
    else:
        checks.append({"Check": "SEO Title", "Status": "PASS", "Details": f"{len(title_clean)}/100 chars"})

    # Anti-clickbait inspection across title + description
    combined = f"{title_clean}\n{seo_description}"
    clickbait_hits = [pat.pattern for pat in _CLICKBAIT_PATTERNS if pat.search(combined)]
    upper_words = [w for w in re.findall(r"\b[A-Z]{4,}\b", title_clean) if w not in {"HINDI", "FREE", "TECH", "NEWS"}]
    if clickbait_hits or len(upper_words) >= 3:
        warnings.append("Title/description may read like clickbait (all-caps or sensational phrasing). Keep claims grounded.")
        checks.append({"Check": "Anti-Clickbait", "Status": "WARN", "Details": "Sensational phrasing or excess ALL-CAPS"})
    else:
        checks.append({"Check": "Anti-Clickbait", "Status": "PASS", "Details": "Clear, non-clickbait phrasing"})

    # Description check
    desc_clean = (seo_description or "").strip()
    if len(desc_clean) < 40:
        warnings.append("Description is very short; aim for 100+ chars with natural keywords.")
        checks.append({"Check": "Description", "Status": "WARN", "Details": f"{len(desc_clean)} chars"})
    else:
        checks.append({"Check": "Description", "Status": "PASS", "Details": f"{len(desc_clean)}/5000 chars"})

    # Tags check
    tags_clean = (seo_tags or "").strip()
    if len(tags_clean) > 500:
        errors.append("Tags exceed YouTube's 500-character limit.")
        checks.append({"Check": "Tags", "Status": "FAIL", "Details": f"{len(tags_clean)}/500 chars"})
    elif not tags_clean:
        warnings.append("Add comma-separated tags for better discoverability.")
        checks.append({"Check": "Tags", "Status": "WARN", "Details": "No tags set"})
    else:
        checks.append({"Check": "Tags", "Status": "PASS", "Details": f"{len(tags_clean)}/500 chars"})

    # Hashtags check
    hashtag_list = re.findall(r"#\w+", seo_hashtags or "")
    if len(hashtag_list) > 15:
        warnings.append("Too many hashtags (>15). YouTube recommends 3-5 focused hashtags.")
        checks.append({"Check": "Hashtags", "Status": "WARN", "Details": f"{len(hashtag_list)} hashtags"})
    elif not hashtag_list:
        warnings.append("Add 3-5 focused hashtags (e.g., #AI #Technology).")
        checks.append({"Check": "Hashtags", "Status": "WARN", "Details": "0 hashtags"})
    else:
        checks.append({"Check": "Hashtags", "Status": "PASS", "Details": f"{len(hashtag_list)} hashtags"})

    # Long-form chapter check
    if idea.get("script_format") != "Shorts (30-60s)":
        chap_clean = (seo_chapters or "").strip()
        if not chap_clean:
            warnings.append("Long-form video has no chapter timestamps yet.")
            checks.append({"Check": "Chapters", "Status": "WARN", "Details": "Missing chapters"})
        elif not chap_clean.startswith("00:00"):
            errors.append("YouTube chapters must start with '00:00'.")
            checks.append({"Check": "Chapters", "Status": "FAIL", "Details": "Must start at 00:00"})
        else:
            line_count = len([ln for ln in chap_clean.splitlines() if ln.strip()])
            checks.append({"Check": "Chapters", "Status": "PASS", "Details": f"{line_count} chapters starting at 00:00"})

    return SEOQualityReport(passed=len(errors) == 0, checks=checks, warnings=warnings, errors=errors)


def generate_local_seo_package(idea: dict[str, Any]) -> SEOPackage:
    """Create a grounded, non-clickbait SEO package directly from project records."""
    base_title = (idea.get("title") or "Video Guide").strip()[:90]
    category = (idea.get("category") or "AI").strip()
    audience = (idea.get("target_audience") or "learners and creators").strip()
    notes = (idea.get("notes") or "").strip()
    chapters = build_chapter_timestamps(idea)

    title_options = [
        base_title[:100],
        f"{base_title[:75]} ({category} Guide)"[:100],
        f"{category} Explained: {base_title[:75]}"[:100],
        f"How {base_title[:78]} Works (Hinglish)"[:100],
    ]
    # Deduplicate preserving order
    unique_titles = list(dict.fromkeys(title_options))

    clean_cat_tag = re.sub(r"[^a-zA-Z0-9]", "", category) or "Tech"
    hashtags = f"#{clean_cat_tag} #Hinglish #YouTubeIndia #Learning"
    if idea.get("script_format") == "Shorts (30-60s)":
        hashtags += " #Shorts"

    desc_parts = [
        f"Is video mein hum detail mein samjhenge: {base_title}.",
        f"Target audience: {audience}.",
    ]
    if notes:
        desc_parts.append(f"Overview: {notes[:400]}")
    if chapters:
        desc_parts.extend(["", "Chapters:", chapters])
    attributions = [
        str(a.get("attribution_text") or "").strip()
        for a in (idea.get("media_assets") or [])
        if a.get("license_status") != "Original Creation" and str(a.get("attribution_text") or "").strip()
    ]
    if attributions:
        desc_parts.extend(["", "Media Credits:", *list(dict.fromkeys(attributions))])
    desc_parts.extend(["", hashtags])
    description = "\n".join(desc_parts).strip()

    keywords = [
        category.lower(),
        "hinglish",
        "explained",
        *[w.lower().strip(".,:!?") for w in base_title.split()[:5] if len(w) > 3],
    ]
    tags = ", ".join(dict.fromkeys(keywords))[:500]

    return SEOPackage(
        title_suggestions=unique_titles,
        selected_title=unique_titles[0],
        description=description,
        tags=tags,
        hashtags=hashtags,
        chapters=chapters,
    )


def generate_ai_seo_package(
    config: AppConfig,
    idea: dict[str, Any],
    provider_override: str | None = None,
    model_override: str | None = None,
    provider_instance: AIProvider | None = None,
) -> SEOPackage:
    """Use the configured AIProvider (Ollama default) to generate grounded, non-clickbait SEO."""
    provider = provider_instance or get_ai_provider(
        config,
        provider_override=provider_override,
        model_override=model_override,
    )
    baseline_chapters = build_chapter_timestamps(idea)
    script_excerpt = (idea.get("script_draft") or "")[:2500]
    refs = idea.get("research_references") or []
    ref_lines = "\n".join(f"- {r.get('title', '')} ({r.get('url', '')})" for r in refs[:4])

    system_prompt = (
        "You are an ethical YouTube SEO Strategist. Write original, accurate metadata grounded strictly "
        "in the provided video script and topic notes. NEVER use misleading clickbait, fake promises, or "
        "invented numbers. Return ONLY valid JSON."
    )
    user_prompt = f"""Generate complete YouTube SEO metadata for this actual video:
- Working Title: {idea.get('title', '')}
- Category: {idea.get('category', 'AI')}
- Format: {idea.get('script_format', 'Long-form (5-10m)')}
- Audience: {idea.get('target_audience', '')}
- Research Notes: {idea.get('notes', '')}
- Script Excerpt:
{script_excerpt or 'Not drafted yet.'}
- Verified References:
{ref_lines or 'None attached.'}
- Baseline Chapters:
{baseline_chapters or 'Shorts format (chapters optional)'}

Return JSON:
{{
  "title_suggestions": ["4 to 5 distinct honest titles <= 95 chars"],
  "description": "Engaging natural-keyword description grounded in the video content (include summary + key takeaways)",
  "tags": "comma, separated, relevant, tags, under 450 chars",
  "hashtags": "#Tag1 #Tag2 #Tag3",
  "chapters": "Use/refine the baseline 00:00 chapters for long-form, or empty string for Shorts"
}}"""

    raw = provider.generate(system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True, temperature=0.45)
    parsed = parse_json_response(raw)

    raw_titles = parsed.get("title_suggestions") or []
    titles = [str(t).strip()[:100] for t in raw_titles if str(t).strip()]
    if not titles:
        raise AIProviderError("AI provider did not return any title_suggestions.")

    chapters = str(parsed.get("chapters") or baseline_chapters).strip()
    if idea.get("script_format") != "Shorts (30-60s)" and chapters and not chapters.startswith("00:00"):
        chapters = baseline_chapters

    hashtags = str(parsed.get("hashtags") or "").strip()[:300]
    description = str(parsed.get("description") or "").strip()
    if chapters and chapters not in description:
        description = f"{description}\n\nChapters:\n{chapters}".strip()
    if hashtags and hashtags not in description:
        description = f"{description}\n\n{hashtags}".strip()

    tags = str(parsed.get("tags") or "").strip()[:500]
    return SEOPackage(
        title_suggestions=titles[:5],
        selected_title=titles[0],
        description=description[:5000],
        tags=tags,
        hashtags=hashtags,
        chapters=chapters,
    )


def save_seo_package(
    db_path: Path,
    idea_id: int,
    seo_title: str,
    seo_description: str,
    seo_tags: str,
    seo_hashtags: str = "",
    seo_chapters: str = "",
    title_suggestions: list[str] | None = None,
    reset_preview_approval: bool = True,
) -> tuple[bool, str]:
    """Validate and persist SEO metadata fields to SQLite."""
    try:
        cleaned = validate_seo_metadata(
            seo_title=seo_title,
            seo_description=seo_description,
            seo_tags=seo_tags,
        )
        clean_hashtags = validate_optional_text(seo_hashtags, "Hashtags", max_length=300)
        clean_chapters = validate_optional_text(seo_chapters, "Chapters", max_length=3000)

        updates: dict[str, Any] = {
            **cleaned,
            "seo_hashtags": clean_hashtags,
            "seo_chapters": clean_chapters,
        }
        if title_suggestions is not None:
            updates["seo_title_options_json"] = json.dumps(
                [t[:100] for t in title_suggestions if t.strip()], ensure_ascii=False
            )
        if reset_preview_approval:
            updates["metadata_preview_approved"] = 0

        updated = db.update_video_idea_fields(db_path, idea_id, **updates)
        if not updated:
            return False, "Project not found."
        if reset_preview_approval:
            db.supersede_approval_requests(
                db_path,
                idea_id,
                ("Publishing Approval", "Final Approval"),
                reason="SEO metadata updated",
            )
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="SEO",
            action="SEO Metadata Saved",
            details=f"Title='{cleaned['seo_title']}'",
        )
        return True, "SEO metadata saved to SQLite."
    except StudioError as exc:
        return False, str(exc)


def confirm_metadata_preview(db_path: Path, idea_id: int) -> tuple[bool, str]:
    """Validate SEO quality and mark metadata preview approved before Final Approval."""
    idea = db.get_video_idea(db_path, idea_id)
    if not idea:
        return False, "Project not found."
    report = validate_seo_quality(
        idea=idea,
        seo_title=idea.get("seo_title", ""),
        seo_description=idea.get("seo_description", ""),
        seo_tags=idea.get("seo_tags", ""),
        seo_hashtags=idea.get("seo_hashtags", ""),
        seo_chapters=idea.get("seo_chapters", ""),
    )
    if not report.passed:
        return False, "Metadata validation failed: " + "; ".join(report.errors)

    db.update_video_idea_fields(db_path, idea_id, metadata_preview_approved=1)
    db.log_activity(
        db_path=db_path,
        idea_id=idea_id,
        stage="SEO",
        action="Metadata Preview Confirmed",
        details="Creator confirmed metadata preview before Final Approval",
    )
    return True, "Metadata preview confirmed. Ready for Final Approval."
