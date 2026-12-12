"""End-to-end workflow, APScheduler, approval enforcement & retry tests using sample content."""

from __future__ import annotations

import json
import dataclasses
import tempfile
import unittest
from pathlib import Path

from tests.render_fakes import fake_rendering, write_test_voice
from config.settings import load_config
from core import database as db
from core.exceptions import TTSProviderError, WorkflowPolicyError
from core.workflow import WORKFLOW_STAGES
from services.ai_providers import AIProvider
from services.orchestrator_service import (
    create_weekly_plan_slot,
    run_automated_production_for_idea,
    run_step_with_retries,
)
from services.project_service import (
    move_project_stage,
    save_approval_edits,
    submit_approval_decision,
)
from services.research_agent import run_topic_research, save_researched_topic
from services.scheduler_service import (
    get_scheduler_status,
    run_job_immediately,
    stop_scheduler,
)
from services.script_agent import generate_hinglish_script, save_generated_script
from services.tts_providers import (
    EdgeTTSProvider,
    TTSProvider,
    TTSResult,
    VoiceProfile,
    apply_pronunciation_map,
    build_fallback_srt,
)
from services.web_research_service import ResearchEvidenceBundle, SourceReference


class _SampleAIProvider(AIProvider):
    provider_name = "ollama"
    model_name = "sample-model"

    def is_configured(self) -> tuple[bool, str]:
        return True, "ok"

    def health_check(self) -> tuple[bool, str]:
        return True, "ok"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.5,
    ) -> str:
        if '"topics"' in user_prompt:
            return json.dumps(
                {
                    "topics": [
                        {
                            "title": "Sample Hinglish Guide: Python Automation on Low-RAM PCs",
                            "category": "Digital Skills",
                            "target_audience": "Indian students and solo creators",
                            "angle_notes": "Practical workflow automation without heavy tools.",
                            "competing_videos_summary": "Manual competitor verification noted.",
                            "search_interest_summary": "Consistent interest in beginner Python workflows.",
                            "claim_warnings": ["Avoid promising instant income from automation."],
                            "relevance_score": 9.0,
                            "audience_interest_score": 8.5,
                            "originality_score": 8.0,
                            "scoring_rationale": "Grounded and relevant.",
                            "reference_indices": [1],
                        }
                    ]
                }
            )
        if '"title_suggestions"' in user_prompt:
            return json.dumps(
                {
                    "title_suggestions": [
                        "Sample Hinglish Guide: Python Automation on Low-RAM PCs",
                        "Lightweight SQLite + Python Studio Setup (4 GB RAM)",
                    ],
                    "description": "Step-by-step Hinglish guide for lightweight Python automation.",
                    "tags": "python, sqlite, automation, hinglish",
                    "hashtags": "#Python #SQLite #DigitalSkills",
                    "chapters": "00:00 Introduction\n00:30 Approval Gates",
                }
            )
        return json.dumps(
            {
                "title": "Python Automation on Low-RAM PCs",
                "duration_target": "6-8 minutes (5-10m)",
                "opening_hook": "Kya aap 4 GB RAM laptop par smart Python automation banana chahte hain?",
                "scenes": [
                    {
                        "scene_number": 1,
                        "time_range": "0:00 - 0:30",
                        "narration": "Aaj hum lightweight SQLite aur Python automation setup dekhenge.",
                        "visuals": "Clean studio dashboard overview",
                        "editing_instructions": "Smooth fade and clear captions",
                    },
                    {
                        "scene_number": 2,
                        "time_range": "0:30 - 1:30",
                        "narration": "Har step mein human approval gate rakha gaya hai.",
                        "visuals": "Approval Center checklist highlight",
                        "editing_instructions": "Zoom highlight on Approve button",
                    },
                ],
                "conclusion": "Simple modular tools reliable workflows banate hain.",
                "cta": "Apne feedback comments mein share karein aur channel subscribe karein.",
            }
        )


