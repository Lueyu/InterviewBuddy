"""测评生命周期端口（供 Worker、实时任务与随堂复测调用，由入口层显式注册适配器实现）。"""
from __future__ import annotations

from typing import Any

_ADAPTER: Any = None


def register_exam_lifecycle_adapter(adapter: Any) -> None:
    global _ADAPTER
    _ADAPTER = adapter


def has_exam_lifecycle_adapter() -> bool:
    return _ADAPTER is not None


def clear_exam_lifecycle_adapter() -> None:
    global _ADAPTER
    _ADAPTER = None


def _get_adapter() -> Any:
    if _ADAPTER is None:
        raise RuntimeError(
            "Exam lifecycle adapter is not registered; "
            "assemble exam hooks from an entrypoint (main, worker, or mcp_stdio) first."
        )
    return _ADAPTER


async def finalize_exam(session: Any, ws: Any, exam: Any, trace: Any, started_at: float) -> Any:
    return await _get_adapter().finalize_exam(session, ws, exam, trace, started_at)


async def render_exam_report(session: Any, ws: Any, exam_id: int) -> dict[str, Any]:
    return await _get_adapter().render_exam_report(session, ws, exam_id)


async def issue_live_exam(
    *, db: Any, ws_row: Any, kind: str, question_count: int, duration_minutes: int,
    idempotency_key: str | None, interview_agent: Any, preselected_live_questions: list[Any],
) -> dict[str, Any]:
    return await _get_adapter().issue_live_exam(
        db=db, ws_row=ws_row, kind=kind, question_count=question_count,
        duration_minutes=duration_minutes, idempotency_key=idempotency_key,
        interview_agent=interview_agent, preselected_live_questions=preselected_live_questions,
    )


async def get_owned_exam(session: Any, ws: Any, exam_id: int, *, lock: bool = False) -> Any:
    return await _get_adapter().get_owned_exam(session, ws, exam_id, lock=lock)


def maybe_expire_exam(exam: Any) -> bool:
    return bool(_get_adapter().maybe_expire_exam(exam))


async def expire_or_auto_submit_exam(session: Any, ws: Any, exam: Any) -> Any:
    return await _get_adapter().expire_or_auto_submit_exam(session, ws, exam)
