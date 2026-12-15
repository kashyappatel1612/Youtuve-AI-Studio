"""Quality checks on a finished render, before the video counts as rendered (Phase 6).

Each check is PASS, WARN or FAIL with what was found and how to fix it. Any FAIL means the video is not
marked as rendered and is not sent to Gate 2; WARNs are shown but don't block.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import numpy as np

from core.validators import ALL_AUTHORIZED_LICENSE_STATUSES

BLACK_MEAN = 18.0  # 0-255 luma; near-black, flat (a dark photo still has texture, so std rules it out)
BLACK_STD = 6.0
SAMPLE_EVERY_SEC = 0.5
EDGE_SKIP_SEC = (0.5, 1.0)  # the intentional fade-in / fade-out
LOUDNESS_TOLERANCE = 1.5


def _check(key: str, label: str, status: str, details: str, fix: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "status": status, "details": details, "fix": fix}


def probe_video(path: Path) -> dict[str, Any]:
    """Size, durations and sampled frame brightness of an MP4 (decoded once, a frame every 0.5 s)."""
    import av

    info: dict[str, Any] = {"width": 0, "height": 0, "video_sec": 0.0, "audio_sec": 0.0, "samples": [], "audio_peak": 0.0,
                            "audio_tail_rms_db": None, "clipped": 0}
    with av.open(str(path)) as c:
        if not c.streams.video:
            return info
        vs = c.streams.video[0]
        info["width"], info["height"] = vs.codec_context.width, vs.codec_context.height
        tb = float(vs.time_base or 0)
        next_t = 0.0
        last_t = 0.0
        last_frame = None
        sampled_last = False
        for frame in c.decode(vs):
            t = float(frame.pts or 0) * tb
            last_t, last_frame, sampled_last = t, frame, False
            if t + 1e-6 >= next_t:
                luma = frame.to_ndarray(format="gray").astype(np.float32)
                info["samples"].append((round(t, 2), float(luma.mean()), float(luma.std())))
                next_t += SAMPLE_EVERY_SEC
                sampled_last = True
        if last_frame is not None and not sampled_last:  # always look at the very last frame (the ending)
            luma = last_frame.to_ndarray(format="gray").astype(np.float32)
            info["samples"].append((round(last_t, 2), float(luma.mean()), float(luma.std())))
        rate = float(vs.average_rate or 24)
        info["video_sec"] = round(last_t + 1 / rate, 3)
    with av.open(str(path)) as c:
        if c.streams.audio:
            chunks = []
            sr = c.streams.audio[0].codec_context.sample_rate or 44100
            for frame in c.decode(audio=0):
                arr = frame.to_ndarray()
                chunks.append(np.abs(arr).max(axis=0) if arr.ndim == 2 and arr.shape[0] <= 8 else np.abs(arr).ravel())
            if chunks:
                flat = np.concatenate(chunks).astype(np.float32)
                info["audio_sec"] = round(len(flat) / sr, 3)
                info["audio_peak"] = float(flat.max())
                info["clipped"] = int((flat >= 0.999).sum())
                tail = flat[-int(0.25 * sr):]
                rms = float(np.sqrt((tail ** 2).mean())) if len(tail) else 0.0
                info["audio_tail_rms_db"] = round(20 * np.log10(rms), 1) if rms > 0 else -120.0
    return info


def _file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_render(
    final_path: Path,
    *,
    scenes: list[dict[str, Any]],
    expected_size: tuple[int, int],
    voice_sec: float,
    captions: list[dict[str, Any]] | None = None,
    audio_report: dict[str, Any] | None = None,
    licensed_rows: list[dict[str, Any]] | None = None,
    low_res: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run every check and return {"passed", "fails", "warns", "checks"}."""
    checks: list[dict[str, Any]] = []
    if not final_path.exists():
        checks.append(_check("file", "Video file", "FAIL", "No MP4 was written.", "Create the video again."))
        return _summary(checks)
    info = probe_video(final_path)

    # 1. Every scene has a licensed file that exists
    rows = {int(r.get("scene_number") or 0): r for r in licensed_rows or []}
    missing, unlicensed, cards = [], [], []
    for sc in scenes:
        n = int(sc.get("scene_number") or 0)
        path = Path(str(sc.get("asset_path") or ""))
        if not path.is_file():
            missing.append(n)
            continue
        status = str((rows.get(n) or {}).get("license_status") or sc.get("license_status") or "")
        if status not in ALL_AUTHORIZED_LICENSE_STATUSES:
            unlicensed.append(n)
        if sc.get("provider") == "studio_card":
            cards.append(n)
    if missing or unlicensed:
        detail = "; ".join(x for x in (
            f"missing file in scene {', '.join(map(str, missing))}" if missing else "",
            f"no accepted licence in scene {', '.join(map(str, unlicensed))}" if unlicensed else "",
        ) if x)
        checks.append(_check("licences", "Licensed visuals", "FAIL", detail.capitalize() + ".",
                             "Pick a library item or use your own file with its licence for those scenes."))
    else:
        checks.append(_check("licences", "Licensed visuals", "WARN" if cards else "PASS",
                             f"All {len(scenes)} scenes have a licensed file."
                             + (f" Scene {', '.join(map(str, cards))} {'is a text slide' if len(cards) == 1 else 'are text slides'}." if cards else ""),
                             "Replace text slides with real pictures for a better video." if cards else ""))

    # 2. No repeated visuals
    seen: dict[str, int] = {}
    repeats = []
    for sc in scenes:
        if sc.get("provider") == "studio_card":
            continue
        path = Path(str(sc.get("asset_path") or ""))
        key = f"lib{sc['library_asset_id']}" if sc.get("library_asset_id") else (_file_hash(path) if path.is_file() else "")
        if not key:
            continue
        if key in seen:
            repeats.append((seen[key], int(sc.get("scene_number") or 0)))
        else:
            seen[key] = int(sc.get("scene_number") or 0)
    checks.append(_check("repeats", "No repeated scenes", "FAIL" if repeats else "PASS",
                         ("Same picture in scenes " + ", ".join(f"{a} and {b}" for a, b in repeats) + ".") if repeats else "Every scene shows something different.",
                         "Give one of them another picture (Pick from library or New picture)." if repeats else ""))

    # 3. Size and shape
    want_w, want_h = expected_size
    if (info["width"], info["height"]) != (want_w, want_h):
        checks.append(_check("size", "Size and shape", "FAIL", f"The file is {info['width']}x{info['height']}, expected {want_w}x{want_h}.",
                             "Create the video again."))
    else:
        soft = [str(x["scene"]) for x in low_res or []]
        checks.append(_check("size", "Size and shape", "WARN" if soft else "PASS",
                             f"{want_w}x{want_h} ({'vertical' if want_h > want_w else 'wide'})."
                             + (f" Scene {', '.join(soft)} enlarged a lot and may look soft." if soft else ""),
                             "Use larger pictures for those scenes." if soft else ""))

    # 4. No black frames (outside the intended fade-in and fade-out)
    lo, hi = EDGE_SKIP_SEC[0], info["video_sec"] - EDGE_SKIP_SEC[1]
    black = [t for t, mean, std in info["samples"] if lo <= t <= hi and mean < BLACK_MEAN and std < BLACK_STD]
    runs, run = [], [black[0]] if black else []
    for a, b in zip(black, black[1:]):
        if b - a <= SAMPLE_EVERY_SEC + 0.05:
            run.append(b)
        else:
            runs.append(run)
            run = [b]
    if run:
        runs.append(run)
    long_runs = [r for r in runs if len(r) >= 2]  # 1 s or more
    checks.append(_check("black", "No black frames", "FAIL" if long_runs else ("WARN" if black else "PASS"),
                         (f"Black picture at {', '.join(f'{r[0]:.1f}s' for r in long_runs)}." if long_runs
                          else (f"A dark moment at {black[0]:.1f}s (a fade or a very dark picture)." if black else
                                f"Checked {len(info['samples'])} frames, one every {SAMPLE_EVERY_SEC:g} s.")),
                         "Check the scene at that time; replace its picture if it's missing or black." if long_runs else ""))

    # 5. Sound and picture cover the whole voiceover
    short_audio = info["audio_sec"] + 0.25 < voice_sec
    short_video = info["video_sec"] + 0.25 < voice_sec
    if short_audio or short_video:
        checks.append(_check("coverage", "Covers the whole voiceover", "FAIL",
                             f"Voiceover {voice_sec:.1f}s, video {info['video_sec']:.1f}s, sound {info['audio_sec']:.1f}s.",
                             "Create the video again; if it repeats, make the voiceover again."))
    else:
        checks.append(_check("coverage", "Covers the whole voiceover", "PASS",
                             f"Voiceover {voice_sec:.1f}s; video {info['video_sec']:.1f}s with sound {info['audio_sec']:.1f}s."))

    # 6. Captions inside the video
    if captions:
        last_end = max(float(c["end"]) for c in captions)
        first = min(float(c["start"]) for c in captions)
        spoken = sum(float(c["end"]) - float(c["start"]) for c in captions)
        status = "FAIL" if last_end > info["video_sec"] + 0.5 else ("WARN" if spoken < 0.5 * voice_sec else "PASS")
        checks.append(_check("captions", "Captions", status,
                             f"{len(captions)} caption lines from {first:.1f}s to {last_end:.1f}s.",
                             {"FAIL": "Captions run past the end: make the voiceover again so they match.",
                              "WARN": "Captions cover under half the voiceover; check the subtitle file.", "PASS": ""}[status]))
    else:
        checks.append(_check("captions", "Captions", "WARN", "No subtitle file, so no captions are burned in.",
                             "Make the voiceover again to get word-timed captions."))

    # 7. Loudness and clipping
    lufs = (audio_report or {}).get("loudness_lufs")
    peak = (audio_report or {}).get("true_peak_dbtp")
    if lufs is None:
        checks.append(_check("loudness", "Loudness", "WARN", "The soundtrack wasn't measured.", "Create the video again."))
    else:
        off = abs(float(lufs) - float((audio_report or {}).get("target_lufs") or -14.0))
        hot = peak is not None and float(peak) > -0.5
        status = "FAIL" if info["clipped"] > 0 else ("WARN" if off > LOUDNESS_TOLERANCE or hot else "PASS")
        checks.append(_check("loudness", "Loudness and clipping", status,
                             f"{lufs:.1f} LUFS, peak {peak:.1f} dBTP" + (f"; {info['clipped']} clipped samples in the file" if info["clipped"] else "") + ".",
                             {"FAIL": "Lower the voice or music volume and create again.",
                              "WARN": "The voice is very quiet or very loud; check the voiceover." if off > LOUDNESS_TOLERANCE else "Peaks are close to 0 dB; lower the music.",
                              "PASS": ""}[status]))

    # 8. Not an abrupt ending: picture and sound fade out
    tail_samples = [m for t, m, _ in info["samples"] if t >= info["video_sec"] - 0.6]
    mid = float(np.median([m for _, m, _ in info["samples"]])) if info["samples"] else 0.0
    picture_fades = bool(tail_samples) and tail_samples[-1] < max(12.0, 0.5 * mid)
    tail_db = info["audio_tail_rms_db"]
    sound_fades = tail_db is None or tail_db < -30
    checks.append(_check("ending", "Smooth ending", "PASS" if picture_fades and sound_fades else "WARN",
                         ("Picture fades out" if picture_fades else "Picture stops without fading")
                         + (" and the sound ends quietly." if sound_fades else f"; the sound is still at {tail_db:.0f} dB at the end."),
                         "" if picture_fades and sound_fades else "Create the video again with this version of the studio."))
    return _summary(checks, info)


def _summary(checks: list[dict[str, Any]], info: dict[str, Any] | None = None) -> dict[str, Any]:
    fails = [c for c in checks if c["status"] == "FAIL"]
    warns = [c for c in checks if c["status"] == "WARN"]
    return {
        "passed": not fails,
        "fails": len(fails),
        "warns": len(warns),
        "checks": checks,
        "probe": {k: v for k, v in (info or {}).items() if k != "samples"},
    }


def failure_message(report: dict[str, Any]) -> str:
    items = [f"{c['label']}: {c['details']} {c['fix']}".strip() for c in report["checks"] if c["status"] == "FAIL"]
    return "The video didn't pass its checks, so it isn't marked as rendered. " + " | ".join(items)
