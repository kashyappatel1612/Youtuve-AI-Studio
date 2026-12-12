"""Phase 5: quota ledger, upload history/captions/duplicate guard, scheduled retries, real analytics."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from config.settings import load_config
from core import database as db
from core.exceptions import WorkflowPolicyError, YouTubeAPIError, YouTubeQuotaError
from core.logger import reset_logging
from services.channel_performance_service import (
    build_performance_report,
    parse_iso_duration,
    summarize_retention,
    sync_channel_video_stats,
)
from services.publishing_scheduler_service import process_single_scheduled_publish, schedule_approved_publish
from services.youtube_auth import FORCE_SSL_SCOPE, save_tokens
from services.youtube_client import QUOTA_BLOCK_PREF, execute_youtube_request, next_quota_reset_utc
from services.youtube_data_service import post_comment_on_own_video, upload_approved_video

BASIC_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"


def _resp(status: int, payload: dict | None = None, headers: dict | None = None) -> MagicMock:
    r = MagicMock(status_code=status, headers=headers or {}, text=json.dumps(payload or {}))
    r.json.return_value = payload or {}
    return r


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "p5.db"
        db.init_db(self.db_path)
        base = load_config()
        self.config = type(base)(**{
            **base.__dict__, "db_path": self.db_path, "logs_dir": self.tmp / "logs",
            "credentials_dir": self.tmp / "credentials", "thumbnails_dir": self.tmp / "thumbs",
            "drafts_dir": self.tmp / "drafts", "youtube_client_secrets_file": "",
        })
        for d in (self.config.credentials_dir, self.config.thumbnails_dir, self.config.drafts_dir):
            d.mkdir(parents=True, exist_ok=True)
        (self.config.credentials_dir / "client_secret_test.json").write_text(json.dumps({"installed": {
            "client_id": "id.apps.googleusercontent.com", "client_secret": "x",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": "https://oauth2.googleapis.com/token",
        }}), encoding="utf-8")
        sleep_patch = patch("services.youtube_client.time.sleep", return_value=None)
        sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def _tokens(self, captions: bool) -> None:
        scope = BASIC_SCOPES + (f" {FORCE_SSL_SCOPE}" if captions else "")
        save_tokens(self.config, {"access_token": "T", "refresh_token": "R", "expires_at": int(time.time()) + 3600, "scope": scope})

    def _approved_idea(self, title: str = "Python Automation Tips") -> int:
        idea_id = db.create_video_idea(self.db_path, title=title, category="Coding")
        mp4 = self.config.drafts_dir / f"idea_{idea_id}.mp4"
        mp4.write_bytes(b"V" * 2048)
        srt = self.tmp / f"idea_{idea_id}.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nKya aap bhi?\n", encoding="utf-8")
        db.upsert_voiceover(self.db_path, idea_id, audio_path=str(self.tmp / "vo.mp3"), subtitle_path=str(srt), duration_seconds=2.0)
        db.upsert_generated_video_notes(self.db_path, idea_id=idea_id, output_path=str(mp4), preview_approved=True, status="Ready")
        db.update_video_idea_fields(self.db_path, idea_id, seo_title=title, seo_description="Demo description",
                                    seo_tags="python", metadata_preview_approved=1, seo_pinned_comment="Aapka favourite script?")
        db.record_approval_decision(self.db_path, idea_id, "Final Approval", "Approved", "ok")
        return idea_id


class TestQuotaLedger(_Base):
    def test_reset_time_is_next_pacific_midnight(self) -> None:
        winter = next_quota_reset_utc(datetime(2026, 12, 12, 20, 0, tzinfo=timezone.utc))
        self.assertEqual(winter, datetime(2026, 12, 13, 8, 5, tzinfo=timezone.utc))
        summer = next_quota_reset_utc(datetime(2026, 7, 1, 20, 0, tzinfo=timezone.utc))
        self.assertEqual(summer, datetime(2026, 7, 2, 7, 5, tzinfo=timezone.utc))

    @patch("services.youtube_client.requests.request")
    def test_quota_error_blocks_data_api_until_reset_but_not_analytics(self, mock_req: MagicMock) -> None:
        self._tokens(captions=False)
        mock_req.side_effect = [_resp(403, {"error": {"message": "q", "errors": [{"reason": "quotaExceeded"}]}})]
        with self.assertRaises(YouTubeQuotaError):
            execute_youtube_request(self.config, "GET", "https://www.googleapis.com/youtube/v3/channels")
        self.assertTrue(db.get_preference(self.db_path, QUOTA_BLOCK_PREF, ""))
        with self.assertRaises(YouTubeQuotaError) as ctx:
            execute_youtube_request(self.config, "GET", "https://www.googleapis.com/youtube/v3/videos")
        self.assertIn("resets", str(ctx.exception))
        self.assertEqual(mock_req.call_count, 1)  # the second call never reached YouTube
        mock_req.side_effect = [_resp(200, {"rows": []})]
        execute_youtube_request(self.config, "GET", "https://youtubeanalytics.googleapis.com/v2/reports")
        self.assertEqual(mock_req.call_count, 2)


class TestUploads(_Base):
    def setUp(self) -> None:
        super().setUp()
        title_patch = patch("services.youtube_data_service.find_same_title_on_channel", return_value=None)
        self.title_mock = title_patch.start()
        self.addCleanup(title_patch.stop)

    @patch("services.youtube_client.requests.request")
    def test_upload_with_captions_records_history(self, mock_req: MagicMock) -> None:
        self._tokens(captions=True)
        idea_id = self._approved_idea()
        mock_req.side_effect = [
            _resp(200, headers={"Location": "https://upload.example.com/s"}),
            _resp(200, {"id": "VID_OK"}),
            _resp(200, {"id": "CAP_1"}),
        ]
        res = upload_approved_video(self.config, idea_id, privacy_status="private", upload_thumbnail=False)
        self.assertEqual(res["video_id"], "VID_OK")
        self.assertEqual(res["captions"], "Captions uploaded.")
        cap_call = mock_req.call_args_list[2]
        self.assertIn("/captions", cap_call.kwargs["url"])
        self.assertIn(b"Kya aap bhi?", cap_call.kwargs["data"])
        self.assertIn(b'"videoId": "VID_OK"', cap_call.kwargs["data"])
        hist = db.list_publishing_history(self.db_path)
        self.assertEqual([h["youtube_video_id"] for h in hist], ["VID_OK"])
        # A second upload of the same video is refused.
        with self.assertRaises(WorkflowPolicyError):
            upload_approved_video(self.config, idea_id, privacy_status="private")

    @patch("services.youtube_client.requests.request")
    def test_without_caption_permission_video_still_uploads_with_note(self, mock_req: MagicMock) -> None:
        self._tokens(captions=False)
        idea_id = self._approved_idea()
        mock_req.side_effect = [_resp(200, headers={"Location": "https://upload.example.com/s"}), _resp(200, {"id": "VID_2"})]
        res = upload_approved_video(self.config, idea_id, privacy_status="private", upload_thumbnail=False)
        self.assertIn("allow captions", res["captions"].lower())
        self.assertIn("Captions not uploaded", db.list_publishing_history(self.db_path)[0]["error_message"])

    @patch("services.youtube_client.requests.request")
    def test_failed_and_quota_uploads_are_recorded(self, mock_req: MagicMock) -> None:
        self._tokens(captions=False)
        idea_id = self._approved_idea()
        mock_req.side_effect = [_resp(400, {"error": {"message": "Bad metadata", "errors": [{"reason": "invalidTitle"}]}})]
        with self.assertRaises(YouTubeAPIError):
            upload_approved_video(self.config, idea_id, privacy_status="private")
        mock_req.side_effect = [_resp(403, {"error": {"message": "q", "errors": [{"reason": "quotaExceeded"}]}})]
        with self.assertRaises(YouTubeQuotaError):
            upload_approved_video(self.config, idea_id, privacy_status="private")
        statuses = [h["status"] for h in db.list_publishing_history(self.db_path)]
        self.assertEqual(statuses, ["Waiting for quota", "Failed"])
        self.assertIsNone(db.has_completed_youtube_upload(self.db_path, idea_id))  # failures don't count as uploads

    def test_same_title_already_on_channel_blocks_new_upload(self) -> None:
        self._tokens(captions=False)
        idea_id = self._approved_idea("Same Title")
        self.title_mock.return_value = {"url": "https://www.youtube.com/watch?v=OLD"}
        with self.assertRaises(WorkflowPolicyError) as ctx:
            upload_approved_video(self.config, idea_id, privacy_status="private")
        self.assertIn("already has a video titled", str(ctx.exception))
        self.assertEqual(db.list_publishing_history(self.db_path), [])

    @patch("services.youtube_client.requests.request")
    def test_post_comment_needs_permission(self, mock_req: MagicMock) -> None:
        self._tokens(captions=False)
        with self.assertRaises(WorkflowPolicyError):
            post_comment_on_own_video(self.config, "VID", "Hello?")
        self._tokens(captions=True)
        mock_req.side_effect = [_resp(200, {"id": "C1"})]
        self.assertEqual(post_comment_on_own_video(self.config, "VID", "Hello?"), "C1")
        body = mock_req.call_args.kwargs["json"]
        self.assertEqual(body["snippet"]["topLevelComment"]["snippet"]["textOriginal"], "Hello?")


class TestScheduledRetries(_Base):
    def _scheduled(self) -> int:
        idea_id = self._approved_idea()
        target = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ok, msg, _ = schedule_approved_publish(self.db_path, idea_id, target, "private", "upload_at_time", "28")
        self.assertTrue(ok, msg)
        return idea_id

    def _queue_row(self, idea_id: int) -> dict:
        from services.publishing_scheduler_service import list_scheduled_publishes

        return next(r for r in list_scheduled_publishes(self.db_path) if int(r["idea_id"]) == idea_id)

    def test_quota_waits_and_transient_errors_retry_then_fail(self) -> None:
        idea_id = self._scheduled()
        with self.assertRaises(YouTubeQuotaError):
            process_single_scheduled_publish(self.config, idea_id, upload_fn=MagicMock(side_effect=YouTubeQuotaError("q")))
        row = self._queue_row(idea_id)
        self.assertEqual(row["status"], "scheduled")
        for attempt in range(3):
            with self.assertRaises(YouTubeAPIError):
                process_single_scheduled_publish(self.config, idea_id, upload_fn=MagicMock(side_effect=YouTubeAPIError("503")))
        self.assertEqual(self._queue_row(idea_id)["status"], "failed")


class TestAnalytics(_Base):
    def test_duration_and_retention_notes(self) -> None:
        self.assertEqual(parse_iso_duration("PT1M5S"), 65)
        self.assertEqual(parse_iso_duration("PT2H"), 7200)
        self.assertIn("no retention data", summarize_retention([])[0])
        curve = [{"position_pct": p, "still_watching_pct": w, "vs_similar_videos": 0.3}
                 for p, w in ((0, 100), (10, 45), (50, 20), (95, 10))]
        notes = " ".join(summarize_retention(curve))
        self.assertIn("first 10%", notes)
        self.assertIn("worse than similar", notes)

    @patch("services.youtube_client.requests.request")
    def test_sync_saves_real_stats_and_report_compares_formats(self, mock_req: MagicMock) -> None:
        self._tokens(captions=False)
        now = datetime.now(timezone.utc)
        vids = [
            ("A", "Python automation hack", "PT45S", 10, 5000),
            ("B", "Python automation trick", "PT50S", 10, 4000),
            ("C", "Excel basics", "PT8M", 10, 300),
            ("D", "Career talk", "PT9M", 10, 200),
        ]
        mock_req.side_effect = [
            _resp(200, {"items": [{"snippet": {"title": "Chan"}, "statistics": {"hiddenSubscriberCount": True, "viewCount": "9500", "videoCount": "4"},
                                   "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}),
            _resp(200, {"items": [{"contentDetails": {"videoId": v[0]}} for v in vids]}),
            _resp(200, {"items": [{"id": v[0], "snippet": {"title": v[1], "publishedAt": (now - timedelta(days=v[3])).isoformat()},
                                   "contentDetails": {"duration": v[2]}, "statistics": {"viewCount": str(v[4]), "likeCount": "10"}}
                                  for v in vids]}),
        ]
        res = sync_channel_video_stats(self.config)
        self.assertIsNone(res["channel"]["subscribers"])  # hidden, not guessed
        report = build_performance_report(self.db_path)
        self.assertTrue(report["has_enough_data"])
        self.assertEqual(report["formats"]["Shorts"]["videos"], 2)
        self.assertEqual(report["formats"]["Long-form"]["videos"], 2)
        self.assertIsNone(report["formats"]["Shorts"]["avg_percent_viewed"])  # not reported -> not invented
        self.assertIsNone(report["videos"][0]["comments"])  # commentCount missing -> unknown, not 0
        self.assertIn("python", report["winning_words"])
        self.assertTrue(any("Shorts do" in r for r in report["recommendations"]))
        self.assertEqual(report["next_topics"][0]["seed"], "Python automation hack")

    def test_not_enough_data_says_so(self) -> None:
        report = build_performance_report(self.db_path)
        self.assertFalse(report["has_enough_data"])
        self.assertIn("No real video statistics", report["summary"])


if __name__ == "__main__":
    unittest.main()
