"""AI Research Agent for YouTube topic ideation, claim checking, and scoring."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from config.settings import AppConfig
from core import database as db
from core.exceptions import AIProviderError, StudioError
from core.logger import get_logger
from core.validators import FOCUS_CATEGORIES, validate_non_empty_text, validate_score
from services.ai_providers import AIProvider, get_ai_provider, parse_json_response
from services.topic_similarity_service import (
    DUPLICATE_THRESHOLD,
    duplicate_warning,
    find_similar_topics,
)
from services.web_research_service import (
    ResearchEvidenceBundle,
    gather_research_evidence,
)
from services.youtube_market_service import describe_signals, fetch_market_signals

logger = get_logger("research_agent")

_RESEARCH_SYSTEM_PROMPT = """You are a senior YouTube Research Strategist for an Indian/global bilingual creator channel.
Focus areas: AI, Technology, Interesting Facts, Business, and Digital Skills.

CRITICAL INTEGRITY RULES:
1. NEVER invent research statistics, percentages, view counts, subscriber numbers, or search volumes.
2. Base factual context strictly on the provided verified references or mark unverified details as "Needs primary source verification".
3. Explicitly identify potentially misleading, hyped, or unsupported claims that the creator must avoid or fact-check.
4. Return ONLY valid JSON matching the requested schema.
"""


@dataclass
class ResearchedTopicCandidate:
    """Structured output for a single researched YouTube topic candidate."""

    title: str
    category: str
    target_audience: str
    angle_notes: str
    competing_videos_summary: str
    search_interest_summary: str
    claim_warnings: list[str]
    relevance_score: float
    audience_interest_score: float
    originality_score: float
    composite_score: float
    scoring_rationale: str
    references: list[dict[str, str]] = field(default_factory=list)
    # Real YouTube search measurements for this title ({} when not fetched).
    market_signals: dict = field(default_factory=dict)
    # Existing videos on the same / a similar topic.
    similar_topics: list[dict] = field(default_factory=list)
    score_basis: str = "AI estimate only"
    target_format: str = "Long-form (5-10m)"


@dataclass
class ResearchRunResult:
    """Full result of running the Research Agent."""

    query: str
    category: str
    provider_name: str
    model_name: str
    candidates: list[ResearchedTopicCandidate]
    evidence: ResearchEvidenceBundle


def _compute_composite_score(relevance: float, interest: float, originality: float) -> float:
    """AI-only score, used when no real YouTube data is available."""
    return round((0.40 * relevance) + (0.35 * interest) + (0.25 * originality), 2)


def _compute_market_composite(
    relevance: float, interest: float, originality: float, demand: float, competition: float
) -> float:
    """Score with measured YouTube demand and competition (low competition scores higher)."""
    return round(
        0.30 * relevance + 0.15 * interest + 0.15 * originality + 0.25 * demand + 0.15 * (10 - competition), 2
    )


def _format_evidence_for_prompt(evidence: ResearchEvidenceBundle) -> str:
    lines: list[str] = []
    if evidence.references:
        lines.append("VERIFIED EXTERNAL REFERENCES:")
        for idx, ref in enumerate(evidence.references, start=1):
            lines.append(
                f"[{idx}] ({ref.source_name}) {ref.title} | URL: {ref.url} | Snippet: {ref.snippet}"
            )
    else:
        lines.append("VERIFIED EXTERNAL REFERENCES: None fetched (offline or no hits).")

    if evidence.competing_videos:
        lines.append("\nCOMPETING YOUTUBE VIDEOS (from YouTube Data API):")
        for vid in evidence.competing_videos:
            views = f", {int(vid['views']):,} views" if vid.get("views") else ""
            lines.append(f"- {vid['title']} by {vid['channel']}{views} ({vid['url']})")
    else:
        lines.append(
            "\nCOMPETING YOUTUBE VIDEOS: Not fetched (no YouTube API key or no results). "
            "Do NOT invent competitor video titles or view counts."
        )
    return "\n".join(lines)


def run_topic_research(
    config: AppConfig,
    seed_topic: str,
    category: str = "AI",
    audience_hint: str = "Indian tech-curious students, professionals, and creators",
    num_ideas: int = 3,
    provider_override: str | None = None,
    model_override: str | None = None,
    provider_instance: AIProvider | None = None,
    evidence_override: ResearchEvidenceBundle | None = None,
    target_format: str = "Long-form (5-10m)",
    use_youtube_data: bool | None = None,
    language: str = "",
    exclude_idea_id: int | None = None,
) -> ResearchRunResult:
    """Execute external evidence gathering + AI topic research and scoring.

    use_youtube_data: measure real demand/competition on YouTube for the seed and every candidate
    (about 102 quota units each). None means "yes, unless the caller supplied its own evidence".
    """
    clean_query = validate_non_empty_text(seed_topic, "Research topic / keyword", max_length=150)
    clean_category = category if category in FOCUS_CATEGORIES else "AI"
    count = max(1, min(int(num_ideas), 5))
    is_short = str(target_format).startswith("Shorts")
    if use_youtube_data is None:
        use_youtube_data = evidence_override is None
    yt_lang = {"Hindi": "hi", "Hinglish": "hi", "English": "en"}.get(language, "")

    evidence = evidence_override or gather_research_evidence(f"{clean_query} {clean_category}")
    seed_signals: dict = {}
    if use_youtube_data:
        seed_signals = fetch_market_signals(config, clean_query, is_short=is_short, language=yt_lang)
        if seed_signals.get("available") and not evidence.competing_videos:
            evidence.competing_videos.extend(
                {k: str(v) if k != "views" else v for k, v in vid.items() if k in {"title", "channel", "url", "views"}}
                for vid in seed_signals.get("top_videos", [])
            )
        elif not seed_signals.get("available") and seed_signals.get("reason"):
            evidence.warnings.append(seed_signals["reason"])
    provider = provider_instance or get_ai_provider(
        config,
        provider_override=provider_override,
        model_override=model_override,
    )

    user_prompt = f"""Generate {count} original, high-value YouTube topic candidates for:
