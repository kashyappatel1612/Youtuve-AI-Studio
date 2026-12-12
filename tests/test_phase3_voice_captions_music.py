"""Phase 3: voiceover checks, word timings, animated captions, licensed music with ducking, 1080p defaults."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from config.settings import load_config
from core import database as db
from core.logger import reset_logging
from services.audio_quality_service import analyze_samples, check_voiceover, load_mono_samples
from services.caption_service import build_caption_pages, draw_captions, prepare_caption_track
from services.music_library_service import (
    add_music_track,
    license_problems,
    list_music_tracks,
    mix_voice_with_music,
    music_license_check,
    pick_track_for_idea,
)
from services.tts_providers import align_words_to_text, build_srt_from_words
from services.video_production_service import RESOLUTION_PRESETS, build_timeline_plan, parse_srt_cues

RATE = 16_000


def _write_wav(path: Path, samples: np.ndarray, rate: int = RATE) -> Path:
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


def _tone(seconds: float, amp: float = 0.3, freq: float = 220.0, rate: int = RATE) -> np.ndarray:
    t = np.arange(int(seconds * rate)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def _srt(path: Path, end_sec: float) -> Path:
    s = int(end_sec)
    ms = int(round((end_sec - s) * 1000))
    path.write_text(f"1\n00:00:00,000 --> 00:00:{s:02d},{ms:03d}\nHello world\n", encoding="utf-8")
    return path


class TestVoiceoverChecks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def test_good_voiceover_passes_and_silence_fails(self) -> None:
        voice = _write_wav(self.tmp / "v.wav", _tone(4.0))
        rep = check_voiceover(voice, _srt(self.tmp / "v.srt", 3.8), spoken_word_count=10)
        self.assertTrue(rep.passed, rep.errors)
        self.assertAlmostEqual(rep.metrics["duration_sec"], 4.0, delta=0.05)

        silent = _write_wav(self.tmp / "s.wav", np.zeros(RATE * 3, dtype=np.float32))
        self.assertIn("almost silent", " ".join(check_voiceover(silent, None).errors))

    def test_subtitles_out_of_sync_fail(self) -> None:
        voice = _write_wav(self.tmp / "v.wav", _tone(4.0))
        rep = check_voiceover(voice, _srt(self.tmp / "late.srt", 7.0))
        self.assertFalse(rep.passed)
        self.assertIn("past the end", rep.errors[0])

    def test_long_pause_is_a_warning(self) -> None:
        samples = np.concatenate([_tone(1.0), np.zeros(int(RATE * 3)), _tone(1.0)])
        metrics = analyze_samples(samples)
        self.assertEqual(metrics["long_silences"], 1)
        rep = check_voiceover(_write_wav(self.tmp / "p.wav", samples), None)
        self.assertTrue(rep.passed)
        self.assertTrue(any("pause" in w for w in rep.warnings))

    def test_decode_round_trip(self) -> None:
        path = _write_wav(self.tmp / "r.wav", _tone(2.0))
        self.assertAlmostEqual(len(load_mono_samples(path)) / RATE, 2.0, delta=0.02)


class TestWordTimingsAndCaptions(unittest.TestCase):
    WORDS = [
        {"w": "Kya", "s": 0.1, "e": 0.4}, {"w": "aap", "s": 0.45, "e": 0.7}, {"w": "bhi", "s": 0.75, "e": 0.9},
        {"w": "ho", "s": 0.95, "e": 1.2}, {"w": "AI", "s": 2.0, "e": 2.3}, {"w": "art", "s": 2.35, "e": 2.6},
    ]

    def test_punctuation_restored_from_script(self) -> None:
        aligned = align_words_to_text(self.WORDS, "Kya aap bhi ho? AI art!")
        self.assertEqual([w["w"] for w in aligned], ["Kya", "aap", "bhi", "ho?", "AI", "art!"])

    def test_srt_breaks_at_sentence_end_and_pause(self) -> None:
        aligned = align_words_to_text(self.WORDS, "Kya aap bhi ho? AI art!")
        srt = build_srt_from_words(aligned)
        self.assertIn("Kya aap bhi ho?", srt)
        self.assertIn("00:00:02,000 --> 00:00:02,600\nAI art!", srt)

    def test_caption_pages_and_drawing(self) -> None:
        pages = build_caption_pages(align_words_to_text(self.WORDS, "Kya aap bhi ho? AI art!"), max_words=3)
        self.assertEqual([" ".join(w["w"] for w in p["words"]) for p in pages], ["Kya aap bhi", "ho?", "AI art!"])
        frame = Image.new("RGB", (540, 960), (20, 30, 50))
        drawn, idx = draw_captions(frame, 0.5, pages)
        self.assertEqual(idx, 0)
        self.assertFalse(np.array_equal(np.asarray(drawn), np.asarray(frame)))
        # Yellow highlight present for the word being spoken.
        arr = np.asarray(drawn)
        self.assertTrue(((arr[:, :, 0] > 230) & (arr[:, :, 1] > 190) & (arr[:, :, 2] < 60)).any())
        untouched, _ = draw_captions(frame, 1.7, pages)  # in the pause between pages
        self.assertTrue(np.array_equal(np.asarray(untouched), np.asarray(frame)))

    def test_words_from_srt_when_no_timings_file(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        srt = tmp / "a.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\none two three four\n", encoding="utf-8")
        pages, note = prepare_caption_track(str(srt), parse_srt_cues(srt), vertical=False)
        self.assertEqual(note, "")
        self.assertEqual(len(pages), 1)
        self.assertAlmostEqual(pages[0]["e"], 2.0, delta=0.01)

    def test_hindi_captions_skipped_without_text_shaping(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        srt = tmp / "h.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nक्या आप भी\n", encoding="utf-8")
        with patch("services.caption_service.can_draw_devanagari", return_value=False):
            pages, note = prepare_caption_track(str(srt), parse_srt_cues(srt), vertical=True)
        self.assertEqual(pages, [])
        self.assertIn("Hindi", note)


class TestMusicLibrary(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "m.db"
        db.init_db(self.db_path)
        self.config = dataclasses.replace(load_config(), db_path=self.db_path, content_dir=self.tmp / "content")
        self.track_bytes = _write_wav(self.tmp / "track.wav", _tone(8.0, amp=0.5, freq=440)).read_bytes()

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_licence_rules(self) -> None:
        self.assertEqual(license_problems("Creative Commons", "", "Song by X (CC BY)", "CC BY"), [])
        self.assertTrue(license_problems("Creative Commons", "", "credit", "CC BY-NC"))
        self.assertTrue(license_problems("Creative Commons", "", "", "CC BY"))  # credit required
        self.assertEqual(license_problems("Creative Commons", "", "", "CC0"), [])
        self.assertTrue(license_problems("Royalty-Free", "", "", ""))  # source required
        self.assertTrue(license_problems("Found on the internet", "x", "", ""))

    def test_add_list_pick_and_duplicate(self) -> None:
        ok, msg, track_id = add_music_track(
            self.config, "calm.wav", self.track_bytes, "Calm", "Royalty-Free", "YouTube Audio Library", "", "", "calm"
        )
        self.assertTrue(ok, msg)
        bad, msg_bad, _ = add_music_track(self.config, "nc.wav", b"x" * 100, "NC", "Creative Commons", "", "c", "CC BY-NC")
        self.assertFalse(bad)
        self.assertIn("monetised", msg_bad)
        dup, msg_dup, _ = add_music_track(self.config, "again.wav", self.track_bytes, "Again", "Royalty-Free", "src")
        self.assertFalse(dup)
        self.assertIn("already in the library", msg_dup)
        tracks = list_music_tracks(self.db_path)
        self.assertEqual(len(tracks), 1)
        self.assertAlmostEqual(tracks[0]["duration_seconds"], 8.0, delta=0.1)
        picked = pick_track_for_idea(self.db_path, {"id": 3})
        self.assertEqual(picked["id"], track_id)  # type: ignore[index]
        self.assertEqual(music_license_check(self.db_path, {}, picked["file_path"]), [])  # type: ignore[index]
        self.assertTrue(music_license_check(self.db_path, {}, str(self.tmp / "random.mp3")))

    def test_mix_ducks_music_under_voice_and_loops(self) -> None:
        voice = _write_wav(self.tmp / "voice.wav", np.concatenate([_tone(2.0, amp=0.3, freq=200), np.zeros(RATE * 2)]))
        music = _write_wav(self.tmp / "music.wav", _tone(1.5, amp=0.8, freq=1000))
        out = mix_voice_with_music(voice, music, self.tmp / "mix.wav", music_volume=0.2)
        mixed = load_mono_samples(out)
        self.assertAlmostEqual(len(mixed) / RATE, 4.0, delta=0.02)  # music looped past its 1.5 s length; ends with the voice
        # Music alone (seconds 2.6-3.0, voice silent) must be louder than the ducked music under speech.
        music_only = mixed[int(2.6 * RATE): int(3.0 * RATE)]
        self.assertGreater(float(np.sqrt(np.mean(music_only**2))), 0.05)
        self.assertLessEqual(float(np.max(np.abs(mixed))), 0.99)


class TestResolutionDefaults(unittest.TestCase):
    def test_full_hd_by_default(self) -> None:
        self.assertEqual(RESOLUTION_PRESETS["9:16"][0], "1080x1920")
        plan = build_timeline_plan({"id": 1, "voiceover_duration": 10, "media_assets": [], "script_scenes": []}, aspect_ratio="9:16")
        self.assertEqual(plan["resolution"], "1080x1920")
        plan = build_timeline_plan({"id": 1, "voiceover_duration": 10, "media_assets": [], "script_scenes": []}, aspect_ratio="16:9")
        self.assertEqual(plan["resolution"], "1920x1080")


if __name__ == "__main__":
    unittest.main()
