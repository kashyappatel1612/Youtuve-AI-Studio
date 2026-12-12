"""Phase 6: full sidebar, Overview/Quality Audit pages on real records, upload-name safety, log redaction."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import database as db
from core.logger import redact_sensitive_text
from core.validators import safe_upload_name
from ui.layout import PAGE_ALIASES, SIDEBAR_KEYS, SIDEBAR_LABELS
from ui.pages.overview import read_recent_log_problems

ROOT = Path(__file__).resolve().parents[1]


class TestNavigation(unittest.TestCase):
    def test_every_sidebar_section_has_a_page(self) -> None:
        import app

        for key in SIDEBAR_KEYS:
            self.assertIn(key, app.PAGE_REGISTRY, key)
        for alias, target in PAGE_ALIASES.items():
            self.assertIn(target, SIDEBAR_KEYS, alias)
        self.assertEqual(len(set(SIDEBAR_LABELS.values())), len(SIDEBAR_KEYS))

    def test_app_only_listens_on_this_pc(self) -> None:
        cfg = (ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8")
        self.assertIn('address = "localhost"', cfg)


class TestSafety(unittest.TestCase):
    def test_upload_names_cannot_leave_the_folder(self) -> None:
        self.assertEqual(safe_upload_name("../../evil.mp3"), "evil.mp3")
        self.assertEqual(safe_upload_name("C:\\Windows\\system.png"), "system.png")
        self.assertEqual(safe_upload_name("..."), "upload")
        self.assertEqual(safe_upload_name(None), "upload")
        self.assertNotIn(" ", safe_upload_name("my song (1).mp3"))
        self.assertLessEqual(len(safe_upload_name("a" * 300 + ".jpeg")), 80)

    def test_tokens_are_masked(self) -> None:
        text = "ya29.A0AbCdEfGhIjKlMnOpQrStUv 1//0gAbCdEfGhIjKlMnOpQr key=AIzaSyAbCdEfGhIjKlMnOpQrStUv sk-abcdefghijklmnop"
        out = redact_sensitive_text(text)
        for secret in ("A0AbCdEfGh", "0gAbCdEfGh", "SyAbCdEfGh", "abcdefghijklmnop"):
            self.assertNotIn(secret, out)

    def test_log_problems_are_newest_first_and_masked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lines = [
                {"timestamp": "2026-12-10T10:00:00Z", "level": "INFO", "module": "a", "message": "fine"},
                {"timestamp": "2026-12-10T11:00:00Z", "level": "WARNING", "module": "b", "message": "slow",
                 "context": {"reason": "retrying"}},
                {"timestamp": "2026-12-10T12:00:00Z", "level": "ERROR", "module": "c",
                 "message": "call failed https://x?key=AIzaSyAbCdEfGhIjKlMnOpQrStUv"},
            ]
            (Path(tmp) / "studio.log").write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
            rows = read_recent_log_problems(Path(tmp))
        self.assertEqual([r["Level"] for r in rows], ["ERROR", "WARNING"])
        self.assertNotIn("SyAbCdEf", rows[0]["Message"])
        self.assertIn("retrying", rows[1]["Message"])
        self.assertEqual(read_recent_log_problems(Path(tmp) / "missing"), [])


class TestPagesOnRealRecords(unittest.TestCase):
    def test_overview_and_quality_audit_pages_render(self) -> None:
        from streamlit.testing.v1 import AppTest

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ui.db"
            db.init_db(db_path)
            idea_id = db.create_video_idea(db_path, title="Phase six check", category="AI")
            db.save_quality_report(
                db_path, idea_id, overall_status="failed", score=55.0,
                checks=[{"Check": "Rendered Video MP4", "Status": "FAIL", "Details": "missing", "How to fix": "Render it"}],
                blocking_issues=["No finished MP4"],
                readiness_breakdown={"categories": {"Video": 0.0}},
                optimization_payload={"recommendations": ["Click Create video."]},
            )
            env = {"SQLITE_DB_PATH": str(db_path), "CONTENT_DIR": str(Path(tmp) / "content"), "LOGS_DIR": str(Path(tmp) / "logs")}
            pre = ("from config.settings import load_config\nfrom core import database as db\n"
                   "c=load_config()\ndb.init_db(c.db_path)\n")
            try:
                with patch.dict(os.environ, env):
                    ov = AppTest.from_string(pre + "from ui.pages import overview as m\nm.render(c)", default_timeout=60).run()
                    qa = AppTest.from_string(pre + "from ui.pages import quality_audit as m\nm.render(c)", default_timeout=60).run()
            finally:
                url = db.get_database_url(db_path)
                engine = db._ENGINE_CACHE.pop(url, None)
                db._SESSION_CACHE.pop(url, None)
                if engine is not None:
                    engine.dispose()
        self.assertFalse(ov.exception, ov.exception)
        self.assertIn("Production progress", [h.value for h in ov.subheader])
        self.assertFalse(qa.exception, qa.exception)
        page_text = " ".join(str(m.value) for m in qa.markdown)
        self.assertIn("55/100", page_text)
        self.assertIn("Click Create video.", page_text)
        self.assertIn("No finished MP4", [e.value for e in qa.error])


if __name__ == "__main__":
    unittest.main()
