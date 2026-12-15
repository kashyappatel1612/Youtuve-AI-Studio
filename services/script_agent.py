"""AI Script Agent for original Hinglish, Hindi or English Shorts (30-60s) and Long-form (5-10m) scripts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.exceptions import AIProviderError, StudioError
from core.languages import ContentLanguage, get_content_language, language_for_idea
from core.logger import get_logger
from core.validators import SCRIPT_FORMATS
from services.ai_providers import AIProvider, get_ai_provider, parse_json_response

logger = get_logger("script_agent")

_SCRIPT_SYSTEM_PROMPT = """You are an original YouTube Scriptwriter for Indian audiences. You write natural spoken scripts in
the language the user asks for (Hinglish, Hindi or English) and follow its writing rules exactly.

STRICT RULES:
1. Write 100% original scripts. NEVER copy or paraphrase another creator's script.
2. Narration must sound like a friend explaining something on a call, in the requested language.
3. NEVER invent unverified statistics or fake case studies. If a research claim warning exists, explain nuances honestly.
4. Include an opening hook, scene-by-scene narration, concrete suggested visuals, editing instructions (cuts, text overlays, SFX, B-roll), a strong conclusion, and a natural CTA.
5. Return ONLY valid JSON matching the requested schema.

RETENTION RULES (viewers decide in the first 2-3 seconds whether to keep watching):
- The hook's FIRST sentence must create curiosity, tension or a concrete payoff: a surprising truth, a
  common mistake, a bold but TRUE claim, or a direct question about the viewer's problem.
- NEVER open with greetings, channel intros or slow setups ("Namaste doston", "Aaj hum dekhenge",
  "Is video mein", "आज हम देखेंगे", "Welcome back", "In this video"). Start mid-action.
- Tell the viewer early what they will get by the end, then deliver it (open loop -> payoff).
- One idea per scene. Every scene must earn the next one: end scenes with a reason to keep watching.
- Short spoken sentences (under ~15 words) that sound natural when read aloud by a text-to-speech voice.
  Write numbers and symbols the way they are spoken; no emojis, hashtags, markdown or brackets in narration.
- Use concrete examples the target audience recognises from their own life.
- The CTA must be one short line, after the payoff, never before it.
- The hook is spoken first and Scene 1 is spoken right after it: Scene 1's narration must NOT repeat
  the hook; it continues from it. Never say the same sentence twice anywhere in the script.
"""

_SHORTS_EXTRA_RULES = """SHORTS RULES:
- Total spoken words must stay between 90 and 150 so the Short runs well under 60 seconds.
- The hook is ONE sentence of at most 12 words.
- No conclusion recap: deliver the payoff and end fast. The last line should flow back into the first
  line so the Short loops naturally.
