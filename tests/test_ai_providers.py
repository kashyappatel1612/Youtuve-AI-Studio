"""Independent tests for the configurable AI provider architecture."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from config.settings import load_config
from core.exceptions import AIProviderError
from services.ai_providers import (
    GeminiProvider,
    OllamaProvider,
    OpenAIProvider,
    get_ai_provider,
    parse_json_response,
)


class TestAIProviders(unittest.TestCase):
    """Verify Ollama default provider, provider switching, and JSON parsing."""

    def test_default_provider_is_ollama(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text("APP_NAME=Test\n", encoding="utf-8")
            saved = os.environ.pop("AI_PROVIDER", None)
            try:
                cfg = load_config(env_file=env_path)
                provider = get_ai_provider(cfg)
                self.assertIsInstance(provider, OllamaProvider)
                self.assertEqual(provider.provider_name, "ollama")
            finally:
                if saved is not None:
                    os.environ["AI_PROVIDER"] = saved

    def test_configurable_provider_switching(self) -> None:
        cfg = load_config()
        self.assertIsInstance(get_ai_provider(cfg, provider_override="ollama"), OllamaProvider)
        self.assertIsInstance(get_ai_provider(cfg, provider_override="openai"), OpenAIProvider)
        self.assertIsInstance(get_ai_provider(cfg, provider_override="gemini"), GeminiProvider)
        with self.assertRaises(AIProviderError):
            get_ai_provider(cfg, provider_override="unknown_provider")

    def test_parse_json_response_strips_code_fences(self) -> None:
        raw = 'Here is the result:\n```json\n{"topics": [{"title": "Demo"}]}\n```'
        parsed = parse_json_response(raw)
        self.assertEqual(parsed["topics"][0]["title"], "Demo")

    @patch("services.ai_providers.requests.post")
    def test_ollama_provider_generate_success(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"message": {"content": '{"topics": []}'}}
        mock_resp.raise_for_status.return_value = None
        mock_post.return_value = mock_resp

        provider = OllamaProvider("http://localhost:11434", "llama3.2:3b", timeout=30)
        out = provider.generate("sys", "usr", json_mode=True)
        self.assertEqual(out, '{"topics": []}')
        mock_post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
