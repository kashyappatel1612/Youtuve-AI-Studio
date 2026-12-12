"""Configurable AI provider architecture (defaulting to local Ollama)."""

from __future__ import annotations

import json
import os
import re
import time
from abc import ABC, abstractmethod
from typing import Any

import requests

from config.settings import AppConfig
from core.exceptions import AIProviderError
from core.logger import get_logger

logger = get_logger("ai_providers")

SUPPORTED_PROVIDERS: tuple[str, ...] = ("ollama", "openai", "gemini")


def parse_json_response(raw_text: str) -> dict[str, Any]:
    """Extract and parse a JSON object from raw model output."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise AIProviderError("AI provider returned an empty response.")

    # Strip ```json ... ``` markdown code fences if present.
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fenced:
        cleaned = fenced.group(1).strip()
    elif not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise AIProviderError(f"AI response was not valid JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise AIProviderError("Expected a JSON object from AI provider.")
    return parsed


_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def _post_with_retry(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int,
    label: str,
    secret: str = "",
    max_attempts: int = 3,
) -> dict[str, Any]:
    """POST JSON with shared retry rules for every cloud provider.

    Retries rate limits / overloads (429, 5xx) and network hiccups with backoff (honouring
    Retry-After), and never lets the API key appear in the error message.
    """

    def _safe(err: object) -> str:
        text_err = str(err)
        return text_err.replace(secret, "***") if secret else text_err

    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        is_last = attempt == max_attempts - 1
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code in _RETRYABLE_STATUS and not is_last:
                retry_after = 0.0
                try:
                    retry_after = float(resp.headers.get("Retry-After") or 0)
                except (TypeError, ValueError, AttributeError):
                    retry_after = 0.0
                time.sleep(min(30.0, max(retry_after, 1.5 * (attempt + 1))))
                continue
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            last_exc = exc
            if not is_last and isinstance(exc, (requests.ConnectionError, requests.Timeout)):
                time.sleep(1.5 * (attempt + 1))
                continue
            raise AIProviderError(f"{label} API request failed: {_safe(exc)}") from exc
    raise AIProviderError(f"{label} API request failed: {_safe(last_exc)}")


class AIProvider(ABC):
    """Abstract base class for pluggable local and cloud AI providers."""

    provider_name: str
    model_name: str

    @abstractmethod
    def is_configured(self) -> tuple[bool, str]:
        """Return (ready, message) indicating whether credentials/config exist."""

    @abstractmethod
    def health_check(self) -> tuple[bool, str]:
        """Verify live reachability of the provider endpoint."""

    @abstractmethod
    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.5,
    ) -> str:
        """Send a chat completion request and return generated text."""


class OllamaProvider(AIProvider):
    """Default local AI provider communicating with Ollama's HTTP REST API."""

    def __init__(self, base_url: str, model_name: str, timeout: int = 120) -> None:
        self.provider_name = "ollama"
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self.timeout = timeout

    def is_configured(self) -> tuple[bool, str]:
        if not self.base_url:
            return False, "OLLAMA_BASE_URL is empty."
        return True, f"Ollama endpoint configured at {self.base_url} (model: {self.model_name})."

    def health_check(self) -> tuple[bool, str]:
        try:
            resp = requests.get(f"{self.base_url}/api/tags", timeout=5)
            resp.raise_for_status()
            data = resp.json()
            models = [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]
            if not models:
                return True, f"Ollama reachable at {self.base_url}, but no pulled models were listed."
            if self.model_name not in models:
                return (
                    True,
                    f"Ollama reachable ({len(models)} models). Note: '{self.model_name}' not in pulled list: {', '.join(models[:5])}.",
                )
            return True, f"Ollama reachable and model '{self.model_name}' is available."
        except requests.RequestException as exc:
            return False, f"Cannot reach Ollama at {self.base_url}: {exc}"

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.5,
    ) -> str:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "stream": False,
            "options": {"temperature": temperature},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["format"] = "json"

        logger.info(
            "Calling Ollama provider",
            extra={"context": {"model": self.model_name, "json_mode": json_mode}},
        )
        try:
            resp = requests.post(
                f"{self.base_url}/api/chat",
                json=payload,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            data = resp.json()
        except requests.ConnectionError as exc:
            raise AIProviderError(
                f"Could not connect to local Ollama at {self.base_url}. "
                "Start Ollama or switch AI_PROVIDER in Settings / .env."
            ) from exc
        except requests.Timeout as exc:
            raise AIProviderError(
                f"Ollama request timed out after {self.timeout}s for model '{self.model_name}'."
            ) from exc
        except requests.RequestException as exc:
            raise AIProviderError(f"Ollama API error: {exc}") from exc

        message = data.get("message") or {}
        content = (message.get("content") or data.get("response") or "").strip()
        if not content:
            raise AIProviderError("Ollama returned an empty message.")
        return content


class OpenAIProvider(AIProvider):
    """Configurable OpenAI Chat Completions provider via REST."""

    def __init__(self, api_key: str, model_name: str, timeout: int = 120) -> None:
        self.provider_name = "openai"
        self._api_key = api_key.strip()
        self.model_name = model_name
        self.timeout = timeout

    def is_configured(self) -> tuple[bool, str]:
        if not self._api_key:
            return False, "OPENAI_API_KEY is not set in environment / .env."
        return True, f"OpenAI configured (model: {self.model_name})."

    def health_check(self) -> tuple[bool, str]:
        return self.is_configured()

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.5,
    ) -> str:
        ok, msg = self.is_configured()
        if not ok:
            raise AIProviderError(msg)

        payload: dict[str, Any] = {
            "model": self.model_name,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        logger.info("Calling OpenAI provider", extra={"context": {"model": self.model_name}})
        data = _post_with_retry(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            payload=payload,
            timeout=self.timeout,
            label="OpenAI",
            secret=self._api_key,
        )

        choices = data.get("choices") or []
        if not choices:
            raise AIProviderError("OpenAI returned no completion choices.")
        content = (choices[0].get("message", {}).get("content") or "").strip()
        if not content:
            raise AIProviderError("OpenAI returned empty content.")
        return content


class GeminiProvider(AIProvider):
    """Configurable Google Gemini generateContent provider via REST."""

    def __init__(self, api_key: str, model_name: str, timeout: int = 120) -> None:
        self.provider_name = "gemini"
        self._api_key = api_key.strip()
        self.model_name = model_name
        self.timeout = timeout

    def is_configured(self) -> tuple[bool, str]:
        if not self._api_key:
            return False, "GEMINI_API_KEY is not set in environment / .env."
        return True, f"Gemini configured (model: {self.model_name})."

    def health_check(self) -> tuple[bool, str]:
        return self.is_configured()

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.5,
    ) -> str:
        ok, msg = self.is_configured()
        if not ok:
            raise AIProviderError(msg)

        gen_config: dict[str, Any] = {"temperature": temperature}
        if json_mode:
            gen_config["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": gen_config,
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model_name}:generateContent"

        logger.info("Calling Gemini provider", extra={"context": {"model": self.model_name}})
        data = _post_with_retry(
            url,
            headers={
                "x-goog-api-key": self._api_key,
                "Content-Type": "application/json",
            },
            payload=payload,
            timeout=self.timeout,
            label="Gemini",
            secret=self._api_key,
        )

        candidates = data.get("candidates") or []
        if not candidates:
            raise AIProviderError("Gemini returned no candidates.")
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(part.get("text", "") for part in parts).strip()
        if not text:
            raise AIProviderError("Gemini returned empty text.")
        return text


