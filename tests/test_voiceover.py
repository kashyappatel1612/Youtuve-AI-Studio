"""Independent tests for configurable TTS providers, Edge TTS voice selection, pronunciation, MP3 & SRT."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from config.settings import load_config
from core import database as db
from core.exceptions import TTSProviderError, ValidationError
from core.validators import validate_pronunciation_map, validate_tts_rate
from services.tts_providers import (
    EdgeTTSProvider,
    ElevenLabsTTSProvider,
    TTSProvider,
    TTSResult,
    VoiceProfile,
    apply_pronunciation_map,
    build_fallback_srt,
    extract_spoken_narration,
    get_tts_provider,
)
from services.voiceover_service import generate_project_voiceover


class _StubTTSProvider(TTSProvider):
    provider_name = "edge_tts"

    def is_configured(self) -> tuple[bool, str]:
        return True, "stub ready"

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
        output_mp3_path.write_bytes(b"ID3stubmp3data")
        srt_text, dur = build_fallback_srt(spoken)
        output_srt_path.write_text(srt_text, encoding="utf-8")
        return TTSResult(
            provider_name=self.provider_name,
            voice_name=voice_name,
            language="hi-IN" if voice_name.startswith("hi-") else "en-IN",
            speech_rate=speech_rate,
            pitch=pitch,
            mp3_path=output_mp3_path,
            srt_path=output_srt_path,
            duration_seconds=dur,
            spoken_text=spoken,
        )


class TestVoiceoverAndTTS(unittest.TestCase):
    """Verify configurable TTS provider, Hindi/English voices, pronunciation, MP3 & SRT."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "vo_test.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "audio_dir": self.tmp / "content" / "audio",
                "subtitles_dir": self.tmp / "content" / "subtitles",
                "assets_dir": self.tmp / "content" / "assets",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
            }
        )

    def tearDown(self) -> None:
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_provider_factory_and_hindi_english_voices(self) -> None:
        self.assertIsInstance(get_tts_provider(self.config), EdgeTTSProvider)
        self.assertIsInstance(get_tts_provider(self.config, "elevenlabs"), ElevenLabsTTSProvider)

        provider = EdgeTTSProvider()
        hindi = provider.get_supported_voices("hi-IN")
        english = provider.get_supported_voices("en-")
        self.assertGreaterEqual(len(hindi), 2)
        self.assertGreaterEqual(len(english), 2)

        with self.assertRaises(TTSProviderError):
            get_tts_provider(self.config, "unknown_tts")

    def test_pronunciation_rate_and_narration_extraction(self) -> None:
        self.assertEqual(validate_tts_rate("+15%"), "+15%")
        with self.assertRaises(ValidationError):
            validate_tts_rate("+90%")

        pmap = validate_pronunciation_map("SQLite = Sequel Lite\nAPI = A P I")
        self.assertEqual(pmap["SQLite"], "Sequel Lite")
        spoken = apply_pronunciation_map("SQLite and API demo", pmap)
        self.assertEqual(spoken, "Sequel Lite and A P I demo")

        raw_script = (
            "# Title\n"
            "## 1. ENGAGING OPENING / HOOK\n"
            "Aaj hum SQLite aur AI dekhenge.\n"
            "### Scene 1 (0:00 - 0:15)\n"
            "**Narration (Hinglish):** Yeh super lightweight hai.\n"
            "**Suggested Visuals:** Screen recording\n"
            "**Editing Instructions:** Fast cut\n"
        )
        extracted = extract_spoken_narration(raw_script)
        self.assertIn("Aaj hum SQLite", extracted)
        self.assertIn("Yeh super lightweight hai.", extracted)
        self.assertNotIn("Screen recording", extracted)

    def test_generate_project_voiceover_saves_mp3_srt_and_sqlite(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Hinglish TTS Demo")
        db.upsert_script(
            self.db_path,
            idea_id=idea_id,
            title="Hinglish TTS Demo",
            content="Aaj hum SQLite aur Edge TTS test kar rahe hain.",
            word_count=9,
        )
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None

        ok, _, result = generate_project_voiceover(
            config=self.config,
            idea=idea,
            voice_name="hi-IN-MadhurNeural",
            speech_rate="+10%",
            pronunciation_raw="SQLite = Sequel Lite",
            direction_notes="Clear pacing",
            provider_instance=_StubTTSProvider(),
        )
        self.assertTrue(ok)
        assert result is not None
        self.assertTrue(result.mp3_path.exists())
        self.assertTrue(result.srt_path.exists())
        self.assertIn("Sequel Lite", result.spoken_text)

        updated = db.get_video_idea(self.db_path, idea_id)
        assert updated is not None
        self.assertEqual(updated["voiceover_voice"], "hi-IN-MadhurNeural")
        self.assertEqual(updated["voiceover_rate"], "+10%")
        self.assertTrue(updated["voiceover_audio_path"].endswith(".mp3"))
        self.assertTrue(updated["voiceover_subtitle_path"].endswith(".srt"))


if __name__ == "__main__":
    unittest.main()
