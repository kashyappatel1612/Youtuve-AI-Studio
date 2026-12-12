"""Voiceover orchestration service wrapping TTS providers and SQLite persistence."""

from __future__ import annotations

import json
import time
import re
import shutil
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.exceptions import StudioError, TTSProviderError
from core.logger import get_logger
from core.validators import validate_pronunciation_map, validate_tts_rate
from services.project_service import invalidate_downstream_approvals
from services.audio_quality_service import check_voiceover
from services.tts_providers import (
    CURATED_VOICES,
    TTSProvider,
    TTSResult,
    extract_spoken_narration,
    get_tts_provider,
    voice_script_mismatch_warning,
)
from services.transcription_service import TranscriptionResult, transcribe_mp3_to_srt

logger = get_logger("voiceover_service")


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().lower()).strip("_")
    return slug[:40] or "video"


def import_and_transcribe_voiceover(
    config: AppConfig,
    idea: dict[str, Any],
    uploaded_mp3_path: Path,
    language: str = "",
) -> tuple[bool, str, TranscriptionResult | None]:
    """Store an external MP3, generate timed SRT, and attach both to a project."""
    try:
        slug = _slugify(idea.get("title", "project"))
        mp3_path = config.audio_dir / f"idea_{idea['id']}_{slug}_imported.mp3"
        srt_path = config.subtitles_dir / f"idea_{idea['id']}_{slug}_imported.srt"
        mp3_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(uploaded_mp3_path, mp3_path)
        result = transcribe_mp3_to_srt(config, mp3_path, language=language)
        srt_path.parent.mkdir(parents=True, exist_ok=True)
        srt_path.write_text(result.srt_text, encoding="utf-8")
        db.upsert_voiceover(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            provider=result.provider,
            voice_name="Imported MP3",
            language=language or "auto",
            audio_path=str(mp3_path),
            subtitle_path=str(srt_path),
            duration_seconds=result.duration_seconds,
            status="Imported MP3 + Transcribed SRT",
        )
        invalidate_downstream_approvals(
            config.db_path, int(idea["id"]), "Video Rendering", "External MP3/SRT imported"
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            stage="Voiceover",
            action="External MP3 Transcribed",
            details=f"{result.provider}/{result.model}; {result.duration_seconds:.1f}s",
        )
        return True, f"Imported {mp3_path.name} and generated timed subtitles {srt_path.name}.", result
    except (StudioError, OSError) as exc:
        return False, str(exc), None


def generate_project_voiceover(
    config: AppConfig,
    idea: dict[str, Any],
    voice_name: str,
    speech_rate: str = "+0%",
    pitch: str = "+0Hz",
    pronunciation_raw: str | dict[str, str] | None = None,
    direction_notes: str = "",
    narration_override: str | None = None,
    provider_override: str | None = None,
    provider_instance: TTSProvider | None = None,
) -> tuple[bool, str, TTSResult | None]:
    """Synthesize MP3 + SRT subtitles for a project's script and save to SQLite."""
    try:
        clean_rate = validate_tts_rate(speech_rate)
        pron_map = validate_pronunciation_map(pronunciation_raw)
        raw_script = narration_override if narration_override is not None else idea.get("script_draft", "")
        spoken_text = extract_spoken_narration(raw_script, scenes=idea.get("script_scenes"))
        if not spoken_text.strip():
            return False, "No script narration found. Draft or generate a script first.", None

        provider = provider_instance or get_tts_provider(config, provider_override=provider_override)
        slug = _slugify(idea.get("title", "project"))
        mp3_path = config.audio_dir / f"idea_{idea['id']}_{slug}.mp3"
        srt_path = config.subtitles_dir / f"idea_{idea['id']}_{slug}.srt"

        result = None
        last_exc: TTSProviderError | None = None
        for attempt in range(3):  # Edge TTS is a network service: retry short outages before giving up
            try:
                result = provider.synthesize(
                    text=spoken_text,
                    voice_name=voice_name,
                    speech_rate=clean_rate,
                    pitch=pitch,
                    pronunciation_map=pron_map,
                    output_mp3_path=mp3_path,
                    output_srt_path=srt_path,
                )
                break
            except TTSProviderError as exc:
                last_exc = exc
                logger.warning("Voiceover attempt %s failed: %s", attempt + 1, exc)
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
        if result is None:
            assert last_exc is not None
            raise TTSProviderError(f"Voiceover failed after 3 attempts: {last_exc}")

        is_short = str(idea.get("script_format", "")).startswith("Shorts")
        check = check_voiceover(
            Path(result.mp3_path), Path(result.srt_path), len(spoken_text.split()), is_short=is_short
        )
        if check.metrics.get("duration_sec"):
            result.duration_seconds = float(check.metrics["duration_sec"])
        if not check.passed:
            db.log_activity(
                db_path=config.db_path,
                idea_id=int(idea["id"]),
                stage="Voiceover",
                action="Voiceover Failed Quality Check",
                details="; ".join(check.errors),
            )
            return False, "Voiceover failed its quality check: " + " ".join(check.errors), None

        voice_meta = next((v for v in CURATED_VOICES if v.voice_id == voice_name), None)
        language = voice_meta.language if voice_meta else result.language

        quality_notes: list[str] = list(check.warnings)
        mismatch = voice_script_mismatch_warning(voice_name, spoken_text)
        if mismatch:
            quality_notes.append(mismatch)

        db.upsert_voiceover(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            direction_notes=direction_notes,
            voice_name=voice_name,
            provider=result.provider_name,
            language=language,
            speech_rate=result.speech_rate,
            pitch=result.pitch,
            pronunciation_map_json=json.dumps(pron_map, ensure_ascii=False),
            audio_path=str(result.mp3_path),
            subtitle_path=str(result.srt_path),
            duration_seconds=result.duration_seconds,
            status="Generated (MP3 + SRT)",
        )
        invalidate_downstream_approvals(
            config.db_path,
            int(idea["id"]),
            "Video Rendering",
            "Voiceover audio/SRT regenerated",
        )
        db.log_activity(
            db_path=config.db_path,
            idea_id=int(idea["id"]),
            stage="Voiceover",
            action="Voiceover Synthesized",
            details=f"{result.provider_name} ({voice_name}, rate={clean_rate}, ~{result.duration_seconds}s) "
            f"checks={json.dumps(check.metrics)}",
        )
        message = f"Generated MP3 ({mp3_path.name}) and SRT ({srt_path.name}) (~{result.duration_seconds}s)."
        if quality_notes:
            message += " Note: " + " ".join(quality_notes)
        return True, message, result
    except StudioError as exc:
        logger.warning("Voiceover generation failed", extra={"context": {"error": str(exc)}})
        return False, str(exc), None
