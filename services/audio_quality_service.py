"""Measure a voiceover (length, loudness, silences, clipping) and check its subtitles line up with it.

Works with PyAV + numpy only, so it runs on machines where ffmpeg.exe / ffprobe.exe are blocked.
"""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

ANALYSIS_RATE = 16_000
WINDOW_SEC = 0.05
SILENCE_DB = -45.0  # a 50 ms window quieter than this counts as silence
LONG_SILENCE_SEC = 2.0
NEAR_SILENT_DB = -40.0  # whole-file loudness below this means the audio is basically empty


@dataclass
class VoiceoverCheck:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


def load_mono_samples(audio_path: Path, rate: int = ANALYSIS_RATE) -> np.ndarray:
    """Decode any audio file to mono float32 samples in [-1, 1] at ``rate``."""
    av = importlib.import_module("av")
    resampler = av.AudioResampler(format="flt", layout="mono", rate=rate)
    chunks: list[np.ndarray] = []
    with av.open(str(audio_path), mode="r") as container:
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32)


def _db(value: float) -> float:
    return float(20 * np.log10(max(value, 1e-9)))


def analyze_samples(samples: np.ndarray, rate: int = ANALYSIS_RATE) -> dict[str, Any]:
    duration = len(samples) / rate if rate else 0.0
    if len(samples) == 0:
        return {"duration_sec": 0.0, "rms_db": -120.0, "peak": 0.0, "clipped_ratio": 0.0,
                "longest_silence_sec": 0.0, "long_silences": 0, "speech_ratio": 0.0}
    win = max(1, int(rate * WINDOW_SEC))
    usable = len(samples) - len(samples) % win
    frames = samples[:usable].reshape(-1, win) if usable else samples.reshape(1, -1)
    win_rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    silent = 20 * np.log10(np.maximum(win_rms, 1e-9)) < SILENCE_DB

    # Silent runs, ignoring the lead-in and tail (TTS adds a little padding at both ends).
    runs: list[float] = []
    current = 0
    for is_silent in silent:
        if is_silent:
            current += 1
        elif current:
            runs.append(current * WINDOW_SEC)
            current = 0
    inner_runs = runs[1:] if silent[0] and runs else runs
    longest = max(inner_runs) if inner_runs else 0.0
    return {
        "duration_sec": round(duration, 2),
        "rms_db": round(_db(float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))), 1),
        "peak": round(float(np.max(np.abs(samples))), 3),
        "clipped_ratio": round(float(np.mean(np.abs(samples) >= 0.99)), 5),
        "longest_silence_sec": round(longest, 2),
        "long_silences": int(sum(1 for r in inner_runs if r >= LONG_SILENCE_SEC)),
        "speech_ratio": round(float(1 - np.mean(silent)), 2),
    }


def _srt_end_seconds(srt_path: Path) -> tuple[int, float]:
    from services.video_production_service import parse_srt_cues

    cues = parse_srt_cues(srt_path)
    return len(cues), (float(cues[-1]["end"]) if cues else 0.0)


def check_voiceover(
    audio_path: Path,
    srt_path: Path | None,
    spoken_word_count: int = 0,
    is_short: bool = False,
) -> VoiceoverCheck:
    """Errors mean the voiceover should not be used; warnings are worth fixing but not blocking."""
    errors: list[str] = []
    warnings: list[str] = []
    if not audio_path.exists() or audio_path.stat().st_size == 0:
        return VoiceoverCheck(False, [f"Voiceover file is missing or empty: {audio_path.name}"])
    try:
        metrics = analyze_samples(load_mono_samples(audio_path))
    except Exception as exc:  # noqa: BLE001 - undecodable audio is a hard failure
        return VoiceoverCheck(False, [f"Voiceover audio can't be decoded: {exc}"])

    dur = metrics["duration_sec"]
    if dur < 1.0:
        errors.append(f"Voiceover is only {dur:.1f}s long.")
    if metrics["rms_db"] < NEAR_SILENT_DB:
        errors.append(f"Voiceover is almost silent ({metrics['rms_db']} dB).")
    if metrics["clipped_ratio"] > 0.001:
        warnings.append("Some of the voiceover is clipping (distorted at full volume).")
    if metrics["long_silences"]:
        warnings.append(
            f"{metrics['long_silences']} pause(s) of {LONG_SILENCE_SEC:.0f}s+ (longest {metrics['longest_silence_sec']}s); "
            "viewers tend to swipe away during dead air."
        )

    if spoken_word_count and dur > 0:
        wpm = spoken_word_count / (dur / 60)
        metrics["words_per_minute"] = round(wpm)
        if wpm < 100:
            warnings.append(f"Speech is slow ({wpm:.0f} words/min); try a +10% speech rate.")
        elif wpm > 210:
            warnings.append(f"Speech is very fast ({wpm:.0f} words/min); try a slower speech rate.")
    if is_short and dur > 60:
        warnings.append(f"This Short's voiceover is {dur:.0f}s; under 60s keeps more viewers.")

    if srt_path is not None:
        if not srt_path.exists() or srt_path.stat().st_size == 0:
            errors.append("Subtitle (SRT) file is missing or empty.")
        else:
            cue_count, srt_end = _srt_end_seconds(srt_path)
            metrics["subtitle_cues"] = cue_count
            metrics["subtitle_end_sec"] = round(srt_end, 2)
            if cue_count == 0:
                errors.append("Subtitle file has no readable cues.")
            elif srt_end > dur + 1.0:
                errors.append(f"Subtitles run {srt_end - dur:.1f}s past the end of the audio (out of sync).")
            elif srt_end < dur - 3.0:
                errors.append(f"Subtitles stop {dur - srt_end:.1f}s before the audio ends (out of sync).")

    return VoiceoverCheck(passed=not errors, errors=errors, warnings=warnings, metrics=metrics)


def words_path_for(srt_path: Path) -> Path:
    """Where per-word timings for animated captions live, next to the SRT."""
    return srt_path.with_suffix(".words.json")


def load_word_timings(srt_path: Path | None) -> list[dict[str, Any]]:
    if srt_path is None:
        return []
    path = words_path_for(srt_path)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [w for w in data if isinstance(w, dict) and "w" in w and "s" in w and "e" in w]
