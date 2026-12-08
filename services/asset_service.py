"""Licensed/authorized visual & audio asset registration and verification."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from config.settings import AppConfig
from core import database as db
from core.exceptions import MediaValidationError, StudioError
from core.logger import get_logger
from core.validators import AUTHORIZED_LICENSE_STATUSES, validate_non_empty_text, validate_optional_text

logger = get_logger("asset_service")

SUPPORTED_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
SUPPORTED_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm"})
SUPPORTED_AUDIO_EXTENSIONS = frozenset({".mp3", ".wav", ".aac", ".m4a", ".ogg"})


def inspect_asset_file(file_path: Path, asset_type: str) -> tuple[int | None, int | None]:
    """Inspect local media file existence and image dimensions via Pillow."""
    if not file_path.exists() or not file_path.is_file():
        raise MediaValidationError(f"Asset file does not exist: {file_path}")

    suffix = file_path.suffix.lower()
    if asset_type == "image":
        if suffix not in SUPPORTED_IMAGE_EXTENSIONS:
            raise MediaValidationError(f"Unsupported image extension '{suffix}'.")
        try:
            with Image.open(file_path) as img:
                return int(img.width), int(img.height)
        except UnidentifiedImageError as exc:
            raise MediaValidationError(f"Invalid image file: {file_path}") from exc

    if asset_type == "video" and suffix not in SUPPORTED_VIDEO_EXTENSIONS:
        raise MediaValidationError(f"Unsupported video extension '{suffix}'.")

    if asset_type == "music" and suffix not in SUPPORTED_AUDIO_EXTENSIONS:
        raise MediaValidationError(f"Unsupported audio/music extension '{suffix}'.")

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
) -> tuple[bool, str, int | None]:
    """Validate licensing and register an original/licensed/authorized media asset."""
    try:
        clean_type = asset_type.strip().lower()
        if clean_type not in {"image", "video", "music"}:
            raise MediaValidationError("asset_type must be 'image', 'video', or 'music'.")

        if license_status not in AUTHORIZED_LICENSE_STATUSES:
            raise MediaValidationError(
                f"Unauthorized license status '{license_status}'. "
                f"Must be one of: {', '.join(AUTHORIZED_LICENSE_STATUSES)}."
            )

        if license_status != "Original Creation":
            validate_non_empty_text(
                license_source,
                "License / Attribution Source (required for non-original assets)",
                max_length=250,
            )

        width, height = inspect_asset_file(file_path, clean_type)
        asset_id = db.add_media_asset(
            db_path=config.db_path,
            idea_id=idea_id,
            asset_type=clean_type,
            file_path=str(file_path),
            scene_number=scene_number,
            license_status=license_status,
            license_source=validate_optional_text(license_source, "License source", max_length=250),
            rights_notes=validate_optional_text(rights_notes, "Rights notes", max_length=1000),
            width=width,
            height=height,
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=idea_id,
            stage="Video Production",
            action="Authorized Asset Registered",
            details=f"{clean_type}: {file_path.name} ({license_status})",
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
) -> tuple[bool, str, int | None]:
    """Save an uploaded authorized asset into content/assets/ and register it in SQLite."""
    safe_name = Path(filename).name
    target_dir = config.assets_dir / f"idea_{idea_id}"
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / safe_name
    target_path.write_bytes(raw_bytes)

    ok, msg, asset_id = register_authorized_asset(
        config=config,
        idea_id=idea_id,
        asset_type=asset_type,
        file_path=target_path,
        license_status=license_status,
        license_source=license_source,
        rights_notes=rights_notes,
        scene_number=scene_number,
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
        if status not in AUTHORIZED_LICENSE_STATUSES:
            errors.append(f"Asset '{path_str}' has unverified license status '{status}'.")
        if not path_str or not Path(path_str).exists():
            errors.append(f"Asset file missing on disk: '{path_str}'.")

    return len(errors) == 0, errors
