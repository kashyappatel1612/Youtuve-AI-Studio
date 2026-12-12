"""Test helper: stand in for real video rendering so pipeline tests stay fast.

Production now refuses to reach Final Video Approval without a finished MP4, so pipeline tests
need a "rendered" file. These fakes write a small placeholder file, record it exactly as the real
renderers do, and make the MP4 validation pass. Real rendering is covered by test_renderer_backends.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import patch

from core import database as db
from services.video_production_service import ValidationReport


def _write_fake_mp4(config: Any, idea_id: int, aspect_ratio: str) -> Path:
    out_dir = Path(config.drafts_dir) / f"idea_{int(idea_id)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "final.mp4"
    out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)
    db.upsert_generated_video_notes(
        db_path=config.db_path,
        idea_id=int(idea_id),
        aspect_ratio=aspect_ratio or "16:9",
        resolution="1080x1920" if aspect_ratio == "9:16" else "1280x720",
        output_path=str(out),
        engine="Test fake renderer",
        status="Ready (test)",
    )
    return out


def _fake_assemble(config: Any, idea_id: int, aspect_ratio: str | None = None, **_: Any):
    out = _write_fake_mp4(config, idea_id, aspect_ratio or "16:9")
    return True, f"Assembled (test) {out}", out


def _fake_render_artifact(config: Any, idea: dict[str, Any], aspect_ratio: str = "16:9", **_: Any):
    out = _write_fake_mp4(config, int(idea["id"]), aspect_ratio)
    return True, f"Rendered (test) {out}", out


def _passing_report(*_: Any, **__: Any) -> ValidationReport:
    return ValidationReport(passed=True, checks=[], errors=[], warnings=[])


@contextmanager
def fake_rendering() -> Iterator[None]:
    """Patch the orchestrator's renderers and the audit's MP4 validation for pipeline tests."""
    with ExitStack() as stack:
        stack.enter_context(patch("services.orchestrator_service.assemble_auto_visuals_video", side_effect=_fake_assemble))
        stack.enter_context(patch("services.orchestrator_service.render_video_artifact", side_effect=_fake_render_artifact))
        stack.enter_context(patch("services.quality_audit_service.validate_rendered_video", side_effect=_passing_report))
        stack.enter_context(patch("services.shorts_optimizer_service.validate_rendered_video", side_effect=_passing_report))
        yield


def attach_fake_video(config: Any, idea_id: int, aspect_ratio: str = "16:9") -> Path:
    """Record a placeholder MP4 for a project (for tests that walk stages by hand)."""
    return _write_fake_mp4(config, idea_id, aspect_ratio)


def write_test_voice(audio_path, srt_text: str) -> float:
    """Write real (WAV-encoded) tone audio as long as the SRT, so the voiceover quality check can decode it.

    Returns the audio length in seconds. The file keeps whatever name the caller chose (e.g. .mp3);
    the decoder detects the format from the content.
    """
    import re
    import wave
    from pathlib import Path

    import numpy as np

    ends = re.findall(r"--> (\d{2}):(\d{2}):(\d{2}),(\d{3})", srt_text)
    last = max((int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000 for h, m, s, ms in ends), default=2.0)
    seconds = last + 0.3
    rate = 8_000
    t = np.arange(int(seconds * rate)) / rate
    pcm = (0.3 * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)
    path = Path(audio_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return round(seconds, 2)