- Seed Topic / Keyword: {clean_query}
- Primary Category: {clean_category}
- Target Audience: {audience_hint}
- Target Format: {target_format} ({"each topic must pay off in under 60 seconds: one sharp idea, a surprising fact or a quick how-to" if is_short else "5-10 minute explainer with room for depth, examples and steps"})
- Measured YouTube market for the seed keyword: {describe_signals(seed_signals) if seed_signals else "not measured"}

{_format_evidence_for_prompt(evidence)}

Prefer specific angles that existing popular videos above do NOT already cover well.

Return a JSON object with key "topics" containing a list of {count} objects, each with:
{{
  "title": "Compelling, honest YouTube title (max 100 chars)",
  "category": "{clean_category}",
  "target_audience": "Specific viewer persona",
  "angle_notes": "Unique angle, structure, and why this avoids generic hype",
  "competing_videos_summary": "Analysis of competitor angles based ONLY on provided videos, or note that manual competitor check is needed",
  "search_interest_summary": "Qualitative assessment of search intent/questions viewers ask (NO invented search volume numbers)",
  "claim_warnings": ["Potentially misleading or unsupported claim to verify or avoid"],
  "relevance_score": 8.5,
  "audience_interest_score": 8.0,
  "originality_score": 7.5,
  "scoring_rationale": "Brief justification for the scores",
  "reference_indices": [1, 2]
}}"""

    raw_response = provider.generate(
        system_prompt=_RESEARCH_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        json_mode=True,
        temperature=0.4,
    )
    parsed = parse_json_response(raw_response)
    raw_topics = parsed.get("topics")
    if not isinstance(raw_topics, list) or not raw_topics:
        raise AIProviderError("AI provider did not return a non-empty 'topics' list.")

    candidates: list[ResearchedTopicCandidate] = []
    for item in raw_topics[:count]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()[:150]
        if not title:
            continue

        rel = validate_score(item.get("relevance_score", 7.0), "relevance_score") or 7.0
        aud = validate_score(item.get("audience_interest_score", 7.0), "audience_interest_score") or 7.0
        orig = validate_score(item.get("originality_score", 7.0), "originality_score") or 7.0
        comp = _compute_composite_score(rel, aud, orig)

        raw_warnings = item.get("claim_warnings") or []
        if isinstance(raw_warnings, str):
            warnings_list = [raw_warnings.strip()] if raw_warnings.strip() else []
        else:
            warnings_list = [str(w).strip() for w in raw_warnings if str(w).strip()]

        attached_refs: list[dict[str, str]] = []
        indices = item.get("reference_indices") or []
        if isinstance(indices, list) and evidence.references:
            for idx in indices:
                if isinstance(idx, int) and 1 <= idx <= len(evidence.references):
                    ref = evidence.references[idx - 1]
                    attached_refs.append(
                        {
                            "source_name": ref.source_name,
                            "title": ref.title,
                            "url": ref.url,
                            "snippet": ref.snippet,
                            "reliability_note": ref.reliability_note,
                        }
                    )
        # Fallback: attach available verified references if model omitted indices
        if not attached_refs and evidence.references:
            for ref in evidence.references[:2]:
                attached_refs.append(
                    {
                        "source_name": ref.source_name,
                        "title": ref.title,
                        "url": ref.url,
                        "snippet": ref.snippet,
                        "reliability_note": ref.reliability_note,
                    }
                )

        candidates.append(
            ResearchedTopicCandidate(
                title=title,
                category=str(item.get("category") or clean_category)[:80],
                target_audience=str(item.get("target_audience") or audience_hint)[:150],
                angle_notes=str(item.get("angle_notes") or "").strip(),
                competing_videos_summary=str(item.get("competing_videos_summary") or "").strip(),
                search_interest_summary=str(item.get("search_interest_summary") or "").strip(),
                claim_warnings=warnings_list,
                relevance_score=rel,
                audience_interest_score=aud,
                originality_score=orig,
                composite_score=comp,
                scoring_rationale=str(item.get("scoring_rationale") or "").strip(),
                references=attached_refs,
            )
        )

    if not candidates:
        raise AIProviderError("No valid topic candidates could be parsed from AI output.")

    existing_ideas = db.list_video_ideas(config.db_path, include_archived=True)
    for cand in candidates:
        cand.target_format = target_format
        cand.similar_topics = find_similar_topics(
            config.db_path, cand.title, exclude_id=exclude_idea_id, existing=existing_ideas
        )
        notes: list[str] = []
        if cand.similar_topics and cand.similar_topics[0]["duplicate"]:
            # A repeat of something already made or planned is not original, whatever the AI says.
            cand.originality_score = min(cand.originality_score, 3.0)
            notes.append("Repeat topic: " + duplicate_warning(cand.similar_topics))
        elif cand.similar_topics:
            notes.append(duplicate_warning(cand.similar_topics))
        if use_youtube_data:
            sig = fetch_market_signals(config, cand.title, is_short=is_short, language=yt_lang)
            cand.market_signals = sig
            if sig.get("available") and sig.get("sample_size"):
                cand.composite_score = _compute_market_composite(
                    cand.relevance_score,
                    cand.audience_interest_score,
                    cand.originality_score,
                    float(sig["demand_score"]),
                    float(sig["competition_score"]),
                )
                cand.score_basis = "YouTube data + AI"
                cand.search_interest_summary = (
                    f"Measured on YouTube: {describe_signals(sig)}\n{cand.search_interest_summary}"
                ).strip()
            else:
                cand.composite_score = _compute_composite_score(
                    cand.relevance_score, cand.audience_interest_score, cand.originality_score
                )
                notes.append(f"YouTube data unavailable: {describe_signals(sig)}")
        else:
            cand.composite_score = _compute_composite_score(
                cand.relevance_score, cand.audience_interest_score, cand.originality_score
            )
        if notes:
            cand.scoring_rationale = " ".join(notes + [cand.scoring_rationale]).strip()
    candidates.sort(key=lambda c: c.composite_score, reverse=True)

    logger.info(
        "Research Agent generated topic candidates",
        extra={
            "context": {
                "query": clean_query,
                "provider": provider.provider_name,
                "model": provider.model_name,
                "count": len(candidates),
            }
        },
    )
    return ResearchRunResult(
        query=clean_query,
        category=clean_category,
        provider_name=provider.provider_name,
        model_name=provider.model_name,
        candidates=candidates,
        evidence=evidence,
    )


def save_researched_topic(
    db_path: Path,
    candidate: ResearchedTopicCandidate,
    scheduled_date: str | None = None,
    allow_duplicate: bool = True,
    content_language: str | None = None,
) -> tuple[bool, str, int | None]:
    """Persist a researched topic candidate and its references into SQLite.

    With allow_duplicate=False a topic that matches an existing video is refused.
    """
    matches = find_similar_topics(db_path, candidate.title)
    if not allow_duplicate and matches and matches[0]["similarity"] >= DUPLICATE_THRESHOLD:
        return False, "Not saved: " + duplicate_warning(matches), None
    try:
        warnings_text = "\n".join(f"- {w}" for w in candidate.claim_warnings)
        idea_id = db.create_video_idea(
            db_path=db_path,
            title=candidate.title,
            category=candidate.category,
            niche=candidate.category,
            target_audience=candidate.target_audience,
            notes=candidate.angle_notes,
            scheduled_date=scheduled_date,
            competing_videos_summary=candidate.competing_videos_summary,
            search_interest_summary=candidate.search_interest_summary,
            claim_warnings=warnings_text,
            relevance_score=candidate.relevance_score,
            audience_interest_score=candidate.audience_interest_score,
            originality_score=candidate.originality_score,
            composite_score=candidate.composite_score,
            scoring_rationale=candidate.scoring_rationale,
            references=candidate.references,
            target_format=candidate.target_format,
            market_signals=candidate.market_signals,
            content_language=content_language,
        )
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Topic Research",
            action="AI Research Saved",
            details=json.dumps(
                {
                    "composite_score": candidate.composite_score,
                    "references_saved": len(candidate.references),
                }
            ),
        )
        dup_note = f" Note: {duplicate_warning(matches)}" if matches else ""
        return True, f"Saved researched topic '{candidate.title}' (#{idea_id}).{dup_note}", idea_id
    except StudioError as exc:
        return False, str(exc), None
