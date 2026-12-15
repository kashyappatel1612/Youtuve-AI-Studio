"""Search and download licensed pictures and stock clips for the Media Library.

Providers:
  * Openverse (no key): pictures, mostly Wikimedia Commons. Only CC0, CC BY and Public Domain are
    offered; share-alike (BY-SA) is left out because it would bind the whole video to the same licence.
  * Pexels (PEXELS_API_KEY): photos and clips under the Pexels License (free commercial use, no credit
    required; not for reselling the file unchanged or implying endorsement by people shown).
  * Pixabay (PIXABAY_API_KEY): photos and clips under the Pixabay Content License (similar terms).
  * Wikimedia Commons (no key): clips. Only CC0, CC BY and Public Domain, with no extra restrictions
    (such as personality or trademark rights); share-alike is left out for the same reason as above.
    Clips are converted to a silent H.264 MP4 on download so the renderer can play them.
The browser only ever sees search results; a download re-reads the item from the provider by id, so the
licence and file come from the provider, never from the page. Keys stay on the server.
"""

from __future__ import annotations

import html
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

import requests

from config.settings import AppConfig
from core.exceptions import StudioError
from core.logger import get_logger
from services.media_library_service import (
    MAX_IMAGE_BYTES,
    MAX_VIDEO_BYTES,
    MEDIA_CATEGORIES,
    add_media_asset,
    find_existing_media,
    owned_external_ids,
)

logger = get_logger("media_sources")

USER_AGENT = "YouTubeAIStudio/1.0 (local studio; media library)"


def _user_agent() -> str:
    """Wikimedia asks clients to name a contact; WIKIMEDIA_CONTACT (an email or web page) is added if set."""
    contact = _key("WIKIMEDIA_CONTACT")[:120]
    return f"YouTubeAIStudio/1.0 (local studio; media library; {contact})" if contact else USER_AGENT
TIMEOUT = 30
OPENVERSE = "https://api.openverse.org/v1"
PEXELS = "https://api.pexels.com"
PIXABAY = "https://pixabay.com/api"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
PEXELS_LICENSE_URL = "https://www.pexels.com/license/"
PIXABAY_LICENSE_URL = "https://pixabay.com/service/license-summary/"
# Openverse sources whose file servers refuse downloads by apps (every StockSnap file answers 403). They are
# left out of searches; a source that refuses a download while the studio runs is added for that session.
OPENVERSE_REFUSING_SOURCES: set[str] = {"stocksnap"}
_OPENVERSE_FILE_SIDE = {"rawpixel": 1024}  # longest side of the file these sources actually serve
_OPENVERSE_OK = {"cc0": ("Creative Commons", "CC0"), "by": ("Creative Commons", "CC BY"), "pdm": ("Public Domain", "")}
_ID_RE = re.compile(r"^[0-9A-Za-z-]{1,64}$")
ORIENTATIONS = ("any", "landscape", "portrait", "square")
TARGET_VIDEO_SIDE = 1920


def _key(name: str) -> str:
    return os.getenv(name, "").strip()


def providers(kind: str) -> list[dict[str, Any]]:
    """Sources for pictures or clips and whether each is ready (never the key itself)."""
    rows = []
    if kind == "image":
        rows.append({"key": "openverse", "label": "Openverse (Wikimedia and more)", "ready": True, "env": "",
                     "licence": "CC0, CC BY, Public Domain"})
    else:
        rows.append({"key": "wikimedia", "label": "Wikimedia Commons", "ready": True, "env": "",
                     "licence": "CC0, CC BY, Public Domain"})
    rows.append({"key": "pexels", "label": "Pexels", "ready": bool(_key("PEXELS_API_KEY")), "env": "PEXELS_API_KEY",
                 "licence": "Pexels License"})
    rows.append({"key": "pixabay", "label": "Pixabay", "ready": bool(_key("PIXABAY_API_KEY")), "env": "PIXABAY_API_KEY",
                 "licence": "Pixabay Content License"})
    return rows


class HostRefused(StudioError):
    """The file's host won't serve it to this app (403/401 on the file itself, not an API key problem)."""