- Every scene needs a visual change (new image, zoom, or on-screen text) every 2-4 seconds.
"""

_SHORTS_MAX_SPOKEN_WORDS = 170
# Long-form targets 750-1150 spoken words (about 5-8 minutes of narration). Below this the
# "5-10 minute" video comes out at 3-4 minutes, so the draft gets one expansion retry.
_LONGFORM_MIN_SPOKEN_WORDS = 600


def remove_repeated_opening(opening_hook: str, scenes: list[Any]) -> list[Any]:
    """Drop the hook (or a repeat of the previous scene's ending) from the start of each scene's narration.

    The voiceover reads hook, then Scene 1, then Scene 2...; a scene that starts with the line just before it
    would be heard twice.
    """
    from services.tts_providers import strip_leading_repeat

    out: list[Any] = []
    previous = opening_hook
    for scene in scenes:
        if not isinstance(scene, dict):
            out.append(scene)
            continue
        narration = str(scene.get("narration") or "").strip()
        cleaned = strip_leading_repeat(previous, narration)
        if cleaned != narration:
            logger.info("Removed a repeated opening from scene %s", scene.get("scene_number"))
        out.append({**scene, "narration": cleaned})
        previous = cleaned or previous
    return out


def count_spoken_words(opening_hook: str, scenes: list[dict[str, Any]], conclusion: str, cta: str) -> int:
    """Count only the words the narrator will say (not visuals, editing notes or headings)."""
    parts = [opening_hook, conclusion, cta]
    parts.extend(str(scene.get("narration", "")) for scene in scenes if isinstance(scene, dict))
    return sum(len(p.split()) for p in parts if p)


@dataclass
class GeneratedScriptResult:
    """Structured Hinglish script output from the Script Agent."""

    title: str
    format_type: str
    language_style: str
    duration_target: str
    opening_hook: str
    scenes: list[dict[str, Any]]
    conclusion: str
    cta: str
    rendered_content: str
    word_count: int
    provider_name: str
    model_name: str


def format_script_as_text(
    title: str,
    format_type: str,
    duration_target: str,
    opening_hook: str,
    scenes: list[dict[str, Any]],
    conclusion: str,
    cta: str,
    language_style: str = "Hinglish (Hindi + English)",
) -> str:
    """Render structured script sections into a readable, editable master script."""
    narration_label = get_content_language(language_style).key
    lines: list[str] = [
        f"# {title}",
        f"Format: {format_type} | Target Duration: {duration_target} | Language: {language_style}",
        "",
        "## 1. ENGAGING OPENING / HOOK",
        opening_hook.strip(),
        "",
        "## 2. SCENE-BY-SCENE NARRATION, VISUALS & EDITING",
    ]
    for idx, scene in enumerate(scenes, start=1):
        s_num = scene.get("scene_number", idx)
        t_range = scene.get("time_range", "")
        narration = str(scene.get("narration", "")).strip()
        visuals = str(scene.get("visuals", "")).strip()
        editing = str(scene.get("editing_instructions", "")).strip()
        lines.append(f"### Scene {s_num} ({t_range})" if t_range else f"### Scene {s_num}")
        lines.append(f"**Narration ({narration_label}):** {narration}")
        lines.append(f"**Suggested Visuals:** {visuals}")
        lines.append(f"**Editing Instructions:** {editing}")
        lines.append("")

    lines.extend(
        [
            "## 3. STRONG CONCLUSION",
            conclusion.strip(),
            "",
            "## 4. NATURAL CTA",
            cta.strip(),
        ]
    )
    return "\n".join(lines).strip()


def _retry_for_length(
    provider: AIProvider, user_prompt: str, parsed: dict[str, Any], instruction: str, idea_id: Any
) -> dict[str, Any]:
    """Ask once for a rewrite that fixes the length; keep the first draft if the retry fails."""
    retry_prompt = f"{user_prompt}\n\n{instruction}\nPrevious draft:\n{json.dumps(parsed, ensure_ascii=False)[:8000]}"
    try:
        retry_parsed = parse_json_response(
            provider.generate(
                system_prompt=_SCRIPT_SYSTEM_PROMPT,
                user_prompt=retry_prompt,
                json_mode=True,
                temperature=0.5,
            )
        )
        if retry_parsed.get("opening_hook") and retry_parsed.get("scenes"):
            return retry_parsed
    except AIProviderError as exc:
        logger.warning("Script length retry failed for idea %s; keeping first draft: %s", idea_id, exc)
    return parsed


def _draft_spoken_words(parsed: dict[str, Any]) -> int:
    return count_spoken_words(
        str(parsed.get("opening_hook") or ""),
        [s for s in (parsed.get("scenes") or []) if isinstance(s, dict)],
        str(parsed.get("conclusion") or ""),
        str(parsed.get("cta") or ""),
    )


def generate_script(
    config: AppConfig,
    idea: dict[str, Any],
    format_type: str = "Long-form (5-10m)",
    tone: str = "Clear, energetic, practical, zero clickbait",
    extra_instructions: str = "",
    provider_override: str | None = None,
    model_override: str | None = None,
    provider_instance: AIProvider | None = None,
    language: str | None = None,
) -> GeneratedScriptResult:
    """Generate an original YouTube script (Shorts or Long-form) in the video's language.

    ``language`` ("Hinglish", "Hindi", "English") overrides the language saved on the video.
    """
    lang: ContentLanguage = get_content_language(language) if language else language_for_idea(idea)
    chosen_format = format_type if format_type in SCRIPT_FORMATS else "Long-form (5-10m)"
    is_short = chosen_format == "Shorts (30-60s)"
    if is_short:
        duration_target = "45 seconds (30-60s)"
        scene_guidance = f"3 to 4 crisp scenes totaling 90-135 spoken {lang.key} words.\n" + _SHORTS_EXTRA_RULES
    else:
        duration_target = "6-8 minutes (5-10m)"
        scene_guidance = (
            f"5 to 7 detailed scenes totaling 750-1150 spoken {lang.key} words. Each scene's narration "
            "should be 120-180 words: explain, give a concrete example, then hand off to the next scene."
        )

    provider = provider_instance or get_ai_provider(
        config,
        provider_override=provider_override,
        model_override=model_override,
    )

    refs = idea.get("research_references") or []
    ref_summary = "\n".join(
        f"- {r.get('source_name', 'Source')}: {r.get('title', '')} ({r.get('url', '')})"
        for r in refs[:5]
    ) or "No saved external references yet — keep explanations conceptual and avoid citing unverified numbers."

    user_prompt = f"""Create an original {lang.label} YouTube script for this approved/researched topic.

LANGUAGE RULES: {lang.writing_rules}

Topic details:
- Title: {idea.get('title', '')}
- Category: {idea.get('category', 'AI')}
- Target Audience: {idea.get('target_audience', 'Indian tech and business learners')}
- Angle / Notes: {idea.get('notes', '')}
- Potentially Misleading Claims to Avoid/Clarify: {idea.get('claim_warnings', 'None noted')}
- Verified References:
{ref_summary}

Script Requirements:
- Format: {chosen_format}
- Target Duration: {duration_target}
- Pacing / Structure: {scene_guidance}
- Tone: {tone}
- Extra Creator Instructions: {extra_instructions or 'None'}

Return a single JSON object with keys:
{{
  "title": "Final video script title",
  "duration_target": "{duration_target}",
  "opening_hook": "Scroll-stopping {lang.key} hook: the very first words the viewer hears (first 2-5 seconds)",
  "scenes": [
    {{
      "scene_number": 1,
      "time_range": "0:00 - 0:15",
      "narration": "Original {lang.key} spoken narration...",
      "visuals": "Suggested visuals / B-roll / screen recording / diagram...",
      "editing_instructions": "Pacing, cuts, on-screen text, SFX cues..."
    }}
  ],
  "conclusion": "Strong takeaway summary in {lang.key}",
  "cta": "Natural, non-pushy {lang.key} CTA (subscribe/comment prompt)"
}}"""

    raw_response = provider.generate(
        system_prompt=_SCRIPT_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        json_mode=True,
        temperature=0.6,
    )
    parsed = parse_json_response(raw_response)

    draft_words = _draft_spoken_words(parsed)
    if is_short and draft_words > _SHORTS_MAX_SPOKEN_WORDS:
        # A Short that runs long loses viewers (and past 3 minutes YouTube stops treating it as a
        # Short), so ask once for a tighter rewrite instead of shipping an over-length draft.
        logger.info(
            "Shorts script too long; requesting a tighter rewrite",
            extra={"context": {"idea_id": idea.get("id"), "spoken_words": draft_words}},
        )
        parsed = _retry_for_length(
            provider,
            user_prompt,
            parsed,
            f"Your previous draft had {draft_words} spoken words, which is too long for a Short. Rewrite it "
            "with at most 140 spoken words in total. Keep the strongest hook and payoff, cut everything else.",
            idea.get("id"),
        )
    elif not is_short and draft_words < _LONGFORM_MIN_SPOKEN_WORDS:
        logger.info(
            "Long-form script too short; requesting an expanded rewrite",
            extra={"context": {"idea_id": idea.get("id"), "spoken_words": draft_words}},
        )
        parsed = _retry_for_length(
            provider,
            user_prompt,
            parsed,
            f"Your previous draft had only {draft_words} spoken words, about {max(1, draft_words // 140)} minute(s) "
            "of video, but this must be a 5-10 minute video. Rewrite it with 800-1100 spoken words: keep the "
            "hook and structure, and deepen every scene with a concrete example, a common mistake, and a "
            "practical step. Do not pad with repetition.",
            idea.get("id"),
        )

    opening_hook = str(parsed.get("opening_hook") or "").strip()
    scenes = parsed.get("scenes") or []
    conclusion = str(parsed.get("conclusion") or "").strip()
    cta = str(parsed.get("cta") or "").strip()
    script_title = str(parsed.get("title") or idea.get("title") or "").strip()[:150]
    parsed_duration = str(parsed.get("duration_target") or duration_target)[:40]

    if not opening_hook or not isinstance(scenes, list) or not scenes:
        raise AIProviderError("AI provider returned an incomplete script (missing hook or scenes).")
    scenes = remove_repeated_opening(opening_hook, scenes)

    rendered = format_script_as_text(
        title=script_title,
        format_type=chosen_format,
        duration_target=parsed_duration,
        opening_hook=opening_hook,
        scenes=scenes,
        conclusion=conclusion,
        cta=cta,
        language_style=lang.script_style,
    )
    # Spoken words only: this drives duration estimates (chapters, Shorts length checks).
    word_count = count_spoken_words(opening_hook, scenes, conclusion, cta)

    logger.info(
        "Script Agent generated script",
        extra={
            "context": {
                "idea_id": idea.get("id"),
                "format": chosen_format,
                "provider": provider.provider_name,
                "model": provider.model_name,
                "scenes": len(scenes),
                "word_count": word_count,
                "language": lang.key,
            }
        },
    )
    return GeneratedScriptResult(
        title=script_title,
        format_type=chosen_format,
        language_style=lang.script_style,
        duration_target=parsed_duration,
        opening_hook=opening_hook,
        scenes=scenes,
        conclusion=conclusion,
        cta=cta,
        rendered_content=rendered,
        word_count=word_count,
        provider_name=provider.provider_name,
        model_name=provider.model_name,
    )


def generate_hinglish_script(
    config: AppConfig,
    idea: dict[str, Any],
    format_type: str = "Long-form (5-10m)",
    tone: str = "Clear, energetic, practical, zero clickbait",
    extra_instructions: str = "",
    provider_override: str | None = None,
    model_override: str | None = None,
    provider_instance: AIProvider | None = None,
    language: str | None = None,
) -> GeneratedScriptResult:
    """Backwards-compatible name: writes the script in the video's chosen language (Hinglish by default)."""
    return generate_script(
        config,
        idea,
        format_type=format_type,
        tone=tone,
        extra_instructions=extra_instructions,
        provider_override=provider_override,
        model_override=model_override,
        provider_instance=provider_instance,
        language=language,
    )


def save_generated_script(
    db_path: Path,
    idea_id: int,
    result: GeneratedScriptResult,
    create_new_version: bool = False,
) -> tuple[bool, str]:
    """Persist an AI-generated script. With create_new_version the previous script stays in history."""
    try:
        db.upsert_script(
            db_path=db_path,
            idea_id=idea_id,
            title=result.title,
            content=result.rendered_content,
            word_count=result.word_count,
            format_type=result.format_type,
            language_style=result.language_style,
            duration_target=result.duration_target,
            opening_hook=result.opening_hook,
            scenes_json=json.dumps(result.scenes, ensure_ascii=False),
            conclusion=result.conclusion,
            cta=result.cta,
            provider_name=result.provider_name,
            model_name=result.model_name,
            status="Generated (Editable)",
            create_new_version=create_new_version,
        )
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Script Generation",
            action="AI Script Generated",
            details=f"{result.format_type} via {result.provider_name}:{result.model_name} ({result.word_count} words)",
        )
        return True, f"Generated and saved {result.format_type} {get_content_language(result.language_style).key} script."
    except StudioError as exc:
        return False, str(exc)
