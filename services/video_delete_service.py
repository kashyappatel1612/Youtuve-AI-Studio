"""Delete a video idea everywhere: every database row that belongs to it and every file the studio made for it.

What is NOT deleted, on purpose:
- Your shared Media Library and Music Library (content/library): pictures and tracks saved there can be reused
  by other videos. Only this video's usage history is removed.
- Anything already uploaded to YouTube: deleting here never touches your channel. The summary says so.
- Files outside the studio's content folder, even if a row points at them.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import text

from config.settings import AppConfig
from core import database as db
from core.logger import get_logger
from core.models import Base

logger = get_logger(__name__)

# Rows that merely point at the video (a slot in a weekly plan) are unlinked instead of deleted.
UNLINK_TABLES = {"weekly_content_plans"}
CONTENT_SUBDIRS = ("audio", "subtitles", "thumbnails", "previews", "drafts", "assets")
PATH_COLUMNS = {
    "voiceovers": ("audio_path", "subtitle_path"),
    "media_assets": ("file_path",),
    "generated_videos": ("output_path", "preview_path", "subtitle_path"),
    "thumbnails": ("image_path",),
}


def _idea_tables() -> list[str]:
    """Tables with an idea_id column, children before parents (so foreign keys never block a delete)."""
    return [t.name for t in reversed(Base.metadata.sorted_tables) if "idea_id" in t.c and t.name != "video_ideas"]


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _files_for(config: AppConfig, idea_id: int) -> list[Path]:
    """Every file or folder the studio made for this video, inside the content folder only."""
    content = config.content_dir
    library = content / "library"
    prefix = re.compile(rf"^idea_{int(idea_id)}(_|\.|$)")  # idea_1_... never matches idea_11_...
    found: dict[str, Path] = {}
    for sub in CONTENT_SUBDIRS:
        folder = content / sub
        if not folder.is_dir():
            continue
        for item in folder.iterdir():
            if prefix.match(item.name):
                found[str(item.resolve())] = item
    with db.session_scope(config.db_path) as session:
        for table, cols in PATH_COLUMNS.items():
            for col in cols:
                for (value,) in session.execute(text(f"SELECT {col} FROM {table} WHERE idea_id = :i"), {"i": idea_id}):
                    if not value:
                        continue
                    p = Path(str(value))
                    p = p if p.is_absolute() else config.base_dir / p
                    if p.exists() and _inside(p, content) and not _inside(p, library):
                        found.setdefault(str(p.resolve()), p)
    # Drop files already covered by a folder that will be removed.
    folders = [p for p in found.values() if p.is_dir()]
    return sorted(
        (p for p in found.values() if not any(p != f and _inside(p, f) for f in folders)),
        key=lambda p: str(p),
    )


def _size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


def delete_preview(config: AppConfig, idea_id: int) -> dict[str, Any] | None:
    """What a delete would remove, without changing anything."""
    idea = db.get_video_idea(config.db_path, idea_id)
    if idea is None:
        return None
    rows: dict[str, int] = {}
    with db.session_scope(config.db_path) as session:
        for table in _idea_tables():
            n = session.execute(text(f"SELECT COUNT(*) FROM {table} WHERE idea_id = :i"), {"i": idea_id}).scalar() or 0
            if n:
                rows[table] = int(n)
        uploads = [
            str(v) for (v,) in session.execute(
                text("SELECT youtube_video_id FROM publishing_history WHERE idea_id = :i AND youtube_video_id != ''"), {"i": idea_id}
            )
        ]
    files = _files_for(config, idea_id)
    return {
        "id": idea_id,
        "title": str(idea.get("title") or ""),
        "rows": rows,
        "row_total": sum(rows.values()) + 1,
        "files": len(files),
        "bytes": sum(_size(p) for p in files),
        "youtube_ids": sorted(set(uploads)),
    }


def delete_video_everywhere(config: AppConfig, idea_id: int) -> dict[str, Any]:
    """Remove the video's rows (one transaction) and then its files. Returns what was removed."""
    preview = delete_preview(config, idea_id)
    if preview is None:
        raise LookupError(f"Video #{idea_id} not found.")
    files = _files_for(config, idea_id)
    removed_rows = 0
    with db.session_scope(config.db_path) as session:
        for table in _idea_tables():
            if table in UNLINK_TABLES:
                session.execute(text(f"UPDATE {table} SET idea_id = NULL WHERE idea_id = :i"), {"i": idea_id})
            else:
                removed_rows += session.execute(text(f"DELETE FROM {table} WHERE idea_id = :i"), {"i": idea_id}).rowcount or 0
        removed_rows += session.execute(text("DELETE FROM video_ideas WHERE id = :i"), {"i": idea_id}).rowcount or 0
    # Files go after the database commit: a file that can't be removed (open in a player) never leaves
    # a half-deleted video in the studio, only a leftover file, which is reported.
    left: list[str] = []
    removed_files = 0
    for p in files:
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink(missing_ok=True)
            removed_files += 1
        except OSError:
            left.append(str(p.relative_to(config.base_dir)) if _inside(p, config.base_dir) else p.name)
    logger.info(
        "Video deleted",
        extra={"context": {"idea_id": idea_id, "rows": removed_rows, "files": removed_files, "left": len(left)}},
    )
    return {
        "id": idea_id,
        "title": preview["title"],
        "rows": removed_rows,
        "files": removed_files,
        "bytes": preview["bytes"],
        "left_behind": left,
        "youtube_ids": preview["youtube_ids"],
    }
