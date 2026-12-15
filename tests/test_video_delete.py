"""Deleting a video everywhere: its rows and files go, other videos and the shared library stay."""

from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import text

from config.settings import load_config
from core import database as db
from core.logger import reset_logging
from services.video_delete_service import _idea_tables, delete_preview, delete_video_everywhere


class TestVideoDelete(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tmpdir.name)
        self.db_path = self.base / "d.db"
        db.init_db(self.db_path)
        content = self.base / "content"
        self.cfg = dataclasses.replace(load_config(), base_dir=self.base, db_path=self.db_path, content_dir=content,
                                       drafts_dir=content / "drafts")
        # Ids 1 and 11 share a prefix: deleting #1 must never touch #11's files.
        ids = [db.create_video_idea(self.db_path, title=f"Video {n}", category="Tech") for n in range(11)]
        self.one, self.eleven = ids[0], ids[10]
        assert (self.one, self.eleven) == (1, 11)
        self.files: dict[int, list[Path]] = {}
        for i in (self.one, self.eleven):
            made = [
                content / "audio" / f"idea_{i}_voice.mp3",
                content / "subtitles" / f"idea_{i}_voice.srt",
                content / "thumbnails" / f"idea_{i}_v1.png",
                content / "drafts" / f"idea_{i}" / "final.mp4",
                content / "drafts" / f"idea_{i}" / "assets" / "scene_01.jpg",
            ]
            for f in made:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(b"x" * 100)
            self.files[i] = made
            db.upsert_voiceover(self.db_path, i, audio_path=str(made[0]), subtitle_path=str(made[1]),
                                duration_seconds=10.0, status="Generated")
            db.log_activity(db_path=self.db_path, idea_id=i, stage="Test", action="Made", details="x")
        self.library_file = content / "library" / "media" / "pic.jpg"
        self.library_file.parent.mkdir(parents=True)
        self.library_file.write_bytes(b"lib")
        self.outside = self.base / "elsewhere.mp3"
        self.outside.write_bytes(b"keep")
        # rows pointing at the shared library and outside the content folder: those files must stay
        db.add_media_asset(self.db_path, self.one, "image", str(self.library_file), "Royalty-Free", scene_number=2)
        db.add_media_asset(self.db_path, self.one, "image", str(self.outside), "Royalty-Free", scene_number=3)

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def count(self, idea_id: int) -> int:
        with db.session_scope(self.db_path) as s:
            return sum(s.execute(text(f"SELECT COUNT(*) FROM {t} WHERE idea_id = :i"), {"i": idea_id}).scalar() or 0
                       for t in _idea_tables())

    def test_preview_changes_nothing_and_delete_removes_only_this_video(self) -> None:
        p = delete_preview(self.cfg, self.one)
        self.assertEqual(p["files"], 4)  # audio, srt, thumbnail, drafts folder (its files are inside)
        self.assertEqual(p["rows"]["voiceovers"], 1)
        self.assertTrue(all(f.exists() for f in self.files[self.one]))
        before_eleven = self.count(self.eleven)

        out = delete_video_everywhere(self.cfg, self.one)
        self.assertEqual(out["left_behind"], [])
        self.assertIsNone(db.get_video_idea(self.db_path, self.one))
        self.assertEqual(self.count(self.one), 0)
        self.assertFalse(any(f.exists() for f in self.files[self.one]))
        self.assertFalse((self.cfg.content_dir / "drafts" / "idea_1").exists())
        # untouched: the other video, the shared library and files outside the content folder
        self.assertIsNotNone(db.get_video_idea(self.db_path, self.eleven))
        self.assertEqual(self.count(self.eleven), before_eleven)
        self.assertTrue(all(f.exists() for f in self.files[self.eleven]))
        self.assertTrue(self.library_file.exists())
        self.assertTrue(self.outside.exists())
        with self.assertRaises(LookupError):
            delete_video_everywhere(self.cfg, self.one)

    def test_route_needs_matching_confirmation_and_refuses_busy_videos(self) -> None:
        from api import routes_studio as rs

        with mock.patch.object(rs, "get_config", return_value=self.cfg):
            with self.assertRaises(HTTPException) as ctx:
                rs.delete_video(self.one, confirm=self.eleven)
            self.assertEqual(ctx.exception.status_code, 422)
            with mock.patch.object(rs, "_busy", return_value="Rendering now."):
                with self.assertRaises(HTTPException) as ctx:
                    rs.delete_video(self.one, confirm=self.one)
                self.assertEqual(ctx.exception.status_code, 409)
                self.assertEqual(rs.video_delete_preview(self.one)["busy"], "Rendering now.")
            self.assertIsNotNone(db.get_video_idea(self.db_path, self.one))
            out = rs.delete_video(self.one, confirm=self.one)
            self.assertGreater(out["rows"], 2)
            with self.assertRaises(HTTPException) as ctx:
                rs.video_delete_preview(self.one)
            self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
