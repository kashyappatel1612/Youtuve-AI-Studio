"""Phase 2: duplicate topics, real YouTube demand/competition scoring, Hindi/English/Hinglish scripts."""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from config.settings import load_config
from core import database as db
from core.languages import normalize_content_language, recommended_voice
from core.logger import reset_logging
from services.ai_providers import AIProvider
from services.research_agent import run_topic_research, save_researched_topic
from services.script_agent import format_script_as_text, generate_script
from services.topic_discovery_agent import discover_and_queue_topics
from services.topic_similarity_service import find_similar_topics, topic_similarity
from services.tts_providers import extract_spoken_narration, voice_script_mismatch_warning
from services.web_research_service import ResearchEvidenceBundle
from services.youtube_data_service import audio_language_for_idea
from services.youtube_market_service import _CACHE, fetch_market_signals, score_market


class _TopicsAI(AIProvider):
    provider_name = "stub"
    model_name = "stub"

    def __init__(self, titles: list[str]) -> None:
        self.titles = titles
        self.prompts: list[str] = []

    def is_configured(self) -> tuple[bool, str]:
        return True, "ok"

    def health_check(self) -> tuple[bool, str]:
        return True, "ok"

    def generate(self, system_prompt: str, user_prompt: str, json_mode: bool = False, temperature: float = 0.5) -> str:
        self.prompts.append(user_prompt)
        return json.dumps(
            {
                "topics": [
                    {
                        "title": t,
                        "category": "AI",
                        "target_audience": "Students",
                        "angle_notes": "angle",
                        "relevance_score": 8.0,
                        "audience_interest_score": 8.0,
                        "originality_score": 9.0,
                        "scoring_rationale": "ok",
                    }
                    for t in self.titles
                ]
            }
        )


class _ScriptAI(AIProvider):
    provider_name = "stub"
    model_name = "stub"

    def __init__(self, narration_words: list[int]) -> None:
        self.narration_words = list(narration_words)
        self.prompts: list[str] = []

    def is_configured(self) -> tuple[bool, str]:
        return True, "ok"

    def health_check(self) -> tuple[bool, str]:
        return True, "ok"

    def generate(self, system_prompt: str, user_prompt: str, json_mode: bool = False, temperature: float = 0.5) -> str:
        self.prompts.append(user_prompt)
        words = self.narration_words.pop(0) if self.narration_words else 50
        return json.dumps(
            {
                "title": "Test",
                "opening_hook": "हुक",
                "scenes": [{"scene_number": 1, "narration": " ".join(["शब्द"] * words), "visuals": "v"}],
                "conclusion": "",
                "cta": "",
            },
            ensure_ascii=False,
        )


