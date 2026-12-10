"""Workflow stage definitions and transition rules for YouTube AI Studio."""

from __future__ import annotations

from dataclasses import dataclass

WORKFLOW_STAGES: tuple[str, ...] = (
    "Research",
    "Topic Approval",
    "Script",
    "Script Approval",
    "Voiceover",
    "Visuals",
    "Video Rendering",
    "Thumbnail",
    "SEO",
    "Final Preview",
    "Publishing Approval",
    "YouTube Upload",
    "Analytics",
)

APPROVAL_GATES: frozenset[str] = frozenset(
    {
        "Topic Approval",
        "Script Approval",
        "Publishing Approval",
    }
)

STAGE_STATUS_OPTIONS: tuple[str, ...] = (
    "Not Started",
    "In Progress",
    "Pending Approval",
    "Approved",
    "Ready",
    "Changes Requested",
    "Retrying",
    "Blocked",
    "Failed",
    "Completed",
)

LEGACY_STAGE_MAP: dict[str, str] = {
    "Topic Research": "Research",
    "Script Generation": "Script",
    "Video Production": "Video Rendering",
    "Final Approval": "Publishing Approval",
    "YouTube Publishing": "YouTube Upload",
}


@dataclass(frozen=True)
class StageMeta:
    """Metadata describing a workflow stage and its dashboard mapping."""

    name: str
    order: int
    page_name: str
    requires_approval: bool
    placeholder_label: str


STAGE_METADATA: dict[str, StageMeta] = {
    "Research": StageMeta(
        name="Research",
        order=1,
        page_name="Topic Research",
        requires_approval=False,
        placeholder_label="AI Research Agent (Ollama Default)",
    ),
    "Topic Approval": StageMeta(
        name="Topic Approval",
        order=2,
        page_name="Approval Center",
        requires_approval=True,
        placeholder_label="Human Approval Gate",
    ),
    "Script": StageMeta(
        name="Script",
        order=3,
        page_name="Script Studio",
        requires_approval=False,
        placeholder_label="Hinglish Script Agent",
    ),
    "Script Approval": StageMeta(
        name="Script Approval",
        order=4,
        page_name="Approval Center",
        requires_approval=True,
        placeholder_label="Human Approval Gate",
    ),
    "Voiceover": StageMeta(
        name="Voiceover",
        order=5,
        page_name="Voiceover Studio",
        requires_approval=False,
        placeholder_label="Edge TTS (MP3 + SRT)",
    ),
    "Visuals": StageMeta(
        name="Visuals",
        order=6,
        page_name="Video Production",
        requires_approval=False,
        placeholder_label="Authorized Visual & Audio Assets",
    ),
    "Video Rendering": StageMeta(
        name="Video Rendering",
        order=7,
        page_name="Video Production",
        requires_approval=False,
        placeholder_label="FFmpeg / Optional MoviePy (Policy Gated)",
    ),
    "Thumbnail": StageMeta(
        name="Thumbnail",
        order=8,
        page_name="Thumbnail Studio",
        requires_approval=False,
        placeholder_label="Pillow Multi-Variant Composer",
    ),
    "SEO": StageMeta(
        name="SEO",
        order=9,
        page_name="SEO Studio",
        requires_approval=False,
        placeholder_label="SEO & Chapter Generator",
    ),
    "Final Preview": StageMeta(
        name="Final Preview",
        order=10,
        page_name="Approval Center",
        requires_approval=False,
        placeholder_label="Preview Verification Before Publishing Approval",
    ),
    "Publishing Approval": StageMeta(
        name="Publishing Approval",
        order=11,
        page_name="Approval Center",
        requires_approval=True,
        placeholder_label="Mandatory Final Sign-off Gate",
    ),
    "YouTube Upload": StageMeta(
        name="YouTube Upload",
        order=12,
        page_name="YouTube Publishing",
        requires_approval=False,
        placeholder_label="Resumable OAuth 2.0 Upload (Private Default)",
    ),
    "Analytics": StageMeta(
        name="Analytics",
        order=13,
        page_name="Analytics",
        requires_approval=False,
        placeholder_label="Authorized YouTube Analytics API v2",
    ),
}


def normalize_stage_name(stage_name: str) -> str:
    """Normalize legacy stage names onto the 13-stage workflow."""
    return LEGACY_STAGE_MAP.get(stage_name, stage_name)


def get_stage_index(stage_name: str) -> int:
    """Return 0-based index of a workflow stage, or -1 if unknown."""
    normalized = normalize_stage_name(stage_name)
    try:
        return WORKFLOW_STAGES.index(normalized)
    except ValueError:
        return -1


def get_next_stage(stage_name: str) -> str | None:
    """Return the next stage in the linear pipeline, or None at the end."""
    idx = get_stage_index(stage_name)
    if idx == -1 or idx + 1 >= len(WORKFLOW_STAGES):
        return None
    return WORKFLOW_STAGES[idx + 1]


def get_previous_stage(stage_name: str) -> str | None:
    """Return the previous stage in the linear pipeline, or None at the start."""
    idx = get_stage_index(stage_name)
    if idx <= 0:
        return None
    return WORKFLOW_STAGES[idx - 1]


def get_active_approval_gates(require_script_approval: bool = True) -> frozenset[str]:
    """Return active human approval gates based on strict vs. hybrid mode."""
    if require_script_approval:
        return APPROVAL_GATES
    return frozenset({"Topic Approval", "Publishing Approval"})


def is_approval_gate(stage_name: str, require_script_approval: bool = True) -> bool:
    """Return True if the stage is an active human approval gate."""
    return normalize_stage_name(stage_name) in get_active_approval_gates(require_script_approval)


def validate_stage_transition(
    current_stage: str,
    target_stage: str,
    ffmpeg_enabled: bool,
) -> tuple[bool, str]:
    """Check whether moving from current_stage to target_stage is allowed."""
    cur = normalize_stage_name(current_stage)
    tgt = normalize_stage_name(target_stage)
    if tgt not in STAGE_METADATA:
        return False, f"Unknown target stage: {target_stage}"

    if cur == tgt:
        return True, "Stage unchanged."

    cur_idx = get_stage_index(cur)
    tgt_idx = get_stage_index(tgt)
    render_idx = get_stage_index("Video Rendering")

    # Allow backward transitions for revisions/rewinds (downstream approvals are invalidated by project_service).
    if tgt_idx < cur_idx:
        return True, f"Stage rewound to {tgt}."

    if cur_idx <= render_idx < tgt_idx and not ffmpeg_enabled:
        return (
            False,
            "Video Rendering is disabled until FFmpeg is approved under Device Guard policy.",
        )

    if cur == "Video Rendering" and tgt == "Thumbnail" and not ffmpeg_enabled:
        return (
            False,
            "Video Rendering is disabled until FFmpeg is approved under Device Guard policy.",
        )

    return True, f"Stage updated to {tgt}."
