"""考试路由层实现向 `app.domains.assessment.exam_hooks` 端口的动态绑定器。"""
from __future__ import annotations

from typing import Any

from app.api.v1 import exams
from app.domains.assessment.exam_hooks import register_exam_lifecycle_adapter


class _ExamLifecycleAdapter:
    async def finalize_exam(self, session: Any, ws: Any, exam: Any, trace: Any, started_at: float) -> Any:
        return await exams._finalize_exam(session, ws, exam, trace, started_at)

    async def render_exam_report(self, session: Any, ws: Any, exam_id: int) -> dict[str, Any]:
        return await exams._exam_report(session, ws, exam_id)

    async def issue_live_exam(
        self, *, db: Any, ws_row: Any, kind: str, question_count: int, duration_minutes: int,
        idempotency_key: str | None, interview_agent: Any, preselected_live_questions: list[Any],
    ) -> dict[str, Any]:
        req = exams.CreateExamReq(
            kind=kind, question_count=question_count, duration_minutes=duration_minutes,
            idempotency_key=idempotency_key, interview_agent=interview_agent,
        )
        return await exams.issue_exam(req, ws_row, db, preselected_live_questions=preselected_live_questions)

    async def get_owned_exam(self, session: Any, ws: Any, exam_id: int, *, lock: bool = False) -> Any:
        return await exams._get_own_exam(session, ws, exam_id, lock=lock)

    def maybe_expire_exam(self, exam: Any) -> bool:
        return bool(exams._maybe_expire(exam))

    async def expire_or_auto_submit_exam(self, session: Any, ws: Any, exam: Any) -> Any:
        return await exams._expire_or_auto_submit(session, ws, exam)


def register_default_exam_hooks() -> None:
    register_exam_lifecycle_adapter(_ExamLifecycleAdapter())
