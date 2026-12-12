"""Phase 1 hardening tests: migrations, approval invalidation, stage guards, upload safety, analytics."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


from config.settings import load_config
from core import database as db
from core.exceptions import WorkflowPolicyError
from core.logger import reset_logging
from services.project_service import (
    move_project_stage,
    save_script,
    submit_approval_decision,
)
from services.seo_service import confirm_metadata_preview, save_seo_package
from services.thumbnail_service import create_thumbnail_variations
from services.youtube_analytics_service import fetch_video_analytics_report
from services.youtube_auth import save_tokens
from services.youtube_data_service import upload_approved_video


class TestPhase1Hardening(unittest.TestCase):
    """Verify workflow/approval integrity, DB migrations, upload guards, and analytics linking."""

    def setUp(self) -> None:
        # The channel duplicate-title lookup has its own test; keep these tests' mocked API replies for the upload.
        _title_patch = patch("services.youtube_data_service.find_same_title_on_channel", return_value=None)
        _title_patch.start()
        self.addCleanup(_title_patch.stop)
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "hardening.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "logs_dir": self.tmp / "logs",
                "credentials_dir": self.tmp / "credentials",
                "thumbnails_dir": self.tmp / "content" / "thumbnails",
                "drafts_dir": self.tmp / "content" / "drafts",
                "ffmpeg_enabled": False,
            }
        )
        for folder in (
            self.config.logs_dir,
            self.config.credentials_dir,
            self.config.thumbnails_dir,
            self.config.drafts_dir,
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

    def test_live_db_copy_migrates_cleanly_preserving_rows(self) -> None:
        live_db = Path(__file__).resolve().parent.parent / "data" / "youtube_studio.db"
        if not live_db.exists():
            self.skipTest("No live DB present")

        copy_db = self.tmp / "live_copy.db"
        shutil.copy2(live_db, copy_db)
        try:
            db.init_db(copy_db)
            conn = sqlite3.connect(str(copy_db))
            cur = conn.cursor()
            migrations = [r[0] for r in cur.execute("SELECT version FROM schema_migrations").fetchall()]
            self.assertIn("002_hybrid_automation_schema", migrations)
            ideas_count = cur.execute("SELECT COUNT(*) FROM video_ideas").fetchone()[0]
            self.assertGreaterEqual(ideas_count, 1)
            conn.close()
        finally:
            url = db.get_database_url(copy_db)
            eng = db._ENGINE_CACHE.pop(url, None)
            db._SESSION_CACHE.pop(url, None)
            if eng is not None:
                eng.dispose()

    def test_stage_skip_across_disabled_render_is_blocked(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Skip Guard")
        move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        submit_approval_decision(self.db_path, idea_id, "Topic Approval", "Approved", "ok", ffmpeg_enabled=False)
        db.upsert_script(self.db_path, idea_id, "Skip Guard", "Hook line.", 2)
        move_project_stage(self.db_path, idea_id, "Script Approval", ffmpeg_enabled=False)
        submit_approval_decision(self.db_path, idea_id, "Script Approval", "Approved", "ok", ffmpeg_enabled=False)

        mp3 = self.tmp / "vo.mp3"
        srt = self.tmp / "vo.srt"
        mp3.write_bytes(b"ID3")
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHook\n", encoding="utf-8")
        db.upsert_voiceover(self.db_path, idea_id, audio_path=str(mp3), subtitle_path=str(srt), duration_seconds=2.0)
        ok_vis, _ = move_project_stage(self.db_path, idea_id, "Visuals", ffmpeg_enabled=False)
        self.assertTrue(ok_vis)

        # Must block jumping from Visuals directly to Final Preview or Publishing Approval
        ok_fp, msg_fp = move_project_stage(self.db_path, idea_id, "Final Preview", ffmpeg_enabled=False)
        self.assertFalse(ok_fp)
        self.assertIn("ffmpeg", msg_fp.lower())

        ok_pa, msg_pa = move_project_stage(self.db_path, idea_id, "Publishing Approval", ffmpeg_enabled=False)
        self.assertFalse(ok_pa)
        self.assertIn("ffmpeg", msg_pa.lower())

    def test_script_edit_and_rewind_invalidate_downstream_approvals(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Invalidation Test")
        move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        submit_approval_decision(self.db_path, idea_id, "Topic Approval", "Approved", "ok", ffmpeg_enabled=False)
        save_script(self.db_path, idea_id, "Initial draft content", "Invalidation Test")
        move_project_stage(self.db_path, idea_id, "Script Approval", ffmpeg_enabled=False)
        submit_approval_decision(self.db_path, idea_id, "Script Approval", "Approved", "ok", ffmpeg_enabled=False)

        script_ok, _ = db.has_stage_approval(self.db_path, idea_id, ("Script Approval",))
        self.assertTrue(script_ok)

        # Editing script must supersede Script Approval and bump script version
        save_script(self.db_path, idea_id, "Updated script content", "Invalidation Test")
        script_ok_after, _ = db.has_stage_approval(self.db_path, idea_id, ("Script Approval",))
        self.assertFalse(script_ok_after)
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        self.assertEqual(idea["script_version"], 2)

        # Re-approve Script Approval, add dummy VO, then test rewind from SEO -> Visuals
        submit_approval_decision(self.db_path, idea_id, "Script Approval", "Approved", "ok", ffmpeg_enabled=False)
        mp3 = self.tmp / "vo2.mp3"
        srt = self.tmp / "vo2.srt"
        mp3.write_bytes(b"ID3")
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHook\n", encoding="utf-8")
        db.upsert_voiceover(self.db_path, idea_id, audio_path=str(mp3), subtitle_path=str(srt), duration_seconds=2.0)

        # Pending Publishing Approval is superseded if rewound to Visuals
        db.create_pending_approval_request(self.db_path, idea_id, "Publishing Approval")
        self.assertEqual(len(db.list_pending_approval_requests(self.db_path, "Publishing Approval")), 1)
        db.update_video_idea_fields(self.db_path, idea_id, current_stage="SEO", stage_status="In Progress")
        ok_rw, msg_rw = move_project_stage(self.db_path, idea_id, "Visuals", ffmpeg_enabled=False)
        self.assertTrue(ok_rw, msg=msg_rw)
        self.assertEqual(len(db.list_pending_approval_requests(self.db_path, "Publishing Approval")), 0)

    @patch("services.youtube_client.requests.request")
    def test_upload_guards_duplicate_privacy_escalation_and_analytics_linking(self, mock_req: MagicMock) -> None:
        save_tokens(
            self.config,
            {"access_token": "TOKEN", "refresh_token": "REF", "expires_at": int(time.time()) + 3600},
        )
        idea_id = db.create_video_idea(self.db_path, title="Snapshot Guard Demo", category="AI")
        draft_mp4 = self.config.drafts_dir / "idea_snap.mp4"
        draft_mp4.write_bytes(b"MP4DATA" * 300)
        db.upsert_generated_video_notes(
            self.db_path, idea_id=idea_id, output_path=str(draft_mp4), preview_approved=True, status="Ready"
        )
        save_seo_package(
            self.db_path,
            idea_id=idea_id,
            seo_title="Snapshot Guard Demo",
            seo_description="Detailed grounded video description for testing snapshot and analytics linking.",
            seo_tags="ai, python",
            seo_hashtags="#AI #Python",
            seo_chapters="00:00 Intro",
        )
        confirm_metadata_preview(self.db_path, idea_id)
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        create_thumbnail_variations(self.config, idea, format_type="16:9 Long-form")

        # Approve at Publishing Approval with intended_privacy="private"
        submit_approval_decision(
            self.db_path, idea_id, "Publishing Approval", "Approved", "Ship private", ffmpeg_enabled=False
        )

        # Privacy escalation from private -> public must fail
        with self.assertRaises(WorkflowPolicyError):
            upload_approved_video(
                self.config, idea_id, privacy_status="public", allow_public_override=True
            )

        # Tampering with MP4 file after approval must fail
        draft_mp4.write_bytes(b"TAMPERED" * 300)
        with self.assertRaises(WorkflowPolicyError):
            upload_approved_video(self.config, idea_id, privacy_status="private")

        # Re-approve updated file and perform valid upload
        submit_approval_decision(
            self.db_path, idea_id, "Publishing Approval", "Approved", "Re-approved", ffmpeg_enabled=False
        )
        init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example.com/s"})
        up_resp = MagicMock(status_code=200)
        up_resp.json.return_value = {"id": "YT_LINKED_123"}
        thumb_resp = MagicMock(status_code=200)
        thumb_resp.json.return_value = {"items": [{}]}
        mock_req.side_effect = [init_resp, up_resp, thumb_resp]

        res = upload_approved_video(self.config, idea_id, privacy_status="private")
        self.assertEqual(res["video_id"], "YT_LINKED_123")

        # Duplicate upload must be blocked
        with self.assertRaises(WorkflowPolicyError):
            upload_approved_video(self.config, idea_id, privacy_status="private")

        # Analytics sync links youtube_video_id -> idea_id and upserts without duplicates
        an_resp = MagicMock(status_code=200)
        an_resp.json.return_value = {
            "columnHeaders": [
                {"name": "video"},
                {"name": "views"},
                {"name": "estimatedMinutesWatched"},
                {"name": "averageViewDuration"},
                {"name": "subscribersGained"},
                {"name": "likes"},
                {"name": "comments"},
            ],
            "rows": [["YT_LINKED_123", 100, 200.0, 90.0, 2, 10, 1]],
        }
        mock_req.side_effect = [an_resp, an_resp]
        fetch_video_analytics_report(self.config, "2026-12-01", "2026-12-08")
        fetch_video_analytics_report(self.config, "2026-12-01", "2026-12-08")
        records = db.list_analytics_records(self.db_path)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["idea_id"], idea_id)


if __name__ == "__main__":
    unittest.main()
