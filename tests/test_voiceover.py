"""Independent tests for configurable TTS providers, Edge TTS voice selection, pronunciation, MP3 & SRT."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from config.settings import load_config
from core import database as db
from core.exceptions import TTSProviderError, ValidationError
from core.validators import validate_pronunciation_map, validate_tts_rate
from services.project_service import move_project_stage, submit_approval_decision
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
from services.voiceover_service import generate_project_voiceover, import_and_transcribe_voiceover


from tests.render_fakes import write_test_voice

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
        srt_text, dur = build_fallback_srt(spoken)
        output_srt_path.write_text(srt_text, encoding="utf-8")
        dur = write_test_voice(output_mp3_path, srt_text)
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

    def test_advance_to_visuals_enforces_approvals_files_and_prevents_duplicates(self) -> None:
        # Script Approval is optional (off by default); this test covers it switched on.
        db.set_preference(self.db_path, "hybrid_require_script_approval", "true")
        idea_id = db.create_video_idea(self.db_path, title="Approval Gated Voiceover")
        db.upsert_script(
            self.db_path,
            idea_id=idea_id,
            title="Approval Gated Voiceover",
            content="Hook line aur clean narration.",
            word_count=5,
        )

        # Without Topic/Script approval, advancing to Visuals must fail cleanly.
        ok_no_gate, msg_no_gate = move_project_stage(self.db_path, idea_id, "Visuals", ffmpeg_enabled=False)
        self.assertFalse(ok_no_gate)
        self.assertIn("topic approval", msg_no_gate.lower())

        # Approve Topic Approval, then check Script Approval enforcement.
        ok_ta, _ = move_project_stage(self.db_path, idea_id, "Topic Approval", ffmpeg_enabled=False)
        self.assertTrue(ok_ta)
        ok_ta_app, _ = submit_approval_decision(
            self.db_path, idea_id, "Topic Approval", "Approved", "Good topic", ffmpeg_enabled=False
        )
        self.assertTrue(ok_ta_app)

        ok_no_sa, msg_no_sa = move_project_stage(self.db_path, idea_id, "Visuals", ffmpeg_enabled=False)
        self.assertFalse(ok_no_sa)
        self.assertIn("script approval", msg_no_sa.lower())

        # Approve Script Approval -> lands in Voiceover. Without MP3/SRT, Visuals must still block.
        ok_sa, _ = move_project_stage(self.db_path, idea_id, "Script Approval", ffmpeg_enabled=False)
        self.assertTrue(ok_sa)
        ok_sa_app, _ = submit_approval_decision(
            self.db_path, idea_id, "Script Approval", "Approved", "Good script", ffmpeg_enabled=False
        )
        self.assertTrue(ok_sa_app)

        ok_no_files, msg_no_files = move_project_stage(self.db_path, idea_id, "Visuals", ffmpeg_enabled=False)
        self.assertFalse(ok_no_files)
        self.assertIn("mp3", msg_no_files.lower())

        # Generate MP3 + SRT, then advance to Visuals.
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None
        ok_vo, _, _ = generate_project_voiceover(
            config=self.config,
            idea=idea,
            voice_name="en-IN-NeerjaNeural",
            provider_instance=_StubTTSProvider(),
        )
        self.assertTrue(ok_vo)

        ok_vis, _ = move_project_stage(self.db_path, idea_id, "Visuals", ffmpeg_enabled=False)
        self.assertTrue(ok_vis)
        persisted = db.get_video_idea(self.db_path, idea_id)
        assert persisted is not None
        self.assertEqual(persisted["current_stage"], "Visuals")
        self.assertEqual(persisted["stage_status"], "In Progress")

        # Repeated transition call must not create duplicate Stage Transition logs.
        logs_before = [
            row for row in db.list_recent_activity(self.db_path, limit=30)
            if row["idea_id"] == idea_id and row["action"] == "Stage Transition"
        ]
        ok_repeat, msg_repeat = move_project_stage(self.db_path, idea_id, "Visuals", ffmpeg_enabled=False)
        self.assertTrue(ok_repeat)
        self.assertIn("already at stage", msg_repeat.lower())
        logs_after = [
            row for row in db.list_recent_activity(self.db_path, limit=30)
            if row["idea_id"] == idea_id and row["action"] == "Stage Transition"
        ]
        self.assertEqual(len(logs_before), len(logs_after))

    @patch("services.transcription_service.requests.post")
    def test_imported_mp3_is_transcribed_to_srt_and_attached(self, mock_post: MagicMock) -> None:
        source_mp3 = self.tmp / "external.mp3"
        source_mp3.write_bytes(b"ID3external-narration")
        response = MagicMock(status_code=200)
        response.json.return_value = {
            "text": "Namaste, this is an imported narration.",
            "duration": 4.0,
            "segments": [
                {"start": 0.0, "end": 1.5, "text": "Namaste,"},
                {"start": 1.5, "end": 4.0, "text": "this is an imported narration."},
            ],
        }
        mock_post.return_value = response
        idea_id = db.create_video_idea(self.db_path, title="Imported MP3 Demo")
        idea = db.get_video_idea(self.db_path, idea_id)
        assert idea is not None

        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}):
            ok, message, result = import_and_transcribe_voiceover(
                self.config, idea, source_mp3, language="hi"
            )

        self.assertTrue(ok, message)
        assert result is not None
        self.assertEqual(result.duration_seconds, 4.0)
        updated = db.get_video_idea(self.db_path, idea_id)
        assert updated is not None
        self.assertTrue(Path(updated["voiceover_audio_path"]).exists())
        srt_path = Path(updated["voiceover_subtitle_path"])
        self.assertTrue(srt_path.exists())
        self.assertIn("00:00:01,500 --> 00:00:04,000", srt_path.read_text(encoding="utf-8"))
        self.assertEqual(updated["voiceover_status"], "Imported MP3 + Transcribed SRT")


if __name__ == "__main__":
    unittest.main()
