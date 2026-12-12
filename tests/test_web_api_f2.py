"""Approval Center and Topic Research routes, on a temporary database (never the real one)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from api import routes_approvals, routes_core, routes_research
from core import database as db
from services.research_agent import ResearchedTopicCandidate, ResearchRunResult
from services.web_research_service import ResearchEvidenceBundle
from tests.test_web_api import _cfg


def _candidate(title: str) -> ResearchedTopicCandidate:
    return ResearchedTopicCandidate(
        title=title,
        category="AI",
        target_audience="Students",
        angle_notes="One workflow, shown end to end.",
        competing_videos_summary="",
        search_interest_summary="",
        claim_warnings=["Check the free tier limits"],
        relevance_score=8.0,
        audience_interest_score=7.5,
        originality_score=7.0,
        composite_score=7.6,
        scoring_rationale="Useful for students.",
        references=[{"source_name": "Wikipedia", "title": "AI", "url": "https://en.wikipedia.org/wiki/AI", "reliability_note": ""}],
        target_format="Shorts (30-60s)",
    )


class F2Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = _cfg(Path(self._tmp.name))
        self.patches = [
            mock.patch.object(m, "get_config", return_value=self.cfg) for m in (routes_core, routes_approvals, routes_research)
        ]
        # Production queueing is tested elsewhere; here we only check it is asked for.
        self.queue = mock.patch(
            "services.scheduler_service.queue_production_after_topic_approval", return_value=(True, "Production queued.")
        )
        for p in self.patches:
            p.start()
        self.queue_mock = self.queue.start()

    def tearDown(self) -> None:
        self.queue.stop()
        for p in self.patches:
            p.stop()
        routes_research._RUNS.clear()
        routes_research._ORDER.clear()
        url = db.get_database_url(self.cfg.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self._tmp.cleanup()

    def _new(self, title: str, submit: bool = True) -> int:
        return routes_core.create_project(routes_core.NewProject(title=title, submit_for_approval=submit))["project"]["id"]


class TestApprovals(F2Base):
    def test_topic_gate_listed_then_approved_and_production_requested(self) -> None:
        idea_id = self._new("Five free AI tools for exams")
        data = routes_approvals.approvals()
        self.assertEqual([(p["project"]["id"], p["gate"]) for p in data["pending"]], [(idea_id, "topic")])
        self.assertEqual(data["pending"][0]["gate_number"], 1)

        res = routes_approvals.decide(idea_id, routes_approvals.Decision(gate="topic", decision="Approved", notes="Good angle"))
        self.assertTrue(res["production_queued"])
        self.queue_mock.assert_called_once()
        self.assertNotEqual(db.get_video_idea(self.cfg.db_path, idea_id)["current_stage"], "Topic Approval")
        after = routes_approvals.approvals()
        self.assertEqual(after["pending"], [])
        self.assertEqual(after["history"][0]["decision"], "Approved")
        self.assertEqual(after["history"][0]["notes"], "Good angle")

    def test_reject_keeps_the_video(self) -> None:
        idea_id = self._new("A topic to reject")
        routes_approvals.decide(idea_id, routes_approvals.Decision(gate="topic", decision="Rejected"))
        self.queue_mock.assert_not_called()
        self.assertEqual(db.get_video_idea(self.cfg.db_path, idea_id)["stage_status"], "Blocked")

    def test_schedule_only_with_final_approval_and_in_future(self) -> None:
        idea_id = self._new("Schedule rules")
        future = routes_approvals.Schedule(publish_at_utc=datetime.now(timezone.utc) + timedelta(days=1))
        with self.assertRaises(HTTPException) as ctx:
            routes_approvals.decide(idea_id, routes_approvals.Decision(gate="topic", decision="Approved", schedule=future))
        self.assertEqual(ctx.exception.status_code, 422)
        past = routes_approvals.Schedule(publish_at_utc=datetime.now(timezone.utc) - timedelta(hours=1))
        with self.assertRaises(HTTPException):
            routes_approvals.decide(idea_id, routes_approvals.Decision(gate="final", decision="Approved", schedule=past))

    def test_final_gate_refused_without_a_video(self) -> None:
        idea_id = self._new("No video yet", submit=False)
        with self.assertRaises(HTTPException) as ctx:
            routes_approvals.submit(idea_id, routes_approvals.SubmitGate(gate="final"))
        self.assertEqual(ctx.exception.status_code, 409)

    def test_unknown_video_is_404(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            routes_approvals.decide(999, routes_approvals.Decision(gate="topic", decision="Approved"))
        self.assertEqual(ctx.exception.status_code, 404)


class TestResearch(F2Base):
    def _fake_run(self, *titles: str) -> str:
        result = ResearchRunResult(
            query="ai tools",
            category="AI",
            provider_name="test",
            model_name="test",
            candidates=[_candidate(t) for t in titles],
            evidence=ResearchEvidenceBundle(query="ai tools"),
        )
        with mock.patch("services.research_agent.run_topic_research", return_value=result):
            out = routes_research.run(routes_research.RunRequest(seed="ai tools", count=len(titles), language="English"))
        return out["run_id"]

    def test_run_keeps_results_and_never_invents_market_data(self) -> None:
        run_id = self._fake_run("Idea one about AI notes")
        runs = routes_research.runs()
        self.assertEqual(runs[0]["run_id"], run_id)
        cand = runs[0]["candidates"][0]
        self.assertIsNone(cand["market"])  # no YouTube data fetched -> none shown
        self.assertEqual(cand["status"], "new")
        self.assertEqual(cand["references"][0]["source"], "Wikipedia")

    def test_save_dismiss_and_approve(self) -> None:
        run_id = self._fake_run("Save me for later please", "Approve me right now please", "Dismiss me")
        r = routes_research.candidate_action(routes_research.CandidateAction(run_id=run_id, index=2, action="dismiss"))
        self.assertEqual(r["run"]["candidates"][2]["status"], "dismissed")
        self.assertEqual(routes_core.list_projects(), [])  # dismissing saves nothing

        saved = routes_research.candidate_action(routes_research.CandidateAction(run_id=run_id, index=0, action="save"))
        idea = db.get_video_idea(self.cfg.db_path, saved["idea_id"])
        self.assertEqual(idea["current_stage"], "Research")
        self.assertEqual(idea["content_language"], "English")
        self.assertEqual([s["id"] for s in routes_research.saved()], [saved["idea_id"]])

        approved = routes_research.candidate_action(routes_research.CandidateAction(run_id=run_id, index=1, action="approve"))
        self.assertTrue(approved["production_queued"])
        ok, _ = db.has_stage_approval(self.cfg.db_path, approved["idea_id"], ("Topic Approval",))
        self.assertTrue(ok)
        # Saving twice doesn't create a second video.
        again = routes_research.candidate_action(routes_research.CandidateAction(run_id=run_id, index=0, action="save"))
        self.assertEqual(again["idea_id"], saved["idea_id"])
        self.assertEqual(len(routes_core.list_projects()), 2)

    def test_reject_saved_idea_archives_it(self) -> None:
        run_id = self._fake_run("An idea to archive later")
        saved = routes_research.candidate_action(routes_research.CandidateAction(run_id=run_id, index=0, action="save"))
        routes_research.archive_saved(saved["idea_id"])
        self.assertTrue(db.get_video_idea(self.cfg.db_path, saved["idea_id"])["is_archived"])
        self.assertEqual(routes_research.saved(), [])

    def test_validation(self) -> None:
        with self.assertRaises(HTTPException):
            routes_research.run(routes_research.RunRequest(seed="ai", category="Cooking"))
        with self.assertRaises(HTTPException) as ctx:
            routes_research.candidate_action(routes_research.CandidateAction(run_id="nope", index=0, action="save"))
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
