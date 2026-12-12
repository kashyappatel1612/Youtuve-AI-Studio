"""Render reliability: one render per video, scenes cover the whole voiceover, blocked ffmpeg remembered."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from services import renderer_backends as rb
from services import video_production_service as vp
from services.auto_visuals_service import split_srt_into_scenes


def _cfg(tmp: Path) -> SimpleNamespace:
    drafts = tmp / "drafts"
    drafts.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(
        drafts_dir=drafts,
        db_path=tmp / "studio.db",
        ffmpeg_enabled=True,
        ffmpeg_path=str(tmp / "ffmpeg.exe"),
        render_backend="auto",
    )


class TestRenderLock(unittest.TestCase):
    def test_second_render_of_same_video_is_refused_until_first_ends(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = _cfg(Path(tmpdir))
            results: dict[str, bool] = {}
            entered = threading.Event()
            release = threading.Event()

            def first() -> None:
                with vp.render_lock(cfg, 7) as got:
                    results["first"] = got
                    entered.set()
                    release.wait(5)

            t = threading.Thread(target=first)
            t.start()
            entered.wait(5)
            with vp.render_lock(cfg, 7) as got_second:
                results["second"] = got_second
            with vp.render_lock(cfg, 8) as got_other:
                results["other_video"] = got_other
            self.assertIn("already being rendered", vp.render_busy_message(cfg, 7))
            release.set()
            t.join(5)
            with vp.render_lock(cfg, 7) as got_after:
                results["after"] = got_after

            self.assertEqual(
                results, {"first": True, "second": False, "other_video": True, "after": True}
            )
            self.assertFalse(vp.render_lock_path(cfg, 7).exists())

    def test_same_thread_can_reenter_and_stale_lock_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = _cfg(Path(tmpdir))
            with vp.render_lock(cfg, 3) as outer:
                with vp.render_lock(cfg, 3) as inner:
                    self.assertTrue(outer and inner)
                self.assertTrue(vp.render_lock_path(cfg, 3).exists())
            # A lock left by a process that no longer exists (crash) must not block forever.
            path = vp.render_lock_path(cfg, 3)
            path.write_text(json.dumps({"pid": 999999, "thread": 1, "started": 0}), encoding="utf-8")
            self.assertIsNone(vp.read_render_lock(cfg, 3))
            with vp.render_lock(cfg, 3) as got:
                self.assertTrue(got)

    def test_assemble_returns_busy_message_instead_of_rendering_twice(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = _cfg(Path(tmpdir))
            hold = threading.Event()
            started = threading.Event()

            def holder() -> None:
                with vp.render_lock(cfg, 5):
                    started.set()
                    hold.wait(5)

            t = threading.Thread(target=holder)
            t.start()
            started.wait(5)
            with mock.patch.object(vp, "_assemble_auto_visuals_video_unlocked") as inner:
                ok, msg, path = vp.assemble_auto_visuals_video(cfg, 5)
            hold.set()
            t.join(5)
            self.assertFalse(ok)
            self.assertIsNone(path)
            self.assertIn("already being rendered", msg)
            inner.assert_not_called()


class TestSceneTiming(unittest.TestCase):
    def test_scenes_include_pauses_and_reach_end_of_voiceover(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            srt = tmp / "v.srt"
            srt.write_text(
                "1\n00:00:00,300 --> 00:00:04,500\nFirst sentence here.\n\n"
                "2\n00:00:05,500 --> 00:00:09,800\nSecond sentence after a pause.\n\n"
                "3\n00:00:11,000 --> 00:00:15,200\nThird and final sentence.\n",
                encoding="utf-8",
            )
            audio = tmp / "v.mp3"
            audio.write_bytes(b"x")
            idea = {"id": 1, "voiceover_subtitle_path": str(srt), "voiceover_audio_path": str(audio)}
            with mock.patch("services.tts_providers.measure_audio_duration", return_value=16.4):
                scenes = split_srt_into_scenes(idea, srt)
            self.assertEqual(scenes[0]["start_sec"], 0.0)
            for cur, nxt in zip(scenes, scenes[1:]):
                self.assertAlmostEqual(cur["end_sec"], nxt["start_sec"], places=2)
            self.assertAlmostEqual(scenes[-1]["end_sec"], 16.4, places=2)
            self.assertAlmostEqual(sum(s["duration_sec"] for s in scenes), 16.4, places=1)

    def test_existing_short_scenes_are_stretched_to_the_voiceover(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            audio = Path(tmpdir) / "v.mp3"
            audio.write_bytes(b"x")
            idea = {"id": 15, "voiceover_audio_path": str(audio)}
            scenes = [{"duration_sec": 4.0}, {"duration_sec": 6.0}]
            with mock.patch("services.tts_providers.measure_audio_duration", return_value=12.0):
                fitted = vp._fit_scenes_to_voiceover(idea, scenes)
            self.assertAlmostEqual(sum(s["duration_sec"] for s in fitted), 12.0, places=2)
            self.assertAlmostEqual(fitted[0]["duration_sec"] / fitted[1]["duration_sec"], 4 / 6, places=3)
            # Already matching: untouched.
            with mock.patch("services.tts_providers.measure_audio_duration", return_value=10.1):
                self.assertIs(vp._fit_scenes_to_voiceover(idea, scenes), scenes)


class TestBlockedFfmpegIsRemembered(unittest.TestCase):
    def test_blocked_ffmpeg_is_tested_once_then_remembered(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = _cfg(Path(tmpdir))
            Path(cfg.ffmpeg_path).write_bytes(b"MZ")
            rb._FFMPEG_BLOCK_MEMORY.clear()
            blocked = OSError("[WinError 4551] An Application Control policy has blocked this file")
            with mock.patch.object(rb, "resolve_native_ffmpeg_path", return_value=cfg.ffmpeg_path), mock.patch.object(
                rb.subprocess, "run", side_effect=blocked
            ) as run:
                first = rb._probe_native_ffmpeg(cfg, execute=True)
                second = rb._probe_native_ffmpeg(cfg, execute=True)
                rb._FFMPEG_BLOCK_MEMORY.clear()  # a new app start reads it back from disk
                third = rb._probe_native_ffmpeg(cfg, execute=True)
            self.assertEqual(run.call_count, 1)
            for result in (first, second, third):
                self.assertTrue(result.is_policy_blocked)
                self.assertFalse(result.available)
            rb.forget_ffmpeg_block(cfg)
            self.assertFalse(rb._ffmpeg_block_file(cfg).exists())


if __name__ == "__main__":
    unittest.main()
