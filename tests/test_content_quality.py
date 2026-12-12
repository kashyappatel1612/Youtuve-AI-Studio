"""Tests for script retention rules, voice/script checks, hashtag handling and upload language."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from services.script_agent import count_spoken_words, generate_hinglish_script
from services.seo_service import (
    build_final_description,
    generate_local_seo_package,
    normalize_hashtags,
    validate_seo_quality,
)
from services.tts_providers import voice_script_mismatch_warning
from services.youtube_data_service import audio_language_for_idea


def _script_json(words_per_scene: int) -> str:
    narration = " ".join(["shabd"] * words_per_scene)
    return json.dumps(
        {
            "title": "Test",
            "opening_hook": "Yeh galti sab karte hain.",
            "scenes": [{"scene_number": i, "narration": narration, "visuals": "x " * 50} for i in range(1, 4)],
            "conclusion": "Bas itna.",
            "cta": "Follow karo.",
        }
    )


class _SequenceProvider:
    provider_name = "fake"
    model_name = "fake-1"

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls = 0

    def generate(self, **_kwargs: object) -> str:
        self.calls += 1
        return self.responses.pop(0)


class TestScriptQuality(unittest.TestCase):
    def test_spoken_word_count_ignores_visual_notes(self) -> None:
        scenes = [{"narration": "ek do teen", "visuals": "lots of visual words here"}]
        self.assertEqual(count_spoken_words("hook here", scenes, "end", "sub karo"), 8)

    def test_long_short_is_rewritten_once(self) -> None:
        provider = _SequenceProvider([_script_json(80), _script_json(30)])
        result = generate_hinglish_script(
            config=SimpleNamespace(),
            idea={"id": 1, "title": "T"},
            format_type="Shorts (30-60s)",
            provider_instance=provider,  # type: ignore[arg-type]
        )
        self.assertEqual(provider.calls, 2)
        self.assertLess(result.word_count, 170)

    def test_good_length_short_is_not_retried(self) -> None:
        provider = _SequenceProvider([_script_json(30)])
        generate_hinglish_script(
            config=SimpleNamespace(),
            idea={"id": 1, "title": "T"},
            format_type="Shorts (30-60s)",
            provider_instance=provider,  # type: ignore[arg-type]
        )
        self.assertEqual(provider.calls, 1)


class TestVoiceChecks(unittest.TestCase):
    def test_hindi_voice_with_roman_text_warns(self) -> None:
        self.assertTrue(voice_script_mismatch_warning("hi-IN-MadhurNeural", "Aaj ka topic bahut simple hai"))

    def test_hindi_voice_with_devanagari_ok(self) -> None:
        self.assertEqual(voice_script_mismatch_warning("hi-IN-MadhurNeural", "आज का विषय बहुत आसान है"), "")

    def test_english_voice_never_warns(self) -> None:
        self.assertEqual(voice_script_mismatch_warning("en-IN-NeerjaNeural", "Aaj ka topic"), "")


class TestHashtags(unittest.TestCase):
    def test_normalize_dedupes_limits_and_drops_spam(self) -> None:
        self.assertEqual(normalize_hashtags("#AI #ai #viral #Tech #a #b #c #d"), "#AI #Tech #a #b #c")

    def test_shorts_tag_kept_within_limit(self) -> None:
        tags = normalize_hashtags("#A #B #C #D #E #F", is_short=True)
        self.assertEqual(tags.split()[-1], "#Shorts")
        self.assertEqual(len(tags.split()), 5)

    def test_plain_words_become_hashtags(self) -> None:
        self.assertEqual(normalize_hashtags("AI, Tech Tips"), "#AI #Tech #Tips")

    def test_final_description_appends_only_missing(self) -> None:
        self.assertEqual(build_final_description("Watch this #AI", "#AI #Tech"), "Watch this #AI\n\n#Tech")

    def test_over_15_hashtags_is_an_error(self) -> None:
        many = " ".join(f"#t{i}" for i in range(16))
        report = validate_seo_quality({"script_format": "Shorts (30-60s)"}, "Title", "x" * 60, "a, b", many, "")
        self.assertFalse(report.passed)

    def test_local_package_has_focused_hashtags(self) -> None:
        pkg = generate_local_seo_package({"title": "Top AI Tools", "category": "AI", "script_format": "Shorts (30-60s)"})
        tags = pkg.hashtags.split()
        self.assertLessEqual(len(tags), 5)
        self.assertIn("#Shorts", tags)
        self.assertIn("#Shorts", pkg.description)


class TestUploadLanguage(unittest.TestCase):
    def test_hinglish_is_hindi(self) -> None:
        idea = {"script_language": "Hinglish (Hindi + English)", "voiceover_language": "en-IN"}
        self.assertEqual(audio_language_for_idea(idea), "hi")

    def test_english_script(self) -> None:
        self.assertEqual(audio_language_for_idea({"script_language": "English", "voiceover_language": "en-US"}), "en-US")

    def test_imported_audio_unknown(self) -> None:
        self.assertEqual(audio_language_for_idea({"script_language": "", "voiceover_language": "auto"}), "")


if __name__ == "__main__":
    unittest.main()
