"""Production upgrade Phase 3: library-first visuals per scene, no repeats, music by mood.

Temporary database and content folder; Openverse, Pexels and AI image calls are mocked.
"""

from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException
from sqlalchemy import select

from config.settings import load_config
from core import database as db
from core.logger import reset_logging
from core.models import AssetUsage
from services import auto_visuals_service as av
from services import scene_selection_service as sel
from services.media_library_service import add_media_asset, get_media, list_media, set_video_media_usage
from services.music_library_service import add_music_track, record_music_usage
from tests.test_media_library_visuals import _jpeg
from tests.test_phase3_voice_captions_music import _tone, _write_wav

NO_KEYS = {"PEXELS_API_KEY": "", "PIXABAY_API_KEY": "", "GEMINI_API_KEY": "", "CLOUDFLARE_ACCOUNT_ID": "", "CLOUDFLARE_API_TOKEN": ""}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "sel.db"
        db.init_db(self.db_path)
        content = self.tmp / "content"
        self.cfg = dataclasses.replace(load_config(), db_path=self.db_path, content_dir=content, drafts_dir=content / "drafts")
        env = mock.patch.dict(os.environ, NO_KEYS)
        env.start()
        self.addCleanup(env.stop)
        self.idea_id = db.create_video_idea(self.db_path, title="How AI robots learn", category="Technology", niche="AI")
        self.idea = db.get_video_idea(self.db_path, self.idea_id)
        self.seed = 0

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def pic(self, title: str, tags: list[str], w: int = 1920, h: int = 1080, provider: str = "openverse", **kw) -> int:
        self.seed += 7
        ok, msg, aid = add_media_asset(
            self.cfg, f"{title}.jpg", _jpeg(w, h, self.seed), title=title, category=kw.pop("category", "technology"),
            license_status="Original Creation", provider=provider, external_id=f"x{self.seed}", tags=tags, **kw,
        )
        self.assertTrue(ok, msg)
        return int(aid)

    @staticmethod
    def scene(n: int, keywords: list[str], narration: str = "") -> dict:
        return {"scene_number": n, "start_sec": n * 5.0, "end_sec": n * 5.0 + 5, "duration_sec": 5.0,
                "narration": narration, "stock_keywords": keywords, "visual_prompt": " ".join(keywords), "mood": "informative"}


class TestWordsAndRanking(Base):
    def test_keywords_category_and_ranking(self) -> None:
        self.assertEqual(sel.words("The Robots are learning quickly"), ["robot", "learning", "quickly"])
        terms = sel.scene_terms(self.scene(1, ["humanoid robot arm", "factory robot"], "Robots now build cars"))
        self.assertEqual(terms["key"], {"humanoid", "robot", "arm", "factory"})
        self.assertEqual(terms["context"], {"build", "car"})
        self.assertEqual(sel.media_category_for(self.idea), "technology")
        self.assertEqual(sel.media_category_for({"title": "Mars rover and the galaxy", "category": ""}), "space")

        robot = self.pic("Robot arm", ["robot", "arm", "factory"])
        tall = self.pic("Robot portrait", ["robot"], w=1080, h=1920)
        ocean = self.pic("Ocean waves", ["ocean", "water"], category="nature")
        ranked = sel.rank_library_for_scene(self.cfg, self.idea, self.scene(1, ["robot arm"]), aspect="16:9")
        self.assertEqual([r["id"] for r in ranked][:2], [robot, tall])  # right shape wins among matches
        self.assertIn("Matches arm, robot", ranked[0]["reasons"][0])
        self.assertFalse(next(r for r in ranked if r["id"] == ocean)["strong_match"])
        portrait = sel.rank_library_for_scene(self.cfg, self.idea, self.scene(1, ["robot"]), aspect="9:16")
        self.assertEqual(portrait[0]["id"], tall)
        # Already used in this video: listed last and never picked
        pick = sel.pick_library_asset(self.cfg, self.idea, self.scene(2, ["robot"]), aspect="16:9", exclude_ids={robot, tall})
        self.assertIsNone(pick)

    def test_problem_items_and_ai_rules(self) -> None:
        real = self.pic("Robot photo", ["robot"])
        ai = self.pic("Robot render", ["robot"], provider="cloudflare_ai")
        Path(get_media(self.db_path, real)["file_path"]).unlink()  # missing file = never offered
        ids = [r["id"] for r in sel.rank_library_for_scene(self.cfg, self.idea, self.scene(1, ["robot"]), aspect="16:9")]
        self.assertEqual(ids, [ai])
        self.assertIsNone(sel.pick_library_asset(self.cfg, self.idea, self.scene(1, ["robot"]), aspect="16:9", exclude_ids=set()))
        self.assertEqual(
            sel.pick_library_asset(self.cfg, self.idea, self.scene(1, ["robot"]), aspect="16:9", exclude_ids=set(), ai="only")["id"], ai
        )


