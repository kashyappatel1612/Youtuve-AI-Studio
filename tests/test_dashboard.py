"""Independent Streamlit dashboard tests across top-level navigation and workflow pages."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import streamlit as st
from streamlit.testing.v1 import AppTest

from config.settings import load_config
from core import database as db
from services.project_service import move_project_stage, submit_approval_decision

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


class TestStreamlitDashboard(unittest.TestCase):
    """Verify app startup and rendering of all 12 dashboard pages."""

    def test_all_twelve_pages_render_without_exceptions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "dash_all_pages.db"
            content_dir = tmp / "content"
            creds_dir = tmp / "credentials"
            db.init_db(db_path)
            env_overrides = {
                "SQLITE_DB_PATH": str(db_path),
                "CONTENT_DIR": str(content_dir),
                "YOUTUBE_CREDENTIALS_DIR": str(creds_dir),
                "FFMPEG_ENABLED": "false",
                "AUTOMATION_ENABLED": "false",
            }
            with patch.dict(os.environ, env_overrides):
                try:
                    st.cache_resource.clear()
                    at = AppTest.from_file(APP_PATH, default_timeout=30)
                    at.run()
                    self.assertFalse(at.exception, msg=f"Initial render failed: {at.exception}")
                    self.assertFalse(at.error, msg=f"Initial render logged UI error: {at.error}")

                    radio = at.radio(key="nav_page_radio")
                    from ui.layout import SIDEBAR_KEYS, SIDEBAR_LABELS

                    self.assertEqual(len(radio.options), len(SIDEBAR_KEYS))
                    options = list(SIDEBAR_KEYS)
                    for required in ("Overview Dashboard", "Topic Research", "Approval Center", "Script Studio",
                                     "Voice Studio", "Video Production", "Thumbnail Studio", "SEO Studio",
                                     "Quality Audit", "Publishing Center", "YouTube Analytics", "Settings"):
                        self.assertIn(required, SIDEBAR_LABELS.values())

                    for option in options:
                        # Fresh AppTest per page: AppTest fails to read state of widgets that
                        # disappear between reruns (e.g. the Home search box), which is a test-harness quirk.
                        page_at = AppTest.from_file(APP_PATH, default_timeout=30)
                        page_at.session_state["pending_nav_page"] = option
                        page_at.run()
                        self.assertFalse(page_at.exception, msg=f"Page '{option}' raised exception: {page_at.exception}")
                        self.assertFalse(page_at.error, msg=f"Page '{option}' triggered error boundary: {page_at.error}")

                    from ui.layout import LEGACY_TOOL_PAGES
                    for tool_page in LEGACY_TOOL_PAGES:
                        at.session_state["pending_nav_page"] = tool_page
                        at.run()
                        self.assertFalse(at.exception, msg=f"Tool page '{tool_page}' raised exception: {at.exception}")
                        self.assertFalse(at.error, msg=f"Tool page '{tool_page}' triggered error boundary: {at.error}")
                finally:
                    st.cache_resource.clear()
                    url = db.get_database_url(db_path)
                    engine = db._ENGINE_CACHE.pop(url, None)
                    db._SESSION_CACHE.pop(url, None)
                    if engine is not None:
                        engine.dispose()

    def test_voiceover_advance_to_visuals_updates_stage_and_loads_video_production(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "dash_vo_test.db"
            content_dir = tmp / "content"
            db.init_db(db_path)

            env_overrides = {
                "SQLITE_DB_PATH": str(db_path),
                "CONTENT_DIR": str(content_dir),
                "FFMPEG_ENABLED": "false",
                "AUTOMATION_ENABLED": "false",
            }
            with patch.dict(os.environ, env_overrides):
                test_cfg = load_config()
                for folder in (
                    test_cfg.audio_dir,
                    test_cfg.subtitles_dir,
                    test_cfg.assets_dir,
                    test_cfg.previews_dir,
                    test_cfg.drafts_dir,
                ):
                    folder.mkdir(parents=True, exist_ok=True)

                idea_id = db.create_video_idea(db_path, title="Voiceover Advance UI Test")
                db.upsert_script(
                    db_path,
                    idea_id=idea_id,
                    title="Voiceover Advance UI Test",
                    content="Hook line and Hinglish narration.",
                    word_count=5,
                    format_type="Shorts (30-60s)",
                )
                move_project_stage(db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
                submit_approval_decision(db_path, idea_id, "Topic Approval", "Approved", "OK", ffmpeg_enabled=False)
                move_project_stage(db_path, idea_id, "Script Approval", ffmpeg_enabled=False)
                submit_approval_decision(db_path, idea_id, "Script Approval", "Approved", "OK", ffmpeg_enabled=False)

                mp3_path = test_cfg.audio_dir / f"idea_{idea_id}_test.mp3"
                srt_path = test_cfg.subtitles_dir / f"idea_{idea_id}_test.srt"
                mp3_path.write_bytes(b"ID3testaudio")
                srt_path.write_text("1\n00:00:00,000 --> 00:00:03,000\nHook line.\n", encoding="utf-8")
                db.upsert_voiceover(
                    db_path,
                    idea_id=idea_id,
                    audio_path=str(mp3_path),
                    subtitle_path=str(srt_path),
                    duration_seconds=3.0,
                    status="Generated (MP3 + SRT)",
                )

                try:
                    st.cache_resource.clear()
                    at = AppTest.from_file(APP_PATH, default_timeout=30)
                    at.run()
                    at.session_state["pending_nav_page"] = "Voiceover Studio"
                    at.run()
                    self.assertFalse(at.exception)

                    adv_btn = next(b for b in at.button if b.key == f"next_video_{idea_id}")
                    adv_btn.click().run()
                    self.assertFalse(at.exception, msg=f"Advance failed with exception: {at.exception}")
                    self.assertFalse(at.error, msg=f"Advance failed with error: {at.error}")

                    updated = db.get_video_idea(db_path, idea_id)
                    assert updated is not None
                    self.assertEqual(updated["current_stage"], "Visuals")
                    self.assertEqual(updated["stage_status"], "In Progress")

                    # Every studio page is now in the sidebar, so the jump selects it there.
                    self.assertEqual(at.session_state["nav_page_radio"], "Video Production")
                    self.assertTrue(
                        any("visuals" in s.value.lower() for s in at.success),
                        msg=f"Expected success banner after advancing, got {[s.value for s in at.success]}",
                    )
                    captions_text = " ".join(c.value for c in at.caption)
                    self.assertIn(mp3_path.name, captions_text)
                    self.assertIn(srt_path.name, captions_text)
                finally:
                    st.cache_resource.clear()
                    url = db.get_database_url(db_path)
                    engine = db._ENGINE_CACHE.pop(url, None)
                    db._SESSION_CACHE.pop(url, None)
                    if engine is not None:
                        engine.dispose()

    def test_topic_approval_submission_persists_in_approval_center_and_unblocks_visuals(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "dash_topic_approval_test.db"
            content_dir = tmp / "content"
            db.init_db(db_path)
            # Script Approval is optional (off by default); this test covers it switched on.
            db.set_preference(db_path, "hybrid_require_script_approval", "true")

            env_overrides = {
                "SQLITE_DB_PATH": str(db_path),
                "CONTENT_DIR": str(content_dir),
                "FFMPEG_ENABLED": "false",
                "AUTOMATION_ENABLED": "false",
            }
            with patch.dict(os.environ, env_overrides):
                test_cfg = load_config()
                for folder in (
                    test_cfg.audio_dir,
                    test_cfg.subtitles_dir,
                    test_cfg.assets_dir,
                    test_cfg.previews_dir,
                    test_cfg.drafts_dir,
                ):
                    folder.mkdir(parents=True, exist_ok=True)

                # Simulate an existing project at Visuals stage with script + voiceover, missing Topic/Script approval
                idea_id = db.create_video_idea(db_path, title="Existing Unapproved Project")
                db.upsert_script(
                    db_path,
                    idea_id=idea_id,
                    title="Existing Unapproved Project",
                    content="Hook and Hinglish script preserved.",
                    word_count=5,
                    format_type="Shorts (30-60s)",
                )
                mp3_path = test_cfg.audio_dir / f"idea_{idea_id}_existing.mp3"
                srt_path = test_cfg.subtitles_dir / f"idea_{idea_id}_existing.srt"
                mp3_path.write_bytes(b"ID3existingmp3")
                srt_path.write_text("1\n00:00:00,000 --> 00:00:04,000\nHook line.\n", encoding="utf-8")
                db.upsert_voiceover(
                    db_path,
                    idea_id=idea_id,
                    audio_path=str(mp3_path),
                    subtitle_path=str(srt_path),
                    duration_seconds=4.0,
                    status="Generated (MP3 + SRT)",
                )
                db.update_video_idea_fields(db_path, idea_id, current_stage="Visuals", stage_status="In Progress")

                try:
                    st.cache_resource.clear()
                    at = AppTest.from_file(APP_PATH, default_timeout=30)
                    at.run()

                    # 1. Submit for Topic Approval from Topic Research
                    at.session_state["pending_nav_page"] = "Topic Research"
                    at.run()
                    self.assertFalse(at.exception)

                    sub_btn = next(b for b in at.button if b.key == f"send_topic_approval_{idea_id}")
                    sub_btn.click().run()
                    self.assertFalse(at.exception)

                    pending = db.list_pending_approval_requests(db_path, gate_stage="Topic Approval")
                    self.assertEqual(len(pending), 1)
                    self.assertEqual(pending[0]["idea_id"], idea_id)
                    self.assertEqual(pending[0]["gate_stage"], "Topic Approval")
                    self.assertEqual(pending[0]["decision"], "Pending")

                    # 2. Verify pending request appears in Approval Center and Approve it
                    at.session_state["pending_nav_page"] = "Approval Center"
                    at.run()
                    self.assertFalse(at.exception)
                    md_text = "\n".join(m.value for m in at.markdown)
                    self.assertIn("Existing Unapproved Project", md_text)
                    self.assertIn("Topic Approval", md_text)

                    # Approve Topic Approval
                    app_btn = next(
                        b for b in at.button
                        if b.label == "Approve" and f"approval_form_{idea_id}_Topic Approval" in b.key
                    )
                    app_btn.click().run()
                    self.assertFalse(at.exception)
                    topic_ok, _ = db.has_stage_approval(db_path, idea_id, ("Topic Approval",))
                    self.assertTrue(topic_ok)

                    # 3. Verify approval persists after simulated Streamlit restart & submit/approve Script Approval
                    st.cache_resource.clear()
                    at2 = AppTest.from_file(APP_PATH, default_timeout=30)
                    at2.run()
                    at2.session_state["pending_nav_page"] = "Approval Center"
                    at2.run()
                    topic_ok_after_restart, _ = db.has_stage_approval(db_path, idea_id, ("Topic Approval",))
                    self.assertTrue(topic_ok_after_restart)

                    sub_sa_btn = next(
                        b for b in at2.button if b.key == f"ac_sub_Script Approval_{idea_id}"
                    )
                    sub_sa_btn.click().run()
                    app_sa_btn = next(
                        b for b in at2.button
                        if b.label == "Approve" and f"approval_form_{idea_id}_Script Approval" in b.key
                    )
                    app_sa_btn.click().run()
                    self.assertFalse(at2.exception)

                    # 4. Existing script & voiceover remain intact and Voiceover Studio advances to Visuals
                    at2.session_state["pending_nav_page"] = "Voiceover Studio"
                    at2.run()
                    adv_btn = next(b for b in at2.button if b.key == f"next_video_{idea_id}")
                    adv_btn.click().run()
                    self.assertFalse(at2.exception)
                    self.assertFalse(at2.error)

                    final_idea = db.get_video_idea(db_path, idea_id)
                    assert final_idea is not None
                    self.assertEqual(final_idea["current_stage"], "Visuals")
                    self.assertEqual(final_idea["script_draft"], "Hook and Hinglish script preserved.")
                    self.assertEqual(final_idea["voiceover_audio_path"], str(mp3_path))
                    self.assertEqual(final_idea["voiceover_subtitle_path"], str(srt_path))
                finally:
                    st.cache_resource.clear()
                    url = db.get_database_url(db_path)
                    engine = db._ENGINE_CACHE.pop(url, None)
                    db._SESSION_CACHE.pop(url, None)
                    if engine is not None:
                        engine.dispose()

    def test_video_production_conditional_asset_form_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "dash_asset_form_test.db"
            db.init_db(db_path)
            env_overrides = {
                "SQLITE_DB_PATH": str(db_path),
                "CONTENT_DIR": str(tmp / "content"),
                "FFMPEG_ENABLED": "false",
                "AUTOMATION_ENABLED": "false",
            }
            with patch.dict(os.environ, env_overrides):
                idea_id = db.create_video_idea(db_path, title="Conditional Asset Form Test")
                try:
                    st.cache_resource.clear()
                    at = AppTest.from_file(APP_PATH, default_timeout=30)
                    at.run()
                    at.session_state["pending_nav_page"] = "Video Production"
                    at.run()
                    self.assertFalse(at.exception)

                    # Default: Original Creation + Shared / Background Music -> Scene Number & License Source hidden
                    self.assertFalse(any("Scene Number" in ni.label for ni in at.number_input))
                    self.assertFalse(any("License / Attribution Source" in ti.label for ti in at.text_input))
                    self.assertTrue(any(ti.label == "Rights / Attribution Notes" for ti in at.text_input))

                    # Empty upload click shows toast notification without exception
                    reg_btn = next(b for b in at.button if b.key == f"register_asset_btn_{idea_id}")
                    reg_btn.click().run()
                    self.assertFalse(at.exception)
                    self.assertTrue(at.toast)

                    # Switch License Status -> Creative Commons and Usage Location -> Specific Scene
                    lic_sb = next(sb for sb in at.selectbox if sb.key == f"vp_license_status_{idea_id}")
                    lic_sb.set_value("Creative Commons").run()
                    usage_sb = next(sb for sb in at.selectbox if sb.key == f"vp_usage_loc_{idea_id}")
                    usage_sb.set_value("Specific Scene").run()

                    self.assertTrue(any("Scene Number" in ni.label for ni in at.number_input))
                    self.assertTrue(any("License / Attribution Source" in ti.label for ti in at.text_input))

                    # Switch Asset Type -> Music / Audio updates format guidance
                    type_sb = next(sb for sb in at.selectbox if sb.key == f"vp_asset_type_{idea_id}")
                    type_sb.set_value("Music / Audio").run()
                    self.assertTrue(any("MP3, WAV" in c.value for c in at.caption))
                finally:
                    st.cache_resource.clear()
                    url = db.get_database_url(db_path)
                    engine = db._ENGINE_CACHE.pop(url, None)
                    db._SESSION_CACHE.pop(url, None)
                    if engine is not None:
                        engine.dispose()


if __name__ == "__main__":
    unittest.main()
