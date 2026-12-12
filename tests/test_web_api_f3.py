"""Script Studio and Voice Studio routes, on a temporary database (never the real one). No AI or TTS calls."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from api import routes_core, routes_studio
from core import database as db
from services.script_agent import GeneratedScriptResult
from tests.test_web_api import _cfg

SCRIPT = """# Five AI tools
Format: Shorts (30-60s) | Target Duration: 45 seconds | Language: English

## 1. ENGAGING OPENING / HOOK
Stop wasting hours on notes.

### Scene 1 (0:00 - 0:10)
**Narration (English):** These five tools write your notes for you.
**Suggested Visuals:** A laptop on a desk.
**Editing Instructions:** Quick zoom.
"""


def _generated(text: str = SCRIPT) -> GeneratedScriptResult:
    return GeneratedScriptResult(
        title="Five AI tools",
        format_type="Shorts (30-60s)",
        language_style="English",
        duration_target="45 seconds (30-60s)",
        opening_hook="Stop wasting hours on notes.",
        scenes=[{"scene_number": 1, "narration": "These five tools write your notes for you.", "visuals": "Laptop"}],
        conclusion="",
        cta="Follow for more.",
        rendered_content=text,
        word_count=len(text.split()),
        provider_name="test",
        model_name="test-model",
    )


class F3Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = _cfg(Path(self._tmp.name))
        self.cfg.tts_default_voice = "en-IN-NeerjaNeural"
        self.cfg.tts_default_rate = "+0%"
        self.cfg.tts_provider = "edge_tts"
        self.cfg.drafts_dir = self.cfg.content_dir / "drafts"
        self.cfg.audio_dir = self.cfg.content_dir / "audio"
        self.cfg.subtitles_dir = self.cfg.content_dir / "subtitles"
        self.patches = [mock.patch.object(m, "get_config", return_value=self.cfg) for m in (routes_core, routes_studio)]
        for p in self.patches:
            p.start()
        self.idea = routes_core.create_project(routes_core.NewProject(title="Five AI tools for notes", submit_for_approval=False))[
            "project"
        ]["id"]

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        url = db.get_database_url(self.cfg.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self._tmp.cleanup()

    def _body(self, content: str = SCRIPT) -> routes_studio.SaveScript:
        return routes_studio.SaveScript(content=content, title="Five AI tools", format="Shorts (30-60s)", language="English")


class TestScriptStudio(F3Base):
    def test_empty_video(self) -> None:
        data = routes_studio.get_script(self.idea)
        self.assertFalse(data["script"]["exists"])
        self.assertEqual(data["versions"], [])
        self.assertIsNone(data["voiceover_outdated"])

    def test_save_counts_only_spoken_words(self) -> None:
        data = routes_studio.save(self.idea, self._body())
        s = data["script"]
        self.assertTrue(s["exists"])
        # Hook + narration only; headings, picture and editing notes aren't spoken.
        self.assertEqual(s["spoken_words"], len("Stop wasting hours on notes. These five tools write your notes for you.".split()))
        self.assertEqual(s["language"], "English")
        self.assertEqual(len(data["versions"]), 1)

    def test_generate_keeps_old_version_and_restore_adds_one(self) -> None:
        routes_studio.save(self.idea, self._body("My own first draft of the narration."))
        with mock.patch("services.script_agent.generate_script", return_value=_generated()) as gen:
            data = routes_studio.generate(self.idea, routes_studio.GenerateScript(format="Shorts (30-60s)", language="English"))
        self.assertEqual(gen.call_args.kwargs["language"], "English")
        versions = data["versions"]
        self.assertEqual([v["version"] for v in versions], [2, 1])
        self.assertTrue(versions[0]["active"])
        self.assertEqual(data["script"]["scenes"][0]["narration"], "These five tools write your notes for you.")

        old = versions[1]
        data = routes_studio.restore(self.idea, routes_studio.Restore(version_id=old["id"]))
        self.assertEqual(data["script"]["version"], 3)
        self.assertEqual(data["script"]["content"], "My own first draft of the narration.")
        self.assertEqual(len(data["versions"]), 3)  # nothing was overwritten

    def test_ai_failure_is_reported_and_nothing_saved(self) -> None:
        from core.exceptions import AIProviderError

        with mock.patch("services.script_agent.generate_script", side_effect=AIProviderError("Gemini is busy")):
            with self.assertRaises(HTTPException) as ctx:
                routes_studio.generate(self.idea, routes_studio.GenerateScript(format="Shorts (30-60s)", language="English"))
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertIn("Gemini is busy", ctx.exception.detail)
        self.assertFalse(routes_studio.get_script(self.idea)["script"]["exists"])

    def test_validation_and_busy_guard(self) -> None:
        with self.assertRaises(HTTPException):
            routes_studio.save(self.idea, routes_studio.SaveScript(content="x", format="Reels", language="English"))
        with self.assertRaises(HTTPException):
            routes_studio.save(self.idea, routes_studio.SaveScript(content="x", format="Shorts (30-60s)", language="French"))
        with self.assertRaises(HTTPException) as ctx:
            routes_studio.restore(self.idea, routes_studio.Restore(version_id=999))
        self.assertEqual(ctx.exception.status_code, 404)
        with mock.patch.object(routes_studio, "_busy", return_value="Automatic production is working on this video."):
            with self.assertRaises(HTTPException) as ctx:
                routes_studio.save(self.idea, self._body())
        self.assertEqual(ctx.exception.status_code, 409)
        with self.assertRaises(HTTPException) as ctx:
            routes_studio.get_script(12345)
        self.assertEqual(ctx.exception.status_code, 404)


class TestVoiceStudio(F3Base):
    def _fake_voiceover(self, words: str) -> None:
        """Record a voiceover row whose subtitles say `words` (as if made by Edge TTS)."""
        audio = self.cfg.content_dir / "a.mp3"
        audio.write_bytes(b"ID3")
        srt = self.cfg.content_dir / "a.srt"
        srt.write_text(f"1\n00:00:00,000 --> 00:00:05,000\n{words}\n", encoding="utf-8")
        db.upsert_voiceover(
            db_path=self.cfg.db_path,
            idea_id=self.idea,
            direction_notes="",
            voice_name="en-IN-NeerjaNeural",
            provider="edge_tts",
            language="en-IN",
            speech_rate="+0%",
            pitch="+0Hz",
            pronunciation_map_json="{}",
            audio_path=str(audio),
            subtitle_path=str(srt),
            duration_seconds=5.0,
            status="Generated (MP3 + SRT)",
        )

    def test_options_and_suggested_voice(self) -> None:
        opts = routes_studio.voice_options()
        self.assertIn("en-IN-NeerjaNeural", [v["id"] for v in opts["voices"]])
        self.assertIn("+0%", opts["rates"])
        state = routes_studio.get_voice(self.idea)
        self.assertIsNone(state["audio"])
        self.assertFalse(state["has_script"])

    def test_generate_needs_script_and_valid_voice(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            routes_studio.generate_voice(self.idea, routes_studio.GenerateVoice(voice="en-IN-NeerjaNeural"))
        self.assertEqual(ctx.exception.status_code, 409)
        routes_studio.save(self.idea, self._body())
        with self.assertRaises(HTTPException) as ctx:
            routes_studio.generate_voice(self.idea, routes_studio.GenerateVoice(voice="someone-else"))
        self.assertEqual(ctx.exception.status_code, 422)

    def test_tts_failure_is_reported(self) -> None:
        routes_studio.save(self.idea, self._body())
        with mock.patch("services.voiceover_service.generate_project_voiceover", return_value=(False, "Edge TTS is offline", None)):
            with self.assertRaises(HTTPException) as ctx:
                routes_studio.generate_voice(self.idea, routes_studio.GenerateVoice(voice="en-IN-NeerjaNeural"))
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertIn("Edge TTS is offline", ctx.exception.detail)

    def test_voiceover_from_older_script_is_flagged(self) -> None:
        routes_studio.save(self.idea, self._body())
        self._fake_voiceover("Stop wasting hours on notes. These five tools write your notes for you.")
        state = routes_studio.get_voice(self.idea)
        self.assertIsNotNone(state["audio"])
        self.assertEqual(state["subtitles"]["cues"][0]["start"], 0.0)
        self.assertIsNone(state["outdated"])
        # Now the script changes a lot; the old voiceover no longer matches.
        routes_studio.save(self.idea, self._body(SCRIPT + "\n" + "**Narration (English):** " + "more words here " * 10))
        flagged = routes_studio.get_script(self.idea)["voiceover_outdated"]
        self.assertEqual(flagged["voiceover_words"], 13)
        self.assertGreater(flagged["script_words"], 13)


if __name__ == "__main__":
    unittest.main()