class TestSceneAcquisition(Base):
    def run_scenes(self, scenes: list[dict], mode: str = "stock", **kw) -> list[dict]:
        used: set[int] = set()
        return [av.acquire_scene_visual(self.cfg, self.idea, sc, visual_mode=mode, aspect_ratio="16:9",
                                        exclude_library_ids=used, usage_metrics={}, **kw) for sc in scenes]

    def test_library_first_without_repeats_then_card(self) -> None:
        robot = self.pic("Robot arm", ["robot", "arm"])
        robot2 = self.pic("Robot hand", ["robot", "hand"])
        with mock.patch.object(sel, "find_openverse_picture", return_value=None):
            out = self.run_scenes([self.scene(1, ["robot arm"]), self.scene(2, ["robot hand"]), self.scene(3, ["robot"])])
        self.assertEqual([o.get("library_asset_id") for o in out[:2]], [robot, robot2])
        self.assertTrue(out[0]["from_library"])
        self.assertEqual(out[2]["provider"], av.TEXT_CARD_PROVIDER)  # both robots used: a slide, not a repeat
        self.assertIsNone(out[2]["library_asset_id"])
        self.assertTrue(Path(out[0]["asset_path"]).is_file())
        self.assertNotEqual(Path(out[0]["asset_path"]).parent, Path(get_media(self.db_path, robot)["file_path"]).parent)
        rows = db.list_media_assets(self.db_path, self.idea_id)
        self.assertEqual({r["scene_number"] for r in rows}, {1, 2, 3})
        self.assertEqual(next(r for r in rows if r["scene_number"] == 1)["license_status"], "Original Creation")

    def test_cached_text_slide_is_upgraded_from_the_library(self) -> None:
        with mock.patch.object(sel, "find_openverse_picture", return_value=None):
            first = self.run_scenes([self.scene(1, ["solar panel"])])[0]
            self.assertEqual(first["provider"], av.TEXT_CARD_PROVIDER)
            panel = self.pic("Solar panel roof", ["solar", "panel"])
            again = self.run_scenes([{**self.scene(1, ["solar panel"]), **{k: first[k] for k in ("provider", "license_source")}}])[0]
        self.assertEqual(again["library_asset_id"], panel)

    def test_new_stock_and_ai_pictures_are_saved_to_the_library(self) -> None:
        def hit(provider: str, seed: int) -> dict:
            return {"bytes": _jpeg(1920, 1080, seed), "ext": ".jpg", "asset_type": "image",
                    "license_status": "Royalty-Free" if provider == "pexels" else "Original Creation",
                    "license_source": "https://www.pexels.com/photo/1/" if provider == "pexels" else "Generated via Cloudflare",
                    "external_id": f"id{seed}", "provider": provider, "attribution": "Photo by A on Pexels"}

        with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "k"}), \
                mock.patch.object(av, "_try_pexels_stock", return_value=hit("pexels", 41)), \
                mock.patch.object(sel, "find_openverse_picture", return_value=None):
            out = self.run_scenes([self.scene(1, ["data center servers"])], mode="hybrid")[0]
        saved = get_media(self.db_path, out["library_asset_id"])
        self.assertEqual((saved["provider"], saved["license_status"]), ("pexels", "Royalty-Free"))
        self.assertIn("server", sel.words(" ".join(saved["tags"])))
        with mock.patch.object(av, "_try_cloudflare_image", return_value=hit("cloudflare_ai", 42)), \
                mock.patch.object(av, "cloudflare_image_configured", return_value=True), \
                mock.patch.dict(os.environ, {"CLOUDFLARE_ACCOUNT_ID": "a", "CLOUDFLARE_API_TOKEN": "t"}):
            ai_scene = self.run_scenes([self.scene(2, ["glowing brain"])], mode="ai_image")[0]
        self.assertEqual(get_media(self.db_path, ai_scene["library_asset_id"])["provider"], "cloudflare_ai")
        # Next video in AI mode reuses the saved AI picture instead of generating a new one
        with mock.patch.object(av, "_try_cloudflare_image") as gen:
            again = self.run_scenes([self.scene(3, ["glowing brain"])], mode="ai_image")[0]
        gen.assert_not_called()
        self.assertEqual(again["library_asset_id"], ai_scene["library_asset_id"])

    def test_openverse_needs_a_keyword_match(self) -> None:
        def search(cfg, provider, kind, category, query="", orient="any", page=1):
            return {"results": [
                {"id": "aaaa1111", "title": "Sunset beach", "tags": ["sea"], "width": 3000, "height": 2000, "in_library_id": None},
                {"id": "bbbb2222", "title": "Wind turbine field", "tags": ["wind", "turbine", "energy"], "width": 3000,
                 "height": 2000, "in_library_id": None},
            ]}

        def download(cfg, provider, kind, item_id, category):
            return add_media_asset(cfg, f"{item_id}.jpg", _jpeg(1920, 1080, 77), title="Wind turbine field", category=category,
                                   license_status="Creative Commons", license_source="https://wikimedia.org/x",
                                   attribution_text="Wind turbine by B (CC BY 4.0)", cc_variant="CC BY",
                                   provider="openverse", external_id=item_id)

        metrics: dict = {}
        with mock.patch("services.media_sources_service.search_media", side_effect=search) as s, \
                mock.patch("services.media_sources_service.download_media", side_effect=download) as d:
            aid = sel.find_openverse_picture(self.cfg, self.scene(1, ["wind turbine"]), aspect="16:9", category="nature",
                                             exclude_ids=set(), metrics=metrics)
            self.assertEqual(d.call_args.args[3], "bbbb2222")
            self.assertEqual(get_media(self.db_path, aid)["cc_variant"], "CC BY")
            d.reset_mock()
            self.assertIsNone(sel.find_openverse_picture(self.cfg, self.scene(2, ["mountain goat"]), aspect="16:9",
                                                         category="nature", exclude_ids=set(), metrics=metrics))
            d.assert_not_called()
            self.assertEqual(s.call_args.kwargs["orient"], "landscape")
        from core.exceptions import StudioError
        with mock.patch("services.media_sources_service.search_media", side_effect=StudioError("Openverse is busy (rate limit).")) as s2:
            self.assertIsNone(sel.find_openverse_picture(self.cfg, self.scene(3, ["wind"]), aspect="16:9", category="nature",
                                                         exclude_ids=set(), metrics=metrics))
            self.assertIsNone(sel.find_openverse_picture(self.cfg, self.scene(4, ["wind"]), aspect="16:9", category="nature",
                                                         exclude_ids=set(), metrics=metrics))
            self.assertEqual(s2.call_count, 1)  # stops asking after a refusal

    def test_redo_and_manual_pick_never_repeat_within_a_video(self) -> None:
        a = self.pic("Robot arm", ["robot", "arm"])
        b = self.pic("Robot dog", ["robot", "dog"])
        with mock.patch.object(sel, "find_openverse_picture", return_value=None):
            scenes = self.run_scenes([self.scene(1, ["robot arm"]), self.scene(2, ["robot dog"])])
        av.save_scenes_manifest(self.cfg, self.idea_id, scenes, visual_mode="stock", visual_style="x")
        data = av.library_candidates_for_scene(self.cfg, self.idea_id, 1)
        marks = {c["id"]: (c["current"], c["used_in_scene"]) for c in data["candidates"]}
        self.assertEqual(marks, {a: (True, None), b: (False, 2)})
        ok, msg, _ = av.use_library_asset_for_scene(self.cfg, self.idea_id, 1, b)
        self.assertFalse(ok)
        self.assertIn("Scene 2 already uses", msg)
        c = self.pic("Robot vacuum", ["robot"])
        ok, msg, scene = av.use_library_asset_for_scene(self.cfg, self.idea_id, 1, c)
        self.assertTrue(ok, msg)
        self.assertEqual(av.load_scenes_manifest(self.cfg, self.idea_id)["scenes"][0]["library_asset_id"], c)
        with mock.patch.object(sel, "find_openverse_picture", return_value=None):
            ok, msg, redone = av.regenerate_single_scene_visual(self.cfg, self.idea_id, 1, visual_mode_override="stock")
        self.assertEqual(redone["library_asset_id"], a)  # c (current) and b (scene 2) are skipped


