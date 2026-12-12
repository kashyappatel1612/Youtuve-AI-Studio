"""Spoken-language options for videos: one place for script rules, matching voices and upload language."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ContentLanguage:
    key: str  # stored on video_ideas.content_language
    label: str  # shown in the UI
    script_style: str  # stored on scripts.language_style
    audio_language: str  # YouTube defaultAudioLanguage (BCP-47)
    voices: tuple[str, ...]  # Edge TTS voices that read this script naturally, best first
    writing_rules: str  # injected into the script prompt


CONTENT_LANGUAGES: dict[str, ContentLanguage] = {
    "Hinglish": ContentLanguage(
        key="Hinglish",
        label="Hinglish (Hindi + English, Roman letters)",
        script_style="Hinglish (Hindi + English)",
        audio_language="hi",
        voices=("en-IN-NeerjaNeural", "en-IN-PrabhatNeural"),
        writing_rules=(
            "Write natural conversational Hinglish in Roman (English) letters, the way a friend explains "
            "something on a call: Hindi sentence flow with everyday English words (AI, app, phone, job). "
            "Never write Devanagari."
        ),
    ),
    "Hindi": ContentLanguage(
        key="Hindi",
        label="Hindi (Devanagari script)",
        script_style="Hindi (Devanagari)",
        audio_language="hi",
        voices=("hi-IN-SwaraNeural", "hi-IN-MadhurNeural"),
        writing_rules=(
            "Write ALL narration, the hook, conclusion and CTA in simple spoken Hindi using Devanagari "
            "script (बोलचाल की हिंदी, not formal or Sanskritised). Common English tech words may stay as "
            "people say them, written in Devanagari (एआई, ऐप, फ़ोन). Visuals and editing notes may be in English."
        ),
    ),
    "English": ContentLanguage(
        key="English",
        label="English (simple Indian English)",
        script_style="English",
        audio_language="en",
        voices=("en-IN-NeerjaNeural", "en-IN-PrabhatNeural", "en-US-AriaNeural", "en-US-GuyNeural"),
        writing_rules=(
            "Write ALL narration in simple, clear spoken English for Indian and global viewers. No Hindi "
            "words, no idioms that need translation, short sentences."
        ),
    ),
}

DEFAULT_CONTENT_LANGUAGE = "Hinglish"
LANGUAGE_KEYS: tuple[str, ...] = tuple(CONTENT_LANGUAGES)


def normalize_content_language(value: str | None) -> str:
    """Map stored values, labels or old script styles ("Hinglish (Hindi + English)") to a language key."""
    raw = str(value or "").strip().lower()
    if not raw:
        return DEFAULT_CONTENT_LANGUAGE
    if "hinglish" in raw:
        return "Hinglish"
    if "hindi" in raw or "devanagari" in raw or raw in {"hi", "hi-in"}:
        return "Hindi"
    if "english" in raw or raw.startswith("en"):
        return "English"
    return DEFAULT_CONTENT_LANGUAGE


def get_content_language(value: str | None) -> ContentLanguage:
    return CONTENT_LANGUAGES[normalize_content_language(value)]


def language_for_idea(idea: dict) -> ContentLanguage:
    """The video's chosen language; older videos without one fall back to their script's style."""
    chosen = str(idea.get("content_language") or "").strip()
    if chosen:
        return get_content_language(chosen)
    return get_content_language(idea.get("script_language"))


def voice_fits_language(voice_name: str, language_key: str) -> bool:
    return voice_name in get_content_language(language_key).voices


def recommended_voice(language_key: str, current_voice: str = "") -> str:
    """Keep the current voice if it suits the language, else the best voice for it."""
    lang = get_content_language(language_key)
    if current_voice and current_voice in lang.voices:
        return current_voice
    return lang.voices[0]


def default_content_language(db_path: Path) -> str:
    """The channel default chosen in Settings (Hinglish when never set)."""
    from core import database as db

    return normalize_content_language(db.get_preference(db_path, "default_content_language", DEFAULT_CONTENT_LANGUAGE))
