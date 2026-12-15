"""Production upgrade Phase 2: pictures and stock clips in the Media Library.

Temporary database and content folder; Openverse, Pexels and Pixabay are mocked.
"""

from __future__ import annotations

import dataclasses
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from fastapi import HTTPException
from PIL import Image

from config.settings import load_config
from core import database as db
from core.exceptions import StudioError
from core.logger import reset_logging
from services import media_sources_service as src
from services.media_library_service import (
    add_media_asset,
    delete_unused_media,
    get_media,
    list_media,
    record_media_usage,
    update_media,
)


def _jpeg(w: int, h: int, seed: int = 1, quality: int = 90) -> bytes:
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 255, (8, 8, 3), dtype=np.uint8)
    img = Image.fromarray(base).resize((w, h), Image.Resampling.BICUBIC)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _mp4(path: Path, seconds: float = 2.0, w: int = 320, h: int = 180) -> bytes:
    import av

    with av.open(str(path), "w") as out:
        stream = out.add_stream("libx264", rate=10)
        stream.width, stream.height, stream.pix_fmt = w, h, "yuv420p"
        for i in range(int(seconds * 10)):
            arr = np.full((h, w, 3), (i * 12) % 255, dtype=np.uint8)
            for packet in stream.encode(av.VideoFrame.from_ndarray(arr, format="rgb24")):
                out.mux(packet)
        for packet in stream.encode():
            out.mux(packet)
    return path.read_bytes()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "media.db"
        db.init_db(self.db_path)
        self.cfg = dataclasses.replace(load_config(), db_path=self.db_path, content_dir=self.tmp / "content")

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def add_image(self, data: bytes, name: str = "a.jpg", category: str = "technology", **kw):
        return add_media_asset(self.cfg, name, data, title=name, category=category, license_status="Original Creation", **kw)


class TestStorage(Base):
    def test_picture_stored_once_with_thumb_proof_and_near_duplicate_flag(self) -> None:
        data = _jpeg(1920, 1080)
        ok, msg, first = self.add_image(data)
        self.assertTrue(ok, msg)
        a = get_media(self.db_path, first)
        self.assertEqual((a["width"], a["height"], a["orientation"], a["low_res"]), (1920, 1080, "landscape", False))
        self.assertIn(str(Path("library") / "images" / "technology"), a["file_path"])
        self.assertTrue(Path(a["thumb_path"]).exists())
        self.assertEqual(json.loads(Path(a["license_proof_path"]).read_text(encoding="utf-8"))["width"], 1920)
        again, again_msg, again_id = self.add_image(data, "copy.jpg")
        self.assertFalse(again)
        self.assertEqual(again_id, first)
        ok2, msg2, second = self.add_image(_jpeg(960, 540, quality=60), "small.jpg")  # same picture, resized
        self.assertTrue(ok2)
        self.assertIn(f"#{first}", msg2)
        self.assertIn("small for a 1080p", msg2)
        self.assertEqual(get_media(self.db_path, second)["duplicate_of"], first)
        update_media(self.cfg, second, not_duplicate=True)
        self.assertIsNone(get_media(self.db_path, second)["duplicate_of"])
        ok3, _, third = self.add_image(_jpeg(1920, 1080, seed=7), "other.jpg")
        self.assertIsNone(get_media(self.db_path, third)["duplicate_of"])

    def test_huge_picture_is_scaled_down_and_rules_apply(self) -> None:
        ok, _, big = self.add_image(_jpeg(5000, 2500), "big.png")
        self.assertTrue(ok)
        a = get_media(self.db_path, big)
        self.assertEqual(max(a["width"], a["height"]), 3840)
        self.assertTrue(a["file_path"].endswith(".jpg"))
        self.assertFalse(self.add_image(_jpeg(100, 100), "x.gif")[0])
        self.assertFalse(self.add_image(_jpeg(800, 800), "c.jpg", category="")[0])
        self.assertFalse(self.add_image(b"not a picture", "bad.jpg")[0])
        nc = add_media_asset(self.cfg, "nc.jpg", _jpeg(800, 800, 3), title="nc", category="nature",
                             license_status="Creative Commons", cc_variant="CC BY-NC", attribution_text="x")
        self.assertFalse(nc[0])
        self.assertIn("monetised", nc[1])

    def test_clip_dimensions_duration_and_thumbnail(self) -> None:
        ok, msg, cid = add_media_asset(self.cfg, "clip.mp4", _mp4(self.tmp / "c.mp4", 2.0, 180, 320), title="Clip",
                                       category="cinematic", license_status="Original Creation")
        self.assertTrue(ok, msg)
        c = get_media(self.db_path, cid)
        self.assertEqual((c["kind"], c["width"], c["height"], c["orientation"]), ("video", 180, 320, "portrait"))
        self.assertAlmostEqual(c["duration_seconds"], 2.0, delta=0.3)
        self.assertTrue(Path(c["thumb_path"]).exists())
        self.assertEqual([a["id"] for a in list_media(self.db_path, "video")], [cid])
        self.assertEqual(list_media(self.db_path, "image"), [])

    def test_move_tags_usage_and_delete_unused(self) -> None:
        _, _, used = self.add_image(_jpeg(1600, 900, 11), "used.jpg")
        _, _, fav = self.add_image(_jpeg(1600, 900, 12), "fav.jpg")
        _, _, spare = self.add_image(_jpeg(1600, 900, 13), "spare.jpg")
        moved = update_media(self.cfg, used, category="space", tags=["Rocket", "launch", "rocket"])
        self.assertIn(str(Path("images") / "space"), moved["file_path"])
        self.assertTrue(Path(moved["file_path"]).exists())
        self.assertEqual(moved["tags"], ["launch", "rocket"])
        update_media(self.cfg, fav, favourite=True)
        record_media_usage(self.db_path, used, None, 2)
        record_media_usage(self.db_path, used, None, 2)
        self.assertEqual(get_media(self.db_path, used)["usage_count"], 1)
        self.assertEqual(delete_unused_media(self.cfg, "image"), 1)
        self.assertEqual(sorted(a["id"] for a in list_media(self.db_path, "image")), sorted([used, fav]))
        self.assertIsNone(get_media(self.db_path, spare))
        with self.assertRaises(StudioError):
            update_media(self.cfg, used, category="polka")


