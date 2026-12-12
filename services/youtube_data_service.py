"""YouTube Data API v3 integration: channel info, read-only videos, resumable upload, thumbnails."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from config.settings import AppConfig
from core import database as db
from core.exceptions import (
    ValidationError,
    WorkflowPolicyError,
    YouTubeAPIError,
    YouTubeAuthError,
    YouTubeQuotaError,
)
from core.logger import get_logger
from services.asset_service import verify_assets_for_production
from services.project_service import compute_file_sha256
from services.seo_service import build_final_description, validate_seo_quality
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

# Resumable upload sessions are remembered per project so a crashed or re-run upload continues the
# same YouTube session (same video) instead of creating a duplicate upload.
_UPLOAD_SESSION_PREF = "youtube_upload_session_{idea_id}"
_UPLOAD_SESSION_MAX_AGE_SECONDS = 6 * 24 * 3600  # YouTube keeps resumable sessions for about a week
_MAX_CHUNK_RECOVERIES = 5

_AI_ASSET_MARKERS = ("ai-generated", "gemini", "imagen", "ai image", "ai_image")


def video_contains_synthetic_media(config: AppConfig, idea: dict[str, Any]) -> bool:
    """Decide the YouTube `containsSyntheticMedia` (altered/synthetic content) disclosure.

    DECLARE_SYNTHETIC_MEDIA=always|never forces the answer; `auto` (default) declares it whenever
    any visual for this video was AI-generated.
    """
    mode = getattr(config, "declare_synthetic_media", "auto")
    if mode == "always":
        return True
    if mode == "never":
        return False
    for asset in idea.get("media_assets") or []:
        haystack = " ".join(
            str(asset.get(k) or "")
            for k in ("attribution_text", "rights_notes", "license_source", "provider", "file_path")
        ).lower()
        if any(marker in haystack for marker in _AI_ASSET_MARKERS):
            return True
    return False


def _load_upload_session(config: AppConfig, idea_id: int, total_bytes: int, mtime: float) -> str:
    raw = db.get_preference(config.db_path, _UPLOAD_SESSION_PREF.format(idea_id=idea_id), "")
    if not raw:
        return ""
    try:
        data = json.loads(raw)
    except ValueError:
        return ""
    if (
        int(data.get("total_bytes") or -1) != total_bytes
        or abs(float(data.get("mtime") or 0) - mtime) > 1
        or time.time() - float(data.get("started_at") or 0) > _UPLOAD_SESSION_MAX_AGE_SECONDS
    ):
        return ""
    return str(data.get("upload_uri") or "")


def _save_upload_session(config: AppConfig, idea_id: int, upload_uri: str, total_bytes: int, mtime: float) -> None:
    payload = {"upload_uri": upload_uri, "total_bytes": total_bytes, "mtime": mtime, "started_at": time.time()}
    db.set_preference(config.db_path, _UPLOAD_SESSION_PREF.format(idea_id=idea_id), json.dumps(payload))


def _clear_upload_session(config: AppConfig, idea_id: int) -> None:
    db.set_preference(config.db_path, _UPLOAD_SESSION_PREF.format(idea_id=idea_id), "")


def _query_upload_status(config: AppConfig, upload_uri: str, total_bytes: int) -> tuple[int, str] | None:
    """Ask YouTube how much of a resumable upload it already has.

    Returns (next_offset, video_id). video_id is set when the upload is already complete.
    Returns None when the session no longer exists (expired or invalid).
    """
    try:
        resp = execute_youtube_request(
            config=config,
            method="PUT",
            url=upload_uri,
            data=b"",
            headers={"Content-Length": "0", "Content-Range": f"bytes */{total_bytes}"},
            timeout=30,
            max_retries=2,
            allow_308=True,
        )
    except (YouTubeAuthError, YouTubeQuotaError):
        raise
    except YouTubeAPIError as exc:
        if " 404 " in str(exc) or " 410 " in str(exc) or "error 404" in str(exc) or "error 410" in str(exc):
            return None
        raise
    if resp.status_code in (200, 201):
        return total_bytes, str(resp.json().get("id") or "")
    range_header = resp.headers.get("Range") or resp.headers.get("range") or ""
    if isinstance(range_header, str) and range_header.startswith("bytes=") and "-" in range_header:
        try:
            return int(range_header.split("-")[-1]) + 1, ""
        except ValueError:
            return 0, ""
    return 0, ""


def audio_language_for_idea(idea: dict[str, Any]) -> str:
    """BCP-47 language of the spoken audio, so YouTube search, captions and recommendations match it.

    Hinglish narration is tagged Hindi ("hi"): that is what Indian viewers search and what YouTube's
    Hindi auto-captions handle best. Returns "" when unknown (e.g. an imported MP3).
    """
    from core.languages import language_for_idea

    voice_lang = str(idea.get("voiceover_language") or "").strip()
    if idea.get("content_language") or idea.get("script_language"):
        lang = language_for_idea(idea).audio_language
        # Keep the voice's region when it matches (en-US / en-IN is more precise than "en").
        if voice_lang.lower().startswith(lang + "-"):
            return voice_lang
        return lang
    if voice_lang.lower().startswith("hi"):
        return "hi"
    if voice_lang and voice_lang.lower() not in {"auto", "unknown"}:
        return voice_lang
    return ""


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


def upload_caption_track(
    config: AppConfig, video_id: str, srt_path: Path, language: str, name: str = ""
) -> str:
    """Upload an SRT file as a caption track (captions.insert). Needs the caption/comment permission.

    Returns the caption track id. Burned-in captions can't show Hindi letters on this PC, so this is
    how Hindi videos get readable subtitles.
    """
    from services.youtube_auth import FORCE_SSL_SCOPE, has_scope

    if not has_scope(config, FORCE_SSL_SCOPE):
        raise WorkflowPolicyError(
            "Caption upload needs the extra YouTube permission: Settings > YouTube > Allow captions & comments."
        )
    if not srt_path.is_file() or srt_path.stat().st_size == 0:
        raise ValidationError(f"Subtitle file not found: {srt_path}")
    boundary = "studio_caption_boundary_7f3a"
    meta = json.dumps(
        {"snippet": {"videoId": video_id, "language": language or "en", "name": name[:150], "isDraft": False}}
    )
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
        f"--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + srt_path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
    resp = execute_youtube_request(
        config=config,
        method="POST",
        url=f"{YOUTUBE_UPLOAD_BASE}/captions",
        params={"uploadType": "multipart", "part": "snippet"},
        data=body,
        headers={"Content-Type": f"multipart/related; boundary={boundary}"},
        timeout=60,
    )
    caption_id = str(resp.json().get("id") or "")
    logger.info("Uploaded caption track", extra={"context": {"video_id": video_id, "language": language}})
    return caption_id


def post_comment_on_own_video(config: AppConfig, video_id: str, text: str) -> str:
    """Post a top-level comment on your own video (commentThreads.insert). Returns the comment id.

    YouTube's API can't pin comments; pin it in YouTube Studio (Comments > ... > Pin).
    """
    from services.youtube_auth import FORCE_SSL_SCOPE, has_scope

    clean = (text or "").strip()
    if not clean:
        raise ValidationError("Comment text is empty.")
    if len(clean) > 10_000:
        raise ValidationError("Comment is too long for YouTube (10,000 characters).")
    if not has_scope(config, FORCE_SSL_SCOPE):
        raise WorkflowPolicyError(
            "Posting comments needs the extra YouTube permission: Settings > YouTube > Allow captions & comments."
        )
    resp = execute_youtube_request(
        config=config,
        method="POST",
        url=f"{YOUTUBE_DATA_BASE}/commentThreads",
        params={"part": "snippet"},
        json_body={"snippet": {"videoId": video_id, "topLevelComment": {"snippet": {"textOriginal": clean}}}},
        timeout=30,
    )
    return str(resp.json().get("id") or "")


def find_same_title_on_channel(config: AppConfig, title: str) -> dict[str, Any] | None:
    """A recent upload on the channel with exactly this title (guards against duplicate uploads)."""
    want = " ".join((title or "").lower().split())
    if not want:
        return None
    for video in list_existing_channel_videos(config, max_results=25):
        if " ".join(str(video.get("title") or "").lower().split()) == want:
            return video
    return None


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
    upload_captions: bool = True,
) -> dict[str, Any]:
    """Perform a resumable YouTube upload ONLY after verifying a specific Final Approval record.

    Failures from YouTube are written to the upload history; the video id is saved the moment YouTube
    confirms it, so a crash afterwards can never cause a second upload of the same video.
    """
    try:
        return _upload_approved_video(
            config, idea_id, privacy_status, youtube_category_id, scheduled_publish_at, upload_thumbnail,
            allow_public_override, allow_reupload, chunk_size, progress_callback, upload_captions,
        )
    except (YouTubeAPIError, YouTubeAuthError) as exc:
        # YouTubeQuotaError is a YouTubeAPIError subclass. Policy/validation errors are not uploads, so not logged here.
        if not db.has_completed_youtube_upload(config.db_path, idea_id) or allow_reupload:
            db.record_publishing_attempt(
                db_path=config.db_path,
                idea_id=idea_id,
                privacy_status=privacy_status,
                youtube_category_id=youtube_category_id,
                scheduled_publish_at=scheduled_publish_at or "",
                status="Waiting for quota" if isinstance(exc, YouTubeQuotaError) else "Failed",
                error_message=str(exc)[:2000],
            )
        raise


def _upload_approved_video(
    config: AppConfig,
    idea_id: int,
    privacy_status: str,
    youtube_category_id: str,
    scheduled_publish_at: str,
    upload_thumbnail: bool,
    allow_public_override: bool,
    allow_reupload: bool,
    chunk_size: int,
    progress_callback: Callable[[float], None] | None,
    upload_captions: bool,
) -> dict[str, Any]:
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
    # Hashtags are only seen by YouTube inside the title/description, so merge the saved ones in.
    base_description = str(idea.get("seo_description") or "")
    # Credit the background music when its licence asks for it (e.g. CC BY).
    from services.music_library_service import music_credit_line, track_for_path

    credit = music_credit_line(track_for_path(config.db_path, str(idea.get("video_music_path") or "")))
    if credit and credit not in base_description:
        base_description = f"{base_description.rstrip()}\n\n{credit}".strip()
    description = build_final_description(base_description, idea.get("seo_hashtags") or "")
    tags = _parse_tags_list(idea.get("seo_tags") or "")
    audio_language = audio_language_for_idea(idea)

    status_block: dict[str, Any] = {
        "privacyStatus": chosen_privacy,
        "selfDeclaredMadeForKids": bool(idea.get("made_for_kids", False)),
        "containsSyntheticMedia": video_contains_synthetic_media(config, idea),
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
    if audio_language:
        metadata_payload["snippet"]["defaultLanguage"] = audio_language
        metadata_payload["snippet"]["defaultAudioLanguage"] = audio_language

    total_bytes = video_path.stat().st_size
    file_mtime = video_path.stat().st_mtime
    uploaded_video_id = ""
    offset = 0

    # Continue an unfinished upload session for this exact file instead of starting a second video.
    upload_uri = _load_upload_session(config, idea_id, total_bytes, file_mtime)
    if upload_uri:
        status = _query_upload_status(config, upload_uri, total_bytes)
        if status is None:
            upload_uri = ""
        else:
            offset, uploaded_video_id = status
            logger.info(
                "Resuming previous YouTube upload session",
                extra={"context": {"idea_id": idea_id, "offset": offset, "total_bytes": total_bytes}},
            )

    if not upload_uri and not allow_reupload:
        same = find_same_title_on_channel(config, title)
        if same:
            raise WorkflowPolicyError(
                f"Upload blocked: your channel already has a video titled \"{title}\" ({same.get('url')}). "
                "If that is this video, nothing more to do; otherwise change the title or allow a re-upload."
            )

    if not upload_uri:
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
        _save_upload_session(config, idea_id, upload_uri, total_bytes, file_mtime)
        offset = 0

    recoveries = 0
    with video_path.open("rb") as handle:
        while not uploaded_video_id and offset < total_bytes:
            handle.seek(offset)
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            end_byte = offset + len(chunk) - 1
            try:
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
                    max_retries=0,
                    allow_308=True,
                )
            except (YouTubeAuthError, YouTubeQuotaError):
                raise
            except YouTubeAPIError as exc:
                # The chunk may have partly arrived: ask YouTube where to continue from.
                recoveries += 1
                if recoveries > _MAX_CHUNK_RECOVERIES:
                    raise YouTubeAPIError(
                        f"Upload interrupted too many times at byte {offset}/{total_bytes}. "
                        f"Run the upload again to resume from where it stopped. Last error: {exc}"
                    ) from exc
                time.sleep(min(30, 2**recoveries))
                status = _query_upload_status(config, upload_uri, total_bytes)
                if status is None:
                    _clear_upload_session(config, idea_id)
                    raise YouTubeAPIError(
                        "YouTube upload session expired mid-upload. Run the upload again to start a new session."
                    ) from exc
                offset, uploaded_video_id = status
                logger.warning(
                    "Recovered interrupted upload chunk",
                    extra={"context": {"idea_id": idea_id, "resume_offset": offset, "attempt": recoveries}},
                )
                continue

            if chunk_resp.status_code in (200, 201):
                uploaded_video_id = str(chunk_resp.json().get("id") or "")
                offset = total_bytes
                break
            # 308: continue from what the server confirms it has, falling back to our own count.
            resp_headers = getattr(chunk_resp, "headers", None)
            range_header = resp_headers.get("Range") if resp_headers is not None else None
            if isinstance(range_header, str) and range_header.startswith("bytes=") and "-" in range_header:
                try:
                    offset = int(range_header.split("-")[-1]) + 1
                except ValueError:
                    offset += len(chunk)
            else:
                offset += len(chunk)
            if progress_callback:
                progress_callback(min(1.0, offset / total_bytes))

    if uploaded_video_id:
        _clear_upload_session(config, idea_id)
        if progress_callback:
            progress_callback(1.0)

    if not uploaded_video_id:
        raise YouTubeAPIError("Resumable upload completed without returning a YouTube video ID.")

    status_label = "Scheduled" if cleaned_publish_at else f"Uploaded ({chosen_privacy})"
    # Save the video id first: if anything below fails, the video is still known and never re-uploaded.
    record_id = db.record_publishing_attempt(
        db_path=config.db_path,
        idea_id=idea_id,
        youtube_video_id=uploaded_video_id,
        privacy_status=chosen_privacy,
        youtube_category_id=cat_id,
        scheduled_publish_at=cleaned_publish_at,
        thumbnail_uploaded=False,
        status=status_label,
        published=(chosen_privacy == "public"),
    )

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

    caption_note = ""
    srt_str = str(idea.get("voiceover_subtitle_path") or "").strip()
    if upload_captions and srt_str and Path(srt_str).is_file():
        from services.youtube_auth import FORCE_SSL_SCOPE, has_scope

        if has_scope(config, FORCE_SSL_SCOPE):
            try:
                upload_caption_track(
                    config, uploaded_video_id, Path(srt_str), audio_language or "en",
                    name=f"{(audio_language or 'en').upper()} (studio)",
                )
                caption_note = "Captions uploaded."
            except (YouTubeAPIError, ValidationError, WorkflowPolicyError) as exc:
                caption_note = f"Video uploaded, but captions were not: {exc}"
                logger.warning("Caption upload failed", extra={"context": {"video_id": uploaded_video_id, "error": str(exc)[:240]}})
        else:
            caption_note = "Captions not uploaded: allow captions & comments in Settings > YouTube to add them automatically."

    notes = "; ".join(n for n in (thumbnail_error and f"Thumbnail: {thumbnail_error}", caption_note) if n)
    db.update_publishing_record(config.db_path, record_id, thumbnail_uploaded=thumb_uploaded, error_message=notes[:2000])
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
        "captions": caption_note,
        "url": f"https://www.youtube.com/watch?v={uploaded_video_id}",
    }
