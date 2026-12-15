"""Video Production and Thumbnail Studio routes.

Rendering takes minutes, so "Create video" runs in a background thread of this server and the page
polls for its state. It uses the same services as the classic Video step: auto visuals, then
assemble_auto_visuals_video (PyAV; ffmpeg is never assumed), with the same one-render-per-video lock.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from api.common import get_config, iso, media_url, project_summary
from core import database as db
from core.validators import AUTHORIZED_LICENSE_STATUSES, safe_upload_name

router = APIRouter()

VISUAL_STYLES: dict[str, str] = {
    "Clean motion graphics": "clean modern editorial illustration, dramatic studio lighting, crisp depth",
    "Modern tech documentary": "modern tech documentary, sleek dark workstation, moody rim lighting",
    "Minimalist dark studio": "minimalist dark studio design, subtle geometric depth, studio lighting",
    "Vibrant creator explainer": "vibrant digital explainer art, high contrast accent glow, clean background",
}
VISUAL_MODES = {
    "hybrid": "Hybrid (your library, then stock, then AI)",
    "ai_image": "AI pictures (reuses AI pictures in your library)",
    "stock": "Library and stock only (no AI)",
    "clips": "Video clips (3-4 longer real clips; a picture only where no clip is found)",
    "manual": "Only my own files",
}
MOTION_OPTIONS = {"calm": "Calm (slow zoom and pan)", "lively": "Lively (more movement)", "still": "Still (no movement)"}
TRANSITION_OPTIONS = {"crossfade": "Crossfade", "fade_black": "Fade through black", "cut": "Cut"}
MAX_IMAGE_BYTES = 25 * 1024 * 1024
MAX_VIDEO_BYTES = 1024 * 1024 * 1024

# One "Create video" task per video, run in a thread of this server.
_TASKS: dict[int, dict[str, Any]] = {}
_TASKS_LOCK = threading.Lock()


def _idea(cfg, idea_id: int) -> dict[str, Any]:
    idea = db.get_video_idea(cfg.db_path, idea_id)
    if not idea:
        raise HTTPException(status_code=404, detail="Video not found.")
    return idea


def _task(idea_id: int) -> dict[str, Any] | None:
    with _TASKS_LOCK:
        t = _TASKS.get(idea_id)
        return dict(t) if t else None


def _busy(cfg, idea_id: int) -> str:
    from services.job_queue_service import get_running_job_for_idea
    from services.video_production_service import read_render_lock, render_busy_message

    t = _task(idea_id)
    if t and t["phase"] in {"visuals", "rendering"}:
        return "This video is being created right now. Wait for it to finish."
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


# ---------------------------------------------------------------- Video Production


def _scenes(cfg, idea_id: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from services.auto_visuals_service import is_text_card_scene, load_scenes_manifest

    manifest = load_scenes_manifest(cfg, idea_id) or {}
    out = []
    for sc in manifest.get("scenes") or []:
        if not isinstance(sc, dict):
            continue
        path = str(sc.get("asset_path") or "")
        exists = bool(path) and Path(path).is_file()
        out.append(
            {
                "number": int(sc.get("scene_number") or len(out) + 1),
                "start": float(sc.get("start_sec") or 0),
                "end": float(sc.get("end_sec") or 0),
                "duration": float(sc.get("duration_sec") or 0),
                "narration": str(sc.get("narration") or ""),
                "prompt": str(sc.get("visual_prompt") or ""),
                "hint": str(sc.get("script_visual_hint") or ""),
                "provider": str(sc.get("provider") or ""),
                "asset_type": str(sc.get("asset_type") or "image"),
                "asset_url": media_url(cfg, path) if exists else None,
                "missing": not exists,
                "text_card": is_text_card_scene(sc),
                "license": str(sc.get("license_status") or ""),
                "license_source": str(sc.get("license_source") or ""),
                "safety_flagged": bool(sc.get("safety_flagged")),
                "keywords": [str(k) for k in sc.get("stock_keywords") or []][:3],
                "mood": str(sc.get("mood") or ""),
                "library_asset_id": int(sc["library_asset_id"]) if sc.get("library_asset_id") else None,
                "from_library": bool(sc.get("from_library")),
                "match_reasons": [str(r) for r in sc.get("match_reasons") or []][:4],
                "motion": str(sc.get("motion") or "auto"),
                "transition": str(sc.get("transition") or "auto"),
                "clip_fallback": bool(sc.get("clip_fallback")),
            }
        )
    meta = {
        "visual_mode": manifest.get("visual_mode") or "",
        "visual_style": manifest.get("visual_style") or "",
        "usage": manifest.get("usage_metrics") or {},
    }
    return out, meta


def _jobs(cfg, idea_id: int) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from core.models import PipelineJob

    with db.session_scope(cfg.db_path) as session:
        rows = session.scalars(
            select(PipelineJob).where(PipelineJob.idea_id == idea_id).order_by(PipelineJob.id.desc()).limit(8)
        ).all()
        return [
            {
                "id": j.id,
                "type": j.job_type,
                "status": j.status,
                "attempts": j.attempt,
                "max_attempts": j.max_attempts,
                "error": (j.last_error or "")[:600],
                "created_at": iso(j.created_at),
                "finished_at": iso(j.finished_at),
            }
            for j in rows
        ]


def _logs(cfg, idea_id: int, limit: int = 40) -> list[dict[str, Any]]:
    from sqlalchemy import select

    from core.models import ActivityLog

    with db.session_scope(cfg.db_path) as session:
        rows = session.scalars(
            select(ActivityLog).where(ActivityLog.idea_id == idea_id).order_by(ActivityLog.id.desc()).limit(limit)
        ).all()
        return [
            {"id": r.id, "at": iso(r.created_at), "stage": r.stage, "action": r.action, "details": (r.details or "")[:400]}
            for r in rows
        ]


@router.get("/production/{idea_id}")
def production(idea_id: int) -> dict[str, Any]:
    from services.audio_quality_service import load_word_timings
    from services.music_library_service import usable_tracks
    from services.video_production_service import read_render_progress

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    scenes, meta = _scenes(cfg, idea_id)
    summary = project_summary(cfg, idea)
    audio = Path(str(idea.get("voiceover_audio_path") or ""))
    srt = Path(str(idea.get("voiceover_subtitle_path") or ""))
    has_audio = bool(idea.get("voiceover_audio_path")) and audio.is_file()
    has_srt = bool(idea.get("voiceover_subtitle_path")) and srt.is_file()
    export_dir = cfg.drafts_dir / f"video_{idea_id}"
    has_export = (export_dir / "manifest.json").exists()
    real = sum(1 for s in scenes if not s["text_card"] and not s["missing"])
    drafts = dict((idea.get("step_drafts") or {}).get("Video") or {})
    from services.auto_visuals_service import load_scenes_manifest
    from services.scene_selection_service import rank_music_for_idea

    music_rank = rank_music_for_idea(cfg.db_path, idea, list((load_scenes_manifest(cfg, idea_id) or {}).get("scenes") or []))
    tracks = music_rank["tracks"] or usable_tracks(cfg.db_path)
    top = music_rank["tracks"][0] if music_rank["tracks"] else None
    style_value = str(drafts.get("style") or cfg.visual_style)
    style_label = next((k for k, v in VISUAL_STYLES.items() if v == style_value), "Studio default")

    outdated = None
    try:
        from api.routes_studio import _voiceover_outdated

        outdated = _voiceover_outdated(cfg, idea)
    except Exception:  # noqa: BLE001 - a hint only
        outdated = None

    stages = [
        {"key": "script", "label": "Script", "state": "done" if idea.get("script_draft") else "todo",
         "detail": f"Version {idea.get('script_version') or 0}" if idea.get("script_draft") else "Not written yet", "link": "/script"},
        {"key": "voice", "label": "Voiceover", "state": ("warn" if outdated else "done") if has_audio else "todo",
         "detail": ("Doesn't match the script" if outdated else f"{float(idea.get('voiceover_duration') or 0):.0f}s") if has_audio else "Not made yet",
         "link": "/voice"},
        {"key": "subtitles", "label": "Subtitles", "state": "done" if has_srt else "todo",
         "detail": ("Word-timed captions" if load_word_timings(srt) else "Line timing") if has_srt else "Made with the voiceover", "link": "/voice"},
        {"key": "visuals", "label": "Pictures", "state": ("done" if real == len(scenes) else "warn") if scenes else "todo",
         "detail": f"{real} of {len(scenes)} real pictures" if scenes else "Made when you create the video", "link": None},
        {"key": "render", "label": "Video file", "state": "done" if summary["has_video"] else ("warn" if has_export else "todo"),
         "detail": "Finished MP4" if summary["has_video"] else ("Export package only" if has_export else "Not rendered yet"), "link": None},
    ]

    task = _task(idea_id)
    if task and task.get("started"):
        task["elapsed"] = int((task.get("finished") or time.time()) - task["started"])
    progress = read_render_progress(cfg, idea_id)
    return {
        "project": summary,
        "busy": _busy(cfg, idea_id),
        "task": task,
        "render_progress": progress,
        "stages": stages,
        "can_create": has_audio and bool(idea.get("script_draft")),
        "voiceover_outdated": outdated,
        "video": {
            "url": summary["video_url"],
            "aspect": "9:16" if summary["format"] == "short" else "16:9",
            "duration": idea.get("video_duration") or None,
            "path_name": Path(str(idea.get("video_output_path") or "")).name if summary["has_video"] else "",
        },
        "export_package": {"exists": has_export, "folder": str(export_dir) if has_export else ""},
        "scenes": scenes,
        "scene_meta": meta,
        "settings": {
            "style": style_label if style_label in VISUAL_STYLES else "Studio default",
            "mode": str(drafts.get("visual_mode") or cfg.visual_mode or "hybrid"),
            "music": str(drafts.get("music") or "auto"),
            "aspect": "9:16" if summary["format"] == "short" else "16:9",
            "motion": str(drafts.get("motion") or "calm"),
            "transition": str(drafts.get("transition") or "crossfade"),
            "voice_volume": float(drafts.get("voice_volume") or 1.0),
            "music_volume": float(drafts.get("music_volume") or db.get_preference(cfg.db_path, "background_music_volume", "0.15") or 0.15),
        },
        "render_report": _render_report(cfg, idea_id, summary["has_video"]),
        "options": {
            "styles": ["Studio default", *VISUAL_STYLES.keys()],
            "modes": [{"key": k, "label": v} for k, v in VISUAL_MODES.items()],
            "music": [{"key": "auto", "label": "Automatic (from music library)"}, {"key": "none", "label": "No music"}]
            + [{"key": t["file_path"], "label": f"{t['title']} ({t['mood'] or 'any mood'})" + (" · best match" if top and t["id"] == top["id"] else ""),
                "url": media_url(cfg, t["file_path"])}
               for t in tracks],
            "music_tracks": len(tracks),
            "motions": [{"key": k, "label": v} for k, v in MOTION_OPTIONS.items()],
            "transitions": [{"key": k, "label": v} for k, v in TRANSITION_OPTIONS.items()],
            "licenses": list(AUTHORIZED_LICENSE_STATUSES),
        },
        "music_pick": {
            "category": music_rank["category_label"],
            "moods": music_rank["moods"],
            "track": {"title": top["title"], "creator": top.get("creator") or "", "mood": top.get("mood") or "",
                      "category": top.get("category_label") or "", "url": media_url(cfg, top["file_path"])} if top else None,
            "reasons": top["reasons"] if top else [],
        },
        "jobs": _jobs(cfg, idea_id),
        "logs": _logs(cfg, idea_id),
    }


def _render_report(cfg, idea_id: int, has_video: bool) -> dict[str, Any] | None:
    """What the last render chose and measured (size, motion, soft pictures, loudness), if any."""
    import json

    try:
        report = json.loads((cfg.drafts_dir / f"idea_{idea_id}" / "render_report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    # Without a finished video, only show a report whose checks failed (it says why there is no video).
    if has_video or (isinstance(report.get("qa"), dict) and not report["qa"].get("passed", True)):
        return report
    return None


class CreateVideo(BaseModel):
    style: str = "Studio default"
    mode: str = "hybrid"
    music: str = Field("auto", max_length=600)
    aspect: str = "9:16"
    force: bool = False
    motion: str = "calm"
    transition: str = "crossfade"
    voice_volume: float = Field(1.0, ge=0.3, le=2.0)
    music_volume: float = Field(0.15, ge=0.0, le=0.6)


def _run_create(cfg, idea_id: int, body: CreateVideo, style: str, music_arg: str | None) -> None:
    from services.auto_visuals_service import run_auto_visuals_for_idea
    from services.project_service import invalidate_if_edited_after_approval
    from services.video_production_service import assemble_auto_visuals_video

    def update(**kw: Any) -> None:
        with _TASKS_LOCK:
            _TASKS[idea_id].update(kw)

    try:
        idea = db.get_video_idea(cfg.db_path, idea_id) or {}
        res = run_auto_visuals_for_idea(
            config=cfg,
            idea=idea,
            visual_mode_override=body.mode,
            visual_style_override=style,
            aspect_ratio_override=body.aspect,
            force_regenerate=body.force,
        )
        update(phase="rendering", visuals_message=str(res.get("message") or ""))
        ok, msg, _ = assemble_auto_visuals_video(
            cfg, idea_id, aspect_ratio=body.aspect, music_path=music_arg, music_volume=body.music_volume,
            motion_style=body.motion, transition=body.transition, voice_volume=body.voice_volume,
        )
        invalidate_if_edited_after_approval(cfg.db_path, idea, "Video Rendering", "Video created or re-rendered")
        db.clear_redo_step(cfg.db_path, idea_id, "Video")
        update(phase="done" if ok else "failed", ok=ok, message=msg, finished=time.time())
    except Exception as exc:  # noqa: BLE001 - every failure becomes a readable message on the page
        update(phase="failed", ok=False, message=str(exc) or exc.__class__.__name__, finished=time.time())


@router.post("/production/{idea_id}/create")
def create_video(idea_id: int, body: CreateVideo) -> dict[str, Any]:
    """Make the scene pictures, then render the MP4. Runs in the background; poll GET /production/{id}."""
    cfg = get_config()
    idea = _idea(cfg, idea_id)
    if body.mode not in VISUAL_MODES:
        raise HTTPException(status_code=422, detail="Choose how the pictures are found.")
    if body.style not in VISUAL_STYLES and body.style != "Studio default":
        raise HTTPException(status_code=422, detail="Choose one of the listed styles.")
    if body.aspect not in {"9:16", "16:9"}:
        raise HTTPException(status_code=422, detail="Aspect must be 9:16 or 16:9.")
    if body.motion not in MOTION_OPTIONS or body.transition not in TRANSITION_OPTIONS:
        raise HTTPException(status_code=422, detail="Choose one of the listed motion and transition options.")
    from services.music_library_service import usable_tracks

    if body.music not in {"auto", "none"} and body.music not in {t["file_path"] for t in usable_tracks(cfg.db_path)}:
        raise HTTPException(status_code=422, detail="That music track isn't in your licensed music library.")
    if not idea.get("voiceover_audio_path") or not Path(str(idea["voiceover_audio_path"])).is_file():
        raise HTTPException(status_code=409, detail="Make the voiceover first: the video is timed to it.")
    style = cfg.visual_style if body.style == "Studio default" else VISUAL_STYLES[body.style]
    music_arg = None if body.music == "auto" else ("" if body.music == "none" else body.music)
    with _TASKS_LOCK:
        running = _TASKS.get(idea_id)
        if running and running["phase"] in {"visuals", "rendering"}:
            raise HTTPException(status_code=409, detail="This video is already being created.")
    _require_not_busy(cfg, idea_id)
    db.save_step_draft(
        cfg.db_path, idea_id, "Video",
        {"style_label": body.style, "style": style, "visual_mode": body.mode, "aspect_ratio": body.aspect, "music": body.music,
         "motion": body.motion, "transition": body.transition, "voice_volume": body.voice_volume, "music_volume": body.music_volume},
    )
    with _TASKS_LOCK:
        _TASKS[idea_id] = {"phase": "visuals", "ok": None, "message": "", "started": time.time(), "finished": None}
    threading.Thread(target=_run_create, args=(cfg, idea_id, body, style, music_arg), daemon=True, name=f"create-video-{idea_id}").start()
    return production(idea_id)


class MixPreview(BaseModel):
    music: str = Field("auto", max_length=600)
    voice_volume: float = Field(1.0, ge=0.3, le=2.0)
    music_volume: float = Field(0.15, ge=0.0, le=0.6)


@router.post("/production/{idea_id}/mix-preview")
def mix_preview(idea_id: int, body: MixPreview) -> dict[str, Any]:
    """The first 20 s of the finished soundtrack (voice, music, ducking, loudness) to listen to before rendering."""
    from core.exceptions import StudioError
    from services.audio_master import master_soundtrack, summary

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    voice = Path(str(idea.get("voiceover_audio_path") or ""))
    if not idea.get("voiceover_audio_path") or not voice.is_file():
        raise HTTPException(status_code=409, detail="Make the voiceover first.")
    music, track_title = _music_for(cfg, idea, body.music)
    out = cfg.drafts_dir / f"idea_{idea_id}" / "mix_preview.wav"
    try:
        report = master_soundtrack(voice, out, music_path=music, voice_volume=body.voice_volume,
                                   music_volume=body.music_volume, max_seconds=20.0, tail_sec=0.0)
    except StudioError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    url = media_url(cfg, str(out)) or ""
    url += ("&" if "?" in url else "?") + f"t={int(time.time())}"  # a new link each time, so the player reloads
    return {"url": url, "track": track_title, "summary": summary(report), "report": report}


def _music_for(cfg, idea: dict[str, Any], key: str) -> tuple[Path | None, str]:
    """The track a music choice means for this video: "auto", "none" or a licensed track's path."""
    from services.music_library_service import usable_tracks
    from services.scene_selection_service import auto_music_for_idea

    if key == "auto":
        picked = auto_music_for_idea(cfg, idea)
        return (Path(picked["file_path"]), picked["title"]) if picked else (None, "")
    if key == "none":
        return None, ""
    track = next((t for t in usable_tracks(cfg.db_path) if t["file_path"] == key), None)
    if track is None:
        raise HTTPException(status_code=422, detail="That music track isn't in your licensed music library.")
    return Path(track["file_path"]), track["title"]