class TestUsageAndMusic(Base):
    def test_render_usage_follows_the_scenes(self) -> None:
        a, b = self.pic("A robot", ["robot"]), self.pic("B robot", ["robot"])
        set_video_media_usage(self.db_path, self.idea_id, [(a, 1), (b, 2)])
        set_video_media_usage(self.db_path, self.idea_id, [(b, 1), (b, 2), (9999, 3)])
        with db.session_scope(self.db_path) as s:
            rows = sorted((r.asset_id, r.scene_number) for r in s.scalars(select(AssetUsage)).all())
        self.assertEqual(rows, [(b, 1), (b, 2)])
        self.assertEqual({m["id"]: m["usage_count"] for m in list_media(self.db_path)}, {a: 0, b: 2})

    def add_track(self, freq: int, category: str, mood: str) -> int:
        wav = _write_wav(self.tmp / f"t{freq}.wav", _tone(8.0, amp=0.4, freq=freq)).read_bytes()
        ok, msg, tid = add_music_track(self.cfg, f"t{freq}.wav", wav, f"Track {freq}", "Creative Commons", "https://example.org/s",
                                       f"Track {freq} by A (CC BY)", "CC BY", mood=mood, category=category)
        self.assertTrue(ok, msg)
        return int(tid)

    def test_music_follows_topic_and_mood_and_rotates(self) -> None:
        calm = self.add_track(330, "ambient", "calm")
        tech = self.add_track(440, "technology", "future")
        tech2 = self.add_track(550, "technology", "digital")
        ranked = sel.rank_music_for_idea(self.db_path, self.idea, [self.scene(1, ["robot"])])
        self.assertEqual(ranked["category"], "technology")
        self.assertEqual({t["id"] for t in ranked["tracks"][:2]}, {tech, tech2})
        self.assertEqual(ranked["tracks"][-1]["id"], calm)
        first = ranked["tracks"][0]
        other = tech2 if first["id"] == tech else tech
        record_music_usage(self.db_path, first["file_path"], self.idea_id)
        self.assertEqual(sel.rank_music_for_idea(self.db_path, self.idea)["tracks"][0]["id"], other)
        mystery = {"id": 99, "title": "The unsolved mystery of the lost crime", "category": "History"}
        self.assertEqual(sel.music_category_for(mystery)[0], "suspense")
        nature = {"id": 98, "title": "A peaceful forest", "category": ""}
        self.assertEqual(sel.music_category_for(nature, [{"mood": "calm relaxing"}])[0], "ambient")

    def test_auto_music_is_used_by_assembly_pick(self) -> None:
        self.add_track(330, "ambient", "calm")
        tech = self.add_track(440, "technology", "future")
        av.save_scenes_manifest(self.cfg, self.idea_id, [self.scene(1, ["robot"])], visual_mode="stock", visual_style="x")
        self.assertEqual(sel.auto_music_for_idea(self.cfg, self.idea)["id"], tech)


