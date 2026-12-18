"""Tests for GET /api/v1/bank?scope=wrong wrong-book aggregation and /library/summary wrong_questions count."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete, event, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api import rate_limits as gate
from app.config import get_settings
from app.db import get_session
from app.domains.bank.wrong_book import count_unresolved_wrong_questions, list_wrong_book
from app.main import app
from app.models import Exam, ExamAnswer, ExamQuestion, MemoryItem, Question, Skill, Workspace


async def _make_client(db_session, workspace, monkeypatch):
    from credential_fixtures import enroll_token

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    cfg = get_settings()
    token = secrets.token_urlsafe(32)
    monkeypatch.setattr(cfg, "api_token", token)
    await enroll_token(db_session, token)
    monkeypatch.setattr(cfg, "default_workspace_slug", workspace.slug)
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(gate, "SessionLocal", factory)

    async def database():
        async with factory() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_session, database)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test/api/v1",
        headers={"X-Api-Token": token, "X-Workspace": workspace.slug},
    )


@pytest.mark.asyncio
async def test_wrong_book_aggregates_unresolved_resolved_and_workspace_isolation(
    db_session, test_workspace, monkeypatch
):
    other_ws = Workspace(slug="test-wb-other-" + uuid4().hex[:8], name="Other WB Workspace", is_demo=False)
    db_session.add(other_ws)
    await db_session.flush()

    rag_skill = await db_session.scalar(select(Skill).where(Skill.key == "rag"))
    agent_skill = await db_session.scalar(select(Skill).where(Skill.key == "agent"))
    now = datetime.now(timezone.utc)
    tag = uuid4().hex[:6]

    q_wrong = Question(
        workspace_id=test_workspace.id,
        short_code=f"WB-W-{tag}",
        title="为什么弱 Embedding 会拉低 BM25？如何标定加权 RRF？",
        qtype="open",
        topic="rag",
        skill_id=rag_skill.id if rag_skill else None,
        difficulty=4,
    )
    q_partial = Question(
        workspace_id=test_workspace.id,
        short_code=f"WB-P-{tag}",
        title="多代理共享预算时如何防止子代理饿死主代理？",
        qtype="open",
        topic="harness",
        skill_id=agent_skill.id if agent_skill else None,
        difficulty=4,
    )
    q_resolved = Question(
        workspace_id=test_workspace.id,
        short_code=f"WB-R-{tag}",
        title="如何保证 Prefix KV-Cache 在多轮对话里不失效？",
        qtype="open",
        topic="ctx",
        skill_id=rag_skill.id if rag_skill else None,
        difficulty=3,
    )
    q_correct = Question(
        workspace_id=test_workspace.id,
        short_code=f"WB-C-{tag}",
        title="什么是 Small-to-Big 父子块检索？",
        qtype="open",
        topic="rag",
        skill_id=rag_skill.id if rag_skill else None,
        difficulty=2,
    )
    q_other_ws = Question(
        workspace_id=other_ws.id,
        short_code=f"WB-O-{tag}",
        title="其他工作区的错题不应对当前工作区可见",
        qtype="open",
        topic="rag",
        difficulty=3,
    )
    db_session.add_all([q_wrong, q_partial, q_resolved, q_correct, q_other_ws])
    await db_session.flush()

    exam_old = Exam(
        workspace_id=test_workspace.id,
        title="独立诊断 #1",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        score=55.0,
        created_at=now - timedelta(days=3),
        completed_at=now - timedelta(days=3),
    )
    exam_new = Exam(
        workspace_id=test_workspace.id,
        title="专项复测 #2",
        kind=Exam.KIND_FOCUSED,
        status=Exam.STATUS_COMPLETED,
        score=82.0,
        created_at=now - timedelta(days=1),
        completed_at=now - timedelta(days=1),
    )
    exam_active = Exam(
        workspace_id=test_workspace.id,
        title="未交卷考试",
        kind=Exam.KIND_FOCUSED,
        status=Exam.STATUS_ACTIVE,
        created_at=now,
    )
    exam_other = Exam(
        workspace_id=other_ws.id,
        title="其他空间考试",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        completed_at=now - timedelta(hours=2),
    )
    db_session.add_all([exam_old, exam_new, exam_active, exam_other])
    await db_session.flush()

    eq_old_wrong = ExamQuestion(exam_id=exam_old.id, question_id=q_wrong.id, order_no=1)
    eq_old_resolved = ExamQuestion(exam_id=exam_old.id, question_id=q_resolved.id, order_no=2)
    eq_old_correct = ExamQuestion(exam_id=exam_old.id, question_id=q_correct.id, order_no=3)
    eq_new_partial = ExamQuestion(exam_id=exam_new.id, question_id=q_partial.id, order_no=1)
    eq_new_resolved = ExamQuestion(exam_id=exam_new.id, question_id=q_resolved.id, order_no=2)
    eq_active_wrong = ExamQuestion(exam_id=exam_active.id, question_id=q_correct.id, order_no=1)
    eq_other_wrong = ExamQuestion(exam_id=exam_other.id, question_id=q_other_ws.id, order_no=1)
    db_session.add_all(
        [
            eq_old_wrong,
            eq_old_resolved,
            eq_old_correct,
            eq_new_partial,
            eq_new_resolved,
            eq_active_wrong,
            eq_other_wrong,
        ]
    )
    await db_session.flush()

    db_session.add_all(
        [
            ExamAnswer(
                exam_question_id=eq_old_wrong.id,
                points=1.0,
                max_points=5.0,
                verdict="WRONG",
                feedback={"advice": "漏讲了离线消融与加权 RRF 网格标定依据。"},
                updated_at=now - timedelta(days=3),
            ),
            ExamAnswer(
                exam_question_id=eq_old_resolved.id,
                points=2.0,
                max_points=5.0,
                verdict="WRONG",
                feedback={"missed_points": ["未区分静态前缀与动态尾注"]},
                updated_at=now - timedelta(days=3),
            ),
            ExamAnswer(
                exam_question_id=eq_old_correct.id,
                points=5.0,
                max_points=5.0,
                verdict="CORRECT",
                feedback={"advice": "回答完整。"},
                updated_at=now - timedelta(days=3),
            ),
            ExamAnswer(
                exam_question_id=eq_new_partial.id,
                points=3.0,
                max_points=5.0,
                verdict="PARTIAL",
                feedback={"judge_reasoning": "提到了限流但漏掉主代理 20% 终局预算硬预留。"},
                updated_at=now - timedelta(days=1),
            ),
            ExamAnswer(
                exam_question_id=eq_new_resolved.id,
                points=5.0,
                max_points=5.0,
                verdict="CORRECT",
                feedback={"advice": "复测已完全掌握。"},
                updated_at=now - timedelta(days=1),
            ),
            ExamAnswer(
                exam_question_id=eq_active_wrong.id,
                points=0.0,
                max_points=5.0,
                verdict="WRONG",
                updated_at=now,
            ),
            ExamAnswer(
                exam_question_id=eq_other_wrong.id,
                points=0.0,
                max_points=5.0,
                verdict="WRONG",
                updated_at=now - timedelta(hours=2),
            ),
            MemoryItem(
                workspace_id=test_workspace.id,
                mtype="CareerGoal",
                tier="long_term",
                content="目标上海 AI Agent 社招，偏好先结论后展开",
                status="ACTIVE",
            ),
        ]
    )
    await db_session.commit()

    try:
        async with await _make_client(db_session, test_workspace, monkeypatch) as client:
            # 1. Default scope=wrong returns ONLY unresolved (q_partial, q_wrong), newest first
            res = await client.get("/bank", params={"scope": "wrong"})
            assert res.status_code == 200, res.text
            payload = res.json()
            assert payload["total"] == 2
            assert payload["wrong_counts"] == {"unresolved": 2, "resolved": 1, "all": 3}
            codes = [item["short_code"] for item in payload["items"]]
            assert codes == [q_partial.short_code, q_wrong.short_code]
            assert payload["items"][0]["mistake"]["verdict"] == "PARTIAL"
            assert payload["items"][0]["mistake"]["resolution_status"] == "unresolved"
            assert "硬预留" in (payload["items"][0]["mistake"]["gap_summary"] or "")
            assert payload["items"][0]["mistake"]["exam_id"] == exam_new.id
            assert payload["items"][1]["mistake"]["verdict"] == "WRONG"
            assert "RRF" in (payload["items"][1]["mistake"]["gap_summary"] or "")

            # 2. wrong_status=resolved returns q_resolved (originally WRONG, later passed CORRECT)
            res_resolved = await client.get("/bank", params={"scope": "wrong", "wrong_status": "resolved"})
            assert res_resolved.status_code == 200
            resolved_payload = res_resolved.json()
            assert resolved_payload["total"] == 1
            assert resolved_payload["items"][0]["short_code"] == q_resolved.short_code
            assert resolved_payload["items"][0]["mistake"]["resolution_status"] == "resolved"
            assert "静态前缀" in (resolved_payload["items"][0]["mistake"]["gap_summary"] or "")

            # 3. Search q filters title & gap_summary cleanly
            res_q = await client.get("/bank", params={"scope": "wrong", "q": "RRF"})
            assert res_q.status_code == 200
            assert [it["short_code"] for it in res_q.json()["items"]] == [q_wrong.short_code]

            # 4. /library/summary includes accurate wrong_questions and latest_memory_preview
            res_sum = await client.get("/library/summary")
            assert res_sum.status_code == 200
            summary = res_sum.json()
            assert summary["counts"]["wrong_questions"] == 2
            assert "上海 AI Agent" in (summary.get("latest_memory_preview") or "")

            # 5. Regression guard (2C2G ECS safety): zero cascading selectinload fan-out
            sync_engine = db_session.bind.sync_engine
            queries: list[str] = []

            def _capture_sql(_conn, _cursor, statement, _params, _ctx, _executemany):
                queries.append(statement)

            event.listen(sync_engine, "before_cursor_execute", _capture_sql)
            try:
                queries.clear()
                assert await count_unresolved_wrong_questions(db_session, test_workspace.id) == 2
                assert len(queries) == 1, f"Expected 1 scalar SQL query, got {len(queries)}: {queries}"
                assert "LIMIT" in queries[0].upper()

                queries.clear()
                wb_data = await list_wrong_book(db_session, test_workspace.id)
                assert wb_data["total"] == 2
                assert len(queries) == 1, f"Expected 1 noload SQL query, got {len(queries)}: {queries}"
                assert "LIMIT" in queries[0].upper()
            finally:
                event.remove(sync_engine, "before_cursor_execute", _capture_sql)
    finally:
        await db_session.execute(delete(Exam).where(Exam.id.in_([exam_old.id, exam_new.id, exam_active.id, exam_other.id])))
        await db_session.execute(delete(Question).where(Question.id.in_([q_wrong.id, q_partial.id, q_resolved.id, q_correct.id, q_other_ws.id])))
        await db_session.execute(delete(Workspace).where(Workspace.id == other_ws.id))
        await db_session.commit()
