"""Input validation helpers for YouTube AI Studio."""

from __future__ import annotations

import json
import re
from datetime import date

from core.exceptions import ValidationError
from core.workflow import APPROVAL_GATES

VALID_APPROVAL_DECISIONS = frozenset({"Pending", "Approved", "Changes Requested", "Rejected"})
FOCUS_CATEGORIES: tuple[str, ...] = (
    "AI",
    "Technology",
    "Interesting Facts",
    "Business",
    "Digital Skills",
)
SCRIPT_FORMATS: tuple[str, ...] = (
    "Shorts (30-60s)",
    "Long-form (5-10m)",
)
AUTHORIZED_LICENSE_STATUSES: tuple[str, ...] = (
    "Original Creation",
    "Royalty-Free",
    "Creative Commons",
    "Licensed / Purchased",
    "Public Domain",
    "Authorized Permission",
)
LEGACY_LICENSE_STATUS_ALIASES: dict[str, str] = {
    "Royalty-Free Licensed": "Royalty-Free",
    "Creative Commons Attributed": "Creative Commons",
    "Authorized Stock": "Licensed / Purchased",
}
ALL_AUTHORIZED_LICENSE_STATUSES: frozenset[str] = frozenset(
    {*AUTHORIZED_LICENSE_STATUSES, *LEGACY_LICENSE_STATUS_ALIASES.keys()}
)
ASPECT_RATIOS: tuple[str, ...] = ("9:16", "16:9")
TRANSITION_STYLES: tuple[str, ...] = ("fade", "dissolve", "slideleft", "none")


def validate_non_empty_text(value: str, field_name: str, max_length: int = 200) -> str:
    """Strip and validate a required text field."""
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValidationError(f"{field_name} is required.")
    if len(cleaned) > max_length:
        raise ValidationError(f"{field_name} must be at most {max_length} characters.")
    return cleaned


def validate_optional_text(value: str | None, field_name: str, max_length: int = 5000) -> str:
    """Strip and validate an optional text field."""
    cleaned = (value or "").strip()
    if len(cleaned) > max_length:
        raise ValidationError(f"{field_name} must be at most {max_length} characters.")
    return cleaned


def validate_scheduled_date(value: str | None) -> str | None:
    """Validate optional ISO YYYY-MM-DD date string."""
    if value is None or not value.strip():
        return None
    cleaned = value.strip()
    try:
        date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(f"Scheduled date '{cleaned}' must use YYYY-MM-DD format.") from exc
    return cleaned


def validate_score(value: float | int | None, field_name: str) -> float | None:
    """Clamp/validate a topic score on the 0.0-10.0 scale."""
    if value is None:
        return None
    try:
        num = round(float(value), 2)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field_name} must be a numeric score.") from exc
    if num < 0.0 or num > 10.0:
        raise ValidationError(f"{field_name} must be between 0 and 10.")
    return num


def validate_tts_rate(rate: str) -> str:
    """Validate Edge TTS speech rate format like '+0%', '+15%', '-10%'."""
    cleaned = (rate or "+0%").strip()
    if not re.fullmatch(r"[+-](?:[0-4]?\d|50)%", cleaned):
        raise ValidationError("Speech rate must be between -50% and +50% (e.g., '+10%', '-10%', '+0%').")
    return cleaned


def validate_pronunciation_map(raw_input: str | dict[str, str] | None) -> dict[str, str]:
    """Parse and validate pronunciation replacement pairs (JSON or 'term = spoken' lines)."""
    if raw_input is None:
        return {}
    if isinstance(raw_input, dict):
        return {
            str(k).strip(): str(v).strip()
            for k, v in raw_input.items()
            if str(k).strip() and str(v).strip()
        }

    text = raw_input.strip()
    if not text:
        return {}

    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValidationError("Pronunciation JSON must be an object of key/value strings.")
            return {
                str(k).strip(): str(v).strip()
                for k, v in parsed.items()
                if str(k).strip() and str(v).strip()
            }
        except json.JSONDecodeError as exc:
            raise ValidationError(f"Invalid pronunciation JSON: {exc}") from exc

    mapping: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        sep = "=>" if "=>" in line else ("=" if "=" in line else ":")
        if sep not in line:
            raise ValidationError(
                f"Invalid pronunciation rule '{line}'. Use 'Original = Spoken Form' (one per line)."
            )
        term, replacement = line.split(sep, 1)
        if term.strip() and replacement.strip():
            mapping[term.strip()] = replacement.strip()
    return mapping


def validate_topic_idea_input(
    title: str,
    category: str = "AI",
    niche: str = "",
    target_audience: str = "",
    notes: str = "",
    scheduled_date: str | None = None,
) -> dict[str, str | None]:
    """Validate fields for creating or updating a VideoIdea."""
    cleaned_category = validate_optional_text(category, "Category", max_length=80) or "AI"
    return {
        "title": validate_non_empty_text(title, "Video title", max_length=150),
        "category": cleaned_category,
        "niche": validate_optional_text(niche, "Niche", max_length=100),
        "target_audience": validate_optional_text(target_audience, "Target audience", max_length=150),
        "notes": validate_optional_text(notes, "Research notes", max_length=4000),
        "scheduled_date": validate_scheduled_date(scheduled_date),
    }


def validate_script_input(
    content: str,
    title: str = "",
    format_type: str = "Long-form (5-10m)",
) -> dict[str, str | int]:
    """Validate script draft content and compute word count."""
    cleaned_content = validate_optional_text(content, "Script content", max_length=50000)
    cleaned_title = validate_optional_text(title, "Script title", max_length=150)
    cleaned_format = format_type if format_type in SCRIPT_FORMATS else "Long-form (5-10m)"
    word_count = len(cleaned_content.split()) if cleaned_content else 0
    return {
        "title": cleaned_title,
        "format_type": cleaned_format,
        "content": cleaned_content,
        "word_count": word_count,
    }


def validate_seo_metadata(
    seo_title: str,
    seo_description: str,
    seo_tags: str,
) -> dict[str, str]:
    """Validate YouTube SEO metadata limits."""
    return {
        "seo_title": validate_optional_text(seo_title, "SEO title", max_length=100),
        "seo_description": validate_optional_text(seo_description, "SEO description", max_length=5000),
        "seo_tags": validate_optional_text(seo_tags, "SEO tags", max_length=500),
    }


def validate_approval_input(gate_stage: str, decision: str, reviewer_notes: str = "") -> dict[str, str]:
    """Validate an approval gate decision."""
    if gate_stage not in APPROVAL_GATES:
        raise ValidationError(f"'{gate_stage}' is not a valid approval gate.")
    if decision not in VALID_APPROVAL_DECISIONS:
        raise ValidationError(f"Invalid approval decision: '{decision}'.")
    return {
        "gate_stage": gate_stage,
        "decision": decision,
        "reviewer_notes": validate_optional_text(reviewer_notes, "Reviewer notes", max_length=2000),
    }


def safe_upload_name(filename: str | None, default: str = "upload") -> str:
    """File name from a browser upload, safe to use inside our own folders.

    Drops any folder parts (so '../../x.mp3' can't escape), keeps letters, digits, '.', '-' and '_',
    and limits the length.
    """
    base = re.split(r"[\\/]", str(filename or ""))[-1]
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not cleaned:
        return default
    stem, dot, ext = cleaned.rpartition(".")
    if dot and stem:
        return f"{stem[:70]}.{ext[:8]}"
    return cleaned[:80]
