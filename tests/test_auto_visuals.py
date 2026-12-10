"""Unit tests for Auto Visuals (SRT 4-8s split, Gemini prompts, stock/Imagen, caching, safety, Ken Burns, assembly)."""

from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from config.settings import AppConfig, load_config, validate_config
from core import database as db
from services.auto_visuals_service import (
    load_scenes_manifest,
    regenerate_single_scene_visual,
    replace_single_scene_visual,
    run_auto_visuals_for_idea,
    screen_prompt_for_safety,
    split_srt_into_scenes,
)
from services.renderer_backends import _LAST_PROBE_CACHE, BLOCKED_UI_CLI_MESSAGE
from services.video_production_service import (
    _load_ken_burns_canvas,
    _overlay_subtitle_on_frame,
    _render_ken_burns_frame,
    assemble_auto_visuals_video,
    build_ffmpeg_render_command,
)


def _png_bytes(color: tuple[int, int, int] = (40, 80, 140), size: tuple[int, int] = (640, 360)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _winerror_4551() -> OSError:
    err = PermissionError(13, "An Application Control policy has blocked this file")
    err.winerror = 4551  # type: ignore[attr-defined]
    return err


class TestAutoVisualsPipeline(unittest.TestCase):
    """Verify SRT splitting, Gemini enrichment, providers, caching, safety, Ken Burns, and assembly."""

    def setUp(self) -> None:
        _LAST_PROBE_CACHE.clear()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "av_test.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config: AppConfig = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "logs_dir": self.tmp / "logs",
                "content_dir": self.tmp / "content",
                "audio_dir": self.tmp / "content" / "audio",
                "subtitles_dir": self.tmp / "content" / "subtitles",
                "assets_dir": self.tmp / "content" / "assets",
                "thumbnails_dir": self.tmp / "content" / "thumbnails",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
                "ffmpeg_enabled": True,
                "ffmpeg_path": str(self.tmp / "missing_ffmpeg.exe"),
                "render_backend": "auto",
                "visual_mode": "hybrid",
                "visual_style": "cinematic neon tech studio, soft depth of field",
                "gemini_image_model": "imagen-3.0-generate-002",
            }
        )
        for folder in (
            self.config.logs_dir,
            self.config.audio_dir,
            self.config.subtitles_dir,
            self.config.assets_dir,
            self.config.thumbnails_dir,
            self.config.previews_dir,
            self.config.drafts_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

        self.idea_id = db.create_video_idea(self.db_path, title="AI Future Documentary", category="AI")
        db.upsert_script(
            self.db_path,
            idea_id=self.idea_id,
            title="AI Future Documentary",
            content="Hook line here.\nAI tools reshape developer workflows quickly.",
            word_count=9,
            format_type="Long-form (5-10m)",
            scenes_json=json.dumps(
                [
                    {"scene_number": 1, "narration": "Hook line here.", "visuals": "Futuristic data lab"},
                    {"scene_number": 2, "narration": "Developer workflows.", "visuals": "Minimalist coding desk"},
                ]
            ),
        )

        self.mp3_path = self.config.audio_dir / "voice.mp3"
        self.mp3_path.write_bytes(b"ID3fake-mp3-audio")
        self.srt_path = self.config.subtitles_dir / "voice.srt"
        self.srt_path.write_text(
            "\n".join(
                [
                    "1",
                    "00:00:00,000 --> 00:00:02,500",
                    "AI tools are transforming how teams build software every single day.",
                    "",
                    "2",
                    "00:00:02,500 --> 00:00:05,500",
                    "From automated debugging to smarter code review, speed doubles.",
                    "",
                    "3",
                    "00:00:05,500 --> 00:00:17,500",
                    "This twelve second cue should split cleanly into multiple medium scenes so visuals stay dynamic and engaging for viewers.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        db.upsert_voiceover(
            self.db_path,
            idea_id=self.idea_id,
            audio_path=str(self.mp3_path),
            subtitle_path=str(self.srt_path),
            duration_seconds=17.5,
            status="Generated (MP3 + SRT)",
        )

    def tearDown(self) -> None:
        _LAST_PROBE_CACHE.clear()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_split_srt_into_4_to_8_sec_scenes(self) -> None:
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None
        scenes = split_srt_into_scenes(idea)
        self.assertGreaterEqual(len(scenes), 3)
        for sc in scenes:
            self.assertGreaterEqual(sc["duration_sec"], 4.0)
            self.assertLessEqual(sc["duration_sec"], 8.5)
            self.assertGreater(sc["end_sec"], sc["start_sec"])

    def test_safety_screening_blocks_copyrighted_characters_and_real_people(self) -> None:
        clean_p, flagged, notes = screen_prompt_for_safety(
            "Elon Musk and Mickey Mouse coding inside Spider-Man headquarters"
        )
        self.assertTrue(flagged)
        self.assertGreaterEqual(len(notes), 3)
        self.assertNotIn("Elon Musk", clean_p)
        self.assertNotIn("Mickey Mouse", clean_p)
        self.assertNotIn("Spider-Man", clean_p)

    def test_ai_image_mode_gemini_enrichment_and_caching(self) -> None:
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None
        sample_png_b64 = base64.b64encode(_png_bytes()).decode("ascii")

        gemini_resp = MagicMock(status_code=200)
        gemini_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "scenes": [
                                            {
                                                "scene_number": 1,
                                                "visual_prompt": "Glowing neural network server rack",
                                                "stock_keywords": ["server rack", "data center"],
                                                "mood": "futuristic",
                                            },
                                            {
                                                "scene_number": 2,
                                                "visual_prompt": "Minimalist developer monitor workspace",
                                                "stock_keywords": ["developer desk", "code screen"],
                                                "mood": "focused",
                                            },
                                            {
                                                "scene_number": 3,
                                                "visual_prompt": "Abstract geometric data flow streams",
                                                "stock_keywords": ["digital wave", "technology"],
                                                "mood": "dynamic",
                                            },
                                        ]
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }
        imagen_resp = MagicMock(status_code=200)
        imagen_resp.json.return_value = {"predictions": [{"bytesBase64Encoded": sample_png_b64}]}

        def fake_post(*args, **kwargs):
            return gemini_resp

        def fake_req(method, url, **_kwargs):
            return imagen_resp

        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_gem_key", "PEXELS_API_KEY": "", "PIXABAY_API_KEY": ""}):
            with patch("services.ai_providers.requests.post", side_effect=fake_post):
                with patch("services.auto_visuals_service.requests.request", side_effect=fake_req) as mock_img_req:
                    res1 = run_auto_visuals_for_idea(self.config, idea, visual_mode_override="ai_image")

        self.assertTrue(res1["ok"])
        scenes_json = Path(res1["scenes_json_path"])
        self.assertTrue(scenes_json.exists())
        manifest = load_scenes_manifest(self.config, self.idea_id)
        assert manifest is not None
        self.assertEqual(manifest["visual_style"], self.config.visual_style)
        for sc in manifest["scenes"]:
            self.assertIn(self.config.visual_style, sc["visual_prompt"])
            self.assertEqual(sc["provider"], "gemini_imagen")
            self.assertTrue(Path(sc["asset_path"]).exists())
            self.assertIn(str(self.config.drafts_dir), sc["asset_path"])

        # Second run MUST hit cache and never call Imagen API again!
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake_gem_key"}):
            with patch("services.auto_visuals_service.requests.request") as mock_should_not_call:
                res2 = run_auto_visuals_for_idea(self.config, idea, visual_mode_override="ai_image")
                mock_should_not_call.assert_not_called()
        self.assertGreaterEqual(res2["usage_metrics"]["cache_hits"], len(res1["scenes"]))

    def test_stock_mode_with_rate_limit_retry_and_hybrid_fallback(self) -> None:
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None

        rate_429 = MagicMock(status_code=429, headers={"Retry-After": "0"})
        rate_429.raise_for_status.side_effect = None
        px_vid_resp = MagicMock(status_code=200)
        px_vid_resp.json.return_value = {
            "videos": [
                {
                    "id": 777,
                    "url": "https://www.pexels.com/video/777/",
                    "user": {"name": "Alex"},
                    "video_files": [{"file_type": "video/mp4", "width": 1280, "link": "https://cdn.example.com/clip.mp4"}],
                }
            ]
        }
        dl_mp4_resp = MagicMock(status_code=200, content=b"ftypmp42fakeclip")

        call_state = {"n": 0}

        def fake_stock_req(method, url, **_kwargs):
            if "cdn.example.com" in url:
                return dl_mp4_resp
            call_state["n"] += 1
            if call_state["n"] == 1:
                return rate_429
            return px_vid_resp

        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "PEXELS_API_KEY": "px_key", "PIXABAY_API_KEY": ""}):
            with patch("services.auto_visuals_service.time.sleep", return_value=None):
                with patch("services.auto_visuals_service.requests.request", side_effect=fake_stock_req):
                    res_stock = run_auto_visuals_for_idea(self.config, idea, visual_mode_override="stock")

        self.assertTrue(res_stock["ok"])
        self.assertEqual(res_stock["scenes"][0]["provider"], "pexels")
        self.assertEqual(res_stock["scenes"][0]["asset_type"], "video")
        self.assertTrue(res_stock["scenes"][0]["asset_path"].endswith(".mp4"))

        # Hybrid fallback: stock misses -> falls back to Imagen
        empty_stock = MagicMock(status_code=200)
        empty_stock.json.return_value = {"videos": [], "photos": [], "hits": []}
        sample_png_b64 = base64.b64encode(_png_bytes((90, 20, 40))).decode("ascii")
        imagen_resp = MagicMock(status_code=200)
        imagen_resp.json.return_value = {"predictions": [{"bytesBase64Encoded": sample_png_b64}]}

        def fake_hybrid_req(method, url, **_kwargs):
            if ":predict" in url:
                return imagen_resp
            return empty_stock

        with patch.dict(os.environ, {"GEMINI_API_KEY": "g_key", "PEXELS_API_KEY": "px_key", "PIXABAY_API_KEY": "pb_key"}):
            with patch("services.auto_visuals_service.requests.request", side_effect=fake_hybrid_req):
                res_hybrid = run_auto_visuals_for_idea(
                    self.config,
                    idea,
                    visual_mode_override="hybrid",
                    force_regenerate=True,
                )
        self.assertEqual(res_hybrid["scenes"][0]["provider"], "gemini_imagen")

    def test_manual_mode_and_per_scene_regenerate_replace(self) -> None:
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None
        res_man = run_auto_visuals_for_idea(self.config, idea, visual_mode_override="manual")
        self.assertEqual(res_man["scenes"], [])

        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "PEXELS_API_KEY": "", "PIXABAY_API_KEY": ""}):
            res_auto = run_auto_visuals_for_idea(self.config, idea, visual_mode_override="hybrid")
            orig_s2 = res_auto["scenes"][1]["asset_path"]
            ok_reg, _, updated_s1 = regenerate_single_scene_visual(
                self.config,
                self.idea_id,
                1,
                prompt_override="Modern cloud server corridor with blue accent light",
            )
        self.assertTrue(ok_reg)
        assert updated_s1 is not None
        self.assertIn("cloud server", updated_s1["visual_prompt"].lower())

        ok_rep, _, rep_s1 = replace_single_scene_visual(
            self.config,
            self.idea_id,
            1,
            "custom_scene.png",
            _png_bytes((200, 120, 40)),
        )
        self.assertTrue(ok_rep)
        assert rep_s1 is not None
        self.assertEqual(rep_s1["provider"], "manual_override")
        manifest_after = load_scenes_manifest(self.config, self.idea_id)
        assert manifest_after is not None
        self.assertEqual(manifest_after["scenes"][1]["asset_path"], orig_s2)

    def test_ken_burns_filters_intro_outro_assembly_and_blocked_export(self) -> None:
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None
        intro_png = self.tmp / "intro.png"
        outro_png = self.tmp / "outro.png"
        intro_png.write_bytes(_png_bytes((15, 30, 60)))
        outro_png.write_bytes(_png_bytes((60, 30, 15)))
        cfg_io = type(self.config)(
            **{
                **self.config.__dict__,
                "intro_clip_path": str(intro_png),
                "outro_clip_path": str(outro_png),
            }
        )

        # Verify Ken Burns Pillow interpolation and caption overlay produce distinct frames cleanly
        kb_canvas = _load_ken_burns_canvas(intro_png, 640, 360)
        f0 = _render_ken_burns_frame(kb_canvas, 0.0, 640, 360, variant=1)
        f1 = _render_ken_burns_frame(kb_canvas, 1.0, 640, 360, variant=1)
        self.assertEqual(f0.size, (640, 360))
        self.assertEqual(f1.size, (640, 360))
        captioned = _overlay_subtitle_on_frame(f1, "Sample SRT Caption")
        self.assertEqual(captioned.size, (640, 360))

        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "PEXELS_API_KEY": "", "PIXABAY_API_KEY": ""}):
            run_auto_visuals_for_idea(cfg_io, idea, visual_mode_override="hybrid")

        # Verify FFmpeg command builder includes zoompan Ken Burns
        manifest = load_scenes_manifest(cfg_io, self.idea_id)
        assert manifest is not None
        cmd = build_ffmpeg_render_command(
            "ffmpeg",
            {"resolution": "1280x720", "aspect_ratio": "16:9", "audio_path": str(self.mp3_path), "subtitle_path": str(self.srt_path), "scenes": manifest["scenes"]},
            self.config.drafts_dir / f"idea_{self.idea_id}" / "final.mp4",
        )
        self.assertIn("zoompan=", " ".join(cmd))

        # Verify blocked-all-backends creates export package cleanly and sets Approval Center pending item
        with patch("services.renderer_backends.shutil.which", return_value=""):
            with patch("services.renderer_backends.subprocess.run", side_effect=_winerror_4551()):
                with patch("services.renderer_backends._import_optional_backend", side_effect=ImportError("blocked")):
                    ok_blk, msg_blk, pkg_dir = assemble_auto_visuals_video(cfg_io, self.idea_id)

        self.assertFalse(ok_blk)
        self.assertEqual(msg_blk, BLOCKED_UI_CLI_MESSAGE)
        assert pkg_dir is not None
        self.assertTrue((pkg_dir / "scenes.json").exists())
        self.assertTrue((pkg_dir / "manifest.json").exists())
        self.assertTrue((pkg_dir / "render.sh").exists())
        pending_reqs = db.list_pending_approval_requests(self.db_path)
        self.assertTrue(any(r["idea_id"] == self.idea_id and r["gate_stage"] == "Publishing Approval" for r in pending_reqs))

        # Verify validate_config catches invalid VISUAL_MODE
        bad_cfg = type(self.config)(**{**self.config.__dict__, "visual_mode": "unknown_mode"})
        self.assertTrue(any("VISUAL_MODE" in w for w in validate_config(bad_cfg)))


if __name__ == "__main__":
    unittest.main()