@router.get("/production/{idea_id}/tracks")
def production_tracks(idea_id: int, music: str = "auto", music_volume: float = 0.15, voice_volume: float = 1.0) -> dict[str, Any]:
    """Timeline tracks: voice and music outlines (same scale), caption lines and scene cuts."""
    from core.exceptions import StudioError
    from services.audio_master import waveforms
    from services.video_production_service import parse_srt_cues

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    voice = Path(str(idea.get("voiceover_audio_path") or ""))
    if not idea.get("voiceover_audio_path") or not voice.is_file():
        raise HTTPException(status_code=409, detail="Make the voiceover first.")
    track_path, title = _music_for(cfg, idea, music)
    try:
        waves = waveforms(voice, track_path, music_volume=max(0.0, min(0.6, music_volume)),
                          voice_volume=max(0.3, min(2.0, voice_volume)))
    except StudioError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    srt = Path(str(idea.get("voiceover_subtitle_path") or ""))
    captions = []
    if idea.get("voiceover_subtitle_path") and srt.is_file():
        captions = [{"start": float(c["start"]), "end": float(c["end"]), "text": str(c.get("text") or "")} for c in parse_srt_cues(srt)]
    scenes, _ = _scenes(cfg, idea_id)
    return {**waves, "music_title": title, "captions": captions,
            "scenes": [{"number": sc["number"], "start": sc["start"], "end": sc["end"]} for sc in scenes]}


