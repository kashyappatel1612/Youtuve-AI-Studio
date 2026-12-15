"""Script Studio and Voice Studio routes.

Scripts go through services.script_agent / services.project_service and voiceovers through
services.voiceover_service: the same code the classic studio and automatic production use.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.common import get_config, iso, media_url, project_summary
from core import database as db
from core.exceptions import StudioError
from core.languages import CONTENT_LANGUAGES, LANGUAGE_KEYS, language_for_idea, recommended_voice
from core.validators import SCRIPT_FORMATS

router = APIRouter()

TTS_RATES = ("-15%", "-10%", "-5%", "+0%", "+5%", "+10%", "+15%", "+20%")
WORDS_PER_SECOND = 2.3  # about 140 spoken words a minute; the real length comes from the voiceover
_STOP = {"the", "and", "for", "with", "that", "this", "your", "you", "are", "how", "what", "why", "from", "into", "about"}


def _idea(cfg, idea_id: int) -> dict[str, Any]:
    idea = db.get_video_idea(cfg.db_path, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Video not found.")
    return idea


def _busy(cfg, idea_id: int) -> str:
    """Why this video can't be changed right now ("" when it can)."""
    from services.job_queue_service import get_running_job_for_idea
    from services.video_production_service import read_render_lock, render_busy_message

    job = get_running_job_for_idea(cfg.db_path, idea_id)
    if job:
        return f"Automatic production is working on this video right now (job #{job['id']}). Wait for it to finish."
    if read_render_lock(cfg, idea_id):
        return render_busy_message(cfg, idea_id)
    return ""


def _require_not_busy(cfg, idea_id: int) -> None:
    msg = _busy(cfg, idea_id)
    if msg:
        raise HTTPException(status_code=409, detail=msg)


def _spoken_words(idea: dict[str, Any], content: str | None = None) -> int:
    from services.tts_providers import extract_spoken_narration

    text = content if content is not None else idea.get("script_draft") or ""
    scenes = idea.get("script_scenes") if content is None else None
    return len(extract_spoken_narration(text, scenes=scenes).split())


def _versions(cfg, idea_id: int) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from core.models import Script

    with db.session_scope(cfg.db_path) as session:
        rows = session.scalars(
            select(Script).where(Script.idea_id == idea_id).order_by(Script.version.desc(), Script.id.desc())
        ).all()
        return [
            {
                "id": s.id,
                "version": s.version,
                "title": s.title,
                "status": s.status,
                "word_count": s.word_count,
                "format": s.format_type,
                "provider": s.provider_name,
                "model": s.model_name,
                "active": bool(s.is_active),
                "content": s.content,
                "updated_at": iso(s.updated_at),
            }
            for s in rows
        ]


def _changed_at(cfg, idea_id: int) -> dict[str, Any]:
    """When the current script and voiceover were last written (to spot a voiceover made from an older script)."""
    from sqlalchemy import func, select

    from core.models import Script, Voiceover

    with db.session_scope(cfg.db_path) as session:
        script = session.scalar(select(func.max(Script.updated_at)).where(Script.idea_id == idea_id, Script.is_active == 1))
        voice = session.scalar(select(func.max(Voiceover.updated_at)).where(Voiceover.idea_id == idea_id))
    return {"script": script, "voiceover": voice}


def _voiceover_outdated(cfg, idea: dict[str, Any]) -> dict[str, int] | None:
    """Word counts when the voiceover's subtitles don't match the script's narration (made from another version), else None."""
    from services.video_production_service import parse_srt_cues

    srt = Path(str(idea.get("voiceover_subtitle_path") or ""))
    if not idea.get("voiceover_audio_path") or not idea.get("script_draft") or not srt.is_file():
        return None
    said = sum(len(c["text"].split()) for c in parse_srt_cues(srt))
    written = _spoken_words(idea)
    if abs(said - written) > max(5, 0.08 * max(said, written)):
        return {"voiceover_words": said, "script_words": written}
    return None


# ---------------------------------------------------------------- Script Studio


