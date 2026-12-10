"""Stage 2 tests covering Home 4-column board, Videos 8-step workspace, and all 8 step modules."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from config.settings import load_config
from core import database as db
from core.workflow_view import get_workspace_step_states
from services.project_service import move_project_stage, submit_approval_decision

REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_DB_PATH = REPO_ROOT / "data" / "youtube_studio.db"


class _DummyCtx:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def metric(self, *args, **kwargs) -> None:
        return None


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
    st_stub.form_submit_button.return_value = False
    st_stub.checkbox.return_value = False
    st_stub.file_uploader.return_value = None
    st_stub.text_input.side_effect = lambda label, value="", **kwargs: value
    st_stub.text_area.side_effect = lambda label, value="", **kwargs: value
    st_stub.radio.side_effect = lambda label, options, **kwargs: options[0] if options else None
    st_stub.selectbox.side_effect = (
        lambda label, options, index=0, **kwargs: options[index] if options and 0 <= index < len(options) else (options[0] if options else None)
    )
    return st_stub


@contextmanager
def _copy_real_db_and_cfg():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        db_copy = tmp / "stage2_copy.db"
        if REAL_DB_PATH.exists():
            shutil.copy2(REAL_DB_PATH, db_copy)
        db.ensure_schema_current(db_copy)
        with patch.dict(
            "os.environ",
            {
                "SQLITE_DB_PATH": str(db_copy),
                "CONTENT_DIR": str(tmp / "content"),
                "YOUTUBE_CREDENTIALS_DIR": str(tmp / "credentials"),
                "FFMPEG_ENABLED": "false",
                "AUTOMATION_ENABLED": "false",
            },
        ):
            cfg = load_config()
            for folder in (
                cfg.audio_dir,
                cfg.subtitles_dir,
                cfg.assets_dir,
                cfg.previews_dir,
                cfg.drafts_dir,
                cfg.thumbnails_dir,
                cfg.logs_dir,
            ):
                folder.mkdir(parents=True, exist_ok=True)
            try:
                yield tmp, db_copy, cfg
            finally:
                url = db.get_database_url(db_copy)
                eng = db._ENGINE_CACHE.pop(url, None)
                db._SESSION_CACHE.pop(url, None)
                if eng is not None:
                    eng.dispose()


class TestStage2Workspace(unittest.TestCase):
    """Verify Home 4-column board, Videos 8-step rail, all 8 step files, and Settings."""

    def test_all_eight_step_modules_render_cleanly_on_db_copy(self) -> None:
        from ui.pages import home as home_page
        from ui.pages import settings as settings_page
        from ui.pages import videos as videos_page
        from ui.pages.workspace import (
            step_approval,
            step_publish,
            step_script,
            step_seo,
            step_thumbnail,
            step_topic,
            step_video,
            step_voiceover,
        )

        with _copy_real_db_and_cfg() as (tmp, db_copy, cfg):
            idea_id = db.create_video_idea(db_copy, title="Stage 2 Full Render Check", target_format="Shorts (30-60s)")
            db.upsert_script(db_copy, idea_id, "Stage 2 Full Render Check", "Hook line.\nBody explanation.", 4)
            draft_scene_dir = cfg.drafts_dir / f"idea_{idea_id}"
            draft_scene_dir.mkdir(parents=True, exist_ok=True)
            (draft_scene_dir / "scenes.json").write_text(
                '{"scenes": [{"scene_number": 1, "start_sec": 0.0, "end_sec": 4.0, "visual_prompt": "studio"}]}',
                encoding="utf-8",
            )
            idea = db.get_video_idea(db_copy, idea_id)
            assert idea is not None

            st_stub = _build_st_stub()
            with ExitStack() as stack:
                for mod in (
                    home_page,
                    videos_page,
                    settings_page,
                    step_topic,
                    step_script,
                    step_voiceover,
                    step_video,
                    step_thumbnail,
                    step_seo,
                    step_approval,
                    step_publish,
                ):
                    stack.enter_context(patch.object(mod, "st", st_stub))
                from ui.pages.workspace import _common

                stack.enter_context(patch.object(_common, "st", st_stub))
                stack.enter_context(patch("ui.layout.st", st_stub))

                home_page.render(cfg)
                st_stub.session_state["selected_project_id"] = idea_id
                videos_page.render(cfg)
                settings_page.render(cfg)

                for step_mod in (
                    step_topic,
                    step_script,
                    step_voiceover,
                    step_video,
                    step_thumbnail,
                    step_seo,
                    step_approval,
                    step_publish,
                ):
                    step_mod.render(cfg, idea)

    def test_published_video_unlocks_all_eight_steps_as_done(self) -> None:
        with _copy_real_db_and_cfg() as (_, db_copy, _):
            idea_id = db.create_video_idea(db_copy, title="Published Analytics Video")
            db.update_video_idea_fields(db_copy, idea_id, current_stage="Analytics", stage_status="Completed")
            idea = db.get_video_idea(db_copy, idea_id)
            assert idea is not None
            states = get_workspace_step_states(db_copy, idea)
            self.assertEqual(len(states), 8)
            self.assertTrue(all(s.status == "done" for s in states))

    def test_topic_approval_helper_unlocks_script_and_clears_redo(self) -> None:
        from ui.pages.workspace._common import approve_topic_and_unlock_script, invalidate_if_edited_after_approval

        with _copy_real_db_and_cfg() as (_, db_copy, cfg):
            idea_id = db.create_video_idea(db_copy, title="Topic Gate Auto Advance")
            move_project_stage(db_copy, idea_id, "Topic Approval", ffmpeg_enabled=False)
            ok, msg = approve_topic_and_unlock_script(cfg, idea_id)
            self.assertTrue(ok, msg)
            updated = db.get_video_idea(db_copy, idea_id)
            assert updated is not None
            states = {s.key: s.status for s in get_workspace_step_states(db_copy, updated)}
            self.assertEqual(states["Topic"], "done")
            self.assertEqual(states["Script"], "current")
            self.assertEqual(states["Publish"], "locked")

            # Editing an approved topic after script exists triggers redo on downstream steps
            db.upsert_script(db_copy, idea_id, "Topic Gate Auto Advance", "Draft body", 2)
            refreshed = db.get_video_idea(db_copy, idea_id)
            assert refreshed is not None
            changed = invalidate_if_edited_after_approval(db_copy, refreshed, "Topic Approval", "Edited topic title")
            self.assertTrue(changed)
            after_edit = db.get_video_idea(db_copy, idea_id)
            assert after_edit is not None
            self.assertIn("Script", after_edit["redo_steps"])


if __name__ == "__main__":
    unittest.main()
