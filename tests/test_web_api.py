"""Local web API: routes return real records from a temp DB, validation works, the guard blocks other sites."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from api import common, routes_core
from core import database as db


def _cfg(tmp: Path) -> SimpleNamespace:
    content = tmp / "content"
    (content / "thumbnails").mkdir(parents=True)
    (tmp / "logs").mkdir()
    cfg = SimpleNamespace(
        db_path=tmp / "studio.db",
        content_dir=content,
        base_dir=tmp,
        logs_dir=tmp / "logs",
        ffmpeg_enabled=True,
    )
    db.init_db(cfg.db_path)
    return cfg


class TestRoutes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg = _cfg(Path(self._tmp.name))
        self.patch = mock.patch.object(routes_core, "get_config", return_value=self.cfg)
        self.patch.start()

    def tearDown(self) -> None:
        self.patch.stop()
        url = db.get_database_url(self.cfg.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self._tmp.cleanup()

    def test_create_project_with_format_language_and_gate(self) -> None:
        res = routes_core.create_project(
            routes_core.NewProject(title="5 free AI tools for students", format="Shorts (30-60s)", language="English")
        )
        p = res["project"]
        self.assertEqual(p["format"], "short")
        self.assertEqual(p["language"], "English")
        self.assertEqual(p["stage"], "Topic Approval")  # sent to Gate 1
        idea = db.get_video_idea(self.cfg.db_path, p["id"])
        self.assertEqual(idea["target_format"], "Shorts (30-60s)")

    def test_create_project_rejects_bad_input(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            routes_core.create_project(routes_core.NewProject(title="Valid title", category="Cooking"))
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(routes_core.list_projects(), [])

    def test_overview_counts_come_from_the_database(self) -> None:
        empty = routes_core.overview()
        self.assertEqual(empty["counts"]["total"], 0)
        self.assertIsNone(empty["channel"])  # never sample numbers
        self.assertFalse(empty["insights"]["has_enough_data"])

        routes_core.create_project(routes_core.NewProject(title="Topic one for the studio"))
        routes_core.create_project(routes_core.NewProject(title="Topic two for the studio", submit_for_approval=False))
        ov = routes_core.overview()
        self.assertEqual(ov["counts"]["total"], 2)
        self.assertEqual(ov["counts"]["pending_approvals"], 1)
        self.assertEqual(ov["pending_approvals"][0]["gate"], "Topic Approval")
        self.assertEqual(len(ov["activity_by_day"]), 14)
        self.assertEqual(routes_core.list_projects(q="two")[0]["title"], "Topic two for the studio")

    def test_missing_project_is_404(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            routes_core.get_project(999)
        self.assertEqual(ctx.exception.status_code, 404)


class TestMediaUrls(unittest.TestCase):
    def test_only_files_inside_content_get_a_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cfg = SimpleNamespace(content_dir=tmp / "content", base_dir=tmp)
            (tmp / "content").mkdir()
            inside = tmp / "content" / "a b.png"
            inside.write_bytes(b"x")
            outside = tmp / "secret.txt"
            outside.write_text("no")
            self.assertTrue(common.media_url(cfg, inside).startswith("/api/media/a%20b.png?v="))
            self.assertIsNone(common.media_url(cfg, outside))
            self.assertIsNone(common.media_url(cfg, tmp / "content" / "missing.png"))


class TestLocalOnlyGuard(unittest.TestCase):
    def _call(self, method: str, path: str, headers: dict[str, str]) -> int:
        from starlette.applications import Starlette
        from starlette.responses import PlainTextResponse
        from starlette.routing import Route

        from api.server import LocalOnlyGuard

        async def ok(_request):  # noqa: ANN001
            return PlainTextResponse("ok")

        app = Starlette(routes=[Route("/api/x", ok, methods=["GET", "POST"])])
        app.add_middleware(LocalOnlyGuard)
        status: dict[str, int] = {}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]

        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "scheme": "http",
            "server": ("127.0.0.1", 8765),
            "client": ("127.0.0.1", 5000),
            "root_path": "",
        }
        asyncio.run(app(scope, receive, send))
        return status["code"]

    def test_guard(self) -> None:
        self.assertEqual(self._call("GET", "/api/x", {}), 200)
        self.assertEqual(self._call("GET", "/api/x", {"Origin": "https://evil.example"}), 403)
        self.assertEqual(self._call("POST", "/api/x", {"Origin": "http://127.0.0.1:8765"}), 403)  # no header
        self.assertEqual(
            self._call("POST", "/api/x", {"Origin": "http://127.0.0.1:8765", "X-Studio-Client": "web"}), 200
        )


if __name__ == "__main__":
    unittest.main()