def _get(url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
         name: str = "the provider", stream: bool = False, attempts: int = 3, max_wait: float = 8.0,
         keyed: bool = True) -> requests.Response:
    last = ""
    for attempt in range(attempts):
        try:
            resp = requests.get(url, params=params, headers={"User-Agent": _user_agent(), **(headers or {})},
                                timeout=TIMEOUT, stream=stream)
        except requests.RequestException as exc:
            last = f"Couldn't reach {name}: {exc.__class__.__name__}."
            time.sleep(1.5 * (attempt + 1))
            continue
        if resp.status_code == 429 or resp.status_code >= 500:
            last = (f"{name} is busy right now (rate limit). Wait a minute and try again." if resp.status_code == 429
                    else f"{name} had a server error ({resp.status_code}).")
            if attempt < attempts - 1:
                time.sleep(min(float(resp.headers.get("Retry-After") or 0) or 2.0 * (attempt + 1), max_wait))
            continue
        if resp.status_code in (401, 403):
            if keyed:
                raise StudioError(f"{name} refused the request ({resp.status_code}). Check its API key in .env.")
            raise HostRefused(f"{name} refuses downloads by other apps ({resp.status_code}). Pick a result from another source.")
        return resp
    raise StudioError(last or f"{name} didn't answer.")


