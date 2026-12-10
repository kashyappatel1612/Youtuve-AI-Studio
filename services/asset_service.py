"""Licensed/authorized visual & audio asset registration and verification."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from config.settings import AppConfig
from core import database as db
from core.exceptions import MediaValidationError, StudioError
from core.logger import get_logger
from core.validators import (
    ALL_AUTHORIZED_LICENSE_STATUSES,
    validate_non_empty_text,
    validate_optional_text,
)
from services.project_service import invalidate_downstream_approvals

logger = get_logger("asset_service")

MAX_ASSET_FILE_BYTES = 200 * 1024 * 1024  # 200 MB upload limit

ASSET_TYPE_LABELS: dict[str, str] = {
    "Image": "image",
    "Video": "video",
    "Music / Audio": "music",
}
USAGE_LOCATION_OPTIONS: tuple[str, ...] = (
    "Shared / Background Music",
    "Specific Scene",
)
ASSET_EXTENSIONS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "image": ("png", "jpg", "jpeg", "webp"),
    "video": ("mp4", "mov"),
    "music": ("mp3", "wav"),
}
SUPPORTED_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
SUPPORTED_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov"})
SUPPORTED_AUDIO_EXTENSIONS = frozenset({".mp3", ".wav"})


def normalize_asset_type(asset_type: str) -> str:
    """Normalize UI or internal asset type labels to 'image', 'video', or 'music'."""
    raw = (asset_type or "").strip()
    if raw in ASSET_TYPE_LABELS:
        return ASSET_TYPE_LABELS[raw]
    lowered = raw.lower()
    if lowered in {"music / audio", "audio"}:
        return "music"
    return lowered


def validate_asset_submission(
    asset_type: str,
    license_status: str,
    license_source: str = "",
    usage_location: str | None = None,
    scene_number: int | None = None,
    filename: str | None = None,
    file_size_bytes: int | None = None,
) -> tuple[str, str, int | None, str]:
    """Validate asset fields consistently across UI and backend registration."""
    clean_type = normalize_asset_type(asset_type)
    if clean_type not in {"image", "video", "music"}:
        raise MediaValidationError("Asset Type must be Image, Video, or Music / Audio.")

    clean_license = (license_status or "").strip()
    if clean_license not in ALL_AUTHORIZED_LICENSE_STATUSES:
        raise MediaValidationError(
            f"Unauthorized license status '{license_status}'. "
            "Select a valid copyright / license status."
        )

    clean_source = validate_optional_text(license_source, "License / Attribution Source", max_length=250)
    if clean_license != "Original Creation":
        clean_source = validate_non_empty_text(
            license_source,
            f"License / Attribution Source (required for {clean_license})",
            max_length=250,
        )

    if usage_location is not None:
        if usage_location not in USAGE_LOCATION_OPTIONS:
            raise MediaValidationError(
                f"Usage Location must be one of: {', '.join(USAGE_LOCATION_OPTIONS)}."
            )
        if usage_location == "Shared / Background Music":
            resolved_scene = None
        else:
            if scene_number is None or int(scene_number) < 1:
                raise MediaValidationError("Scene Number must be 1 or greater for Specific Scene assets.")
            resolved_scene = int(scene_number)
    else:
        resolved_scene = int(scene_number) if (scene_number is not None and int(scene_number) > 0) else None

    if filename is not None:
        suffix = Path(filename).suffix.lower()
        allowed_map = {
            "image": (SUPPORTED_IMAGE_EXTENSIONS, "PNG, JPG, WEBP"),
            "video": (SUPPORTED_VIDEO_EXTENSIONS, "MP4, MOV"),
            "music": (SUPPORTED_AUDIO_EXTENSIONS, "MP3, WAV"),
        }
        allowed_exts, allowed_label = allowed_map[clean_type]
        if suffix not in allowed_exts:
            type_label = {v: k for k, v in ASSET_TYPE_LABELS.items()}[clean_type]
            raise MediaValidationError(
                f"Unsupported file extension '{suffix or '(none)'}' for {type_label}. Allowed: {allowed_label}."
            )

    if file_size_bytes is not None:
        if file_size_bytes <= 0:
            raise MediaValidationError("Uploaded media file cannot be empty.")
        if file_size_bytes > MAX_ASSET_FILE_BYTES:
            raise MediaValidationError("Uploaded media file exceeds the 200 MB upload limit.")

    return clean_type, clean_source, resolved_scene, clean_license


def inspect_asset_file(file_path: Path, asset_type: str) -> tuple[int | None, int | None]:
    """Inspect local media file existence, size, extension, and image dimensions via Pillow."""
    if not file_path.exists() or not file_path.is_file():
        raise MediaValidationError(f"Asset file does not exist: {file_path}")

    size_bytes = file_path.stat().st_size
    if size_bytes <= 0:
        raise MediaValidationError(f"Asset file is empty: {file_path.name}")
    if size_bytes > MAX_ASSET_FILE_BYTES:
        raise MediaValidationError(f"Asset file '{file_path.name}' exceeds the 200 MB upload limit.")

    clean_type = normalize_asset_type(asset_type)
    suffix = file_path.suffix.lower()
    if clean_type == "image":
        if suffix not in SUPPORTED_IMAGE_EXTENSIONS:
            raise MediaValidationError(
                f"Unsupported image extension '{suffix}'. Allowed: PNG, JPG, WEBP."
            )
        try:
            with Image.open(file_path) as img:
                return int(img.width), int(img.height)
        except UnidentifiedImageError as exc:
            raise MediaValidationError(f"Invalid image file: {file_path.name}") from exc

    if clean_type == "video" and suffix not in SUPPORTED_VIDEO_EXTENSIONS:
        raise MediaValidationError(f"Unsupported video extension '{suffix}'. Allowed: MP4, MOV.")

    if clean_type == "music" and suffix not in SUPPORTED_AUDIO_EXTENSIONS:
        raise MediaValidationError(f"Unsupported audio extension '{suffix}'. Allowed: MP3, WAV.")

    return None, None


def register_authorized_asset(
    config: AppConfig,
    idea_id: int,
    asset_type: str,
    file_path: Path,
    license_status: str,
    license_source: str = "",
    rights_notes: str = "",
    scene_number: int | None = None,
    usage_location: str | None = None,
) -> tuple[bool, str, int | None]:
    """Validate licensing and register an original/licensed/authorized media asset."""
    try:
        clean_type, clean_source, resolved_scene, clean_license = validate_asset_submission(
            asset_type=asset_type,
            license_status=license_status,
            license_source=license_source,
            usage_location=usage_location,
            scene_number=scene_number,
        )

        width, height = inspect_asset_file(file_path, clean_type)
        sha256_hex = hashlib.sha256(file_path.read_bytes()).hexdigest()
        asset_id = db.add_media_asset(
            db_path=config.db_path,
            idea_id=idea_id,
            asset_type=clean_type,
            file_path=str(file_path),
            scene_number=resolved_scene,
            license_status=clean_license,
            license_source=clean_source,
            rights_notes=validate_optional_text(rights_notes, "Rights notes", max_length=1000),
            width=width,
            height=height,
            sha256=sha256_hex,
        )
        invalidate_downstream_approvals(
            config.db_path,
            idea_id,
            "Video Rendering",
            f"Media asset '{file_path.name}' registered",
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=idea_id,
            stage="Video Production",
            action="Authorized Asset Registered",
            details=f"{clean_type}: {file_path.name} ({clean_license})",
        )
        return True, f"Registered authorized {clean_type} asset '{file_path.name}'.", asset_id
    except StudioError as exc:
        logger.warning("Asset registration rejected", extra={"context": {"error": str(exc)}})
        return False, str(exc), None


def save_uploaded_authorized_asset(
    config: AppConfig,
    idea_id: int,
    filename: str,
    raw_bytes: bytes,
    asset_type: str,
    license_status: str,
    license_source: str = "",
    rights_notes: str = "",
    scene_number: int | None = None,
    usage_location: str | None = None,
) -> tuple[bool, str, int | None]:
    """Validate, save an uploaded authorized asset into content/assets/, and register it in SQLite."""
    try:
        safe_name = Path(filename).name
        clean_type, clean_source, resolved_scene, clean_license = validate_asset_submission(
            asset_type=asset_type,
            license_status=license_status,
            license_source=license_source,
            usage_location=usage_location,
            scene_number=scene_number,
            filename=safe_name,
            file_size_bytes=len(raw_bytes),
        )
    except StudioError as exc:
        logger.warning("Asset upload validation rejected", extra={"context": {"error": str(exc)}})
        return False, str(exc), None

    target_dir = config.assets_dir / f"idea_{idea_id}"
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / safe_name
    target_path.write_bytes(raw_bytes)

    ok, msg, asset_id = register_authorized_asset(
        config=config,
        idea_id=idea_id,
        asset_type=clean_type,
        file_path=target_path,
        license_status=clean_license,
        license_source=clean_source,
        rights_notes=rights_notes,
        scene_number=resolved_scene,
        usage_location=usage_location,
    )
    if not ok and target_path.exists():
        target_path.unlink(missing_ok=True)
    return ok, msg, asset_id


def verify_assets_for_production(assets: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    """Verify all assets used in production exist and have authorized licenses."""
    errors: list[str] = []
    visual_assets = [a for a in assets if a.get("asset_type") in {"image", "video"}]
    if not visual_assets:
        errors.append("At least one original, licensed, or authorized visual asset (image/video) is required.")

    for asset in assets:
        status = asset.get("license_status", "")
        path_str = asset.get("file_path", "")
        if status not in ALL_AUTHORIZED_LICENSE_STATUSES:
            errors.append(f"Asset '{path_str}' has unverified license status '{status}'.")
        if not path_str or not Path(path_str).exists():
            errors.append(f"Asset file missing on disk: '{path_str}'.")

    return len(errors) == 0, errors
