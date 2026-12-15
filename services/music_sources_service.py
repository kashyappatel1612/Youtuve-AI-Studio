"""Find and download licensed background music through Openverse (api.openverse.org, no key needed).

Only licences that allow commercial use and changes without binding the whole video are accepted:
CC0, the Public Domain Mark and CC BY (credit required). NC, ND and share-alike results are never offered.
The licence is re-read from Openverse at download time (never trusted from the browser), saved as licence
proof next to the file, and the track is stored once (by Openverse id and by file hash).

No licence makes a track immune to YouTube Content ID claims: some artists register their music.
"""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import urlparse

import requests

from config.settings import AppConfig
from core.exceptions import StudioError
from core.logger import get_logger
from services.music_library_service import (
    AUDIO_SUFFIXES,
    MAX_MUSIC_BYTES,
    MUSIC_CATEGORIES,
    add_music_track,
    find_existing,
    list_music_tracks,
)

logger = get_logger("music_sources")

OPENVERSE_API = "https://api.openverse.org/v1"
PROVIDER = "openverse"
USER_AGENT = "YouTubeAIStudio/1.0 (local studio; music library)"
TIMEOUT = 25
MIN_DURATION_SEC = 45
_ALLOWED = {"cc0": ("Creative Commons", "CC0"), "by": ("Creative Commons", "CC BY"), "pdm": ("Public Domain", "")}
_ID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
_FILETYPE_SUFFIX = {"mp3": ".mp3", "mp32": ".mp3", "mpeg": ".mp3", "wav": ".wav", "ogg": ".ogg", "m4a": ".m4a"}


def _get(url: str, params: dict[str, Any] | None = None, attempts: int = 3, stream: bool = False) -> requests.Response:
    """GET with retries on rate limits and server errors; clear messages for the rest."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            resp = requests.get(url, params=params, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, stream=stream)
        except requests.RequestException as exc:
            last = exc
            time.sleep(1.5 * (attempt + 1))
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            last = StudioError(
                "Openverse is busy right now (rate limit). Wait a minute and try again."
                if resp.status_code == 429
                else f"Openverse had a server error ({resp.status_code})."
            )
            wait = float(resp.headers.get("Retry-After") or 0) or 2.0 * (attempt + 1)
            time.sleep(min(wait, 8.0))
            continue
        return resp
    if isinstance(last, StudioError):
        raise last
    raise StudioError(f"Couldn't reach Openverse: {last}")


def _licence(record: dict[str, Any]) -> tuple[str, str] | None:
    return _ALLOWED.get(str(record.get("license") or "").lower())


def _credit(record: dict[str, Any]) -> str:
    """Credit line for the video description, as CC BY asks: title, creator, source, licence."""
    title = str(record.get("title") or "Untitled").strip()
    creator = str(record.get("creator") or "Unknown artist").strip()
    licence = str(record.get("license") or "").upper()
    version = str(record.get("license_version") or "").strip()
    name = "CC0" if licence == "CC0" else ("Public Domain" if licence == "PDM" else f"CC {licence} {version}".strip())
    parts = [f'"{title}" by {creator}']
    if record.get("foreign_landing_url"):
        parts.append(str(record["foreign_landing_url"]))
    parts.append(f"Licensed under {name}" + (f" ({record['license_url']})" if record.get("license_url") else ""))
    return " · ".join(parts)


def _candidate(record: dict[str, Any], owned: dict[str, int]) -> dict[str, Any] | None:
    licence = _licence(record)
    if licence is None or record.get("mature"):
        return None
    duration = (record.get("duration") or 0) / 1000.0
    if duration and duration < MIN_DURATION_SEC:
        return None
    url = str(record.get("url") or "")
    if not url.startswith("https://"):
        return None
    return {
        "id": str(record.get("id") or ""),
        "title": str(record.get("title") or "Untitled")[:200],
        "creator": str(record.get("creator") or "")[:200],
        "creator_url": record.get("creator_url") or "",
        "duration_seconds": round(duration, 1) if duration else None,
        "license": licence[1] or licence[0],
        "license_url": record.get("license_url") or "",
        "source": str(record.get("source") or record.get("provider") or ""),
        "landing_url": record.get("foreign_landing_url") or "",
        "preview_url": url,
        "filetype": record.get("filetype") or "",
        "genres": [str(g) for g in (record.get("genres") or [])][:5],
        "tags": [str(t.get("name")) for t in (record.get("tags") or []) if isinstance(t, dict) and t.get("name")][:8],
        "attribution": _credit(record),
        "needs_credit": licence[1] == "CC BY",
        "in_library_id": owned.get(str(record.get("id") or "")),
    }


def search_music(config: AppConfig, category: str, query: str = "", page: int = 1) -> dict[str, Any]:
    """Licence-filtered music for a category. Openverse matches every word of a query, so each of the
    category's words is searched on its own and the results merged; your own words replace them."""
    if category not in MUSIC_CATEGORIES:
        raise StudioError(f"Unknown music category '{category}'.")
    query = re.sub(r"\s+", " ", query or "").strip()[:80]
    terms = (query,) if query else MUSIC_CATEGORIES[category][1]
    page = max(1, min(int(page), 10))
    owned = {t["external_id"]: t["id"] for t in list_music_tracks(config.db_path) if t["provider"] == PROVIDER}
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    total = 0
    more = False
    per_term = 20 if len(terms) == 1 else 12
    for term in terms:
        resp = _get(
            f"{OPENVERSE_API}/audio/",
            {"q": term, "license": "cc0,by,pdm", "category": "music", "page_size": per_term, "page": page},
        )
        if resp.status_code == 400 and page > 1:
            continue  # past the last page for this word
        if resp.status_code != 200:
            raise StudioError(f"Openverse search failed ({resp.status_code}).")
        data = resp.json()
        total += int(data.get("result_count") or 0)
        more = more or page < int(data.get("page_count") or 0)
        for record in data.get("results") or []:
            cand = _candidate(record, owned)
            if cand and cand["id"] not in seen:
                seen.add(cand["id"])
                results.append(cand)
    return {"category": category, "terms": list(terms), "page": page, "has_more": more, "result_count": total, "results": results}