class EditScene(BaseModel):
    motion: str | None = Field(None, max_length=20)
    transition: str | None = Field(None, max_length=20)
    duration: float | None = Field(None, gt=0, le=600)


@router.patch("/production/{idea_id}/scenes/{scene}")
def edit_scene_route(idea_id: int, scene: int, body: EditScene) -> dict[str, Any]:
    """Change one scene's motion, transition into the next scene, or length. Render again to see it."""
    from services.auto_visuals_service import edit_scene

    cfg = get_config()
    _idea(cfg, idea_id)
    _require_not_busy(cfg, idea_id)
    ok, msg, _ = edit_scene(cfg, idea_id, scene, motion=body.motion, transition=body.transition, duration=body.duration)
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": True, "message": msg, **production(idea_id)}


class RedoScene(BaseModel):
    prompt: str = Field("", max_length=1500)


@router.post("/production/{idea_id}/scenes/{scene}/redo")
def redo_scene(idea_id: int, scene: int, body: RedoScene) -> dict[str, Any]:
    """Find or make a new picture for one scene. Render the video again afterwards to use it."""
    from services.auto_visuals_service import regenerate_single_scene_visual

    cfg = get_config()
    _idea(cfg, idea_id)
    _require_not_busy(cfg, idea_id)
    ok, msg, _ = regenerate_single_scene_visual(cfg, idea_id, scene, prompt_override=body.prompt.strip() or None)
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": True, "message": msg, **production(idea_id)}


