"""Tests for Phase 3: multi-scene visual sourcing, licensing attribution, and quality audit."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from config.settings import load_config
from core import database as db
from core.logger import reset_logging
from services.project_service import move_project_stage, submit_approval_decision
from services.quality_audit_service import run_quality_audit
from services.seo_service import confirm_metadata_preview, generate_local_seo_package, save_seo_package
from services.thumbnail_service import create_thumbnail_variations
from services.visual_sourcing_service import collect_asset_attributions, source_visual_assets_for_idea
from tests.render_fakes import attach_fake_video, fake_rendering, write_test_voice


class TestVisualSourcingAndQualityAudit(unittest.TestCase):
    """Verify multi-scene visual card generation, attributions, and QA scorecard."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "qa_test.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "logs_dir": self.tmp / "logs",
                "assets_dir": self.tmp / "content" / "assets",
                "thumbnails_dir": self.tmp / "content" / "thumbnails",
                "audio_dir": self.tmp / "content" / "audio",
                "subtitles_dir": self.tmp / "content" / "subtitles",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
                "ffmpeg_enabled": False,
                "pexels_api_key_set": False,
            }
        )
        for folder in (
            self.config.logs_dir,
            self.config.assets_dir,
            self.config.thumbnails_dir,
            self.config.audio_dir,
            self.config.subtitles_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_multi_scene_visual_sourcing_and_quality_audit_scorecard(self) -> None:
        idea_id = db.create_video_idea(
            self.db_path,
            title="3 Scene Python Shorts",
            category="Digital Skills",
            target_format="Shorts (30-60s)",
        )
        move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        submit_approval_decision(self.db_path, idea_id, "Topic Approval", "Approved", "ok", ffmpeg_enabled=False)

        db.upsert_script(
            self.db_path,
            idea_id=idea_id,
            title="3 Scene Python Shorts",
            content=(
                "Scene 1 hook line for Indian college students looking to save hours daily. "
                "Scene 2 demo showing how Python automates repetitive PDF tasks reliably. "
                "Scene 3 wrap up and natural subscribe CTA."
            ),
            word_count=34,
            format_type="Shorts (30-60s)",
            scenes_json=json.dumps(
                [
                    {"scene_number": 1, "narration": "Hook line for students", "visuals": "Laptop code"},
                    {"scene_number": 2, "narration": "Automate daily PDF tasks", "visuals": "Workflow diagram"},
                    {"scene_number": 3, "narration": "Subscribe for more tips", "visuals": "CTA card"},
                ]
            ),
        )
        mp3 = self.config.audio_dir / "vo.mp3"
        srt = self.config.subtitles_dir / "vo.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:35,000\nHook line for students.\n", encoding="utf-8")
        write_test_voice(mp3, srt.read_text(encoding="utf-8"))
        db.upsert_voiceover(
            self.db_path, idea_id, audio_path=str(mp3), subtitle_path=str(srt), duration_seconds=35.0
        )

        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        created = source_visual_assets_for_idea(self.config, idea, prefer_stock_api=False)
        self.assertEqual(len(created), 3)

        assets = db.list_media_assets(self.db_path, idea_id)
        self.assertEqual(len(assets), 3)
        for a in assets:
            self.assertEqual((a["width"], a["height"]), (1080, 1920))
            with Image.open(a["file_path"]) as img:
                self.assertEqual(img.size, (1080, 1920))

        # Thumbnails & SEO
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        create_thumbnail_variations(self.config, idea, format_type="9:16 Shorts")
        pkg = generate_local_seo_package(idea)
        save_seo_package(
            self.db_path, idea_id, pkg.selected_title, pkg.description, pkg.tags, pkg.hashtags, pkg.chapters
        )
        confirm_metadata_preview(self.db_path, idea_id)

        # Without a finished MP4 the audit must block ...
        qa_no_video = run_quality_audit(self.config, idea_id, save_to_db=False)
        self.assertTrue(any("No finished MP4" in b for b in qa_no_video.blocking_issues))
        # ... and pass once one exists.
        attach_fake_video(self.config, idea_id, "9:16")
        with fake_rendering():
            qa = run_quality_audit(self.config, idea_id, save_to_db=True)
        self.assertEqual(qa.blocking_issues, [])
        self.assertGreaterEqual(qa.score, 80.0)
        persisted = db.get_latest_quality_report(self.db_path, idea_id)
        self.assertIsNotNone(persisted)

    def test_stock_attribution_collection(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Attribution Test")
        db.add_media_asset(
            self.db_path,
            idea_id=idea_id,
            asset_type="image",
            file_path=str(self.tmp / "img.jpg"),
            license_status="Royalty-Free",
            license_source="https://pexels.com/photo/1",
            attribution_text="Photo by Alice on Pexels",
        )
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        attrs = collect_asset_attributions(idea)
        self.assertEqual(attrs, ["Photo by Alice on Pexels"])

    def test_publishing_approval_requires_a_passing_quality_audit(self) -> None:
        """Final Preview cannot be sent for publishing sign-off without clean QA."""
        idea_id = db.create_video_idea(self.db_path, title="QA Gate Test")
        move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        submit_approval_decision(
            self.db_path, idea_id, "Topic Approval", "Approved", "ready", ffmpeg_enabled=False
        )
        db.update_video_idea_fields(self.db_path, idea_id, metadata_preview_approved=1)
        db.create_thumbnail_variant(
            self.db_path,
            idea_id,
            variant_label="QA fixture",
            format_type="16:9 Long-form",
            concept_notes="fixture",
            overlay_text="QA",
            subtitle_text="",
            theme_palette="blue",
            brand_name="Studio",
            image_path=str(self.tmp / "fixture.png"),
            width=1280,
            height=720,
        )
        db.update_video_idea_fields(
            self.db_path,
            idea_id,
            current_stage="Final Preview",
            stage_status="Ready",
        )

        no_video, message = move_project_stage(
            self.db_path, idea_id, "Publishing Approval", ffmpeg_enabled=False, require_script_approval=False
        )
        self.assertFalse(no_video)
        self.assertIn("no finished MP4", message)
        attach_fake_video(self.config, idea_id)

        blocked, message = move_project_stage(
            self.db_path,
            idea_id,
            "Publishing Approval",
            ffmpeg_enabled=False,
            require_script_approval=False,
        )
        self.assertFalse(blocked)
        self.assertIn("Quality & Compliance Audit", message)

        db.save_quality_report(
            self.db_path,
            idea_id,
            overall_status="passed",
            score=100.0,
            checks=[],
            blocking_issues=[],
        )
        advanced, message = move_project_stage(
            self.db_path,
            idea_id,
            "Publishing Approval",
            ffmpeg_enabled=False,
            require_script_approval=False,
        )
        self.assertTrue(advanced, message)


if __name__ == "__main__":
    unittest.main()
