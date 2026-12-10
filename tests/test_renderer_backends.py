"""Unit tests for multi-backend renderer probing, fallbacks, Test Render, and Export Package."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from config.settings import AppConfig, load_config, validate_config
from core import database as db
from services.asset_service import save_uploaded_authorized_asset
from services.capability_service import get_ffmpeg_status
from services.renderer_backends import (
    _LAST_PROBE_CACHE,
    BLOCKED_UI_CLI_MESSAGE,
    probe_all_renderer_backends,
    probe_renderer_backends,
    windows_to_wsl_path,
)
from services.video_production_service import (
    build_ffmpeg_render_command,
    build_timeline_plan,
    create_render_export_package,
    render_video_artifact,
    run_test_render,
)


def _winerror_4551() -> OSError:
    err = PermissionError(13, "An Application Control policy has blocked this file")
    err.winerror = 4551  # type: ignore[attr-defined]
    return err


def _fake_completed(returncode: int = 0, stdout: str = "ffmpeg version 7.0", stderr: str = ""):
    proc = MagicMock()
    proc.returncode = returncode
    proc.stdout = stdout
    proc.stderr = stderr
    return proc


class TestRendererBackends(unittest.TestCase):
    """Verify WDAC-safe probing, backend fallback order, WSL mapping, Test Render, and export package."""

    def setUp(self) -> None:
        _LAST_PROBE_CACHE.clear()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.db_path = self.tmp / "rb_test.db"
        db.init_db(self.db_path)

        self.fake_ffmpeg = self.tmp / "ffmpeg.exe"
        self.fake_ffmpeg.write_bytes(b"stub")

        base_cfg = load_config()
        self.config: AppConfig = type(base_cfg)(
            **{
                **base_cfg.__dict__,
                "db_path": self.db_path,
                "logs_dir": self.tmp / "logs",
                "content_dir": self.tmp / "content",
                "audio_dir": self.tmp / "content" / "audio",
                "subtitles_dir": self.tmp / "content" / "subtitles",
                "assets_dir": self.tmp / "content" / "assets",
                "thumbnails_dir": self.tmp / "content" / "thumbnails",
                "previews_dir": self.tmp / "content" / "previews",
                "drafts_dir": self.tmp / "content" / "drafts",
                "ffmpeg_enabled": True,
                "ffmpeg_path": str(self.fake_ffmpeg),
                "render_backend": "auto",
            }
        )
        for folder in (
            self.config.logs_dir,
            self.config.audio_dir,
            self.config.subtitles_dir,
            self.config.assets_dir,
            self.config.thumbnails_dir,
            self.config.previews_dir,
            self.config.drafts_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

        self.idea_id = db.create_video_idea(self.db_path, title="Backend Fallback Demo")
        db.upsert_script(
            self.db_path,
            idea_id=self.idea_id,
            title="Backend Fallback Demo",
            content="Hook line.\nScene body narration.",
            word_count=6,
            format_type="Shorts (30-60s)",
            scenes_json=json.dumps(
                [{"scene_number": 1, "narration": "Scene one narration.", "visuals": "Abstract tech card"}]
            ),
        )
        mp3_path = self.config.audio_dir / "demo.mp3"
        mp3_path.write_bytes(b"ID3demo-mp3-data")
        srt_path = self.config.subtitles_dir / "demo.srt"
        srt_path.write_text("1\n00:00:00,000 --> 00:00:04,000\nScene one subtitle.\n", encoding="utf-8")
        db.upsert_voiceover(
            self.db_path,
            idea_id=self.idea_id,
            audio_path=str(mp3_path),
            subtitle_path=str(srt_path),
            duration_seconds=32.0,
            status="Generated (MP3 + SRT)",
        )
        png_path = self.tmp / "scene_card.png"
        Image.new("RGB", (720, 1280), (30, 60, 110)).save(png_path)
        save_uploaded_authorized_asset(
            config=self.config,
            idea_id=self.idea_id,
            filename="scene_1.png",
            raw_bytes=png_path.read_bytes(),
            asset_type="image",
            license_status="Original Creation",
            scene_number=1,
        )

    def tearDown(self) -> None:
        _LAST_PROBE_CACHE.clear()
        url = db.get_database_url(self.db_path)
        engine = db._ENGINE_CACHE.pop(url, None)
        db._SESSION_CACHE.pop(url, None)
        if engine is not None:
            engine.dispose()
        self.tmpdir.cleanup()

    def test_windows_to_wsl_path_translation_and_command(self) -> None:
        self.assertEqual(
            windows_to_wsl_path(r"C:\Users\kashy\OneDrive\video.mp4"),
            "/mnt/c/Users/kashy/OneDrive/video.mp4",
        )
        self.assertEqual(
            windows_to_wsl_path("D:/Media/Subtitles/clip.srt"),
            "/mnt/d/Media/Subtitles/clip.srt",
        )
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None
        timeline = build_timeline_plan(idea, aspect_ratio="9:16", resolution="720x1280")
        cmd = build_ffmpeg_render_command(
            "ffmpeg",
            timeline,
            self.config.drafts_dir / "out.mp4",
            preview_only=False,
            wsl_mode=True,
        )
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertTrue(any(arg.startswith("/mnt/") for arg in cmd))
        self.assertTrue(cmd[-1].startswith("/mnt/"))

    def test_winerror_4551_falls_back_to_imageio(self) -> None:
        imageio_exe = self.tmp / "imageio_ffmpeg.exe"
        imageio_exe.write_bytes(b"stub")
        fake_imageio = types.SimpleNamespace(get_ffmpeg_exe=lambda: str(imageio_exe))

        def fake_run(cmd, **_kwargs):
            if str(cmd[0]) == str(self.fake_ffmpeg):
                raise _winerror_4551()
            if str(cmd[0]) == str(imageio_exe):
                return _fake_completed(0, "ffmpeg version 6.1-imageio")
            raise FileNotFoundError(cmd[0])

        with patch.dict(sys.modules, {"imageio_ffmpeg": fake_imageio}):
            with patch("services.renderer_backends.subprocess.run", side_effect=fake_run):
                summary = probe_renderer_backends(self.config, probe_execution=True)

        self.assertEqual(summary.selected_backend, "imageio")
        self.assertTrue(summary.policy_blocked)
        self.assertIn("WinError 4551", summary.plain_reason)
        self.assertEqual(summary.attempts[0].backend, "ffmpeg")
        self.assertTrue(summary.attempts[0].is_policy_blocked)
        self.assertEqual(summary.attempts[1].backend, "imageio")
        self.assertTrue(summary.attempts[1].available)

    def test_fallback_to_wsl_when_ffmpeg_and_imageio_fail(self) -> None:
        def fake_run(cmd, **_kwargs):
            if str(cmd[0]) == str(self.fake_ffmpeg):
                raise _winerror_4551()
            if "wsl" in str(cmd[0]).lower() and len(cmd) >= 2 and cmd[1] == "ffmpeg":
                return _fake_completed(0, "ffmpeg version 5.1.4-wsl")
            raise OSError("not available")

        with patch("services.renderer_backends.shutil.which", return_value="C:\\Windows\\System32\\wsl.exe"):
            with patch("services.renderer_backends._import_optional_backend", side_effect=ImportError("no pkg")):
                with patch("services.renderer_backends.subprocess.run", side_effect=fake_run):
                    summary = probe_renderer_backends(self.config, probe_execution=True)

        self.assertEqual(summary.selected_backend, "wsl")
        self.assertIn("wsl", summary.plain_reason.lower())

    def test_fallback_to_pyav_and_opencv_order(self) -> None:
        fake_av = types.SimpleNamespace(open=MagicMock(), __version__="12.0.0")
        fake_cv2 = types.SimpleNamespace(
            VideoWriter=MagicMock(),
            VideoWriter_fourcc=MagicMock(),
            __version__="4.10.0",
        )

        def fake_import(name: str):
            if name == "av":
                return fake_av
            if name == "cv2":
                return fake_cv2
            raise ImportError(f"missing {name}")

        with patch("services.renderer_backends.shutil.which", return_value=""):
            with patch("services.renderer_backends.subprocess.run", side_effect=_winerror_4551()):
                with patch("services.renderer_backends._import_optional_backend", side_effect=fake_import):
                    summary_auto = probe_all_renderer_backends(self.config)
                    summary_cv = probe_renderer_backends(self.config, probe_execution=True, backend_override="opencv")

        self.assertEqual(summary_auto.selected_backend, "pyav")
        self.assertEqual([a.backend for a in summary_auto.attempts], ["ffmpeg", "imageio", "wsl", "pyav", "opencv"])
        self.assertEqual(summary_cv.selected_backend, "opencv")
        opencv_attempt = next(a for a in summary_auto.attempts if a.backend == "opencv")
        self.assertFalse(opencv_attempt.supports_audio_muxing)
        self.assertIn("silent", opencv_attempt.status_label.lower())

    def test_all_backends_blocked_creates_export_package_without_crashing(self) -> None:
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None

        with patch("services.renderer_backends.shutil.which", return_value=""):
            with patch("services.renderer_backends.subprocess.run", side_effect=_winerror_4551()):
                with patch("services.renderer_backends._import_optional_backend", side_effect=ImportError("no optional lib")):
                    ok, msg, artifact_path = render_video_artifact(
                        config=self.config,
                        idea=idea,
                        aspect_ratio="9:16",
                        resolution="720x1280",
                        transition_style="fade",
                        preview_only=True,
                    )

        self.assertFalse(ok)
        self.assertEqual(msg, BLOCKED_UI_CLI_MESSAGE)
        self.assertIsNotNone(artifact_path)
        assert artifact_path is not None
        self.assertEqual(artifact_path, self.config.drafts_dir / f"idea_{self.idea_id}")
        self.assertTrue((artifact_path / "manifest.json").exists())
        self.assertTrue((artifact_path / "render.sh").exists())
        self.assertTrue((artifact_path / "render.bat").exists())
        self.assertTrue((artifact_path / "render_colab.py").exists())
        self.assertTrue((artifact_path / "voiceover.mp3").exists())
        self.assertTrue((artifact_path / "subtitles.srt").exists())
        self.assertTrue((artifact_path / "scenes" / "scene_01.png").exists())

        manifest = json.loads((artifact_path / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["video_id"], self.idea_id)
        self.assertEqual(len(manifest["scenes"]), 1)
        self.assertIn("WinError 4551", manifest["blocked_reason"])

        status = get_ffmpeg_status(self.config, probe_execution=False)
        self.assertFalse(status.available)
        self.assertEqual(status.status_label, "Blocked by Policy")

    def test_run_test_render_success_and_blocked_fallback(self) -> None:
        def fake_subprocess_ok(cmd, **_kwargs):
            if len(cmd) >= 2 and cmd[1] == "-version":
                return _fake_completed(0, "ffmpeg version 7.0")
            # Write dummy non-empty mp4 output at final command argument
            Path(cmd[-1]).write_bytes(b"ftypmp42test")
            return _fake_completed(0, "rendered")

        with patch("services.renderer_backends.subprocess.run", side_effect=fake_subprocess_ok):
            with patch("services.video_production_service.subprocess.run", side_effect=fake_subprocess_ok):
                ok_res = run_test_render(self.config, backend_override="ffmpeg")

        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["backend"], "ffmpeg")
        self.assertTrue(Path(ok_res["output_path"]).exists())

        with patch("services.renderer_backends.shutil.which", return_value=""):
            with patch("services.renderer_backends.subprocess.run", side_effect=_winerror_4551()):
                with patch("services.renderer_backends._import_optional_backend", side_effect=ImportError("none")):
                    blocked_res = run_test_render(self.config)

        self.assertFalse(blocked_res["ok"])
        self.assertEqual(blocked_res["message"], BLOCKED_UI_CLI_MESSAGE)
        pkg = Path(blocked_res["export_package_path"])
        self.assertTrue((pkg / "manifest.json").exists())
        self.assertTrue((pkg / "render.sh").exists())
        self.assertTrue((pkg / "render.bat").exists())
        self.assertTrue((pkg / "render_colab.py").exists())

    def test_validate_config_warns_on_invalid_render_backend(self) -> None:
        bad_cfg = type(self.config)(**{**self.config.__dict__, "render_backend": "invalid_engine"})
        warnings = validate_config(bad_cfg)
        self.assertTrue(any("RENDER_BACKEND" in w for w in warnings))

    def test_opencv_silent_render_dispatch_and_render_backend_wsl_execution(self) -> None:
        idea = db.get_video_idea(self.db_path, self.idea_id)
        assert idea is not None
        wsl_cfg = type(self.config)(**{**self.config.__dict__, "render_backend": "wsl"})

        executed_cmds: list[list[str]] = []

        def fake_wsl_run(cmd, **_kwargs):
            executed_cmds.append([str(c) for c in cmd])
            if len(cmd) >= 3 and cmd[1] == "ffmpeg" and cmd[2] == "-version":
                return _fake_completed(0, "ffmpeg version 5.1.4-wsl")
            # Simulate WSL rendering writing output to the Windows path mapped from final arg
            out_win = self.config.previews_dir / f"idea_{self.idea_id}_9x16_preview.mp4"
            out_win.write_bytes(b"ftypmp42wsl")
            return _fake_completed(0, "rendered ok")

        with patch("services.renderer_backends.shutil.which", return_value="C:\\Windows\\System32\\wsl.exe"):
            with patch("services.renderer_backends.subprocess.run", side_effect=fake_wsl_run):
                with patch("services.video_production_service.subprocess.run", side_effect=fake_wsl_run):
                    ok_wsl, msg_wsl, out_wsl = render_video_artifact(
                        config=wsl_cfg,
                        idea=idea,
                        aspect_ratio="9:16",
                        resolution="720x1280",
                        transition_style="fade",
                        preview_only=True,
                    )

        self.assertTrue(ok_wsl, msg_wsl)
        self.assertIn("wsl", msg_wsl.lower())
        self.assertTrue(out_wsl and out_wsl.exists())
        render_cmd = next(c for c in executed_cmds if "-filter_complex" in c)
        self.assertTrue("wsl" in render_cmd[0].lower())
        self.assertEqual(render_cmd[1], "ffmpeg")
        self.assertTrue(render_cmd[-1].startswith("/mnt/"))


if __name__ == "__main__":
    unittest.main()