@router.get("/production/{idea_id}/scenes/{scene}/library")
def scene_library(idea_id: int, scene: int) -> dict[str, Any]:
    """Your library's pictures and clips ranked for one scene (best keyword match first)."""
    from api.routes_library import _asset_out
    from core.exceptions import StudioError
    from services.auto_visuals_service import library_candidates_for_scene

    cfg = get_config()
    _idea(cfg, idea_id)
    try:
        data = library_candidates_for_scene(cfg, idea_id, scene)
    except StudioError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    keep = ("score", "matched", "strong_match", "reasons", "used_in_scene", "current")
    return {
        "keywords": data["keywords"],
        "category": data["category"],
        "candidates": [{**_asset_out(cfg, {k: v for k, v in c.items() if k not in keep}), **{k: c[k] for k in keep}}
                       for c in data["candidates"][:60]],
    }


class UseLibrary(BaseModel):
    asset_id: int = Field(..., ge=1)


@router.post("/production/{idea_id}/scenes/{scene}/library")
def use_scene_library(idea_id: int, scene: int, body: UseLibrary) -> dict[str, Any]:
    """Put a library picture or clip on one scene. Render the video again afterwards to use it."""
    from services.auto_visuals_service import use_library_asset_for_scene

    cfg = get_config()
    _idea(cfg, idea_id)
    _require_not_busy(cfg, idea_id)
    ok, msg, _ = use_library_asset_for_scene(cfg, idea_id, scene, body.asset_id)
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": True, "message": msg, **production(idea_id)}