def _download(url: str, limit: int, name: str, *, attempts: int = 3, max_wait: float = 8.0) -> bytes:
    if not url.startswith("https://"):
        raise StudioError("The file link isn't a secure https link.")
    resp = _get(url, name=name, stream=True, attempts=attempts, max_wait=max_wait, keyed=False)
    if resp.status_code != 200:
        raise StudioError(f"{name} refused the download ({resp.status_code}).")
    if int(resp.headers.get("Content-Length") or 0) > limit:
        raise StudioError(f"The file is larger than {limit // (1024 * 1024)} MB.")
    chunks, size = [], 0
    for chunk in resp.iter_content(256 * 1024):
        size += len(chunk)
        if size > limit:
            raise StudioError(f"The file is larger than {limit // (1024 * 1024)} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def _terms(category: str, query: str) -> tuple[str, ...]:
    if category not in MEDIA_CATEGORIES:
        raise StudioError(f"Unknown category '{category}'.")
    query = re.sub(r"\s+", " ", query or "").strip()[:80]
    return (query,) if query else MEDIA_CATEGORIES[category][1]


def _suffix(url: str, default: str) -> str:
    m = re.search(r"\.(jpe?g|png|webp|mp4|mov|webm)(?:$|[?#])", url.lower())
    return "." + m.group(1) if m else default


# ---------------------------------------------------------------- Openverse (pictures)

def _ov_credit(rec: dict[str, Any]) -> str:
    lic = str(rec.get("license") or "").lower()
    name = "CC0" if lic == "cc0" else ("Public Domain" if lic == "pdm" else f"CC {lic.upper()} {rec.get('license_version') or ''}".strip())
    parts = [f"\"{rec.get('title') or 'Untitled'}\" by {rec.get('creator') or 'Unknown'}"]
    if rec.get("foreign_landing_url"):
        parts.append(str(rec["foreign_landing_url"]))
    parts.append(f"Licensed under {name}" + (f" ({rec['license_url']})" if rec.get("license_url") else ""))
    return " · ".join(parts)


def _ov_candidate(rec: dict[str, Any], owned: dict[str, int]) -> dict[str, Any] | None:
    lic = _OPENVERSE_OK.get(str(rec.get("license") or "").lower())
    if lic is None or rec.get("mature") or not str(rec.get("url") or "").startswith("https://"):
        return None
    rid = str(rec.get("id") or "")
    width, height = rec.get("width"), rec.get("height")
    cap = _OPENVERSE_FILE_SIDE.get(str(rec.get("source") or ""))
    if cap and width and height and max(width, height) > cap:
        # Openverse lists the original's size, but this source's free file is smaller: show the real size.
        scale = cap / max(width, height)
        width, height = round(width * scale), round(height * scale)
    return {
        "id": rid, "provider": "openverse", "kind": "image",
        "title": str(rec.get("title") or "Untitled")[:200], "creator": str(rec.get("creator") or "")[:200],
        "width": width, "height": height, "duration_seconds": None,
        "thumb_url": rec.get("thumbnail") or "", "preview_url": rec.get("thumbnail") or "",
        "license": lic[1] or lic[0], "license_url": rec.get("license_url") or "",
        "landing_url": rec.get("foreign_landing_url") or "", "source": str(rec.get("source") or ""),
        "needs_credit": lic[1] == "CC BY",
        "tags": [str(t.get("name")) for t in (rec.get("tags") or []) if isinstance(t, dict) and t.get("name")][:10],
        "in_library_id": owned.get(rid),
    }


def _ov_search(terms: tuple[str, ...], orient: str, page: int, owned: dict[str, int]) -> tuple[list[dict[str, Any]], bool]:
    # Large photographs only: cartoons, diagrams and 1024 px Flickr copies look poor in a 1080p video.
    params: dict[str, Any] = {"license": "cc0,by,pdm", "size": "large", "category": "photograph", "page": page,
                              "page_size": 20 if len(terms) == 1 else 12,
                              "excluded_source": ",".join(sorted(OPENVERSE_REFUSING_SOURCES))}
    if orient in {"landscape", "portrait", "square"}:
        params["aspect_ratio"] = {"landscape": "wide", "portrait": "tall", "square": "square"}[orient]
    out, more = [], False
    for term in terms:
        resp = _get(f"{OPENVERSE}/images/", params={**params, "q": term}, name="Openverse")
        if resp.status_code == 400 and page > 1:
            continue
        if resp.status_code != 200:
            raise StudioError(f"Openverse search failed ({resp.status_code}).")
        data = resp.json()
        more = more or page < int(data.get("page_count") or 0)
        out += [c for c in (_ov_candidate(r, owned) for r in data.get("results") or [])
                if c and c["source"] not in OPENVERSE_REFUSING_SOURCES]
    return out, more


def _ov_download(config: AppConfig, rid: str, category: str) -> tuple[bool, str, int | None]:
    resp = _get(f"{OPENVERSE}/images/{rid}/", name="Openverse")
    if resp.status_code != 200:
        raise StudioError("Openverse no longer lists this picture." if resp.status_code == 404 else f"Openverse lookup failed ({resp.status_code}).")
    rec = resp.json()
    cand = _ov_candidate(rec, {})
    if cand is None:
        raise StudioError(f"Licence '{rec.get('license')}' isn't accepted (only CC0, CC BY and Public Domain).")
    status, variant = _OPENVERSE_OK[str(rec.get("license")).lower()]
    source = str(rec.get("source") or "")
    try:
        data = _download(str(rec["url"]), MAX_IMAGE_BYTES, f"The picture's host ({source or 'unknown'})")
    except HostRefused:
        if source:
            OPENVERSE_REFUSING_SOURCES.add(source)  # don't offer this source's pictures again this session
            logger.warning("Openverse source refuses downloads; leaving it out", extra={"context": {"source": source}})
        raise
    proof = {k: rec.get(k) for k in ("id", "title", "creator", "creator_url", "url", "foreign_landing_url", "license",
                                       "license_version", "license_url", "provider", "source", "attribution", "width", "height")}
    return add_media_asset(
        config, f"openverse_{rid}{_suffix(str(rec['url']), '.jpg')}", data, title=cand["title"], category=category,
        license_status=status, cc_variant=variant, license_source=cand["landing_url"] or f"{OPENVERSE}/images/{rid}/",
        attribution_text=_ov_credit(rec) if variant == "CC BY" else "", creator=cand["creator"], provider="openverse",
        external_id=rid, source_url=cand["landing_url"], license_url=cand["license_url"], proof=proof, tags=cand["tags"],
    )


# ---------------------------------------------------------------- Pexels

def _px_headers() -> dict[str, str]:
    key = _key("PEXELS_API_KEY")
    if not key:
        raise StudioError("Pexels isn't set up: add PEXELS_API_KEY to .env and restart the studio.")
    return {"Authorization": key}


def _px_best_video_file(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    mp4 = [f for f in files if str(f.get("file_type") or "").startswith("video/mp4") and str(f.get("link") or "").startswith("https://")]
    if not mp4:
        return None
    # Closest to 1920 on the long side, preferring not to go above 4K.
    return min(mp4, key=lambda f: abs(max(int(f.get("width") or 0), int(f.get("height") or 0)) - TARGET_VIDEO_SIDE))


def _px_candidate(item: dict[str, Any], kind: str, owned: dict[str, int]) -> dict[str, Any] | None:
    rid = str(item.get("id") or "")
    if kind == "image":
        src = item.get("src") or {}
        thumb, preview, creator = src.get("medium") or src.get("small") or "", src.get("large") or src.get("medium") or "", item.get("photographer") or ""
        title = item.get("alt") or f"Pexels photo {rid}"
        duration = None
    else:
        best = _px_best_video_file(item.get("video_files") or [])
        if best is None:
            return None
        small = min((f for f in item.get("video_files") or [] if str(f.get("link") or "").startswith("https://")),
                    key=lambda f: int(f.get("width") or 99999), default=best)
        thumb, preview, creator = item.get("image") or "", small.get("link") or "", (item.get("user") or {}).get("name") or ""
        title = f"Pexels clip {rid}"
        duration = item.get("duration")
    return {
        "id": rid, "provider": "pexels", "kind": kind, "title": str(title)[:200], "creator": str(creator)[:200],
        "width": item.get("width"), "height": item.get("height"), "duration_seconds": duration,
        "thumb_url": thumb, "preview_url": preview, "license": "Pexels License", "license_url": PEXELS_LICENSE_URL,
        "landing_url": item.get("url") or "", "source": "pexels", "needs_credit": False, "tags": [],
        "in_library_id": owned.get(rid),
    }


def _px_search(kind: str, terms: tuple[str, ...], orient: str, page: int, owned: dict[str, int]) -> tuple[list[dict[str, Any]], bool]:
    headers = _px_headers()
    url = f"{PEXELS}/v1/search" if kind == "image" else f"{PEXELS}/videos/search"
    out, more = [], False
    for term in terms:
        params: dict[str, Any] = {"query": term, "per_page": 20 if len(terms) == 1 else 12, "page": page}
        if orient in {"landscape", "portrait", "square"}:
            params["orientation"] = orient
        resp = _get(url, params=params, headers=headers, name="Pexels")
        if resp.status_code != 200:
            raise StudioError(f"Pexels search failed ({resp.status_code}).")
        data = resp.json()
        more = more or bool(data.get("next_page"))
        items = data.get("photos" if kind == "image" else "videos") or []
        out += [c for c in (_px_candidate(i, kind, owned) for i in items) if c]
    return out, more


def _px_download(config: AppConfig, kind: str, rid: str, category: str) -> tuple[bool, str, int | None]:
    headers = _px_headers()
    resp = _get(f"{PEXELS}/v1/photos/{rid}" if kind == "image" else f"{PEXELS}/videos/videos/{rid}", headers=headers, name="Pexels")
    if resp.status_code != 200:
        raise StudioError("Pexels no longer lists this item." if resp.status_code == 404 else f"Pexels lookup failed ({resp.status_code}).")
    item = resp.json()
    if kind == "image":
        original = str((item.get("src") or {}).get("original") or "")
        # Pexels serves resized copies on request; 2560 px is plenty for a 1080p or 4K-cropped frame.
        url = f"{original}?auto=compress&cs=tinysrgb&fit=max&w=2560&h=2560" if original else ""
        creator = item.get("photographer") or ""
        title = item.get("alt") or f"Pexels photo {rid}"
        limit, default = MAX_IMAGE_BYTES, ".jpg"
    else:
        best = _px_best_video_file(item.get("video_files") or [])
        url = str((best or {}).get("link") or "")
        creator = (item.get("user") or {}).get("name") or ""
        title = f"Pexels clip {rid}"
        limit, default = MAX_VIDEO_BYTES, ".mp4"
    if not url:
        raise StudioError("Pexels didn't give a downloadable file for this item.")
    data = _download(url, limit, "Pexels")
    page = str(item.get("url") or "")
    proof = {"id": rid, "kind": kind, "page_url": page, "creator": creator, "license": "Pexels License",
             "license_url": PEXELS_LICENSE_URL, "file_url": url.split("?")[0], "width": item.get("width"),
             "height": item.get("height"), "duration": item.get("duration")}
    return add_media_asset(
        config, f"pexels_{rid}{_suffix(url, default)}", data, title=str(title), category=category,
        license_status="Royalty-Free", license_source=page or PEXELS_LICENSE_URL,
        attribution_text=f"{'Photo' if kind == 'image' else 'Video'} by {creator} on Pexels" if creator else "",
        creator=str(creator), provider="pexels", external_id=rid, source_url=page, license_url=PEXELS_LICENSE_URL, proof=proof,
    )


# ---------------------------------------------------------------- Pixabay

def _pb_key() -> str:
    key = _key("PIXABAY_API_KEY")
    if not key:
        raise StudioError("Pixabay isn't set up: add PIXABAY_API_KEY to .env and restart the studio.")
    return key


def _pb_candidate(hit: dict[str, Any], kind: str, owned: dict[str, int]) -> dict[str, Any] | None:
    rid = str(hit.get("id") or "")
    tags = [t.strip() for t in str(hit.get("tags") or "").split(",") if t.strip()][:10]
    if kind == "image":
        thumb, preview = hit.get("webformatURL") or hit.get("previewURL") or "", hit.get("largeImageURL") or hit.get("webformatURL") or ""
        width, height, duration = hit.get("imageWidth"), hit.get("imageHeight"), None
    else:
        vids = hit.get("videos") or {}
        big = vids.get("large") or vids.get("medium") or {}
        small = vids.get("tiny") or vids.get("small") or big
        if not str(big.get("url") or "").startswith("https://"):
            return None
        thumb, preview = big.get("thumbnail") or small.get("thumbnail") or "", small.get("url") or ""
        width, height, duration = big.get("width"), big.get("height"), hit.get("duration")
    return {
        "id": rid, "provider": "pixabay", "kind": kind, "title": (", ".join(tags[:3]) or f"Pixabay {rid}")[:200],
        "creator": str(hit.get("user") or "")[:200], "width": width, "height": height, "duration_seconds": duration,
        "thumb_url": thumb, "preview_url": preview, "license": "Pixabay Content License", "license_url": PIXABAY_LICENSE_URL,
        "landing_url": hit.get("pageURL") or "", "source": "pixabay", "needs_credit": False, "tags": tags,
        "in_library_id": owned.get(rid),
    }


def _pb_search(kind: str, terms: tuple[str, ...], orient: str, page: int, owned: dict[str, int]) -> tuple[list[dict[str, Any]], bool]:
    key = _pb_key()
    out, more = [], False
    for term in terms:
        params: dict[str, Any] = {"key": key, "q": term[:100], "per_page": 20 if len(terms) == 1 else 12, "page": page, "safesearch": "true"}
        if kind == "image":
            params.update({"image_type": "photo", "min_width": 1280})
            if orient in {"landscape", "portrait"}:
                params["orientation"] = "horizontal" if orient == "landscape" else "vertical"
        resp = _get(PIXABAY + ("/" if kind == "image" else "/videos/"), params=params, name="Pixabay")
        if resp.status_code == 400 and page > 1:
            continue
        if resp.status_code != 200:
            raise StudioError(f"Pixabay search failed ({resp.status_code}).")
        data = resp.json()
        hits = data.get("hits") or []
        more = more or page * params["per_page"] < int(data.get("totalHits") or 0)
        cands = [c for c in (_pb_candidate(h, kind, owned) for h in hits) if c]
        if kind == "video" and orient in {"landscape", "portrait", "square"}:
            from services.media_library_service import orientation as _orient

            cands = [c for c in cands if _orient(c["width"], c["height"]) == orient]
        out += cands
    return out, more


def _pb_download(config: AppConfig, kind: str, rid: str, category: str) -> tuple[bool, str, int | None]:
    key = _pb_key()
    resp = _get(PIXABAY + ("/" if kind == "image" else "/videos/"), params={"key": key, "id": rid}, name="Pixabay")
    if resp.status_code != 200:
        raise StudioError(f"Pixabay lookup failed ({resp.status_code}).")
    hits = resp.json().get("hits") or []
    if not hits:
        raise StudioError("Pixabay no longer lists this item.")
    hit = hits[0]
    cand = _pb_candidate(hit, kind, {})
    if cand is None:
        raise StudioError("Pixabay didn't give a downloadable file for this item.")
    if kind == "image":
        url, limit, default = str(hit.get("largeImageURL") or ""), MAX_IMAGE_BYTES, ".jpg"
    else:
        vids = hit.get("videos") or {}
        url, limit, default = str((vids.get("large") or vids.get("medium") or {}).get("url") or ""), MAX_VIDEO_BYTES, ".mp4"
    data = _download(url, limit, "Pixabay")
    proof = {"id": rid, "kind": kind, "page_url": hit.get("pageURL"), "creator": hit.get("user"), "license": "Pixabay Content License",
             "license_url": PIXABAY_LICENSE_URL, "file_url": url, "tags": hit.get("tags")}
    return add_media_asset(
        config, f"pixabay_{rid}{_suffix(url, default)}", data, title=cand["title"], category=category,
        license_status="Royalty-Free", license_source=str(hit.get("pageURL") or PIXABAY_LICENSE_URL),
        attribution_text=f"{'Image' if kind == 'image' else 'Video'} by {hit.get('user')} from Pixabay" if hit.get("user") else "",
        creator=cand["creator"], provider="pixabay", external_id=rid, source_url=str(hit.get("pageURL") or ""),
        license_url=PIXABAY_LICENSE_URL, proof=proof, tags=cand["tags"],
    )


# ---------------------------------------------------------------- Wikimedia Commons (clips, no key)

WM_MIN_SEC, WM_MAX_SEC = 3.0, 240.0  # stock-like footage; longer files are talks, films and recordings
WM_MIN_SIDE = 640
WM_ORIGINAL_MAX_BYTES = 120 * 1024 * 1024
WM_DOWNLOAD_GAP_SEC = 3.0
_WM_LAST_DOWNLOAD = 0.0
_WM_FIELDS = "LicenseShortName|License|LicenseUrl|Restrictions|NonFree|Artist|Categories|ImageDescription|ObjectName"
# Files whose title, description or categories mention these are skipped: news, conflict, violence and
# adult material, people speaking to camera, and things that aren't footage (logos, slides, trailers).
_WM_BLOCK = frozenset(
    """police protest protester protesters riot riots clash clashes loot looting punch punches attack attacks
    war wars warfare bomb bombing explosion shooting shot gun guns weapon weapons kill killed killing dead death
    corpse blood injury injured accident crash terror terrorist military army soldier soldiers missile
    destruction destructions destroyed nude naked nudity sex sexual porn erotic breast genital execution
    funeral election campaign president minister politician rally speech interview lecture talk talks
    presentation conference keynote debate news episode trailer podcast tutorial screencast slideshow
    wikipedia logo advertisement commercial
    visualization visualisation visualizing visualising animation animated cgi simulation rendering infographic
    diagram chart map screencast screenshot screen software interface demo demonstration game gameplay
    catalog catalogue subtitles subtitled caption captions text slides""".split()
)


def _wm_text(value: Any) -> str:
    """Commons metadata is HTML; keep the plain words."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))).strip()


def _wm_licence(meta: dict[str, str]) -> tuple[str, str] | None:
    """(licence status, variant) when the file may go in a video, else None."""
    if str(meta.get("NonFree") or "").strip().lower() in {"true", "1", "yes"} or _wm_text(meta.get("Restrictions")):
        return None
    lic = str(meta.get("License") or "").strip().lower()
    short = str(meta.get("LicenseShortName") or "").strip().lower()
    if lic == "cc0" or short == "cc0":
        return ("Creative Commons", "CC0")
    if re.fullmatch(r"cc-by-\d(\.\d)?", lic):
        return ("Creative Commons", "CC BY")
    if lic in {"pd", "public domain"} or short.startswith("public domain"):
        return ("Public Domain", "")
    return None


def _wm_blocked(*texts: str) -> bool:
    found = set(re.findall(r"[a-z]+", " ".join(texts).lower()))
    return bool(found & _WM_BLOCK)


def _wm_pick_file(info: dict[str, Any]) -> tuple[str, int, int]:
    """The file to download: a 1080p (or smaller) transcode, or the original when it is small enough."""
    derivs = [d for d in info.get("derivatives") or [] if str(d.get("src") or "").startswith("https://")
              and str(d.get("type") or "").startswith("video/webm") and int(d.get("height") or 0) > 0]
    fit = [d for d in derivs if min(int(d.get("width") or 0), int(d.get("height") or 0)) <= 1080]
    size = int(info.get("size") or 0)
    width, height = int(info.get("width") or 0), int(info.get("height") or 0)
    if min(width, height) <= 1080 and 0 < size <= WM_ORIGINAL_MAX_BYTES and str(info.get("url") or "").startswith("https://"):
        return str(info["url"]), width, height
    if fit:
        best = max(fit, key=lambda d: int(d.get("height") or 0) * int(d.get("width") or 0))
        return str(best["src"]), int(best.get("width") or 0), int(best.get("height") or 0)
    return "", 0, 0


def _wm_candidate(page: dict[str, Any], owned: dict[str, int]) -> dict[str, Any] | None:
    info = (page.get("videoinfo") or page.get("imageinfo") or [{}])[0]
    meta = {k: (v or {}).get("value") for k, v in (info.get("extmetadata") or {}).items()}
    lic = _wm_licence(meta)
    width, height = int(info.get("width") or 0), int(info.get("height") or 0)
    duration = float(info.get("duration") or 0)
    if lic is None or str(info.get("mediatype") or "").upper() != "VIDEO":
        return None
    if not (WM_MIN_SEC <= duration <= WM_MAX_SEC) or max(width, height) < WM_MIN_SIDE:
        return None
    raw_title = str(page.get("title") or "")
    title = re.sub(r"\.(webm|ogv|ogg|mpg|mpeg|mp4)$", "", raw_title.removeprefix("File:"), flags=re.I).strip()
    cats = [c.strip() for c in str(meta.get("Categories") or "").split("|") if c.strip()]
    desc = _wm_text(meta.get("ImageDescription"))[:300]
    if _wm_blocked(title, desc, " ".join(cats)):
        return None
    url, _w, _h = _wm_pick_file(info)
    if not url:
        return None
    rid = str(page.get("pageid") or "")
    variant = lic[1]
    deriv = [d for d in info.get("derivatives") or [] if str(d.get("src") or "").startswith("https://")]
    small = min(deriv, key=lambda d: int(d.get("height") or 9999), default=None)
    return {
        "id": rid, "provider": "wikimedia", "kind": "video", "title": title[:200] or f"Commons clip {rid}",
        "creator": _wm_text(meta.get("Artist"))[:200], "width": width, "height": height,
        "duration_seconds": round(duration, 1),
        "thumb_url": str(info.get("thumburl") or "") if str(info.get("thumburl") or "").startswith("https://") else "",
        "preview_url": str((small or {}).get("src") or ""),
        "license": variant or lic[0], "license_url": str(meta.get("LicenseUrl") or ""),
        "landing_url": str(info.get("descriptionurl") or ""), "source": "wikimedia",
        "needs_credit": variant == "CC BY", "tags": [c for c in cats if not c.lower().startswith(("cc-", "self-published", "pd-", "videos "))][:10],
        "in_library_id": owned.get(rid), "description": desc,
    }


def _wm_query(params: dict[str, Any]) -> dict[str, Any]:
    base = {"action": "query", "format": "json", "formatversion": 2, "prop": "videoinfo",
            "viprop": "url|size|mime|extmetadata|derivatives|mediatype", "viextmetadatafilter": _WM_FIELDS,
            "viurlwidth": 480}
    for attempt in range(3):
        resp = _get(COMMONS_API, params={**base, **params}, name="Wikimedia Commons")
        if resp.status_code != 200:
            raise StudioError(f"Wikimedia Commons search failed ({resp.status_code}).")
        data = resp.json()
        err = data.get("error") or {}
        if not err:
            return data
        info = str(err.get("info") or err)
        if "busy" not in info.lower() and err.get("code") not in {"maxlag", "ratelimited"}:
            break
        time.sleep(3.0 * (attempt + 1))  # Commons asks clients to back off when its search is busy
    raise StudioError(f"Wikimedia Commons couldn't search right now: {info}")


def _wm_search(terms: tuple[str, ...], orient: str, page: int, owned: dict[str, int]) -> tuple[list[dict[str, Any]], bool]:
    from services.media_library_service import orientation as _orient

    per = 30 if len(terms) == 1 else 15
    out, more = [], False
    for term in terms:
        data = _wm_query({"generator": "search", "gsrsearch": f"{term[:80]} filetype:video", "gsrnamespace": 6,
                          "gsrlimit": per, "gsroffset": (page - 1) * per})
        more = more or bool(data.get("continue"))
        pages = sorted((data.get("query") or {}).get("pages") or [], key=lambda p: int(p.get("index") or 0))
        cands = [c for c in (_wm_candidate(p, owned) for p in pages) if c]
        if orient in {"landscape", "portrait", "square"}:
            cands = [c for c in cands if _orient(c["width"], c["height"]) == orient]
        out += cands
    return out, more


def _wm_credit(cand: dict[str, Any], short_name: str) -> str:
    parts = [f"\"{cand['title']}\" by {cand['creator'] or 'Unknown'}"]
    if cand.get("landing_url"):
        parts.append(cand["landing_url"])
    parts.append(f"Licensed under {short_name or cand['license']}" + (f" ({cand['license_url']})" if cand.get("license_url") else ""))
    return " · ".join(parts)


def _wm_download(config: AppConfig, rid: str, category: str) -> tuple[bool, str, int | None]:
    from services.clip_transcode import transcode_to_mp4

    data = _wm_query({"pageids": rid})
    pages = (data.get("query") or {}).get("pages") or []
    if not pages or pages[0].get("missing"):
        raise StudioError("Wikimedia Commons no longer lists this clip.")
    page = pages[0]
    cand = _wm_candidate(page, {})
    if cand is None:
        raise StudioError("This clip's licence or content isn't accepted (only CC0, CC BY and Public Domain footage).")
    info = page["videoinfo"][0]
    meta = {k: (v or {}).get("value") for k, v in (info.get("extmetadata") or {}).items()}
    status, variant = _wm_licence(meta) or ("", "")
    url, _w, _h = _wm_pick_file(info)
    global _WM_LAST_DOWNLOAD
    wait = WM_DOWNLOAD_GAP_SEC - (time.monotonic() - _WM_LAST_DOWNLOAD)
    if wait > 0:
        time.sleep(wait)  # spread file downloads out: Commons limits bursts from one address
    try:
        raw = _download(url, MAX_VIDEO_BYTES, "Wikimedia Commons", attempts=2, max_wait=20.0)
    finally:
        _WM_LAST_DOWNLOAD = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="wm_clip_") as tmp:
        src = Path(tmp) / ("source" + _suffix(url, ".webm"))
        src.write_bytes(raw)
        dest = Path(tmp) / "clip.mp4"
        conv = transcode_to_mp4(src, dest)
        mp4 = dest.read_bytes()
    proof = {"pageid": rid, "title": page.get("title"), "page_url": cand["landing_url"], "file_url": url,
             "creator": cand["creator"], "license": meta.get("LicenseShortName"), "license_code": meta.get("License"),
             "license_url": cand["license_url"], "restrictions": meta.get("Restrictions") or "",
             "original_size": [info.get("width"), info.get("height")], "duration": info.get("duration"),
             "converted": conv, "description": cand["description"]}
    tags = [w for c in cand["tags"] for w in re.findall(r"[a-z]{3,}", c.lower())][:20]
    return add_media_asset(
        config, f"wikimedia_{rid}.mp4", mp4, title=cand["title"], category=category,
        license_status=status, cc_variant=variant, license_source=cand["landing_url"] or COMMONS_API,
        attribution_text=_wm_credit(cand, str(meta.get("LicenseShortName") or "")) if variant == "CC BY" else "",
        creator=cand["creator"], provider="wikimedia", external_id=rid, source_url=cand["landing_url"],
        license_url=cand["license_url"], proof=proof, tags=tags + re.findall(r"[a-z]{3,}", cand["title"].lower())[:10],
    )


# ---------------------------------------------------------------- Public entry points

def search_media(config: AppConfig, provider: str, kind: str, category: str, query: str = "",
                 orient: str = "any", page: int = 1) -> dict[str, Any]:
    if kind not in {"image", "video"}:
        raise StudioError("Choose pictures or clips.")
    if orient not in ORIENTATIONS:
        raise StudioError(f"Unknown orientation '{orient}'.")
    terms = _terms(category, query)
    page = max(1, min(int(page), 10))
    owned = owned_external_ids(config.db_path, provider)
    if provider == "openverse":
        if kind != "image":
            raise StudioError("Openverse has pictures only. For clips, use Wikimedia Commons.")
        results, more = _ov_search(terms, orient, page, owned)
    elif provider == "wikimedia":
        if kind != "video":
            raise StudioError("Wikimedia Commons is used for clips here; for pictures, use Openverse.")
        results, more = _wm_search(terms, orient, page, owned)
    elif provider == "pexels":
        results, more = _px_search(kind, terms, orient, page, owned)
    elif provider == "pixabay":
        results, more = _pb_search(kind, terms, orient, page, owned)
    else:
        raise StudioError(f"Unknown source '{provider}'.")
    seen: set[str] = set()
    unique = [r for r in results if not (r["id"] in seen or seen.add(r["id"]))]
    return {"provider": provider, "kind": kind, "category": category, "terms": list(terms), "page": page,
            "has_more": more, "results": unique}


def download_media(config: AppConfig, provider: str, kind: str, item_id: str, category: str) -> tuple[bool, str, int | None]:
    """Download one search result into the library (stored once, licence re-read from the provider)."""
    if not _ID_RE.match(item_id or ""):
        raise StudioError("That isn't a valid item id.")
    if category not in MEDIA_CATEGORIES:
        raise StudioError(f"Unknown category '{category}'.")
    if kind not in {"image", "video"}:
        raise StudioError("Choose pictures or clips.")
    existing = find_existing_media(config.db_path, provider=provider, external_id=item_id)
    if existing is not None:
        return False, f"Already in the library as \"{existing['title']}\".", existing["id"]
    if provider == "openverse":
        if kind != "image":
            raise StudioError("Openverse has pictures only.")
        result = _ov_download(config, item_id, category)
    elif provider == "wikimedia":
        if kind != "video":
            raise StudioError("Wikimedia Commons is used for clips only.")
        result = _wm_download(config, item_id, category)
    elif provider == "pexels":
        result = _px_download(config, kind, item_id, category)
    elif provider == "pixabay":
        result = _pb_download(config, kind, item_id, category)
    else:
        raise StudioError(f"Unknown source '{provider}'.")
    logger.info("Media download", extra={"context": {"provider": provider, "kind": kind, "id": item_id, "ok": result[0]}})
    return result
