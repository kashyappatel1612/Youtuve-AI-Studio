"""Channel-wide library of pictures and stock clips, stored once and reused across videos.

Every asset keeps its licence (the same rules as music: NC and ND Creative Commons are refused), a saved
licence proof, a small preview thumbnail, and a 64-bit difference hash used to spot near-duplicates
(the same photo re-encoded or resized). Exact duplicates (same file hash or same provider id) are never
stored twice. Usage is recorded per video and scene, so "delete unused" only removes assets no video uses.
"""

from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps
from sqlalchemy import func, select

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.logger import get_logger
from core.models import AssetTag, AssetUsage, LibraryAsset
from services.music_library_service import license_problems

logger = get_logger("media_library")

KINDS = ("image", "video")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".m4v"}
MAX_IMAGE_BYTES = 30 * 1024 * 1024
MAX_VIDEO_BYTES = 150 * 1024 * 1024
MAX_IMAGE_SIDE = 3840  # larger pictures are scaled down on import (4K is the most a video can use)
THUMB_SIDE = 480
NEAR_DUPLICATE_BITS = 6  # difference-hash distance at or below this = "looks like the same picture"
LOW_RES_SIDE = 1280  # longest side below this looks soft in a 1080p video

# key: (label, single search words for stock providers)
MEDIA_CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "technology": ("Technology and AI", ("technology", "artificial intelligence", "computer")),
    "business": ("Business and Finance", ("business", "finance", "office")),
    "nature": ("Nature and Environment", ("nature", "forest", "ocean")),
    "space": ("Space and Universe", ("space", "galaxy", "planet")),
    "science": ("Science and Education", ("science", "laboratory", "classroom")),
    "history": ("History and Documentary", ("history", "ancient", "museum")),
    "lifestyle": ("Lifestyle and People", ("people", "lifestyle", "friends")),
    "motivation": ("Motivation and Success", ("success", "sunrise", "mountain summit")),
    "cities": ("Cities and Architecture", ("city", "architecture", "skyline")),
    "cinematic": ("General Cinematic Footage", ("cinematic", "aerial", "landscape")),
}
UNCATEGORISED = "uncategorised"


def category_label(key: str) -> str:
    return MEDIA_CATEGORIES.get(key, ("Uncategorised", ()))[0]


def _root(config: AppConfig) -> Path:
    return config.content_dir / "library"


def media_dir(config: AppConfig, kind: str, category: str = "") -> Path:
    folder = "images" if kind == "image" else "videos"
    path = _root(config) / folder / (category if category in MEDIA_CATEGORIES else UNCATEGORISED)
    path.mkdir(parents=True, exist_ok=True)
    return path


def thumbs_dir(config: AppConfig) -> Path:
    path = _root(config) / "thumbnails"
    path.mkdir(parents=True, exist_ok=True)
    return path


def licences_dir(config: AppConfig) -> Path:
    path = _root(config) / "licences"
    path.mkdir(parents=True, exist_ok=True)
    return path


def kind_for_filename(filename: str) -> str | None:
    suffix = Path(filename).suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "image"
    if suffix in VIDEO_SUFFIXES:
        return "video"
    return None


def orientation(width: int | None, height: int | None) -> str:
    if not width or not height:
        return "unknown"
    ratio = width / height
    if ratio > 1.1:
        return "landscape"
    if ratio < 0.9:
        return "portrait"
    return "square"


