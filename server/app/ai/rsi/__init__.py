"""Recursive Self-Improvement (RSI) platform package."""

from app.ai.rsi.context import (
    RsiAttribution,
    bind_rsi_attribution,
    current_rsi_attribution,
    get_release_sha,
)
from app.ai.rsi.snapshots import (
    build_exam_generation_snapshot,
    build_exam_scoring_snapshot,
    build_study_chat_snapshot,
    build_voice_report_snapshot,
)

__all__ = [
    "RsiAttribution",
    "bind_rsi_attribution",
    "build_exam_generation_snapshot",
    "build_exam_scoring_snapshot",
    "build_study_chat_snapshot",
    "build_voice_report_snapshot",
    "current_rsi_attribution",
    "get_release_sha",
]
