"""Regression tests for import_interview_notes BackgroundTask serialization result_url (fb:snap:14)."""
from __future__ import annotations

import os
from datetime import datetime, timezone

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://unit:unit@127.0.0.1:5432/interviewbuddy_unit_test",
)

from app.domains.assessment.live_tasks.state import serialize_background_task  # noqa: E402
from app.models.background_task import BackgroundTask  # noqa: E402


def _make_task(*, kind: str, status: str, result_exam_id: int | None = None) -> BackgroundTask:
    now = datetime.now(timezone.utc)
    return BackgroundTask(
        id=f"task_{kind}_{status}",
        workspace_id=1,
        kind=kind,
        status=status,
        title="面经智能导入与筛选" if kind == "import_interview_notes" else "AI 实时出卷",
        stage=status,
        progress_pct=100 if status == "completed" else 20,
        target_count=3,
        completed_count=3 if status == "completed" else 0,
        retry_round=0,
        max_retry_rounds=1,
        timeout_seconds=180,
        result_exam_id=result_exam_id,
        stages_json=[],
        thinking_log=[],
        config_json={},
        created_at=now,
        updated_at=now,
    )


def test_completed_import_interview_notes_sets_library_notes_result_url():
    completed = serialize_background_task(_make_task(kind="import_interview_notes", status="completed"))
    assert completed["result_url"] == "/library/notes"
    assert completed["result_exam_id"] is None

    for non_done in ("queued", "running", "failed", "cancelled"):
        payload = serialize_background_task(_make_task(kind="import_interview_notes", status=non_done))
        assert payload["result_url"] is None


def test_completed_ai_live_exam_still_sets_exam_result_url():
    exam_task = serialize_background_task(_make_task(kind="ai_live_exam", status="completed", result_exam_id=88))
    assert exam_task["result_url"] == "/exam/88"
