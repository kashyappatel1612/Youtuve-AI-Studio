"""Authorized YouTube Analytics API v2 report service."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.exceptions import ValidationError, YouTubeAPIError
from core.logger import get_logger
from services.youtube_client import execute_youtube_request

logger = get_logger("youtube_analytics")

YOUTUBE_ANALYTICS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"


def _validate_date_range(start_date: str, end_date: str) -> tuple[str, str]:
    try:
        s = date.fromisoformat(start_date.strip())
        e = date.fromisoformat(end_date.strip())
    except ValueError as exc:
        raise ValidationError("Analytics start/end dates must use YYYY-MM-DD format.") from exc
    if s > e:
        raise ValidationError("Analytics start_date cannot be after end_date.")
    return s.isoformat(), e.isoformat()


def fetch_channel_analytics_report(
    config: AppConfig,
    start_date: str | None = None,
    end_date: str | None = None,
    save_to_db: bool = True,
) -> list[dict[str, Any]]:
    """Fetch authorized daily channel analytics from YouTube Analytics API v2."""
    today = date.today()
    s_str = start_date or (today - timedelta(days=28)).isoformat()
    e_str = end_date or today.isoformat()
    s_clean, e_clean = _validate_date_range(s_str, e_str)

    resp = execute_youtube_request(
        config=config,
        method="GET",
        url=YOUTUBE_ANALYTICS_URL,
        params={
            "ids": "channel==MINE",
            "startDate": s_clean,
            "endDate": e_clean,
            "metrics": "views,estimatedMinutesWatched,averageViewDuration,subscribersGained,subscribersLost,likes,comments",
            "dimensions": "day",
            "sort": "day",
        },
        timeout=30,
    )
    payload = resp.json()
    headers = [col.get("name", "") for col in (payload.get("columnHeaders") or [])]
    raw_rows = payload.get("rows") or []

    parsed: list[dict[str, Any]] = []
    for raw in raw_rows:
        row_map = dict(zip(headers, raw))
        parsed.append(
            {
                "metric_date": str(row_map.get("day", "")),
                "youtube_video_id": "",
                "views": int(row_map.get("views", 0)),
                "watch_time_minutes": float(row_map.get("estimatedMinutesWatched", 0.0)),
                "avg_view_duration_seconds": float(row_map.get("averageViewDuration", 0.0)),
                "subscribers_gained": int(row_map.get("subscribersGained", 0)),
                "subscribers_lost": int(row_map.get("subscribersLost", 0)),
                "likes": int(row_map.get("likes", 0)),
                "comments": int(row_map.get("comments", 0)),
                "status_note": f"Channel Report ({s_clean} to {e_clean})",
            }
        )

    if save_to_db and parsed:
        db.save_analytics_reports(config.db_path, parsed)
    logger.info("Fetched YouTube channel analytics report", extra={"context": {"rows": len(parsed)}})
    return parsed


def fetch_video_analytics_report(
    config: AppConfig,
    start_date: str | None = None,
    end_date: str | None = None,
    video_id: str | None = None,
    max_results: int = 20,
    save_to_db: bool = True,
) -> list[dict[str, Any]]:
    """Fetch authorized per-video analytics from YouTube Analytics API v2."""
    today = date.today()
    s_str = start_date or (today - timedelta(days=28)).isoformat()
    e_str = end_date or today.isoformat()
    s_clean, e_clean = _validate_date_range(s_str, e_str)

    params: dict[str, Any] = {
        "ids": "channel==MINE",
        "startDate": s_clean,
        "endDate": e_clean,
        "metrics": "views,estimatedMinutesWatched,averageViewDuration,subscribersGained,likes,comments",
        "dimensions": "video",
        "sort": "-views",
        "maxResults": max(1, min(int(max_results), 50)),
    }
    if video_id and video_id.strip():
        params["filters"] = f"video=={video_id.strip()}"

    resp = execute_youtube_request(
        config=config,
        method="GET",
        url=YOUTUBE_ANALYTICS_URL,
        params=params,
        timeout=30,
    )
    payload = resp.json()
    headers = [col.get("name", "") for col in (payload.get("columnHeaders") or [])]
    raw_rows = payload.get("rows") or []

    parsed: list[dict[str, Any]] = []
    for raw in raw_rows:
        row_map = dict(zip(headers, raw))
        parsed.append(
            {
                "metric_date": e_clean,
                "youtube_video_id": str(row_map.get("video", "")),
                "views": int(row_map.get("views", 0)),
                "watch_time_minutes": float(row_map.get("estimatedMinutesWatched", 0.0)),
                "avg_view_duration_seconds": float(row_map.get("averageViewDuration", 0.0)),
                "subscribers_gained": int(row_map.get("subscribersGained", 0)),
                "likes": int(row_map.get("likes", 0)),
                "comments": int(row_map.get("comments", 0)),
                "status_note": f"Video Report ({s_clean} to {e_clean})",
            }
        )

    if save_to_db and parsed:
        db.save_analytics_reports(config.db_path, parsed)
    logger.info("Fetched YouTube video analytics report", extra={"context": {"rows": len(parsed)}})
    return parsed


def fetch_shorts_video_metrics(
    config: AppConfig,
    video_id: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    snapshot_window: str = "daily",
    idea_id: int | None = None,
    save_to_db: bool = True,
) -> dict[str, Any]:
    """Fetch Shorts-aware YouTube Analytics API v2 metrics without inventing delayed/unavailable data."""
    vid_clean = (video_id or "").strip()
    if not vid_clean:
        raise ValidationError("video_id is required to fetch Shorts video analytics.")

    today = date.today()
    s_str = start_date or (today - timedelta(days=14)).isoformat()
    e_str = end_date or today.isoformat()
    s_clean, e_clean = _validate_date_range(s_str, e_str)

    metric_sets = (
        "views,engagedViews,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained,likes,comments,shares",
        "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained,likes,comments",
    )

    payload: dict[str, Any] = {}
    last_err: YouTubeAPIError | None = None
    for idx, metrics_str in enumerate(metric_sets):
        try:
            resp = execute_youtube_request(
                config=config,
                method="GET",
                url=YOUTUBE_ANALYTICS_URL,
                params={
                    "ids": "channel==MINE",
                    "startDate": s_clean,
                    "endDate": e_clean,
                    "metrics": metrics_str,
                    "dimensions": "video",
                    "filters": f"video=={vid_clean}",
                    "maxResults": 1,
                },
                timeout=30,
            )
            payload = resp.json()
            last_err = None
            break
        except YouTubeAPIError as exc:
            last_err = exc
            if idx == 0:
                logger.info(
                    "Extended Shorts metrics query unsupported on current channel/scope; trying core metrics",
                    extra={"context": {"video_id": vid_clean, "error": str(exc)[:180]}},
                )
                continue
            raise

    if last_err is not None:
        raise last_err

    headers = [col.get("name", "") for col in (payload.get("columnHeaders") or [])]
    raw_rows = payload.get("rows") or []

    if not raw_rows:
        snapshot = {
            "idea_id": idea_id,
            "metric_date": e_clean,
            "youtube_video_id": vid_clean,
            "source": "YouTube Shorts Monitor",
            "snapshot_window": snapshot_window,
            "views": None,
            "engaged_views": None,
            "viewed_vs_swiped_percent": None,
            "watch_time_minutes": None,
            "avg_view_duration_seconds": None,
            "avg_percentage_viewed": None,
            "likes": None,
            "comments": None,
            "shares": None,
            "subscribers_gained": None,
            "status_note": f"Snapshot ({snapshot_window}): Not yet available (YouTube reporting delay)",
        }
    else:
        row_map = dict(zip(headers, raw_rows[0]))
        views_val = int(row_map["views"]) if row_map.get("views") is not None else None
        engaged_val = int(row_map["engagedViews"]) if row_map.get("engagedViews") is not None else None
        viewed_ratio: float | None = None
        if engaged_val is not None and views_val is not None and views_val > 0:
            viewed_ratio = round(min(100.0, (engaged_val / views_val) * 100.0), 1)
        elif row_map.get("averageViewPercentage") is not None:
            # Never fabricate viewed-vs-swiped separately if API didn't return engagedViews; keep None.
            viewed_ratio = None

        snapshot = {
            "idea_id": idea_id,
            "metric_date": e_clean,
            "youtube_video_id": vid_clean,
            "source": "YouTube Shorts Monitor",
            "snapshot_window": snapshot_window,
            "views": views_val,
            "engaged_views": engaged_val,
            "viewed_vs_swiped_percent": viewed_ratio,
            "watch_time_minutes": float(row_map["estimatedMinutesWatched"]) if row_map.get("estimatedMinutesWatched") is not None else None,
            "avg_view_duration_seconds": float(row_map["averageViewDuration"]) if row_map.get("averageViewDuration") is not None else None,
            "avg_percentage_viewed": float(row_map["averageViewPercentage"]) if row_map.get("averageViewPercentage") is not None else None,
            "likes": int(row_map["likes"]) if row_map.get("likes") is not None else None,
            "comments": int(row_map["comments"]) if row_map.get("comments") is not None else None,
            "shares": int(row_map["shares"]) if row_map.get("shares") is not None else None,
            "subscribers_gained": int(row_map["subscribersGained"]) if row_map.get("subscribersGained") is not None else None,
            "status_note": f"Snapshot ({snapshot_window}) collected ({s_clean} to {e_clean})",
        }

    if save_to_db:
        db.save_analytics_reports(config.db_path, [snapshot])
    return snapshot