def _download(url: str) -> bytes:
    host = urlparse(url).hostname or ""
    if not url.startswith("https://") or not host:
        raise StudioError("The track's file link isn't a secure https link.")
    resp = _get(url, stream=True)
    if resp.status_code != 200:
        raise StudioError(f"The music host refused the download ({resp.status_code}).")
    declared = int(resp.headers.get("Content-Length") or 0)
    if declared > MAX_MUSIC_BYTES:
        raise StudioError("The file is larger than 40 MB.")
    chunks: list[bytes] = []
    size = 0
    for chunk in resp.iter_content(64 * 1024):
        size += len(chunk)
        if size > MAX_MUSIC_BYTES:
            raise StudioError("The file is larger than 40 MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def download_music(config: AppConfig, openverse_id: str, category: str) -> tuple[bool, str, int | None]:
    """Download one Openverse track into the library, with its licence proof. Never downloads twice."""
    if not _ID_RE.match(openverse_id or ""):
        raise StudioError("That isn't an Openverse track id.")
    if category not in MUSIC_CATEGORIES:
        raise StudioError(f"Unknown music category '{category}'.")
    existing = find_existing(config.db_path, provider=PROVIDER, external_id=openverse_id)
    if existing is not None:
        return False, f"Already in the library as \"{existing['title']}\".", existing["id"]
    resp = _get(f"{OPENVERSE_API}/audio/{openverse_id}/")
    if resp.status_code == 404:
        raise StudioError("Openverse no longer lists this track.")
    if resp.status_code != 200:
        raise StudioError(f"Openverse lookup failed ({resp.status_code}).")
    record = resp.json()
    licence = _licence(record)
    if licence is None:
        raise StudioError(f"Licence '{record.get('license')}' isn't accepted (only CC0, CC BY and Public Domain).")
    candidate = _candidate(record, {})
    if candidate is None:
        raise StudioError("This track can't be used (too short, marked mature, or no secure file link).")
    data = _download(candidate["preview_url"])
    suffix = _FILETYPE_SUFFIX.get(str(record.get("filetype") or "").lower(), "")
    if suffix not in AUDIO_SUFFIXES:
        suffix = ".mp3"
    status, variant = licence
    proof = {
        key: record.get(key)
        for key in (
            "id", "title", "creator", "creator_url", "url", "foreign_landing_url", "license", "license_version",
            "license_url", "provider", "source", "attribution", "duration", "filetype", "filesize", "genres",
        )
    }
    proof["looked_up_at"] = f"{OPENVERSE_API}/audio/{openverse_id}/"
    ok, msg, track_id = add_music_track(
        config,
        f"openverse_{openverse_id}{suffix}",
        data,
        candidate["title"],
        status,
        license_source=candidate["landing_url"] or proof["looked_up_at"],
        attribution_text=candidate["attribution"] if variant != "CC0" and status != "Public Domain" else "",
        cc_variant=variant,
        category=category,
        creator=candidate["creator"],
        provider=PROVIDER,
        external_id=openverse_id,
        source_url=candidate["landing_url"],
        license_url=candidate["license_url"],
        proof=proof,
        tags=candidate["tags"] + candidate["genres"],
    )
    logger.info("Openverse track download", extra={"context": {"id": openverse_id, "ok": ok, "track": track_id}})
    return ok, msg, track_id
