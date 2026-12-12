"""Tests for the Impact thumbnail layout, background choice, and title scoring."""

from __future__ import annotations

import re
import tempfile
import unittest
from dataclasses import fields
from pathlib import Path

from PIL import Image

from services.seo_service import SEOPackage, rank_titles, score_title
from services.thumbnail_service import (
    compose_thumbnail_image,
    normalize_thumbnail_format,
    pick_thumbnail_background,
    short_hook_from_title,
)


class TestThumbnailHooks(unittest.TestCase):
    def test_vs_titles_keep_both_sides(self) -> None:
        self.assertEqual(short_hook_from_title("Speech Tech Evolution: 1982 DOS vs 2024 AI"), "1982 DOS VS 2024 AI")

    def test_plain_title_is_three_words(self) -> None:
        self.assertEqual(short_hook_from_title("5 AI Tools Every College Student Should Use"), "5 AI TOOLS")

    def test_empty_title_has_fallback(self) -> None:
        self.assertEqual(short_hook_from_title(""), "WATCH THIS")


class TestThumbnailBackground(unittest.TestCase):
    def test_text_cards_are_never_used(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            card = Path(tmp) / "scene_1_card.png"
            photo = Path(tmp) / "photo.jpg"
            Image.new("RGB", (10, 10)).save(card)
            Image.new("RGB", (10, 10)).save(photo)
            idea = {
                "media_assets": [
                    {"asset_type": "image", "file_path": str(card), "license_source": ""},
                    {"asset_type": "image", "file_path": str(Path(tmp) / "x.png"),
                     "license_source": "Studio Pillow Scene Card (Offline/Fallback)"},
                    {"asset_type": "image", "file_path": str(photo), "license_source": "Pexels"},
                ]
            }
            self.assertEqual(pick_thumbnail_background(idea), str(photo))

    def test_only_cards_means_no_background(self) -> None:
        idea = {"media_assets": [{"asset_type": "image", "file_path": "a.png", "provider": "studio_card"}]}
        self.assertIsNone(pick_thumbnail_background(idea))


class TestImpactLayout(unittest.TestCase):
    def test_shorts_cover_alias_renders_vertical(self) -> None:
        self.assertEqual(normalize_thumbnail_format("9:16 Shorts Cover"), "9:16 Shorts")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "t.png"
            size = compose_thumbnail_image(out, "9:16 Shorts Cover", "5 AI TOOLS", "", "AI", "Brand")
            self.assertEqual(size, (1080, 1920))
            with Image.open(out) as img:
                self.assertEqual(img.size, (1080, 1920))

    def test_long_form_with_photo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bg = Path(tmp) / "bg.jpg"
            Image.new("RGB", (800, 600), (200, 30, 30)).save(bg)
            out = Path(tmp) / "t.png"
            size = compose_thumbnail_image(
                out, "16:9 Long-form", "AI BOOM VS RAILWAY MANIA", "BUBBLE?", "BUSINESS", "Brand",
                bg_asset_path=str(bg), highlight_word="MANIA",
            )
            self.assertEqual(size, (1280, 720))


class TestTitleScoring(unittest.TestCase):
    def test_clickbait_scores_low(self) -> None:
        good = score_title("Is AI a Bubble? What 1840s Railway Mania Teaches Us", "bubble")
        bad = score_title("YOU WON'T BELIEVE THIS AI BUBBLE SECRET!!", "bubble")
        self.assertGreater(good.score, bad.score + 30)

    def test_too_long_for_shorts_is_penalised(self) -> None:
        long_title = "A very long Shorts title that keeps going and going past what a phone can show"
        self.assertLess(score_title(long_title, is_short=True).score, score_title("5 AI Tools for College", is_short=True).score)

    def test_rank_puts_best_first_and_dedupes(self) -> None:
        ranked = rank_titles(["The AI Bubble Explained", "Is AI a Bubble? 5 Lessons from 1840s Railway Mania",
                              "The AI Bubble Explained"])
        self.assertEqual(len(ranked), 2)
        self.assertTrue(ranked[0].title.startswith("Is AI a Bubble"))


class TestWorkspaceUsesRealFields(unittest.TestCase):
    def test_seo_step_only_reads_existing_package_fields(self) -> None:
        src = Path("ui/pages/workspace/step_seo.py").read_text(encoding="utf-8")
        used = set(re.findall(r"\bpkg\.([a-z_]+)", src))
        known = {f.name for f in fields(SEOPackage)}
        self.assertTrue(used, "expected step_seo to use the SEO package")
        self.assertEqual(used - known, set())


if __name__ == "__main__":
    unittest.main()