class _SampleTTSProvider(TTSProvider):
    provider_name = "edge_tts"

    def is_configured(self) -> tuple[bool, str]:
        return True, "ok"

    def get_supported_voices(self, language_filter: str | None = None) -> list[VoiceProfile]:
        return EdgeTTSProvider().get_supported_voices(language_filter)

    def synthesize(
        self,
        text: str,
        voice_name: str,
        speech_rate: str,
        pitch: str,
        pronunciation_map: dict[str, str] | None,
        output_mp3_path: Path,
        output_srt_path: Path,
    ) -> TTSResult:
        spoken = apply_pronunciation_map(text, pronunciation_map)
        output_mp3_path.parent.mkdir(parents=True, exist_ok=True)
        output_srt_path.parent.mkdir(parents=True, exist_ok=True)
        srt_text, dur = build_fallback_srt(spoken)
        output_srt_path.write_text(srt_text, encoding="utf-8")
        write_test_voice(output_mp3_path, srt_text)
        return TTSResult(
            provider_name=self.provider_name,
            voice_name=voice_name,
            language="en-IN",
            speech_rate=speech_rate,
            pitch=pitch,
            mp3_path=output_mp3_path,
            srt_path=output_srt_path,
            duration_seconds=max(30.0, dur),
            spoken_text=spoken,
        )


