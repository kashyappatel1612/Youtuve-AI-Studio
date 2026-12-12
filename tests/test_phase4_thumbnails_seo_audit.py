"""Phase 4: content checks, SEO keywords / pinned comment / hashtag relevance, thumbnail guards, audit score."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from config.settings import load_config
from core import database as db
from core.exceptions import StudioError
from core.logger import reset_logging
from services.ai_providers import AIProvider
from services.content_checks_service import (
    check_av_sync,
    check_hashtag_relevance,
    check_opening_hook,
    check_scene_variety,
    check_subtitle_accuracy,
    check_thumbnail_quality,
    irrelevant_hashtags,
)
from services.quality_audit_service import run_quality_audit
from services.seo_service import generate_ai_seo_package, generate_local_seo_package, save_seo_package, seo_extras
from services.thumbnail_service import (
    compose_thumbnail_image,
    drawable_hook,
    generate_local_thumbnail_concepts,
    load_brand_profile,
)


class _SEOStub(AIProvider):
    provider_name = "test_stub"
    model_name = "stub"

    def is_configured(self) -> tuple[bool, str]:
        return True, "ok"

    def health_check(self) -> tuple[bool, str]:
        return True, "ok"

    def generate(self, system_prompt: str, user_prompt: str, json_mode: bool = False, temperature: float = 0.5) -> str:
        return json.dumps({
            "title_suggestions": ["Python Automation: 3 Scripts That Save 2 Hours", "Python automation basics"],
            "description": "Python automation se roz 2 ghante bachao.",
            "tags": "python automation, python scripts",
            "hashtags": "#PythonAutomation #Cricket #Python #viral",
            "chapters": "",
            "keywords": "python automation, python scripts for beginners",
            "pinned_comment": "Full course here: https://example.com",
            "thumbnail_text": "2 घंटे SAVE",
        })


def _idea(**over):
    base = {
        "id": 7, "title": "Python Automation for Students", "category": "Coding",
        "script_format": "Shorts (30-60s)", "content_language": "Hinglish",
        "script_draft": "Kya aap bhi PDF files manually rename karte ho? Python automation se ye 2 minute ka kaam hai.",
        "notes": "", "target_audience": "students", "media_assets": [],
    }
    base.update(over)
    return base


class TestContentChecks(unittest.TestCase):
    def test_opening_hook(self) -> None:
        self.assertEqual(check_opening_hook("Kya aap bhi roz 2 ghante waste karte ho?", True).status, "PASS")
        weak = check_opening_hook("Namaste doston, aaj hum ek naye topic par baat karenge.", True)
        self.assertEqual(weak.status, "WARN")
        self.assertIn("greeting", weak.details)
        self.assertTrue(weak.fix)
        long_line = "This is " + " ".join(["really"] * 30) + " important for you?"
        self.assertIn("words long", check_opening_hook(long_line, True).details)

    def test_subtitle_accuracy(self) -> None:
        cues = [{"start": 0.0, "end": 3.0, "text": "Kya aap bhi PDF files rename karte ho?"}]
        self.assertEqual(check_subtitle_accuracy("Kya aap bhi PDF files rename karte ho?", cues).status, "PASS")
        stale = check_subtitle_accuracy("Bilkul alag script jo baad mein likhi gayi thi aur voiceover purana hai", cues)
        self.assertEqual(stale.status, "WARN")
        self.assertIn("Regenerate the voiceover", stale.fix)
        fast = [{"start": i, "end": i + 0.5, "text": "a very long subtitle line that nobody can read"} for i in range(5)]
        self.assertIn("too fast", check_subtitle_accuracy("", fast).details)
        self.assertEqual(check_subtitle_accuracy("x", []).status, "FAIL")

    def test_scene_variety(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        a = tmp / "a.png"
        Image.new("RGB", (64, 64), (200, 30, 30)).save(a)
        b = tmp / "b.png"  # visually identical to a, different file
        Image.new("RGB", (64, 64), (200, 30, 30)).save(b)
        scenes = [
            {"scene_number": 1, "asset_path": str(a), "provider": "pexels", "duration_sec": 4,
             "narration": "Python automation saves students two hours every single day"},
            {"scene_number": 2, "asset_path": str(b), "provider": "studio_card", "duration_sec": 9,
             "narration": "Python automation saves students two hours every single day"},
            {"scene_number": 3, "asset_path": str(a), "provider": "studio_card", "duration_sec": 3, "narration": "Bye"},
        ]
        results = dict(check_scene_variety(scenes, is_short=True))
        self.assertEqual(results["Repeated Scenes"].status, "WARN")
        self.assertIn("same picture", results["Repeated Scenes"].details)
        self.assertIn("same line", results["Repeated Scenes"].details)
        self.assertEqual(results["Real Visuals"].status, "WARN")  # 2 of 3 are text slides
        self.assertEqual(results["Scene Pacing"].status, "WARN")  # 9 s still in a Short

    def test_thumbnail_quality(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        good = tmp / "good.png"
        img = Image.new("RGB", (1280, 720), (240, 200, 40))
        for x in range(0, 1280, 160):
            img.paste((20, 20, 60), (x, 0, x + 80, 720))
        img.save(good)
        self.assertEqual(check_thumbnail_quality(str(good), "5 AI TOOLS").status, "PASS")
        dark = tmp / "dark.png"
        Image.new("RGB", (800, 600), (5, 5, 5)).save(dark)
        res = check_thumbnail_quality(str(dark), "one two three four five six")
        self.assertEqual(res.status, "WARN")
        for part in ("not 16:9", "dark", "6 words"):
            self.assertIn(part, res.details)
        with patch("services.caption_service.can_draw_devanagari", return_value=False):
            self.assertEqual(check_thumbnail_quality(str(good), "पैसे बचाओ").status, "FAIL")
        self.assertEqual(check_thumbnail_quality(str(tmp / "missing.png")).status, "FAIL")

    def test_hashtag_relevance(self) -> None:
        context = "Python Automation for Students. AI tools se PDF rename karo."
        self.assertEqual(irrelevant_hashtags("#Python #AITools #Shorts #Hinglish #PythonAutomation", context), [])
        self.assertEqual(irrelevant_hashtags("#Python #Cricket #Bollywood", context), ["#Cricket", "#Bollywood"])
        self.assertEqual(check_hashtag_relevance("#Cricket", context).status, "WARN")
        self.assertEqual(check_hashtag_relevance("", context).status, "WARN")

    def test_av_sync_unreadable_file_is_skipped(self) -> None:
        tmp = Path(tempfile.mkdtemp()) / "x.mp4"
        tmp.write_bytes(b"not a video")
        self.assertIsNone(check_av_sync(str(tmp)))


class TestSEOExtras(unittest.TestCase):
    def test_local_package_has_keywords_pinned_comment_and_thumbnail_text(self) -> None:
        pkg = generate_local_seo_package(_idea())
        self.assertTrue(pkg.keywords)
        self.assertIn("Comment", pkg.pinned_comment)
        self.assertTrue(pkg.thumbnail_text)
        self.assertNotIn("#YouTubeIndia", pkg.hashtags)
        self.assertIn("#Hinglish", pkg.hashtags)
        eng = generate_local_seo_package(_idea(content_language="English", script_format="Long-form (5-10m)"))
        self.assertNotIn("#Hinglish", eng.hashtags)
        self.assertNotIn("(Hinglish)", " ".join(eng.title_suggestions))
        self.assertTrue(eng.description.startswith("In this video"))
        hindi = generate_local_seo_package(_idea(content_language="Hindi"))
        self.assertIn("कमेंट", hindi.pinned_comment)

    def test_ai_package_drops_off_topic_hashtags_links_and_hindi_thumbnail_text(self) -> None:
        with patch("services.caption_service.can_draw_devanagari", return_value=False):
            pkg = generate_ai_seo_package(load_config(), _idea(), provider_instance=_SEOStub())
        self.assertNotIn("#Cricket", pkg.hashtags)
        self.assertNotIn("#viral", pkg.hashtags)
        self.assertIn("#PythonAutomation", pkg.hashtags)
        self.assertIn("#Shorts", pkg.hashtags)
        self.assertNotIn("http", pkg.pinned_comment)  # links replaced by a safe question
        self.assertEqual(pkg.thumbnail_text, "2 SAVE")  # Devanagari removed
        self.assertTrue(pkg.keywords.startswith("python automation"))


class TestDBAndAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "p4.db"
        db.init_db(self.db_path)
        self.config = dataclasses.replace(load_config(), db_path=self.db_path, content_dir=self.tmp / "content",
                                          drafts_dir=self.tmp / "drafts", thumbnails_dir=self.tmp / "thumbs")

    def tearDown(self) -> None:
        reset_logging()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_new_seo_fields_saved_and_kept(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Python Automation for Students", category="Coding")
        pkg = generate_local_seo_package(db.get_video_idea(self.db_path, idea_id))
        ok, msg = save_seo_package(self.db_path, idea_id, pkg.selected_title, pkg.description, pkg.tags,
                                   pkg.hashtags, pkg.chapters, **seo_extras(pkg))
        self.assertTrue(ok, msg)
        idea = db.get_video_idea(self.db_path, idea_id)
        self.assertEqual(idea["seo_pinned_comment"], pkg.pinned_comment)
        self.assertEqual(idea["seo_thumbnail_text"], pkg.thumbnail_text)
        # Saving without the new fields keeps them.
        save_seo_package(self.db_path, idea_id, "New title here", pkg.description, pkg.tags, pkg.hashtags)
        self.assertEqual(db.get_video_idea(self.db_path, idea_id)["seo_keywords"], pkg.keywords)

    def test_thumbnail_uses_seo_text_and_guards_hindi(self) -> None:
        brand = load_brand_profile(self.db_path)
        concepts = generate_local_thumbnail_concepts(_idea(seo_thumbnail_text="2 HOURS SAVED"), brand)
        self.assertEqual(concepts[0]["headline_text"], "2 HOURS SAVED")
        with patch("services.caption_service.can_draw_devanagari", return_value=False):
            self.assertEqual(drawable_hook("पैसे SAVE करो"), "SAVE")
            hindi = generate_local_thumbnail_concepts(_idea(title="पैसे कैसे बचाएं", category="Finance"), brand)
            self.assertEqual(hindi[0]["headline_text"], "FINANCE")
            with self.assertRaises(StudioError):
                compose_thumbnail_image(self.tmp / "t.png", "16:9 Long-form", "पैसे बचाओ", "", "", "Brand")

    def test_audit_blocked_score_capped_with_recommendations(self) -> None:
        idea_id = db.create_video_idea(self.db_path, title="Python Automation for Students", category="Coding",
                                       target_format="Shorts (30-60s)")
        res = run_quality_audit(self.config, idea_id, save_to_db=True)
        self.assertEqual(res.overall_status, "failed")
        self.assertLessEqual(res.score, 59.0)
        self.assertTrue(any(r.startswith("Rendered Video MP4:") for r in res.recommendations))
        self.assertIn("Approvals", res.category_scores)
        saved = db.get_latest_quality_report(self.db_path, idea_id)
        self.assertEqual(saved["optimization_payload"]["recommendations"], res.recommendations)
        self.assertIn("categories", saved["readiness_breakdown"])
        self.assertTrue(all("How to fix" in c for c in saved["checks"]))


if __name__ == "__main__":
    unittest.main()
