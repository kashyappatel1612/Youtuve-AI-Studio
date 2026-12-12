"""Stage 0 & Stage 1 foundation tests run on a disposable copy of the real SQLite database."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config.settings import load_config
from core import database as db
from core.models import PublishScheduleQueue
from core.exceptions import WorkflowPolicyError
from core.workflow_view import (
    HOME_BUCKETS,
    WORKSPACE_STEPS,
    get_action_item_for_video,
    get_four_approval_checks,
    get_home_bucket,
    get_workspace_step_states,
)
from services.project_service import invalidate_downstream_approvals, move_project_stage, submit_approval_decision
from services.publishing_scheduler_service import process_single_scheduled_publish
from services.youtube_data_service import upload_approved_video
from ui.layout import PAGE_DEFINITIONS, PAGE_NAMES

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_DB_PATH = REPO_ROOT / "data" / "youtube_studio.db"


class _DummyCtx:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _SessionState(dict):
    def __getattr__(self, name: str):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value) -> None:
        self[name] = value


def _build_st_stub() -> MagicMock:
    st_stub = MagicMock()
    st_stub.session_state = _SessionState()
    st_stub.columns.side_effect = lambda spec, **kwargs: [
        _DummyCtx() for _ in range(spec if isinstance(spec, int) else len(spec))
    ]
    st_stub.tabs.side_effect = lambda labels: [_DummyCtx() for _ in labels]
    st_stub.expander.side_effect = lambda *a, **k: _DummyCtx()
    st_stub.container.side_effect = lambda *a, **k: _DummyCtx()
    st_stub.spinner.side_effect = lambda *a, **k: _DummyCtx()
    st_stub.popover.side_effect = lambda *a, **k: _DummyCtx()
    st_stub.form.side_effect = lambda *a, **k: _DummyCtx()
    st_stub.sidebar = _DummyCtx()
    st_stub.button.return_value = False
    st_stub.checkbox.return_value = False
    st_stub.text_input.return_value = ""
    st_stub.text_area.return_value = ""
    st_stub.selectbox.side_effect = lambda label, options, **kwargs: options[0] if options else None
    return st_stub


@contextmanager
def _copy_of_real_db():
    """Copy the live SQLite DB (never mutate data/youtube_studio.db) and clean up SQLAlchemy engines."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        db_copy = tmp / "youtube_studio_copy.db"
        if REAL_DB_PATH.exists():
            # SQLite's backup API (read-only on the source) includes rows still in the -wal file,
            # which a plain file copy misses while the app is running.
            src = sqlite3.connect(f"file:{REAL_DB_PATH.as_posix()}?mode=ro", uri=True)
            dst = sqlite3.connect(db_copy)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        db.init_db(db_copy)
        try:
            yield tmp, db_copy
        finally:
            url = db.get_database_url(db_copy)
            engine = db._ENGINE_CACHE.pop(url, None)
            db._SESSION_CACHE.pop(url, None)
            if engine is not None:
                engine.dispose()