@router.get("/script/{idea_id}")
def get_script(idea_id: int) -> dict[str, Any]:
    cfg = get_config()
    idea = _idea(cfg, idea_id)
    topic_ok, _ = db.has_stage_approval(cfg.db_path, idea_id, ("Topic Approval",))
    words = _spoken_words(idea)
    scenes = []
    for i, sc in enumerate(idea.get("script_scenes") or [], start=1):
        if isinstance(sc, dict):
            narration = str(sc.get("narration") or "")
            scenes.append(
                {
                    "number": sc.get("scene_number", i),
                    "time_range": str(sc.get("time_range") or ""),
                    "narration": narration,
                    "visuals": str(sc.get("visuals") or ""),
                    "editing": str(sc.get("editing_instructions") or ""),
                    "words": len(narration.split()),
                }
            )
    return {
        "project": project_summary(cfg, idea),
        "topic_approved": topic_ok,
        "busy": _busy(cfg, idea_id),
        "script": {
            "exists": bool(idea.get("script_draft")),
            "content": idea.get("script_draft") or "",
            "title": idea.get("script_title") or idea.get("title") or "",
            "format": idea.get("script_format") or idea.get("target_format") or SCRIPT_FORMATS[0],
            "language": language_for_idea(idea).key,
            "version": idea.get("script_version") or 0,
            "status": idea.get("script_status") or "Not Started",
            "provider": idea.get("script_provider") or "",
            "model": idea.get("script_model") or "",
            "hook": idea.get("selected_hook") or idea.get("script_hook") or "",
            "conclusion": idea.get("script_conclusion") or "",
            "cta": idea.get("script_cta") or "",
            "duration_target": idea.get("script_duration_target") or "",
            "spoken_words": words,
            "estimated_seconds": round(words / WORDS_PER_SECOND) if words else 0,
            "scenes": scenes,
        },
        "voiceover_seconds": idea.get("voiceover_duration") if idea.get("voiceover_audio_path") else None,
        "voiceover_outdated": _voiceover_outdated(cfg, idea),
        "versions": _versions(cfg, idea_id),
        "languages": [{"key": k, "label": CONTENT_LANGUAGES[k].label} for k in LANGUAGE_KEYS],
        "formats": list(SCRIPT_FORMATS),
    }


class GenerateScript(BaseModel):
    format: str
    language: str
    tone: str = Field("Clear, energetic, practical, zero clickbait", max_length=200)
    extra: str = Field("", max_length=1000)


def _check_format_language(fmt: str, language: str) -> None:
    if fmt not in SCRIPT_FORMATS:
        raise HTTPException(status_code=422, detail="Choose Short or Long-form.")
    if language not in LANGUAGE_KEYS:
        raise HTTPException(status_code=422, detail=f"Language must be one of: {', '.join(LANGUAGE_KEYS)}.")


@router.post("/script/{idea_id}/generate")
def generate(idea_id: int, body: GenerateScript) -> dict[str, Any]:
    """Write a new script with the AI. The previous script stays in the version history."""
    from services.project_service import invalidate_if_edited_after_approval
    from services.script_agent import generate_script, save_generated_script

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    _check_format_language(body.format, body.language)
    _require_not_busy(cfg, idea_id)
    if body.language != (idea.get("content_language") or ""):
        db.update_video_idea_fields(cfg.db_path, idea_id, content_language=body.language)
        idea = _idea(cfg, idea_id)
    try:
        result = generate_script(
            config=cfg, idea=idea, format_type=body.format, tone=body.tone, extra_instructions=body.extra, language=body.language
        )
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    ok, msg = save_generated_script(cfg.db_path, idea_id, result, create_new_version=bool(idea.get("script_draft")))
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    invalidate_if_edited_after_approval(cfg.db_path, idea, "Script Approval", "Generated new script")
    db.clear_redo_step(cfg.db_path, idea_id, "Script")
    return {"ok": True, "message": msg, **get_script(idea_id)}


class SaveScript(BaseModel):
    content: str = Field(..., max_length=60000)
    title: str = Field("", max_length=150)
    format: str
    language: str


@router.put("/script/{idea_id}")
def save(idea_id: int, body: SaveScript) -> dict[str, Any]:
    from services.project_service import save_script

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    _check_format_language(body.format, body.language)
    _require_not_busy(cfg, idea_id)
    if body.language != (idea.get("content_language") or ""):
        db.update_video_idea_fields(cfg.db_path, idea_id, content_language=body.language)
    ok, msg = save_script(cfg.db_path, idea_id, content=body.content, title=body.title, format_type=body.format)
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    db.clear_redo_step(cfg.db_path, idea_id, "Script")
    return {"ok": True, "message": "Script saved.", **get_script(idea_id)}


class Restore(BaseModel):
    version_id: int


@router.post("/script/{idea_id}/restore")
def restore(idea_id: int, body: Restore) -> dict[str, Any]:
    """Bring back an older script as a new version (nothing is overwritten)."""
    from services.project_service import save_script

    cfg = get_config()
    _idea(cfg, idea_id)
    _require_not_busy(cfg, idea_id)
    old = next((v for v in _versions(cfg, idea_id) if v["id"] == body.version_id), None)
    if old is None:
        raise HTTPException(status_code=404, detail="That version doesn't exist for this video.")
    ok, msg = save_script(
        cfg.db_path, idea_id, content=old["content"], title=old["title"], format_type=old["format"], create_new_version=True
    )
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": True, "message": f"Version {old['version']} restored as a new version.", **get_script(idea_id)}


