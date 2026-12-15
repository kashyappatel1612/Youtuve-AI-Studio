"""Production upgrade Phase 1: music library, licence proof, usage rotation and licence-filtered search.

Runs on a temporary database and content folder; Openverse and the music host are mocked.
"""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi import HTTPException

from config.settings import load_config
from core import database as db
from core.exceptions import StudioError
from core.logger import reset_logging
from core.models import LibraryAsset, MediaAsset
from services import music_sources_service as ms
from services.music_library_service import (
    add_music_track,
    find_existing,
    list_music_tracks,
    pick_track_for_idea,
    record_music_usage,
    update_music_track,
)
from tests.test_phase3_voice_captions_music import _tone, _write_wav


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "lib.db"
        db.init_db(self.db_path)
        self.cfg = dataclasses.replace(load_config(), db_path=self.db_path, content_dir=self.tmp / "content")
        self.wav = lambda sec, freq: _write_wav(self.tmp / f"t{freq}.wav", _tone(sec, amp=0.4, freq=freq)).read_bytes()

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def add(self, freq: int, category: str = "technology", **kw):
        return add_music_track(
            self.cfg, f"t{freq}.wav", self.wav(8.0, freq), f"Track {freq}", "Creative Commons", "https://example.org/src",
            f"Track {freq} by A (CC BY)", "CC BY", category=category, **kw,
        )


class TestLibraryStorage(Base):
    def test_track_is_stored_once_with_category_folder_and_proof(self) -> None:
        ok, msg, tid = self.add(440, provider="openverse", external_id="abc12345-0000")
        self.assertTrue(ok, msg)
        track = list_music_tracks(self.db_path)[0]
        self.assertEqual(track["category"], "technology")
        self.assertIn(str(Path("library") / "music" / "technology"), track["file_path"])
        proof = json.loads(Path(track["license_proof_path"]).read_text(encoding="utf-8"))
        self.assertEqual(proof["license_variant"], "CC BY")
        self.assertEqual(proof["external_id"], "abc12345-0000")
        self.assertTrue(track["has_license_proof"])
        dup, dup_msg, dup_id = self.add(440)
        self.assertFalse(dup)
        self.assertEqual(dup_id, tid)
        self.assertIn("already in the library", dup_msg)
        self.assertIsNotNone(find_existing(self.db_path, provider="openverse", external_id="abc12345-0000"))
        bad, bad_msg, _ = self.add(550, category="polka")
        self.assertFalse(bad)
        self.assertIn("Unknown music category", bad_msg)

    def test_recategorise_moves_file_and_favourite(self) -> None:
        _, _, tid = self.add(440)
        track = update_music_track(self.cfg, tid, category="ambient", favourite=True)
        self.assertEqual(track["category"], "ambient")
        self.assertTrue(track["favourite"])
        self.assertIn(str(Path("music") / "ambient"), track["file_path"])
        self.assertTrue(Path(track["file_path"]).exists())
        with self.assertRaises(StudioError):
            update_music_track(self.cfg, tid, category="polka")

    def test_rotation_prefers_category_then_least_recently_used(self) -> None:
        _, _, a = self.add(440)
        _, _, b = self.add(660)
        _, _, c = self.add(880, category="suspense")
        self.assertEqual(pick_track_for_idea(self.db_path, {"id": 1}, category="suspense")["id"], c)
        first = pick_track_for_idea(self.db_path, {"id": 1}, category="technology")
        self.assertIn(first["id"], {a, b})
        record_music_usage(self.db_path, first["file_path"], None)
        second = pick_track_for_idea(self.db_path, {"id": 1}, category="technology")
        self.assertNotEqual(second["id"], first["id"])  # the unused one comes next

    def test_usage_counted_once_per_video(self) -> None:
        _, _, tid = self.add(440)
        path = list_music_tracks(self.db_path)[0]["file_path"]
        idea_id = db.create_video_idea(self.db_path, title="Usage video", niche="AI", target_audience="x")
        self.assertTrue(record_music_usage(self.db_path, path, idea_id))
        self.assertTrue(record_music_usage(self.db_path, path, idea_id))
        self.assertFalse(record_music_usage(self.db_path, str(self.tmp / "other.mp3"), idea_id))
        self.assertEqual(list_music_tracks(self.db_path)[0]["usage_count"], 1)

    def test_legacy_music_rows_move_into_library(self) -> None:
        legacy = self.tmp / "content" / "music" / "old.wav"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(self.wav(6.0, 300))
        with db.session_scope(self.db_path) as s:
            s.add(MediaAsset(idea_id=None, asset_type="music", file_path=str(legacy), license_status="Royalty-Free",
                             license_source="YouTube Audio Library", rights_notes=json.dumps({"title": "Old", "mood": "calm"}),
                             duration_seconds=6.0, sha256="f" * 64, provider="music_library"))
        engine = db.get_engine(self.db_path)
        self.assertEqual(db._move_music_into_library(engine), 1)
        self.assertEqual(db._move_music_into_library(engine), 0)
        tracks = list_music_tracks(self.db_path)
        self.assertEqual([(t["title"], t["mood"], t["problems"]) for t in tracks], [("Old", "calm", [])])
        with db.session_scope(self.db_path) as s:
            self.assertEqual(s.query(MediaAsset).filter(MediaAsset.asset_type == "music").count(), 0)
            self.assertEqual(s.query(LibraryAsset).count(), 1)


