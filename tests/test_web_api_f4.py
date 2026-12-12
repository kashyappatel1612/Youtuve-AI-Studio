"""Video Production and Thumbnail Studio routes, on a temporary database. No rendering, AI or image calls."""

from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from PIL import Image

from api import routes_production as rp
from core import database as db
from services import video_production_service as vps
from tests.test_web_api_f3 import F3Base


class F4Base(F3Base):
    def setUp(self) -> None:
        super().setUp()
        self.cfg.visual_style = "clean modern editorial illustration"
        self.cfg.visual_mode = "hybrid"
        self.cfg.assets_dir = self.cfg.content_dir / "assets"
        self.p = mock.patch.object(rp, "get_config", return_value=self.cfg)
        self.p.start()
        rp._TASKS.clear()

    def tearDown(self) -> None:
        self.p.stop()
        rp._TASKS.clear()
        super().tearDown()

    def _voice(self) -> None:
        audio = self.cfg.content_dir / "v.mp3"
        audio.write_bytes(b"ID3")
        db.upsert_voiceover(
            db_path=self.cfg.db_path, idea_id=self.idea, direction_notes="", voice_name="en-IN-NeerjaNeural", provider="edge_tts",
            language="en-IN", speech_rate="+0%", pitch="+0Hz", pronunciation_map_json="{}", audio_path=str(audio),
            subtitle_path="", duration_seconds=5.0, status="Generated (MP3 + SRT)",
        )


class TestProduction(F4Base):
    def test_state_of_a_new_video(self) -> None:
        d = rp.production(self.idea)
        self.assertEqual([s["state"] for s in d["stages"]], ["todo"] * 5)
        self.assertFalse(d["can_create"])
        self.assertEqual(d["scenes"], [])
        self.assertIsNone(d["task"])
        self.assertIn("auto", [m["key"] for m in d["options"]["music"]])

    def test_create_needs_voiceover_and_valid_choices(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            rp.create_video(self.idea, rp.CreateVideo())
        self.assertEqual(ctx.exception.status_code, 409)
        self._voice()
        for bad in (rp.CreateVideo(mode="magic"), rp.CreateVideo(style="Cartoon"), rp.CreateVideo(aspect="1:1"), rp.CreateVideo(music="C:/song.mp3")):
            with self.assertRaises(HTTPException) as ctx:
                rp.create_video(self.idea, bad)
            self.assertEqual(ctx.exception.status_code, 422)

    def test_create_runs_in_background_and_reports_failure(self) -> None:
        self._voice()
        with mock.patch("services.auto_visuals_service.run_auto_visuals_for_idea", return_value={"message": "12 scenes"}), \
             mock.patch("services.video_production_service.assemble_auto_visuals_video", return_value=(False, "Every renderer was blocked.", None)) as asm:
            d = rp.create_video(self.idea, rp.CreateVideo(aspect="9:16", music="none"))
            self.assertIn(d["task"]["phase"], {"visuals", "rendering", "failed"})
            # A second start while it runs is refused.
            for _ in range(50):
                t = rp._task(self.idea)
                if t and t["phase"] in {"done", "failed"}:
                    break
                time.sleep(0.05)
        t = rp._task(self.idea)
        self.assertEqual(t["phase"], "failed")
        self.assertIn("blocked", t["message"])
        self.assertEqual(asm.call_args.kwargs["music_path"], "")  # "No music" really means none
        self.assertEqual(rp.production(self.idea)["task"]["phase"], "failed")

    def test_busy_video_is_refused(self) -> None:
        self._voice()
        rp._TASKS[self.idea] = {"phase": "rendering", "ok": None, "message": "", "started": time.time(), "finished": None}
        with self.assertRaises(HTTPException) as ctx:
            rp.create_video(self.idea, rp.CreateVideo())
        self.assertEqual(ctx.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            rp.redo_scene(self.idea, 1, rp.RedoScene())

    def test_resume_needs_topic_approval(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            rp.resume(self.idea)
        self.assertEqual(ctx.exception.status_code, 409)

    def test_licence_rules_for_own_files(self) -> None:
        with self.assertRaises(HTTPException):
            rp._license_or_422("Found it online", "")
        with self.assertRaises(HTTPException):
            rp._license_or_422("Creative Commons", "  ")
        rp._license_or_422("Original Creation", "")  # your own work needs no source
        rp._license_or_422("Creative Commons", "https://example.org/photo by A. Author")


class TestRenderProgress(F4Base):
    def test_progress_file_written_and_read(self) -> None:
        folder = self.cfg.drafts_dir / f"idea_{self.idea}"
        folder.mkdir(parents=True)
        state: dict[str, float] = {"started": time.time()}
        vps._write_render_progress(folder / "final.mp4", 10, 100, state)
        info = vps.read_render_progress(self.cfg, self.idea)
        self.assertEqual((info["done"], info["total"]), (10, 100))
        # An old file from a render that died is ignored.
        data = json.loads((folder / vps.RENDER_PROGRESS_FILE).read_text())
        data["updated"] = time.time() - 600
        (folder / vps.RENDER_PROGRESS_FILE).write_text(json.dumps(data))
        self.assertIsNone(vps.read_render_progress(self.cfg, self.idea))


class TestThumbnails(F4Base):
    def _thumb(self, label: str, selected: bool = False) -> int:
        path = self.cfg.content_dir / "thumbnails" / f"{label}.png"
        Image.new("RGB", (1280, 720), (200, 180, 40)).save(path)
        return db.create_thumbnail_variant(
            db_path=self.cfg.db_path, idea_id=self.idea, variant_label=label, format_type="16:9 Long-form", concept_notes="",
            overlay_text="FIVE FREE TOOLS", subtitle_text="", theme_palette="Midnight Indigo & Amber", brand_name="Studio",
            image_path=str(path), width=1280, height=720, is_selected=selected,
        )

    def test_list_select_and_edit_rules(self) -> None:
        a = self._thumb("A", selected=True)
        b = self._thumb("B")
        d = rp.thumbnails(self.idea)
        self.assertEqual([t["selected"] for t in d["thumbnails"] if t["id"] == a], [True])
        self.assertTrue(all(t["url"] for t in d["thumbnails"]))
        self.assertIn(d["thumbnails"][0]["quality"]["status"], {"PASS", "WARN", "FAIL"})
        self.assertGreaterEqual(len(d["palettes"]), 2)

        d = rp.select_thumbnail(self.idea, rp.SelectThumb(thumbnail_id=b))
        self.assertEqual([t["id"] for t in d["thumbnails"] if t["selected"]], [b])
        with self.assertRaises(HTTPException) as ctx:
            rp.select_thumbnail(self.idea, rp.SelectThumb(thumbnail_id=9999))
        self.assertEqual(ctx.exception.status_code, 404)

        with self.assertRaises(HTTPException) as ctx:  # the coloured word must be in the big text
            rp.edit_thumbnail(self.idea, rp.EditThumb(thumbnail_id=b, headline="FIVE FREE TOOLS", highlight="PAID", palette="Midnight Indigo & Amber"))
        self.assertEqual(ctx.exception.status_code, 422)
        with self.assertRaises(HTTPException):
            rp.edit_thumbnail(self.idea, rp.EditThumb(thumbnail_id=b, headline="FIVE FREE TOOLS", palette="Neon Pink"))


if __name__ == "__main__":
    unittest.main()
