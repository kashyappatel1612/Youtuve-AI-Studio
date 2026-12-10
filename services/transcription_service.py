"""External narration transcription into timestamped SRT subtitles."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from config.settings import AppConfig
from core.exceptions import StudioError

OPENAI_TRANSCRIPT_URL = "https://api.openai.com/v1/audio/transcriptions"


@dataclass(frozen=True)
class TranscriptionResult:
    """A normalized transcript returned by a supported transcription provider."""

    text: str
    srt_text: str
    duration_seconds: float
    provider: str
    model: str


def _srt_timestamp(seconds: float) -> str:
    millis = max(0, int(round(float(seconds) * 1000)))
    hours, remainder = divmod(millis, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, ms = divmod(remainder, 1_000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def _segments_to_srt(segments: list[dict[str, Any]]) -> str:
    rows: list[str] = []
    for index, segment in enumerate(segments, start=1):
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        start = float(segment.get("start") or 0.0)
        end = float(segment.get("end") or start + 0.1)
        if end <= start:
            end = start + 0.1
        rows.extend([str(index), f"{_srt_timestamp(start)} --> {_srt_timestamp(end)}", text, ""])
    return "\n".join(rows).strip() + ("\n" if rows else "")


def transcribe_mp3_to_srt(
    config: AppConfig,
    mp3_path: Path,
    language: str = "",
) -> TranscriptionResult:
    """Transcribe an MP3 through OpenAI and return its timed SRT subtitles.

    `whisper-1` is used by default because it returns segment timestamps. Override
    it with OPENAI_TRANSCRIPTION_MODEL only when the selected model supports
    `verbose_json` segment output.
    """
    if not mp3_path.exists() or mp3_path.stat().st_size == 0:
        raise StudioError("The uploaded MP3 is missing or empty.")

    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise StudioError(
            "MP3 transcription needs OPENAI_API_KEY. Add it to .env, then retry the import."
        )

    model = os.getenv("OPENAI_TRANSCRIPTION_MODEL", "whisper-1").strip() or "whisper-1"
    data: list[tuple[str, str]] = [
        ("model", model),
        ("response_format", "verbose_json"),
        ("timestamp_granularities[]", "segment"),
    ]
    if language.strip():
        data.append(("language", language.strip()))

    try:
        with mp3_path.open("rb") as audio_file:
            response = requests.post(
                OPENAI_TRANSCRIPT_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                data=data,
                files={"file": (mp3_path.name, audio_file, "audio/mpeg")},
                timeout=max(120, config.ai_request_timeout),
            )
    except requests.RequestException as exc:
        raise StudioError(f"Transcription request failed: {exc}") from exc

    if response.status_code >= 400:
        detail = (response.text or "OpenAI rejected the audio transcription request.")[:500]
        raise StudioError(f"Transcription failed ({response.status_code}): {detail}")

    try:
        payload = response.json()
    except ValueError as exc:
        raise StudioError("Transcription service returned invalid JSON.") from exc

    segments = payload.get("segments") or []
    if not isinstance(segments, list):
        segments = []
    srt_text = _segments_to_srt([item for item in segments if isinstance(item, dict)])
    transcript = str(payload.get("text") or "").strip()
    if not transcript or not srt_text:
        raise StudioError(
            "Transcription returned no timestamped segments. Use whisper-1 or a model that supports verbose_json segments."
        )

    duration = float(payload.get("duration") or max(float(item.get("end") or 0) for item in segments))
    return TranscriptionResult(
        text=transcript,
        srt_text=srt_text,
        duration_seconds=max(0.0, duration),
        provider="openai",
        model=model,
    )