def _video(views: int, days_old: int, subs: int) -> dict:
    return {
        "views": views,
        "published_at": (datetime(2026, 12, 1, tzinfo=timezone.utc) - timedelta(days=days_old)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "subscribers": subs,
    }


class TestPhase2(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "phase2.db"
        db.init_db(self.db_path)
        self.config = dataclasses.replace(load_config(), db_path=self.db_path, credentials_dir=self.tmp / "creds")
        _CACHE.clear()

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    # --- Duplicate topics --------------------------------------------------------------------------

    def test_similar_titles_are_detected_and_unrelated_ones_are_not(self) -> None:
        self.assertGreaterEqual(topic_similarity("5 AI tools for students", "5 Free AI Tools Every Student Needs"), 0.6)
        self.assertGreaterEqual(topic_similarity("ChatGPT vs Gemini", "Gemini vs ChatGPT: which is better?"), 0.6)
        self.assertLess(topic_similarity("AI in healthcare", "AI tools for students"), 0.45)

    def test_find_similar_includes_archived_and_skips_itself(self) -> None:
        own = db.create_video_idea(self.db_path, title="Best AI tools for students")
        old = db.create_video_idea(self.db_path, title="AI Tools Every Student Should Use")
        db.update_video_idea_fields(self.db_path, old, is_archived=1)
        matches = find_similar_topics(self.db_path, "Best AI tools for students", exclude_id=own)
        self.assertEqual([m["idea_id"] for m in matches], [old])
        self.assertTrue(matches[0]["archived"])

    def test_discovery_skips_near_duplicates_of_existing_videos(self) -> None:
        db.create_video_idea(self.db_path, title="5 AI tools for students")
        ai = _TopicsAI(["5 Free AI Tools Every Student Needs", "Quantum computing basics explained"])
        ev = ResearchEvidenceBundle(query="ai")
        created = discover_and_queue_topics(self.config, seed_queries=["AI"], max_topics=3, provider_instance=ai, evidence_override=ev)
        titles = [db.get_video_idea(self.db_path, i)["title"] for i in created]  # type: ignore[index]
        self.assertEqual(titles, ["Quantum computing basics explained"])

    def test_saving_a_repeat_topic_can_be_refused(self) -> None:
        db.create_video_idea(self.db_path, title="5 AI tools for students")
        res = run_topic_research(
            self.config, "AI", num_ideas=1, provider_instance=_TopicsAI(["Top AI Tools for Students"]),
            evidence_override=ResearchEvidenceBundle(query="ai"),
        )
        cand = res.candidates[0]
        self.assertLessEqual(cand.originality_score, 3.0)  # repeat topics are not original
        self.assertIn("Repeat topic", cand.scoring_rationale)
        ok, msg, _ = save_researched_topic(self.db_path, cand, allow_duplicate=False)
        self.assertFalse(ok)
        self.assertIn("same topic", msg)

    # --- Real YouTube data -------------------------------------------------------------------------

    def test_market_scores_reward_demand_and_penalise_big_channels(self) -> None:
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        open_market = score_market([_video(100_000, 100, 50_000) for _ in range(10)], 20_000, now=now)
        crowded = score_market([_video(3_000_000, 100, 5_000_000) for _ in range(10)], 900_000, now=now)
        dead = score_market([_video(200, 400, 1_000) for _ in range(10)], 500, now=now)
        self.assertEqual(open_market["demand_score"], 6.0)  # 1,000 views/day -> log scale 6
        self.assertGreater(open_market["opportunity_score"], crowded["opportunity_score"])
        self.assertGreater(crowded["competition_score"], 9)
        self.assertLess(dead["demand_score"], 1)

    def _fake_youtube(self, url: str, params: dict, headers: dict, timeout: int) -> MagicMock:
        resp = MagicMock(status_code=200, text="")
        if url.endswith("/search"):
            resp.json.return_value = {"pageInfo": {"totalResults": 50_000}, "items": [{"id": {"videoId": f"v{i}"}} for i in range(3)]}
        elif url.endswith("/videos"):
            resp.json.return_value = {
                "items": [
                    {"id": f"v{i}", "snippet": {"title": f"Video {i}", "channelTitle": "Ch", "channelId": "c1",
                                                "publishedAt": "2026-11-01T00:00:00Z"},
                     "statistics": {"viewCount": str(10_000 * (i + 1))}}
                    for i in range(3)
                ]
            }
        else:
            resp.json.return_value = {"items": [{"id": "c1", "statistics": {"subscriberCount": "20000"}}]}
        return resp

    def test_fetch_market_signals_with_api_key(self) -> None:
        with patch.dict(os.environ, {"YOUTUBE_API_KEY": "k"}), patch(
            "services.youtube_market_service.requests.get", side_effect=self._fake_youtube
        ) as get:
            sig = fetch_market_signals(self.config, "ai tools", is_short=True)
            fetch_market_signals(self.config, "AI  Tools", is_short=True)  # cached: no new calls
        self.assertTrue(sig["available"])
        self.assertEqual(sig["sample_size"], 3)
        self.assertEqual(get.call_count, 3)
        self.assertEqual(get.call_args_list[0].kwargs["params"]["videoDuration"], "short")
        self.assertEqual(sig["top_videos"][0]["views"], 30_000)

    def test_no_access_or_quota_is_reported_honestly(self) -> None:
        with patch.dict(os.environ, {"YOUTUBE_API_KEY": ""}), patch(
            "services.youtube_auth.get_auth_status", return_value={"authenticated": False, "scopes": []}
        ):
            sig = fetch_market_signals(self.config, "ai")
        self.assertFalse(sig["available"])
        self.assertIn("connect your channel", sig["reason"])
        quota = MagicMock(status_code=403, text='{"error": {"errors": [{"reason": "quotaExceeded"}]}}')
        with patch.dict(os.environ, {"YOUTUBE_API_KEY": "k"}), patch(
            "services.youtube_market_service.requests.get", return_value=quota
        ):
            sig = fetch_market_signals(self.config, "other query")
        self.assertFalse(sig["available"])
        self.assertIn("quota", sig["reason"])

    def test_research_uses_measured_data_in_the_score(self) -> None:
        signals = {"available": True, "sample_size": 10, "demand_score": 8.0, "competition_score": 2.0,
                   "opportunity_score": 8.0, "median_views_per_day": 10_000, "median_views": 1_000_000,
                   "big_channel_share": 0.1, "top_videos": []}
        with patch("services.research_agent.fetch_market_signals", return_value=signals):
            res = run_topic_research(
                self.config, "AI", num_ideas=1, provider_instance=_TopicsAI(["Fresh topic"]),
                evidence_override=ResearchEvidenceBundle(query="ai"), use_youtube_data=True,
                target_format="Shorts (30-60s)",
            )
        cand = res.candidates[0]
        # 0.30*8 + 0.15*8 + 0.15*9 + 0.25*8 + 0.15*(10-2) = 2.4 + 1.2 + 1.35 + 2.0 + 1.2
        self.assertEqual(cand.composite_score, 8.15)
        self.assertEqual(cand.score_basis, "YouTube data + AI")
        self.assertEqual(cand.target_format, "Shorts (30-60s)")
        self.assertIn("Measured on YouTube", cand.search_interest_summary)
        ok, _, idea_id = save_researched_topic(self.db_path, cand)
        self.assertTrue(ok)
        idea = db.get_video_idea(self.db_path, idea_id)  # type: ignore[arg-type]
        self.assertEqual(idea["market_signals"]["demand_score"], 8.0)
        self.assertEqual(idea["target_format"], "Shorts (30-60s)")

    # --- Languages ---------------------------------------------------------------------------------

    def test_language_helpers(self) -> None:
        self.assertEqual(normalize_content_language("Hinglish (Hindi + English)"), "Hinglish")
        self.assertEqual(normalize_content_language("Hindi (Devanagari)"), "Hindi")
        self.assertEqual(normalize_content_language("English"), "English")
        self.assertEqual(recommended_voice("Hindi", "en-IN-NeerjaNeural"), "hi-IN-SwaraNeural")
        self.assertEqual(recommended_voice("Hinglish", "en-IN-PrabhatNeural"), "en-IN-PrabhatNeural")
        self.assertEqual(audio_language_for_idea({"content_language": "English"}), "en")
        self.assertEqual(audio_language_for_idea({"content_language": "Hindi"}), "hi")
        self.assertIn("English voice", voice_script_mismatch_warning("en-IN-NeerjaNeural", "यह हिंदी में लिखा है"))

    def test_new_videos_use_the_default_language_from_settings(self) -> None:
        db.set_preference(self.db_path, "default_content_language", "English")
        idea = db.get_video_idea(self.db_path, db.create_video_idea(self.db_path, title="X"))
        self.assertEqual(idea["content_language"], "English")  # type: ignore[index]

    def test_hindi_script_prompt_and_narration_label(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="AI kya hai", content_language="Hindi")
        idea = db.get_video_idea(self.db_path, idea_id)
        ai = _ScriptAI([40])
        res = generate_script(self.config, idea, format_type="Shorts (30-60s)", provider_instance=ai)  # type: ignore[arg-type]
        self.assertIn("Devanagari", ai.prompts[0])
        self.assertEqual(res.language_style, "Hindi (Devanagari)")
        self.assertIn("**Narration (Hindi):**", res.rendered_content)
        spoken = extract_spoken_narration(res.rendered_content)
        self.assertTrue(spoken.startswith("हुक"))
        self.assertNotIn("Narration", spoken)

    def test_short_long_form_draft_gets_one_expansion_retry(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Long topic", content_language="English")
        idea = db.get_video_idea(self.db_path, idea_id)
        ai = _ScriptAI([200, 900])
        res = generate_script(self.config, idea, format_type="Long-form (5-10m)", provider_instance=ai)  # type: ignore[arg-type]
        self.assertEqual(len(ai.prompts), 2)
        self.assertIn("800-1100 spoken words", ai.prompts[1])
        self.assertGreater(res.word_count, 600)

    def test_old_narration_label_still_parsed(self) -> None:
        text = format_script_as_text("T", "Shorts (30-60s)", "45s", "Hook", [{"narration": "Line one"}], "", "")
        self.assertIn("Line one", extract_spoken_narration(text))
        self.assertEqual(extract_spoken_narration("**Narration (Hinglish):** Purana format"), "Purana format")


if __name__ == "__main__":
    unittest.main()