def dhash(img: Image.Image) -> str:
    """64-bit difference hash: robust to resizing and recompression, so near-copies match."""
    small = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    px = list(small.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (1 if px[row * 9 + col] > px[row * 9 + col + 1] else 0)
    return f"{bits:016x}"


def hash_distance(a: str, b: str) -> int:
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        return 64


def _open_image(data: bytes) -> Image.Image:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:  # noqa: BLE001
        raise StudioError(f"The file can't be read as a picture: {exc}") from exc
    return ImageOps.exif_transpose(img)


def _video_info(path: Path) -> tuple[int, int, float, Image.Image | None]:
    """Width, height, duration and one frame (about a third of the way in) using PyAV."""
    import av

    try:
        with av.open(str(path)) as container:
            stream = next((s for s in container.streams if s.type == "video"), None)
            if stream is None:
                raise StudioError("The file has no video picture.")
            width, height = int(stream.codec_context.width or 0), int(stream.codec_context.height or 0)
            duration = 0.0
            if stream.duration and stream.time_base:
                duration = float(stream.duration * stream.time_base)
            elif container.duration:
                duration = container.duration / 1_000_000
            frame_img = None
            target = min(duration / 3, 2.0) if duration else 0.0
            for frame in container.decode(stream):
                if frame.time is None or frame.time >= target:
                    frame_img = frame.to_image()
                    break
    except StudioError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise StudioError(f"The file can't be read as a video: {exc}") from exc
    if not width or not height or frame_img is None:
        raise StudioError("The video has no readable frames.")
    return width, height, round(duration, 2), frame_img


def _save_thumb(config: AppConfig, img: Image.Image, digest: str) -> Path:
    thumb = img.convert("RGB")
    thumb.thumbnail((THUMB_SIDE, THUMB_SIDE), Image.Resampling.LANCZOS)
    path = thumbs_dir(config) / f"{digest[:16]}.jpg"
    thumb.save(path, "JPEG", quality=80, optimize=True)
    return path


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _row_to_asset(row: LibraryAsset, usage: tuple[int, datetime | None] = (0, None), tags: list[str] | None = None) -> dict[str, Any]:
    longest = max(row.width or 0, row.height or 0)
    asset = {
        "id": int(row.id),
        "kind": row.kind,
        "file_path": str(row.file_path),
        "thumb_path": str(row.thumb_path or ""),
        "title": row.title or Path(str(row.file_path)).stem,
        "creator": row.creator,
        "category": row.category or UNCATEGORISED,
        "category_label": category_label(row.category),
        "width": row.width,
        "height": row.height,
        "orientation": orientation(row.width, row.height),
        "low_res": bool(longest and longest < LOW_RES_SIDE),
        "duration_seconds": row.duration_seconds,
        "file_size": row.file_size,
        "provider": row.provider,
        "external_id": row.external_id,
        "source_url": row.source_url,
        "license_status": row.license_status,
        "cc_variant": row.license_variant,
        "license_url": row.license_url,
        "license_source": row.license_source,
        "attribution_text": row.attribution_text,
        "license_proof_path": str(row.license_proof_path or ""),
        "has_license_proof": bool(row.license_proof_path) and Path(str(row.license_proof_path)).exists(),
        "favourite": bool(row.favourite),
        "duplicate_of": row.duplicate_of,
        "downloaded_at": _iso(row.downloaded_at),
        "usage_count": int(usage[0]),
        "last_used_at": _iso(usage[1]),
        "tags": tags or [],
    }
    asset["problems"] = license_problems(asset["license_status"], asset["license_source"], asset["attribution_text"], asset["cc_variant"])
    if not Path(asset["file_path"]).exists():
        asset["problems"].append("File is missing on disk.")
    return asset


def list_media(db_path: Path, kind: str | None = None) -> list[dict[str, Any]]:
    """Pictures and/or clips with usage counts and tags, newest first."""
    with db.session_scope(db_path) as session:
        query = select(LibraryAsset).where(LibraryAsset.kind.in_([kind] if kind else list(KINDS)))
        rows = session.scalars(query.order_by(LibraryAsset.id.desc())).all()
        ids = [int(r.id) for r in rows]
        usage: dict[int, tuple[int, datetime | None]] = {}
        tags: dict[int, list[str]] = {}
        if ids:
            usage = {
                int(a): (int(n), last)
                for a, n, last in session.execute(
                    select(AssetUsage.asset_id, func.count(AssetUsage.id), func.max(AssetUsage.used_at))
                    .where(AssetUsage.asset_id.in_(ids))
                    .group_by(AssetUsage.asset_id)
                ).all()
            }
            for asset_id, tag in session.execute(
                select(AssetTag.asset_id, AssetTag.tag).where(AssetTag.asset_id.in_(ids)).order_by(AssetTag.tag)
            ).all():
                tags.setdefault(int(asset_id), []).append(tag)
        return [_row_to_asset(r, usage.get(int(r.id), (0, None)), tags.get(int(r.id))) for r in rows]


def get_media(db_path: Path, asset_id: int) -> dict[str, Any] | None:
    with db.session_scope(db_path) as session:
        row = session.get(LibraryAsset, int(asset_id))
        if row is None or row.kind not in KINDS:
            return None
        n, last = session.execute(
            select(func.count(AssetUsage.id), func.max(AssetUsage.used_at)).where(AssetUsage.asset_id == int(asset_id))
        ).one()
        tags = list(session.scalars(select(AssetTag.tag).where(AssetTag.asset_id == int(asset_id)).order_by(AssetTag.tag)).all())
        return _row_to_asset(row, (int(n), last), tags)


def find_existing_media(db_path: Path, sha256: str = "", provider: str = "", external_id: str = "") -> dict[str, Any] | None:
    with db.session_scope(db_path) as session:
        row = None
        if sha256:
            row = session.scalars(select(LibraryAsset).where(LibraryAsset.sha256 == sha256)).first()
        if row is None and provider and external_id:
            row = session.scalars(
                select(LibraryAsset).where(LibraryAsset.provider == provider, LibraryAsset.external_id == external_id)
            ).first()
        return _row_to_asset(row) if row is not None and row.kind in KINDS else None


def owned_external_ids(db_path: Path, provider: str) -> dict[str, int]:
    with db.session_scope(db_path) as session:
        rows = session.execute(
            select(LibraryAsset.external_id, LibraryAsset.id).where(LibraryAsset.provider == provider, LibraryAsset.kind.in_(KINDS))
        ).all()
        return {str(e): int(i) for e, i in rows if e}


def _nearest_duplicate(db_path: Path, kind: str, phash: str) -> int | None:
    with db.session_scope(db_path) as session:
        rows = session.execute(
            select(LibraryAsset.id, LibraryAsset.phash).where(LibraryAsset.kind == kind, LibraryAsset.phash != "")
        ).all()
    best: tuple[int, int] | None = None
    for asset_id, other in rows:
        dist = hash_distance(phash, other)
        if dist <= NEAR_DUPLICATE_BITS and (best is None or dist < best[0]):
            best = (dist, int(asset_id))
    return best[1] if best else None


def add_media_asset(
    config: AppConfig,
    filename: str,
    data: bytes,
    *,
    title: str,
    category: str,
    license_status: str,
    license_source: str = "",
    attribution_text: str = "",
    cc_variant: str = "",
    creator: str = "",
    provider: str = "manual_upload",
    external_id: str = "",
    source_url: str = "",
    license_url: str = "",
    proof: dict[str, Any] | None = None,
    tags: list[str] | None = None,
) -> tuple[bool, str, int | None]:
    """Check the licence and the file, then store it once with a thumbnail, hash and licence proof."""
    kind = kind_for_filename(filename)
    if kind is None:
        return False, "Use a JPG, PNG or WEBP picture, or an MP4, MOV or WEBM clip.", None
    limit = MAX_IMAGE_BYTES if kind == "image" else MAX_VIDEO_BYTES
    if not data or len(data) > limit:
        return False, f"The file is empty or larger than {limit // (1024 * 1024)} MB.", None
    if category not in MEDIA_CATEGORIES:
        return False, f"Choose a category (got '{category or 'none'}').", None
    problems = license_problems(license_status, license_source, attribution_text, cc_variant)
    if problems:
        return False, "Not added: " + " ".join(problems), None
    digest = hashlib.sha256(data).hexdigest()
    existing = find_existing_media(config.db_path, sha256=digest, provider=provider if external_id else "", external_id=external_id)
    if existing is not None:
        return False, f"Already in the library as \"{existing['title']}\".", existing["id"]

    folder = media_dir(config, kind, category)
    if kind == "image":
        try:
            img = _open_image(data)
        except StudioError as exc:
            return False, str(exc), None
        width, height = img.size
        duration = None
        suffix = Path(filename).suffix.lower()
        stored = data
        if max(width, height) > MAX_IMAGE_SIDE:
            img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
            width, height = img.size
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=92, optimize=True)
            stored, suffix = buf.getvalue(), ".jpg"
        dest = folder / f"{digest[:16]}{'.jpg' if suffix == '.jpeg' else suffix}"
        dest.write_bytes(stored)
        frame = img
    else:
        dest = folder / f"{digest[:16]}{Path(filename).suffix.lower()}"
        dest.write_bytes(data)
        try:
            width, height, duration, frame = _video_info(dest)
        except StudioError as exc:
            dest.unlink(missing_ok=True)
            return False, str(exc), None
        if duration and duration < 1.0:
            dest.unlink(missing_ok=True)
            return False, "The clip is shorter than a second.", None
    phash = dhash(frame)
    thumb = _save_thumb(config, frame, digest)
    duplicate_of = _nearest_duplicate(config.db_path, kind, phash)
    title = title.strip()[:200] or Path(filename).stem
    proof_record = {
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "sha256": digest,
        "kind": kind,
        "title": title,
        "creator": creator,
        "provider": provider,
        "external_id": external_id,
        "source_url": source_url,
        "license_status": license_status,
        "license_variant": cc_variant,
        "license_url": license_url,
        "license_source": license_source,
        "attribution_text": attribution_text,
        "original_filename": Path(filename).name,
        "width": width,
        "height": height,
        "duration_seconds": duration,
        **({"source_record": proof} if proof else {}),
    }
    proof_path = licences_dir(config) / f"{kind}_{digest[:16]}.json"
    proof_path.write_text(json.dumps(proof_record, ensure_ascii=False, indent=2), encoding="utf-8")
    with db.session_scope(config.db_path) as session:
        row = LibraryAsset(
            kind=kind,
            category=category,
            title=title,
            creator=creator.strip()[:200],
            file_path=str(dest),
            sha256=digest,
            file_size=dest.stat().st_size,
            duration_seconds=duration,
            width=width,
            height=height,
            provider=provider[:40],
            external_id=external_id[:120],
            source_url=source_url[:500],
            license_status=license_status,
            license_variant=cc_variant[:30],
            license_url=license_url[:300],
            license_source=license_source.strip()[:250],
            attribution_text=attribution_text.strip(),
            license_proof_path=str(proof_path),
            thumb_path=str(thumb),
            phash=phash,
            duplicate_of=duplicate_of,
        )
        session.add(row)
        session.flush()
        asset_id = int(row.id)
        for tag in sorted({t.strip().lower()[:60] for t in (tags or []) if t and t.strip()})[:25]:
            session.add(AssetTag(asset_id=asset_id, tag=tag))
    noun = "picture" if kind == "image" else "clip"
    db.log_activity(config.db_path, "Media Library", f"{noun.title()} Added", f"#{asset_id} {title} ({provider}, {license_status} {cc_variant})")
    msg = f"Added the {noun} \"{title}\" ({width}×{height}{f', {duration:.0f}s' if duration else ''})."
    if duplicate_of:
        msg += f" It looks very like #{duplicate_of}; it's marked as a possible duplicate."
    if max(width, height) < LOW_RES_SIDE:
        msg += " It's small for a 1080p video, so it may look soft."
    return True, msg, asset_id