class _Resp:
    def __init__(self, status=200, payload=None, content=b""):
        self.status_code, self._payload, self._content, self.headers = status, payload, content, {}

    def json(self):
        return self._payload

    def iter_content(self, n):
        for i in range(0, len(self._content), n):
            yield self._content[i : i + n]


def _ov(rid: str, licence: str = "cc0", **kw):
    rec = {"id": rid, "title": f"Photo {rid}", "creator": "Snapper", "license": licence, "license_version": "1.0",
           "license_url": f"https://creativecommons.org/{licence}/", "url": f"https://img.example/{rid}.jpg",
           "thumbnail": f"https://api.openverse.org/v1/images/{rid}/thumb/", "foreign_landing_url": f"https://rawpixel.example/{rid}",
           "source": "rawpixel", "width": 4000, "height": 2667, "mature": False, "tags": [{"name": "laptop"}]}
    rec.update(kw)
    return rec


class TestSources(Base):
    def test_providers_never_expose_keys(self) -> None:
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "secret-pexels-123", "PIXABAY_API_KEY": ""}):
            rows = src.providers("video")
        self.assertEqual({r["key"]: r["ready"] for r in rows}, {"wikimedia": True, "pexels": True, "pixabay": False})
        self.assertNotIn("secret-pexels-123", json.dumps(rows))
        self.assertEqual([r["key"] for r in src.providers("image")][0], "openverse")

    def test_openverse_search_filters_and_download(self) -> None:
        results = [_ov("a1"), _ov("b2", "by"), _ov("c3", "by-sa"), _ov("d4", "by-nc"), _ov("e5", mature=True)]
        with mock.patch.object(src.requests, "get", return_value=_Resp(payload={"results": results, "page_count": 1})) as get:
            out = src.search_media(self.cfg, "openverse", "image", "technology", orient="portrait")
        self.assertEqual([r["id"] for r in out["results"]], ["a1", "b2"])
        params = get.call_args.kwargs["params"]
        self.assertEqual((params["license"], params["size"], params["category"], params["aspect_ratio"]), ("cc0,by,pdm", "large", "photograph", "tall"))
        with self.assertRaises(StudioError):
            src.search_media(self.cfg, "openverse", "video", "technology")

        photo = _jpeg(2400, 1600, 21)

        def fake(url, **kw):
            return _Resp(payload=_ov("b2", "by")) if "api.openverse.org" in url else _Resp(content=photo)

        with mock.patch.object(src.requests, "get", side_effect=fake):
            ok, msg, aid = src.download_media(self.cfg, "openverse", "image", "b2", "technology")
        self.assertTrue(ok, msg)
        a = get_media(self.db_path, aid)
        self.assertEqual((a["provider"], a["external_id"], a["cc_variant"]), ("openverse", "b2", "CC BY"))
        self.assertIn("Licensed under CC BY", a["attribution_text"])
        with mock.patch.object(src.requests, "get") as never:
            self.assertFalse(src.download_media(self.cfg, "openverse", "image", "b2", "technology")[0])
            never.assert_not_called()
        with mock.patch.object(src.requests, "get", return_value=_Resp(payload=_ov("d4", "by-nc"))):
            with self.assertRaises(StudioError):
                src.download_media(self.cfg, "openverse", "image", "d4", "technology")

    def test_openverse_leaves_out_hosts_that_refuse_downloads(self) -> None:
        self.addCleanup(lambda: src.OPENVERSE_REFUSING_SOURCES.intersection_update({"stocksnap"}))
        results = [_ov("a1"), _ov("s9", source="stocksnap"), _ov("f7", source="flickr")]
        with mock.patch.object(src.requests, "get", return_value=_Resp(payload={"results": results, "page_count": 1})) as get:
            out = src.search_media(self.cfg, "openverse", "image", "technology")
        self.assertEqual([r["id"] for r in out["results"]], ["a1", "f7"])
        self.assertEqual(get.call_args.kwargs["params"]["excluded_source"], "stocksnap")
        # rawpixel's free file is 1024 px: the card shows that, not the original's 4000 x 2667.
        self.assertEqual((out["results"][0]["width"], out["results"][0]["height"]), (1024, 683))
        self.assertEqual((out["results"][1]["width"], out["results"][1]["height"]), (4000, 2667))

        # A host that refuses the file: a plain message (no "API key"), and its source is left out from then on.
        def refuse(url, **kw):
            return _Resp(payload=_ov("f7", source="flickr")) if "api.openverse.org" in url else _Resp(status=403)

        with mock.patch.object(src.requests, "get", side_effect=refuse), mock.patch.object(src.time, "sleep"):
            with self.assertRaises(src.HostRefused) as ctx:
                src.download_media(self.cfg, "openverse", "image", "f7", "technology")
        self.assertIn("refuses downloads by other apps", str(ctx.exception))
        self.assertNotIn("API key", str(ctx.exception))
        self.assertIn("flickr", src.OPENVERSE_REFUSING_SOURCES)
        with mock.patch.object(src.requests, "get", return_value=_Resp(payload={"results": results, "page_count": 1})) as get:
            out = src.search_media(self.cfg, "openverse", "image", "technology")
        self.assertEqual([r["id"] for r in out["results"]], ["a1"])
        self.assertEqual(get.call_args.kwargs["params"]["excluded_source"], "flickr,stocksnap")

    def test_pexels_needs_key_and_picks_closest_to_1080p(self) -> None:
        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": ""}):
            with self.assertRaises(StudioError) as ctx:
                src.search_media(self.cfg, "pexels", "video", "nature")
            self.assertIn("PEXELS_API_KEY", str(ctx.exception))
        clip = _mp4(self.tmp / "px.mp4", 1.5)
        video = {"id": 77, "width": 3840, "height": 2160, "duration": 12, "url": "https://www.pexels.com/video/77/",
                 "image": "https://images.pexels.example/77.jpg", "user": {"name": "Cam"},
                 "video_files": [
                     {"file_type": "video/mp4", "width": 3840, "height": 2160, "link": "https://videos.pexels.example/uhd.mp4"},
                     {"file_type": "video/mp4", "width": 1920, "height": 1080, "link": "https://videos.pexels.example/fhd.mp4"},
                     {"file_type": "video/mp4", "width": 640, "height": 360, "link": "https://videos.pexels.example/sd.mp4"},
                 ]}
        fetched: list[str] = []

        def fake(url, **kw):
            fetched.append(url)
            if "api.pexels.com" in url:
                assert kw["headers"]["Authorization"] == "k"
                return _Resp(payload=video if "/videos/videos/" in url else {"videos": [video], "next_page": None})
            return _Resp(content=clip)

        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "k"}), mock.patch.object(src.requests, "get", side_effect=fake):
            found = src.search_media(self.cfg, "pexels", "video", "nature", "waterfall")
            self.assertEqual(found["results"][0]["preview_url"], "https://videos.pexels.example/sd.mp4")
            ok, msg, cid = src.download_media(self.cfg, "pexels", "video", "77", "nature")
        self.assertTrue(ok, msg)
        self.assertIn("https://videos.pexels.example/fhd.mp4", fetched)
        c = get_media(self.db_path, cid)
        self.assertEqual((c["license_status"], c["license_url"]), ("Royalty-Free", src.PEXELS_LICENSE_URL))

    def test_pixabay_picture_search(self) -> None:
        hit = {"id": 5, "pageURL": "https://pixabay.com/photos/5/", "tags": "city, night, lights", "user": "Pix",
               "webformatURL": "https://cdn.pixabay.example/5_640.jpg", "largeImageURL": "https://cdn.pixabay.example/5_1280.jpg",
               "imageWidth": 6000, "imageHeight": 4000}
        with mock.patch.dict(os.environ, {"PIXABAY_API_KEY": "k"}), \
                mock.patch.object(src.requests, "get", return_value=_Resp(payload={"hits": [hit], "totalHits": 1})) as get:
            out = src.search_media(self.cfg, "pixabay", "image", "cities", "night", "landscape")
        self.assertEqual(out["results"][0]["tags"], ["city", "night", "lights"])
        self.assertEqual(get.call_args.kwargs["params"]["orientation"], "horizontal")


