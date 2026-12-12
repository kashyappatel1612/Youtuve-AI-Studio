"""Independent tests for the AI Research Agent and Hinglish Script Agent."""

from __future__ import annotations

import dataclasses

import json
import tempfile
import unittest
from pathlib import Path

from config.settings import load_config
from core import database as db
from services.ai_providers import AIProvider
from services.project_service import move_project_stage, submit_approval_decision
from services.research_agent import run_topic_research, save_researched_topic
from services.script_agent import generate_hinglish_script, save_generated_script
from services.web_research_service import ResearchEvidenceBundle, SourceReference


class _StubResearchProvider(AIProvider):
    provider_name = "ollama"
    model_name = "stub-model"

    def is_configured(self) -> tuple[bool, str]:
        return True, "stub"

    def health_check(self) -> tuple[bool, str]:
        return True, "stub"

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
                            "title": "Local AI Workflows for Small Businesses",
                            "category": "Business",
                            "target_audience": "Indian SMB founders",
                            "angle_notes": "Practical workflow automation without hype.",
                            "competing_videos_summary": "Manual competitor check required.",
                            "search_interest_summary": "Growing interest in practical AI tools.",
                            "claim_warnings": [
                                "Avoid claiming AI replaces entire teams overnight without evidence."
                            ],
                            "relevance_score": 9.0,
                            "audience_interest_score": 8.0,
                            "originality_score": 8.0,
                            "scoring_rationale": "Strong practical utility.",
                            "reference_indices": [1],
                        }
                    ]
                }
            )
        return json.dumps(
            {
                "title": "Local AI Workflows Hinglish",
                "duration_target": "45 seconds (30-60s)" if "Shorts" in user_prompt else "6-8 minutes (5-10m)",
                "opening_hook": "Kya aapka small business abhi bhi manual kaam mein time waste kar raha hai?",
                "scenes": [
                    {
                        "scene_number": 1,
                        "time_range": "0:00 - 0:15",
                        "narration": "Aaj hum dekhenge ki kaise simple digital tools time bachate hain.",
                        "visuals": "Clean screen recording of workflow checklist",
                        "editing_instructions": "Fast cut on beat, bold Hinglish captions",
                    }
                ],
                "conclusion": "Start small, verify claims, aur ek workflow automate karo.",
                "cta": "Comment mein apna workflow share karo aur channel ko subscribe karo.",
            }
        )


class TestResearchAndScriptAgents(unittest.TestCase):
    """Verify Research Agent, Script Agent, SQLite storage, and approval flow."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "agents_test.db"
        db.init_db(self.db_path)
        # Point the config at the temporary database, never the real one.
        self.config = dataclasses.replace(load_config(), db_path=self.db_path)
        self.provider = _StubResearchProvider()

    def tearDown(self) -> None:
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_research_and_hinglish_script_end_to_end_persistence_and_approval(self) -> None:
        evidence = ResearchEvidenceBundle(
            query="Local AI Business",
            references=[
                SourceReference(
                    source_name="Wikipedia",
                    title="Workflow automation",
                    url="https://en.wikipedia.org/wiki/Workflow",
                    snippet="Workflow consists of an orchestrated pattern of business activity.",
                    reliability_note="Encyclopedic background source",
                )
            ],
        )
        research_res = run_topic_research(
            config=self.config,
            seed_topic="Local AI Business",
            category="Business",
            num_ideas=1,
            provider_instance=self.provider,
            evidence_override=evidence,
        )
        self.assertEqual(len(research_res.candidates), 1)
        cand = research_res.candidates[0]
        # 0.4*9 + 0.35*8 + 0.25*8 = 3.6 + 2.8 + 2.0 = 8.4
        self.assertEqual(cand.composite_score, 8.4)
        self.assertEqual(len(cand.references), 1)

        ok, _, idea_id = save_researched_topic(self.db_path, cand)
        self.assertTrue(ok)
        assert idea_id is not None

        saved_idea = db.get_video_idea(self.db_path, idea_id)
        assert saved_idea is not None
        self.assertEqual(len(saved_idea["research_references"]), 1)
        self.assertIn("Avoid claiming", saved_idea["claim_warnings"])

        # Approve topic
        ok, _ = move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        self.assertTrue(ok)
        ok, _ = submit_approval_decision(
            self.db_path, idea_id, "Topic Approval", "Approved", "Verified topic", ffmpeg_enabled=False
        )
        self.assertTrue(ok)

        # Generate Shorts & Long-form Hinglish scripts
        shorts_res = generate_hinglish_script(
            config=self.config,
            idea=saved_idea,
            format_type="Shorts (30-60s)",
            provider_instance=self.provider,
        )
        self.assertEqual(shorts_res.format_type, "Shorts (30-60s)")
        self.assertIn("ENGAGING OPENING", shorts_res.rendered_content)

        long_res = generate_hinglish_script(
            config=self.config,
            idea=saved_idea,
            format_type="Long-form (5-10m)",
            provider_instance=self.provider,
        )
        ok_save, _ = save_generated_script(self.db_path, idea_id, long_res)
        self.assertTrue(ok_save)

        refreshed = db.get_video_idea(self.db_path, idea_id)
        assert refreshed is not None
        self.assertEqual(refreshed["script_format"], "Long-form (5-10m)")
        self.assertEqual(len(refreshed["script_scenes"]), 1)
        self.assertIn("subscribe", refreshed["script_cta"].lower())


if __name__ == "__main__":
    unittest.main()
