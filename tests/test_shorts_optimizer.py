"""Tests for AI Shorts Viral Optimization Engine, 100-pt readiness scoring, 2-gate workflow, MP4 decode check, upload metadata, and 1h-7d post-publish analytics."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests.render_fakes import fake_rendering

from PIL import Image

from config.settings import AppConfig, load_config
from core import database as db
from core.exceptions import WorkflowPolicyError
from services.asset_service import save_uploaded_authorized_asset
from services.orchestrator_service import run_automated_production_for_idea
from services.project_service import move_project_stage, save_approval_edits, submit_approval_decision
from services.shorts_monitoring_service import (
    build_performance_recommendations,
    get_due_snapshot_windows,
    run_post_publish_monitoring,
)
from services.shorts_optimizer_service import (
    SCORE_DISCLAIMER,
    SCORE_WEIGHTS,
    build_topic_grounded_hashtags,
    compute_readiness_eligibility,
    optimize_shorts_project,
    select_shorts_hook,
    validate_shorts_hashtags,
)
from services.thumbnail_service import create_thumbnail_variations
from services.tts_providers import TTSProvider, TTSResult
from tests.render_fakes import write_test_voice
from services.video_production_service import validate_rendered_video
from services.youtube_auth import save_tokens
from services.youtube_data_service import upload_approved_video


class _FakeShortsTTS(TTSProvider):
    provider_name = "edge_tts"

    def is_configured(self) -> tuple[bool, str]:
        return True, "Ready"

    def get_supported_voices(self):
        return []

    def synthesize(self, text, voice_name, speech_rate, pitch, pronunciation_map, output_mp3_path, output_srt_path):
        output_mp3_path.parent.mkdir(parents=True, exist_ok=True)
        output_srt_path.parent.mkdir(parents=True, exist_ok=True)
        output_srt_path.write_text(
            "\n".join(
                [
                    "1",
                    "00:00:00,000 --> 00:00:05,000",
                    "Stop wasting hours formatting prompts manually every morning.",
                    "",
                    "2",
                    "00:00:05,000 --> 00:00:12,000",
                    "Use reusable system templates to automate coding checklists fast.",
                    "",
                    "3",
                    "00:00:12,000 --> 00:00:19,000",
                    "Try this workflow today and subscribe for tomorrow's AI tool breakdown.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        write_test_voice(output_mp3_path, output_srt_path.read_text(encoding="utf-8"))
        return TTSResult(
            provider_name="edge_tts",
            voice_name=voice_name,
            language="en-IN",
            speech_rate=speech_rate,
            pitch=pitch,
            mp3_path=output_mp3_path,
            srt_path=output_srt_path,
            duration_seconds=19.0,
            spoken_text=text,
        )


class TestShortsViralOptimizationAndMonitoring(unittest.TestCase):
    """End-to-end verification of Shorts Optimizer, Scoring, 2-Gate Approval, Upload Metadata & Analytics."""

    def setUp(self) -> None:
        # The channel duplicate-title lookup has its own test; keep these tests' mocked API replies for the upload.
        _title_patch = patch("services.youtube_data_service.find_same_title_on_channel", return_value=None)
        _title_patch.start()
        self.addCleanup(_title_patch.stop)
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "shorts_opt.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config: AppConfig = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "logs_dir": self.tmp / "logs",
                "credentials_dir": self.tmp / "credentials",
                "content_dir": self.tmp / "content",
                "audio_dir": self.tmp / "content" / "audio",
                "subtitles_dir": self.tmp / "content" / "subtitles",
                "assets_dir": self.tmp / "content" / "assets",
                "thumbnails_dir": self.tmp / "content" / "thumbnails",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
                "ffmpeg_enabled": False,
                "visual_mode": "hybrid",
                "hybrid_require_script_approval": False,
                "automation_mode": "hybrid",
            }
        )
        for folder in (
            self.config.logs_dir,
            self.config.credentials_dir,
            self.config.audio_dir,
            self.config.subtitles_dir,
            self.config.assets_dir,
            self.config.thumbnails_dir,
            self.config.previews_dir,
            self.config.drafts_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

        self.secret_file = self.config.credentials_dir / "client_secret_test.json"
        self.secret_file.write_text(
            json.dumps(
                {
                    "installed": {
                        "client_id": "test-client",
                        "client_secret": "test-secret",
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                    }
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def _create_ready_short(self, with_rendered_mp4: bool = True, slow_intro: bool = False) -> int:
        idea_id = db.create_video_idea(
            self.db_path,
            title="AI Prompt Templates That Save 3 Hours",
            category="AI",
            niche="Productivity",
            target_audience="Software developers & students",
            notes="Practical AI prompt templates for coding checklists.",
            target_format="Shorts (30-60s)",
        )
        line1 = (
            "Hello guys welcome back to my channel today we talk about templates."
            if slow_intro
            else "Stop formatting AI prompts manually every single morning."
        )
        script_body = "\n".join(
            [
                line1,
                "Reusable prompt templates automate repetitive code reviews and checklists cleanly without extra guesswork.",
                "Instead of rewriting instructions, save one structured system template for testing, refactoring, and summaries.",
                "Even better, pair templates with a short verification step so outputs stay accurate.",
                "Try one prompt template today and subscribe for tomorrow's AI tool breakdown.",
            ]
        )
        db.upsert_script(
            self.db_path,
            idea_id=idea_id,
            title="AI Prompt Templates That Save 3 Hours",
            format_type="Shorts (30-60s)",
            opening_hook=line1,
            content=script_body,
            word_count=len(script_body.split()),
            cta="Try one prompt template today and subscribe!",
            scenes_json=json.dumps(
                [
                    {"scene_number": 1, "narration": line1, "visuals": "Clean coding dashboard"},
                    {"scene_number": 2, "narration": "Reusable prompt templates", "visuals": "Developer workflow diagram"},
                ]
            ),
        )
        mp3 = self.config.audio_dir / f"idea_{idea_id}.mp3"
        mp3.write_bytes(b"ID3" + b"\x00" * 512)
        srt = self.config.subtitles_dir / f"idea_{idea_id}.srt"
        srt.write_text(
            "\n".join(
                [
                    "1",
                    "00:00:00,000 --> 00:00:04,500",
                    line1[:55],
                    "",
                    "2",
                    "00:00:04,500 --> 00:00:10,500",
                    "Reusable prompt templates automate checklists.",
                    "",
                    "3",
                    "00:00:10,500 --> 00:00:16,500",
                    "Try one template today and subscribe.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        db.upsert_voiceover(
            self.db_path,
            idea_id=idea_id,
            audio_path=str(mp3),
            subtitle_path=str(srt),
            duration_seconds=16.5,
            status="Generated (MP3 + SRT)",
        )

        img_path = self.tmp / f"short_{idea_id}.png"
        Image.new("RGB", (720, 1280), (20, 40, 80)).save(img_path)
        save_uploaded_authorized_asset(
            self.config,
            idea_id,
            "scene1.png",
            img_path.read_bytes(),
            asset_type="image",
            license_status="Original Creation",
            scene_number=1,
        )

        draft_dir = self.config.drafts_dir / f"idea_{idea_id}"
        draft_dir.mkdir(parents=True, exist_ok=True)
        out_mp4 = draft_dir / "final.mp4"
        if with_rendered_mp4:
            out_mp4.write_bytes(b"ftypmp42shortsdemo" + b"\x00" * 512)
        db.upsert_generated_video_notes(
            self.db_path,
            idea_id=idea_id,
            aspect_ratio="9:16",
            resolution="1080x1920",
            subtitle_path=str(srt),
            output_path=str(out_mp4) if with_rendered_mp4 else "",
            preview_approved=True,
            duration_seconds=16.5,
            status="Ready",
        )
        idea_obj = db.get_video_idea(self.db_path, idea_id)
        assert idea_obj is not None
        create_thumbnail_variations(self.config, idea_obj, format_type="9:16 Shorts")
        db.update_video_idea_fields(
            self.db_path,
            idea_id,
            seo_title="AI Prompt Templates That Save 3 Hours",
            seo_description="Learn how AI prompt templates save hours for coding workflows.\n\n#Shorts #AI #Prompt",
            seo_tags="ai, prompt templates, developer workflow",
            seo_hashtags="#Shorts #AI #PromptTemplates #Coding",
            metadata_preview_approved=1,
        )
        return idea_id

    def test_rubric_weights_and_eligibility_thresholds(self) -> None:
        self.assertEqual(sum(SCORE_WEIGHTS.values()), 100)
        self.assertEqual(compute_readiness_eligibility(92.0, [])[0], "eligible")
        self.assertEqual(compute_readiness_eligibility(78.0, [])[0], "recommend_improvements")
        self.assertEqual(compute_readiness_eligibility(62.0, [])[0], "return_for_revision")
        self.assertEqual(
            compute_readiness_eligibility(99.0, ["Copyright failure: Unlicensed asset"])[0],
            "blocked",
        )

    def test_shorts_optimization_hooks_hashtags_and_hook_selection(self) -> None:
        idea_id = self._create_ready_short(with_rendered_mp4=True, slow_intro=False)
        res = optimize_shorts_project(self.config, idea_id, allow_ai=False, save_to_db=True)

        self.assertIn("NOT a viral-view prediction", SCORE_DISCLAIMER)
        self.assertEqual(res["disclaimer"], SCORE_DISCLAIMER)
        self.assertEqual(len(res["hook_optimization"]["alternatives"]), 3)
        self.assertEqual(len(res["seo_optimization"]["title_options"]), 3)
        self.assertGreaterEqual(res["readiness_score"], 85.0)
        self.assertEqual(res["eligibility_status"], "eligible")

        # Hashtag spam check rejects #fyp / #viral spam
        bad_ok, bad_issues, bad_pts = validate_shorts_hashtags("#viral #fyp #trending #love #sub4sub #meme #explore", ["ai"], "AI")
        self.assertFalse(bad_ok)
        self.assertLess(bad_pts, 4.0)
        self.assertTrue(bad_issues)

        good_tags = build_topic_grounded_hashtags({"category": "AI"}, ["prompt", "workflow", "coding"])
        self.assertIn("#Shorts", good_tags)
        good_ok, _, _ = validate_shorts_hashtags(good_tags, ["prompt", "workflow"], "AI")
        self.assertTrue(good_ok)

        # Switching hook updates VideoIdea.selected_hook and persists refreshed report
        alt2 = res["hook_optimization"]["alternatives"][1]["hook_text"]
        ok_sw, _ = select_shorts_hook(self.config, idea_id, alt2)
        self.assertTrue(ok_sw)
        updated = db.get_video_idea(self.db_path, idea_id)
        assert updated is not None
        self.assertEqual(updated["selected_hook"], alt2)

        saved_rep = db.get_latest_quality_report(self.db_path, idea_id, audit_kind="shorts_optimization")
        self.assertIsNotNone(saved_rep)
        assert saved_rep is not None
        self.assertEqual(saved_rep["audit_kind"], "shorts_optimization")
        self.assertEqual(saved_rep["eligibility_status"], "eligible")

    def test_critical_failure_blocks_approval_and_upload_even_if_script_gate_skipped(self) -> None:
        # Gate 1 approved -> NO Script Approval gate required -> fails when critical MP4 missing under ffmpeg_enabled=True
        strict_cfg = type(self.config)(**{**self.config.__dict__, "ffmpeg_enabled": True})
        idea_id = self._create_ready_short(with_rendered_mp4=False, slow_intro=True)
        res = optimize_shorts_project(strict_cfg, idea_id, allow_ai=False, save_to_db=True)
        self.assertEqual(res["eligibility_status"], "blocked")
        self.assertTrue(res["critical_failures"])

        ok_app, msg_app = submit_approval_decision(
            strict_cfg.db_path,
            idea_id,
            "Publishing Approval",
            "Approved",
            "Trying to bypass blocker",
            ffmpeg_enabled=True,
        )
        self.assertFalse(ok_app)
        self.assertIn("blocked", msg_app.lower())

        # Direct DB final approval record still blocked at upload_approved_video due to QualityReport blockers
        db.record_approval_decision(strict_cfg.db_path, idea_id, "Publishing Approval", "Approved", "Manual")
        with self.assertRaises(WorkflowPolicyError):
            upload_approved_video(strict_cfg, idea_id, privacy_status="private")

    def test_two_gate_shorts_pipeline_without_mandatory_script_approval(self) -> None:
        idea_id = db.create_video_idea(
            self.db_path,
            title="3 Free AI Automation Habits",
            category="AI",
            target_format="Shorts (30-60s)",
        )
        # Only Gate 1 (Topic Approval) is approved; NO Script Approval record exists!
        move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        submit_approval_decision(self.db_path, idea_id, "Topic Approval", "Approved", "Topic looks strong", ffmpeg_enabled=False)

        db.upsert_script(
            self.db_path,
            idea_id=idea_id,
            title="3 Free AI Automation Habits",
            format_type="Shorts (30-60s)",
            opening_hook="Stop doing repetitive daily reporting manually.",
            content=(
                "Stop doing repetitive daily reporting manually.\n"
                "Batch your summaries into a reusable checklist.\n"
                "Let scheduled jobs draft status notes automatically while you review final decisions.\n"
                "Subscribe for tomorrow's automation tip."
            ),
            word_count=32,
            cta="Subscribe for tomorrow's automation tip.",
        )

        with patch("services.orchestrator_service.run_auto_visuals_for_idea") as mock_av:
            def _fake_av(cfg, idea_arg, **_kw):
                p = cfg.assets_dir / "sc1.png"
                Image.new("RGB", (720, 1280), (15, 25, 45)).save(p)
                save_uploaded_authorized_asset(cfg, idea_id, "sc1.png", p.read_bytes(), asset_type="image", license_status="Original Creation", scene_number=1)
                return {"ok": True, "scenes": [{"scene_number": 1, "asset_path": str(p)}]}

            mock_av.side_effect = _fake_av
            with fake_rendering():
                ok_prod, msg_prod = run_automated_production_for_idea(
                    dataclasses.replace(self.config, ffmpeg_enabled=True),
                    idea_id,
                    tts_provider_instance=_FakeShortsTTS(),
                    use_ai_for_seo=False,
                )

        self.assertTrue(ok_prod, msg_prod)
        final_idea = db.get_video_idea(self.db_path, idea_id)
        assert final_idea is not None
        self.assertEqual(final_idea["current_stage"], "Publishing Approval")
        self.assertEqual(final_idea["stage_status"], "Pending Approval")
        rep = db.get_latest_quality_report(self.db_path, idea_id, audit_kind="shorts_optimization")
        self.assertIsNotNone(rep)

    def test_validate_rendered_video_strict_decode_pyav_aspect_and_audio_check(self) -> None:
        bad_mp4 = self.tmp / "corrupt.mp4"
        bad_mp4.write_bytes(b"not-a-valid-mp4-stream" * 300)
        strict_cfg = type(self.config)(**{**self.config.__dict__, "ffmpeg_enabled": True})

        fake_vs = MagicMock(type="video", codec_context=MagicMock(width=1920, height=1080))
        fake_container = MagicMock()
        fake_container.streams = [fake_vs]  # missing audio + wrong 16:9 orientation for 9:16 Short!
        fake_container.decode.return_value = [MagicMock()]
        fake_container.__enter__.return_value = fake_container
        fake_container.__exit__.return_value = False
        fake_av = MagicMock(open=MagicMock(return_value=fake_container))

        with patch("services.video_production_service.importlib.import_module", return_value=fake_av):
            rep = validate_rendered_video(strict_cfg, bad_mp4, expected_aspect="9:16", strict_decode=True)
        self.assertFalse(rep.passed)
        self.assertTrue(any("audio" in e.lower() for e in rep.errors))

    @patch("services.youtube_client.requests.request")
    def test_pre_approval_metadata_upload_and_post_publish_monitoring(self, mock_req: MagicMock) -> None:
        save_tokens(
            self.config,
            {"access_token": "TOK_SHORTS", "refresh_token": "REF", "expires_at": int(time.time()) + 3600},
        )
        idea_id = self._create_ready_short(with_rendered_mp4=True)
        ok_ed, _ = save_approval_edits(
            db_path=self.config.db_path,
            idea_id=idea_id,
            gate_stage="Publishing Approval",
            title="AI Prompt Templates Updated",
            notes="Updated before Gate 2",
            seo_title="3 AI Prompt Templates That Cut Work in Half",
            seo_description="Updated grounded description.\n#Shorts #AI",
            seo_tags="ai, coding, productivity",
            intended_privacy="unlisted",
            seo_hashtags="#Shorts #AI #Coding",
            made_for_kids=True,
            target_publish_at_utc="2027-02-01T15:00:00Z",
        )
        self.assertTrue(ok_ed)

        optimize_shorts_project(self.config, idea_id, allow_ai=False, save_to_db=True)
        ok_app, msg_app = submit_approval_decision(
            self.config.db_path, idea_id, "Publishing Approval", "Approved", "Metadata verified", ffmpeg_enabled=False
        )
        self.assertTrue(ok_app, msg_app)

        # Mock resumable upload + thumbnail + post-publish analytics (1h empty delay, 3h populated Shorts metrics)
        init_resp = MagicMock(status_code=200, headers={"Location": "https://upload.example.com/s1"})
        vid_resp = MagicMock(status_code=200)
        vid_resp.json.return_value = {"id": "SHORTS_YT_123"}
        thumb_resp = MagicMock(status_code=200)
        thumb_resp.json.return_value = {"items": [{}]}

        an_empty = MagicMock(status_code=200)
        an_empty.json.return_value = {"columnHeaders": [{"name": "views"}], "rows": []}
        an_full = MagicMock(status_code=200)
        an_full.json.return_value = {
            "columnHeaders": [
                {"name": "views"},
                {"name": "engagedViews"},
                {"name": "estimatedMinutesWatched"},
                {"name": "averageViewDuration"},
                {"name": "averageViewPercentage"},
                {"name": "subscribersGained"},
                {"name": "likes"},
                {"name": "comments"},
                {"name": "shares"},
            ],
            "rows": [[1250, 950, 420.5, 20.2, 108.5, 14, 88, 9, 21]],
        }
        mock_req.side_effect = [init_resp, vid_resp, thumb_resp, an_empty, an_full]

        up_res = upload_approved_video(
            self.config,
            idea_id,
            privacy_status="private",
            scheduled_publish_at="2027-02-01T15:00:00Z",
            upload_thumbnail=True,
        )
        self.assertEqual(up_res["video_id"], "SHORTS_YT_123")
        # Verify selfDeclaredMadeForKids was sent accurately in init payload
        sent_payload = mock_req.call_args_list[0].kwargs["json"]
        self.assertTrue(sent_payload["status"]["selfDeclaredMadeForKids"])

        # Post-publish windows calculation for 4 hours elapsed -> 1h and 3h due!
        pub_dt = datetime.now(timezone.utc) - timedelta(hours=4)
        due = get_due_snapshot_windows(pub_dt, set())
        self.assertEqual(due, ["1h", "3h"])

        # Trigger monitoring 4h after publish (1h returns delay/None, 3h returns full metrics)
        mon = run_post_publish_monitoring(
            self.config,
            now_utc=datetime.now(timezone.utc) + timedelta(hours=4),
            trigger_source="test",
        )
        self.assertEqual(mon["snapshots_collected"], 2)

        recs = build_performance_recommendations(self.config.db_path)
        self.assertTrue(recs["has_sufficient_data"])
        self.assertIn("AI", recs["recommended_categories"])


if __name__ == "__main__":
    unittest.main()
