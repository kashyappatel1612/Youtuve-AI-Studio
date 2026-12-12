"""Analytics and Settings routes, on a temporary database. No YouTube or AI call is made."""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from unittest import mock

from fastapi import HTTPException

from api import routes_settings as rs
from core import database as db
from tests.test_web_api_f3 import F3Base


class F6Base(F3Base):
    def setUp(self) -> None:
        super().setUp()
        c = self.cfg
        c.credentials_dir = c.content_dir / "credentials"
        c.credentials_dir.mkdir(parents=True, exist_ok=True)
        c.youtube_client_secrets_file = ""
        c.ai_provider = "ollama"
        c.ollama_model, c.openai_model, c.gemini_model = "llama3", "gpt-x", "gemini-x"
        c.render_backend, c.ffmpeg_enabled, c.app_env = "auto", False, "test"
        c.logs_dir = c.content_dir / "logs"
        c.logs_dir.mkdir(parents=True, exist_ok=True)
        self.p = mock.patch.object(rs, "get_config", return_value=c)
        self.p.start()

    def tearDown(self) -> None:
        self.p.stop()
        super().tearDown()


class TestAnalytics(F6Base):
    def test_nothing_invented_when_disconnected(self) -> None:
        d = rs.analytics()
        self.assertFalse(d["connected"])
        self.assertIsNone(d["channel"])
        self.assertEqual(d["videos"], [])
        self.assertIn("connect YouTube", d["summary"])
        self.assertTrue(all(p["count"] >= 0 for p in d["pipeline"]))

    def test_youtube_calls_need_a_connection(self) -> None:
        with mock.patch("services.channel_performance_service.sync_channel_video_stats") as sync:
            with self.assertRaises(HTTPException) as ctx:
                rs.analytics_refresh()
            self.assertEqual(ctx.exception.status_code, 409)
            sync.assert_not_called()
        with self.assertRaises(HTTPException):
            rs.analytics_retention("abc123")

    def test_report_dates_checked(self) -> None:
        with mock.patch.object(rs, "_connected", return_value=True):
            for start, end in ((date.today(), date.today() - timedelta(days=1)), (date.today(), date.today() + timedelta(days=2))):
                with self.assertRaises(HTTPException) as ctx:
                    rs.analytics_reports(rs.ReportBody(start=start, end=end))
                self.assertEqual(ctx.exception.status_code, 422)
            with self.assertRaises(HTTPException) as ctx:
                rs.analytics_retention("../../etc")
            self.assertEqual(ctx.exception.status_code, 422)

    def test_missing_numbers_stay_null(self) -> None:
        db.save_analytics_reports(self.cfg.db_path, [{"metric_date": date.today().isoformat(), "youtube_video_id": "vid1", "views": None, "likes": None}])
        row = rs.analytics()["records"][0]
        self.assertIsNone(row["views"])
        self.assertIsNone(row["likes"])


class TestSettings(F6Base):
    def setUp(self) -> None:
        super().setUp()
        # Integration, health and renderer checks have their own tests and read many real settings.
        for target, value in (
            ("services.capability_service.get_integration_statuses", []),
            ("services.system_health_service.get_system_health", []),
        ):
            p = mock.patch(target, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(rs, "_renderer", return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def test_payload_never_contains_key_values(self) -> None:
        secret = "sk-test-DO-NOT-LEAK-1234567890"
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": secret, "PIXABAY_API_KEY": ""}):
            d = rs.settings()
        self.assertNotIn(secret, json.dumps(d))
        keys = {k["name"]: k["set"] for k in d["keys"]}
        self.assertTrue(keys["Pexels"])
        self.assertFalse(keys["Pixabay"])

    def test_preferences_round_trip_and_validation(self) -> None:
        d = rs.settings()
        lang = d["languages"][-1]["key"]
        d = rs.save_preferences(rs.Preferences(ai_provider="ollama", niche="AI tools", audience="students", language=lang, script_gate=True))
        self.assertEqual(d["preferences"], {"ai_provider": "ollama", "niche": "AI tools", "audience": "students", "language": lang, "script_gate": True})
        with self.assertRaises(HTTPException):
            rs.save_preferences(rs.Preferences(ai_provider="skynet", language=lang))
        with self.assertRaises(HTTPException):
            rs.save_preferences(rs.Preferences(ai_provider="ollama", language="Klingon"))

    def test_music_settings_and_track_rules(self) -> None:
        d = rs.save_music(rs.MusicSettings(mode="off", volume=0.2))
        self.assertEqual((d["music"]["mode"], d["music"]["volume"]), ("off", 0.2))
        with self.assertRaises(Exception):
            rs.MusicSettings(mode="auto", volume=0.9)  # too loud under the voice
        with self.assertRaises(HTTPException) as ctx:
            rs.delete_track(9999)
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    import unittest

    unittest.main()
