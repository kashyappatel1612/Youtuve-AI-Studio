"""Production upgrade Phase 6: quality checks on a finished render, and parallel frame preparation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from services import audio_master as am
from services.render_motion import StillSource
from services.render_qa import check_render, failure_message
from tests.test_render_engine import _solid, _wav

W, H = 320, 180


class TestRenderChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from services.video_production_service import _render_with_pyav

        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls.tmpdir.name)
        cls.pics = [_solid(cls.tmp / f"{n}.png", c, (640, 360)) for n, c in (("a", (200, 60, 60)), ("b", (60, 180, 60)), ("c", (60, 60, 200)))]
        cls.black = _solid(cls.tmp / "black.png", (0, 0, 0), (640, 360))
        mix = cls.tmp / "mix.wav"
        cls.audio = am.master_soundtrack(_wav(cls.tmp / "v.wav", 4.0, 300, 0.1, gaps=True), mix, tail_sec=0)  # ends in a pause, like speech

        def render(name: str, pics: list[Path]) -> Path:
            scenes = [{"asset_path": str(p), "asset_type": "image", "duration_sec": 4.0 / len(pics)} for p in pics]
            ok, msg = _render_with_pyav({"scenes": scenes, "resolution": f"{W}x{H}", "audio_path": str(mix), "subtitle_path": "",
                                         "render_style": {"motion": "calm", "transition": "crossfade"}}, cls.tmp / name)
            assert ok, msg
            return cls.tmp / name

        cls.good = render("good.mp4", cls.pics)
        cls.dark = render("dark.mp4", [cls.pics[0], cls.black, cls.pics[2]])

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmpdir.cleanup()

    def scenes(self, pics: list[Path]) -> list[dict]:
        return [{"scene_number": i + 1, "asset_path": str(p), "provider": "pexels", "license_status": "Royalty-Free"}
                for i, p in enumerate(pics)]

    def run_checks(self, path: Path, pics: list[Path], **kw) -> dict:
        args = dict(scenes=self.scenes(pics), expected_size=(W, H), voice_sec=4.0,
                    captions=[{"start": 0.2, "end": 1.8, "text": "a"}, {"start": 2.0, "end": 3.8, "text": "b"}],
                    audio_report=self.audio)
        args.update(kw)
        return check_render(path, **args)

    def status(self, report: dict) -> dict:
        return {c["key"]: c["status"] for c in report["checks"]}

    def test_good_render_passes_every_check(self) -> None:
        r = self.run_checks(self.good, self.pics)
        self.assertTrue(r["passed"], r["checks"])
        self.assertEqual(set(self.status(r).values()), {"PASS"}, r["checks"])
        self.assertAlmostEqual(r["probe"]["video_sec"], 4.0, delta=0.05)

    def test_black_scene_fails(self) -> None:
        r = self.run_checks(self.dark, [self.pics[0], self.black, self.pics[2]])
        self.assertFalse(r["passed"])
        self.assertEqual(self.status(r)["black"], "FAIL")
        self.assertIn("Black picture at 1.", failure_message(r))

    def test_repeats_licences_size_and_coverage(self) -> None:
        r = self.run_checks(self.good, [self.pics[0], self.pics[1], self.pics[0]])
        self.assertEqual(self.status(r)["repeats"], "FAIL")
        r = self.run_checks(self.good, self.pics, licensed_rows=[{"scene_number": 2, "license_status": "Unknown"}])
        self.assertEqual(self.status(r)["licences"], "FAIL")
        missing = self.scenes(self.pics)
        missing[2]["asset_path"] = str(self.tmp / "gone.png")
        r = self.run_checks(self.good, self.pics, scenes=missing)
        self.assertEqual(self.status(r)["licences"], "FAIL")
        r = self.run_checks(self.good, self.pics, expected_size=(1080, 1920))
        self.assertEqual(self.status(r)["size"], "FAIL")
        r = self.run_checks(self.good, self.pics, voice_sec=6.0)
        self.assertEqual(self.status(r)["coverage"], "FAIL")
        r = self.run_checks(self.good, self.pics, captions=[{"start": 0.0, "end": 9.0, "text": "too long"}])
        self.assertEqual(self.status(r)["captions"], "FAIL")
        r = self.run_checks(self.good, self.pics, captions=None, audio_report=None)
        self.assertEqual((self.status(r)["captions"], self.status(r)["loudness"]), ("WARN", "WARN"))
        self.assertTrue(r["passed"])  # warnings never block

    def test_text_slides_and_missing_file(self) -> None:
        sc = self.scenes(self.pics)
        sc[1]["provider"] = "studio_card"
        sc[1]["license_status"] = "Original Creation"
        r = self.run_checks(self.good, self.pics, scenes=sc)
        self.assertEqual(self.status(r)["licences"], "WARN")
        r = check_render(self.tmp / "nothing.mp4", scenes=[], expected_size=(W, H), voice_sec=1.0)
        self.assertFalse(r["passed"])


class TestParallelFrames(unittest.TestCase):
    def test_prefetched_frames_match_serial_ones(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "g.png"
            arr = (np.indices((360, 640)).sum(0) % 255).astype(np.uint8)
            from PIL import Image

            Image.fromarray(np.stack([arr] * 3, -1)).save(img)
            serial = StillSource(img, W, H, "ken_burns", "calm", 0, 30)
            fast = StillSource(img, W, H, "ken_burns", "calm", 0, 30, span=30)
            for k in range(30):
                self.assertTrue(np.array_equal(np.asarray(serial.frame(k)), np.asarray(fast.frame(k))), k)
            fast.close()


if __name__ == "__main__":
    unittest.main()
