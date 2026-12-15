"""Production upgrade Phase 4: motion, transitions, clip playback, resolution choice and audio mastering."""

from __future__ import annotations

import dataclasses
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi import HTTPException
from PIL import Image

from config.settings import load_config
from core import database as db
from core.logger import reset_logging
from services import audio_master as am
from services import render_motion as rm

RATE = am.RATE


def _wav(path: Path, sec: float, freq: float, amp: float, gaps: bool = False) -> Path:
    t = np.arange(int(RATE * sec)) / RATE
    x = np.sin(2 * np.pi * freq * t) * amp
    if gaps:  # speech-like: 1 s on, 1 s off
        x *= (np.floor(t) % 2 == 0)
    pcm = (np.stack([x, x], 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(pcm.tobytes())
    return path


def _solid(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (1600, 900)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


class Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)

    def tearDown(self) -> None:
        reset_logging()
        self.tmpdir.cleanup()


class TestLoudness(Tmp):
    def test_meter_matches_bs1770_reference(self) -> None:
        t = np.arange(RATE * 5) / RATE
        x = np.zeros((len(t), 2), np.float32)
        x[:, 0] = np.sin(2 * np.pi * 1000 * t)
        self.assertAlmostEqual(am.integrated_loudness(x), -3.01, delta=0.15)  # full-scale 1 kHz, one channel
        self.assertEqual(am.integrated_loudness(np.zeros((RATE, 2), np.float32)), float("-inf"))

    def test_true_peak_sees_between_samples_and_limiter_holds_ceiling(self) -> None:
        t = np.arange(RATE * 2) / RATE
        s = np.sin(2 * np.pi * (RATE / 4) * t + np.pi / 4).astype(np.float32)
        x = np.stack([s, s], 1)
        self.assertLess(20 * np.log10(np.abs(x).max()), -2.9)  # samples miss the real peak
        self.assertAlmostEqual(am.true_peak_db(x), 0.0, delta=0.2)
        loud = np.random.default_rng(2).normal(0, 0.6, (RATE * 3, 2)).astype(np.float32)
        out, hits = am.limit_true_peak(loud, -1.0)
        self.assertGreater(hits, 0)
        self.assertLessEqual(am.true_peak_db(out), -0.95)

    def test_master_levels_ducks_and_adds_a_tail(self) -> None:
        voice = _wav(self.tmp / "v.wav", 6, 220, 0.05, gaps=True)
        music = _wav(self.tmp / "m.wav", 2.5, 660, 0.5)
        rep = am.master_soundtrack(voice, self.tmp / "out.wav", music_path=music, music_volume=0.2)
        self.assertEqual((rep["voice_sec"], rep["tail_sec"], rep["duration_sec"]), (6.0, 2.0, 8.0))
        self.assertAlmostEqual(rep["loudness_lufs"], -14.0, delta=0.5)
        self.assertLessEqual(rep["true_peak_dbtp"], -0.95)
        out = am.decode(self.tmp / "out.wav")
        self.assertEqual(len(out), 8 * RATE)

        def band(a: float, b: float, freq: float) -> float:  # level of one tone in a window
            seg = out[int(a * RATE): int(b * RATE), 0]
            spec = np.abs(np.fft.rfft(seg))
            f = np.fft.rfftfreq(len(seg), 1 / RATE)
            return float(spec[np.argmin(np.abs(f - freq))])

        self.assertLess(band(2.3, 2.7, 660) * 1.5, band(3.3, 3.7, 660))  # music ducked while speaking (2-3 s)
        self.assertGreater(band(6.2, 6.6, 660), band(7.6, 7.95, 660) * 2)  # fading out in the tail
        solo = am.master_soundtrack(voice, self.tmp / "solo.wav")
        self.assertEqual((solo["tail_sec"], solo["music"]), (0.0, ""))
        self.assertIn("LUFS", am.summary(solo))
        quiet = _wav(self.tmp / "q.wav", 3, 220, 0.0005)
        self.assertTrue(am.master_soundtrack(quiet, self.tmp / "q_out.wav")["gain_capped"])


class TestMotionAndTransitions(Tmp):
    def test_styles_cycle_and_scene_choices_win(self) -> None:
        planned = rm.plan_scene_styles([{}, {}, {"motion": "pan_left", "transition": "fade_black"}, {"transition": "none"}], "calm", "fade")
        self.assertEqual([p["motion"] for p in planned], ["zoom_in", "pan_right", "pan_left", "pan_left"])
        self.assertEqual([p["transition"] for p in planned], ["crossfade", "crossfade", "fade_black", "cut"])
        self.assertEqual({p["motion"] for p in rm.plan_scene_styles([{}, {}], "still")}, {"none"})

    def test_cover_never_stretches(self) -> None:
        tall = Image.new("RGB", (400, 1600), (10, 20, 30))
        tall.paste((250, 0, 0), (0, 0, 400, 100))  # red strip at the very top is cropped away, not squashed
        out = rm.cover(tall, 320, 180)
        self.assertEqual(out.size, (320, 180))
        self.assertLess(np.asarray(out)[0, 0, 0], 50)

    def test_motion_moves_smoothly_and_stays_in_frame(self) -> None:
        img = Image.fromarray((np.random.default_rng(4).random((90, 160, 3)) * 255).astype(np.uint8)).resize((1600, 900))
        img.save(self.tmp / "p.png")
        for motion in rm.MOTIONS:
            src = rm.StillSource(self.tmp / "p.png", 320, 180, motion, "calm", 0, 48)
            frames = [np.asarray(src.frame(k), dtype=np.float32) for k in (0, 1, 24, 47)]
            self.assertEqual(frames[0].shape, (180, 320, 3))
            step = np.abs(frames[1] - frames[0]).mean()
            self.assertLess(step, 6.0, motion)  # tiny change between neighbouring frames (eased start)
            if motion != "none":
                self.assertGreater(np.abs(frames[3] - frames[0]).mean(), step, motion)

    def test_timeline_length_crossfade_and_fade_through_black(self) -> None:
        red, blue, green = (_solid(self.tmp / f"{n}.png", c) for n, c in (("r", (200, 0, 0)), ("b", (0, 0, 200)), ("g", (0, 200, 0))))
        scenes = [
            {"asset_path": str(red), "duration_sec": 1.0, "transition": "crossfade"},
            {"asset_path": str(blue), "duration_sec": 1.0, "transition": "fade_black"},
            {"asset_path": str(green), "duration_sec": 1.0},
        ]
        frames = dict(rm.iterate_timeline(scenes, 64, 36, 24, motion_style="still", transition_sec=0.5, fade_edges=False))
        self.assertEqual(sorted(frames), list(range(72)))
        mean = {k: np.asarray(v, dtype=np.float32).mean(axis=(0, 1)) for k, v in frames.items()}
        self.assertGreater(mean[2][0], 190)  # solid red well before the cut
        mid = mean[24]  # crossfade centre: half red, half blue
        self.assertTrue(80 < mid[0] < 120 and 80 < mid[2] < 120, mid)
        self.assertLess(mean[47].sum() + mean[48].sum(), 60)  # fade through black around the second cut
        self.assertGreater(mean[60][1], 190)
        edged = dict(rm.iterate_timeline(scenes, 64, 36, 24, motion_style="still"))
        self.assertLess(np.asarray(edged[0]).mean(), 60)  # fades in from black
        self.assertLess(np.asarray(edged[71]).mean(), 20)  # and out at the end

    def test_clip_plays_at_real_speed_and_loops(self) -> None:
        import av

        path = self.tmp / "c.mp4"
        with av.open(str(path), "w") as out:
            st = out.add_stream("libx264", rate=30)
            st.width, st.height, st.pix_fmt = 320, 180, "yuv420p"
            for k in range(30):  # bar moves 10 px per clip frame (30 fps, 1 s)
                arr = np.zeros((180, 320, 3), np.uint8)
                arr[:, k * 10: k * 10 + 8] = 255
                for p in st.encode(av.VideoFrame.from_ndarray(arr, format="rgb24")):
                    out.mux(p)
            for p in st.encode():
                out.mux(p)
        src = rm.ClipSource(path, 320, 180, 24)

        def bar(k: int) -> int:
            row = np.asarray(src.frame(k))[90, :, 0]
            return int(np.where(row > 128)[0][0])

        positions = [bar(k) for k in (0, 6, 12, 18)]
        for got, k in zip(positions, (0, 6, 12, 18)):
            self.assertLessEqual(abs(got - int(k * 30 / 24) * 10), 12)  # 1.25 clip frames per output frame
        self.assertLess(bar(30), 80)  # looped back to the start after 1 s
        src.close()

    def test_resolution_choice_and_soft_pictures(self) -> None:
        small = [{"asset_path": str(_solid(self.tmp / f"s{i}.png", (9, 9, 9), (1024, 576)))} for i in range(3)]
        big = [{"asset_path": str(_solid(self.tmp / f"b{i}.png", (9, 9, 9), (2400, 1350)))} for i in range(3)]
        self.assertEqual(rm.choose_resolution("16:9", small)[0], "1280x720")
        self.assertEqual(rm.choose_resolution("16:9", big)[0], "1920x1080")
        self.assertEqual(rm.choose_resolution("9:16", small)[0], "1080x1920")
        self.assertEqual(rm.choose_resolution("16:9", small, "1920x1080")[0], "1920x1080")
        soft = rm.low_res_scenes([{**small[0], "scene_number": 4}, {**big[0], "scene_number": 5}], 1080, 1920)
        self.assertEqual([s["scene"] for s in soft], [4])


class TestRenderAndRoutes(Tmp):
    def test_pyav_render_has_exact_length_and_mastered_audio(self) -> None:
        import av

        from services.video_production_service import _render_with_pyav

        scenes = [
            {"asset_path": str(_solid(self.tmp / "a.png", (200, 50, 50))), "asset_type": "image", "duration_sec": 1.0},
            {"asset_path": str(_solid(self.tmp / "b.png", (50, 50, 200))), "asset_type": "image", "duration_sec": 1.5},
        ]
        mix = self.tmp / "mix.wav"
        rep = am.master_soundtrack(_wav(self.tmp / "v.wav", 2.5, 300, 0.1), mix)
        ok, msg = _render_with_pyav({"scenes": scenes, "resolution": "320x180", "audio_path": str(mix), "subtitle_path": "",
                                     "render_style": {"motion": "calm", "transition": "crossfade"}}, self.tmp / "o.mp4")
        self.assertTrue(ok, msg)
        with av.open(str(self.tmp / "o.mp4")) as c:
            self.assertEqual(sum(1 for _ in c.decode(video=0)), 60)
        with av.open(str(self.tmp / "o.mp4")) as c:
            self.assertEqual(len(c.streams.audio), 1)
        self.assertAlmostEqual(rep["loudness_lufs"], -14.0, delta=0.5)

    def test_mix_preview_and_create_validation(self) -> None:
        db_path = self.tmp / "r.db"
        db.init_db(db_path)
        cfg = dataclasses.replace(load_config(), db_path=db_path, content_dir=self.tmp / "content", drafts_dir=self.tmp / "content" / "drafts")
        from api import routes_production as rp

        with mock.patch.object(rp, "get_config", return_value=cfg), mock.patch.dict(os.environ, {}):
            idea_id = db.create_video_idea(db_path, title="Mix test", category="Technology")
            with self.assertRaises(HTTPException) as ctx:
                rp.mix_preview(idea_id, rp.MixPreview())
            self.assertEqual(ctx.exception.status_code, 409)
            voice = _wav(self.tmp / "voice.wav", 30, 200, 0.05, gaps=True)
            db.upsert_voiceover(db_path, idea_id, audio_path=str(voice), duration_seconds=30.0, status="Generated")
            out = rp.mix_preview(idea_id, rp.MixPreview(music="none", voice_volume=1.2))
            self.assertEqual(out["report"]["duration_sec"], 20.0)  # first 20 s only
            self.assertIn("LUFS", out["summary"])
            self.assertTrue((cfg.drafts_dir / f"idea_{idea_id}" / "mix_preview.wav").exists())
            with self.assertRaises(HTTPException) as ctx:
                rp.mix_preview(idea_id, rp.MixPreview(music=str(self.tmp / "not-licensed.mp3")))
            self.assertEqual(ctx.exception.status_code, 422)
            with self.assertRaises(HTTPException) as ctx:
                rp.create_video(idea_id, rp.CreateVideo(motion="spin"))
            self.assertEqual(ctx.exception.status_code, 422)
        url = db.get_database_url(db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()


class TestOriginGuard(unittest.TestCase):
    def test_same_origin_only_on_loopback(self) -> None:
        from api.server import _same_local_origin

        self.assertTrue(_same_local_origin("http://127.0.0.1:8766", "127.0.0.1:8766"))
        self.assertTrue(_same_local_origin("http://localhost:9000", "localhost:9000"))
        self.assertFalse(_same_local_origin("http://evil.example:8766", "evil.example:8766"))  # DNS rebinding
        self.assertFalse(_same_local_origin("http://evil.example", "127.0.0.1:8766"))
        self.assertFalse(_same_local_origin("http://127.0.0.1:8766", "127.0.0.1:8767"))


if __name__ == "__main__":
    unittest.main()
