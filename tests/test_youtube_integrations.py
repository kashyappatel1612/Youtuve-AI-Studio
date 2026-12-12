"""Independent tests for YouTube OAuth 2.0, DPAPI tokens, Data API v3 & Analytics API v2."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from config.settings import load_config
from core import database as db
from core.exceptions import (
    ValidationError,
    WorkflowPolicyError,
    YouTubeQuotaError,
)
from core.logger import reset_logging, setup_logging
from services.thumbnail_service import create_thumbnail_variations
from services.youtube_analytics_service import (
    fetch_channel_analytics_report,
    fetch_video_analytics_report,
)
from services.youtube_auth import (
    find_client_secrets_file,
    get_valid_access_token,
    load_client_secrets,
    load_tokens,
    save_tokens,
)
from services.youtube_client import execute_youtube_request
from services.youtube_data_service import (
    get_authenticated_channel_info,
    list_existing_channel_videos,
    upload_approved_video,
)


class TestYouTubeIntegrations(unittest.TestCase):
    """Verify OAuth secrets, DPAPI token encryption, approval gates, upload, retries & analytics."""

    def setUp(self) -> None:
        # The channel duplicate-title lookup has its own test; keep these tests' mocked API replies for the upload.
        _title_patch = patch("services.youtube_data_service.find_same_title_on_channel", return_value=None)
        _title_patch.start()
        self.addCleanup(_title_patch.stop)
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "yt_test.db"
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
                "youtube_client_secrets_file": "",
            }
        )
        for folder in (
            self.config.logs_dir,
            self.config.credentials_dir,
            self.config.thumbnails_dir,
            self.config.drafts_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

        # Write a synthetic OAuth Desktop client secret JSON in credentials/
        self.secret_file = self.config.credentials_dir / "client_secret_test.json"
        self.secret_file.write_text(
            json.dumps(
                {
                    "installed": {
                        "client_id": "test-client-id.apps.googleusercontent.com",
                        "client_secret": "SUPER_SECRET_CLIENT_VALUE",
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                    }
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_client_secrets_and_dpapi_token_storage(self) -> None:
        found = find_client_secrets_file(self.config)
        self.assertEqual(found, self.secret_file)
        client = load_client_secrets(found)  # type: ignore[arg-type]
        self.assertEqual(client.client_id, "test-client-id.apps.googleusercontent.com")

        token_payload = {
            "access_token": "SECRET_ACCESS_TOKEN_123",
            "refresh_token": "SECRET_REFRESH_TOKEN_456",
            "expires_at": int(time.time()) + 3600,
            "scope": "https://www.googleapis.com/auth/youtube.readonly",
        }
        token_path = save_tokens(self.config, token_payload)
        self.assertTrue(token_path.exists())
        # Verify on-disk file is encrypted (plaintext token not exposed)
        raw_disk = token_path.read_bytes()
        self.assertNotIn(b"SECRET_ACCESS_TOKEN_123", raw_disk)

        loaded = load_tokens(self.config)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded["access_token"], "SECRET_ACCESS_TOKEN_123")
        self.assertEqual(get_valid_access_token(self.config), "SECRET_ACCESS_TOKEN_123")

    @patch("services.youtube_client.requests.request")
    def test_channel_and_existing_videos_readonly_and_quota_error(self, mock_req: MagicMock) -> None:
        save_tokens(
            self.config,
            {"access_token": "TOKEN_ABC", "refresh_token": "REF", "expires_at": int(time.time()) + 3600},
        )

        ch_resp = MagicMock(status_code=200)
        ch_resp.json.return_value = {
            "items": [
                {
                    "id": "UC_TEST_CHANNEL",
                    "snippet": {"title": "My Real Channel", "customUrl": "@real"},
                    "statistics": {"subscriberCount": "120", "videoCount": "5", "viewCount": "4500"},
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU_TEST_UPLOADS"}},
                }
            ]
        }
        pl_resp = MagicMock(status_code=200)
        pl_resp.json.return_value = {"items": [{"contentDetails": {"videoId": "VID_1"}}]}
        v_resp = MagicMock(status_code=200)
        v_resp.json.return_value = {
            "items": [
                {
                    "id": "VID_1",
                    "snippet": {"title": "Existing Video", "publishedAt": "2026-12-01T10:00:00Z"},
                    "status": {"privacyStatus": "unlisted"},
                    "statistics": {"viewCount": "50", "likeCount": "4", "commentCount": "1"},
                }
            ]
        }

        mock_req.side_effect = [ch_resp, ch_resp, pl_resp, v_resp]
        ch = get_authenticated_channel_info(self.config)
        self.assertEqual(ch["title"], "My Real Channel")
        vids = list_existing_channel_videos(self.config)
        self.assertEqual(len(vids), 1)
        self.assertEqual(vids[0]["video_id"], "VID_1")

        # Quota exceeded (403 quotaExceeded) raises YouTubeQuotaError immediately without retries
        quota_resp = MagicMock(status_code=403, text="quotaExceeded")
        quota_resp.json.return_value = {
            "error": {"message": "Quota exceeded", "errors": [{"reason": "quotaExceeded"}]}
        }
        mock_req.side_effect = [quota_resp]
        with self.assertRaises(YouTubeQuotaError):
            get_authenticated_channel_info(self.config)

    @patch("services.youtube_client.time.sleep", return_value=None)
    @patch("services.youtube_client.requests.request")
    def test_transient_network_retry_and_secret_redaction_in_logs(
        self, mock_req: MagicMock, _mock_sleep: MagicMock
    ) -> None:
        setup_logging(self.config.logs_dir, "INFO")
        save_tokens(
            self.config,
            {"access_token": "SECRET_XYZ_TOKEN", "refresh_token": "REF", "expires_at": int(time.time()) + 3600},
        )
        ok_resp = MagicMock(status_code=200)
        ok_resp.json.return_value = {"ok": True}
        mock_req.side_effect = [requests.ConnectionError("temp drop"), ok_resp]

        resp = execute_youtube_request(
            self.config, "GET", "https://www.googleapis.com/youtube/v3/channels?key=SECRET_KEY"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_req.call_count, 2)

        # Ensure secrets never appear in log files
        log_files = list(self.config.logs_dir.glob("*.log"))
        for lf in log_files:
            content = lf.read_text(encoding="utf-8", errors="replace")
            self.assertNotIn("SECRET_XYZ_TOKEN", content)
            self.assertNotIn("SECRET_KEY", content)

    @patch("services.youtube_client.requests.request")
    def test_approval_gate_resumable_upload_thumbnail_and_scheduling(self, mock_req: MagicMock) -> None:
        save_tokens(
            self.config,
            {"access_token": "TOKEN_UP", "refresh_token": "REF", "expires_at": int(time.time()) + 3600},
        )
        idea_id = db.create_video_idea(self.db_path, title="Approved Upload Demo", category="AI")

        # Create draft MP4 + Pillow thumbnail + confirm previews
        draft_mp4 = self.config.drafts_dir / "idea_1_demo.mp4"
        draft_mp4.write_bytes(b"A" * 2048)
        db.upsert_generated_video_notes(
            self.db_path,
            idea_id=idea_id,
            output_path=str(draft_mp4),
            preview_approved=True,
            status="Ready",
        )
        db.update_video_idea_fields(
            self.db_path,
            idea_id,
            seo_title="Approved Upload Demo",
            seo_description="Demo description",
            seo_tags="ai, python",
            metadata_preview_approved=1,
        )
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        ok_t, _, _ = create_thumbnail_variations(self.config, idea, format_type="16:9 Long-form")
        self.assertTrue(ok_t)

        # 1. CRITICAL: Upload without Final Approval MUST FAIL
        with self.assertRaises(WorkflowPolicyError):
            upload_approved_video(self.config, idea_id, privacy_status="private")

        # Record Final Approval
        db.record_approval_decision(self.db_path, idea_id, "Final Approval", "Approved", "Ship test")

        # 2. Public upload without explicit override MUST FAIL
        with self.assertRaises(WorkflowPolicyError):
            upload_approved_video(self.config, idea_id, privacy_status="public", allow_public_override=False)

        # 3. Past schedule timestamp MUST FAIL
        with self.assertRaises(ValidationError):
            upload_approved_video(
                self.config,
                idea_id,
                privacy_status="private",
                scheduled_publish_at="2020-01-01T00:00:00Z",
            )

        # 4. Chunked resumable upload (308 + 200) + thumbnails.set + scheduling
        init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example.com/session1"})
        chunk1_resp = MagicMock(status_code=308)
        chunk2_resp = MagicMock(status_code=200)
        chunk2_resp.json.return_value = {"id": "YT_VIDEO_999"}
        thumb_resp = MagicMock(status_code=200)
        thumb_resp.json.return_value = {"items": [{}]}

        mock_req.side_effect = [init_resp, chunk1_resp, chunk2_resp, thumb_resp]
        result = upload_approved_video(
            self.config,
            idea_id,
            privacy_status="unlisted",
            youtube_category_id="28",
            scheduled_publish_at="2027-01-15T14:30:00Z",
            upload_thumbnail=True,
            chunk_size=1024,
        )
        self.assertEqual(result["video_id"], "YT_VIDEO_999")
        # Scheduled upload forces private privacy per YouTube API spec
        self.assertEqual(result["privacy_status"], "private")
        self.assertTrue(result["thumbnail_uploaded"])

        history = db.list_publishing_history(self.db_path)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["youtube_video_id"], "YT_VIDEO_999")
        self.assertEqual(history[0]["scheduled_publish_at"], "2027-01-15T14:30:00Z")

    @patch("services.youtube_client.requests.request")
    def test_upload_succeeds_even_if_thumbnail_returns_403(self, mock_req: MagicMock) -> None:
        save_tokens(
            self.config,
            {"access_token": "TOKEN_UP", "refresh_token": "REF", "expires_at": int(time.time()) + 3600},
        )
        idea_id = db.create_video_idea(self.db_path, title="Unverified Channel Upload", category="AI")
        draft_mp4 = self.config.drafts_dir / "idea_2_demo.mp4"
        draft_mp4.write_bytes(b"B" * 1024)
        db.upsert_generated_video_notes(
            self.db_path,
            idea_id=idea_id,
            output_path=str(draft_mp4),
            preview_approved=True,
            status="Ready",
        )
        db.update_video_idea_fields(
            self.db_path,
            idea_id,
            seo_title="Unverified Channel Upload",
            seo_description="Demo description",
            seo_tags="ai",
            metadata_preview_approved=1,
        )
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        create_thumbnail_variations(self.config, idea, format_type="16:9 Long-form")
        db.record_approval_decision(self.db_path, idea_id, "Final Approval", "Approved", "Ship test")

        init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example.com/session2"})
        up_resp = MagicMock(status_code=200)
        up_resp.json.return_value = {"id": "YT_VIDEO_NO_THUMB"}
        thumb_403 = MagicMock(status_code=403, text="forbidden")
        thumb_403.json.return_value = {
            "error": {
                "message": "The authenticated user doesn't have permissions to upload and set custom video thumbnails.",
                "errors": [{"reason": "forbidden"}],
            }
        }
        mock_req.side_effect = [init_resp, up_resp, thumb_403]

        res = upload_approved_video(self.config, idea_id, privacy_status="private", upload_thumbnail=True)
        self.assertEqual(res["video_id"], "YT_VIDEO_NO_THUMB")
        self.assertFalse(res["thumbnail_uploaded"])
        self.assertIn("403", res["thumbnail_error"])
        history = db.list_publishing_history(self.db_path)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["youtube_video_id"], "YT_VIDEO_NO_THUMB")
        self.assertFalse(history[0]["thumbnail_uploaded"])

    @patch("services.youtube_client.requests.request")
    def test_authorized_analytics_api_reports(self, mock_req: MagicMock) -> None:
        save_tokens(
            self.config,
            {"access_token": "TOKEN_AN", "refresh_token": "REF", "expires_at": int(time.time()) + 3600},
        )
        ch_an_resp = MagicMock(status_code=200)
        ch_an_resp.json.return_value = {
            "columnHeaders": [
                {"name": "day"},
                {"name": "views"},
                {"name": "estimatedMinutesWatched"},
                {"name": "averageViewDuration"},
                {"name": "subscribersGained"},
                {"name": "subscribersLost"},
                {"name": "likes"},
                {"name": "comments"},
            ],
            "rows": [["2026-12-07", 210, 420.5, 120.0, 5, 1, 18, 3]],
        }
        vid_an_resp = MagicMock(status_code=200)
        vid_an_resp.json.return_value = {
            "columnHeaders": [
                {"name": "video"},
                {"name": "views"},
                {"name": "estimatedMinutesWatched"},
                {"name": "averageViewDuration"},
                {"name": "subscribersGained"},
                {"name": "likes"},
                {"name": "comments"},
            ],
            "rows": [["YT_VIDEO_999", 150, 310.0, 124.0, 4, 14, 2]],
        }
        mock_req.side_effect = [ch_an_resp, vid_an_resp]

        ch_rows = fetch_channel_analytics_report(self.config, "2026-12-01", "2026-12-08")
        vid_rows = fetch_video_analytics_report(self.config, "2026-12-01", "2026-12-08")
        self.assertEqual(len(ch_rows), 1)
        self.assertEqual(ch_rows[0]["views"], 210)
        self.assertEqual(len(vid_rows), 1)
        self.assertEqual(vid_rows[0]["youtube_video_id"], "YT_VIDEO_999")

        saved = db.list_analytics_records(self.db_path)
        self.assertEqual(len(saved), 2)


if __name__ == "__main__":
    unittest.main()
