"""Media Library routes: the channel's music library (Phase 1). Images and clips join in Phase 2.

Nothing is downloaded unless the person presses Add on a search result; the licence is re-checked on the
server at that moment and saved as proof with the file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from api.common import get_config, media_url
from core.exceptions import StudioError

router = APIRouter()

MAX_UPLOAD_BYTES = 40 * 1024 * 1024


def _track_out(cfg, t: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in t.items() if k not in {"file_path", "license_proof_path"}}
    out["url"] = media_url(cfg, t["file_path"])
    out["problems"] = list(t["problems"])
    return out


def _library(cfg) -> dict[str, Any]:
    from core.validators import AUTHORIZED_LICENSE_STATUSES
    from services.music_library_service import CC_VARIANTS, MUSIC_CATEGORIES, UNCATEGORISED, list_music_tracks

    tracks = [_track_out(cfg, t) for t in list_music_tracks(cfg.db_path)]
    counts: dict[str, int] = {}
    for t in tracks:
        counts[t["category"]] = counts.get(t["category"], 0) + 1
    categories = [{"key": k, "label": v[0], "count": counts.get(k, 0)} for k, v in MUSIC_CATEGORIES.items()]
    if counts.get(UNCATEGORISED):
        categories.append({"key": UNCATEGORISED, "label": "Uncategorised", "count": counts[UNCATEGORISED]})
    return {
        "categories": categories,
        "tracks": tracks,
        "usable": sum(1 for t in tracks if not t["problems"]),
        "target": 20,
        "licenses": list(AUTHORIZED_LICENSE_STATUSES),
        "cc_variants": list(CC_VARIANTS),
    }


@router.get("/library/music")
def music_library() -> dict[str, Any]:
    return _library(get_config())


@router.get("/library/music/search")
def music_search(
    category: str = Query(..., max_length=40),
    q: str = Query("", max_length=80),
    page: int = Query(1, ge=1, le=10),
) -> dict[str, Any]:
    from services.music_sources_service import search_music

    try:
        return search_music(get_config(), category, q, page)
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


class DownloadBody(BaseModel):
    id: str = Field(..., min_length=8, max_length=64)
    category: str = Field(..., max_length=40)


@router.post("/library/music/download")
def music_download(body: DownloadBody) -> dict[str, Any]:
    from services.music_sources_service import download_music

    cfg = get_config()
    try:
        ok, msg, track_id = download_music(cfg, body.id, body.category)
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if not ok and track_id is None:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": ok, "message": msg, "track_id": track_id, **_library(cfg)}


@router.post("/library/music/upload")
async def music_upload(
    file: UploadFile = File(...),
    title: str = Form("", max_length=200),
    creator: str = Form("", max_length=200),
    category: str = Form("", max_length=40),
    license_status: str = Form(...),
    license_source: str = Form("", max_length=300),
    license_url: str = Form("", max_length=300),
    attribution_text: str = Form("", max_length=500),
    cc_variant: str = Form(""),
    mood: str = Form("", max_length=60),
) -> dict[str, Any]:
    """Import a track you already have the rights to (for example from the YouTube Audio Library)."""
    from services.music_library_service import AUDIO_SUFFIXES, add_music_track

    cfg = get_config()
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() not in AUDIO_SUFFIXES:
        raise HTTPException(status_code=422, detail="Choose an MP3, WAV, M4A or OGG file.")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="That file is over 40 MB.")
    ok, msg, track_id = add_music_track(
        cfg, name, data, title, license_status, license_source, attribution_text, cc_variant, mood,
        category=category, creator=creator, license_url=license_url,
        source_url=license_source if license_source.startswith("http") else "",
    )
    if not ok:
        raise HTTPException(status_code=409 if track_id else 422, detail=msg)
    return {"ok": True, "message": msg, "track_id": track_id, **_library(cfg)}


class TrackEdit(BaseModel):
    category: str | None = Field(None, max_length=40)
    title: str | None = Field(None, max_length=200)
    mood: str | None = Field(None, max_length=60)
    favourite: bool | None = None


@router.patch("/library/music/{track_id}")
def music_edit(track_id: int, body: TrackEdit) -> dict[str, Any]:
    from services.music_library_service import update_music_track

    cfg = get_config()
    try:
        track = update_music_track(cfg, track_id, category=body.category, title=body.title, mood=body.mood, favourite=body.favourite)
    except StudioError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found.")
    return {"ok": True, "message": "Saved.", **_library(cfg)}


@router.delete("/library/music/{track_id}")
def music_delete(track_id: int, confirm_used: bool = False) -> dict[str, Any]:
    from services.music_library_service import get_music_track, remove_music_track

    cfg = get_config()
    track = get_music_track(cfg.db_path, track_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found.")
    if track["usage_count"] and not confirm_used:
        raise HTTPException(
            status_code=409,
            detail=f"\"{track['title']}\" was used in {track['usage_count']} video(s). Its licence proof is deleted with it; confirm to remove anyway.",
        )
    remove_music_track(cfg, track_id)
    return {"ok": True, "message": "Removed from the library (videos already made keep their sound).", **_library(cfg)}


@router.get("/library/music/{track_id}/licence")
def music_licence(track_id: int) -> dict[str, Any]:
    """The saved licence proof and where the track has been used."""
    from services.music_library_service import get_music_track, music_usage

    cfg = get_config()
    track = get_music_track(cfg.db_path, track_id)
    if track is None:
        raise HTTPException(status_code=404, detail="Track not found.")
    proof: dict[str, Any] | None = None
    path = Path(track["license_proof_path"]) if track["license_proof_path"] else None
    if path is not None and path.is_file():
        try:
            proof = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            proof = None
    from core import database as db

    usage = []
    for u in music_usage(cfg.db_path, track_id):
        idea = db.get_video_idea(cfg.db_path, u["idea_id"]) if u["idea_id"] else None
        usage.append({**u, "title": (idea or {}).get("title") or (f"Video #{u['idea_id']}" if u["idea_id"] else "Deleted video")})
    return {"track": _track_out(cfg, track), "proof": proof, "usage": usage}


# ---------------------------------------------------------------- Pictures and clips (Phase 2)

def _asset_out(cfg, a: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in a.items() if k not in {"file_path", "thumb_path", "license_proof_path"}}
    out["url"] = media_url(cfg, a["file_path"])
    out["thumb_url"] = media_url(cfg, a["thumb_path"]) or (out["url"] if a["kind"] == "image" else None)
    out["problems"] = list(a["problems"])
    return out


def _check_kind(kind: str) -> None:
    if kind not in {"image", "video"}:
        raise HTTPException(status_code=422, detail="kind must be image or video.")


def _media(cfg, kind: str) -> dict[str, Any]:
    from core.validators import AUTHORIZED_LICENSE_STATUSES
    from services.media_library_service import MEDIA_CATEGORIES, list_media
    from services.media_sources_service import providers
    from services.music_library_service import CC_VARIANTS

    assets = [_asset_out(cfg, a) for a in list_media(cfg.db_path, kind)]
    counts: dict[str, int] = {}
    for a in assets:
        counts[a["category"]] = counts.get(a["category"], 0) + 1
    return {
        "kind": kind,
        "categories": [{"key": k, "label": v[0], "count": counts.get(k, 0)} for k, v in MEDIA_CATEGORIES.items()],
        "assets": assets,
        "providers": providers(kind),
        "licenses": list(AUTHORIZED_LICENSE_STATUSES),
        "cc_variants": list(CC_VARIANTS),
    }


@router.get("/library/media")
def media_library(kind: str = Query("image")) -> dict[str, Any]:
    _check_kind(kind)
    return _media(get_config(), kind)


@router.get("/library/media/search")
def media_search(
    provider: str = Query(..., max_length=20),
    kind: str = Query("image"),
    category: str = Query(..., max_length=40),
    q: str = Query("", max_length=80),
    orientation: str = Query("any", max_length=12),
    page: int = Query(1, ge=1, le=10),
) -> dict[str, Any]:
    from services.media_sources_service import search_media

    _check_kind(kind)
    try:
        return search_media(get_config(), provider, kind, category, q, orientation, page)
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


class MediaDownloadBody(BaseModel):
    provider: str = Field(..., max_length=20)
    kind: str = Field(..., max_length=10)
    id: str = Field(..., min_length=1, max_length=64)
    category: str = Field(..., max_length=40)


@router.post("/library/media/download")
def media_download(body: MediaDownloadBody) -> dict[str, Any]:
    from services.media_sources_service import download_media

    _check_kind(body.kind)
    cfg = get_config()
    try:
        ok, msg, asset_id = download_media(cfg, body.provider, body.kind, body.id, body.category)
    except StudioError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    if not ok and asset_id is None:
        raise HTTPException(status_code=422, detail=msg)
    return {"ok": ok, "message": msg, "asset_id": asset_id, **_media(cfg, body.kind)}


MAX_MEDIA_UPLOAD = 150 * 1024 * 1024


@router.post("/library/media/upload")
async def media_upload(
    file: UploadFile = File(...),
    title: str = Form("", max_length=200),
    creator: str = Form("", max_length=200),
    category: str = Form(..., max_length=40),
    license_status: str = Form(...),
    license_source: str = Form("", max_length=300),
    license_url: str = Form("", max_length=300),
    attribution_text: str = Form("", max_length=500),
    cc_variant: str = Form(""),
    tags: str = Form("", max_length=500),
) -> dict[str, Any]:
    """Import a picture or clip you own or have a licence for."""
    from services.media_library_service import add_media_asset, kind_for_filename

    cfg = get_config()
    name = Path(file.filename or "").name
    kind = kind_for_filename(name)
    if kind is None:
        raise HTTPException(status_code=422, detail="Choose a JPG, PNG or WEBP picture, or an MP4, MOV or WEBM clip.")
    data = await file.read(MAX_MEDIA_UPLOAD + 1)
    if len(data) > MAX_MEDIA_UPLOAD:
        raise HTTPException(status_code=413, detail="That file is over 150 MB.")
    ok, msg, asset_id = add_media_asset(
        cfg, name, data, title=title, category=category, license_status=license_status, license_source=license_source,
        attribution_text=attribution_text, cc_variant=cc_variant, creator=creator, license_url=license_url,
        source_url=license_source if license_source.startswith("http") else "", tags=[t for t in tags.split(",")],
    )
    if not ok:
        raise HTTPException(status_code=409 if asset_id else 422, detail=msg)
    return {"ok": True, "message": msg, "asset_id": asset_id, **_media(cfg, kind)}


class MediaEdit(BaseModel):
    category: str | None = Field(None, max_length=40)
    title: str | None = Field(None, max_length=200)
    favourite: bool | None = None
    tags: list[str] | None = Field(None, max_length=25)
    not_duplicate: bool = False


@router.patch("/library/media/{asset_id}")
def media_edit(asset_id: int, body: MediaEdit) -> dict[str, Any]:
    from services.media_library_service import update_media

    cfg = get_config()
    try:
        asset = update_media(cfg, asset_id, category=body.category, title=body.title, favourite=body.favourite,
                             tags=body.tags, not_duplicate=body.not_duplicate)
    except StudioError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if asset is None:
        raise HTTPException(status_code=404, detail="Not found in the library.")
    return {"ok": True, "message": "Saved.", **_media(cfg, asset["kind"])}


@router.delete("/library/media/{asset_id}")
def media_delete(asset_id: int, confirm_used: bool = False) -> dict[str, Any]:
    from services.media_library_service import get_media, remove_media

    cfg = get_config()
    asset = get_media(cfg.db_path, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="Not found in the library.")
    if asset["usage_count"] and not confirm_used:
        raise HTTPException(
            status_code=409,
            detail=f"\"{asset['title']}\" is used in {asset['usage_count']} scene(s). Its licence proof is deleted with it; confirm to remove anyway.",
        )
    remove_media(cfg, asset_id)
    return {"ok": True, "message": "Removed from the library.", **_media(cfg, asset["kind"])}


class UnusedBody(BaseModel):
    kind: str = Field(..., max_length=10)
    category: str = Field("", max_length=40)
    confirm: bool = False


@router.post("/library/media/delete-unused")
def media_delete_unused(body: UnusedBody) -> dict[str, Any]:
    """Without confirm: how many would go. With confirm: remove assets no video uses (favourites are kept)."""
    from services.media_library_service import delete_unused_media, unused_media

    _check_kind(body.kind)
    cfg = get_config()
    if not body.confirm:
        doomed = unused_media(cfg.db_path, body.kind, body.category)
        return {"ok": True, "count": len(doomed), "message": f"{len(doomed)} unused, not favourited."}
    removed = delete_unused_media(cfg, body.kind, body.category)
    return {"ok": True, "count": removed, "message": f"Removed {removed} unused item(s).", **_media(cfg, body.kind)}


@router.get("/library/media/{asset_id}")
def media_detail(asset_id: int) -> dict[str, Any]:
    from core import database as db
    from services.media_library_service import get_media, media_usage

    cfg = get_config()
    asset = get_media(cfg.db_path, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="Not found in the library.")
    proof = None
    path = Path(asset["license_proof_path"]) if asset["license_proof_path"] else None
    if path is not None and path.is_file():
        try:
            proof = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            proof = None
    usage = []
    for u in media_usage(cfg.db_path, asset_id):
        idea = db.get_video_idea(cfg.db_path, u["idea_id"]) if u["idea_id"] else None
        usage.append({**u, "title": (idea or {}).get("title") or (f"Video #{u['idea_id']}" if u["idea_id"] else "Deleted video")})
    return {"asset": _asset_out(cfg, asset), "proof": proof, "usage": usage}
