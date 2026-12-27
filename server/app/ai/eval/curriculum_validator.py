"""Layer 2 thin re-export of the shared Study-Pane curriculum validator from `codekit`."""
from __future__ import annotations

from codekit.curriculum_blocks import parse_markdown_blocks
from codekit.curriculum_validator import (
    REDACTED_WALKTHROUGH_MARKER,
    auto_reanchor_code_walkthroughs,
    build_task_pack_markdown,
    detect_lesson_drift,
    merge_updated_sections,
    sanitize_lesson_for_cloud_policy,
    validate_curriculum_lesson,
)

__all__ = [
    "REDACTED_WALKTHROUGH_MARKER",
    "auto_reanchor_code_walkthroughs",
    "build_task_pack_markdown",
    "detect_lesson_drift",
    "merge_updated_sections",
    "parse_markdown_blocks",
    "sanitize_lesson_for_cloud_policy",
    "validate_curriculum_lesson",
]
