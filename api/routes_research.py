"""Topic Research routes: run the Research Agent, keep the results, save / approve / dismiss ideas.

The research itself is services.research_agent.run_topic_research (real web sources, optional real
YouTube data). Results are kept in memory for this server run, so leaving the page doesn't lose them.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.common import get_config, iso, project_summary
from core import database as db
from core.exceptions import StudioError
from core.languages import LANGUAGE_KEYS
from core.validators import FOCUS_CATEGORIES, SCRIPT_FORMATS

router = APIRouter()

_LOCK = threading.Lock()
_RUNS: dict[str, dict[str, Any]] = {}  # run_id -> {"result": ResearchRunResult, "state": [...], ...}
_ORDER: list[str] = []
_MAX_RUNS = 10
_RUNNING: dict[str, str] = {}  # "research" -> description while a run is in progress


def _provider_models(cfg) -> dict[str, str]:
    return {"ollama": cfg.ollama_model, "openai": cfg.openai_model, "gemini": cfg.gemini_model}


@router.get("/research/options")
def options() -> dict[str, Any]:
    from services.ai_providers import SUPPORTED_PROVIDERS
    from services.youtube_market_service import QUOTA_UNITS_PER_TOPIC, youtube_research_available

    cfg = get_config()
    yt_ok, yt_reason = youtube_research_available(cfg)
    return {
        "providers": [{"key": p, "default_model": _provider_models(cfg).get(p, "")} for p in SUPPORTED_PROVIDERS],
        "default_provider": cfg.ai_provider if cfg.ai_provider in SUPPORTED_PROVIDERS else SUPPORTED_PROVIDERS[0],
        "youtube": {"available": yt_ok, "reason": yt_reason or "", "quota_units_per_topic": QUOTA_UNITS_PER_TOPIC},
        "default_seed": db.get_preference(cfg.db_path, "default_niche", ""),
        "running": _RUNNING.get("research"),
    }


def _candidate_json(cand, idx: int, state: dict[str, Any]) -> dict[str, Any]:
    from services.topic_similarity_service import duplicate_warning

    data = asdict(cand)
    sig = data.get("market_signals") or {}
    similar = data.get("similar_topics") or []
    return {
        "index": idx,
        "title": data["title"],
        "category": data["category"],
        "target_audience": data["target_audience"],
        "target_format": data.get("target_format") or "",
        "format": "short" if "short" in str(data.get("target_format") or "").lower() else "long",
        "angle_notes": data["angle_notes"],
        "competing_videos_summary": data["competing_videos_summary"],
        "search_interest_summary": data["search_interest_summary"],
        "claim_warnings": list(data.get("claim_warnings") or []),
        "scores": {
            "relevance": data["relevance_score"],
            "audience_interest": data["audience_interest_score"],
            "originality": data["originality_score"],
            "composite": data["composite_score"],
        },
        "score_basis": data.get("score_basis") or "",
        "scoring_rationale": data["scoring_rationale"],
        # Real YouTube measurements only when they were fetched; never filled in otherwise.
        "market": (
            {
                "demand": sig.get("demand_score"),
                "competition": sig.get("competition_score"),
                "opportunity": sig.get("opportunity_score"),
                "sample_size": sig.get("sample_size"),
                "top_videos": [
                    {
                        "title": v.get("title", ""),
                        "channel": v.get("channel", ""),
                        "views": v.get("views"),
                        "published_at": str(v.get("published_at") or "")[:10],
                        "url": str(v.get("url") or "") if str(v.get("url") or "").startswith("https://www.youtube.com/") else "",
                    }
                    for v in (sig.get("top_videos") or [])[:8]
                ],
            }
            if sig.get("available") and sig.get("sample_size")
            else None
        ),
        "references": [
            {
                "source": r.get("source_name", ""),
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "reliability": r.get("reliability_note", ""),
            }
            for r in data.get("references") or []
        ],
        "duplicate": (
            {"warning": duplicate_warning(similar), "is_duplicate": bool(similar[0].get("duplicate"))} if similar else None
        ),
        "status": state.get("status", "new"),  # new | saved | dismissed
        "saved_idea_id": state.get("idea_id"),
    }


def _run_json(run_id: str) -> dict[str, Any]:
    run = _RUNS[run_id]
    result = run["result"]
    return {
        "run_id": run_id,
        "query": result.query,
        "category": result.category,
        "provider": result.provider_name,
        "model": result.model_name,
        "language": run["language"],
        "created_at": run["created_at"],
        "source_count": len(result.evidence.references),
        "warnings": list(result.evidence.warnings)[:10],
        "candidates": [_candidate_json(c, i, run["state"][i]) for i, c in enumerate(result.candidates)],
    }


class RunRequest(BaseModel):
    seed: str = Field(..., min_length=2, max_length=200)
    category: str = "AI"
    audience: str = Field("", max_length=300)
    count: int = Field(3, ge=1, le=5)
    format: str = "Shorts (30-60s)"
    language: str = ""
    provider: str = ""
    model: str = Field("", max_length=100)
    use_youtube: bool = False


@router.post("/research/run")
def run(body: RunRequest) -> dict[str, Any]:
    """Run the Research Agent. Takes from a few seconds to a minute or two, depending on the AI."""
    from services.research_agent import run_topic_research

    cfg = get_config()
    if body.category not in FOCUS_CATEGORIES:
        raise HTTPException(status_code=422, detail=f"Category must be one of: {', '.join(FOCUS_CATEGORIES)}.")
    if body.format not in SCRIPT_FORMATS:
        raise HTTPException(status_code=422, detail="Choose Short or Long-form.")
    if body.language and body.language not in LANGUAGE_KEYS:
        raise HTTPException(status_code=422, detail=f"Language must be one of: {', '.join(LANGUAGE_KEYS)}.")
    with _LOCK:
        if "research" in _RUNNING:
            raise HTTPException(status_code=409, detail=f"Research is already running: {_RUNNING['research']}")
        _RUNNING["research"] = f"\"{body.seed.strip()}\""
    try:
        audience = body.audience.strip() or db.get_preference(
            cfg.db_path, "default_target_audience", "Indian tech-curious students, professionals, and creators"
        )
        result = run_topic_research(
            config=cfg,
            seed_topic=body.seed.strip(),
            category=body.category,
            audience_hint=audience,
            num_ideas=body.count,
            provider_override=body.provider or None,
            model_override=body.model.strip() or None,
            target_format=body.format,
            use_youtube_data=body.use_youtube,
            language=body.language,
        )
    except StudioError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        _RUNNING.pop("research", None)

    run_id = uuid.uuid4().hex[:12]
    with _LOCK:
        _RUNS[run_id] = {
            "result": result,
            "state": [{} for _ in result.candidates],
            "language": body.language,
            "created_at": iso(datetime.now(timezone.utc)),
        }
        _ORDER.append(run_id)
        while len(_ORDER) > _MAX_RUNS:
            _RUNS.pop(_ORDER.pop(0), None)
    return _run_json(run_id)


@router.get("/research/runs")
def runs() -> list[dict[str, Any]]:
    """Research results from this session, newest first."""
    return [_run_json(r) for r in reversed(_ORDER) if r in _RUNS]


class CandidateAction(BaseModel):
    run_id: str
    index: int = Field(..., ge=0)
    action: Literal["save", "approve", "dismiss", "restore"]


@router.post("/research/candidate")
def candidate_action(body: CandidateAction) -> dict[str, Any]:
    """Save an idea (Research stage), approve it (Gate 1 done, production starts) or dismiss it."""
    from services.project_service import submit_approval_decision, submit_for_approval
    from services.research_agent import save_researched_topic

    cfg = get_config()
    run_ = _RUNS.get(body.run_id)
    if run_ is None or body.index >= len(run_["result"].candidates):
        raise HTTPException(status_code=404, detail="That research result is no longer available. Run research again.")
    state = run_["state"][body.index]
    cand = run_["result"].candidates[body.index]

    if body.action in {"dismiss", "restore"}:
        if state.get("status") == "saved":
            raise HTTPException(status_code=409, detail="This idea is already saved as a video.")
        state["status"] = "dismissed" if body.action == "dismiss" else "new"
        return {"ok": True, "message": "Idea dismissed." if body.action == "dismiss" else "Idea restored.", "run": _run_json(body.run_id)}

    messages: list[str] = []
    idea_id = state.get("idea_id")
    if idea_id is None:
        ok, msg, idea_id = save_researched_topic(cfg.db_path, cand, content_language=run_["language"] or None)
        if not ok or idea_id is None:
            raise HTTPException(status_code=409, detail=msg)
        state.update(status="saved", idea_id=idea_id)
        messages.append(f"Saved as video #{idea_id}.")
    production_queued = False
    if body.action == "approve":
        idea = db.get_video_idea(cfg.db_path, idea_id) or {}
        if idea.get("current_stage") != "Topic Approval":
            ok, msg = submit_for_approval(cfg.db_path, idea_id, "Topic Approval", cfg.ffmpeg_enabled)
            if not ok:
                raise HTTPException(status_code=409, detail=msg)
        # Your click here is the Gate 1 decision, recorded like one made in the Approval Center.
        ok, msg = submit_approval_decision(
            db_path=cfg.db_path,
            idea_id=idea_id,
            gate_stage="Topic Approval",
            decision="Approved",
            reviewer_notes="Approved from Topic Research",
            ffmpeg_enabled=cfg.ffmpeg_enabled,
        )
        if not ok:
            raise HTTPException(status_code=409, detail=msg)
        from services.scheduler_service import queue_production_after_topic_approval

        production_queued, prod_msg = queue_production_after_topic_approval(cfg, idea_id)
        messages += ["Topic approved.", prod_msg]
    return {
        "ok": True,
        "message": " ".join(messages),
        "idea_id": idea_id,
        "production_queued": production_queued,
        "run": _run_json(body.run_id),
    }


class DiscoverRequest(BaseModel):
    seed: str = Field("", max_length=200)
    category: str = "AI"
    format: str = "Shorts (30-60s)"
    count: int = Field(2, ge=1, le=5)


@router.post("/research/discover")
def discover(body: DiscoverRequest) -> dict[str, Any]:
    """Find new, non-duplicate topics and send them straight to Topic Approval (Gate 1)."""
    from services.topic_discovery_agent import discover_and_queue_topics

    cfg = get_config()
    if body.category not in FOCUS_CATEGORIES or body.format not in SCRIPT_FORMATS:
        raise HTTPException(status_code=422, detail="Choose a valid category and format.")
    with _LOCK:
        if "research" in _RUNNING:
            raise HTTPException(status_code=409, detail=f"Research is already running: {_RUNNING['research']}")
        _RUNNING["research"] = "auto-discover"
    try:
        ids = discover_and_queue_topics(
            config=cfg,
            seed_queries=[body.seed.strip()] if body.seed.strip() else None,
            category=body.category,
            target_format=body.format,
            max_topics=body.count,
        )
    except StudioError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        _RUNNING.pop("research", None)
    if not ids:
        return {"ok": True, "message": "No new topics found that aren't already in your studio.", "ids": []}
    return {"ok": True, "message": f"Sent {len(ids)} topic(s) to Topic Approval.", "ids": ids}


@router.get("/research/saved")
def saved() -> list[dict[str, Any]]:
    """Saved ideas still in the Research stage, with their scores and sources."""
    cfg = get_config()
    out = []
    for idea in db.list_video_ideas(cfg.db_path):
        if idea.get("current_stage") != "Research" or idea.get("is_archived"):
            continue
        item = project_summary(cfg, idea)
        item.update(
            composite_score=idea.get("composite_score"),
            notes=idea.get("notes") or "",
            claim_warnings=idea.get("claim_warnings") or "",
            references=[
                {"source": r.get("source_name", ""), "title": r.get("title", ""), "url": r.get("url", "")}
                for r in (idea.get("research_references") or [])[:8]
            ],
        )
        out.append(item)
    return out


@router.post("/research/saved/{idea_id}/archive")
def archive_saved(idea_id: int) -> dict[str, Any]:
    """Reject a saved idea: it is archived (recoverable), never deleted."""
    cfg = get_config()
    idea = db.get_video_idea(cfg.db_path, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Video not found.")
    if idea.get("current_stage") != "Research":
        raise HTTPException(status_code=409, detail="Only ideas still in research can be rejected here.")
    db.archive_video_idea(cfg.db_path, idea_id)
    return {"ok": True, "message": f"Archived #{idea_id}. You can restore it from the classic studio."}


class ProviderCheck(BaseModel):
    provider: str
    model: str = Field("", max_length=100)


@router.post("/research/provider-check")
def provider_check(body: ProviderCheck) -> dict[str, Any]:
    from services.ai_providers import SUPPORTED_PROVIDERS, get_ai_provider

    cfg = get_config()
    if body.provider not in SUPPORTED_PROVIDERS:
        raise HTTPException(status_code=422, detail="Unknown AI provider.")
    try:
        ok, msg = get_ai_provider(cfg, body.provider, body.model.strip() or None).health_check()
    except StudioError as exc:
        ok, msg = False, str(exc)
    from core.logger import redact_sensitive_text

    return {"ok": bool(ok), "message": redact_sensitive_text(str(msg))}