def update_media(
    config: AppConfig,
    asset_id: int,
    *,
    category: str | None = None,
    title: str | None = None,
    favourite: bool | None = None,
    tags: list[str] | None = None,
    not_duplicate: bool = False,
) -> dict[str, Any] | None:
    """Edit details. A new category moves the file into that category's folder."""
    if category is not None and category not in MEDIA_CATEGORIES:
        raise StudioError(f"Unknown category '{category}'.")
    with db.session_scope(config.db_path) as session:
        row = session.get(LibraryAsset, int(asset_id))
        if row is None or row.kind not in KINDS:
            return None
        if title is not None and title.strip():
            row.title = title.strip()[:200]
        if favourite is not None:
            row.favourite = 1 if favourite else 0
        if not_duplicate:
            row.duplicate_of = None
        if category is not None and category != row.category:
            old = Path(str(row.file_path))
            if old.exists():
                new = media_dir(config, row.kind, category) / old.name
                old.replace(new)
                row.file_path = str(new)
            row.category = category
        if tags is not None:
            for existing in session.scalars(select(AssetTag).where(AssetTag.asset_id == int(asset_id))).all():
                session.delete(existing)
            for tag in sorted({t.strip().lower()[:60] for t in tags if t and t.strip()})[:25]:
                session.add(AssetTag(asset_id=int(asset_id), tag=tag))
    return get_media(config.db_path, asset_id)


