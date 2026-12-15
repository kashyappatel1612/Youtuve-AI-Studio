"""Channel-wide background music library with licence proof, categories and usage history,
and voice + music mixing with ducking.

Tracks live in ``library_assets`` (kind "music"), one row per file: the SHA-256 and the provider's track id
are unique, so nothing is stored twice. Licence rules for a monetised channel:
  * Creative Commons must allow commercial use and changes (CC0 / CC BY / CC BY-SA) and needs credit text;
    NC (non-commercial) and ND (no derivatives) are refused: putting music under narration is a derivative.
    Tracks found through the studio's search are limited further to CC0, CC BY and Public Domain.
  * Royalty-Free / Licensed / Authorized tracks need a source (URL, licence ID or receipt reference).
No licence makes a track immune to Content ID claims; the stored licence proof is what a dispute needs.
"""

from __future__ import annotations

import hashlib
import json
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import func, select

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.logger import get_logger
from core.models import AssetTag, AssetUsage, LibraryAsset
from core.validators import ALL_AUTHORIZED_LICENSE_STATUSES

logger = get_logger("music_library")

MIX_RATE = 44_100
CC_VARIANTS: tuple[str, ...] = ("CC0", "CC BY", "CC BY-SA", "CC BY-NC", "CC BY-ND", "CC BY-NC-SA", "CC BY-NC-ND")
ALLOWED_CC = {"CC0", "CC BY", "CC BY-SA"}
DUCK_GAIN = 0.35  # music level while the narrator speaks, relative to the chosen volume
MAX_MUSIC_BYTES = 40 * 1024 * 1024
AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".ogg"}

# key: (label, single search words for licensed catalogues, moods/topics that suit it)
MUSIC_CATEGORIES: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "cinematic": ("Cinematic / Inspirational", ("cinematic", "epic", "inspirational"), ("inspiring", "epic", "hopeful", "emotional")),
    "technology": ("Technology / Futuristic", ("technology", "electronic", "futuristic"), ("tech", "ai", "future", "digital", "science")),
    "motivational": ("Motivational", ("motivational", "uplifting"), ("motivation", "success", "energetic", "upbeat")),
    "documentary": ("Documentary / Storytelling", ("documentary", "storytelling"), ("story", "history", "explainer", "education")),
    "suspense": ("Suspense / Mystery", ("mystery", "suspense", "dark"), ("mystery", "dark", "tension", "crime")),
    "corporate": ("Corporate / Professional", ("corporate", "business"), ("business", "finance", "career", "professional")),
    "ambient": ("Relaxing / Ambient", ("ambient", "relaxing", "calm"), ("calm", "nature", "relaxing", "chill")),
}
UNCATEGORISED = "uncategorised"


def category_label(key: str) -> str:
    return MUSIC_CATEGORIES.get(key, ("Uncategorised", "", ()))[0]


def library_root(config: AppConfig) -> Path:
    return config.content_dir / "library"


def music_dir(config: AppConfig, category: str = "") -> Path:
    path = library_root(config) / "music" / (category if category in MUSIC_CATEGORIES else UNCATEGORISED)
    path.mkdir(parents=True, exist_ok=True)
    return path


def licences_dir(config: AppConfig) -> Path:
    path = library_root(config) / "licences"
    path.mkdir(parents=True, exist_ok=True)
    return path


def license_problems(
    license_status: str, license_source: str, attribution_text: str, cc_variant: str = ""
) -> list[str]:
    """Reasons this track can't be used on a monetised channel (empty list = OK)."""
    problems: list[str] = []
    if license_status not in ALL_AUTHORIZED_LICENSE_STATUSES:
        problems.append(f"Licence '{license_status or 'unknown'}' is not an accepted licence.")
        return problems
    if license_status in {"Creative Commons", "Creative Commons Attributed"}:
        if cc_variant not in CC_VARIANTS:
            problems.append("Say which Creative Commons licence it is (for example CC BY).")
        elif cc_variant not in ALLOWED_CC:
            problems.append(
                f"{cc_variant} does not allow use on a monetised channel or under narration "
                "(NC = non-commercial, ND = no changes). Use CC0, CC BY or CC BY-SA."
            )
        if cc_variant != "CC0" and not attribution_text.strip():
            problems.append("Creative Commons music needs credit text for the video description.")
    if license_status in {"Royalty-Free", "Royalty-Free Licensed", "Licensed / Purchased", "Authorized Stock",
                          "Authorized Permission"} and not license_source.strip():
        problems.append("Add where the licence comes from (URL, licence ID or receipt).")
    return problems


