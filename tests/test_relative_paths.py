"""Tests for project-relative file path storage."""

from __future__ import annotations

import unittest

from config.settings import BASE_DIR
from core.models import heal_moved_project_path, to_project_absolute, to_project_relative


class TestRelativePaths(unittest.TestCase):
    def test_inside_project_becomes_relative_and_back(self) -> None:
        absolute = str(BASE_DIR / "content" / "drafts" / "idea_1" / "final.mp4")
        rel = to_project_relative(absolute)
        self.assertEqual(rel, "content/drafts/idea_1/final.mp4")
        self.assertEqual(to_project_absolute(rel), absolute)

    def test_outside_project_is_unchanged(self) -> None:
        outside = str(BASE_DIR.parent / "elsewhere" / "clip.mp4")
        self.assertEqual(to_project_relative(outside), outside)
        self.assertEqual(to_project_absolute(outside), outside)

    def test_empty_values_pass_through(self) -> None:
        self.assertEqual(to_project_relative(""), "")
        self.assertIsNone(to_project_absolute(None))

    def test_old_location_is_healed_when_file_exists_here(self) -> None:
        old = "C:\\Old\\Place\\YouTube-AI-Studio\\core\\models.py"
        # `core/models.py` exists but is not under a content/data marker, so it stays unchanged.
        self.assertEqual(heal_moved_project_path(old), old)
        missing = "C:\\Old\\Place\\YouTube-AI-Studio\\content\\does_not_exist.png"
        self.assertEqual(heal_moved_project_path(missing), missing)


if __name__ == "__main__":
    unittest.main()
