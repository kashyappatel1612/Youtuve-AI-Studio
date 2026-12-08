"""AI Script Agent for original Hinglish Shorts (30-60s) and Long-form (5-10m) scripts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config.settings import AppConfig
from core import database as db
from core.exceptions import AIProviderError, StudioError
from core.logger import get_logger
from core.validators import SCRIPT_FORMATS
from services.ai_providers import AIProvider, get_ai_provider, parse_json_response

logger = get_logger("script_agent")

_SCRIPT_SYSTEM_PROMPT = """You are an original YouTube Scriptwriter writing natural Hindi + English (Hinglish in Roman script).

STRICT RULES:
1. Write 100% original scripts. NEVER copy or paraphrase another creator's script.
2. Language must be natural conversational Hinglish (e.g., "Aaj hum dekhenge ki kaise...", "Iska real impact yeh hai...").
3. NEVER invent unverified statistics or fake case studies. If a research claim warning exists, explain nuances honestly.
4. Include engaging opening hook, scene-by-scene narration, concrete suggested visuals, editing instructions (cuts, text overlays, SFX, B-roll), a strong conclusion, and a natural CTA.
5. Return ONLY valid JSON matching the requested schema.
"""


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
) -> str:
    """Render structured Hinglish script sections into a readable, editable master script."""
    lines: list[str] = [
        f"# {title}",
        f"Format: {format_type} | Target Duration: {duration_target} | Language: Hinglish (Hindi + English)",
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
        lines.append(f"**Narration (Hinglish):** {narration}")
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


def generate_hinglish_script(
    config: AppConfig,
    idea: dict[str, Any],
    format_type: str = "Long-form (5-10m)",
    tone: str = "Clear, energetic, practical, zero clickbait",
    extra_instructions: str = "",
    provider_override: str | None = None,
    model_override: str | None = None,
    provider_instance: AIProvider | None = None,
) -> GeneratedScriptResult:
    """Generate an original Hinglish YouTube script for Shorts or Long-form."""
    chosen_format = format_type if format_type in SCRIPT_FORMATS else "Long-form (5-10m)"
    if chosen_format == "Shorts (30-60s)":
        duration_target = "45 seconds (30-60s)"
        scene_guidance = "3 to 4 crisp scenes totaling 90-135 spoken Hinglish words."
    else:
        duration_target = "6-8 minutes (5-10m)"
        scene_guidance = "5 to 7 detailed scenes totaling 750-1150 spoken Hinglish words."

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

    user_prompt = f"""Create an original Hinglish (Hindi + English in Roman script) YouTube script for this approved/researched topic:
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
  "opening_hook": "Scroll-stopping Hinglish opening hook (first 3-15 seconds)",
  "scenes": [
    {{
      "scene_number": 1,
      "time_range": "0:00 - 0:15",
      "narration": "Original Hinglish spoken narration...",
      "visuals": "Suggested visuals / B-roll / screen recording / diagram...",
      "editing_instructions": "Pacing, cuts, on-screen text, SFX cues..."
    }}
  ],
  "conclusion": "Strong takeaway summary in Hinglish",
  "cta": "Natural, non-pushy Hinglish CTA (subscribe/comment prompt)"
}}"""

    raw_response = provider.generate(
        system_prompt=_SCRIPT_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        json_mode=True,
        temperature=0.6,
    )
    parsed = parse_json_response(raw_response)

    opening_hook = str(parsed.get("opening_hook") or "").strip()
    scenes = parsed.get("scenes") or []
    conclusion = str(parsed.get("conclusion") or "").strip()
    cta = str(parsed.get("cta") or "").strip()
    script_title = str(parsed.get("title") or idea.get("title") or "").strip()[:150]
    parsed_duration = str(parsed.get("duration_target") or duration_target)[:40]

    if not opening_hook or not isinstance(scenes, list) or not scenes:
        raise AIProviderError("AI provider returned an incomplete script (missing hook or scenes).")

    rendered = format_script_as_text(
        title=script_title,
        format_type=chosen_format,
        duration_target=parsed_duration,
        opening_hook=opening_hook,
        scenes=scenes,
        conclusion=conclusion,
        cta=cta,
    )
    word_count = len(rendered.split())

    logger.info(
        "Script Agent generated Hinglish script",
        extra={
            "context": {
                "idea_id": idea.get("id"),
                "format": chosen_format,
                "provider": provider.provider_name,
                "model": provider.model_name,
                "scenes": len(scenes),
                "word_count": word_count,
            }
        },
    )
    return GeneratedScriptResult(
        title=script_title,
        format_type=chosen_format,
        language_style="Hinglish (Hindi + English)",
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


def save_generated_script(
    db_path: Path,
    idea_id: int,
    result: GeneratedScriptResult,
) -> tuple[bool, str]:
    """Persist an AI-generated Hinglish script into SQLite."""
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
        )
        db.log_activity(
            db_path=db_path,
            idea_id=idea_id,
            stage="Script Generation",
            action="AI Script Generated",
            details=f"{result.format_type} via {result.provider_name}:{result.model_name} ({result.word_count} words)",
        )
        return True, f"Generated and saved {result.format_type} Hinglish script to SQLite."
    except StudioError as exc:
        return False, str(exc)