def _decode_stereo(path: Path, rate: int = MIX_RATE) -> np.ndarray:
    """Decode audio to float32 array shaped (samples, 2)."""
    import av

    resampler = av.AudioResampler(format="flt", layout="stereo", rate=rate)
    chunks: list[np.ndarray] = []
    with av.open(str(path)) as container:
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1, 2))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1, 2))
    if not chunks:
        return np.zeros((0, 2), dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _row_to_track(row: LibraryAsset, usage: tuple[int, datetime | None] = (0, None), tags: list[str] | None = None) -> dict[str, Any]:
    track = {
        "id": int(row.id),
        "file_path": str(row.file_path),
        "title": row.title or Path(str(row.file_path)).stem,
        "creator": row.creator,
        "category": row.category or UNCATEGORISED,
        "category_label": category_label(row.category),
        "mood": row.mood,
        "cc_variant": row.license_variant,
        "license_status": row.license_status,
        "license_source": row.license_source,
        "license_url": row.license_url,
        "source_url": row.source_url,
        "attribution_text": row.attribution_text,
        "provider": row.provider,
        "external_id": row.external_id,
        "duration_seconds": row.duration_seconds,
        "file_size": row.file_size,
        "favourite": bool(row.favourite),
        "has_license_proof": bool(row.license_proof_path) and Path(str(row.license_proof_path)).exists(),
        "license_proof_path": str(row.license_proof_path or ""),
        "downloaded_at": _iso(row.downloaded_at),
        "usage_count": int(usage[0]),
        "last_used_at": _iso(usage[1]),
        "tags": tags or [],
    }
    track["problems"] = license_problems(
        track["license_status"], track["license_source"], track["attribution_text"], track["cc_variant"]
    )
    if not Path(track["file_path"]).exists():
        track["problems"].append("File is missing on disk.")
    return track


def list_music_tracks(db_path: Path) -> list[dict[str, Any]]:
    with db.session_scope(db_path) as session:
        rows = session.scalars(
            select(LibraryAsset).where(LibraryAsset.kind == "music").order_by(LibraryAsset.category, LibraryAsset.id)
        ).all()
        usage = {
            int(a): (int(n), last)
            for a, n, last in session.execute(
                select(AssetUsage.asset_id, func.count(AssetUsage.id), func.max(AssetUsage.used_at)).group_by(AssetUsage.asset_id)
            ).all()
        }
        tags: dict[int, list[str]] = {}
        for asset_id, tag in session.execute(select(AssetTag.asset_id, AssetTag.tag).order_by(AssetTag.tag)).all():
            tags.setdefault(int(asset_id), []).append(tag)
        return [_row_to_track(r, usage.get(int(r.id), (0, None)), tags.get(int(r.id))) for r in rows]


def get_music_track(db_path: Path, track_id: int) -> dict[str, Any] | None:
    return next((t for t in list_music_tracks(db_path) if t["id"] == int(track_id)), None)


def find_existing(db_path: Path, sha256: str = "", provider: str = "", external_id: str = "") -> dict[str, Any] | None:
    """The library track with this file hash, or this provider's track id."""
    with db.session_scope(db_path) as session:
        query = select(LibraryAsset).where(LibraryAsset.kind == "music")
        if sha256:
            row = session.scalars(query.where(LibraryAsset.sha256 == sha256)).first()
            if row is not None:
                return _row_to_track(row)
        if provider and external_id:
            row = session.scalars(
                query.where(LibraryAsset.provider == provider, LibraryAsset.external_id == external_id)
            ).first()
            if row is not None:
                return _row_to_track(row)
    return None


def write_license_proof(config: AppConfig, sha256: str, record: dict[str, Any]) -> Path:
    """Save what the licence looked like at download time (source record, licence URL, file hash)."""
    path = licences_dir(config) / f"music_{sha256[:16]}.json"
    payload = {"saved_at": datetime.now(timezone.utc).isoformat(), "sha256": sha256, **record}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def add_music_track(
    config: AppConfig,
    filename: str,
    data: bytes,
    title: str,
    license_status: str,
    license_source: str = "",
    attribution_text: str = "",
    cc_variant: str = "",
    mood: str = "",
    category: str = "",
    creator: str = "",
    provider: str = "manual_upload",
    external_id: str = "",
    source_url: str = "",
    license_url: str = "",
    proof: dict[str, Any] | None = None,
    tags: list[str] | None = None,
) -> tuple[bool, str, int | None]:
    """Validate the licence and the audio, then add the track to the library (stored once, by file hash)."""
    suffix = Path(filename).suffix.lower()
    if suffix not in AUDIO_SUFFIXES:
        return False, "Use an MP3, WAV, M4A or OGG file.", None
    if not data or len(data) > MAX_MUSIC_BYTES:
        return False, "The file is empty or larger than 40 MB.", None
    if category and category not in MUSIC_CATEGORIES:
        return False, f"Unknown music category '{category}'.", None
    problems = license_problems(license_status, license_source, attribution_text, cc_variant)
    if problems:
        return False, "Not added: " + " ".join(problems), None
    digest = hashlib.sha256(data).hexdigest()
    existing = find_existing(config.db_path, sha256=digest, provider=provider if external_id else "", external_id=external_id)
    if existing is not None:
        return False, f"This track is already in the library as \"{existing['title']}\".", existing["id"]
    dest = music_dir(config, category) / f"{digest[:12]}{suffix}"
    dest.write_bytes(data)
    try:
        audio = _decode_stereo(dest)
    except Exception as exc:  # noqa: BLE001
        dest.unlink(missing_ok=True)
        return False, f"The file can't be read as audio: {exc}", None
    duration = round(len(audio) / MIX_RATE, 2)
    if duration < 5:
        dest.unlink(missing_ok=True)
        return False, "Track is shorter than 5 seconds.", None
    title = title.strip()[:200] or Path(filename).stem
    proof_record = {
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
        "duration_seconds": duration,
        **({"source_record": proof} if proof else {}),
    }
    proof_path = write_license_proof(config, digest, proof_record)
    with db.session_scope(config.db_path) as session:
        row = LibraryAsset(
            kind="music",
            category=category if category in MUSIC_CATEGORIES else "",
            title=title,
            creator=creator.strip()[:200],
            mood=mood.strip()[:60],
            file_path=str(dest),
            sha256=digest,
            file_size=len(data),
            duration_seconds=duration,
            provider=provider[:40],
            external_id=external_id[:120],
            source_url=source_url[:500],
            license_status=license_status,
            license_variant=cc_variant[:30],
            license_url=license_url[:300],
            license_source=license_source.strip()[:250],
            attribution_text=attribution_text.strip(),
            license_proof_path=str(proof_path),
        )
        session.add(row)
        session.flush()
        track_id = int(row.id)
        for tag in sorted({t.strip().lower()[:60] for t in (tags or []) if t.strip()})[:20]:
            session.add(AssetTag(asset_id=track_id, tag=tag))
    db.log_activity(
        config.db_path, "Music Library", "Track Added",
        f"#{track_id} {title} ({license_status} {cc_variant}, {provider})",
    )
    return True, f"Added \"{title}\" ({duration:.0f}s) to the music library.", track_id


def update_music_track(
    config: AppConfig,
    track_id: int,
    *,
    category: str | None = None,
    title: str | None = None,
    mood: str | None = None,
    favourite: bool | None = None,
) -> dict[str, Any] | None:
    """Edit library details. A new category moves the file into that category's folder."""
    if category is not None and category not in MUSIC_CATEGORIES and category not in {"", UNCATEGORISED}:
        raise StudioError(f"Unknown music category '{category}'.")
    with db.session_scope(config.db_path) as session:
        row = session.get(LibraryAsset, int(track_id))
        if row is None or row.kind != "music":
            return None
        if title is not None and title.strip():
            row.title = title.strip()[:200]
        if mood is not None:
            row.mood = mood.strip()[:60]
        if favourite is not None:
            row.favourite = 1 if favourite else 0
        if category is not None:
            new_cat = "" if category == UNCATEGORISED else category
            if new_cat != row.category:
                old = Path(str(row.file_path))
                if old.exists():
                    new = music_dir(config, new_cat) / old.name
                    if new != old:
                        old.replace(new)
                        row.file_path = str(new)
                row.category = new_cat
    return get_music_track(config.db_path, track_id)


def remove_music_track(config: AppConfig, track_id: int) -> bool:
    """Delete the track, its file and its licence proof. Videos already rendered keep their own mixed audio."""
    with db.session_scope(config.db_path) as session:
        row = session.get(LibraryAsset, int(track_id))
        if row is None or row.kind != "music":
            return False
        path = Path(str(row.file_path))
        proof = Path(str(row.license_proof_path)) if row.license_proof_path else None
        title = row.title
        session.delete(row)
    path.unlink(missing_ok=True)
    if proof is not None:
        proof.unlink(missing_ok=True)
    db.log_activity(config.db_path, "Music Library", "Track Removed", f"#{track_id} {title}")
    return True


def usable_tracks(db_path: Path) -> list[dict[str, Any]]:
    return [t for t in list_music_tracks(db_path) if not t["problems"]]


def pick_track_for_idea(
    db_path: Path, idea: dict[str, Any], mood: str = "", category: str = ""
) -> dict[str, Any] | None:
    """A licence-clean track: the requested category (then mood) first, and among those the one used least
    recently, so uploads don't all share one track. Ties are broken by video id so the choice is stable."""
    tracks = usable_tracks(db_path)
    if category:
        tracks = [t for t in tracks if t["category"] == category] or tracks
    if mood:
        tracks = [t for t in tracks if t["mood"].lower() == mood.lower()] or tracks
    if not tracks:
        return None
    oldest = min((t["last_used_at"] or "") for t in tracks)
    candidates = [t for t in tracks if (t["last_used_at"] or "") == oldest]
    return candidates[int(idea.get("id") or 0) % len(candidates)]


def record_music_usage(db_path: Path, music_path: str, idea_id: int | None) -> bool:
    """Note that the library track at ``music_path`` went into a video (once per video)."""
    track = track_for_path(db_path, music_path)
    if track is None:
        return False
    with db.session_scope(db_path) as session:
        if idea_id is not None:
            seen = session.scalars(
                select(AssetUsage).where(AssetUsage.asset_id == track["id"], AssetUsage.idea_id == int(idea_id))
            ).first()
            if seen is not None:
                seen.used_at = datetime.now(timezone.utc)
                return True
        session.add(AssetUsage(asset_id=track["id"], idea_id=idea_id, role="music"))
    return True


def music_usage(db_path: Path, track_id: int) -> list[dict[str, Any]]:
    """Videos that used this track, newest first."""
    with db.session_scope(db_path) as session:
        rows = session.scalars(
            select(AssetUsage).where(AssetUsage.asset_id == int(track_id)).order_by(AssetUsage.used_at.desc())
        ).all()
        return [{"idea_id": r.idea_id, "used_at": _iso(r.used_at), "role": r.role} for r in rows]


def track_for_path(db_path: Path, music_path: str) -> dict[str, Any] | None:
    if not music_path:
        return None
    target = Path(music_path).resolve()
    for track in list_music_tracks(db_path):
        if Path(track["file_path"]).resolve() == target:
            return track
    return None


def music_license_check(db_path: Path, idea: dict[str, Any], music_path: str) -> list[str]:
    """Problems with using ``music_path`` in this video: it must be a licence-clean library track or a
    music asset attached to the video with an accepted licence."""
    if not music_path:
        return []
    track = track_for_path(db_path, music_path)
    if track is not None:
        return [f"Music \"{track['title']}\": {p}" for p in track["problems"]]
    target = Path(music_path).resolve()
    for asset in idea.get("media_assets") or []:
        if asset.get("asset_type") == "music" and Path(str(asset.get("file_path") or "")).resolve() == target:
            if asset.get("license_status") in ALL_AUTHORIZED_LICENSE_STATUSES:
                return []
            return [f"Music '{target.name}' has licence '{asset.get('license_status')}', which is not accepted."]
    return [f"Music '{target.name}' is not in the music library or attached with a licence, so its rights can't be checked."]


def music_credit_line(track: dict[str, Any] | None) -> str:
    if not track:
        return ""
    if track.get("attribution_text"):
        return f"Music: {track['attribution_text']}"
    return ""


def _envelope(voice: np.ndarray, rate: int, window_sec: float = 0.05) -> np.ndarray:
    """Per-sample 0..1 'voice is speaking' curve, smoothed so ducking doesn't pump."""
    mono = np.abs(voice).mean(axis=1) if voice.ndim == 2 else np.abs(voice)
    win = max(1, int(rate * window_sec))
    n = int(np.ceil(len(mono) / win))
    padded = np.zeros(n * win, dtype=np.float32)
    padded[: len(mono)] = mono
    rms = np.sqrt(np.mean(padded.reshape(n, win) ** 2, axis=1))
    speaking = (20 * np.log10(np.maximum(rms, 1e-9)) > -40).astype(np.float32)
    # Hold speech for 0.3 s and smooth edges over ~0.2 s.
    hold = max(1, int(0.3 / window_sec))
    held = np.convolve(speaking, np.ones(hold), mode="same") > 0
    kernel = np.ones(max(1, int(0.2 / window_sec)), dtype=np.float32)
    smooth = np.convolve(held.astype(np.float32), kernel / kernel.sum(), mode="same")
    return np.repeat(smooth, win)[: len(mono)]


def mix_voice_with_music(
    voice_path: Path,
    music_path: Path,
    out_path: Path,
    music_volume: float = 0.15,
    duck: bool = True,
) -> Path:
    """Write a 16-bit WAV with the narration over looping music, ducked under speech, faded in/out (same length as the voice)."""
    voice = _decode_stereo(voice_path)
    music = _decode_stereo(music_path)
    if len(voice) == 0:
        raise StudioError("Voiceover has no audio to mix.")
    if len(music) == 0:
        raise StudioError("Music track has no audio.")
    # The mix is exactly as long as the narration, so the soundtrack never outlasts the picture.
    total = len(voice)
    reps = int(np.ceil(total / len(music)))
    bed = np.tile(music, (reps, 1))[:total]
    gain = np.full(total, float(max(0.0, min(1.0, music_volume))), dtype=np.float32)
    if duck:
        env = np.zeros(total, dtype=np.float32)
        env[: len(voice)] = _envelope(voice, MIX_RATE)
        gain *= 1.0 - (1.0 - DUCK_GAIN) * env
    fade_in = min(total, int(1.0 * MIX_RATE))
    fade_out = min(total, int(2.0 * MIX_RATE))
    gain[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
    gain[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)
    mixed = bed * gain[:, None]
    mixed[: len(voice)] += voice
    peak = float(np.max(np.abs(mixed))) or 1.0
    if peak > 0.98:
        mixed *= 0.98 / peak
    pcm = (mixed * 32767).astype(np.int16)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(MIX_RATE)
        wav.writeframes(pcm.tobytes())
    return out_path