def _license_or_422(license_status: str, source: str) -> None:
    if license_status not in AUTHORIZED_LICENSE_STATUSES:
        raise HTTPException(status_code=422, detail="Choose who owns this file (its licence).")
    if license_status != "Original Creation" and not source.strip():
        raise HTTPException(status_code=422, detail="Add where the licence comes from (link, author or receipt) for files you didn't make yourself.")


@router.post("/production/{idea_id}/scenes/{scene}/replace")
async def replace_scene(
    idea_id: int,
    scene: int,
    file: UploadFile = File(...),
    license_status: str = Form(...),
    license_source: str = Form(""),
) -> dict[str, Any]:
    """Use your own picture or clip for one scene (with its licence)."""
    from services.auto_visuals_service import replace_single_scene_visual

    cfg = get_config()
    _idea(cfg, idea_id)
    _require_not_busy(cfg, idea_id)
    _license_or_422(license_status, license_source)
    name = safe_upload_name(file.filename, "scene")
    if Path(name).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".mp4"}:
        raise HTTPException(status_code=422, detail="Use a PNG, JPG, WEBP picture or an MP4 clip.")
    raw = await file.read(MAX_IMAGE_BYTES * 8 + 1)
    if len(raw) > (MAX_VIDEO_BYTES if name.lower().endswith(".mp4") else MAX_IMAGE_BYTES):
        raise HTTPException(status_code=413, detail="That file is too big.")
    ok, msg, _ = replace_single_scene_visual(
        cfg, idea_id, scene, name, raw, license_status=license_status, license_source=license_source.strip() or "Created by me"
    )
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": True, "message": msg, **production(idea_id)}