def remove_media(config: AppConfig, asset_id: int) -> bool:
    """Delete the asset, its file, thumbnail and licence proof. Rendered videos are not affected."""
    with db.session_scope(config.db_path) as session:
        row = session.get(LibraryAsset, int(asset_id))
        if row is None or row.kind not in KINDS:
            return False
        paths = [Path(str(p)) for p in (row.file_path, row.thumb_path, row.license_proof_path) if p]
        title, kind = row.title, row.kind
        session.delete(row)
        for other in session.scalars(select(LibraryAsset).where(LibraryAsset.duplicate_of == int(asset_id))).all():
            other.duplicate_of = None
    for path in paths:
        path.unlink(missing_ok=True)
    db.log_activity(config.db_path, "Media Library", "Asset Removed", f"#{asset_id} {kind} {title}")
    return True


def unused_media(db_path: Path, kind: str, category: str = "") -> list[dict[str, Any]]:
    """Assets no video has used, leaving out favourites."""
    return [
        a for a in list_media(db_path, kind)
        if a["usage_count"] == 0 and not a["favourite"] and (not category or a["category"] == category)
    ]


def delete_unused_media(config: AppConfig, kind: str, category: str = "") -> int:
    removed = 0
    for asset in unused_media(config.db_path, kind, category):
        removed += int(remove_media(config, asset["id"]))
    return removed


