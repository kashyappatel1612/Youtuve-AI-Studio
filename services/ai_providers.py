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


# Models tried, in order, when the configured Gemini model can't answer (daily free limit used up, or the
# model was retired). Each Gemini model has its own free daily allowance. GEMINI_FALLBACK_MODELS overrides
# the list (comma separated); an empty value turns fallback off.
DEFAULT_GEMINI_FALLBACK_MODELS: tuple[str, ...] = ("gemini-flash-latest", "gemini-3.5-flash-lite")
_GEMINI_UNAVAILABLE: dict[str, tuple[float, str]] = {}  # model -> (until epoch seconds, reason)
_GEMINI_DAY_FALLBACK_SEC = 6 * 3600.0
_GEMINI_RETIRED_SEC = 24 * 3600.0


def gemini_fallback_models() -> tuple[str, ...]:
    raw = os.getenv("GEMINI_FALLBACK_MODELS")
    if raw is None:
        return DEFAULT_GEMINI_FALLBACK_MODELS
    return tuple(m.strip() for m in raw.split(",") if m.strip())


def gemini_unavailable_models() -> dict[str, dict[str, Any]]:
    """Models skipped right now, with when they can be tried again and why (for status pages and messages)."""
    now = time.time()
    for model, (until, _why) in list(_GEMINI_UNAVAILABLE.items()):
        if until <= now:
            _GEMINI_UNAVAILABLE.pop(model, None)
    return {m: {"until": until, "seconds_left": int(until - now), "reason": why} for m, (until, why) in _GEMINI_UNAVAILABLE.items()}


def _parse_seconds(value: Any) -> float:
    match = re.match(r"^\s*(\d+(?:\.\d+)?)s\s*$", str(value or ""))
    return float(match.group(1)) if match else 0.0


def _gemini_quota_kind(body: dict[str, Any]) -> tuple[str, float]:
    """("day" | "minute" | "", seconds Google says to wait) for a 429 answer."""
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return "", 0.0
    ids: list[str] = []
    wait = 0.0
    for detail in error.get("details") or []:
        if not isinstance(detail, dict):
            continue
        kind = str(detail.get("@type") or "")
        if "QuotaFailure" in kind:
            ids += [str(v.get("quotaId") or "") for v in detail.get("violations") or [] if isinstance(v, dict)]
        elif "RetryInfo" in kind:
            wait = _parse_seconds(detail.get("retryDelay"))
    if any("PerDay" in q for q in ids):
        return "day", wait
    if ids or "quota" in str(error.get("message") or "").lower():
        # A long wait means a daily-type limit even when the quota id doesn't say so.
        return ("day" if wait > 600 else "minute"), wait
    return "minute", wait


def _hours(seconds: float) -> str:
    hours = seconds / 3600
    return f"about {hours:.0f} hour{'s' if round(hours) != 1 else ''}" if hours >= 1 else f"about {max(1, round(seconds / 60))} minutes"


class GeminiProvider(AIProvider):
    """Google Gemini generateContent via REST, moving to the next model when one has no quota left.

    ``model_name`` is the configured model until a call succeeds, then the model that actually answered.
    """

    def __init__(self, api_key: str, model_name: str, timeout: int = 120, fallback_models: tuple[str, ...] | None = None) -> None:
        self.provider_name = "gemini"
        self._api_key = api_key.strip()
        self.configured_model = model_name
        self.model_name = model_name
        self.timeout = timeout
        self.fallback_models = gemini_fallback_models() if fallback_models is None else fallback_models
        self.used_fallback = False

    def is_configured(self) -> tuple[bool, str]:
        if not self._api_key:
            return False, "GEMINI_API_KEY is not set in environment / .env."
        return True, f"Gemini configured (model: {self.configured_model})."

    def health_check(self) -> tuple[bool, str]:
        return self.is_configured()

    def _post(self, model: str, payload: dict[str, Any]) -> requests.Response:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": self._api_key, "Content-Type": "application/json"}
        last: Exception | None = None
        for attempt in range(3):
            try:
                return requests.post(url, headers=headers, json=payload, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = exc
                time.sleep(1.5 * (attempt + 1))
        raise AIProviderError(f"Gemini API request failed: {str(last).replace(self._api_key, '***')}")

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

        models = list(dict.fromkeys([self.configured_model, *self.fallback_models]))
        skipped = gemini_unavailable_models()
        notes: list[str] = []
        for model in models:
            if model in skipped:
                notes.append(f"{model}: {skipped[model]['reason']}")
                continue
            logger.info("Calling Gemini provider", extra={"context": {"model": model}})
            resp = None
            for attempt in range(3):
                resp = self._post(model, payload)
                if resp.status_code == 429:
                    try:
                        body = resp.json()
                    except ValueError:
                        body = {}
                    kind, wait = _gemini_quota_kind(body)
                    if kind == "day":
                        wait = wait or _GEMINI_DAY_FALLBACK_SEC
                        reason = f"free daily limit used up (resets in {_hours(wait)})"
                        _GEMINI_UNAVAILABLE[model] = (time.time() + wait, reason)
                        notes.append(f"{model}: {reason}")
                        logger.warning("Gemini model out of daily quota; trying the next model",
                                       extra={"context": {"model": model, "reset_in_sec": int(wait)}})
                        resp = None
                        break
                    if attempt < 2:
                        time.sleep(min(30.0, max(wait, 2.0 * (attempt + 1))))  # per-minute limit: wait it out
                        continue
                    notes.append(f"{model}: busy (per-minute limit)")
                    resp = None
                    break
                if resp.status_code in {500, 502, 503, 504} and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                break
            if resp is None:
                continue
            if resp.status_code == 404:
                reason = "not available to this key (retired or renamed)"
                _GEMINI_UNAVAILABLE[model] = (time.time() + _GEMINI_RETIRED_SEC, reason)
                notes.append(f"{model}: {reason}")
                logger.warning("Gemini model not found; trying the next model", extra={"context": {"model": model}})
                continue
            if resp.status_code >= 400:
                try:
                    detail = str((resp.json().get("error") or {}).get("message") or "")[:300]
                except ValueError:
                    detail = resp.text[:300]
                raise AIProviderError(f"Gemini API request failed ({resp.status_code}): {detail.replace(self._api_key, '***')}")
            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                raise AIProviderError("Gemini returned no candidates.")
            parts = candidates[0].get("content", {}).get("parts") or []
            text = "".join(part.get("text", "") for part in parts).strip()
            if not text:
                raise AIProviderError("Gemini returned empty text.")
            self.model_name = model
            self.used_fallback = model != self.configured_model
            if self.used_fallback:
                logger.info("Gemini answered with a fallback model",
                            extra={"context": {"configured": self.configured_model, "used": model}})
            return text
        raise AIProviderError(
            "Gemini can't answer right now: " + "; ".join(notes) + ". Wait for the free limit to reset, add other "
            "models to GEMINI_FALLBACK_MODELS, or turn on billing for the key's project in Google AI Studio."
        )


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