@router.post("/production/{idea_id}/attach")
async def attach_render(idea_id: int, file: UploadFile = File(...)) -> dict[str, Any]:
    """Use an MP4 rendered elsewhere (from the export package). It is checked before it counts as the video."""
    from services.video_production_service import attach_external_render

    cfg = get_config()
    _idea(cfg, idea_id)
    _require_not_busy(cfg, idea_id)
    if not safe_upload_name(file.filename, "video.mp4").lower().endswith(".mp4"):
        raise HTTPException(status_code=422, detail="Attach an MP4 file.")
    folder = cfg.drafts_dir / f"video_{idea_id}"
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "uploaded_render.mp4"
    size = 0
    with tmp.open("wb") as fh:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_VIDEO_BYTES:
                fh.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail="That file is over 1 GB.")
            fh.write(chunk)
    try:
        ok, msg, _ = attach_external_render(cfg, idea_id, tmp)
    finally:
        tmp.unlink(missing_ok=True)
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": True, "message": msg, **production(idea_id)}


@router.post("/production/{idea_id}/resume")
def resume(idea_id: int) -> dict[str, Any]:
    """Queue automatic production again (it continues from what's already made and stops at Gate 2)."""
    from services.scheduler_service import queue_production_after_topic_approval

    cfg = get_config()
    _idea(cfg, idea_id)
    ok_topic, _ = db.has_stage_approval(cfg.db_path, idea_id, ("Topic Approval",))
    if not ok_topic:
        raise HTTPException(status_code=409, detail="Approve the topic (Gate 1) first.")
    _require_not_busy(cfg, idea_id)
    ok, msg = queue_production_after_topic_approval(cfg, idea_id)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"ok": True, "message": msg, **production(idea_id)}


