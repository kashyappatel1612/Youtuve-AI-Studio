"""Read recent warnings and errors from logs/studio.log (secrets masked)."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path

from core.logger import redact_sensitive_text


def read_recent_log_problems(logs_dir: Path, limit: int = 15, max_lines: int = 4000) -> list[dict[str, str]]:
    """Newest WARNING/ERROR entries from logs/studio.log (secrets masked). Missing file -> empty."""
    path = Path(logs_dir) / "studio.log"
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        tail = deque(fh, maxlen=max_lines)
    out: list[dict[str, str]] = []
    for line in reversed(tail):
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        level = str(rec.get("level", ""))
        if level not in {"WARNING", "ERROR", "CRITICAL"}:
            continue
        ctx = rec.get("context") or {}
        detail = ctx.get("reason") or ctx.get("error") or ""
        out.append({
            "Time (UTC)": str(rec.get("timestamp", ""))[:19].replace("T", " "),
            "Level": level,
            "Where": str(rec.get("module", "")),
            "Message": redact_sensitive_text(f"{rec.get('message', '')}{': ' + str(detail) if detail else ''}")[:220],
        })
        if len(out) >= limit:
            break
    return out
