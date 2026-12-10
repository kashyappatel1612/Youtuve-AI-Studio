"""Tests for Phase 4 & 5: AI topic discovery, custom cadence rules, scheduled publish, and fallback."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config.settings import load_config
from core import database as db
from core.exceptions import WorkflowPolicyError
from core.logger import reset_logging
from services.ai_providers import AIProvider, generate_with_fallback
from services.job_queue_service import claim_next_job
from services.project_service import submit_approval_decision
from services.publishing_scheduler_service import (
    cancel_scheduled_publish,
    create_schedule_rule,
    enqueue_due_scheduled_publishes,
    list_scheduled_publishes,
    process_single_scheduled_publish,
    project_upcoming_slots,
    schedule_approved_publish,
)
from services.topic_discovery_agent import discover_and_queue_topics
from services.web_research_service import ResearchEvidenceBundle, SourceReference


class _DiscoveryAIStub(AIProvider):
    provider_name = "gemini"
    model_name = "stub-gemini"

    def is_configured(self) -> tuple[bool, str]:
        return True, "ok"

    def health_check(self) -> tuple[bool, str]:
        return True, "ok"

    def generate(self, system_prompt: str, user_prompt: str, json_mode: bool = False, temperature: float = 0.5) -> str:
        return json.dumps(
            {
                "topics": [
                    {
                        "title": "AI Study Assistant Workflow",
                        "category": "AI",
                        "target_audience": "Indian students",
                        "angle_notes": "Practical study automation.",
                        "competing_videos_summary": "Check manual",
                        "search_interest_summary": "High student curiosity",
                        "claim_warnings": [],
                        "relevance_score": 9.0,
                        "audience_interest_score": 8.5,
                        "originality_score": 8.5,
                        "scoring_rationale": "Relevant and original.",
                        "reference_indices": [1],
                    },
                    {
                        "title": "AI Study Assistant Workflow",  # Duplicate in same batch
                        "category": "AI",
                        "target_audience": "Indian students",
                        "angle_notes": "Dup",
                        "competing_videos_summary": "Check manual",
                        "search_interest_summary": "High",
                        "claim_warnings": [],
                        "relevance_score": 8.0,
                        "audience_interest_score": 8.0,
                        "originality_score": 8.0,
                        "scoring_rationale": "Dup",
                        "reference_indices": [1],
                    },
                    {
                        "title": "Local Privacy Tools for Creators",
                        "category": "Technology",
                        "target_audience": "Solo creators",
                        "angle_notes": "Zero-cloud workflow.",
                        "competing_videos_summary": "Check manual",
                        "search_interest_summary": "Growing",
                        "claim_warnings": [],
                        "relevance_score": 8.5,
                        "audience_interest_score": 8.0,
                        "originality_score": 9.0,
                        "scoring_rationale": "Original angle.",
                        "reference_indices": [1],
                    },
                ]
            }
        )


class TestHybridDiscoveryAndScheduler(unittest.TestCase):
    """Verify custom cadence rules, timezone slots, topic discovery dedupe, and scheduled publish."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "hybrid_p4.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "logs_dir": self.tmp / "logs",
                "ffmpeg_enabled": False,
                "automation_enabled": False,
            }
        )

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_custom_schedule_rules_timezone_and_topic_discovery_dedupe(self) -> None:
        rid = create_schedule_rule(
            self.db_path,
            name="IST Custom Cadence",
            cadence_type="daily",
            publish_time_local="18:30",
            timezone_name="Asia/Kolkata",
            format_mix={"Shorts (30-60s)": 2, "Long-form (5-10m)": 1},
            categories=["Business", "AI"],
            default_privacy="private",
            upload_mode="youtube_schedule_publishAt",
        )
        self.assertGreater(rid, 0)

        now_utc = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)
        slots = project_upcoming_slots(self.db_path, horizon_days=5, now_utc=now_utc)
        self.assertEqual(len(slots), 5)
        # 18:30 IST (+05:30) == 13:00 UTC
        self.assertIn("T13:00:00Z", slots[0]["target_publish_at_utc"])
        self.assertEqual(slots[0]["target_format"], "Shorts (30-60s)")
        self.assertEqual(slots[2]["target_format"], "Long-form (5-10m)")

        # Analytics linked to Business should rank Business as top category
        b_id = db.create_video_idea(self.db_path, title="Existing Business Video", category="Business")
        db.save_analytics_reports(
            self.db_path,
            [{"idea_id": b_id, "metric_date": "2026-12-08", "youtube_video_id": "V1", "views": 500}],
        )

        ev = ResearchEvidenceBundle(
            query="AI",
            references=[
                SourceReference(
                    source_name="Wikipedia",
                    title="Artificial intelligence",
                    url="https://en.wikipedia.org/wiki/Artificial_intelligence",
                    snippet="Overview",
                    reliability_note="Verified",
                )
            ],
        )
        created = discover_and_queue_topics(
            self.config,
            seed_queries=["AI workflows"],
            max_topics=3,
            schedule_slots=slots,
            provider_instance=_DiscoveryAIStub(),
            evidence_override=ev,
        )
        # Duplicate title in batch must be filtered out -> 2 created
        self.assertEqual(len(created), 2)
        pending = db.list_pending_approval_requests(self.db_path, gate_stage="Topic Approval")
        self.assertEqual(len(pending), 2)

        idea0 = db.get_video_idea(self.db_path, created[0])
        assert idea0 is not None
        self.assertEqual(idea0["source_type"], "ai_discovered")
        self.assertTrue(bool(idea0["target_publish_at_utc"]))

        # Running discovery again with same titles produces 0 duplicates
        created_again = discover_and_queue_topics(
            self.config,
            seed_queries=["AI workflows"],
            max_topics=3,
            provider_instance=_DiscoveryAIStub(),
            evidence_override=ev,
        )
        self.assertEqual(created_again, [])

    def test_scheduled_publish_requires_final_approval_and_executes_when_due(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Scheduled Release Video")
        future_dt = datetime.now(timezone.utc) + timedelta(days=2)

        # Must block before Publishing Approval
        with self.assertRaises(WorkflowPolicyError):
            schedule_approved_publish(self.db_path, idea_id, future_dt)

        # Approve Gate 2
        submit_approval_decision(
            self.db_path, idea_id, "Publishing Approval", "Approved", "Ship scheduled", ffmpeg_enabled=False
        )

        ok, _, qid = schedule_approved_publish(
            self.db_path,
            idea_id,
            future_dt,
            approved_privacy="private",
            upload_mode="upload_at_time",
        )
        self.assertTrue(ok)
        assert qid is not None

        # Not due yet -> 0 enqueued
        self.assertEqual(enqueue_due_scheduled_publishes(self.config, now_utc=datetime.now(timezone.utc)), 0)

        # When due -> enqueued and processed via upload_fn
        self.assertEqual(
            enqueue_due_scheduled_publishes(self.config, now_utc=future_dt + timedelta(minutes=1)),
            1,
        )
        claimed = claim_next_job(self.db_path, worker_id="pub-w")
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed["job_type"], "publish_upload")

        msg = process_single_scheduled_publish(
            self.config,
            idea_id,
            upload_fn=lambda **kw: {"video_id": "YT_SCHED_777"},
        )
        self.assertIn("YT_SCHED_777", msg)
        rows = list_scheduled_publishes(self.db_path)
        self.assertEqual(rows[0]["status"], "published")

        # Cancel path test on a second item
        idea2 = db.create_video_idea(self.db_path, title="Cancel Sched")
        submit_approval_decision(self.db_path, idea2, "Publishing Approval", "Approved", "ok", ffmpeg_enabled=False)
        _, _, qid2 = schedule_approved_publish(self.db_path, idea2, future_dt)
        assert qid2 is not None
        self.assertTrue(cancel_scheduled_publish(self.db_path, qid2))

    def test_ai_fallback_chain_raises_cleanly_when_unconfigured(self) -> None:
        cfg = type(self.config)(**{**self.config.__dict__, "ai_provider": "openai"})
        from unittest.mock import patch
        from core.exceptions import AIProviderError

        with patch("services.ai_providers.OllamaProvider.generate", side_effect=AIProviderError("down")):
            with patch.dict("os.environ", {"OPENAI_API_KEY": "", "GEMINI_API_KEY": ""}, clear=False):
                with self.assertRaises(AIProviderError):
                    generate_with_fallback(cfg, "sys", "usr", provider_order=("openai", "gemini", "ollama"))


if __name__ == "__main__":
    unittest.main()
