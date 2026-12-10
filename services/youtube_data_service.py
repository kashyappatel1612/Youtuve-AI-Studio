"""YouTube Data API v3 integration: channel info, read-only videos, resumable upload, thumbnails."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from config.settings import AppConfig
from core import database as db
from core.exceptions import ValidationError, WorkflowPolicyError, YouTubeAPIError
from core.logger import get_logger
from services.asset_service import verify_assets_for_production
from services.project_service import compute_file_sha256
from services.seo_service import validate_seo_quality
from services.youtube_client import execute_youtube_request

logger = get_logger("youtube_data")

YOUTUBE_DATA_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_UPLOAD_BASE = "https://www.googleapis.com/upload/youtube/v3"

YOUTUBE_CATEGORIES: dict[str, str] = {
    "28": "Science & Technology",
    "27": "Education",
    "22": "People & Blogs",
    "26": "Howto & Style",
    "25": "News & Politics",
    "24": "Entertainment",
}

VALID_PRIVACY_STATUSES: tuple[str, ...] = ("private", "unlisted", "public")


def default_category_for_studio(category: str) -> str:
    """Map studio category to an official YouTube categoryId."""
    mapping = {
        "AI": "28",
        "Technology": "28",
        "Interesting Facts": "27",
        "Business": "27",
        "Digital Skills": "27",
    }
    return mapping.get(category, "28")


def validate_publish_schedule_iso(publish_at_iso: str) -> str:
    """Validate an ISO-8601 UTC timestamp in the future for YouTube scheduled publishing."""
    cleaned = (publish_at_iso or "").strip()
    if not cleaned:
        return ""
    try:
        normalized = cleaned.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt <= datetime.now(timezone.utc):
            raise ValidationError("Scheduled publishAt timestamp must be in the future (UTC).")
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ValidationError(
            "Scheduled publish time must be ISO-8601 UTC (e.g., 2026-12-25T14:30:00Z)."
        ) from exc


def get_authenticated_channel_info(config: AppConfig) -> dict[str, Any]:
    """Retrieve read-only authenticated channel info via channels.list(mine=true)."""
    resp = execute_youtube_request(
        config=config,
        method="GET",
        url=f"{YOUTUBE_DATA_BASE}/channels",
        params={"part": "snippet,statistics,contentDetails", "mine": "true"},
    )
    items = resp.json().get("items") or []
    if not items:
        raise YouTubeAPIError("No YouTube channel found for the authenticated Google account.")

    ch = items[0]
    snippet = ch.get("snippet") or {}
    stats = ch.get("statistics") or {}
    related = (ch.get("contentDetails") or {}).get("relatedPlaylists") or {}
    hidden_subs = bool(stats.get("hiddenSubscriberCount", False))

    return {
        "channel_id": ch.get("id", ""),
        "title": snippet.get("title", ""),
        "custom_url": snippet.get("customUrl", ""),
        "published_at": snippet.get("publishedAt", ""),
        "uploads_playlist_id": related.get("uploads", ""),
        "subscriber_count": "Hidden" if hidden_subs else stats.get("subscriberCount", "0"),
        "video_count": stats.get("videoCount", "0"),
        "view_count": stats.get("viewCount", "0"),
    }


def list_existing_channel_videos(config: AppConfig, max_results: int = 15) -> list[dict[str, Any]]:
    """Retrieve read-only metadata for existing videos on the authenticated channel."""
    channel = get_authenticated_channel_info(config)
    uploads_id = channel.get("uploads_playlist_id", "")
    if not uploads_id:
        return []

    pl_resp = execute_youtube_request(
        config=config,
        method="GET",
        url=f"{YOUTUBE_DATA_BASE}/playlistItems",
        params={
            "part": "contentDetails",
            "playlistId": uploads_id,
            "maxResults": max(1, min(int(max_results), 50)),
        },
    )
    video_ids = [
        item.get("contentDetails", {}).get("videoId", "")
        for item in (pl_resp.json().get("items") or [])
        if item.get("contentDetails", {}).get("videoId")
    ]
    if not video_ids:
        return []

    v_resp = execute_youtube_request(
        config=config,
        method="GET",
        url=f"{YOUTUBE_DATA_BASE}/videos",
        params={
            "part": "snippet,status,statistics,contentDetails",
            "id": ",".join(video_ids),
        },
    )
    videos: list[dict[str, Any]] = []
    for v in v_resp.json().get("items") or []:
        snip = v.get("snippet") or {}
        status = v.get("status") or {}
        stats = v.get("statistics") or {}
        videos.append(
            {
                "video_id": v.get("id", ""),
                "title": snip.get("title", ""),
                "published_at": snip.get("publishedAt", ""),
                "privacy_status": status.get("privacyStatus", ""),
                "views": stats.get("viewCount", "0"),
                "likes": stats.get("likeCount", "0"),
                "comments": stats.get("commentCount", "0"),
                "url": f"https://www.youtube.com/watch?v={v.get('id', '')}",
            }
        )
    return videos


def upload_custom_thumbnail(config: AppConfig, video_id: str, thumbnail_path: Path) -> bool:
    """Upload a custom PNG/JPEG thumbnail to YouTube using thumbnails.set."""
    if not thumbnail_path.exists() or not thumbnail_path.is_file():
        raise ValidationError(f"Thumbnail file not found: {thumbnail_path}")

    size_bytes = thumbnail_path.stat().st_size
    if size_bytes == 0 or size_bytes > 2 * 1024 * 1024:
        raise ValidationError("YouTube thumbnails must be non-empty and <= 2 MB.")

    suffix = thumbnail_path.suffix.lower()
    mime = "image/png" if suffix == ".png" else "image/jpeg"

    execute_youtube_request(
        config=config,
        method="POST",
        url=f"{YOUTUBE_UPLOAD_BASE}/thumbnails/set",
        params={"videoId": video_id, "uploadType": "media"},
        data=thumbnail_path.read_bytes(),
        headers={"Content-Type": mime},
        timeout=60,
    )
    logger.info("Uploaded custom thumbnail via thumbnails.set", extra={"context": {"video_id": video_id}})
    return True


def _parse_tags_list(raw_tags: str) -> list[str]:
    tags = [t.strip() for t in (raw_tags or "").split(",") if t.strip()]
    # Keep total tag budget safely within YouTube's 500-char limit
    kept: list[str] = []
    total_len = 0
    for tag in tags:
        if total_len + len(tag) + 1 > 480:
            break
        kept.append(tag)
        total_len += len(tag) + 1
    return kept


def upload_approved_video(
    config: AppConfig,
    idea_id: int,
    privacy_status: str = "private",
    youtube_category_id: str = "28",
    scheduled_publish_at: str = "",
    upload_thumbnail: bool = True,
    allow_public_override: bool = False,
    allow_reupload: bool = False,
    chunk_size: int = 4 * 1024 * 1024,
    progress_callback: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Perform a resumable YouTube upload ONLY after verifying a specific Final Approval record."""
    approved, approval_info = db.has_final_approval(config.db_path, idea_id)
    if not approved:
        raise WorkflowPolicyError(
            f"Upload blocked: Video #{idea_id} does not have an Approved 'Final Approval' record in SQLite."
        )

    if not allow_reupload:
        existing_upload = db.has_completed_youtube_upload(config.db_path, idea_id)
        if existing_upload:
            raise WorkflowPolicyError(
                f"Upload blocked: Video #{idea_id} was already uploaded to YouTube "
                f"(video_id={existing_upload['youtube_video_id']}, status={existing_upload['status']})."
            )

    idea = db.get_video_idea(config.db_path, idea_id)
    if not idea:
        raise ValidationError(f"VideoIdea #{idea_id} not found.")

    if not idea.get("video_preview_approved"):
        raise WorkflowPolicyError("Upload blocked: Production preview has not been approved yet.")
    if not idea.get("metadata_preview_approved"):
        raise WorkflowPolicyError("Upload blocked: SEO metadata preview has not been confirmed yet.")

    redo_steps = list(idea.get("redo_steps") or [])
    if redo_steps:
        raise WorkflowPolicyError(
            "Upload blocked: An earlier step was edited and later steps need to be redone and re-approved: "
            + ", ".join(redo_steps)
        )

    latest_qa = db.get_latest_quality_report(config.db_path, idea_id)
    if latest_qa is not None and (
        latest_qa.get("blocking_issues") or latest_qa.get("eligibility_status") == "blocked"
    ):
        blockers = "; ".join(str(b) for b in (latest_qa.get("blocking_issues") or [])[:3])
        raise WorkflowPolicyError(
            "Upload blocked due to unresolved critical quality or copyright failures"
            + (f": {blockers}" if blockers else ".")
        )

    if idea.get("media_assets"):
        assets_ok, asset_errors = verify_assets_for_production(list(idea["media_assets"]))
        if not assets_ok:
            raise WorkflowPolicyError("Upload blocked (asset licensing): " + "; ".join(asset_errors))

    seo_report = validate_seo_quality(
        idea=idea,
        seo_title=(idea.get("seo_title") or idea.get("title") or ""),
        seo_description=(idea.get("seo_description") or ""),
        seo_tags=(idea.get("seo_tags") or ""),
        seo_hashtags=(idea.get("seo_hashtags") or ""),
        seo_chapters=(idea.get("seo_chapters") or ""),
    )
    if not seo_report.passed:
        raise WorkflowPolicyError("Upload blocked (SEO validation): " + "; ".join(seo_report.errors))

    video_path_str = idea.get("video_output_path") or ""
    video_path = Path(video_path_str) if video_path_str else None
    if not video_path or not video_path.exists() or video_path.stat().st_size == 0:
        raise ValidationError(
            "Final rendered video file is missing. Render the video to content/drafts/ first."
        )

    chosen_privacy = privacy_status if privacy_status in VALID_PRIVACY_STATUSES else "private"
    cleaned_publish_at = validate_publish_schedule_iso(scheduled_publish_at)
    if cleaned_publish_at:
        # YouTube Data API requires privacyStatus='private' when setting publishAt.
        chosen_privacy = "private"
    elif chosen_privacy == "public" and not allow_public_override:
        raise WorkflowPolicyError(
            "Public upload requires explicit confirmation. Test first with 'private' or 'unlisted'."
        )

    snapshot = (approval_info or {}).get("approved_snapshot") or {}
    if snapshot:
        snap_title = str(snapshot.get("seo_title") or "").strip()
        cur_title = (idea.get("seo_title") or idea.get("title") or "").strip()
        if snap_title and cur_title != snap_title:
            raise WorkflowPolicyError(
                "Upload blocked: Title changed after Publishing Approval. Re-approve in Approval Center."
            )
        snap_sha = str(snapshot.get("video_sha256") or "").strip()
        if snap_sha and compute_file_sha256(video_path) != snap_sha:
            raise WorkflowPolicyError(
                "Upload blocked: Video file changed after Publishing Approval. Re-approve in Approval Center."
            )
        snap_priv = str(snapshot.get("intended_privacy") or "private")
        if not cleaned_publish_at and snap_priv in {"private", "unlisted"} and chosen_privacy == "public":
            raise WorkflowPolicyError(
                "Upload blocked: Cannot escalate privacy to 'public' after Publishing Approval."
            )

    cat_id = youtube_category_id if youtube_category_id in YOUTUBE_CATEGORIES else "28"
    title = (idea.get("seo_title") or idea.get("title") or "").strip()[:100]
    description = (idea.get("seo_description") or "").strip()[:5000]
    tags = _parse_tags_list(idea.get("seo_tags") or "")

    status_block: dict[str, Any] = {
        "privacyStatus": chosen_privacy,
        "selfDeclaredMadeForKids": bool(idea.get("made_for_kids", False)),
    }
    if cleaned_publish_at:
        status_block["publishAt"] = cleaned_publish_at

    metadata_payload: dict[str, Any] = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": cat_id,
        },
        "status": status_block,
    }

    total_bytes = video_path.stat().st_size
    init_resp = execute_youtube_request(
        config=config,
        method="POST",
        url=f"{YOUTUBE_UPLOAD_BASE}/videos",
        params={"uploadType": "resumable", "part": "snippet,status"},
        json_body=metadata_payload,
        headers={
            "X-Upload-Content-Length": str(total_bytes),
            "X-Upload-Content-Type": "video/mp4",
        },
        timeout=30,
    )
    upload_uri = init_resp.headers.get("Location") or init_resp.headers.get("location")
    if not upload_uri:
        raise YouTubeAPIError("YouTube resumable upload initiation did not return a Location header.")

    uploaded_video_id = ""
    with video_path.open("rb") as handle:
        offset = 0
        while offset < total_bytes:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            end_byte = offset + len(chunk) - 1
            chunk_resp = execute_youtube_request(
                config=config,
                method="PUT",
                url=upload_uri,
                data=chunk,
                headers={
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end_byte}/{total_bytes}",
                    "Content-Type": "video/mp4",
                },
                timeout=120,
                allow_308=True,
            )
            offset += len(chunk)
            if progress_callback:
                progress_callback(min(1.0, offset / total_bytes))

            if chunk_resp.status_code in (200, 201):
                uploaded_video_id = str(chunk_resp.json().get("id") or "")
                break

    if not uploaded_video_id:
        raise YouTubeAPIError("Resumable upload completed without returning a YouTube video ID.")

    thumb_uploaded = False
    thumbnail_error = ""
    selected_thumb = idea.get("selected_thumbnail")
    if upload_thumbnail and selected_thumb and selected_thumb.get("image_path"):
        thumb_path = Path(selected_thumb["image_path"])
        if thumb_path.exists():
            try:
                thumb_uploaded = upload_custom_thumbnail(config, uploaded_video_id, thumb_path)
            except YouTubeAPIError as exc:
                # Video upload itself already succeeded; never drop or re-upload the video because of thumbnails.set 403/permission limits.
                thumbnail_error = str(exc)
                logger.warning(
                    "Video uploaded but custom thumbnail was rejected by YouTube",
                    extra={
                        "context": {
                            "idea_id": idea_id,
                            "video_id": uploaded_video_id,
                            "error": thumbnail_error[:240],
                        }
                    },
                )
                db.create_notification(
                    db_path=config.db_path,
                    idea_id=idea_id,
                    title="Custom Thumbnail Requires Channel Verification",
                    message=(
                        f"Video {uploaded_video_id} uploaded, but YouTube rejected thumbnails.set: "
                        f"{thumbnail_error} Enable Intermediate Features (phone verification) in YouTube Studio."
                    ),
                    level="warning",
                )

    status_label = "Scheduled" if cleaned_publish_at else f"Uploaded ({chosen_privacy})"
    db.record_publishing_attempt(
        db_path=config.db_path,
        idea_id=idea_id,
        youtube_video_id=uploaded_video_id,
        privacy_status=chosen_privacy,
        youtube_category_id=cat_id,
        scheduled_publish_at=cleaned_publish_at,
        thumbnail_uploaded=thumb_uploaded,
        status=status_label,
        published=(chosen_privacy == "public"),
    )
    db.update_video_idea_fields(
        config.db_path,
        idea_id,
        current_stage="YouTube Upload",
        stage_status=status_label,
    )
    logger.info(
        "Resumable upload succeeded",
        extra={
            "context": {
                "idea_id": idea_id,
                "video_id": uploaded_video_id,
                "privacy": chosen_privacy,
                "thumbnail_uploaded": thumb_uploaded,
                "approval_id": (approval_info or {}).get("id"),
            }
        },
    )
    return {
        "video_id": uploaded_video_id,
        "privacy_status": chosen_privacy,
        "scheduled_publish_at": cleaned_publish_at,
        "thumbnail_uploaded": thumb_uploaded,
        "thumbnail_error": thumbnail_error,
        "url": f"https://www.youtube.com/watch?v={uploaded_video_id}",
    }