class TestRoutes(Base):
    def setUp(self) -> None:
        super().setUp()
        from api import routes_library as rl

        self.rl = rl
        p = mock.patch.object(rl, "get_config", return_value=self.cfg)
        p.start()
        self.addCleanup(p.stop)

    def test_payload_unused_and_delete_rules(self) -> None:
        _, _, used = self.add_image(_jpeg(1600, 900, 31), "used.jpg")
        _, _, spare = self.add_image(_jpeg(1600, 900, 32), "spare.jpg")
        record_media_usage(self.db_path, used, None, 1)
        d = self.rl.media_library("image")
        self.assertEqual(len(d["assets"]), 2)
        self.assertNotIn("file_path", d["assets"][0])
        self.assertTrue(d["assets"][0]["thumb_url"].startswith("/api/media/library/thumbnails/"))
        self.assertEqual(len(d["categories"]), 10)
        preview = self.rl.media_delete_unused(self.rl.UnusedBody(kind="image"))
        self.assertEqual(preview["count"], 1)
        self.assertEqual(len(list_media(self.db_path, "image")), 2)  # nothing removed without confirm
        done = self.rl.media_delete_unused(self.rl.UnusedBody(kind="image", confirm=True))
        self.assertEqual([a["id"] for a in done["assets"]], [used])
        with self.assertRaises(HTTPException) as ctx:
            self.rl.media_delete(used)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(self.rl.media_detail(used)["usage"][0]["scene_number"], 1)
        self.assertEqual(self.rl.media_delete(used, confirm_used=True)["assets"], [])
        with self.assertRaises(HTTPException):
            self.rl.media_library("audio")
        self.assertIsNone(get_media(self.db_path, spare))


if __name__ == "__main__":
    unittest.main()