# ---------------------------------------------------------------- Thumbnail Studio


def _rgb(c: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % c


@router.get("/thumbnails/{idea_id}")
def thumbnails(idea_id: int) -> dict[str, Any]:
    from services.auto_visuals_service import cloudflare_image_configured
    from services.content_checks_service import check_thumbnail_quality
    from services.thumbnail_service import BRAND_PALETTES, load_brand_profile

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    summary = project_summary(cfg, idea)
    brand = load_brand_profile(cfg.db_path)
    items = []
    for th in db.list_thumbnails(cfg.db_path, idea_id):
        comp = dict(th.get("composition") or {})
        path = str(th.get("image_path") or "")
        exists = bool(path) and Path(path).is_file()
        q = check_thumbnail_quality(path, str(th.get("overlay_text") or ""), is_short="9:16" in str(th.get("format_type") or ""))
        items.append(
            {
                "id": th["id"],
                "label": th.get("variant_label") or "",
                "format": th.get("format_type") or "",
                "headline": th.get("overlay_text") or "",
                "subtext": th.get("subtitle_text") or "",
                "highlight": comp.get("highlight_word") or "",
                "palette": th.get("theme_palette") or "",
                "notes": th.get("concept_notes") or "",
                "width": th.get("width"),
                "height": th.get("height"),
                "selected": bool(th.get("is_selected")),
                "url": media_url(cfg, path) if exists else None,
                "download_name": Path(path).name if exists else "",
                "quality": {"status": q.status, "details": q.details, "fix": q.fix},
                "created_at": th.get("created_at"),
            }
        )
    return {
        "project": summary,
        "thumbnails": items,
        "default_format": "9:16 Shorts" if summary["format"] == "short" else "16:9 Long-form",
        "brand_name": brand.brand_name,
        "default_palette": brand.default_palette,
        "palettes": [
            {"name": n, "bg": _rgb(p.bg_primary), "bg2": _rgb(p.bg_secondary), "accent": _rgb(p.accent), "text": _rgb(p.text_primary)}
            for n, p in BRAND_PALETTES.items()
        ],
        "ai_image_ready": bool(getattr(cfg, "gemini_api_key_set", False)) or cloudflare_image_configured(),
        "seo_thumbnail_text": idea.get("seo_thumbnail_text") or "",
    }


@router.post("/thumbnails/{idea_id}/generate")
async def generate_thumbnails(
    idea_id: int,
    format: str = Form(...),
    palette: str = Form(...),
    brand_name: str = Form("", max_length=40),
    use_ai: bool = Form(False),
    ai_background: bool = Form(False),
    background: UploadFile | None = File(None),
) -> dict[str, Any]:
    """Make three thumbnail options. A background picture you upload is used instead of an AI one."""
    from services.project_service import invalidate_if_edited_after_approval
    from services.thumbnail_service import BRAND_PALETTES, create_thumbnail_variations, load_brand_profile, save_brand_profile

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    if format not in {"16:9 Long-form", "9:16 Shorts"}:
        raise HTTPException(status_code=422, detail="Size must be 16:9 or 9:16.")
    if palette not in BRAND_PALETTES:
        raise HTTPException(status_code=422, detail="Choose one of the colour themes.")
    bg_path: str | None = None
    if background is not None and background.filename:
        name = safe_upload_name(background.filename, "background.png")
        if Path(name).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}:
            raise HTTPException(status_code=422, detail="The background must be a PNG, JPG or WEBP picture.")
        raw = await background.read(MAX_IMAGE_BYTES + 1)
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="That picture is over 25 MB.")
        target = cfg.assets_dir / f"thumb_bg_{idea_id}_{name}"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        bg_path = str(target)
    brand = load_brand_profile(cfg.db_path)
    save_brand_profile(cfg.db_path, brand_name=brand_name.strip() or brand.brand_name, brand_tagline=brand.brand_tagline, default_palette=palette)
    ok, msg, _ = create_thumbnail_variations(
        config=cfg, idea=idea, format_type=format, use_ai_concepts=use_ai, bg_asset_path=bg_path, ai_background=ai_background
    )
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    invalidate_if_edited_after_approval(cfg.db_path, idea, "Thumbnail", "Generated new thumbnail options")
    db.clear_redo_step(cfg.db_path, idea_id, "Thumbnail")
    return {"ok": True, "message": msg, **thumbnails(idea_id)}