def _record(rid: str, licence: str = "by", **kw):
    rec = {
        "id": rid, "title": f"Song {rid[:4]}", "creator": "Artist", "license": licence, "license_version": "3.0",
        "license_url": f"https://creativecommons.org/licenses/{licence}/3.0/", "url": f"https://files.example/{rid}.mp3",
        "foreign_landing_url": f"https://jamendo.example/track/{rid}", "source": "jamendo", "duration": 150000,
        "filetype": "mp3", "mature": False, "tags": [{"name": "piano"}], "genres": ["ambient"],
    }
    rec.update(kw)
    return rec


class _Resp:
    def __init__(self, status=200, payload=None, content=b""):
        self.status_code, self._payload, self._content, self.headers = status, payload, content, {}

    def json(self):
        return self._payload

    def iter_content(self, n):
        for i in range(0, len(self._content), n):
            yield self._content[i : i + n]


class TestOpenverse(Base):
    def test_search_only_offers_usable_licences(self) -> None:
        results = [
            _record("aaaa1111-1"), _record("bbbb2222-2", "cc0"), _record("cccc3333-3", "by-sa"),
            _record("dddd4444-4", "by-nc"), _record("eeee5555-5", duration=20000), _record("ffff6666-6", mature=True),
            _record("abab7777-7", url="http://insecure.example/x.mp3"),
        ]
        with mock.patch.object(ms.requests, "get", return_value=_Resp(payload={"results": results, "result_count": 7, "page_count": 1})) as get:
            out = ms.search_music(self.cfg, "ambient")
        self.assertEqual([r["id"] for r in out["results"]], ["aaaa1111-1", "bbbb2222-2"])
        self.assertTrue(out["results"][0]["needs_credit"])
        self.assertFalse(out["results"][1]["needs_credit"])
        self.assertEqual(get.call_count, 3)  # ambient, relaxing, calm searched separately
        self.assertEqual(get.call_args.kwargs["params"]["license"], "cc0,by,pdm")
        with self.assertRaises(StudioError):
            ms.search_music(self.cfg, "polka")

    def test_download_rechecks_licence_saves_proof_and_never_repeats(self) -> None:
        audio = self.wav(60.0, 330)
        rid = "1234abcd-5678"
        with mock.patch.object(ms.requests, "get", return_value=_Resp(payload=_record(rid, "by-nc"))):
            with self.assertRaises(StudioError):
                ms.download_music(self.cfg, rid, "ambient")

        def fake_get(url, **kw):
            if "api.openverse.org" in url:
                return _Resp(payload=_record(rid, filetype="wav", url=f"https://files.example/{rid}.wav"))
            return _Resp(content=audio)

        with mock.patch.object(ms.requests, "get", side_effect=fake_get) as get:
            ok, msg, tid = ms.download_music(self.cfg, rid, "ambient")
        self.assertTrue(ok, msg)
        track = list_music_tracks(self.db_path)[0]
        self.assertEqual((track["provider"], track["external_id"], track["category"]), ("openverse", rid, "ambient"))
        self.assertIn("Licensed under CC BY 3.0", track["attribution_text"])
        proof = json.loads(Path(track["license_proof_path"]).read_text(encoding="utf-8"))
        self.assertEqual(proof["source_record"]["license_url"], "https://creativecommons.org/licenses/by/3.0/")
        self.assertEqual(get.call_count, 2)
        with mock.patch.object(ms.requests, "get") as get_again:
            again, again_msg, again_id = ms.download_music(self.cfg, rid, "ambient")
        self.assertFalse(again)
        self.assertEqual(again_id, tid)
        get_again.assert_not_called()
        with self.assertRaises(StudioError):
            ms.download_music(self.cfg, "../../etc/passwd", "ambient")

    def test_rate_limit_message(self) -> None:
        with mock.patch.object(ms.requests, "get", return_value=_Resp(status=429)), mock.patch.object(ms.time, "sleep"):
            with self.assertRaises(StudioError) as ctx:
                ms.search_music(self.cfg, "corporate", "piano")
        self.assertIn("rate limit", str(ctx.exception))


class TestRoutes(Base):
    def setUp(self) -> None:
        super().setUp()
        from api import routes_library as rl

        self.rl = rl
        p = mock.patch.object(rl, "get_config", return_value=self.cfg)
        p.start()
        self.addCleanup(p.stop)

    def test_library_payload_edit_delete_and_licence(self) -> None:
        _, _, tid = self.add(440)
        d = self.rl.music_library()
        self.assertEqual(d["usable"], 1)
        self.assertNotIn("file_path", d["tracks"][0])
        self.assertTrue(d["tracks"][0]["url"].startswith("/api/media/library/music/technology/"))
        self.assertEqual({c["key"] for c in d["categories"]} >= {"cinematic", "ambient", "corporate"}, True)
        with self.assertRaises(HTTPException) as ctx:
            self.rl.music_edit(tid, self.rl.TrackEdit(category="polka"))
        self.assertEqual(ctx.exception.status_code, 422)
        record_music_usage(self.db_path, list_music_tracks(self.db_path)[0]["file_path"], None)
        lic = self.rl.music_licence(tid)
        self.assertEqual(lic["proof"]["license_variant"], "CC BY")
        self.assertEqual(len(lic["usage"]), 1)
        with self.assertRaises(HTTPException) as ctx:
            self.rl.music_delete(tid)
        self.assertEqual(ctx.exception.status_code, 409)  # used in a video: needs confirmation
        self.assertEqual(self.rl.music_delete(tid, confirm_used=True)["tracks"], [])
        with self.assertRaises(HTTPException):
            self.rl.music_delete(tid)


if __name__ == "__main__":
    unittest.main()
