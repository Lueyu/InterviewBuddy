"""Red->Green regression test for PostgreSQL JSONB/TEXT NUL/surrogate crash in interview curation (fp=71c1684d68c45ca0)."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.domains.bank import autonomous_curation as curation
from app.domains.project.ephemeral_scanner import extract_text_from_upload_bytes
from app.models.background_task import BackgroundTask
from app.models.curation_trace import CurationDecisionTrace
from app.models.question import Question
from tests.curation_fixtures import inject_curation_reply


@pytest.mark.asyncio
async def test_extract_text_strips_nul_bytes_and_surrogates():
    """extract_text_from_upload_bytes must strip NUL (\\x00) bytes from uploaded text/document payloads."""
    raw_file = (
        "1. 在 RAG 系统中\x00如何设计混合检索与重排\x00以降低 P95 延迟？\n"
        "答：使用 BM25\x00 + 向量 RRF 融合并做分层缓存。\n"
    ).encode("utf-8")

    extracted, _, _ = extract_text_from_upload_bytes("minimax_notes.txt", raw_file)
    assert "\x00" not in extracted


@pytest.mark.asyncio
async def test_curation_sanitizes_nul_bytes_and_surrogates_before_pg_insert(db_session, test_workspace, monkeypatch):
    """Uploaded bytes or text with NUL (\\x00) / lone UTF-16 surrogates must never crash PostgreSQL JSONB inserts."""
    raw_file = (
        "1. 在 RAG 系统中\x00如何设计混合检索与重排\x00以降低 P95 延迟？\n"
        "答：使用 BM25\x00 + 向量 RRF 融合并做分层缓存。\n"
        "2. Agent 工具调用失败时如何做有界重试与幂等保护？\n"
    ).encode("utf-8")

    pasted_with_surrogate = "3. 如何设计 LLM 评测集\ud800并防止测试集泄漏？\n"

    inject_curation_reply(monkeypatch)
    ws_id = test_workspace.id
    res = await curation.enqueue_interview_note_import_task(
        db_session,
        test_workspace,
        pasted_text=pasted_with_surrogate,
        files_mem=[("minimax_notes.txt", raw_file)],
        source_kind="upload",
        company="Minimax\x00",
        role="AI Agent\x00工程师",
    )
    task_id = res["id"]
    await curation.await_curation_task(task_id, timeout=15.0)

    db_session.expire_all()
    task = await db_session.get(BackgroundTask, task_id)
    assert task is not None
    assert task.status == BackgroundTask.STATUS_COMPLETED, f"Expected completed, got {task.status}: {task.error_detail}"

    traces = (
        await db_session.scalars(
            select(CurationDecisionTrace).where(
                CurationDecisionTrace.workspace_id == ws_id,
                CurationDecisionTrace.task_id == task_id,
            )
        )
    ).all()
    assert len(traces) >= 2
    for tr in traces:
        assert "\x00" not in (tr.rationale or "")
        assert "\x00" not in str(tr.raw_question_json or "")

    admitted_ids = [tr.admitted_question_id for tr in traces if tr.admitted_question_id is not None]
    assert admitted_ids, "Expected at least one admitted question"
    q = await db_session.get(Question, admitted_ids[0])
    assert q is not None
    assert "\x00" not in (q.title or "")
    assert "\x00" not in (q.answer_html or "")


@pytest.mark.asyncio
async def test_curation_error_detail_never_leaks_raw_sql(db_session, test_workspace, monkeypatch):
    """Unexpected DB/internal errors during curation must never leak raw SQL statements into error_detail."""
    inject_curation_reply(monkeypatch, error=RuntimeError(
        "(sqlalchemy.dialects.postgresql.asyncpg.Error) unsupported Unicode escape sequence"
        "[SQL: INSERT INTO curation_decision_traces (workspace_id, task_id) VALUES ($1, $2)]"
    ))

    res = await curation.enqueue_interview_note_import_task(
        db_session,
        test_workspace,
        pasted_text="1. 如何在高并发 RAG 系统中设计多级缓存与索引更新？",
        source_kind="text",
        company="Minimax",
    )
    task_id = res["id"]
    await curation.await_curation_task(task_id, timeout=15.0)

    db_session.expire_all()
    task = await db_session.get(BackgroundTask, task_id)
    assert task is not None
    assert task.status == BackgroundTask.STATUS_FAILED
    msg = str((task.error_detail or {}).get("message") or "")
    assert "[SQL:" not in msg
    assert "INSERT INTO" not in msg
    assert "sqlalchemy" not in msg.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "broken", "empty", "repo", "invalid_file"])
async def test_import_fails_closed_without_real_decisions_or_readable_sources(
    db_session, test_workspace, monkeypatch, mode, caplog
):
    from types import SimpleNamespace

    attempts = []

    async def config(*args, **kwargs):
        return {} if mode == "missing" else {"provider": "fixture", "api_key": "test", "model": "test"}

    async def unavailable(*args, **kwargs):
        attempts.append("provider")
        return SimpleNamespace(ok=False, parsed=None, raw_content="private-reply", last_result=None)

    async def forbidden(*args, **kwargs):
        attempts.append("repository")
        raise RuntimeError("never fetch a repository")

    monkeypatch.setattr(curation, "resolve_effective_llm_config", config)
    monkeypatch.setattr(curation.default_llm_adapter, "complete_structured", unavailable)
    from app.domains.bank import curation_inputs
    monkeypatch.setattr(curation_inputs, "safe_fetch_external_url", forbidden)
    question = "怎样在 RAG 系统中设计缓存索引与混合检索？"
    task = await curation.enqueue_interview_note_import_task(
        db_session, test_workspace, pasted_text="   " if mode == "empty" else question,
        url="https://github.com/example/notes" if mode == "repo" else None,
        files_mem=[("broken.pdf", b"not pdf")] if mode == "invalid_file" else [],
    )
    await curation.await_curation_task(task["id"], timeout=22.0)
    row = await db_session.get(BackgroundTask, task["id"], populate_existing=True)
    assert row.status == BackgroundTask.STATUS_FAILED and row.error_detail["message"]
    assert not await db_session.scalar(select(CurationDecisionTrace).where(CurationDecisionTrace.task_id == task["id"]))
    assert attempts == (["provider"] if mode == "broken" else [])
    assert "private-reply" not in str(row.error_detail) + caplog.text
    assert row.completed_count == 0


@pytest.mark.asyncio
async def test_cancelled_curation_does_not_publish_or_regenerate_an_exam(db_session, test_workspace, monkeypatch):
    import asyncio

    from fastapi import HTTPException

    from app.domains.assessment.live_tasks import cancel_live_exam_task, retry_live_exam_task

    inject_curation_reply(monkeypatch)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def gated(*args, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    monkeypatch.setattr(curation.default_llm_adapter, "complete_structured", gated)
    task = await curation.enqueue_interview_note_import_task(db_session, test_workspace, pasted_text="怎么设计可靠的重试策略？")
    await asyncio.wait_for(started.wait(), 5)
    ws_id = test_workspace.id
    result = await cancel_live_exam_task(db_session, ws_id, task["id"])
    assert result["status"] == "cancelled" and not result["can_retry"] and not result["can_fallback_bank"]
    await asyncio.wait_for(cancelled.wait(), 5)
    with pytest.raises(HTTPException) as denied:
        await retry_live_exam_task(db_session, test_workspace, task["id"])
    assert denied.value.status_code == 409
    row = await db_session.get(BackgroundTask, task["id"], populate_existing=True)
    assert row.status == "cancelled"
    assert not await db_session.scalar(select(CurationDecisionTrace).where(CurationDecisionTrace.task_id == task["id"]))


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["repeat_index", "foreign_project", "missing", "unknown_skill", "too_few_points"])
async def test_invalid_model_verdict_leaves_neither_trace_nor_question(db_session, test_workspace, monkeypatch, invalid):
    inject_curation_reply(monkeypatch)
    respond = curation.default_llm_adapter.complete_structured

    async def broken(*args, **kwargs):
        res = await respond(*args, **kwargs)
        rows = res.parsed.decisions
        if invalid == "repeat_index":
            rows[-1].index = rows[0].index
        elif invalid == "missing":
            rows.pop()
        elif invalid == "foreign_project":
            rows[-1].ai_action = "ADAPT"
            rows[-1].adapted_title = "重新表述"
            rows[-1].matched_project_name = "another account"
        elif invalid == "unknown_skill":
            rows[-1].skill_key = "invented"
        else:
            rows[-1].answer_points = ["缺少边界"]
        return res

    monkeypatch.setattr(curation.default_llm_adapter, "complete_structured", broken)
    text = "1. 海棠评测用例中的长尾损失如何界定？\n2. 怎样证明海棠评测集合没有泄漏？"
    task = await curation.enqueue_interview_note_import_task(db_session, test_workspace, pasted_text=text)
    await curation.await_curation_task(task["id"])
    row = await db_session.get(BackgroundTask, task["id"], populate_existing=True)
    assert row.status == "failed" and row.error_detail["message"]
    assert not await db_session.scalar(select(CurationDecisionTrace).where(CurationDecisionTrace.task_id == task["id"]))
    assert not await db_session.scalar(select(Question).where(
        Question.workspace_id == test_workspace.id, Question.title.contains("海棠评测")
    ))
