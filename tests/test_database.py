"""Independent unit tests for SQLAlchemy models, SQLite storage, validation, and workflow."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core import database as db
from core.models import Analytics, PublishingHistory, VideoIdea
from core.workflow import validate_stage_transition
from services import project_service as ps


class TestDatabaseAndWorkflow(unittest.TestCase):
    """Verify SQLAlchemy SQLite schema, CRUD, validation, and policy gates."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "studio_test.db"
        db.init_db(self.db_path)

    def tearDown(self) -> None:
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_all_core_models_initialized_and_empty_analytics(self) -> None:
        counts = db.get_model_row_counts(self.db_path)
        self.assertEqual(len(counts), 10)
        self.assertEqual(counts["Analytics"], 0)
        self.assertEqual(counts["Publishing History"], 0)
        self.assertEqual(counts["Research References"], 0)
        self.assertEqual(counts["Media Assets"], 0)

    def test_validation_rejects_empty_title(self) -> None:
        ok, msg, idea_id = ps.create_topic_project(self.db_path, title="   ")
        self.assertFalse(ok)
        self.assertIn("required", msg.lower())
        self.assertIsNone(idea_id)

    def test_workflow_persistence_across_models(self) -> None:
        ok, _, idea_id = ps.create_topic_project(
            self.db_path,
            title="Modular Python Studio",
            niche="Developer Tools",
            scheduled_date="2026-12-20",
        )
        self.assertTrue(ok)
        assert idea_id is not None

        ok, _ = ps.move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        self.assertTrue(ok)

        ok, _ = ps.submit_approval_decision(
            self.db_path, idea_id, "Topic Approval", "Approved", "Good scope", ffmpeg_enabled=False
        )
        self.assertTrue(ok)

        ok, _ = ps.save_script(self.db_path, idea_id, "Hook and intro content", "Modular Python Studio")
        self.assertTrue(ok)

        ok, _ = ps.save_voiceover_notes(self.db_path, idea_id, "Steady narration")
        self.assertTrue(ok)

        ok, _ = ps.save_video_notes(self.db_path, idea_id, "Screen capture plan")
        self.assertTrue(ok)

        ok, _ = ps.save_thumbnail_info(self.db_path, idea_id, "Dark minimal UI", "SQLite + Python")
        self.assertTrue(ok)

        ok, _ = ps.save_seo_info(self.db_path, idea_id, "Modular Studio", "Description", "python,sqlite")
        self.assertTrue(ok)

        idea = db.get_video_idea(self.db_path, idea_id)
        self.assertIsNotNone(idea)
        assert idea is not None
        self.assertEqual(idea["current_stage"], "Script")
        self.assertEqual(idea["script_word_count"], 4)
        self.assertEqual(idea["seo_title"], "Modular Studio")

        counts = db.get_model_row_counts(self.db_path)
        self.assertEqual(counts["Video Ideas"], 1)
        self.assertEqual(counts["Scripts"], 1)
        self.assertEqual(counts["Voiceovers"], 1)
        self.assertEqual(counts["Generated Videos"], 1)
        self.assertEqual(counts["Thumbnails"], 1)
        self.assertEqual(counts["Approval Requests"], 1)
        self.assertEqual(counts["Analytics"], 0)

    def test_ffmpeg_policy_blocks_video_production_transition(self) -> None:
        allowed, reason = validate_stage_transition("Video Rendering", "Thumbnail", ffmpeg_enabled=False)
        self.assertFalse(allowed)
        self.assertIn("ffmpeg", reason.lower())

    def test_orm_tables_queryable_directly(self) -> None:
        with db.session_scope(self.db_path) as session:
            self.assertEqual(session.query(VideoIdea).count(), 0)
            self.assertEqual(session.query(PublishingHistory).count(), 0)
            self.assertEqual(session.query(Analytics).count(), 0)

    def test_topic_approval_pending_reject_and_approve_persistence(self) -> None:
        ok, _, idea_id = ps.create_topic_project(self.db_path, title="Topic Approval Gate Check")
        self.assertTrue(ok)
        assert idea_id is not None

        ok_sub, _ = ps.submit_for_approval(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        self.assertTrue(ok_sub)
        pending = db.list_pending_approval_requests(self.db_path, gate_stage="Topic Approval")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["idea_id"], idea_id)
        self.assertEqual(pending[0]["decision"], "Pending")

        # Duplicate submit must not create duplicate Pending ApprovalRequest
        ok_dup, _ = ps.submit_for_approval(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        self.assertTrue(ok_dup)
        self.assertEqual(len(db.list_pending_approval_requests(self.db_path, gate_stage="Topic Approval")), 1)

        # Reject must block downstream stage transitions
        ok_rej, _ = ps.submit_approval_decision(
            self.db_path, idea_id, "Topic Approval", "Rejected", "Needs narrower angle", ffmpeg_enabled=False
        )
        self.assertTrue(ok_rej)
        self.assertEqual(len(db.list_pending_approval_requests(self.db_path, gate_stage="Topic Approval")), 0)
        ok_blocked, msg_blocked = ps.move_project_stage(self.db_path, idea_id, "Script", ffmpeg_enabled=False)
        self.assertFalse(ok_blocked)
        self.assertIn("rejected", msg_blocked.lower())


if __name__ == "__main__":
    unittest.main()
