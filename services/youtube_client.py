"""Resilient HTTP client for YouTube Data & Analytics APIs (quota, retries, redacted logs)."""

from __future__ import annotations

import random
import time
from typing import Any
from urllib.parse import urlparse

import requests

from config.settings import AppConfig
from core.exceptions import YouTubeAPIError, YouTubeAuthError, YouTubeQuotaError
from core.logger import get_logger
from services.youtube_auth import get_valid_access_token, load_tokens, refresh_access_token

logger = get_logger("youtube_client")

_QUOTA_REASONS = frozenset(
    {
        "quotaExceeded",
        "dailyLimitExceeded",
        "dailyLimitExceededUnreg",
        "uploadLimitExceeded",
    }
)
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


def _sanitize_url(url: str) -> str:
    """Strip query string so no API keys or tokens ever appear in logs."""
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _extract_google_error(resp: requests.Response) -> tuple[str, str]:
    """Return (reason, message) from a Google API JSON error response."""
    try:
        payload = resp.json()
        err = payload.get("error") or {}
        message = str(err.get("message") or resp.text[:300]).strip()
        errors = err.get("errors") or []
        reason = str(errors[0].get("reason") or "") if errors and isinstance(errors[0], dict) else ""
        return reason, message
    except (ValueError, AttributeError):
        return "", resp.text[:300].strip()


def execute_youtube_request(
    config: AppConfig,
    method: str,
    url: str,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 30,
    max_retries: int = 3,
    allow_308: bool = False,
    access_token_override: str | None = None,
) -> requests.Response:
    """Execute an authenticated YouTube API request with retries, quota handling, and safe logging."""
    clean_url = _sanitize_url(url)
    token = access_token_override or get_valid_access_token(config)
    refreshed_once = False

    for attempt in range(max_retries + 1):
        req_headers = dict(headers or {})
        req_headers["Authorization"] = f"Bearer {token}"

        start_ts = time.monotonic()
        try:
            resp = requests.request(
                method=method.upper(),
                url=url,
                params=params,
                json=json_body,
                data=data,
                headers=req_headers,
                timeout=timeout,
            )
        except (requests.ConnectionError, requests.Timeout) as exc:
            elapsed_ms = int((time.monotonic() - start_ts) * 1000)
            logger.warning(
                "YouTube API transient network error",
                extra={
                    "context": {
                        "method": method.upper(),
                        "endpoint": clean_url,
                        "attempt": attempt + 1,
                        "elapsed_ms": elapsed_ms,
                    }
                },
            )
            if attempt < max_retries:
                backoff = (2**attempt) + random.uniform(0.1, 0.5)
                time.sleep(backoff)
                continue
            raise YouTubeAPIError(f"Network failure calling YouTube API ({clean_url}): {exc}") from exc
        except requests.RequestException as exc:
            raise YouTubeAPIError(f"Request error calling YouTube API ({clean_url}): {exc}") from exc

        elapsed_ms = int((time.monotonic() - start_ts) * 1000)
        logger.info(
            "YouTube API call completed",
            extra={
                "context": {
                    "method": method.upper(),
                    "endpoint": clean_url,
                    "status_code": resp.status_code,
                    "attempt": attempt + 1,
                    "elapsed_ms": elapsed_ms,
                }
            },
        )

        if resp.status_code in (200, 201, 204) or (allow_308 and resp.status_code == 308):
            return resp

        if resp.status_code == 401 and not refreshed_once and access_token_override is None:
            refreshed_once = True
            stored = load_tokens(config)
            if stored:
                updated = refresh_access_token(config, stored)
                token = str(updated["access_token"])
                continue
            raise YouTubeAuthError("YouTube OAuth token expired or revoked. Re-authenticate.")

        reason, message = _extract_google_error(resp)
        if resp.status_code == 403 and reason in _QUOTA_REASONS:
            raise YouTubeQuotaError(f"YouTube API quota exceeded ({reason}): {message}")

        if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < max_retries:
            backoff = (2**attempt) + random.uniform(0.1, 0.6)
            time.sleep(backoff)
            continue

        raise YouTubeAPIError(
            f"YouTube API error {resp.status_code} ({reason or 'apiError'}): {message}"
        )

    raise YouTubeAPIError(f"YouTube API call exhausted retries: {clean_url}")
