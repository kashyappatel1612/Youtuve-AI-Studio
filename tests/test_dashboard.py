"""Independent Streamlit dashboard tests across all 12 pages."""

from __future__ import annotations

import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


class TestStreamlitDashboard(unittest.TestCase):
    """Verify app startup and rendering of all 12 dashboard pages."""

    def test_all_twelve_pages_render_without_exceptions(self) -> None:
        at = AppTest.from_file(APP_PATH, default_timeout=30)
        at.run()
        self.assertFalse(at.exception, msg=f"Initial render failed: {at.exception}")
        self.assertFalse(at.error, msg=f"Initial render logged UI error: {at.error}")

        radio = at.radio(key="nav_page_radio")
        options = list(radio.options)
        self.assertEqual(len(options), 12)

        for option in options:
            radio.set_value(option).run()
            self.assertFalse(at.exception, msg=f"Page '{option}' raised exception: {at.exception}")
            self.assertFalse(at.error, msg=f"Page '{option}' triggered error boundary: {at.error}")


if __name__ == "__main__":
    unittest.main()
