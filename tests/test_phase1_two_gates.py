"""Phase 1: two approval gates, production starts after Topic Approval, no video means no approval."""

from __future__ import annotations

import dataclasses
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from config.settings import load_config
from core import database as db
from core.logger import reset_logging
from core.models import PipelineJob
from core.workflow import gate_display_name
from services.job_queue_service import list_pipeline_jobs
from services.orchestrator_service import run_automated_production_for_idea
from services.project_service import _is_script_approval_required, move_project_stage, submit_approval_decision
from services.scheduler_service import queue_production_after_topic_approval
from services.video_production_service import attach_external_render
from tests.test_job_queue_and_worker import _HybridAIStub, _HybridTTSStub


class TestTwoGateWorkflow(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "phase1.db"
        db.init_db(self.db_path)
        base_cfg = load_config()
        self.config = dataclasses.replace(
            base_cfg,
            db_path=self.db_path,
            logs_dir=self.tmp / "logs",
            audio_dir=self.tmp / "content" / "audio",
            subtitles_dir=self.tmp / "content" / "subtitles",
            assets_dir=self.tmp / "content" / "assets",
            thumbnails_dir=self.tmp / "content" / "thumbnails",
            previews_dir=self.tmp / "content" / "previews",
            drafts_dir=self.tmp / "content" / "drafts",
            ffmpeg_enabled=True,
            automation_enabled=False,
            automation_mode="hybrid",
            gemini_api_key_set=False,
            pexels_api_key_set=False,
            pixabay_api_key_set=False,
        )
        for folder in (
            self.config.logs_dir, self.config.audio_dir, self.config.subtitles_dir, self.config.assets_dir,
            self.config.thumbnails_dir, self.config.previews_dir, self.config.drafts_dir,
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

    def _approved_topic(self, title: str = "Two gate topic") -> int:
        idea_id = db.create_video_idea(self.db_path, title=title)
        move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=True)
        ok, msg = submit_approval_decision(self.db_path, idea_id, "Topic Approval", "Approved", "Go", ffmpeg_enabled=True)
        self.assertTrue(ok, msg)
        return idea_id

    # --- Gate policy -------------------------------------------------------------------------------

    def test_script_approval_is_off_by_default_and_follows_settings(self) -> None:
        with patch.dict(os.environ, {"HYBRID_REQUIRE_SCRIPT_APPROVAL": ""}):
            self.assertFalse(_is_script_approval_required(self.db_path))
        with patch.dict(os.environ, {"HYBRID_REQUIRE_SCRIPT_APPROVAL": "true"}):
            self.assertTrue(_is_script_approval_required(self.db_path))
            # The Settings toggle wins over .env.
            db.set_preference(self.db_path, "hybrid_require_script_approval", "false")
            self.assertFalse(_is_script_approval_required(self.db_path))

    def test_final_gate_is_shown_as_final_video_approval(self) -> None:
        self.assertEqual(gate_display_name("Publishing Approval"), "Final Video Approval")
        self.assertEqual(gate_display_name("Topic Approval"), "Topic Approval")

    # --- Production starts after Topic Approval ----------------------------------------------------

    def test_topic_approval_queues_production_once(self) -> None:
        idea_id = self._approved_topic()
        ok, msg = queue_production_after_topic_approval(self.config, idea_id)
        self.assertTrue(ok, msg)
        ok2, msg2 = queue_production_after_topic_approval(self.config, idea_id)
        self.assertTrue(ok2)
        self.assertIn("already queued", msg2)
        jobs = [j for j in list_pipeline_jobs(self.db_path) if j["job_type"] == "production_pipeline" and j["idea_id"] == idea_id]
        self.assertEqual(len(jobs), 1)

    def test_manual_or_paused_mode_does_not_queue_production(self) -> None:
        idea_id = self._approved_topic()
        for mode in ("manual", "paused"):
            ok, msg = queue_production_after_topic_approval(dataclasses.replace(self.config, automation_mode=mode), idea_id)
            self.assertFalse(ok)
            self.assertIn(mode, msg)
        with db.session_scope(self.db_path) as session:
            self.assertEqual(session.query(PipelineJob).count(), 0)

    # --- No finished video, no Final Video Approval ------------------------------------------------

    def test_production_stops_before_final_approval_when_rendering_is_off(self) -> None:
        idea_id = self._approved_topic("Rendering off")
        ok, msg = run_automated_production_for_idea(
            dataclasses.replace(self.config, ffmpeg_enabled=False, visual_mode="manual"),
            idea_id,
            tts_provider_instance=_HybridTTSStub(),
            ai_provider_instance=_HybridAIStub(),
            require_script_approval=False,
        )
        self.assertFalse(ok)
        self.assertIn("no MP4", msg)
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        self.assertEqual(idea["current_stage"], "Video Rendering")
        self.assertEqual(idea["stage_status"], "Blocked")
        notes = db.list_notifications(self.db_path)
        self.assertFalse(any("Ready for Publishing Approval" in n.get("title", "") for n in notes))

    def test_export_package_folder_does_not_count_as_a_video(self) -> None:
        idea_id = self._approved_topic("Export only")
        export_dir = self.config.drafts_dir / f"video_{idea_id}"
        export_dir.mkdir(parents=True)
        (export_dir / "manifest.json").write_text("{}", encoding="utf-8")
        db.upsert_generated_video_notes(
            self.db_path, idea_id, output_path=str(export_dir), status="Export Package Ready",
            engine="Export Package (No Local Backend)",
        )
        db.update_video_idea_fields(self.db_path, idea_id, metadata_preview_approved=1, current_stage="SEO")
        ok, msg = move_project_stage(self.db_path, idea_id, "Final Preview", ffmpeg_enabled=True)
        self.assertFalse(ok)

    def test_attach_external_render_rejects_bad_files(self) -> None:
        idea_id = self._approved_topic("Attach")
        not_mp4 = self.tmp / "clip.mov"
        not_mp4.write_bytes(b"x" * 10)
        ok, msg, _ = attach_external_render(self.config, idea_id, not_mp4)
        self.assertFalse(ok)
        broken = self.tmp / "broken.mp4"
        broken.write_bytes(b"not really a video" * 50)
        ok, msg, path = attach_external_render(self.config, idea_id, broken)
        self.assertFalse(ok, msg)
        self.assertIsNone(path)
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        self.assertFalse(idea.get("video_output_path"))


    def test_saving_video_notes_keeps_aspect_ratio_and_music(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Vertical short")
        db.upsert_generated_video_notes(
            self.db_path, idea_id, aspect_ratio="9:16", resolution="1080x1920",
            background_music_path="music/track.mp3", subtitle_path="subs.srt",
        )
        # A later save that only updates the status must not reset the shape to 16:9.
        db.upsert_generated_video_notes(self.db_path, idea_id, status="Ready")
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        self.assertEqual(idea["video_aspect_ratio"], "9:16")
        self.assertEqual(idea["video_resolution"], "1080x1920")
        with db.session_scope(self.db_path) as session:
            from core.models import GeneratedVideo

            gv = session.query(GeneratedVideo).filter_by(idea_id=idea_id).one()
            self.assertTrue(gv.background_music_path.replace("\\", "/").endswith("music/track.mp3"))
            self.assertTrue(gv.subtitle_path.endswith("subs.srt"))


if __name__ == "__main__":
    unittest.main()
