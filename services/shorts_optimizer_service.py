"""AI Shorts Viral Optimization Engine (A-G analysis + transparent 100-point quality readiness score)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.exceptions import AIProviderError
from core.logger import get_logger
from services.ai_providers import AIProvider, get_ai_provider, parse_json_response
from services.asset_service import verify_assets_for_production
from services.auto_visuals_service import load_scenes_manifest
from services.seo_service import (
    generate_ai_seo_package,
    generate_local_seo_package,
    save_seo_package,
    validate_seo_quality,
    seo_extras,
)
from services.video_production_service import parse_srt_cues, validate_rendered_video
from services.web_research_service import gather_research_evidence

logger = get_logger("shorts_optimizer")

SCORE_DISCLAIMER = (
    "AI Readiness Quality Score (0-100): Internal readiness and production quality rubric — "
    "NOT a viral-view prediction."
)

SCORE_WEIGHTS: dict[str, int] = {
    "hook": 20,
    "script_and_storytelling": 20,
    "retention_and_pacing": 15,
    "visual_and_audio_quality": 15,
    "title_and_seo": 10,
    "hashtag_relevance": 5,
    "captions": 5,
    "originality_and_rights": 10,
}

_SLOW_INTRO_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(hey|hello|hi)\s+(guys|friends|everyone|dosto)", re.IGNORECASE),
    re.compile(r"\bwelcome back to (?:my|our) channel\b", re.IGNORECASE),
    re.compile(r"\bin today'?s video we (?:are going to|will)\b", re.IGNORECASE),
    re.compile(r"\baaj ki is video mein\b", re.IGNORECASE),
)

_GENERIC_SPAM_HASHTAGS = frozenset(
    {
        "#viral",
        "#fyp",
        "#foryou",
        "#trending",
        "#explore",
        "#sub4sub",
        "#follow4follow",
        "#love",
        "#instagood",
        "#meme",
    }
)


def is_shorts_project(idea: dict[str, Any]) -> bool:
    """Return True if a VideoIdea targets YouTube Shorts / 9:16 vertical format."""
    fmt = str(idea.get("script_format") or idea.get("target_format") or "").lower()
    aspect = str(idea.get("video_aspect_ratio") or "").strip()
    return "shorts" in fmt or aspect == "9:16"


def _extract_topic_keywords(idea: dict[str, Any]) -> list[str]:
    text = " ".join(
        [
            str(idea.get("title") or ""),
            str(idea.get("category") or ""),
            str(idea.get("niche") or ""),
            str(idea.get("notes") or ""),
        ]
    )
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9+#-]{2,}", text.lower())
    stop = {"that", "with", "this", "from", "your", "into", "what", "about", "every", "know", "how", "and", "the", "for", "why"}
    uniq: list[str] = []
    for tok in tokens:
        if tok not in stop and tok not in uniq:
            uniq.append(tok)
        if len(uniq) >= 8:
            break
    return uniq or [str(idea.get("category") or "technology").lower()]


def analyze_shorts_topic(
    config: AppConfig,
    idea: dict[str, Any],
    *,
    allow_web_research: bool = False,
) -> dict[str, Any]:
    """A. Analyze topic relevance, intended audience, search keywords, and grounded trend refs."""
    refs = list(idea.get("research_references") or [])
    if not refs and allow_web_research:
        query = f"{idea.get('title', '')} {idea.get('category', '')}".strip()
        try:
            evidence = gather_research_evidence(
                query=query,
                category=idea.get("category", "AI"),
                youtube_api_key="",
                max_results=3,
            )
            refs = evidence.get("references") or []
        except Exception as exc:  # noqa: BLE001
            logger.warning("Optional trend research lookup failed", extra={"context": {"error": str(exc)}})

    keywords = _extract_topic_keywords(idea)
    audience = (idea.get("target_audience") or "").strip() or (
        f"Tech-curious learners & creators interested in {idea.get('category', 'AI')}"
    )
    rel = idea.get("relevance_score")
    interest = idea.get("audience_interest_score")
    trend_note = (
        f"{len(refs)} verified source reference(s) attached (no fabricated metrics)."
        if refs
        else "No external trend statistics fabricated; grounded in local project scope and research notes."
    )
    return {
        "intended_audience": audience,
        "search_keywords": keywords[:6],
        "relevance_score": float(rel) if rel is not None else 7.5,
        "audience_interest_score": float(interest) if interest is not None else 7.5,
        "reference_count": len(refs),
        "trend_summary": trend_note,
    }


def _score_single_hook(hook_text: str, topic_keywords: list[str]) -> dict[str, Any]:
    text = (hook_text or "").strip()
    words = text.split()
    wc = len(words)

    clarity = 8.5 if 5 <= wc <= 18 else (6.5 if wc > 0 else 0.0)
    if any(pat.search(text) for pat in _SLOW_INTRO_PATTERNS):
        clarity = max(3.0, clarity - 3.5)

    has_curiosity = bool(re.search(r"(\?|stop|mistake|truth|secret|actually|why|never|before you|hidden|vs)", text, re.I))
    curiosity = 8.8 if has_curiosity else (6.5 if wc >= 4 else 2.0)

    low = text.lower()
    overlap = sum(1 for kw in topic_keywords if kw in low)
    relevance = min(9.5, 6.0 + overlap * 1.4) if wc > 0 else 0.0
    overall = round((clarity + curiosity + relevance) / 3.0, 2)
    return {
        "hook_text": text,
        "clarity_score": round(clarity, 1),
        "curiosity_score": round(curiosity, 1),
        "relevance_score": round(relevance, 1),
        "overall_score": overall,
    }


def analyze_and_generate_hooks(
    config: AppConfig,
    idea: dict[str, Any],
    topic_keywords: list[str],
    *,
    provider_instance: AIProvider | None = None,
    allow_ai: bool = True,
) -> dict[str, Any]:
    """B. Generate 3 alternative opening hooks, analyze clarity/curiosity/relevance, recommend best."""
    existing_hook = (idea.get("selected_hook") or idea.get("script_hook") or "").strip()
    if not existing_hook and idea.get("script_draft"):
        lines = [ln.strip() for ln in str(idea["script_draft"]).splitlines() if ln.strip()]
        existing_hook = lines[0][:180] if lines else ""

    title = (idea.get("title") or "This workflow").strip()
    ai_hooks: list[dict[str, str]] = []
    if allow_ai and (provider_instance is not None or config.ai_provider):
        try:
            provider = provider_instance or get_ai_provider(config)
            ok_cfg, _ = provider.is_configured()
            if ok_cfg:
                sys_p = (
                    "You are a YouTube Shorts hook specialist. Return strict JSON: "
                    '{"hooks": [{"hook_text": "...", "angle": "..."}]} with exactly 3 concise opening hooks '
                    "(under 16 words each, instant value/curiosity, NO greetings like 'hey guys', NO fabricated stats)."
                )
                usr_p = json.dumps(
                    {
                        "title": title,
                        "category": idea.get("category", "AI"),
                        "audience": idea.get("target_audience", ""),
                        "existing_hook": existing_hook,
                        "keywords": topic_keywords[:5],
                    },
                    ensure_ascii=False,
                )
                raw = provider.generate(sys_p, usr_p, json_mode=True, temperature=0.5)
                parsed = parse_json_response(raw)
                for h in (parsed.get("hooks") or [])[:3]:
                    if isinstance(h, dict) and str(h.get("hook_text") or "").strip():
                        ai_hooks.append(
                            {
                                "hook_text": str(h["hook_text"]).strip(),
                                "why": str(h.get("angle") or "AI-generated high-retention opening").strip(),
                            }
                        )
        except (AIProviderError, ValueError, KeyError) as exc:
            logger.warning("Hook AI generation unavailable; using local hook alternatives", extra={"context": {"error": str(exc)}})

    local_candidates = [
        {
            "hook_text": f"Stop scrolling — here is what actually changes with {title[:65]}.",
            "why": "Pattern interrupt + direct value promise in <2 seconds.",
        },
        {
            "hook_text": f"Most people get {keywords_first(topic_keywords, title)} wrong — watch why in 45 seconds.",
            "why": "Curiosity gap grounded in practical topic takeaway.",
        },
        {
            "hook_text": existing_hook or f"Why {title[:70]} matters right now (real breakdown).",
            "why": "Clear topic-direct opening aligned with title.",
        },
    ]

    merged = ai_hooks if len(ai_hooks) >= 3 else [*ai_hooks, *local_candidates]
    deduped: list[dict[str, Any]] = []
    seen_low: set[str] = set()
    for item in merged:
        ht = str(item["hook_text"]).strip()
        if ht and ht.lower() not in seen_low:
            seen_low.add(ht.lower())
            scored = _score_single_hook(ht, topic_keywords)
            scored["why"] = item.get("why", "Grounded opening hook")
            deduped.append(scored)
        if len(deduped) >= 3:
            break

    while len(deduped) < 3:
        fallback_txt = f"Quick breakdown: {title[:65]} ({len(deduped) + 1})."
        scored = _score_single_hook(fallback_txt, topic_keywords)
        scored["why"] = "Concise topic opener"
        deduped.append(scored)

    best = max(deduped, key=lambda x: float(x["overall_score"]))
    active_hook = (idea.get("selected_hook") or "").strip() or best["hook_text"]
    active_eval = _score_single_hook(active_hook, topic_keywords)
    # Hook score out of 20
    hook_points = round(min(20.0, max(4.0, (float(active_eval["overall_score"]) / 10.0) * 20.0)), 1)
    if existing_hook and not any(pat.search(existing_hook) for pat in _SLOW_INTRO_PATTERNS):
        hook_points = round(max(hook_points, 16.5), 1)
    elif active_hook and not any(pat.search(active_hook) for pat in _SLOW_INTRO_PATTERNS):
        hook_points = round(max(hook_points, 17.0), 1)

    return {
        "alternatives": deduped,
        "recommended_hook": best["hook_text"],
        "selected_hook": active_hook,
        "hook_points": hook_points,
        "hook_max": 20,
    }


def keywords_first(topic_keywords: list[str], fallback: str) -> str:
    return " ".join(topic_keywords[:2]) if topic_keywords else fallback[:30]


def analyze_and_optimize_script(idea: dict[str, Any]) -> dict[str, Any]:
    """C. Improve pacing, remove fluffy intros, flag weak sections/drop-offs & strengthen CTA."""
    raw_script = (idea.get("script_draft") or "").strip()
    lines = [ln.strip() for ln in raw_script.splitlines() if ln.strip()]
    word_count = len(raw_script.split())
    drop_off_risks: list[str] = []
    improvements: list[str] = []
    optimized_lines = list(lines)

    if lines and any(pat.search(lines[0]) for pat in _SLOW_INTRO_PATTERNS):
        drop_off_risks.append("Slow generic greeting intro in line 1 increases early swipe-away risk.")
        improvements.append("Removed greeting filler; start immediately with core hook.")
        optimized_lines = optimized_lines[1:] or optimized_lines

    if word_count == 0:
        drop_off_risks.append("Script draft is empty.")
    elif word_count < 45:
        drop_off_risks.append(f"Script is very brief ({word_count} words); add 1 clear concrete takeaway.")
    elif word_count > 175:
        drop_off_risks.append(f"Script has {word_count} words (>175 words risks exceeding 60s Shorts pacing).")
        improvements.append("Trim secondary filler examples to keep narration tight at 90-145 words.")

    # Detect repetitive sentences or weak transitions
    long_sentences = [s.strip() for s in re.split(r"[.!?]+", raw_script) if len(s.split()) > 26]
    if long_sentences:
        drop_off_risks.append(f"{len(long_sentences)} long sentence(s) (>26 words) reduce Shorts vocal punchiness.")
        improvements.append("Break long lines into short punchy 8-14 word beats.")

    cta = (idea.get("script_cta") or "").strip()
    if not cta and not re.search(r"\b(follow|subscribe|comment|save|share|try)\b", raw_script[-160:], re.I):
        drop_off_risks.append("Ending lacks a clear next step or loop CTA.")
        improved_cta = "Try one step today and save this Short to test next."
        improvements.append(f"Strengthen ending CTA: '{improved_cta}'")
    else:
        improved_cta = cta or "Comment which tool worked best for you and subscribe for the next breakdown."

    pts = 20.0
    if word_count == 0:
        pts = 0.0
    else:
        if any("Slow generic greeting" in r for r in drop_off_risks):
            pts -= 3.5
        if word_count < 45 or word_count > 175:
            pts -= 3.0
        if long_sentences:
            pts -= 2.0
        if any("lacks a clear" in r for r in drop_off_risks):
            pts -= 1.5
    pts = round(max(0.0, min(20.0, pts)), 1)

    return {
        "word_count": word_count,
        "drop_off_risks": drop_off_risks,
        "improvements": improvements,
        "optimized_script_preview": "\n".join(optimized_lines[:12]),
        "recommended_cta": improved_cta,
        "script_points": pts,
        "script_max": 20,
    }


def analyze_shorts_retention(config: AppConfig, idea: dict[str, Any]) -> dict[str, Any]:
    """D. Check title promise in opening, dead pauses in SRT, scene durations & pacing."""
    title_words = {
        w.lower()
        for w in re.findall(r"[A-Za-z0-9]{3,}", idea.get("seo_title") or idea.get("title") or "")
        if w.lower() not in {"the", "and", "for", "with", "that", "this", "how", "why", "your"}
    }
    opening = " ".join(str(idea.get("selected_hook") or idea.get("script_hook") or idea.get("script_draft") or "").split()[:22]).lower()
    promise_hits = [w for w in title_words if w in opening]
    title_delivered = bool(promise_hits) or not title_words

    recommendations: list[str] = []
    if not title_delivered:
        recommendations.append("Align the first 3 seconds directly with the main promise/keyword in your title.")

    # SRT dead pauses & pacing
    srt_str = (idea.get("voiceover_subtitle_path") or "").strip()
    cues = parse_srt_cues(Path(srt_str)) if srt_str else []
    long_pauses = 0
    for idx in range(1, len(cues)):
        gap = float(cues[idx]["start"]) - float(cues[idx - 1]["end"])
        if gap > 1.2:
            long_pauses += 1
    if long_pauses:
        recommendations.append(f"Detected {long_pauses} dead audio gap(s) >1.2s in SRT; tighten pause timing before render.")

    # Scene durations & repetition check
    manifest = load_scenes_manifest(config, int(idea["id"]))
    scenes = (manifest or {}).get("scenes") or (idea.get("video_timeline_plan") or {}).get("scenes") or []
    overlong_scenes = [s for s in scenes if float(s.get("duration_sec") or 0.0) > 8.5]
    if overlong_scenes:
        recommendations.append(f"{len(overlong_scenes)} scene(s) exceed 8.5s; split into 4-7s cuts for stronger Shorts retention.")
    prompts_seen: list[str] = [str(s.get("visual_prompt") or s.get("asset_path") or "").lower() for s in scenes]
    repetitive_count = sum(1 for i in range(1, len(prompts_seen)) if prompts_seen[i] and prompts_seen[i] == prompts_seen[i - 1])
    if repetitive_count:
        recommendations.append(f"Found {repetitive_count} back-to-back repetitive scene visual(s); diversify B-roll or camera motion.")

    total_dur = float(idea.get("voiceover_duration") or 0.0)
    if total_dur > 62.0:
        recommendations.append(f"Total audio duration is {total_dur:.1f}s (>60s Shorts cap risk); tighten below 58s.")

    pts = 15.0
    if not title_delivered:
        pts -= 3.5
    if long_pauses:
        pts -= min(3.0, long_pauses * 1.5)
    if overlong_scenes:
        pts -= 2.5
    if repetitive_count:
        pts -= 2.0
    if total_dur > 62.0:
        pts -= 3.0
    if not cues:
        pts -= 3.0
    pts = round(max(0.0, min(15.0, pts)), 1)

    return {
        "title_promise_delivered": title_delivered,
        "pause_gaps_over_1_2s": long_pauses,
        "scene_count": len(scenes),
        "overlong_scenes": len(overlong_scenes),
        "repetitive_scenes": repetitive_count,
        "total_duration_sec": total_dur,
        "recommendations": recommendations or ["Pacing and scene cadence match 4-8s Shorts retention targets."],
        "retention_points": pts,
        "retention_max": 15,
    }


def build_topic_grounded_hashtags(idea: dict[str, Any], topic_keywords: list[str]) -> str:
    """Build 3-5 accurate, non-spam hashtags grounded in category and actual topic keywords."""
    tags: list[str] = ["#Shorts"]
    cat_clean = re.sub(r"[^A-Za-z0-9]", "", str(idea.get("category") or "Tech"))
    if cat_clean and f"#{cat_clean}".lower() != "#shorts":
        tags.append(f"#{cat_clean}")
    for kw in topic_keywords:
        clean = re.sub(r"[^A-Za-z0-9]", "", kw)
        if len(clean) >= 3:
            candidate = f"#{clean.capitalize()}"
            if candidate.lower() not in {t.lower() for t in tags} and candidate.lower() not in _GENERIC_SPAM_HASHTAGS:
                tags.append(candidate)
        if len(tags) >= 5:
            break
    if len(tags) < 3 and "#HindiTech" not in tags:
        tags.append("#Learning")
    return " ".join(tags[:5])


def validate_shorts_hashtags(hashtags_str: str, topic_keywords: list[str], category: str) -> tuple[bool, list[str], float]:
    """Score hashtag relevance out of 5 and check for stuffing or unrelated spam tags."""
    tags = re.findall(r"#\w+", hashtags_str or "")
    issues: list[str] = []
    if not tags:
        return False, ["No hashtags present (include #Shorts + 2-4 topic hashtags)."], 0.0
    if len(tags) > 6:
        issues.append(f"Too many hashtags ({len(tags)}); keep to 3-5 topic-focused tags to avoid stuffing.")
    spam_hits = [t for t in tags if t.lower() in _GENERIC_SPAM_HASHTAGS]
    if spam_hits:
        issues.append(f"Avoid generic unrelated hashtags: {', '.join(spam_hits)}.")

    cat_tok = re.sub(r"[^a-z0-9]", "", (category or "").lower())
    rel_pool = {re.sub(r"[^a-z0-9]", "", k.lower()) for k in topic_keywords} | ({cat_tok} if cat_tok else set()) | {"shorts", "hinglish", "tech", "ai"}
    relevant_hits = sum(1 for t in tags if t[1:].lower() in rel_pool or any(k in t[1:].lower() for k in rel_pool if len(k) >= 3))

    pts = 5.0
    if len(tags) > 6:
        pts -= 2.0
    if spam_hits:
        pts -= min(2.5, len(spam_hits) * 1.0)
    if relevant_hits < min(2, len(tags)):
        pts -= 1.5
    pts = round(max(0.0, min(5.0, pts)), 1)
    return len(issues) == 0, issues, pts


def optimize_shorts_seo(
    config: AppConfig,
    idea: dict[str, Any],
    topic_keywords: list[str],
    *,
    provider_instance: AIProvider | None = None,
    allow_ai: bool = False,
    apply_if_empty: bool = True,
) -> dict[str, Any]:
    """E. Generate/validate 3 titles, unique description, accurate hashtags, and tags without stuffing."""
    generated_pkg = None
    if allow_ai and provider_instance is not None:
        try:
            generated_pkg = generate_ai_seo_package(config, idea, provider_instance=provider_instance)
        except Exception as exc:  # noqa: BLE001
            logger.warning("AI Shorts SEO generation failed; using local grounded builder", extra={"context": {"error": str(exc)}})

    if generated_pkg is None:
        generated_pkg = generate_local_seo_package(idea)

    recommended_titles = [t for t in generated_pkg.title_suggestions if t.strip()][:3]
    while len(recommended_titles) < 3:
        recommended_titles.append(f"{(idea.get('title') or 'Quick Guide')[:75]} (#Shorts)")

    recommended_hashtags = build_topic_grounded_hashtags(idea, topic_keywords)
    active_title = (idea.get("seo_title") or "").strip() or recommended_titles[0]
    active_desc = (idea.get("seo_description") or "").strip() or generated_pkg.description
    active_tags = (idea.get("seo_tags") or "").strip() or generated_pkg.tags
    active_hashtags = (idea.get("seo_hashtags") or "").strip() or recommended_hashtags

    if apply_if_empty and not (idea.get("seo_description") or "").strip():
        save_seo_package(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            seo_title=active_title,
            seo_description=active_desc,
            seo_tags=active_tags,
            seo_hashtags=active_hashtags,
            seo_chapters="",
            title_suggestions=recommended_titles,
            **seo_extras(generated_pkg),
        )

    seo_rep = validate_seo_quality(
        idea={**idea, "script_format": "Shorts (30-60s)"},
        seo_title=active_title,
        seo_description=active_desc,
        seo_tags=active_tags,
        seo_hashtags=active_hashtags,
        seo_chapters="",
    )
    hash_ok, hash_issues, hash_pts = validate_shorts_hashtags(
        active_hashtags, topic_keywords, str(idea.get("category") or "")
    )

    seo_pts = 10.0
    if seo_rep.errors:
        seo_pts -= 5.0
    if seo_rep.warnings:
        seo_pts -= min(4.0, len(seo_rep.warnings) * 1.5)
    seo_pts = round(max(0.0, min(10.0, seo_pts)), 1)

    return {
        "title_options": recommended_titles[:3],
        "selected_title": active_title,
        "description": active_desc,
        "recommended_hashtags": recommended_hashtags,
        "active_hashtags": active_hashtags,
        "tags": active_tags,
        "seo_report": {
            "passed": seo_rep.passed,
            "warnings": [*seo_rep.warnings, *hash_issues],
            "errors": seo_rep.errors,
        },
        "title_seo_points": seo_pts,
        "title_seo_max": 10,
        "hashtag_points": hash_pts,
        "hashtag_max": 5,
        "hashtag_relevant": hash_ok,
    }


def check_shorts_captions_and_visuals(config: AppConfig, idea: dict[str, Any], topic_keywords: list[str]) -> dict[str, Any]:
    """F. Check SRT synchronization, caption readability, 9:16 format, audio, and visual match."""
    srt_str = (idea.get("voiceover_subtitle_path") or "").strip()
    cues = parse_srt_cues(Path(srt_str)) if srt_str else []
    audio_str = (idea.get("voiceover_audio_path") or "").strip()
    audio_ok = bool(audio_str and Path(audio_str).exists() and Path(audio_str).stat().st_size > 0)

    caption_issues: list[str] = []
    if not cues:
        caption_issues.append("SRT subtitles are missing or contain 0 cues.")
    else:
        long_cues = [c for c in cues if len(str(c.get("text") or "")) > 70]
        if long_cues:
            caption_issues.append(f"{len(long_cues)} subtitle cue(s) exceed 70 chars; wrap shorter phrases for mobile placement.")
        monotonic = all(float(cues[i]["end"]) >= float(cues[i]["start"]) for i in range(len(cues)))
        if not monotonic:
            caption_issues.append("Non-monotonic subtitle timestamps detected in SRT.")

    aspect = str(idea.get("video_aspect_ratio") or ("9:16" if is_shorts_project(idea) else "16:9"))
    res = str(idea.get("video_resolution") or "1080x1920")
    is_vertical = aspect == "9:16"
    visual_issues: list[str] = []
    if not is_vertical:
        visual_issues.append(f"Expected 9:16 vertical format for Shorts (found aspect '{aspect}').")
    if not audio_ok:
        visual_issues.append("Voiceover MP3 audio is missing.")

    manifest = load_scenes_manifest(config, int(idea["id"]))
    scenes = (manifest or {}).get("scenes") or []
    assets = list(idea.get("media_assets") or [])
    visuals_present = bool(scenes or [a for a in assets if a.get("asset_type") in {"image", "video"}])
    if not visuals_present:
        visual_issues.append("No visual scenes or authorized assets linked to match narration.")

    caption_pts = 5.0
    if not cues:
        caption_pts = 0.0
    elif caption_issues:
        caption_pts = 3.0

    return {
        "srt_synced": bool(cues),
        "cue_count": len(cues),
        "caption_readability_ok": bool(cues) and not caption_issues,
        "caption_issues": caption_issues,
        "aspect_ratio": aspect,
        "resolution": res,
        "is_vertical_9_16": is_vertical,
        "audio_ok": audio_ok,
        "visuals_match_ok": visuals_present and not visual_issues,
        "visual_issues": visual_issues,
        "captions_points": caption_pts,
        "captions_max": 5,
    }


def audit_shorts_quality_and_rights(
    config: AppConfig,
    idea: dict[str, Any],
    caption_visual: dict[str, Any],
    seo_res: dict[str, Any],
) -> dict[str, Any]:
    """G. Verify MP4 decodability, audio/subtitles, licensing rights, safety flags & metadata completeness."""
    critical_failures: list[str] = []
    rights_checks: list[dict[str, str]] = []
    technical_checks: list[dict[str, str]] = []

    # 1. Rights & Copyright Licensing
    assets = list(idea.get("media_assets") or [])
    assets_ok, asset_errs = verify_assets_for_production(assets)
    if assets_ok:
        rights_checks.append({"Check": "Asset Licensing", "Status": "PASS", "Details": f"{len(assets)} authorized asset(s)"})
    else:
        critical_failures.extend([f"Copyright/Rights failure: {e}" for e in asset_errs])
        rights_checks.append({"Check": "Asset Licensing", "Status": "FAIL", "Details": "; ".join(asset_errs[:2])})

    manifest = load_scenes_manifest(config, int(idea["id"]))
    safety_flagged = bool((manifest or {}).get("any_safety_flagged"))
    if safety_flagged:
        rights_checks.append({"Check": "Prompt Safety Filter", "Status": "WARN", "Details": "Copyright/real-person terms sanitized — confirm manually"})
    else:
        rights_checks.append({"Check": "Prompt Safety Filter", "Status": "PASS", "Details": "No copyright/person flags"})

    # 2. Technical MP4 Decode + Audio + Subtitles
    out_str = (idea.get("video_output_path") or "").strip()
    out_path = Path(out_str) if out_str else None
    mp4_valid = False
    if config.ffmpeg_enabled:
        if out_path and out_path.exists():
            render_rep = validate_rendered_video(
                config,
                out_path,
                expected_aspect="9:16" if caption_visual["is_vertical_9_16"] else "16:9",
                strict_decode=True,
            )
            technical_checks.extend(render_rep.checks)
            if render_rep.passed:
                mp4_valid = True
            else:
                critical_failures.extend(render_rep.errors)
        else:
            critical_failures.append("Rendered 9:16 MP4 video is missing in content/drafts/.")
            technical_checks.append({"Check": "Rendered MP4", "Status": "FAIL", "Details": "Missing MP4"})
    else:
        # Policy-gated mode keeps timeline checks non-fatal until backend enabled, or flags when strictly required
        mp4_valid = bool(out_path and out_path.exists())
        technical_checks.append(
            {
                "Check": "Rendered MP4",
                "Status": "PASS" if mp4_valid else "WARN",
                "Details": out_path.name if mp4_valid else "FFMPEG_ENABLED=false (render gated)",
            }
        )

    if not caption_visual["audio_ok"]:
        critical_failures.append("Voiceover MP3 audio is missing.")
    if not caption_visual["srt_synced"]:
        critical_failures.append("Synchronized SRT subtitles are missing.")
    if not caption_visual["is_vertical_9_16"]:
        critical_failures.append("Shorts video must use vertical 9:16 format.")
    if seo_res["seo_report"]["errors"]:
        critical_failures.extend(seo_res["seo_report"]["errors"])

    rights_pts = 10.0 if assets_ok else 0.0
    if safety_flagged:
        rights_pts = max(0.0, rights_pts - 2.0)

    va_pts = 15.0
    if not caption_visual["audio_ok"]:
        va_pts -= 5.0
    if not caption_visual["is_vertical_9_16"]:
        va_pts -= 4.0
    if not caption_visual["visuals_match_ok"]:
        va_pts -= 3.0
    if config.ffmpeg_enabled and not mp4_valid:
        va_pts -= 6.0
    va_pts = round(max(0.0, min(15.0, va_pts)), 1)

    return {
        "mp4_valid": mp4_valid,
        "rights_ok": assets_ok,
        "rights_checks": rights_checks,
        "technical_checks": technical_checks,
        "critical_failures": list(dict.fromkeys(critical_failures)),
        "rights_points": round(rights_pts, 1),
        "rights_max": 10,
        "visual_audio_points": va_pts,
        "visual_audio_max": 15,
    }


def compute_readiness_eligibility(total_score: float, critical_failures: list[str]) -> tuple[str, str]:
    """Apply exact scoring thresholds and critical-failure publishing block."""
    if critical_failures:
        return "blocked", "Blocked: Critical technical, metadata, or copyright/rights failure must be resolved before publishing."
    if total_score >= 85.0:
        return "eligible", "Eligible for Final Publishing Approval (85-100)."
    if total_score >= 70.0:
        return "recommend_improvements", "Reviewable — Recommend improvements before final approval (70-84)."
    return "return_for_revision", "Return for revision — Readiness quality score is below 70."


def optimize_shorts_project(
    config: AppConfig,
    idea_id: int,
    *,
    provider_instance: AIProvider | None = None,
    allow_ai: bool = True,
    allow_web_research: bool = False,
    save_to_db: bool = True,
) -> dict[str, Any]:
    """Run complete Shorts Viral Optimization (A-G) and persist Readiness Quality Report."""
    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        raise ValueError(f"VideoIdea #{idea_id} not found.")

    topic_analysis = analyze_shorts_topic(config, idea, allow_web_research=allow_web_research)
    hook_res = analyze_and_generate_hooks(
        config,
        idea,
        topic_analysis["search_keywords"],
        provider_instance=provider_instance,
        allow_ai=allow_ai,
    )
    script_res = analyze_and_optimize_script(idea)
    retention_res = analyze_shorts_retention(config, idea)
    seo_res = optimize_shorts_seo(
        config,
        idea,
        topic_analysis["search_keywords"],
        provider_instance=provider_instance,
        allow_ai=allow_ai,
        apply_if_empty=save_to_db,
    )
    # Refresh idea in case SEO saved metadata
    idea_refreshed = db.get_video_idea(config.db_path, idea_id) or idea
    caption_visual = check_shorts_captions_and_visuals(
        config,
        idea_refreshed,
        topic_analysis["search_keywords"],
    )
    quality_rights = audit_shorts_quality_and_rights(config, idea_refreshed, caption_visual, seo_res)

    breakdown = {
        "hook": {"score": hook_res["hook_points"], "max": 20},
        "script_and_storytelling": {"score": script_res["script_points"], "max": 20},
        "retention_and_pacing": {"score": retention_res["retention_points"], "max": 15},
        "visual_and_audio_quality": {"score": quality_rights["visual_audio_points"], "max": 15},
        "title_and_seo": {"score": seo_res["title_seo_points"], "max": 10},
        "hashtag_relevance": {"score": seo_res["hashtag_points"], "max": 5},
        "captions": {"score": caption_visual["captions_points"], "max": 5},
        "originality_and_rights": {"score": quality_rights["rights_points"], "max": 10},
    }
    total_score = round(sum(float(v["score"]) for v in breakdown.values()), 1)
    eligibility_status, eligibility_message = compute_readiness_eligibility(
        total_score,
        quality_rights["critical_failures"],
    )

    overall_status = (
        "failed"
        if quality_rights["critical_failures"]
        else ("passed" if eligibility_status == "eligible" else "warnings")
    )

    checks: list[dict[str, str]] = [
        {"Check": "Hook Optimization", "Status": "PASS" if hook_res["hook_points"] >= 14 else "WARN", "Details": f"{hook_res['hook_points']}/20"},
        {"Check": "Script & Storytelling", "Status": "PASS" if script_res["script_points"] >= 14 else "WARN", "Details": f"{script_res['script_points']}/20"},
        {"Check": "Retention & Pacing", "Status": "PASS" if retention_res["retention_points"] >= 11 else "WARN", "Details": f"{retention_res['retention_points']}/15"},
        {"Check": "Visual & Audio Quality", "Status": "PASS" if quality_rights["visual_audio_points"] >= 12 else "FAIL", "Details": f"{quality_rights['visual_audio_points']}/15"},
        {"Check": "Title & SEO", "Status": "PASS" if seo_res["title_seo_points"] >= 7 else "WARN", "Details": f"{seo_res['title_seo_points']}/10"},
        {"Check": "Hashtag Relevance", "Status": "PASS" if seo_res["hashtag_points"] >= 4 else "WARN", "Details": f"{seo_res['hashtag_points']}/5"},
        {"Check": "Captions (SRT)", "Status": "PASS" if caption_visual["captions_points"] >= 4 else "FAIL", "Details": f"{caption_visual['captions_points']}/5"},
        {"Check": "Originality & Rights", "Status": "PASS" if quality_rights["rights_ok"] else "FAIL", "Details": f"{quality_rights['rights_points']}/10"},
        *quality_rights["rights_checks"],
        *quality_rights["technical_checks"],
    ]

    payload: dict[str, Any] = {
        "idea_id": idea_id,
        "disclaimer": SCORE_DISCLAIMER,
        "readiness_score": total_score,
        "eligibility_status": eligibility_status,
        "eligibility_message": eligibility_message,
        "breakdown": breakdown,
        "topic_analysis": topic_analysis,
        "hook_optimization": hook_res,
        "script_optimization": script_res,
        "retention_analysis": retention_res,
        "seo_optimization": seo_res,
        "caption_and_visual_checks": caption_visual,
        "quality_and_rights_audit": quality_rights,
        "checks": checks,
        "critical_failures": quality_rights["critical_failures"],
    }

    if save_to_db:
        if not (idea_refreshed.get("selected_hook") or "").strip():
            db.update_video_idea_fields(
                config.db_path,
                idea_id,
                selected_hook=hook_res["selected_hook"],
            )
        db.save_quality_report(
            db_path=config.db_path,
            idea_id=idea_id,
            overall_status=overall_status,
            score=total_score,
            checks=checks,
            blocking_issues=quality_rights["critical_failures"],
            audit_kind="shorts_optimization",
            readiness_breakdown=breakdown,
            optimization_payload=payload,
            eligibility_status=eligibility_status,
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=idea_id,
            stage="SEO",
            action="Shorts Optimization Completed",
            details=f"readiness_score={total_score}/100 ({eligibility_status}), blockers={len(quality_rights['critical_failures'])}",
        )

    logger.info(
        "Shorts optimization finished",
        extra={
            "context": {
                "idea_id": idea_id,
                "readiness_score": total_score,
                "eligibility_status": eligibility_status,
                "critical_failures": len(quality_rights["critical_failures"]),
            }
        },
    )
    return payload


def select_shorts_hook(config: AppConfig, idea_id: int, hook_text: str) -> tuple[bool, str]:
    """Allow creator to switch the selected opening hook and refresh Shorts optimization score."""
    clean = (hook_text or "").strip()
    if not clean:
        return False, "Hook text cannot be empty."
    updated = db.update_video_idea_fields(config.db_path, idea_id, selected_hook=clean)
    if not updated:
        return False, f"Project #{idea_id} not found."
    db.log_activity(
        db_path=config.db_path,
        idea_id=idea_id,
        stage="Final Preview",
        action="Shorts Hook Updated",
        details=clean[:150],
    )
    optimize_shorts_project(config, idea_id, allow_ai=False, allow_web_research=False, save_to_db=True)
    return True, "Selected hook updated and Shorts readiness score refreshed."
