"""Thin compatibility re-export shell for Study visual block assembly."""
from __future__ import annotations

from app.ai.harness.tools import assemble_study_blocks_and_prose as _core_assemble
from app.ai.harness.tools import filter_non_visual_tools
from app.ai.harness.tools.visual_blocks import (
    _VISUAL_PRIORITY,
    _dedup_and_order_blocks,
    _normalize_block_title,
    _recover_block_summary_prose,
)


def assemble_study_blocks_and_prose(**kwargs):
    """Inject Study card validation and provenance sanitization into visual block assembly."""
    from app.domains.study.coach_contract import validate_coach_retake_card
    from app.domains.study.source_verification import sanitize_block_code_provenance

    kwargs.setdefault("validate_retake_card_fn", validate_coach_retake_card)
    kwargs.setdefault("sanitize_block_provenance_fn", sanitize_block_code_provenance)
    return _core_assemble(**kwargs)


__all__ = [
    "_VISUAL_PRIORITY", "_dedup_and_order_blocks", "_normalize_block_title",
    "_recover_block_summary_prose", "assemble_study_blocks_and_prose", "filter_non_visual_tools",
]
