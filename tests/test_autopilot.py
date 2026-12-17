"""Autopilot: a typed topic counts as Topic Approval; only the Publish click records Final Approval and uploads."""

from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from config.settings import load_config
from core import database as db
from core.logger import reset_logging
from services.youtube_data_service import upload_approved_video as REAL_UPLOAD


class _SyncThread:
    """Runs the background work at once so the test can check the result."""

    def __init__(self, target=None, args=(), kwargs=None, **_):
        self._run = lambda: target(*args, **(kwargs or {}))

    def start(self) -> None:
        self._run()


class TestAutopilot(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tmpdir.name)
        self.db_path = self.base / "d.db"
        db.init_db(self.db_path)
        content = self.base / "content"
        self.cfg = dataclasses.replace(load_config(), base_dir=self.base, db_path=self.db_path, content_dir=content,
                                       drafts_dir=content / "drafts", ffmpeg_enabled=True, visual_mode="openverse")
        self.pipeline_calls: list[dict] = []
        self.uploads: list[dict] = []
        self.pipeline_ok = True
        patches = [
            mock.patch("api.routes_autopilot.get_config", return_value=self.cfg),
            mock.patch("api.routes_publish.get_config", return_value=self.cfg),
            mock.patch("api.routes_autopilot.threading.Thread", _SyncThread),
            mock.patch("api.routes_publish.threading.Thread", _SyncThread),
            mock.patch("services.orchestrator_service.run_automated_production_for_idea", side_effect=self._fake_pipeline),
            mock.patch("services.youtube_data_service.upload_approved_video", side_effect=self._fake_upload),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def _fake_pipeline(self, config, idea_id, **kw):
        self.pipeline_calls.append({"idea_id": idea_id, "visual_mode": config.visual_mode, **kw})
        if not self.pipeline_ok:
            db.update_video_idea_fields(self.db_path, idea_id, current_stage="Visuals")
            return False, "Gemini can't answer right now: daily limit."
        mp4 = self.cfg.drafts_dir / f"idea_{idea_id}" / "final.mp4"
        mp4.parent.mkdir(parents=True, exist_ok=True)
        mp4.write_bytes(b"mp4")
        db.upsert_generated_video_notes(self.db_path, idea_id=idea_id, output_path=str(mp4), preview_approved=True, status="Ready")
        db.update_video_idea_fields(self.db_path, idea_id, current_stage="Publishing Approval", stage_status="Pending Approval",
                                    seo_title="Title", seo_description="Description", metadata_preview_approved=1)
        return True, "prepared"

    def _fake_upload(self, **kw):
        self.uploads.append(kw)
        return {"video_id": "abc", "url": "https://youtu.be/abc", "privacy_status": kw["privacy_status"]}

    def _start(self, **kw):
        from api.routes_autopilot import StartBody, autopilot_start

        return autopilot_start(StartBody(topic="What is smart app control", **kw))

    def _decisions(self, idea_id: int, gate: str) -> list[dict]:
        return [a for a in db.list_approval_requests(self.db_path, limit=100)
                if a["idea_id"] == idea_id and a["gate_stage"] == gate]

    def test_topic_runs_to_ready_without_publishing(self) -> None:
        run = self._start(visual_mode="clips", voice_rate="+10%")
        self.assertEqual(run["phase"], "ready")
        self.assertTrue(all(s["state"] == "done" for s in run["steps"]))
        self.assertEqual(self.pipeline_calls, [{"idea_id": run["id"], "visual_mode": "clips", "require_script_approval": False,
                                               "speech_rate": "+10%"}])
        self.assertEqual(run["voice_rate"], "+10%")
        topic = self._decisions(run["id"], "Topic Approval")
        self.assertTrue(any(a["decision"] == "Approved" and "typing this topic" in a["reviewer_notes"] for a in topic))
        # Nothing approved for publishing and nothing uploaded until the person presses Publish.
        self.assertFalse(db.has_final_approval(self.db_path, run["id"])[0])
        self.assertEqual(self.uploads, [])

    def test_publish_click_records_final_approval_then_uploads(self) -> None:
        from api.routes_autopilot import PublishBody, autopilot_publish

        run = self._start()
        self.assertEqual(self.uploads, [])
        out = autopilot_publish(run["id"], PublishBody(privacy="unlisted"))
        self.assertTrue(db.has_final_approval(self.db_path, run["id"])[0])
        final = self._decisions(run["id"], "Publishing Approval")
        self.assertTrue(any("pressing Publish on YouTube (unlisted)" in a["reviewer_notes"] for a in final))
        self.assertEqual(len(self.uploads), 1)
        self.assertEqual(self.uploads[0]["privacy_status"], "unlisted")
        self.assertIn(out["publishing"]["task"]["phase"], {"done", "failed"})

    def test_public_uploads_with_one_click(self) -> None:
        """Choosing Public and pressing Publish uploads publicly: no second confirmation, no privacy block."""
        from api.routes_autopilot import PublishBody, autopilot_publish
        from services.youtube_data_service import upload_approved_video as real_upload

        run = self._start()

        class ReachedYouTube(Exception):
            pass

        # The real upload rules run; the test stops at the point where the file would be sent to YouTube.
        with mock.patch("services.youtube_data_service.upload_approved_video", side_effect=REAL_UPLOAD), \
             mock.patch("services.youtube_data_service.find_same_title_on_channel", return_value=None), \
             mock.patch("services.youtube_data_service.execute_youtube_request", side_effect=ReachedYouTube("sending")) as send:
            out = autopilot_publish(run["id"], PublishBody(privacy="public"))
        task = out["publishing"]["task"]
        self.assertEqual(task["phase"], "failed")
        self.assertEqual(task["message"], "sending", "the upload rules blocked a public upload")
        self.assertEqual(send.call_args.kwargs["json_body"]["status"]["privacyStatus"], "public")
        snap = db.has_final_approval(self.db_path, run["id"])[1]["approved_snapshot"]
        self.assertEqual(snap["intended_privacy"], "public")

    def test_failure_is_shown_and_retry_continues(self) -> None:
        from api.routes_autopilot import PublishBody, autopilot_publish, autopilot_retry

        self.pipeline_ok = False
        run = self._start(voice_rate="-10%")
        self.assertEqual(run["phase"], "failed")
        self.assertIn("daily limit", run["message"])
        self.assertEqual([s["state"] for s in run["steps"]][:3], ["done", "done", "failed"])
        with self.assertRaises(HTTPException):
            autopilot_publish(run["id"], PublishBody())
        self.pipeline_ok = True
        again = autopilot_retry(run["id"])
        self.assertEqual(again["phase"], "ready")
        self.assertEqual(len(self.pipeline_calls), 2)
        # Try again keeps the speed chosen at the start.
        self.assertEqual([c["speech_rate"] for c in self.pipeline_calls], ["-10%", "-10%"])

    def test_speed_defaults_and_rejects_unknown_values(self) -> None:
        run = self._start()
        self.assertEqual(self.pipeline_calls[0]["speech_rate"], run["voice_rate"])
        self.assertIn(run["voice_rate"], {"-15%", "-10%", "-5%", "+0%", "+5%", "+10%", "+15%", "+20%"})
        with self.assertRaises(HTTPException) as e:
            self._start(voice_rate="+90%")
        self.assertEqual(e.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
