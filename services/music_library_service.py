"""Channel-wide background music library with licence checks, and voice + music mixing with ducking.

Tracks are stored as media_assets rows with no video (idea_id NULL, asset_type "music"), so the same
licence vocabulary as images applies, plus stricter music rules:
  * Creative Commons must be a commercial-use, remixable licence (CC0 / CC BY / CC BY-SA) with credit text;
    NC (non-commercial) and ND (no derivatives) are refused: a monetised channel is commercial use and
    putting music under narration is a derivative.
  * Royalty-Free / Licensed / Authorized tracks need a source (URL, licence ID or receipt reference).
Nothing here downloads music: you add files you already have the rights to (e.g. YouTube Audio Library).
"""

from __future__ import annotations

import hashlib
import json
import wave
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError
from core.logger import get_logger
from core.models import MediaAsset
from core.validators import ALL_AUTHORIZED_LICENSE_STATUSES

logger = get_logger("music_library")

MIX_RATE = 44_100
CC_VARIANTS: tuple[str, ...] = ("CC0", "CC BY", "CC BY-SA", "CC BY-NC", "CC BY-ND", "CC BY-NC-SA", "CC BY-NC-ND")
ALLOWED_CC = {"CC0", "CC BY", "CC BY-SA"}
DUCK_GAIN = 0.35  # music level while the narrator speaks, relative to the chosen volume
MAX_MUSIC_BYTES = 40 * 1024 * 1024


def music_dir(config: AppConfig) -> Path:
    path = config.content_dir / "music"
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


def _row_to_track(row: MediaAsset) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    try:
        meta = json.loads(row.rights_notes or "{}")
        if not isinstance(meta, dict):
            meta = {}
    except json.JSONDecodeError:
        meta = {}
    track = {
        "id": int(row.id),
        "file_path": str(row.file_path),
        "title": meta.get("title") or Path(str(row.file_path)).stem,
        "mood": meta.get("mood", ""),
        "cc_variant": meta.get("cc_variant", ""),
        "license_status": row.license_status,
        "license_source": row.license_source,
        "attribution_text": row.attribution_text,
        "duration_seconds": row.duration_seconds,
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
            select(MediaAsset).where(MediaAsset.idea_id.is_(None), MediaAsset.asset_type == "music").order_by(MediaAsset.id)
        ).all()
        return [_row_to_track(r) for r in rows]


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
) -> tuple[bool, str, int | None]:
    """Validate the licence and the audio, then add the track to the library."""
    suffix = Path(filename).suffix.lower()
    if suffix not in {".mp3", ".wav", ".m4a", ".ogg"}:
        return False, "Use an MP3, WAV, M4A or OGG file.", None
    if not data or len(data) > MAX_MUSIC_BYTES:
        return False, "The file is empty or larger than 40 MB.", None
    problems = license_problems(license_status, license_source, attribution_text, cc_variant)
    if problems:
        return False, "Not added: " + " ".join(problems), None
    digest = hashlib.sha256(data).hexdigest()
    with db.session_scope(config.db_path) as session:
        existing = session.scalars(
            select(MediaAsset).where(
                MediaAsset.idea_id.is_(None), MediaAsset.asset_type == "music", MediaAsset.sha256 == digest
            )
        ).first()
        if existing is not None:
            return False, f"This file is already in the library as \"{_row_to_track(existing)['title']}\".", None
    dest = music_dir(config) / f"{digest[:12]}{suffix}"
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
    with db.session_scope(config.db_path) as session:
        row = MediaAsset(
            idea_id=None,
            asset_type="music",
            file_path=str(dest),
            license_status=license_status,
            license_source=license_source.strip()[:250],
            rights_notes=json.dumps({"title": title.strip()[:120] or Path(filename).stem, "mood": mood.strip()[:40],
                                     "cc_variant": cc_variant}, ensure_ascii=False),
            duration_seconds=duration,
            sha256=digest,
            provider="music_library",
            attribution_text=attribution_text.strip(),
        )
        session.add(row)
        session.flush()
        track_id = int(row.id)
    db.log_activity(config.db_path, "Music Library", "Track Added", f"#{track_id} {title} ({license_status} {cc_variant})")
    return True, f"Added \"{title or filename}\" ({duration:.0f}s) to the music library.", track_id


def remove_music_track(config: AppConfig, track_id: int) -> bool:
    with db.session_scope(config.db_path) as session:
        row = session.get(MediaAsset, int(track_id))
        if row is None or row.idea_id is not None or row.asset_type != "music":
            return False
        path = Path(str(row.file_path))
        session.delete(row)
    path.unlink(missing_ok=True)
    return True


def usable_tracks(db_path: Path) -> list[dict[str, Any]]:
    return [t for t in list_music_tracks(db_path) if not t["problems"]]


def pick_track_for_idea(db_path: Path, idea: dict[str, Any], mood: str = "") -> dict[str, Any] | None:
    """A licence-clean track, preferring the requested mood; varies by video so uploads don't all sound alike."""
    tracks = usable_tracks(db_path)
    if mood:
        tracks = [t for t in tracks if t["mood"].lower() == mood.lower()] or tracks
    if not tracks:
        return None
    return tracks[int(idea.get("id") or 0) % len(tracks)]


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