class TestStage1FoundationAndHome(unittest.TestCase):
    """Verify Stage 1 DB schema additions, redo/schedule blocking, archive/restore, view helpers, and Home UI."""

    def test_real_db_copy_migration_preserves_rows_and_adds_columns(self) -> None:
        original_count = 0
        if REAL_DB_PATH.exists():
            conn = sqlite3.connect(REAL_DB_PATH)
            try:
                original_count = int(conn.execute("SELECT COUNT(*) FROM video_ideas").fetchone()[0])
            finally:
                conn.close()

        with _copy_of_real_db() as (_, db_copy):
            conn = sqlite3.connect(db_copy)
            try:
                cols = {row[1] for row in conn.execute("PRAGMA table_info(video_ideas)").fetchall()}
                migrations = {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
                migrated_count = int(conn.execute("SELECT COUNT(*) FROM video_ideas").fetchone()[0])
            finally:
                conn.close()

            self.assertEqual(migrated_count, original_count)
            self.assertIn("004_ui_redesign_state", migrations)
            self.assertTrue(
                {"is_archived", "archived_at", "redo_steps_json", "step_drafts_json"}.issubset(cols)
            )

    def test_ensure_schema_current_upgrades_unmigrated_db_copy(self) -> None:
        backups = sorted((REPO_ROOT / "data" / "backups").glob("youtube_studio_pre_stage1_*.db"))
        if not backups:
            self.skipTest("No pre-stage1 backup present")
        with tempfile.TemporaryDirectory() as tmpdir:
            copy_db = Path(tmpdir) / "legacy_pre_stage1.db"
            shutil.copy2(backups[0], copy_db)
            try:
                db.ensure_schema_current(copy_db)
                ideas = db.list_video_ideas(copy_db)
                self.assertIsInstance(ideas, list)
            finally:
                url = db.get_database_url(copy_db)
                eng = db._ENGINE_CACHE.pop(url, None)
                db._SESSION_CACHE.pop(url, None)
                if eng is not None:
                    eng.dispose()

    def test_archive_restore_and_draft_persistence_on_db_copy(self) -> None:
        with _copy_of_real_db() as (_, db_copy):
            idea_id = db.create_video_idea(db_copy, title="Stage 1 Archive & Draft Test")
            db.save_step_draft(db_copy, idea_id, "Topic", {"notes": "Persisted across restarts"})

            url = db.get_database_url(db_copy)
            engine = db._ENGINE_CACHE.pop(url, None)
            db._SESSION_CACHE.pop(url, None)
            if engine is not None:
                engine.dispose()

            reloaded = db.get_video_idea(db_copy, idea_id)
            assert reloaded is not None
            self.assertEqual(reloaded["step_drafts"]["Topic"]["notes"], "Persisted across restarts")

            self.assertTrue(db.archive_video_idea(db_copy, idea_id))
            active_ids = {int(row["id"]) for row in db.list_video_ideas(db_copy)}
            all_ids = {int(row["id"]) for row in db.list_video_ideas(db_copy, include_archived=True)}
            self.assertNotIn(idea_id, active_ids)
            self.assertIn(idea_id, all_ids)

            self.assertTrue(db.restore_video_idea(db_copy, idea_id))
            restored = db.get_video_idea(db_copy, idea_id)
            assert restored is not None
            self.assertFalse(restored["is_archived"])

    def test_editing_approved_step_marks_redo_cancels_schedule_and_blocks_upload(self) -> None:
        with _copy_of_real_db() as (tmp, db_copy):
            idea_id = db.create_video_idea(db_copy, title="Stage 1 Redo Block Test")
            db.upsert_script(
                db_copy,
                idea_id=idea_id,
                title="Stage 1 Redo Block Test",
                content="Original script draft for voiceover.",
                word_count=5,
                format_type="Long-form",
            )
            mp3_path = tmp / "vo.mp3"
            srt_path = tmp / "vo.srt"
            mp4_path = tmp / "final.mp4"
            thumb_path = tmp / "thumb.png"
            mp3_path.write_bytes(b"ID3test")
            srt_path.write_text("1\n00:00:00,000 --> 00:00:02,000\nTest\n", encoding="utf-8")
            mp4_path.write_bytes(b"mp4bytes")
            thumb_path.write_bytes(b"pngbytes")

            db.upsert_voiceover(
                db_copy,
                idea_id=idea_id,
                audio_path=str(mp3_path),
                subtitle_path=str(srt_path),
                duration_seconds=2.0,
            )
            db.upsert_generated_video_notes(
                db_copy,
                idea_id=idea_id,
                output_path=str(mp4_path),
                preview_path=str(mp4_path),
                preview_approved=True,
                duration_seconds=2.0,
                status="Rendered",
            )
            db.create_thumbnail_variant(
                db_copy,
                idea_id=idea_id,
                variant_label="Option A",
                format_type="Long-form",
                concept_notes="Test thumb",
                overlay_text="Test",
                subtitle_text="",
                theme_palette="Dark Blue",
                brand_name="Studio",
                image_path=str(thumb_path),
                width=1280,
                height=720,
                is_selected=True,
            )
            db.update_video_idea_fields(
                db_copy,
                idea_id,
                seo_title="SEO Title",
                seo_description="SEO Description",
                seo_tags="python,ai",
            )

            move_project_stage(db_copy, idea_id, "Topic Approval", ffmpeg_enabled=False)
            submit_approval_decision(db_copy, idea_id, "Topic Approval", "Approved", "OK", ffmpeg_enabled=False)
            move_project_stage(db_copy, idea_id, "Script Approval", ffmpeg_enabled=False)
            submit_approval_decision(db_copy, idea_id, "Script Approval", "Approved", "OK", ffmpeg_enabled=False)
            db.update_video_idea_fields(
                db_copy,
                idea_id,
                video_preview_approved=True,
                current_stage="Publishing Approval",
                stage_status="Pending Approval",
            )
            submit_approval_decision(db_copy, idea_id, "Publishing Approval", "Approved", "OK", ffmpeg_enabled=False)

            with db.session_scope(db_copy) as session:
                session.add(
                    PublishScheduleQueue(
                        idea_id=idea_id,
                        target_publish_at_utc=datetime.now(timezone.utc) + timedelta(hours=2),
                        upload_mode="upload_at_time",
                        approved_privacy="private",
                        status="scheduled",
                    )
                )

            invalidate_downstream_approvals(
                db_copy,
                idea_id,
                from_stage="Script",
                reason="Edited approved script body",
            )
            script_ok_after, _ = db.has_stage_approval(db_copy, idea_id, ("Script Approval",))
            pub_ok_after, _ = db.has_stage_approval(db_copy, idea_id, ("Publishing Approval", "Final Approval"))
            self.assertFalse(script_ok_after)
            self.assertFalse(pub_ok_after)

            updated = db.get_video_idea(db_copy, idea_id)
            assert updated is not None
            self.assertIn("Voiceover", updated["redo_steps"])
            self.assertIn("Approval", updated["redo_steps"])
            self.assertFalse(updated["video_preview_approved"])

            with db.session_scope(db_copy) as session:
                q_row = session.query(PublishScheduleQueue).filter_by(idea_id=idea_id).first()
                assert q_row is not None
                self.assertEqual(q_row.status, "cancelled")

            with patch.dict("os.environ", {"SQLITE_DB_PATH": str(db_copy), "FFMPEG_ENABLED": "false"}):
                cfg = load_config()
            with self.assertRaises(WorkflowPolicyError):
                upload_approved_video(config=cfg, idea_id=idea_id)

            submit_approval_decision(db_copy, idea_id, "Publishing Approval", "Approved", "Re-approved", ffmpeg_enabled=False)
            # Simulate a remaining downstream redo step even if approval row exists
            db.set_redo_steps(db_copy, idea_id, ["Video"])
            with self.assertRaises(WorkflowPolicyError):
                process_single_scheduled_publish(config=cfg, idea_id=idea_id)

    def test_workflow_view_helpers_map_four_approvals_eight_steps_and_buckets(self) -> None:
        self.assertEqual(len(WORKSPACE_STEPS), 8)
        self.assertEqual(HOME_BUCKETS, ("Idea", "In production", "Ready", "Published"))
        self.assertEqual(tuple(PAGE_NAMES), ("Home", "Videos", "Calendar", "Analytics", "Settings"))
        self.assertEqual(len(PAGE_DEFINITIONS), 5)

        with _copy_of_real_db() as (_, db_copy):
            idea_id = db.create_video_idea(db_copy, title="View Helper Check")
            idea = db.get_video_idea(db_copy, idea_id)
            assert idea is not None
            self.assertEqual(get_home_bucket(db_copy, idea), "Idea")

            checks = get_four_approval_checks(db_copy, idea)
            self.assertEqual(set(checks.keys()), {"topic", "script", "preview", "publishing"})
            self.assertEqual(checks["topic"]["step"], "Topic")
            self.assertEqual(checks["script"]["step"], "Script")
            self.assertEqual(checks["preview"]["step"], "Approval")
            self.assertEqual(checks["publishing"]["step"], "Approval")

            db.set_redo_steps(db_copy, idea_id, ["Voiceover", "Approval"])
            idea_redo = db.get_video_idea(db_copy, idea_id)
            assert idea_redo is not None
            action = get_action_item_for_video(db_copy, idea_redo)
            assert action is not None
            self.assertIn("Needs redo", action["reason"])
            states = {s.key: s.status for s in get_workspace_step_states(db_copy, idea_redo)}
            self.assertEqual(states["Voiceover"], "redo")
            self.assertEqual(states["Approval"], "redo")

    def test_home_page_and_videos_hub_render_cleanly(self) -> None:
        from ui.pages import home as home_page
        from ui.pages import videos as videos_page

        with _copy_of_real_db() as (tmp, db_copy):
            db.create_video_idea(db_copy, title="Home Smoke Video")
            cfg = SimpleNamespace(
                db_path=db_copy,
                default_tone="Simple Hinglish + Clear Explanation",
                default_format="Long-form",
                default_audience="Indian beginners & tech learners",
            )
            st_stub = _build_st_stub()
            with ExitStack() as stack:
                stack.enter_context(patch.object(home_page, "st", st_stub))
                stack.enter_context(patch("ui.layout.st", st_stub))
                home_page.render(cfg)

                st_stub.session_state["active_project_id"] = int(db.list_video_ideas(db_copy)[0]["id"])
                stack.enter_context(patch.object(videos_page, "st", st_stub))
                videos_page.render(cfg)


if __name__ == "__main__":
    unittest.main()