def record_media_usage(db_path: Path, asset_id: int, idea_id: int | None, scene_number: int | None = None) -> None:
    """Note that a library asset is used in a video scene (once per video and scene)."""
    with db.session_scope(db_path) as session:
        seen = session.scalars(
            select(AssetUsage).where(
                AssetUsage.asset_id == int(asset_id), AssetUsage.idea_id == idea_id, AssetUsage.scene_number == scene_number
            )
        ).first()
        if seen is not None:
            seen.used_at = datetime.now(timezone.utc)
            return
        session.add(AssetUsage(asset_id=int(asset_id), idea_id=idea_id, scene_number=scene_number, role="visual"))


def set_video_media_usage(db_path: Path, idea_id: int, pairs: list[tuple[int, int]]) -> None:
    """Make the visual usage of one video match its rendered scenes: (asset id, scene number) pairs.

    Scenes that now use another item stop counting for the old one, so "Not used yet" stays true.
    """
    wanted = {(int(a), int(s)) for a, s in pairs}
    now = datetime.now(timezone.utc)
    with db.session_scope(db_path) as session:
        rows = session.scalars(select(AssetUsage).where(AssetUsage.idea_id == int(idea_id), AssetUsage.role == "visual")).all()
        have = set()
        for row in rows:
            key = (int(row.asset_id), int(row.scene_number or 0))
            if key in wanted and key not in have:
                row.used_at = now
                have.add(key)
            else:
                session.delete(row)
        existing = set(session.scalars(select(LibraryAsset.id).where(LibraryAsset.id.in_([a for a, _ in wanted]))).all()) if wanted else set()
        for asset_id, scene in sorted(wanted - have):
            if asset_id in existing:
                session.add(AssetUsage(asset_id=asset_id, idea_id=int(idea_id), scene_number=scene, role="visual", used_at=now))


def media_usage(db_path: Path, asset_id: int) -> list[dict[str, Any]]:
    with db.session_scope(db_path) as session:
        rows = session.scalars(
            select(AssetUsage).where(AssetUsage.asset_id == int(asset_id)).order_by(AssetUsage.used_at.desc())
        ).all()
        return [{"idea_id": r.idea_id, "scene_number": r.scene_number, "used_at": _iso(r.used_at)} for r in rows]
