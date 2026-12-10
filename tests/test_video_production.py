"""Independent tests for Video Production assets, timeline sync, validation, preview & drafts."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from config.settings import load_config
from core import database as db
from services.asset_service import save_uploaded_authorized_asset
from services.video_production_service import (
    approve_production_preview,
    build_ffmpeg_render_command,
    render_video_artifact,
    save_production_plan,
)


class TestVideoProductionPipeline(unittest.TestCase):
    """Verify licensed assets, 9:16/16:9 sync, validation, preview gate & FFmpeg policy."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "vp_test.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "ffmpeg_enabled": False,
                "audio_dir": self.tmp / "content" / "audio",
                "subtitles_dir": self.tmp / "content" / "subtitles",
                "assets_dir": self.tmp / "content" / "assets",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
            }
        )
        for folder in (
            self.config.audio_dir,
            self.config.subtitles_dir,
            self.config.assets_dir,
            self.config.previews_dir,
            self.config.drafts_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

        self.idea_id = db.create_video_idea(self.db_path, title="Faceless Shorts Test")
        db.upsert_script(
            self.db_path,
            idea_id=self.idea_id,
            title="Faceless Shorts Test",
            content="Hook line here.\nScene one narration words.",
            word_count=7,
            format_type="Shorts (30-60s)",
            scenes_json=json.dumps(
                [
                    {"scene_number": 1, "narration": "Hook line here.", "visuals": "Slide 1"},
                    {"scene_number": 2, "narration": "Scene one narration words here.", "visuals": "Slide 2"},
                ]
            ),
        )

        # Create dummy MP3 and SRT files
        self.mp3 = self.config.audio_dir / "test.mp3"
        self.mp3.write_bytes(b"ID3dummy")
        self.srt = self.config.subtitles_dir / "test.srt"
        self.srt.write_text(
            "1\n00:00:00,000 --> 00:00:32,000\nHook line here.\n",
            encoding="utf-8",
        )
        db.upsert_voiceover(
            self.db_path,
            idea_id=self.idea_id,
            audio_path=str(self.mp3),
            subtitle_path=str(self.srt),
            duration_seconds=32.0,
            status="Generated (MP3 + SRT)",
        )

    def tearDown(self) -> None:
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def _make_png_bytes(self, width: int, height: int) -> bytes:
        img_path = self.tmp / f"tmp_{width}x{height}.png"
        Image.new("RGB", (width, height), color=(30, 60, 90)).save(img_path)
        return img_path.read_bytes()

    def test_unlicensed_asset_rejected_and_authorized_accepted(self) -> None:
        png = self._make_png_bytes(1080, 1920)
        ok_bad, msg_bad, _ = save_uploaded_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            filename="bad.png",
            raw_bytes=png,
            asset_type="image",
            license_status="Unverified",
        )
        self.assertFalse(ok_bad)
        self.assertIn("unauthorized", msg_bad.lower())

        ok_missing_src, _, _ = save_uploaded_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            filename="stock_no_source.png",
            raw_bytes=png,
            asset_type="image",
            license_status="Royalty-Free Licensed",
            license_source="",
        )
        self.assertFalse(ok_missing_src)

        ok_good, _, asset_id = save_uploaded_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            filename="slide1.png",
            raw_bytes=png,
            asset_type="image",
            license_status="Original Creation",
            scene_number=1,
        )
        self.assertTrue(ok_good)
        self.assertIsNotNone(asset_id)

    def test_9_16_and_16_9_validation_command_and_draft_path(self) -> None:
        png = self._make_png_bytes(1080, 1920)
        ok_img, _, _ = save_uploaded_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            filename="vertical_slide.png",
            raw_bytes=png,
            asset_type="image",
            license_status="Original Creation",
            scene_number=1,
        )
        self.assertTrue(ok_img)

        music_path = self.tmp / "bgm.mp3"
        music_path.write_bytes(b"ID3music")
        from services.asset_service import register_authorized_asset

        ok_mus, _, _ = register_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            asset_type="music",
            file_path=music_path,
            license_status="Royalty-Free Licensed",
            license_source="YouTube Audio Library",
        )
        self.assertTrue(ok_mus)

        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None

        ok_plan, _, timeline, report = save_production_plan(
            config=self.config,
            idea=idea,
            aspect_ratio="9:16",
            resolution="1080x1920",
            transition_style="fade",
            music_path=str(music_path),
            music_volume=0.15,
            production_notes="Vertical Shorts render plan",
        )
        self.assertTrue(ok_plan)
        self.assertTrue(report.passed, msg=report.errors)
        self.assertEqual(len(timeline["scenes"]), 2)

        out_path = self.config.drafts_dir / "idea_1_9x16_test.mp4"
        cmd = build_ffmpeg_render_command("ffmpeg", timeline, out_path)
        joined = " ".join(cmd)
        self.assertIn("1080:1920", joined)
        self.assertIn("xfade=transition=fade", joined)
        self.assertIn("subtitles=", joined)
        self.assertIn("amix=inputs=2", joined)

        # Policy blocks live FFmpeg execution while ffmpeg_enabled=False
        ok_render, msg_render, _ = render_video_artifact(
            config=self.config,
            idea=idea,
            aspect_ratio="9:16",
            resolution="1080x1920",
            transition_style="fade",
            music_path=str(music_path),
            preview_only=True,
        )
        self.assertFalse(ok_render)
        self.assertIn("disabled", msg_render.lower())

        # Preview approval updates SQLite cleanly
        ok_app, _ = approve_production_preview(self.config, self.idea_id)
        self.assertTrue(ok_app)
        refreshed = db.get_video_idea(self.db_path, self.idea_id)
        assert refreshed is not None
        self.assertTrue(refreshed["video_preview_approved"])
        self.assertIn("content", refreshed["video_output_path"])
        self.assertIn("drafts", refreshed["video_output_path"])

    def test_asset_conditional_validation_extensions_size_limit_and_licenses(self) -> None:
        from core.exceptions import MediaValidationError
        from services.asset_service import (
            MAX_ASSET_FILE_BYTES,
            save_uploaded_authorized_asset,
            validate_asset_submission,
            verify_assets_for_production,
        )

        # Extension mismatch rejected across types
        png = self._make_png_bytes(1080, 1920)
        ok_bad_vid, msg_bad_vid, _ = save_uploaded_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            filename="clip.png",
            raw_bytes=png,
            asset_type="Video",
            license_status="Original Creation",
            usage_location="Shared / Background Music",
        )
        self.assertFalse(ok_bad_vid)
        self.assertIn("mp4, mov", msg_bad_vid.lower())

        ok_bad_aud, msg_bad_aud, _ = save_uploaded_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            filename="song.mp4",
            raw_bytes=b"MP4DATA",
            asset_type="Music / Audio",
            license_status="Original Creation",
            usage_location="Shared / Background Music",
        )
        self.assertFalse(ok_bad_aud)
        self.assertIn("mp3, wav", msg_bad_aud.lower())

        # Over 200 MB rejected cleanly
        with self.assertRaises(MediaValidationError) as ctx_size:
            validate_asset_submission(
                asset_type="Image",
                license_status="Original Creation",
                usage_location="Shared / Background Music",
                filename="huge.png",
                file_size_bytes=MAX_ASSET_FILE_BYTES + 1,
            )
        self.assertIn("200 mb", str(ctx_size.exception).lower())

        # Specific Scene forces scene_number >= 1; Shared forces None
        _, _, scene_shared, _ = validate_asset_submission(
            asset_type="Image",
            license_status="Original Creation",
            usage_location="Shared / Background Music",
            scene_number=5,
            filename="shared.webp",
            file_size_bytes=128,
        )
        self.assertIsNone(scene_shared)

        with self.assertRaises(MediaValidationError):
            validate_asset_submission(
                asset_type="Image",
                license_status="Original Creation",
                usage_location="Specific Scene",
                scene_number=0,
                filename="scene.png",
                file_size_bytes=128,
            )

        # All new license options requiring source work and persist cleanly
        for idx, lic in enumerate(
            ("Royalty-Free", "Creative Commons", "Licensed / Purchased", "Public Domain", "Authorized Permission"),
            start=1,
        ):
            ok_missing, _, _ = save_uploaded_authorized_asset(
                config=self.config,
                idea_id=self.idea_id,
                filename=f"missing_{idx}.png",
                raw_bytes=png,
                asset_type="Image",
                license_status=lic,
                license_source="",
                usage_location="Specific Scene",
                scene_number=idx,
            )
            self.assertFalse(ok_missing)

            ok_saved, _, aid = save_uploaded_authorized_asset(
                config=self.config,
                idea_id=self.idea_id,
                filename=f"valid_{idx}.png",
                raw_bytes=png,
                asset_type="Image",
                license_status=lic,
                license_source=f"Verified Source {idx}",
                rights_notes="Attribution verified",
                usage_location="Specific Scene",
                scene_number=idx,
            )
            self.assertTrue(ok_saved)
            self.assertIsNotNone(aid)

        # Existing/legacy licenses remain valid
        assets = db.list_media_assets(self.db_path, self.idea_id)
        legacy_fake_entry = {**assets[0], "license_status": "Royalty-Free Licensed"}
        ok_verify, errs = verify_assets_for_production([*assets, legacy_fake_entry])
        self.assertTrue(ok_verify, msg=errs)


if __name__ == "__main__":
    unittest.main()
