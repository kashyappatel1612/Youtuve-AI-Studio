"""Autonomous AI Topic Discovery agent with deduplication and Gate 1 queueing."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.logger import get_logger
from core.models import VideoIdea
from core.validators import FOCUS_CATEGORIES
from services.ai_providers import AIProvider
from services.job_queue_service import enqueue_job
from services.project_service import move_project_stage
from services.research_agent import run_topic_research
from services.topic_similarity_service import DUPLICATE_THRESHOLD, topic_similarity
from services.web_research_service import ResearchEvidenceBundle

logger = get_logger("topic_discovery")


def _existing_dedupe_keys(config: AppConfig) -> set[str]:
    with db.session_scope(config.db_path) as session:
        rows = session.scalars(select(VideoIdea)).all()
        keys: set[str] = set()
        for row in rows:
            keys.add(row.dedupe_key or db.compute_dedupe_key(row.title))
        return keys


def _top_performing_categories(config: AppConfig) -> list[str]:
    """Return categories ordered by linked analytics views, falling back to defaults."""
    records = db.list_analytics_records(config.db_path, limit=100)
    idea_scores: dict[int, int] = {}
    for rec in records:
        if rec.get("idea_id") and rec.get("views") is not None:
            iid = int(rec["idea_id"])
            idea_scores[iid] = idea_scores.get(iid, 0) + int(rec["views"] or 0)

    if not idea_scores:
        return list(FOCUS_CATEGORIES[:3])

    cat_views: dict[str, int] = {}
    for idea in db.list_video_ideas(config.db_path):
        iid = int(idea["id"])
        if iid in idea_scores:
            cat = idea.get("category") or "AI"
            cat_views[cat] = cat_views.get(cat, 0) + idea_scores[iid]

    if not cat_views:
        return list(FOCUS_CATEGORIES[:3])
    ranked = sorted(cat_views.items(), key=lambda kv: kv[1], reverse=True)
    return [cat for cat, _ in ranked]


def discover_and_queue_topics(
    config: AppConfig,
    seed_queries: list[str] | None = None,
    category: str | None = None,
    target_format: str = "Long-form (5-10m)",
    max_topics: int = 3,
    schedule_slots: list[dict[str, Any]] | None = None,
    provider_instance: AIProvider | None = None,
    evidence_override: ResearchEvidenceBundle | None = None,
) -> list[int]:
    """Discover new non-duplicate topics via AI Research and queue them for Gate 1 Topic Approval."""
    default_niche = db.get_preference(config.db_path, "default_niche", "").strip()
    default_aud = db.get_preference(
        config.db_path,
        "default_target_audience",
        "Indian tech-curious students, professionals, and creators",
    )
    ranked_cats = _top_performing_categories(config)
    chosen_category = category if (category in FOCUS_CATEGORIES) else (ranked_cats[0] if ranked_cats else "AI")

    queries = [q.strip() for q in (seed_queries or []) if q.strip()]
    if not queries:
        queries = [default_niche or f"Practical {chosen_category} workflows and tools"]

    seen_keys = _existing_dedupe_keys(config)
    # Titles already made, planned or archived, plus ones accepted in this run: near-duplicates are skipped
    # too ("5 AI tools for students" vs "5 Free AI Tools Every Student Needs").
    seen_titles = [str(i.get("title") or "") for i in db.list_video_ideas(config.db_path, include_archived=True)]
    skipped_similar = 0
    created_ids: list[int] = []
    slot_idx = 0

    for query in queries:
        if len(created_ids) >= max_topics:
            break
        res = run_topic_research(
            config=config,
            seed_topic=query,
            category=chosen_category,
            audience_hint=default_aud,
            num_ideas=min(3, max_topics - len(created_ids) + 1),
            provider_instance=provider_instance,
            evidence_override=evidence_override,
            target_format=target_format,
        )
        for cand in res.candidates:
            if len(created_ids) >= max_topics:
                break
            dkey = db.compute_dedupe_key(cand.title)
            if not dkey or dkey in seen_keys:
                continue
            if any(topic_similarity(cand.title, t) >= DUPLICATE_THRESHOLD for t in seen_titles):
                skipped_similar += 1
                continue
            seen_keys.add(dkey)
            seen_titles.append(cand.title)

            slot = schedule_slots[slot_idx] if (schedule_slots and slot_idx < len(schedule_slots)) else None
            slot_idx += 1 if slot else 0

            slot_dt: datetime | None = None
            slot_date: str | None = None
            slot_rule_id: int | None = None
            slot_format = target_format
            slot_privacy = "private"
            if slot:
                slot_rule_id = slot.get("rule_id")
                slot_format = slot.get("target_format") or target_format
                slot_privacy = slot.get("default_privacy") or "private"
                raw_utc = slot.get("target_publish_at_utc")
                if isinstance(raw_utc, str) and raw_utc:
                    slot_dt = datetime.fromisoformat(raw_utc.replace("Z", "+00:00"))
                    slot_date = slot_dt.date().isoformat()

            warnings_text = "\n".join(f"- {w}" for w in cand.claim_warnings)
            idea_id = db.create_video_idea(
                db_path=config.db_path,
                title=cand.title,
                category=cand.category,
                niche=cand.category,
                target_audience=cand.target_audience,
                notes=cand.angle_notes,
                scheduled_date=slot_date,
                competing_videos_summary=cand.competing_videos_summary,
                search_interest_summary=cand.search_interest_summary,
                claim_warnings=warnings_text,
                relevance_score=cand.relevance_score,
                audience_interest_score=cand.audience_interest_score,
                originality_score=cand.originality_score,
                composite_score=cand.composite_score,
                scoring_rationale=cand.scoring_rationale,
                references=cand.references,
                source_type="ai_discovered",
                target_format=slot_format,
                schedule_rule_id=slot_rule_id,
                target_publish_at_utc=slot_dt,
                market_signals=cand.market_signals,
            )
            db.update_video_idea_fields(config.db_path, idea_id, intended_privacy=slot_privacy)
            move_project_stage(config.db_path, idea_id, "Topic Approval", config.ffmpeg_enabled)
            created_ids.append(idea_id)

    if created_ids:
        db.create_notification(
            db_path=config.db_path,
            idea_id=created_ids[0],
            level="info",
            title=f"AI Discovered {len(created_ids)} Topic(s) for Selection",
            message=f"Queued {len(created_ids)} new topic candidate(s) in Approval Center for Topic Approval.",
        )
        db.log_activity(
            db_path=config.db_path,
            stage="Topic Approval",
            action="AI Topic Discovery",
            details=f"Discovered and queued {len(created_ids)} topic(s): {created_ids}",
        )

    logger.info(
        "Topic discovery completed",
        extra={"context": {"created": created_ids, "skipped_similar": skipped_similar}},
    )
    return created_ids


def run_scheduled_topic_discovery(config: AppConfig, trigger_source: str = "worker") -> str:
    """Discover topics aligned with active schedule rules and open publishing slots."""
    from services.publishing_scheduler_service import list_schedule_rules, project_upcoming_slots

    rules = list_schedule_rules(config.db_path, active_only=True)
    slots = project_upcoming_slots(config.db_path, horizon_days=14)
    if not rules:
        msg = "Skipped topic discovery: no active ChannelScheduleRule configured."
        db.log_automation_job(
            db_path=config.db_path,
            job_id="topic_discovery",
            job_name="AI Topic Discovery",
            trigger_source=trigger_source,
            status="Skipped",
            details=msg,
        )
        return msg

    pending_topic_reqs = db.list_pending_approval_requests(config.db_path, gate_stage="Topic Approval")
    if len(pending_topic_reqs) >= 6:
        msg = f"Skipped topic discovery: {len(pending_topic_reqs)} topics already awaiting Topic Approval."
        db.log_automation_job(
            db_path=config.db_path,
            job_id="topic_discovery",
            job_name="AI Topic Discovery",
            trigger_source=trigger_source,
            status="Skipped",
            details=msg,
        )
        return msg

    first_rule = rules[0]
    cats = first_rule.get("categories") or ["AI"]
    try:
        created = discover_and_queue_topics(
            config=config,
            category=cats[0],
            max_topics=min(2, max(1, len(slots) or 2)),
            schedule_slots=slots,
        )
        msg = f"Discovered {len(created)} new topic(s) for Topic Approval."
        db.log_automation_job(
            db_path=config.db_path,
            job_id="topic_discovery",
            job_name="AI Topic Discovery",
            trigger_source=trigger_source,
            status="Success",
            details=msg,
        )
        return msg
    except StudioError as exc:
        db.log_automation_job(
            db_path=config.db_path,
            job_id="topic_discovery",
            job_name="AI Topic Discovery",
            trigger_source=trigger_source,
            status="Failed",
            details=str(exc),
        )
        return f"Topic discovery failed: {exc}"


def maybe_enqueue_topic_discovery(config: AppConfig) -> bool:
    """Enqueue a topic_discovery job if active schedule rules have open slots."""
    from services.publishing_scheduler_service import list_schedule_rules, project_upcoming_slots

    if not list_schedule_rules(config.db_path, active_only=True):
        return False
    if not project_upcoming_slots(config.db_path, horizon_days=14):
        return False
    pending = db.list_pending_approval_requests(config.db_path, gate_stage="Topic Approval")
    if len(pending) >= 6:
        return False
    _, created = enqueue_job(config.db_path, "topic_discovery", idea_id=None, priority=60)
    return created
