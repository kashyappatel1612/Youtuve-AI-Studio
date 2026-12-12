"""Structured JSON + console logging setup for YouTube AI Studio."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

_LOGGER_NAME = "youtube_ai_studio"
_ACTIVE_LOG_FILE: Path | None = None

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), r"\1***"),
    (re.compile(r"([?&](?:key|token|access_token|refresh_token|client_secret)=)[^&\s]+", re.IGNORECASE), r"\1***"),
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{12,}\b"), "sk-***"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{16,}\b"), "AIza***"),
    # Google OAuth access tokens and refresh tokens.
    (re.compile(r"\bya29\.[0-9A-Za-z\-_.]{16,}"), "ya29.***"),
    (re.compile(r"(?<![0-9A-Za-z])1//[0-9A-Za-z\-_]{16,}"), "1//***"),
)


def redact_sensitive_text(value: str) -> str:
    """Mask common API key and OAuth token patterns before writing logs."""
    cleaned = value or ""
    for pattern, repl in _SECRET_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def _redact_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact_sensitive_text(obj)
    if isinstance(obj, dict):
        return {k: ("***" if str(k).lower() in {"api_key", "access_token", "refresh_token", "client_secret", "authorization"} else _redact_obj(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_obj(item) for item in obj]
    return obj


class StructuredJsonFormatter(logging.Formatter):
    """Format log records as single-line structured JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "level": record.levelname,
            "logger": record.name,
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
            "message": redact_sensitive_text(record.getMessage()),
        }
        context = getattr(record, "context", None)
        if isinstance(context, dict) and context:
            payload["context"] = _redact_obj(context)
        if record.exc_info:
            payload["exception"] = redact_sensitive_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


class RedactingConsoleFormatter(logging.Formatter):
    """Human-readable console format that masks API keys and tokens like the JSON file log does."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_sensitive_text(super().format(record))


def reset_logging() -> None:
    """Flush, close, and detach all handlers from the studio logger (safe for tests/shutdown)."""
    global _ACTIVE_LOG_FILE
    logger = logging.getLogger(_LOGGER_NAME)
    for handler in list(logger.handlers):
        try:
            handler.flush()
        except Exception:  # noqa: BLE001
            pass
        try:
            handler.close()
        except Exception:  # noqa: BLE001
            pass
        logger.removeHandler(handler)
    _ACTIVE_LOG_FILE = None


def setup_logging(logs_dir: Path, level_name: str = "INFO") -> logging.Logger:
    """Configure lightweight rotating structured logging without duplicate handlers."""
    global _ACTIVE_LOG_FILE
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = (logs_dir / "studio.log").resolve()

    logger = logging.getLogger(_LOGGER_NAME)
    numeric_level = getattr(logging, level_name.upper(), logging.INFO)
    logger.setLevel(numeric_level)

    if logger.handlers and _ACTIVE_LOG_FILE == log_file:
        return logger
    if logger.handlers:
        reset_logging()

    # Structured JSON lines in rotating log file (1 MB x 3 files for 256 GB SSD).
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=1_048_576,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(StructuredJsonFormatter())
    logger.addHandler(file_handler)

    console_formatter = RedactingConsoleFormatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(numeric_level)
    stream_handler.setFormatter(console_formatter)
    logger.addHandler(stream_handler)

    logger.propagate = False
    _ACTIVE_LOG_FILE = log_file
    logger.info(
        "Structured logging initialized",
        extra={"context": {"level": level_name, "log_file": str(log_file)}},
    )
    return logger


def get_logger(module_name: str | None = None) -> logging.Logger:
    """Return the root studio logger or a child logger for a module."""
    if not module_name:
        return logging.getLogger(_LOGGER_NAME)
    return logging.getLogger(f"{_LOGGER_NAME}.{module_name}")