class TestRoutes(Base):
    def setUp(self) -> None:
        super().setUp()
        from api import routes_library as rl
        from api import routes_production as rp

        self.rp = rp
        for mod in (rp, rl):
            p = mock.patch.object(mod, "get_config", return_value=self.cfg)
            p.start()
            self.addCleanup(p.stop)

    def test_scene_library_routes(self) -> None:
        a = self.pic("Robot arm", ["robot", "arm"])
        b = self.pic("Robot dog", ["robot", "dog"])
        with mock.patch.object(sel, "find_openverse_picture", return_value=None):
            scenes = [av.acquire_scene_visual(self.cfg, self.idea, self.scene(n, kw), visual_mode="stock", aspect_ratio="16:9",
                                              exclude_library_ids=set(), usage_metrics={})
                      for n, kw in ((1, ["robot arm"]), (2, ["tree"]))]
        av.save_scenes_manifest(self.cfg, self.idea_id, scenes, visual_mode="stock", visual_style="x")
        data = self.rp.scene_library(self.idea_id, 2)
        self.assertEqual(data["keywords"], ["tree"])
        self.assertNotIn("file_path", data["candidates"][0])
        self.assertTrue(data["candidates"][0]["thumb_url"].startswith("/api/media/"))
        self.assertEqual({c["id"]: c["used_in_scene"] for c in data["candidates"]}, {a: 1, b: None})
        with self.assertRaises(HTTPException) as ctx:
            self.rp.use_scene_library(self.idea_id, 2, self.rp.UseLibrary(asset_id=a))
        self.assertEqual(ctx.exception.status_code, 422)
        out = self.rp.use_scene_library(self.idea_id, 2, self.rp.UseLibrary(asset_id=b))
        scene2 = next(s for s in out["scenes"] if s["number"] == 2)
        self.assertEqual((scene2["library_asset_id"], scene2["from_library"]), (b, True))
        self.assertIn("music_pick", out)
        with self.assertRaises(HTTPException) as ctx:
            self.rp.scene_library(self.idea_id, 9)
        self.assertEqual(ctx.exception.status_code, 404)
        manifest = json.loads(av.get_scenes_json_path(self.cfg, self.idea_id).read_text(encoding="utf-8"))
        self.assertEqual(manifest["scenes"][1]["library_asset_id"], b)


if __name__ == "__main__":
    unittest.main()