class TestEndToEndOrchestration(unittest.TestCase):
    """Test complete 13-stage workflow, APScheduler, approvals & retries without publishing."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "e2e_test.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "ffmpeg_enabled": False,
                "automation_enabled": False,
                "audio_dir": self.tmp / "content" / "audio",
                "subtitles_dir": self.tmp / "content" / "subtitles",
                "assets_dir": self.tmp / "content" / "assets",
                "thumbnails_dir": self.tmp / "content" / "thumbnails",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
            }
        )
        for folder in (
            self.config.audio_dir,
            self.config.subtitles_dir,
            self.config.assets_dir,
            self.config.thumbnails_dir,
            self.config.previews_dir,
            self.config.drafts_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        stop_scheduler(self.config)
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_thirteen_stages_and_retry_handling(self) -> None:
        self.assertEqual(len(WORKFLOW_STAGES), 13)
        idea_id = db.create_video_idea(self.db_path, title="Retry Sample")
        attempts = {"n": 0}

        def _flaky() -> str:
            attempts["n"] += 1
            if attempts["n"] < 2:
                raise TTSProviderError("Temporary network glitch")
            return "recovered"

        res = run_step_with_retries(
            self.config, idea_id, "Voiceover", "TTS Test", _flaky, max_retries=2, retry_delay_sec=0.01
        )
        self.assertEqual(res, "recovered")
        self.assertEqual(attempts["n"], 2)

    def test_complete_sample_workflow_without_publishing(self) -> None:
        # 1. Weekly content planning + APScheduler configuration
        ok_plan, _, plan_id = create_weekly_plan_slot(
            self.config,
            week_start_date="2026-12-14",
            category="Digital Skills",
            topic_seed="Python Automation on Low-RAM PCs",
            target_format="Long-form (5-10m)",
            intended_privacy="private",
            auto_produce=True,
        )
        self.assertTrue(ok_plan)
        assert plan_id is not None

        sched_info = get_scheduler_status(self.config)
        self.assertEqual(len(sched_info["jobs"]), 4)
        self.assertIn("shorts_monitoring", {j["id"] for j in sched_info["jobs"]})

        # Queue weekly plan via APScheduler job -> goes to Topic Approval (never skips)
        job_msg = run_job_immediately(self.config, "weekly_content_planner")
        self.assertIn("Queued 1", job_msg)

        plans = db.list_weekly_plans(self.config.db_path)
        queued_idea_id = plans[0]["idea_id"]
        self.assertIsNotNone(queued_idea_id)

        # Verify automated production REFUSES to bypass Topic & Script approvals
        with self.assertRaises(WorkflowPolicyError):
            run_automated_production_for_idea(self.config, queued_idea_id)

        # 2. Full sample content workflow: Research -> Topic Approval -> Script -> Script Approval
        ai_provider = _SampleAIProvider()
        tts_provider = _SampleTTSProvider()
        evidence = ResearchEvidenceBundle(
            query="Python Automation",
            references=[
                SourceReference(
                    source_name="Wikipedia",
                    title="Automation",
                    url="https://en.wikipedia.org/wiki/Automation",
                    snippet="Automation describes technologies that reduce human intervention.",
                    reliability_note="Encyclopedic reference",
                )
            ],
        )
        research_res = run_topic_research(
            self.config,
            seed_topic="Python Automation",
            category="Digital Skills",
            num_ideas=1,
            provider_instance=ai_provider,
            evidence_override=evidence,
        )
        ok_save_topic, _, idea_id = save_researched_topic(self.db_path, research_res.candidates[0])
        self.assertTrue(ok_save_topic)
        assert idea_id is not None

        move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        submit_approval_decision(
            self.db_path, idea_id, "Topic Approval", "Approved", "Topic approved", ffmpeg_enabled=False
        )

        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        script_res = generate_hinglish_script(
            self.config, idea, format_type="Long-form (5-10m)", provider_instance=ai_provider
        )
        save_generated_script(self.db_path, idea_id, script_res)
        move_project_stage(self.db_path, idea_id, "Script Approval", ffmpeg_enabled=False)
        submit_approval_decision(
            self.db_path, idea_id, "Script Approval", "Approved", "Script approved", ffmpeg_enabled=False
        )

        # 3. Automated production runs Voiceover -> Visuals -> Video Plan -> Thumbnail -> SEO -> Final Preview -> Publishing Approval
        with fake_rendering():
            ok_auto, msg_auto = run_automated_production_for_idea(
                dataclasses.replace(self.config, ffmpeg_enabled=True),
                idea_id,
                tts_provider_instance=tts_provider,
                ai_provider_instance=ai_provider,
                use_ai_for_seo=True,
            )
        self.assertTrue(ok_auto, msg=msg_auto)

        # Notification generated when video is ready for approval
        notifs = db.list_notifications(self.db_path, unread_only=True)
        self.assertTrue(any("Video Ready for Publishing Approval" in n["title"] for n in notifs))

        # 4. Pre-approval edit in Approval Center & Publishing Approval (without publishing!)
        ready_idea = db.get_video_idea(self.db_path, idea_id)
        assert ready_idea is not None
        self.assertEqual(ready_idea["current_stage"], "Publishing Approval")
        self.assertIsNotNone(ready_idea["selected_thumbnail"])
        self.assertTrue(Path(ready_idea["voiceover_audio_path"]).exists())
        self.assertTrue(Path(ready_idea["voiceover_subtitle_path"]).exists())

        ok_edit, _ = save_approval_edits(
            db_path=self.db_path,
            idea_id=idea_id,
            gate_stage="Publishing Approval",
            title=ready_idea["title"],
            notes=ready_idea["notes"],
            seo_title="Edited Pre-Approval Title",
            seo_description=ready_idea["seo_description"],
            seo_tags=ready_idea["seo_tags"],
            intended_privacy="unlisted",
        )
        self.assertTrue(ok_edit)

        ok_pub_app, _ = submit_approval_decision(
            self.db_path,
            idea_id,
            "Publishing Approval",
            "Approved",
            "Ready for private/unlisted upload — do not auto-publish",
            ffmpeg_enabled=False,
        )
        self.assertTrue(ok_pub_app)

        final_idea = db.get_video_idea(self.db_path, idea_id)
        assert final_idea is not None
        self.assertEqual(final_idea["current_stage"], "YouTube Upload")
        self.assertEqual(final_idea["intended_privacy"], "unlisted")
        # Confirmed nothing was published automatically
        self.assertEqual(db.list_publishing_history(self.db_path), [])
        # Complete audit trail recorded
        self.assertGreaterEqual(len(db.list_recent_activity(self.db_path, limit=50)), 5)
        self.assertGreaterEqual(len(db.list_approval_requests(self.db_path, limit=20)), 3)


if __name__ == "__main__":
    unittest.main()
