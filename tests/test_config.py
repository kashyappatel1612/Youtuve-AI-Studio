"""Independent unit tests for centralized configuration."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from config.settings import load_config, validate_config


class TestConfiguration(unittest.TestCase):
    """Verify python-dotenv loading, defaults, and validation."""

    def test_load_config_from_custom_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "APP_NAME=Test Studio",
                        "APP_ENV=testing",
                        "LOG_LEVEL=DEBUG",
                        "SQLITE_DB_PATH=data/test_custom.db",
                        "FFMPEG_ENABLED=false",
                        "OPENAI_API_KEY=",
                    ]
                ),
                encoding="utf-8",
            )
            saved_env = {
                k: os.environ.pop(k, None)
                for k in (
                    "APP_NAME",
                    "APP_ENV",
                    "LOG_LEVEL",
                    "SQLITE_DB_PATH",
                    "FFMPEG_ENABLED",
                    "OPENAI_API_KEY",
                )
            }
            try:
                cfg = load_config(env_file=env_path)
                self.assertEqual(cfg.app_name, "Test Studio")
                self.assertEqual(cfg.app_env, "testing")
                self.assertEqual(cfg.log_level, "DEBUG")
                self.assertFalse(cfg.ffmpeg_enabled)
                self.assertFalse(cfg.openai_api_key_set)
                self.assertTrue(cfg.database_url.startswith("sqlite:///"))
                # The project may live in OneDrive; that warning is about the machine, not this config.
                with patch("config.settings.is_cloud_synced_path", return_value=False):
                    self.assertEqual(validate_config(cfg), [])
            finally:
                for key, val in saved_env.items():
                    if val is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = val

    def test_openai_provider_model_and_credentials_dir_from_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "AI_PROVIDER=openai",
                        "OPENAI_MODEL=gpt-4o",
                        "OPENAI_API_KEY=sk-test-placeholder",
                        "YOUTUBE_CREDENTIALS_DIR=credentials",
                        "FFMPEG_ENABLED=false",
                        "AUTOMATION_ENABLED=false",
                    ]
                ),
                encoding="utf-8",
            )
            keys = (
                "AI_PROVIDER",
                "OPENAI_MODEL",
                "OPENAI_API_KEY",
                "YOUTUBE_CREDENTIALS_DIR",
                "FFMPEG_ENABLED",
                "AUTOMATION_ENABLED",
            )
            saved_env = {k: os.environ.pop(k, None) for k in keys}
            try:
                cfg = load_config(env_file=env_path)
                self.assertEqual(cfg.ai_provider, "openai")
                self.assertEqual(cfg.openai_model, "gpt-4o")
                self.assertTrue(cfg.openai_api_key_set)
                self.assertEqual(cfg.credentials_dir.name, "credentials")
                self.assertFalse(cfg.ffmpeg_enabled)
                self.assertFalse(cfg.automation_enabled)
            finally:
                for key, val in saved_env.items():
                    if val is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = val


if __name__ == "__main__":
    unittest.main()