@router.post("/script/{idea_id}/hooks")
def hooks(idea_id: int) -> dict[str, Any]:
    """Three opening-hook ideas, scored for clarity, curiosity and relevance."""
    from services.shorts_optimizer_service import analyze_and_generate_hooks

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    words = [w for w in re.findall(r"[A-Za-z0-9]+", str(idea.get("title") or "").lower()) if len(w) > 3 and w not in _STOP]
    res = analyze_and_generate_hooks(cfg, idea, words[:6])
    return {
        "hooks": [
            {
                "text": h.get("hook_text", ""),
                "why": h.get("why", ""),
                "clarity": h.get("clarity_score"),
                "curiosity": h.get("curiosity_score"),
                "relevance": h.get("relevance_score"),
                "overall": h.get("overall_score"),
            }
            for h in (res.get("alternatives") or [])
        ],
        "recommended": res.get("recommended_hook") or "",
        "current": res.get("selected_hook") or idea.get("script_hook") or "",
    }


# ---------------------------------------------------------------- Voice Studio


@router.get("/voice/options")
def voice_options() -> dict[str, Any]:
    from services.tts_providers import CURATED_VOICES

    cfg = get_config()
    return {
        "voices": [
            {"id": v.voice_id, "name": v.display_name, "language": v.language, "gender": v.gender, "notes": v.notes}
            for v in CURATED_VOICES
        ],
        "rates": list(TTS_RATES),
        "default_rate": cfg.tts_default_rate if cfg.tts_default_rate in TTS_RATES else "+0%",
        "provider": getattr(cfg, "tts_provider", "edge_tts") or "edge_tts",
    }


def _voice_state(cfg, idea: dict[str, Any]) -> dict[str, Any]:
    from services.audio_quality_service import load_word_timings
    from services.tts_providers import voice_script_mismatch_warning
    from services.video_production_service import parse_srt_cues

    audio = Path(str(idea.get("voiceover_audio_path") or ""))
    srt = Path(str(idea.get("voiceover_subtitle_path") or ""))
    has_audio = bool(idea.get("voiceover_audio_path")) and audio.is_file()
    has_srt = bool(idea.get("voiceover_subtitle_path")) and srt.is_file()
    lang = language_for_idea(idea)
    used_voice = str(idea.get("voiceover_voice") or "") if has_audio else ""
    suggested = recommended_voice(lang.key, cfg.tts_default_voice)
    voice = used_voice or suggested
    script = idea.get("script_draft") or ""
    return {
        "project": project_summary(cfg, idea),
        "busy": _busy(cfg, int(idea["id"])),
        "has_script": bool(script.strip()),
        "spoken_words": _spoken_words(idea),
        "language": lang.key,
        "language_label": lang.label,
        "suggested_voices": list(lang.voices),
        "voice": voice,
        "rate": str(idea.get("voiceover_rate") or cfg.tts_default_rate or "+0%") if has_audio else (cfg.tts_default_rate or "+0%"),
        "mismatch_warning": voice_script_mismatch_warning(voice, script) if script else "",
        "outdated": _voiceover_outdated(cfg, idea),
        "audio": (
            {
                "url": media_url(cfg, audio),
                "download_name": audio.name,
                "duration": idea.get("voiceover_duration"),
                "voice": used_voice,
                "rate": idea.get("voiceover_rate") or "",
                "status": idea.get("voiceover_status") or "",
                "provider": idea.get("voiceover_provider") or "",
                "updated_at": iso(_changed_at(cfg, int(idea["id"]))["voiceover"]),
            }
            if has_audio
            else None
        ),
        "subtitles": (
            {
                "url": media_url(cfg, srt),
                "download_name": srt.name,
                "cues": parse_srt_cues(srt)[:400],
                "word_timings": len(load_word_timings(srt)),
            }
            if has_srt
            else None
        ),
    }


@router.get("/voice/{idea_id}")
def get_voice(idea_id: int) -> dict[str, Any]:
    cfg = get_config()
    return _voice_state(cfg, _idea(cfg, idea_id))


