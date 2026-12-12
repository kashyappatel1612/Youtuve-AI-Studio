"""Tests for Phase 2: durable SQLite job queue, lease recovery, and hybrid worker automation."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from config.settings import load_config
from core import database as db
from core.exceptions import WorkflowPolicyError
from core.logger import reset_logging
from core.models import PipelineJob, utc_now
from services.ai_providers import AIProvider
from services.job_queue_service import (
    cancel_job,
    claim_next_job,
    complete_job,
    enqueue_job,
    fail_job,
    get_queue_summary,
    reap_expired_jobs,
)
from services.orchestrator_service import (
    run_automated_production_for_idea,
    run_automated_script_for_idea,
)
from services.project_service import move_project_stage, submit_approval_decision
from services.tts_providers import EdgeTTSProvider, TTSProvider, TTSResult, VoiceProfile, build_fallback_srt
from worker.runner import run_worker_tick
from tests.render_fakes import fake_rendering, write_test_voice


class _HybridAIStub(AIProvider):
    # This is an in-process script/SEO double, not a real Gemini image client.
    # Keeping it distinct prevents the production orchestration from enabling
    # external visual API calls during a unit test.
    provider_name = "test_stub"
    model_name = "stub-gemini"

    def is_configured(self) -> tuple[bool, str]:
        return True, "ok"

    def health_check(self) -> tuple[bool, str]:
        return True, "ok"

    def generate(self, system_prompt: str, user_prompt: str, json_mode: bool = False, temperature: float = 0.5) -> str:
        if "title_suggestions" in user_prompt:
            return json.dumps(
                {
                    "title_suggestions": ["Hybrid AI Workflow Demo", "Fast Hinglish Channel Setup"],
                    "description": "Complete Hinglish walkthrough of hybrid AI automation.",
                    "tags": "ai, youtube, hinglish",
                    "hashtags": "#AI #Hinglish #Automation",
                    "chapters": "00:00 Intro\n00:25 Pipeline",
                }
            )
        return json.dumps(
            {
                "title": "Hybrid AI Workflow Demo",
                "duration_target": "45 seconds (30-60s)",
                "opening_hook": "Kya aapka channel automation abhi bhi manual kaam mein atka hai?",
                "scenes": [
                    {
                        "scene_number": 1,
                        "time_range": "0:00 - 0:20",
                        "narration": "Aaj hum hybrid automation pipeline dekhenge.",
                        "visuals": "Clean architecture diagram card",
                        "editing_instructions": "Bold captions",
                    },
                    {
                        "scene_number": 2,
                        "time_range": "0:20 - 0:45",
                        "narration": "Human sirf topic aur final publish approve karta hai.",
                        "visuals": "Approval Center highlight",
                        "editing_instructions": "Smooth fade",
                    },
                ],
                "conclusion": "Smart hybrid system time bachata hai aur quality maintain rakhta hai.",
                "cta": "Subscribe karein aur comment mein feedback dein.",
            }
        )


class _HybridTTSStub(TTSProvider):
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
        output_mp3_path.parent.mkdir(parents=True, exist_ok=True)
        output_srt_path.parent.mkdir(parents=True, exist_ok=True)
        srt_text, dur = build_fallback_srt(text)
        output_srt_path.write_text(srt_text, encoding="utf-8")
        write_test_voice(output_mp3_path, srt_text)
        return TTSResult(
            provider_name="edge_tts",
            voice_name=voice_name,
            language="en-IN",
            speech_rate=speech_rate,
            pitch=pitch,
            mp3_path=output_mp3_path,
            srt_path=output_srt_path,
            duration_seconds=max(30.0, dur),
            spoken_text=text,
        )


class TestJobQueueAndWorker(unittest.TestCase):
    """Verify durable queue operations, lease reaping, and 2-gate hybrid automation."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "queue_test.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "logs_dir": self.tmp / "logs",
                "audio_dir": self.tmp / "content" / "audio",
                "subtitles_dir": self.tmp / "content" / "subtitles",
                "assets_dir": self.tmp / "content" / "assets",
                "thumbnails_dir": self.tmp / "content" / "thumbnails",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
                "ffmpeg_enabled": False,
                "automation_enabled": False,
                # Unit tests must not perform paid/remote visual API calls just
                # because a developer has a local Gemini key configured.
                "gemini_api_key_set": False,
                "pexels_api_key_set": False,
                "pixabay_api_key_set": False,
            }
        )
        for folder in (
            self.config.logs_dir,
            self.config.audio_dir,
            self.config.subtitles_dir,
            self.config.assets_dir,
            self.config.thumbnails_dir,
            self.config.previews_dir,
            self.config.drafts_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_queue_dedupe_claim_retry_dead_letter_and_lease_reap(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Queue Item")
        jid1, created1 = enqueue_job(self.db_path, "production_pipeline", idea_id=idea_id, max_attempts=2)
        self.assertTrue(created1)
        jid2, created2 = enqueue_job(self.db_path, "production_pipeline", idea_id=idea_id, max_attempts=2)
        self.assertFalse(created2)
        self.assertEqual(jid1, jid2)

        claimed = claim_next_job(self.db_path, worker_id="w1")
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed["id"], jid1)
        self.assertEqual(claimed["attempt"], 1)
        self.assertIsNone(claim_next_job(self.db_path, worker_id="w2"))

        # Fail once -> requeued
        status1 = fail_job(self.db_path, jid1, "Transient glitch", backoff_seconds=0)
        self.assertEqual(status1, "requeued")

        # Claim attempt 2 and expire lease artificially -> reaper moves to dead_letter
        claimed2 = claim_next_job(self.db_path, worker_id="w2")
        self.assertIsNotNone(claimed2)
        with db.session_scope(self.db_path) as session:
            row = session.get(PipelineJob, jid1)
            assert row is not None
            row.lease_expires_at = utc_now() - timedelta(minutes=1)

        reaped = reap_expired_jobs(self.db_path)
        self.assertEqual(reaped["dead_letter"], 1)

        # Separate job completes and cancel works on queued job
        j_ok, _ = enqueue_job(self.db_path, "analytics_sync", dedupe_open=False)
        j_can, _ = enqueue_job(self.db_path, "topic_discovery", dedupe_open=False)
        self.assertTrue(cancel_job(self.db_path, j_can))
        c_ok = claim_next_job(self.db_path, worker_id="w3")
        assert c_ok is not None
        self.assertTrue(complete_job(self.db_path, c_ok["id"], "done"))

        summary = get_queue_summary(self.db_path)
        self.assertEqual(summary["dead_letter"], 1)
        self.assertEqual(summary["completed"], 1)
        self.assertEqual(summary["cancelled"], 1)

    def test_hybrid_two_gate_automation_generates_script_without_script_gate_and_stops_at_final_gate(self) -> None:
        db.set_preference(self.db_path, "hybrid_require_script_approval", "false")
        idea_id = db.create_video_idea(self.db_path, title="Hybrid Shorts Topic", target_format="Shorts (30-60s)")

        # Cannot automate before Topic Approval
        with self.assertRaises(WorkflowPolicyError):
            run_automated_script_for_idea(self.config, idea_id, provider_instance=_HybridAIStub())

        move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        submit_approval_decision(self.db_path, idea_id, "Topic Approval", "Approved", "Go", ffmpeg_enabled=False)

        with fake_rendering():
            ok, msg = run_automated_production_for_idea(
                dataclasses.replace(self.config, ffmpeg_enabled=True),
                idea_id,
                tts_provider_instance=_HybridTTSStub(),
                ai_provider_instance=_HybridAIStub(),
                use_ai_for_seo=True,
                require_script_approval=False,
            )
        self.assertTrue(ok, msg=msg)

        final_idea = db.get_video_idea(self.db_path, idea_id)
        assert final_idea is not None
        self.assertEqual(final_idea["current_stage"], "Publishing Approval")
        self.assertTrue(bool(final_idea["script_draft"]))
        self.assertFalse(final_idea["video_preview_approved"])  # No fake auto-preview approval!
        self.assertTrue(Path(final_idea["voiceover_audio_path"]).exists())

    def test_worker_tick_enqueues_and_records_heartbeat(self) -> None:
        summary = run_worker_tick(self.config, "test-worker")
        self.assertIn("completed", summary)
        hb = db.get_preference(self.db_path, "worker_last_heartbeat_utc", "")
        self.assertTrue(hb.endswith("Z"))


if __name__ == "__main__":
    unittest.main()
