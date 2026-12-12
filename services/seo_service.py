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


# YouTube ignores EVERY hashtag on a video whose title + description carry more than this many.
YOUTUBE_MAX_HASHTAGS = 15
# Only the first 3 hashtags are shown above the title; a few focused ones beat a long list.
RECOMMENDED_MAX_HASHTAGS = 5
_HASHTAG_RE = re.compile(r"#(\w+)", re.UNICODE)
# Generic tags that say nothing about the topic: they don't help discovery and can read as spam.
_LOW_VALUE_HASHTAGS = frozenset({"viral", "trending", "fyp", "foryou", "foryoupage", "explore", "viralvideo", "trend"})


def normalize_hashtags(raw: str, is_short: bool = False, limit: int = RECOMMENDED_MAX_HASHTAGS) -> str:
    """Clean a hashtag list: valid #words only, deduplicated (case-insensitive), at most `limit`.

    Accepts '#AI #Tech', 'AI, Tech' or mixed input. For Shorts, #Shorts is kept inside the limit.
    """
    candidates = _HASHTAG_RE.findall(raw or "")
    if not candidates:
        candidates = [re.sub(r"\W", "", w) for w in re.split(r"[,\s]+", raw or "")]
    seen: set[str] = set()
    cleaned: list[str] = []
    for word in candidates:
        if not word or word.isdigit() or word.lower() in seen or word.lower() in _LOW_VALUE_HASHTAGS:
            continue
        seen.add(word.lower())
        cleaned.append(word[:50])
    if is_short and "shorts" not in seen:
        cleaned = cleaned[: max(limit - 1, 0)] + ["Shorts"]
    return " ".join(f"#{w}" for w in cleaned[:limit])


def count_hashtags(text: str) -> int:
    return len(_HASHTAG_RE.findall(text or ""))


def build_final_description(description: str, hashtags: str) -> str:
    """Description exactly as uploaded: the saved hashtags are appended if they aren't in it yet."""
    desc = (description or "").strip()
    present = {h.lower() for h in _HASHTAG_RE.findall(desc)}
    missing = [f"#{h}" for h in _HASHTAG_RE.findall(hashtags or "") if h.lower() not in present]
    if missing:
        desc = f"{desc}\n\n{' '.join(missing)}".strip()
    return desc[:5000]


_TITLE_STOPWORDS = frozenset(
    "a an the and or but of to in on for with from by at as is are was were be this that it its your you "
    "how what why when which who into about every should can will just hai ka ki ke se mein aur".split()
)
_CURIOSITY_WORDS = frozenset(
    "why how kya kaise kyun mistake mistakes truth real vs secretly actually nobody stop never before after "
    "without wrong hidden finally".split()
)
_BENEFIT_WORDS = frozenset("free fast easy simple best new better faster cheaper step guide save earn".split())


@dataclass
class TitleScore:
    title: str
    score: int
    reasons: list[str] = field(default_factory=list)


def main_keyword_for_titles(titles: list[str], fallback: str = "") -> str:
    """The keyword most title options agree on (a good proxy for the search term the video targets)."""
    counts: dict[str, int] = {}
    for title in titles:
        for word in set(re.findall(r"[A-Za-z0-9]+", title.lower())):
            if len(word) > 1 and word not in _TITLE_STOPWORDS:
                counts[word] = counts.get(word, 0) + 1
    if not counts:
        return fallback.lower()
    best = max(counts.items(), key=lambda kv: (kv[1], len(kv[0])))
    return best[0] if best[1] > 1 or not fallback else fallback.lower()


