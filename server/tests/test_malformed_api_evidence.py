"""HTTP boundaries for rejected imports and historical non-object feedback."""

from copy import deepcopy
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.api.deps import get_workspace
from app.api.v1 import exams, memory
from app.db import get_session
from app.domains.assessment.report_scores import restore_report_scores
from app.models import Exam, ExamAnswer, ExamQuestion, MemoryItem, Question, ScoringRun


def _client(session, workspace):
    app = FastAPI()
    app.include_router(exams.router, prefix="/api/v1")
    app.include_router(memory.router, prefix="/api/v1")
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_workspace] = lambda: workspace
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_import_rejects_malformed_json_without_storing_or_echoing_content(db_session, test_workspace):
    count = select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == test_workspace.id)
    before = await db_session.scalar(count)
    async with _client(db_session, test_workspace) as api:
        for data, status in [
            (b'{"markdown":"private draft"', 422),
            (b'', 422),
            (b'\xff', 422),
            (b'{"markdown":"private draft\\ud800"}', 422),
            (b'[' * 12000, 422),
            (b'null', 400),
            (b'["private draft"]', 400),
        ]:
            response = await api.post("/api/v1/memory/import-diff", content=data, headers={"content-type": "application/json"})
            assert response.status_code == status, response.text
            assert "private draft" not in response.text
    assert await db_session.scalar(count) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("feedback", ["old comment", ["legacy"], 0, False])
async def test_historical_report_and_rescore_are_read_only_and_do_not_assert_a_grade(
    db_session, test_workspace, feedback
):
    q = Question(short_code=uuid4().hex[:19], title="Archived", workspace_id=test_workspace.id,
                 topic="architecture", qtype="open", rubric={"max_points": 5})
    answer = ExamAnswer(points=4, max_points=5, text_answer="original", verdict="PARTIAL", feedback=feedback)
    eq = ExamQuestion(order_no=1, question=q, answer=answer,
                      frozen_snapshot={"skill_key": "arch", "skill_name": "Architecture"})
    exam = Exam(kind="diagnosis", status="COMPLETED", title="Prior exam", workspace_id=test_workspace.id,
                score=80, total_points=5, gained_points=4, questions=[eq])
    db_session.add(exam)
    await db_session.commit()
    async with _client(db_session, test_workspace) as api:
        for method, action, status in [("GET", "report", 200), ("POST", "rescore", 202)]:
            response = await api.request(method, f"/api/v1/exams/{exam.id}/{action}")
            assert response.status_code == status, response.text
            report = response.json()
            assert report["score"] == 80
            original = report["questions"][0]["answer"]
            assert original["text_answer"] == "original" and original["points"] == 4
            assert original["feedback"] == {}
            assert report["skill_breakdown"][0]["percentage"] is None
            assert not report["skill_breakdown"][0]["scoring_complete"]
    await db_session.refresh(answer)
    assert answer.feedback == feedback
    assert not await db_session.scalar(select(func.count(ScoringRun.id)).where(ScoringRun.exam_id == exam.id))
    assert exams._interim_feedback(eq, {1}) == {}


@pytest.mark.parametrize("current", [True, False])
def test_archived_reports_drop_unusable_feedback_only_in_the_detached_copy(current):
    source = {
        "questions": [{"order_no": 1, "skill_key": "arch", "answer": {
            "max_points": 5, "points": 4, "verdict": "PARTIAL", "feedback": ["bad"]}}],
        "skill_breakdown": [{"skill_key": "arch", "skill_name": "Architecture", "order_nos": [1],
                             **({"percentage": 80.0, "ratio": .8} if current else {})}],
        "overall": {"strong": ["Architecture"]},
    }
    projected = deepcopy(source)
    restore_report_scores(projected)
    assert projected["questions"][0]["answer"]["feedback"] == {}
    assert projected["skill_breakdown"][0]["percentage"] is None
    assert projected["overall"]["strong"] == []
    assert source["questions"][0]["answer"]["feedback"] == ["bad"]
