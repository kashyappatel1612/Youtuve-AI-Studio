"""Structured JSON + console logging setup for YouTube AI Studio."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

_LOGGER_NAME = "youtube_ai_studio"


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
            "message": record.getMessage(),
        }
        context = getattr(record, "context", None)
        if isinstance(context, dict) and context:
            payload["context"] = context
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(logs_dir: Path, level_name: str = "INFO") -> logging.Logger:
    """Configure lightweight rotating structured logging without duplicate handlers."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "studio.log"

    logger = logging.getLogger(_LOGGER_NAME)
    numeric_level = getattr(logging, level_name.upper(), logging.INFO)
    logger.setLevel(numeric_level)

    if logger.handlers:
        return logger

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

    console_formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(numeric_level)
    stream_handler.setFormatter(console_formatter)
    logger.addHandler(stream_handler)

    logger.propagate = False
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
