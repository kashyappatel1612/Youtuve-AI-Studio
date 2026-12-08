"""Independent tests for Pillow Thumbnail Studio and YouTube SEO Studio."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from config.settings import load_config
from core import database as db
from services.ai_providers import AIProvider
from services.asset_service import save_uploaded_authorized_asset
from services.seo_service import (
    build_chapter_timestamps,
    confirm_metadata_preview,
    generate_ai_seo_package,
    generate_local_seo_package,
    save_seo_package,
    validate_seo_quality,
)
from services.thumbnail_service import (
    create_thumbnail_variations,
    edit_and_recompose_thumbnail,
    load_brand_profile,
    save_brand_profile,
)


class _StubCreativeProvider(AIProvider):
    provider_name = "ollama"
    model_name = "stub-model"

    def is_configured(self) -> tuple[bool, str]:
        return True, "stub"

    def health_check(self) -> tuple[bool, str]:
        return True, "stub"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.5,
    ) -> str:
        if "concepts" in user_prompt:
            return json.dumps(
                {
                    "concepts": [
                        {
                            "variant_label": "Variant A - Clean Split",
                            "headline_text": "LOCAL AI WORKFLOW",
                            "subtext": "Step-by-Step Practical Setup",
                            "badge_label": "AI GUIDE",
                            "concept_notes": "Split contrast layout grounded in tutorial.",
                            "layout_style": "Bold Split",
                        },
                        {
                            "variant_label": "Variant B - Framed",
                            "headline_text": "PYTHON + SQLITE",
                            "subtext": "Runs on 4 GB RAM",
                            "badge_label": "TECH",
                            "concept_notes": "Framed highlight card.",
                            "layout_style": "Framed Card",
                        },
                    ]
                }
            )
        return json.dumps(
            {
                "title_suggestions": [
                    "Local AI Workflow Setup Using Python and SQLite",
                    "How to Run a Lightweight AI Studio on 4 GB RAM",
                    "Practical Hinglish Guide: Python + SQLite AI Pipeline",
                    "Zero-Hype Local AI Automation Architecture",
                ],
                "description": "Is video mein hum step-by-step local AI workflow architecture dekhenge.",
                "tags": "python, sqlite, local ai, hinglish tutorial, automation",
                "hashtags": "#AI #Python #Hinglish #DigitalSkills",
                "chapters": "00:00 Introduction\n01:20 SQLite Architecture\n03:45 Workflow Demo",
            }
        )


class TestThumbnailAndSEO(unittest.TestCase):
    """Verify Pillow 16:9/9:16 thumbnails, branding, selection, editing, SEO & preview."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "thumb_seo_test.db"
        db.init_db(self.db_path)

        base_cfg = load_config()
        self.config = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "assets_dir": self.tmp / "content" / "assets",
                "thumbnails_dir": self.tmp / "content" / "thumbnails",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
            }
        )
        for folder in (self.config.assets_dir, self.config.thumbnails_dir):
            folder.mkdir(parents=True, exist_ok=True)

        self.idea_id = db.create_video_idea(
            self.db_path,
            title="Local AI Workflow Using Python and SQLite",
            category="Technology",
            target_audience="Python developers and students",
            notes="Practical local workflow with zero hype.",
        )
        db.upsert_script(
            self.db_path,
            idea_id=self.idea_id,
            title="Local AI Workflow",
            content="Aaj hum dekhenge local AI workflow.",
            word_count=7,
            format_type="Long-form (5-10m)",
            scenes_json=json.dumps(
                [
                    {"scene_number": 1, "narration": "Introduction to local AI setup"},
                    {"scene_number": 2, "narration": "SQLite database architecture overview"},
                    {"scene_number": 3, "narration": "Workflow validation and takeaways"},
                ]
            ),
        )

    def tearDown(self) -> None:
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_thumbnail_1280x720_and_1080x1920_variations_selection_and_edit(self) -> None:
        save_brand_profile(self.db_path, "Tech Hinglish Lab", "Simple & Real", "Carbon & Emerald")
        brand = load_brand_profile(self.db_path)
        self.assertEqual(brand.brand_name, "Tech Hinglish Lab")

        # Register an authorized background asset for Pillow composition
        src_img = self.tmp / "bg.png"
        Image.new("RGB", (1280, 720), color=(40, 80, 120)).save(src_img)
        save_uploaded_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            filename="bg.png",
            raw_bytes=src_img.read_bytes(),
            asset_type="image",
            license_status="Original Creation",
        )

        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None

        # 16:9 Long-form (1280x720)
        ok_16x9, _, ids_16x9 = create_thumbnail_variations(
            config=self.config,
            idea=idea,
            format_type="16:9 Long-form",
            use_ai_concepts=True,
            provider_instance=_StubCreativeProvider(),
        )
        self.assertTrue(ok_16x9)
        self.assertEqual(len(ids_16x9), 2)

        thumbs = db.list_thumbnails(self.db_path, self.idea_id)
        for t in thumbs:
            with Image.open(t["image_path"]) as img:
                self.assertEqual(img.size, (1280, 720))

        # 9:16 Shorts vertical cover (1080x1920)
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None
        ok_9x16, _, ids_9x16 = create_thumbnail_variations(
            config=self.config,
            idea=idea,
            format_type="9:16 Shorts",
            use_ai_concepts=False,
        )
        self.assertTrue(ok_9x16)
        self.assertEqual(len(ids_9x16), 3)

        all_thumbs = db.list_thumbnails(self.db_path, self.idea_id)
        shorts_thumb = next(t for t in all_thumbs if t["id"] == ids_9x16[0])
        with Image.open(shorts_thumb["image_path"]) as img:
            self.assertEqual(img.size, (1080, 1920))

        # Select & edit variation
        self.assertTrue(db.select_thumbnail_variant(self.db_path, self.idea_id, shorts_thumb["id"]))
        ok_edit, _ = edit_and_recompose_thumbnail(
            config=self.config,
            thumbnail=shorts_thumb,
            variant_label="Edited Shorts Cover",
            concept_notes="Updated typography hierarchy",
            overlay_text="PYTHON ON 4GB RAM",
            subtitle_text="No Clickbait Tutorial",
            badge_label="PYTHON",
            theme_palette="Deep Slate & Cyan",
            layout_style="Editorial Gradient",
            brand_name="Tech Hinglish Lab",
        )
        self.assertTrue(ok_edit)
        refreshed = db.get_video_idea(self.db_path, self.idea_id)
        assert refreshed is not None
        self.assertEqual(refreshed["selected_thumbnail"]["variant_label"], "Edited Shorts Cover")

    def test_seo_generation_chapters_anti_clickbait_and_preview_confirmation(self) -> None:
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None

        chapters = build_chapter_timestamps(idea)
        self.assertTrue(chapters.startswith("00:00"))

        local_pkg = generate_local_seo_package(idea)
        self.assertGreaterEqual(len(local_pkg.title_suggestions), 3)
        self.assertIn("#", local_pkg.hashtags)

        ai_pkg = generate_ai_seo_package(
            config=self.config,
            idea=idea,
            provider_instance=_StubCreativeProvider(),
        )
        self.assertEqual(len(ai_pkg.title_suggestions), 4)
        self.assertIn("00:00", ai_pkg.chapters)

        # Anti-clickbait check flags sensational wording
        bad_report = validate_seo_quality(
            idea=idea,
            seo_title="100% GUARANTEED!! GET RICH OVERNIGHT SECRET!!",
            seo_description="Short",
            seo_tags="ai",
            seo_hashtags="#AI",
            seo_chapters="01:00 Wrong start",
        )
        self.assertFalse(bad_report.passed)
        self.assertGreater(len(bad_report.warnings), 0)

        # Save clean AI SEO package & confirm metadata preview
        ok_save, _ = save_seo_package(
            db_path=self.db_path,
            idea_id=self.idea_id,
            seo_title=ai_pkg.selected_title,
            seo_description=ai_pkg.description,
            seo_tags=ai_pkg.tags,
            seo_hashtags=ai_pkg.hashtags,
            seo_chapters=ai_pkg.chapters,
            title_suggestions=ai_pkg.title_suggestions,
        )
        self.assertTrue(ok_save)
        ok_confirm, _ = confirm_metadata_preview(self.db_path, self.idea_id)
        self.assertTrue(ok_confirm)

        updated = db.get_video_idea(self.db_path, self.idea_id)
        assert updated is not None
        self.assertTrue(updated["metadata_preview_approved"])
        self.assertEqual(len(updated["seo_title_options"]), 4)


if __name__ == "__main__":
    unittest.main()