class SelectThumb(BaseModel):
    thumbnail_id: int


@router.post("/thumbnails/{idea_id}/select")
def select_thumbnail(idea_id: int, body: SelectThumb) -> dict[str, Any]:
    from services.project_service import invalidate_if_edited_after_approval

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    current = next((t for t in db.list_thumbnails(cfg.db_path, idea_id) if t.get("is_selected")), None)
    if not db.select_thumbnail_variant(cfg.db_path, idea_id, body.thumbnail_id):
        raise HTTPException(status_code=404, detail="That thumbnail doesn't belong to this video.")
    if current is None or current["id"] != body.thumbnail_id:
        # The final approval covered the thumbnail that was chosen then.
        invalidate_if_edited_after_approval(cfg.db_path, idea, "Thumbnail", "Chose a different thumbnail")
    return {"ok": True, "message": "Thumbnail chosen. This one is uploaded with the video.", **thumbnails(idea_id)}


class EditThumb(BaseModel):
    thumbnail_id: int
    headline: str = Field(..., min_length=1, max_length=80)
    highlight: str = Field("", max_length=40)
    subtext: str = Field("", max_length=80)
    palette: str


@router.post("/thumbnails/{idea_id}/edit")
def edit_thumbnail(idea_id: int, body: EditThumb) -> dict[str, Any]:
    """Change a thumbnail's words or colours and draw it again."""
    from services.project_service import invalidate_if_edited_after_approval
    from services.thumbnail_service import BRAND_PALETTES, edit_and_recompose_thumbnail

    cfg = get_config()
    idea = _idea(cfg, idea_id)
    thumb = next((t for t in db.list_thumbnails(cfg.db_path, idea_id) if t["id"] == body.thumbnail_id), None)
    if thumb is None:
        raise HTTPException(status_code=404, detail="That thumbnail doesn't belong to this video.")
    if body.palette not in BRAND_PALETTES:
        raise HTTPException(status_code=422, detail="Choose one of the colour themes.")
    highlight = body.highlight.strip()
    if highlight and highlight.lower() not in body.headline.lower():
        raise HTTPException(status_code=422, detail="The coloured word must be one of the words in the big text.")
    comp = dict(thumb.get("composition") or {})
    ok, msg = edit_and_recompose_thumbnail(
        cfg,
        thumb,
        variant_label=str(thumb.get("variant_label") or "Edited"),
        concept_notes=str(thumb.get("concept_notes") or ""),
        overlay_text=body.headline.strip(),
        subtitle_text=body.subtext.strip(),
        badge_label=str(comp.get("badge_label") or ""),
        theme_palette=body.palette,
        layout_style=str(comp.get("layout_style") or "Impact"),
        brand_name=str(thumb.get("brand_name") or ""),
        bg_asset_path=str(comp.get("bg_asset_path") or "") or None,
        highlight_word=highlight,
    )
    if not ok:
        raise HTTPException(status_code=422, detail=msg)
    if thumb.get("is_selected"):
        invalidate_if_edited_after_approval(cfg.db_path, idea, "Thumbnail", "Edited the selected thumbnail")
    return {"ok": True, "message": msg, **thumbnails(idea_id)}
