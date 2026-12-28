"""Layer 2 thin re-export of the shared Study-Pane curriculum validator from `codekit`."""
from __future__ import annotations

from codekit.curriculum_blocks import parse_markdown_blocks
from codekit.curriculum_html import (
    EXPLORABLE_CONTENT_FORMATS,
    EXPLORABLE_META_CSP,
    EXPLORABLE_SANDBOX_CSP,
    MAX_EXPLORABLE_HTML_BYTES,
    SAFE_SECTION_ID_RE,
    ExplorableHtmlResult,
    render_explorable_html_document,
    validate_and_extract_explorable_html,
)
from codekit.curriculum_html_author import (
    HTML_EXPLORABLE_SYSTEM_PROMPT,
    author_html_explorable_lesson,
    build_html_task_pack_markdown,
)
from codekit.curriculum_html_shell import (
    EDITORIAL_EXPLORABLE_CSS,
    assemble_explorable_html_from_spec,
    check_js_syntax,
    validate_explorable_lesson,
)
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
    "EDITORIAL_EXPLORABLE_CSS",
    "EXPLORABLE_CONTENT_FORMATS",
    "EXPLORABLE_META_CSP",
    "EXPLORABLE_SANDBOX_CSP",
    "HTML_EXPLORABLE_SYSTEM_PROMPT",
    "MAX_EXPLORABLE_HTML_BYTES",
    "REDACTED_WALKTHROUGH_MARKER",
    "SAFE_SECTION_ID_RE",
    "ExplorableHtmlResult",
    "assemble_explorable_html_from_spec",
    "author_html_explorable_lesson",
    "auto_reanchor_code_walkthroughs",
    "build_html_task_pack_markdown",
    "build_task_pack_markdown",
    "check_js_syntax",
    "detect_lesson_drift",
    "merge_updated_sections",
    "parse_markdown_blocks",
    "render_explorable_html_document",
    "sanitize_lesson_for_cloud_policy",
    "validate_and_extract_explorable_html",
    "validate_curriculum_lesson",
    "validate_explorable_lesson",
]
