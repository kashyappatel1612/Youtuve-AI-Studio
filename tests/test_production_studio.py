"""Production upgrade Phase 5: timeline tracks (waveforms, captions) and per-scene edits."""

from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from config.settings import load_config
from core import database as db
from core.logger import reset_logging
from services import auto_visuals_service as av
from services.audio_master import waveforms
from tests.test_render_engine import _wav

SRT = """1
00:00:00,000 --> 00:00:01,500
Pehla scene

2
00:00:01,500 --> 00:00:04,000
Doosra scene
"""


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "ps.db"
        db.init_db(self.db_path)
        content = self.tmp / "content"
        self.cfg = dataclasses.replace(load_config(), db_path=self.db_path, content_dir=content, drafts_dir=content / "drafts")
        self.idea_id = db.create_video_idea(self.db_path, title="Studio test", category="Technology")
        scenes = [{"scene_number": n, "start_sec": (n - 1) * 3.0, "end_sec": n * 3.0, "duration_sec": 3.0, "narration": f"s{n}"}
                  for n in (1, 2, 3)]
        av.save_scenes_manifest(self.cfg, self.idea_id, scenes, visual_mode="stock", visual_style="x")

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def scenes(self) -> list[dict]:
        return av.load_scenes_manifest(self.cfg, self.idea_id)["scenes"]


class TestSceneEdits(Base):
    def test_motion_and_transition(self) -> None:
        ok, msg, _ = av.edit_scene(self.cfg, self.idea_id, 2, motion="pan_left", transition="fade_black")
        self.assertTrue(ok, msg)
        self.assertEqual((self.scenes()[1]["motion"], self.scenes()[1]["transition"]), ("pan_left", "fade_black"))
        av.edit_scene(self.cfg, self.idea_id, 2, motion="auto", transition="auto")
        self.assertEqual((self.scenes()[1]["motion"], self.scenes()[1]["transition"]), (None, None))
        self.assertFalse(av.edit_scene(self.cfg, self.idea_id, 2, motion="spin")[0])
        self.assertFalse(av.edit_scene(self.cfg, self.idea_id, 9, motion="none")[0])
        self.assertFalse(av.edit_scene(self.cfg, self.idea_id, 2)[0])  # nothing to change

    def test_length_moves_the_cut_and_keeps_the_total(self) -> None:
        ok, msg, _ = av.edit_scene(self.cfg, self.idea_id, 1, duration=4.2)
        self.assertTrue(ok, msg)
        sc = self.scenes()
        self.assertEqual([s["duration_sec"] for s in sc], [4.2, 1.8, 3.0])
        self.assertEqual([(s["start_sec"], s["end_sec"]) for s in sc], [(0.0, 4.2), (4.2, 6.0), (6.0, 9.0)])
        av.edit_scene(self.cfg, self.idea_id, 3, duration=2.0)  # last scene: the cut with scene 2 moves
        self.assertEqual([s["duration_sec"] for s in self.scenes()], [4.2, 2.8, 2.0])
        av.edit_scene(self.cfg, self.idea_id, 1, duration=0.2)  # clamped to the 1 s minimum
        self.assertEqual(self.scenes()[0]["duration_sec"], 1.0)
        av.edit_scene(self.cfg, self.idea_id, 1, duration=99)  # can't squeeze the neighbour under 1 s
        self.assertEqual([s["duration_sec"] for s in self.scenes()][:2], [6.0, 1.0])
        self.assertAlmostEqual(sum(s["duration_sec"] for s in self.scenes()), 9.0)

    def test_single_scene_video_has_no_length_control(self) -> None:
        av.save_scenes_manifest(self.cfg, self.idea_id, [self.scenes()[0]], visual_mode="stock", visual_style="x")
        ok, msg, _ = av.edit_scene(self.cfg, self.idea_id, 1, duration=2.0)
        self.assertFalse(ok)
        self.assertIn("one scene", msg)


class TestWaveforms(Base):
    def test_outlines_share_a_scale_and_show_the_tail(self) -> None:
        voice = _wav(self.tmp / "v.wav", 4, 220, 0.3, gaps=True)
        music = _wav(self.tmp / "m.wav", 1.5, 440, 0.8)
        solo = waveforms(voice, None, buckets=100)
        self.assertEqual((solo["duration_sec"], solo["music"]), (4.0, None))
        self.assertEqual(len(solo["voice"]), 100)
        self.assertAlmostEqual(max(solo["voice"]), 1.0, places=2)
        quiet = waveforms(voice, music, music_volume=0.05, buckets=120)
        loud = waveforms(voice, music, music_volume=0.5, buckets=120)
        self.assertEqual(quiet["duration_sec"], 6.0)  # 2 s tail after the voice
        self.assertGreater(max(loud["music"]), max(quiet["music"]) * 3)
        self.assertEqual(quiet["voice"][-1], 0.0)  # no voice in the tail
        # dips under speech: second 0.5 (speaking) vs second 1.5 (pause), 20 buckets per second
        self.assertLess(loud["music"][10] * 1.5, loud["music"][30])


class TestRoutes(Base):
    def setUp(self) -> None:
        super().setUp()
        from api import routes_production as rp

        self.rp = rp
        p = mock.patch.object(rp, "get_config", return_value=self.cfg)
        p.start()
        self.addCleanup(p.stop)

    def test_tracks_and_scene_patch(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            self.rp.production_tracks(self.idea_id)
        self.assertEqual(ctx.exception.status_code, 409)
        srt = self.tmp / "v.srt"
        srt.write_text(SRT, encoding="utf-8")
        db.upsert_voiceover(self.db_path, self.idea_id, audio_path=str(_wav(self.tmp / "v.wav", 9, 200, 0.2)),
                            subtitle_path=str(srt), duration_seconds=9.0, status="Generated")
        out = self.rp.production_tracks(self.idea_id, music="none")
        self.assertEqual(out["duration_sec"], 9.0)
        self.assertEqual([c["text"] for c in out["captions"]], ["Pehla scene", "Doosra scene"])
        self.assertEqual([s["number"] for s in out["scenes"]], [1, 2, 3])
        self.assertIsNone(out["music"])
        with self.assertRaises(HTTPException) as ctx:
            self.rp.production_tracks(self.idea_id, music=str(self.tmp / "unlicensed.mp3"))
        self.assertEqual(ctx.exception.status_code, 422)
        res = self.rp.edit_scene_route(self.idea_id, 2, self.rp.EditScene(motion="zoom_out", duration=2.5))
        sc2 = next(s for s in res["scenes"] if s["number"] == 2)
        self.assertEqual((sc2["motion"], sc2["transition"], sc2["duration"]), ("zoom_out", "auto", 2.5))
        with self.assertRaises(HTTPException) as ctx:
            self.rp.edit_scene_route(self.idea_id, 2, self.rp.EditScene(transition="wipe"))
        self.assertEqual(ctx.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