def score_title(title: str, keyword: str = "", is_short: bool = False) -> TitleScore:
    """Score a title 0-100 on what drives clicks from search and the home feed, with reasons."""
    clean = (title or "").strip()
    reasons: list[str] = []
    score = 50
    ideal = 55 if is_short else 65
    length = len(clean)
    if 25 <= length <= ideal:
        score += 15
        reasons.append(f"Good length ({length} chars) - fully visible on phones")
    elif length > ideal:
        score -= min(25, (length - ideal) // 2 + 5)
        reasons.append(f"Long ({length} chars): phones cut it after about {ideal}")
    else:
        score -= 10
        reasons.append("Very short: add the benefit or result")

    lower = clean.lower()
    kw = keyword.strip().lower()
    if kw:
        pos = lower.find(kw)
        if 0 <= pos < 40:
            score += 15
            reasons.append(f"Main keyword '{keyword}' near the start")
        elif pos >= 40:
            score += 5
            reasons.append(f"Keyword '{keyword}' is late; move it earlier")
        else:
            score -= 10
            reasons.append(f"Missing main keyword '{keyword}'")

    words = set(re.findall(r"[a-z]+", lower))
    if re.search(r"\d", clean):
        score += 8
        reasons.append("Specific number")
    if "?" in clean or words & _CURIOSITY_WORDS:
        score += 7
        reasons.append("Creates curiosity")
    if words & _BENEFIT_WORDS:
        score += 5
        reasons.append("Clear benefit")
    caps = [w for w in re.findall(r"\b[A-Z]{4,}\b", clean)]
    if len(caps) >= 2:
        score -= 10
        reasons.append("Too many ALL-CAPS words")
    if any(p.search(clean) for p in _CLICKBAIT_PATTERNS):
        score -= 25
        reasons.append("Clickbait phrasing (can hurt reach and trust)")
    return TitleScore(title=clean, score=max(0, min(100, score)), reasons=reasons)


def rank_titles(titles: list[str], keyword: str = "", is_short: bool = False) -> list[TitleScore]:
    """Deduplicate and sort title options best-first."""
    unique = list(dict.fromkeys(t.strip() for t in titles if t and t.strip()))
    kw = keyword or main_keyword_for_titles(unique)
    scored = [score_title(t, kw, is_short) for t in unique]
    # Stable sort keeps the original order between equal scores.
    return sorted(scored, key=lambda ts: -ts.score)


@dataclass
class SEOPackage:
    """Complete YouTube SEO metadata bundle grounded in actual video content."""

    title_suggestions: list[str]
    selected_title: str
    description: str
    tags: str
    hashtags: str
    chapters: str
    keywords: str = ""  # main search keyword first, then related phrases (comma-separated)
    pinned_comment: str = ""  # suggested first comment to pin after upload
    thumbnail_text: str = ""  # 2-4 words for the thumbnail that complement (not repeat) the title


def seo_extras(pkg: "SEOPackage") -> dict[str, str]:
    """The newer SEO fields, ready to pass to save_seo_package(**seo_extras(pkg))."""
    return {
        "seo_keywords": pkg.keywords,
        "seo_pinned_comment": pkg.pinned_comment,
        "seo_thumbnail_text": pkg.thumbnail_text,
    }


def _pinned_comment(language_key: str, topic: str) -> str:
    topic = topic.strip().rstrip(".?!")[:70]
    if language_key == "Hindi":
        return f"{topic} पर आपका क्या अनुभव है? कमेंट में बताइए, और अगला वीडियो किस पर चाहिए? 👇"
    if language_key == "English":
        return f"What's your experience with {topic}? Tell me in the comments, and what should the next video cover? 👇"
    return f"{topic} ke baare mein aapka kya experience hai? Comment mein batao, aur next video kis topic par chahiye? 👇"


def _filter_relevant_hashtags(hashtags: str, idea: dict[str, Any], extra_context: str = "") -> tuple[str, list[str]]:
    """Drop hashtags that the video doesn't cover. Returns (kept hashtags, dropped)."""
    from services.content_checks_service import irrelevant_hashtags

    context = " ".join([
        str(idea.get("title") or ""), str(idea.get("category") or ""), str(idea.get("notes") or ""),
        str(idea.get("script_draft") or "")[:6000], extra_context,
    ])
    dropped = irrelevant_hashtags(hashtags, context)
    kept = " ".join(t for t in hashtags.split() if t not in dropped)
    return kept, dropped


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

    # Hashtags check: count what YouTube will actually see (title + final description).
    hashtag_list = re.findall(r"#\w+", seo_hashtags or "")
    uploaded_count = count_hashtags(title_clean) + count_hashtags(build_final_description(desc_clean, seo_hashtags))
    if uploaded_count > YOUTUBE_MAX_HASHTAGS:
        errors.append(
            f"{uploaded_count} hashtags in title + description: YouTube ignores ALL hashtags above "
            f"{YOUTUBE_MAX_HASHTAGS}. Keep 3-5 focused ones."
        )
        checks.append({"Check": "Hashtags", "Status": "FAIL", "Details": f"{uploaded_count} hashtags"})
    elif len(hashtag_list) > RECOMMENDED_MAX_HASHTAGS:
        warnings.append("More than 5 hashtags. Only the first 3 show above the title; keep 3-5 focused ones.")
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
    from core.languages import language_for_idea

    lang = language_for_idea(idea).key
    base_title = (idea.get("title") or "Video Guide").strip()[:90]
    category = (idea.get("category") or "AI").strip()
    audience = (idea.get("target_audience") or "learners and creators").strip()
    notes = (idea.get("notes") or "").strip()
    chapters = build_chapter_timestamps(idea)

    title_options = [
        base_title[:100],
        f"{base_title[:75]} ({category} Guide)"[:100],
        f"{category} Explained: {base_title[:75]}"[:100],
        f"How {base_title[:78]} Works" + (f" ({lang})" if lang != "English" else ""),
    ]
    title_options = [t[:100] for t in title_options]
    unique_titles = [
        ts.title
        for ts in rank_titles(title_options, keyword=category, is_short=idea.get("script_format") == "Shorts (30-60s)")
    ]

    clean_cat_tag = re.sub(r"[^a-zA-Z0-9]", "", category) or "Tech"
    title_tag = "".join(w.capitalize() for w in re.findall(r"[A-Za-z0-9]+", base_title)[:3])
    lang_tag = f" #{lang}" if lang != "English" else ""
    hashtags = normalize_hashtags(
        f"#{clean_cat_tag} #{title_tag}{lang_tag}",
        is_short=idea.get("script_format") == "Shorts (30-60s)",
    )

    intro = {
        "Hindi": f"इस वीडियो में: {base_title}।",
        "English": f"In this video: {base_title}.",
    }.get(lang, f"Is video mein hum detail mein samjhenge: {base_title}.")
    desc_parts = [intro, f"Target audience: {audience}."]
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

    main_kw = main_keyword_for_titles([base_title], category)
    keywords = [
        main_kw.lower(),
        category.lower(),
        *([lang.lower()] if lang != "English" else []),
        "explained",
        *[w.lower().strip(".,:!?") for w in base_title.split()[:5] if len(w) > 3],
    ]
    tags = ", ".join(dict.fromkeys(k for k in keywords if k))[:500]
    from services.thumbnail_service import short_hook_from_title

    return SEOPackage(
        title_suggestions=unique_titles,
        selected_title=unique_titles[0],
        description=description,
        tags=tags,
        hashtags=hashtags,
        chapters=chapters,
        keywords=", ".join(dict.fromkeys(k for k in (main_kw.lower(), category.lower()) if k))[:300],
        pinned_comment=_pinned_comment(lang, base_title),
        thumbnail_text=short_hook_from_title(base_title)[:80],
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
    from core.languages import language_for_idea

    lang = language_for_idea(idea)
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
- Video language: {lang.label} (write the description and pinned comment in this language; titles may mix in the English search terms people type)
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
  "title_suggestions": ["4 to 5 distinct honest titles: main search keyword in the first 40 characters, a clear benefit or curiosity gap that the video really delivers, under 60 characters for Shorts and under 70 for long-form"],
  "description": "First 2 lines (shown in search) must state the payoff and contain the main keyword. Then summary + key takeaways in natural language",
  "tags": "comma, separated: exact main keyword, close variants, Hinglish and English spellings people search, under 450 chars",
  "hashtags": "3 to 5 hashtags, most important first (only the first 3 appear above the title): 1 broad topic tag + 2-3 specific tags people actually search for this topic. No generic spam like #viral #trending #fyp",
  "chapters": "Use/refine the baseline 00:00 chapters for long-form, or empty string for Shorts",
  "keywords": "main search keyword first, then 3-5 related phrases people search, comma-separated",
  "pinned_comment": "one friendly question in the video's language that invites viewers to share their own experience with this topic or suggest the next video. No links, no asking for likes or subscribes",
  "thumbnail_text": "2-4 punchy words for the thumbnail that add curiosity and do NOT repeat the title. Roman (English) letters only, even for Hindi videos"
}}
Every hashtag, tag and keyword must be about what this script actually covers: no unrelated trending names or topics."""

    raw = provider.generate(system_prompt=system_prompt, user_prompt=user_prompt, json_mode=True, temperature=0.45)
    parsed = parse_json_response(raw)

    raw_titles = parsed.get("title_suggestions") or []
    titles = [str(t).strip()[:100] for t in raw_titles if str(t).strip()]
    if not titles:
        raise AIProviderError("AI provider did not return any title_suggestions.")
    titles = [ts.title for ts in rank_titles(titles, is_short=idea.get("script_format") == "Shorts (30-60s)")]

    chapters = str(parsed.get("chapters") or baseline_chapters).strip()
    if idea.get("script_format") != "Shorts (30-60s)" and chapters and not chapters.startswith("00:00"):
        chapters = baseline_chapters

    is_short = idea.get("script_format") == "Shorts (30-60s)"
    keywords = str(parsed.get("keywords") or "").strip()[:300]
    raw_hashtags = normalize_hashtags(str(parsed.get("hashtags") or ""), is_short=False, limit=8)
    kept, dropped = _filter_relevant_hashtags(raw_hashtags, idea, extra_context=" ".join(titles) + " " + keywords)
    if dropped:
        logger.info("Dropped off-topic hashtags", extra={"context": {"idea_id": idea.get("id"), "dropped": dropped}})
    if not kept.strip():
        kept = generate_local_seo_package(idea).hashtags
    hashtags = normalize_hashtags(kept, is_short=is_short)
    description = str(parsed.get("description") or "").strip()
    if chapters and chapters not in description:
        description = f"{description}\n\nChapters:\n{chapters}".strip()
    description = build_final_description(description, hashtags)

    tags = str(parsed.get("tags") or "").strip()[:500]
    thumb_text = " ".join(re.sub(r"[\u0900-\u097f]+", " ", str(parsed.get("thumbnail_text") or "")).split())
    if not thumb_text or len(thumb_text.split()) > 5:
        from services.thumbnail_service import short_hook_from_title

        thumb_text = short_hook_from_title(titles[0])
    pinned = str(parsed.get("pinned_comment") or "").strip()
    if not pinned or re.search(r"https?://|www\.", pinned):
        pinned = _pinned_comment(lang.key, str(idea.get("title") or titles[0]))
    return SEOPackage(
        title_suggestions=titles[:5],
        selected_title=titles[0],
        description=description[:5000],
        tags=tags,
        hashtags=hashtags,
        chapters=chapters,
        keywords=keywords or main_keyword_for_titles(titles, str(idea.get("category") or "")),
        pinned_comment=pinned[:500],
        thumbnail_text=thumb_text[:80],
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
    seo_keywords: str | None = None,
    seo_pinned_comment: str | None = None,
    seo_thumbnail_text: str | None = None,
) -> tuple[bool, str]:
    """Validate and persist SEO metadata fields to SQLite (None = keep the stored value)."""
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
        if seo_keywords is not None:
            updates["seo_keywords"] = validate_optional_text(seo_keywords, "Keywords", max_length=300)
        if seo_pinned_comment is not None:
            updates["seo_pinned_comment"] = validate_optional_text(seo_pinned_comment, "Pinned comment", max_length=500)
        if seo_thumbnail_text is not None:
            updates["seo_thumbnail_text"] = validate_optional_text(seo_thumbnail_text, "Thumbnail text", max_length=80)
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