@router.get("/voice/{idea_id}/waveform")
def waveform(idea_id: int, bars: int = 160) -> dict[str, Any]:
    """Real loudness peaks of the voiceover, for drawing the waveform."""
    import numpy as np

    from services.audio_quality_service import load_mono_samples

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    audio = Path(str(idea.get("voiceover_audio_path") or ""))
    if not idea.get("voiceover_audio_path") or not audio.is_file():
        raise HTTPException(status_code=404, detail="This video has no voiceover yet.")
    bars = max(40, min(400, bars))
    try:
        samples = load_mono_samples(audio)
    except Exception as exc:  # noqa: BLE001 - unreadable audio becomes a clear message
        raise HTTPException(status_code=422, detail=f"Couldn't read the audio file: {exc}") from exc
    if samples.size == 0:
        return {"peaks": [], "duration": 0}
    chunks = np.array_split(np.abs(samples), bars)
    peaks = np.array([float(c.max()) if c.size else 0.0 for c in chunks])
    top = float(peaks.max()) or 1.0
    from services.audio_quality_service import ANALYSIS_RATE

    return {"peaks": [round(p / top, 3) for p in peaks], "duration": round(samples.size / ANALYSIS_RATE, 2)}


@router.post("/voice/{idea_id}/check")
def check(idea_id: int) -> dict[str, Any]:
    """Measure the voiceover: length, silence, loudness, clipping, subtitle timing."""
    from services.audio_quality_service import check_voiceover

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    audio = Path(str(idea.get("voiceover_audio_path") or ""))
    if not idea.get("voiceover_audio_path") or not audio.is_file():
        raise HTTPException(status_code=404, detail="This video has no voiceover yet.")
    srt = Path(str(idea.get("voiceover_subtitle_path") or "")) if idea.get("voiceover_subtitle_path") else None
    res = check_voiceover(audio, srt, _spoken_words(idea), is_short=str(idea.get("script_format", "")).startswith("Shorts"))
    return {"passed": res.passed, "errors": res.errors, "warnings": res.warnings, "metrics": res.metrics}


class GenerateVoice(BaseModel):
    voice: str = Field(..., max_length=80)
    rate: Literal["-15%", "-10%", "-5%", "+0%", "+5%", "+10%", "+15%", "+20%"] = "+0%"
    pronunciation: str = Field("", max_length=2000)


@router.post("/voice/{idea_id}/generate")
def generate_voice(idea_id: int, body: GenerateVoice) -> dict[str, Any]:
    """Make the voiceover (MP3) and its subtitles (SRT). Usually 10-60 seconds."""
    from services.project_service import invalidate_if_edited_after_approval
    from services.tts_providers import CURATED_VOICES
    from services.voiceover_service import generate_project_voiceover

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    if body.voice not in {v.voice_id for v in CURATED_VOICES}:
        raise HTTPException(status_code=422, detail="Choose one of the listed voices.")
    if not str(idea.get("script_draft") or "").strip():
        raise HTTPException(status_code=409, detail="Write or generate the script first.")
    _require_not_busy(cfg, idea_id)
    ok, msg, _ = generate_project_voiceover(
        config=cfg, idea=idea, voice_name=body.voice, speech_rate=body.rate, pronunciation_raw=body.pronunciation or None
    )
    if not ok:
        raise HTTPException(status_code=502, detail=msg)
    invalidate_if_edited_after_approval(cfg.db_path, idea, "Video Rendering", "Regenerated voiceover audio")
    return {"ok": True, "message": msg, **_voice_state(cfg, _idea(cfg, idea_id))}


# ---------------------------------------------------------------------------
# Delete a video everywhere (database rows and files)
# ---------------------------------------------------------------------------


@router.get("/videos/{idea_id}/delete-preview")
def video_delete_preview(idea_id: int) -> dict[str, Any]:
    """What deleting this video would remove. Changes nothing."""
    from services.video_delete_service import delete_preview

    cfg = get_config()
    out = delete_preview(cfg, idea_id)
    if out is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    return {**out, "busy": _busy(cfg, idea_id)}


@router.delete("/videos/{idea_id}")
def delete_video(idea_id: int, confirm: int) -> dict[str, Any]:
    """Permanently delete a video idea: every row that belongs to it and every file made for it.

    `confirm` must repeat the id, so a stray request can't delete the wrong video. Your Media/Music Library
    and anything on YouTube are left alone.
    """
    from services.video_delete_service import delete_video_everywhere

    if confirm != idea_id:
        raise HTTPException(status_code=422, detail="Confirmation doesn't match this video.")
    cfg = get_config()
    if db.get_video_idea(cfg.db_path, idea_id) is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    _require_not_busy(cfg, idea_id)
    try:
        return delete_video_everywhere(cfg, idea_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
