"""SEO Studio, Quality Audit and Publishing Center routes, on a temporary database.

No AI request, no YouTube call: the upload function is replaced, and the tests check that nothing
reaches it without a Final Video Approval and the "I reviewed it" tick.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from unittest import mock

from fastapi import HTTPException

from api import routes_publish as rp
from api import routes_studio
from core import database as db
from tests.test_web_api_f3 import F3Base


class F5Base(F3Base):
    def setUp(self) -> None:
        super().setUp()
        self.cfg.credentials_dir = self.cfg.content_dir / "credentials"
        self.cfg.credentials_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.youtube_client_secrets_file = ""
        self.cfg.ai_provider = "ollama"
        self.p = mock.patch.object(rp, "get_config", return_value=self.cfg)
        self.p.start()
        rp._TASKS.clear()

    def tearDown(self) -> None:
        self.p.stop()
        rp._TASKS.clear()
        super().tearDown()

    def _fields(self, **kw: str) -> rp.SeoFields:
        base = dict(
            seo_title="Five free AI tools that take your notes for you",
            seo_description="Five free AI note tools, tested on real meetings.\n\nWhat each one does best.",
            seo_tags="ai notes, note taking app",
            seo_hashtags="#ai #notes #productivity",
        )
        base.update(kw)
        return rp.SeoFields(**base)


class TestSeo(F5Base):
    def test_defaults_and_live_check_store_nothing(self) -> None:
        d = rp.seo(self.idea)
        self.assertEqual(d["values"]["seo_title"], "Five AI tools for notes")  # falls back to the video title
        self.assertFalse(d["metadata_confirmed"])
        review = rp.seo_check(self.idea, self._fields())
        self.assertGreater(review["title_score"]["score"], 0)
        self.assertEqual(review["hashtags"]["count"], 3)
        self.assertEqual(db.get_video_idea(self.cfg.db_path, self.idea).get("seo_title") or "", "")

    def test_save_then_confirm_then_edit_resets_confirmation(self) -> None:
        rp.seo_save(self.idea, self._fields())
        d = rp.seo_confirm(self.idea, self._fields())
        self.assertTrue(d["metadata_confirmed"])
        d = rp.seo_save(self.idea, self._fields(seo_title="Five free AI tools for meeting notes"))
        self.assertFalse(d["metadata_confirmed"])

    def test_confirm_refuses_invalid_metadata(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            rp.seo_confirm(self.idea, self._fields(seo_title=""))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_generate_needs_a_script_and_works_without_ai(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            rp.seo_generate(self.idea, rp.SeoGenerate(use_ai=False))
        self.assertEqual(ctx.exception.status_code, 409)
        routes_studio.save(self.idea, self._body())
        d = rp.seo_generate(self.idea, rp.SeoGenerate(use_ai=False))
        self.assertTrue(d["values"]["seo_title"])
        self.assertTrue(d["values"]["seo_description"])


class TestQuality(F5Base):
    def test_not_audited_then_saved_report(self) -> None:
        self.assertIsNone(rp.quality_detail(self.idea)["report"])
        row = next(r for r in rp.quality_list()["videos"] if r["project"]["id"] == self.idea)
        self.assertIsNone(row["score"])
        db.save_quality_report(
            self.cfg.db_path, idea_id=self.idea, overall_status="failed", score=55.0,
            checks=[{"Check": "Video file", "Status": "FAIL", "Details": "No MP4", "How to fix": "Create the video"}],
            blocking_issues=["No final video"], readiness_breakdown={"categories": {"Video & Audio": 40}},
            optimization_payload={"recommendations": ["Create the video first."]},
        )
        rep = rp.quality_detail(self.idea)["report"]
        self.assertEqual((rep["status"], rep["blocking"], rep["checks"][0]["fix"]), ("failed", ["No final video"], "Create the video"))
        self.assertEqual(rep["categories"], [{"name": "Video & Audio", "score": 40.0}])


class TestPublishing(F5Base):
    def _ok(self, **kw) -> rp.UploadBody:
        return rp.UploadBody(reviewed=True, **kw)

    def test_detail_of_unapproved_video_cannot_publish(self) -> None:
        d = rp.publishing_detail(self.idea)
        self.assertFalse(d["can_publish"])
        self.assertFalse(next(c for c in d["checklist"] if c["key"] == "approval")["ok"])
        self.assertIsNone(d["uploaded"])

    def test_nothing_is_uploaded_without_tick_and_gate_2(self) -> None:
        with mock.patch("services.youtube_data_service.upload_approved_video") as up:
            with self.assertRaises(HTTPException) as ctx:
                rp.publishing_upload(self.idea, rp.UploadBody(reviewed=False))
            self.assertEqual(ctx.exception.status_code, 422)
            with self.assertRaises(HTTPException) as ctx:
                rp.publishing_upload(self.idea, self._ok())
            self.assertEqual(ctx.exception.status_code, 409)
            up.assert_not_called()
        self.assertIsNone(rp._task(f"upload:{self.idea}"))

    def test_public_needs_explicit_confirmation(self) -> None:
        with mock.patch.object(db, "has_final_approval", return_value=(True, {"decided_at": None})), \
             mock.patch("services.youtube_data_service.upload_approved_video") as up:
            with self.assertRaises(HTTPException) as ctx:
                rp.publishing_upload(self.idea, self._ok(privacy="public"))
            self.assertEqual(ctx.exception.status_code, 422)
            up.assert_not_called()

    def test_approved_upload_runs_in_background(self) -> None:
        result = {"video_id": "abc123", "privacy_status": "private", "url": "https://www.youtube.com/watch?v=abc123", "thumbnail_error": "", "captions": ""}
        with mock.patch.object(db, "has_final_approval", return_value=(True, {"decided_at": None})), \
             mock.patch("services.youtube_data_service.upload_approved_video", return_value=result) as up:
            rp.publishing_upload(self.idea, self._ok(category="27"))
            for _ in range(60):
                t = rp._task(f"upload:{self.idea}")
                if t and t["phase"] != "uploading":
                    break
                time.sleep(0.05)
        t = rp._task(f"upload:{self.idea}")
        self.assertEqual(t["phase"], "done")
        self.assertEqual(t["result"]["video_id"], "abc123")
        kw = up.call_args.kwargs
        self.assertEqual((kw["privacy_status"], kw["youtube_category_id"], kw["allow_public_override"]), ("private", "27", False))
        self.assertFalse(kw["upload_captions"])  # captions permission isn't granted in this test

    def test_schedule_rules(self) -> None:
        soon = datetime.now(timezone.utc) + timedelta(minutes=5)
        with self.assertRaises(HTTPException) as ctx:
            rp.publishing_schedule(self.idea, rp.ScheduleBody(reviewed=True, publish_at_utc=soon))
        self.assertEqual(ctx.exception.status_code, 422)
        later = datetime.now(timezone.utc) + timedelta(days=1)
        with self.assertRaises(HTTPException) as ctx:  # no Gate 2 approval
            rp.publishing_schedule(self.idea, rp.ScheduleBody(reviewed=True, publish_at_utc=later))
        self.assertEqual(ctx.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            rp.publishing_cancel(9999)

    def test_comment_and_connect_guards(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            rp.publishing_comment(self.idea, rp.CommentBody(text="What do you use for notes?"))
        self.assertEqual(ctx.exception.status_code, 409)
        with mock.patch("services.youtube_auth.authenticate_desktop_app") as auth:
            with self.assertRaises(HTTPException) as ctx:  # no client_secret file
                rp.publishing_connect(rp.ConnectBody())
            self.assertEqual(ctx.exception.status_code, 409)
            auth.assert_not_called()


if __name__ == "__main__":
    import unittest

    unittest.main()