def get_ai_provider(
    config: AppConfig,
    provider_override: str | None = None,
    model_override: str | None = None,
) -> AIProvider:
    """Instantiate the configured AIProvider (defaults to Ollama)."""
    provider_name = (provider_override or config.ai_provider or "ollama").strip().lower()
    if provider_name not in SUPPORTED_PROVIDERS:
        raise AIProviderError(
            f"Unsupported AI provider '{provider_name}'. Choose from {SUPPORTED_PROVIDERS}."
        )

    if provider_name == "ollama":
        return OllamaProvider(
            base_url=config.ollama_base_url,
            model_name=(model_override or config.ollama_model).strip(),
            timeout=config.ai_request_timeout,
        )
    if provider_name == "openai":
        return OpenAIProvider(
            api_key=os.getenv("OPENAI_API_KEY", ""),
            model_name=(model_override or config.openai_model).strip(),
            timeout=config.ai_request_timeout,
        )
    return GeminiProvider(
        api_key=os.getenv("GEMINI_API_KEY", ""),
        model_name=(model_override or config.gemini_model).strip(),
        timeout=config.ai_request_timeout,
    )


def generate_with_fallback(
    config: AppConfig,
    system_prompt: str,
    user_prompt: str,
    json_mode: bool = False,
    temperature: float = 0.5,
    provider_order: tuple[str, ...] | None = None,
) -> tuple[str, str, str]:
    """Try configured AI provider and fall back across other configured providers on failure.

    Returns (response_text, provider_name, model_name).
    """
    primary = (config.ai_provider or "ollama").strip().lower()
    order = provider_order or tuple(dict.fromkeys([primary, "gemini", "openai", "ollama"]))
    errors: list[str] = []

    for pname in order:
        if pname not in SUPPORTED_PROVIDERS:
            continue
        provider = get_ai_provider(config, provider_override=pname)
        configured, msg = provider.is_configured()
        if not configured:
            errors.append(f"{pname}: {msg}")
            continue
        try:
            text = provider.generate(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_mode=json_mode,
                temperature=temperature,
            )
            return text, provider.provider_name, provider.model_name
        except AIProviderError as exc:
            errors.append(f"{pname}: {exc}")
            logger.warning(
                "AI provider failed; trying fallback",
                extra={"context": {"provider": pname, "error": str(exc)}},
            )

    raise AIProviderError("All AI providers failed: " + " | ".join(errors))
