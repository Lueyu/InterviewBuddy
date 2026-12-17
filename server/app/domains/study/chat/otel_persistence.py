"""Thin compatibility wrapper for Study Chat OpenTelemetry span tree persistence."""
from __future__ import annotations

import sys

from app.ai.telemetry import persist_chat_otel_trace, record_battle_spans, record_rag_pipeline_spans
from app.ai.telemetry.chat_span_builders import _ms_int
from app.domains.study.chat.ports import StudyTraceSinkPort


def _pkg():
    return sys.modules[__package__]


async def _persist_study_chat_otel_trace(turn: dict | None, trace: dict, *, status: str) -> None:
    from app.ai.harness.loop.trajectory import persist_study_chat_trajectory_safe
    from app.ai.rag.context_cache import enrich_rag_lineage_for_trace

    await persist_chat_otel_trace(
        turn,
        trace,
        status=status,
        trace_sink=StudyTraceSinkPort(_pkg()),
        enrich_rag_lineage_fn=enrich_rag_lineage_for_trace,
        persist_trajectory_fn=persist_study_chat_trajectory_safe,
    )


__all__ = [
    "_ms_int",
    "_persist_study_chat_otel_trace",
    "record_battle_spans",
    "record_rag_pipeline_spans",
]
