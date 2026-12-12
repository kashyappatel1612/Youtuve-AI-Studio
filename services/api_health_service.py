"""Track Google APIs that fail with *permanent* configuration errors so jobs stop hammering them.

Example: "YouTube Analytics API has not been used in project ... or it is disabled" (accessNotConfigured)
will fail on every retry until you enable the API in Google Cloud Console. Instead of retrying every
30 minutes forever, the API is paused for a while and a single notification explains the fix.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from config.settings import AppConfig
from core import database as db
from core.logger import get_logger

logger = get_logger("api_health")

PERMANENT_ERROR_MARKERS = (
    "accessNotConfigured",
    "SERVICE_DISABLED",
    "has not been used in project",
    "insufficientPermissions",
    "API_KEY_INVALID",
)
DEFAULT_PAUSE_HOURS = 12

API_FIX_HINTS = {
    "youtube_analytics": (
        "Enable the 'YouTube Analytics API' for your OAuth client's project in Google Cloud Console "
        "(APIs & Services -> Library), then reconnect YouTube in Settings."
    ),
    "youtube_data": "Enable the 'YouTube Data API v3' for your OAuth client's project in Google Cloud Console.",
}


def _pref_key(api_name: str) -> str:
    return f"api_blocked_{api_name}"


def is_permanent_api_error(error: object) -> bool:
    text = str(error)
    return any(marker in text for marker in PERMANENT_ERROR_MARKERS)


def mark_api_blocked(config: AppConfig, api_name: str, error: object, pause_hours: int = DEFAULT_PAUSE_HOURS) -> None:
    """Pause calls to `api_name` and notify the user once with the fix."""
    already = get_api_block(config, api_name)
    until = datetime.now(timezone.utc) + timedelta(hours=pause_hours)
    payload = {"until": until.strftime("%Y-%m-%dT%H:%M:%SZ"), "error": str(error)[:500]}
    db.set_preference(config.db_path, _pref_key(api_name), json.dumps(payload))
    logger.warning(
        "API paused after permanent configuration error",
        extra={"context": {"api": api_name, "pause_hours": pause_hours}},
    )
    if already is None:
        db.create_notification(
            db_path=config.db_path,
            idea_id=None,
            level="warning",
            title=f"{api_name.replace('_', ' ').title()} needs setup",
            message=(API_FIX_HINTS.get(api_name, "Check the API configuration.") + f" Error: {str(error)[:200]}"),
        )


def get_api_block(config: AppConfig, api_name: str) -> dict[str, str] | None:
    """Return {'until', 'error'} while the API is paused, else None."""
    raw = db.get_preference(config.db_path, _pref_key(api_name), "")
    if not raw:
        return None
    try:
        data = json.loads(raw)
        until = datetime.strptime(str(data["until"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (ValueError, KeyError, TypeError):
        return None
    if datetime.now(timezone.utc) >= until:
        return None
    return {"until": str(data["until"]), "error": str(data.get("error") or "")}


def clear_api_block(config: AppConfig, api_name: str) -> None:
    db.set_preference(config.db_path, _pref_key(api_name), "")
