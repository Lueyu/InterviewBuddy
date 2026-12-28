from copy import deepcopy
from datetime import timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import study_notes as api
from app.domains.study import notes as service
from app.models import Evidence, Workspace
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyCardEvent, StudyNoteVersion
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.core import using_language


@pytest_asyncio.fixture(autouse=True)
async def drain_note_jobs(db_session, monkeypatch):
    """Match lifespan shutdown before the test database connection and loop close."""
    from app import db
    from app.ai.rag.knowledge_indexer import jobs as index_jobs
    from app.ai.rag.knowledge_indexer import shutdown_knowledge_tasks

    # The module holds its own imported factory. Point it at this test loop's NullPool.
    monkeypatch.setattr(index_jobs, "SessionLocal", db.SessionLocal)
    yield
    await service.shutdown_local_notes()
    await shutdown_knowledge_tasks()


def message(sid, role, text, status="completed"):
    return StudyMessage(session_id=sid, role=role, request_id=uuid4().hex, content=text, status=status,
                        action="explain")


async def conversation(db, ws):
    chat = StudySession(workspace_id=ws.id, title="Pod 探针")
    db.add(chat)
    await db.flush()
    question = message(chat.id, "user", "就绪探针失败会重启容器吗？")
    answer = message(chat.id, "assistant", "就绪失败会摘除服务流量。")
    db.add_all([question, answer])
    await db.commit()
    return chat, question, answer


async def generate(snapshot, *, billing_scope=None):
    m = snapshot[-1]
    return {"title": "探针", "model": "controlled-fixture", "body": m["text"],
            "sources": [{"session_id": m["session_id"], "message_id": m["id"],
                         "role": m["role"], "quote": m["text"], "materials": m["materials"]}]}


@pytest.mark.asyncio
async def test_snapshot_restart_and_racing_manual_edit(db_session, test_workspace, monkeypatch):
    db, ws = db_session, test_workspace
    chat, question, answer = await conversation(db, ws)
    pending = message(chat.id, "assistant", "", "generating")
    db.add(pending)
    await db.commit()
    job = await service.enqueue(db, ws.id, chat.id, "first", None)
    assert (await service.enqueue(db, ws.id, chat.id, "another-tab", None)).id == job.id
    assert [m["id"] for m in job.snapshot] == [question.id, answer.id]
    pending.content, pending.status = "晚到的回复", "completed"
    await db.commit()
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    monkeypatch.setattr(service, "generate_note", generate)
    assert await service.process_next_note_job(factory)
    await db.refresh(job)
    assert job.status == "SUCCEEDED"
    view = await api.get_note(job.note_id, ws, db)
    assert view["body"] == answer.content
    assert pending.id not in view["message_ids"]

    newer = await service.enqueue(db, ws.id, chat.id, "update", job.note_id)
    await api.edit_note(job.note_id, api.EditIn(expected_version_id=view["version_id"],
                        title="我的笔记", body="手写补充"), ws, db)
    assert await service.process_next_note_job(factory)
    await db.refresh(newer)
    assert newer.conflict and newer.version_id != view["version_id"]
    assert (await api.get_note(job.note_id, ws, db))["body"] == "手写补充"
    draft = await api.get_version(job.note_id, newer.version_id, ws, db)
    assert draft["body"] == pending.content
    assert draft["sources"][0]["message_id"] == pending.id
    assert (await service.enqueue(db, ws.id, chat.id, "another-tab", None)).id == job.id
    assert not await service.finish_job(db, newer.id, 0, await generate(newer.snapshot))
    assert await db.scalar(select(func.count()).select_from(StudyNoteVersion)
                           .where(StudyNoteVersion.note_id == job.note_id)) == 3
    assert await db.scalar(select(func.count()).select_from(Evidence).where(Evidence.workspace_id == ws.id)) == 0


@pytest.mark.asyncio
async def test_failed_job_keeps_snapshot_retry_fences_and_edits(db_session, test_workspace, monkeypatch):
    db, ws = db_session, test_workspace
    chat, _, _ = await conversation(db, ws)
    job = await service.enqueue(db, ws.id, chat.id, "job", None)
    job.status, job.generation, job.lease_until = "RUNNING", 1, service.utcnow() - timedelta(seconds=1)
    await db.commit()
    assert api.job_view(job)["status"] == "FAILED"
    await api.retry_job(job.id, ws, db)
    assert not await service.finish_job(db, job.id, 1, await generate(job.snapshot))
    await db.commit()

    async def broken(snapshot, *, billing_scope=None):
        raise service.GenerationError("模拟超时")

    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    monkeypatch.setattr(service, "generate_note", broken)
    assert await service.process_next_note_job(factory)
    await db.refresh(job)
    assert job.status == "FAILED" and not job.version_id
    assert not (await api.list_notes("", ws, db))["items"]
    await api.retry_job(job.id, ws, db)
    monkeypatch.setattr(service, "generate_note", generate)
    assert await service.process_next_note_job(factory)
    await db.refresh(job)
    assert job.status == "SUCCEEDED"
    assert not await service.process_next_note_job(factory)


@pytest.mark.asyncio
@pytest.mark.parametrize(("admitted", "viewer", "interrupted"), [
    ("en", "zh-CN", "Note generation was interrupted. You can retry."),
    ("zh-CN", "en", "上次整理已中断，可以重试"),
])
@pytest.mark.parametrize("saved_error", [None, "Previously saved provider detail."])
async def test_note_recovery_uses_admitted_language_and_keeps_saved_data(
    db_session, test_workspace, admitted, viewer, interrupted, saved_error,
):
    db, ws = db_session, test_workspace
    chat, question, answer = await conversation(db, ws)
    with using_language(admitted):
        job = await service.enqueue(db, ws.id, chat.id, "expired", None)
    assert job.snapshot[0].get("output_language") == ("en" if admitted == "en" else None)
    snapshot = deepcopy(job.snapshot)
    job.status, job.lease_until = "RUNNING", service.utcnow() - timedelta(seconds=1)
    job.error = saved_error
    await db.commit()
    expected = saved_error or interrupted
    factory = async_sessionmaker(db.bind, expire_on_commit=False)

    with using_language(viewer):
        view = await api.get_job(job.id, ws, db)
        assert view["status"] == "FAILED"
        assert view["error"] == expected
        assert view["message_ids"] == [question.id, answer.id]
        await db.refresh(job)
        assert job.status == "RUNNING" and job.error == saved_error

        assert await service.process_next_note_job(factory)
        await db.refresh(job)
        assert job.status == "FAILED" and job.lease_until is None
        assert job.error == expected
        assert (await api.get_job(job.id, ws, db)) == view

    assert job.version_id is None and job.snapshot == snapshot
    await db.refresh(question)
    await db.refresh(answer)
    assert [question.content, answer.content] == [entry["text"] for entry in snapshot]


@pytest.mark.asyncio
@pytest.mark.parametrize(("admitted", "viewer"), [("en", "zh-CN"), ("zh-CN", "en")])
async def test_note_retry_fallback_uses_admitted_language(db_session, test_workspace, monkeypatch, admitted, viewer):
    db, ws = db_session, test_workspace
    chat, _, _ = await conversation(db, ws)
    with using_language(admitted):
        job = await service.enqueue(db, ws.id, chat.id, "retry", None)
    job.status = "FAILED"
    await db.commit()
    expected = localized_message("note.failed", admitted)
    factory = async_sessionmaker(db.bind, expire_on_commit=False)

    async def unexpected_failure(snapshot, *, billing_scope=None):
        raise RuntimeError("Synthetic worker failure")

    monkeypatch.setattr(service, "generate_note", unexpected_failure)
    with using_language(viewer):
        assert (await api.get_job(job.id, ws, db))["error"] == expected
        await db.refresh(job)
        assert job.error is None
        assert (await api.retry_job(job.id, ws, db))["error"] is None
        assert await service.process_next_note_job(factory)
        await db.refresh(job)
        assert job.status == "FAILED" and job.error == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("admitted", "current", "composite"), [
    ("en", "zh-CN", True),
    ("zh-CN", "en", True),
    ("en", "zh-CN", False),
])
async def test_cards_use_admitted_language_only_for_composite_action(
    db_session, test_workspace, monkeypatch, admitted, current, composite,
):
    db, ws = db_session, test_workspace
    chat, question, _ = await conversation(db, ws)
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    note_prompts = []
    card_prompts = []
    expected = admitted if composite else current

    async def config():
        return {"provider": "fixture", "api_key": "test-key", "model": "controlled-fixture"}

    async def note_complete(self, messages, *, cfg, **kwargs):
        from app.ai.llm.adapter.types import LLMCallResult

        assert cfg["thinking"] == "disabled"
        note_prompts.append(messages[0]["content"])
        if admitted == "en":
            assert "Full-Session Study Note" in messages[0]["content"]
        else:
            assert "整场会话学习笔记" in messages[0]["content"]
        assert question.content in messages[-1]["content"]
        if len(note_prompts) == 1:
            return LLMCallResult(ok=False, content="", error={"message": "Synthetic note failure"})
        md = (
            f"# Probes\n\n> **TL;DR**: Readiness probes control service traffic.\n\n"
            f"## Core Concepts\n- Readiness controls traffic without restarting containers. [#{question.id}]"
        )
        return LLMCallResult(
            ok=True,
            content=md,
            finish_reason="stop",
            usage={"total_tokens": 90},
            meta={"reported_model": "controlled-fixture"},
        )

    async def card_model(prompt, payload, schema, *, config, billing_scope=None):
        assert config["thinking"] == "disabled"
        card_prompts.append(prompt)
        assert localized_message("language", expected) in prompt
        if len(card_prompts) == 1:
            raise service.GenerationError("Synthetic provider failure")
        return schema(cards=[service.CardOutput(
            question="Readiness?", answer="Service traffic", knowledge_point="Readiness",
        )]), "controlled-fixture"

    monkeypatch.setattr(service, "get_llm_config", config)
    monkeypatch.setattr(service.AgentAdapter, "complete", note_complete)
    monkeypatch.setattr(service, "read_json", card_model)
    admission = api.JobIn(request_id="organize")
    with using_language(admitted):
        queued = await api.enqueue_note(chat.id, admission, ws, db)

    with using_language(current):
        # Reload the durable job from a new session after switching languages.
        assert await service.process_next_note_job(factory)
        async with factory() as client:
            original_job = await api.enqueue_note(chat.id, admission, ws, client)
            assert original_job["id"] == queued["id"] and original_job["status"] == "FAILED"
            assert (await api.retry_job(original_job["id"], ws, client))["status"] == "QUEUED"
        assert await service.process_next_note_job(factory)
        async with factory() as client:
            job = (await api.session_jobs(chat.id, ws, client))["items"][0]
            assert job["id"] == queued["id"] and job["status"] == "SUCCEEDED"
            payload = {"version_id": job["version_id"]}
            if composite:
                payload["note_job_id"] = job["id"]
            with pytest.raises(HTTPException) as failed:
                await api.create_cards(job["note_id"], api.CardGenIn(**payload), ws, client)
            assert failed.value.status_code == 502

        async with factory() as client:
            request = api.CardGenIn(**payload)
            result = await api.create_cards(job["note_id"], request, ws, client)
            card = result["items"][0]
            await api.edit_card(card["id"], api.CardEditIn(question="My saved edit"), ws, client)
            replay = await api.create_cards(job["note_id"], request, ws, client)
            assert [(c["id"], c["question"]) for c in replay["items"]] == [(card["id"], "My saved edit")]
            note = await api.get_note(job["note_id"], ws, client)
            assert len(note["versions"]) == 1
            assert note["sources"][0]["quote"] == question.content
            assert (await client.get(StudyMessage, question.id)).content == question.content
    assert len(note_prompts) == len(card_prompts) == 2


@pytest.mark.asyncio
async def test_card_answer_is_recorded_separately_from_self_rating_and_evidence(db_session, test_workspace, monkeypatch):
    db, ws = db_session, test_workspace
    chat, _, _ = await conversation(db, ws)
    job = await service.enqueue(db, ws.id, chat.id, "job", None)
    monkeypatch.setattr(service, "generate_note", generate)
    assert await service.process_next_note_job(async_sessionmaker(db.bind, expire_on_commit=False))
    await db.refresh(job)

    async def cards(body, *, billing_scope=None):
        return [service.CardOutput(question="哪个探针？", answer="readiness", knowledge_point="健康检查")]

    monkeypatch.setattr(service, "generate_cards", cards)
    request = api.CardGenIn(version_id=job.version_id)
    card = (await api.create_cards(job.note_id, request, ws, db))["items"][0]
    assert "answer" not in card
    assert (await api.create_cards(job.note_id, request, ws, db))["items"][0]["id"] == card["id"]
    assert (await api.reveal(card["id"], ws, db))["answer"] == "readiness"
    await api.edit_card(card["id"], api.CardEditIn(status="ACTIVE", question="换个问法"), ws, db)
    assert (await api.list_cards("DUE", ws, db))["items"][0]["question"] == "换个问法"
    rating = api.ReviewIn(request_id="rated", rating="good")
    next_date = (await api.review_card(card["id"], rating, ws, db))["next_review_at"]
    assert (await api.review_card(card["id"], rating, ws, db))["next_review_at"] == next_date
    assert not (await api.list_cards("DUE", ws, db))["items"]
    events = (await db.scalars(select(StudyCardEvent.kind).where(StudyCardEvent.card_id == card["id"])
                               .order_by(StudyCardEvent.id))).all()
    assert events == ["REVEAL", "SELF_REVIEW"]
    assert await db.scalar(select(func.count()).select_from(Evidence).where(Evidence.workspace_id == ws.id)) == 0

    other = Workspace(slug="test-" + uuid4().hex, name="隔离")
    db.add(other)
    await db.commit()
    try:
        for call in [api.get_note(job.note_id, other, db), api.get_version(job.note_id, job.version_id, other, db),
                     api.get_job(job.id, other, db), api.retry_job(job.id, other, db),
                     api.reveal(card["id"], other, db)]:
            with pytest.raises(HTTPException) as exc:
                await call
            assert exc.value.status_code == 404
        assert not (await api.list_cards(None, other, db))["items"]
    finally:
        await db.delete(other)
        await db.commit()
    await api.edit_card(card["id"], api.CardEditIn(status="SKIPPED"), ws, db)
    assert (await api.list_cards("SKIPPED", ws, db))["items"][0]["id"] == card["id"]
    assert not (await api.list_cards("ACTIVE", ws, db))["items"]
    await api.delete_card(card["id"], ws, db)
    assert not (await api.create_cards(job.note_id, request, ws, db))["items"]


def test_hallucinated_citations_are_stripped_and_pure_fabrication_fails_closed():
    from app.domains.study.note_compiler import finalize_compiled_markdown

    snapshot = [{"id": 7, "session_id": 8, "role": "assistant", "text": "需要核实具体延迟指标。", "materials": []}]
    # Mixed note: valid grounded anchor survives while unknown message_id is stripped cleanly.
    mixed = finalize_compiled_markdown(
        "# 笔记\n\n## 核心解释\n- 已证实结论 [#7]\n\n## 待核实\n- 幻觉来源 [#99]",
        snapshot,
        language="zh-CN",
    )
    assert "## 核心解释" in mixed.body and "[消息 7]" in mixed.body and "[消息 99]" not in mixed.body and "[#99]" not in mixed.body
    assert mixed.stripped_hallucinated_ids == [99]
    assert len(mixed.sources) == 1 and mixed.sources[0]["message_id"] == 7

    # Purely fabricated citations (all emitted tags invalid) still fail closed.
    with pytest.raises(ValueError, match="UNGROUNDED_CITATIONS"):
        finalize_compiled_markdown(
            "# 笔记\n\n## 待核实\n- 编造结论 [#99]",
            snapshot,
            language="zh-CN",
        )


def test_grounding_covers_structured_blocks_and_preserves_code_fences():
    from app.domains.study.note_compiler import finalize_compiled_markdown

    snapshot = [{
        "id": 7,
        "session_id": 8,
        "role": "assistant",
        "text": "**第一行结论**：`RRF` 融合。",
        "blocks": [{"type": "takeaway_card", "title": "卡片要点", "points": ["Cross-Encoder 需在线拼接计算"]}],
        "materials": [],
    }]
    compiled = finalize_compiled_markdown(
        "# RAG 重排\n\n## 延迟分析\n- Cross-Encoder 需在线拼接计算 [#7]\n\n```python\n# [#999] inside code fence stays untouched\nx = 1\n```",
        snapshot,
        language="zh-CN",
    )
    assert compiled.sources and compiled.sources[0]["message_id"] == 7
    assert "[消息 7]" in compiled.body
    assert "[#999] inside code fence stays untouched" in compiled.body

@pytest.mark.asyncio
async def test_overlapping_card_requests_generate_once(db_session, test_workspace, monkeypatch):
    import asyncio

    db, ws = db_session, test_workspace
    chat, _, _ = await conversation(db, ws)
    job = await service.enqueue(db, ws.id, chat.id, "cards", None)
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    monkeypatch.setattr(service, "generate_note", generate)
    await service.process_next_note_job(factory)
    await db.refresh(job)
    req = api.CardGenIn(version_id=job.version_id)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def overlapping(body, *, billing_scope=None):
        calls.append(body)
        entered.set()
        await release.wait()
        return [service.CardOutput(question="为什么？", answer="原因", knowledge_point="就绪")]

    async def client():
        async with factory() as client_db:
            return await api.create_cards(job.note_id, req, ws, client_db)

    monkeypatch.setattr(service, "generate_cards", overlapping)
    first = asyncio.create_task(client())
    await asyncio.wait_for(entered.wait(), 5)
    second = asyncio.create_task(client())
    release.set()
    a, b = await asyncio.wait_for(asyncio.gather(first, second), 8)
    assert a == b and len(a["items"]) == len(calls) == 1


@pytest.mark.asyncio
async def test_request_local_note_excludes_worker_and_rebinds_retry(db_session, test_workspace, monkeypatch):
    import asyncio
    import json

    from app.platform.runtime.local_byok import LocalByokBundle, bind_local_byok, resolve_local_byok_llm

    db, ws = db_session, test_workspace
    chat, _, message = await conversation(db, ws)
    factory = async_sessionmaker(db.bind, expire_on_commit=False)
    calls = []
    progress, release = asyncio.Event(), asyncio.Event()

    async def observe(snapshot, *, billing_scope=None):
        calls.append((resolve_local_byok_llm()["model"], billing_scope.workspace_id))
        progress.set()
        await release.wait()
        if len(calls) == 1:
            raise service.GenerationError("incomplete")
        return await generate(snapshot)

    monkeypatch.setattr(service, "generate_note", observe)
    with bind_local_byok(LocalByokBundle(llm={"model": "first-browser", "api_key": "test-only-marker"})):
        job = await service.enqueue(db, ws.id, chat.id, "first", None, message.id)
    assert job.status == "RUNNING" and job.lease_until
    assert "test-only-marker" not in json.dumps(job.snapshot)
    assert not await service.process_next_note_job(factory)
    await asyncio.wait_for(progress.wait(), 5)
    with bind_local_byok(LocalByokBundle(llm={"model": "other-tab"})):
        assert (await service.enqueue(db, ws.id, chat.id, "alias", None, message.id)).id == job.id
    release.set()

    async def finished():
        for _ in range(150):
            await asyncio.sleep(0.025)
            await db.refresh(job)
            if job.status != "RUNNING":
                return job.status
        raise AssertionError("note did not settle")

    assert await finished() == "FAILED"
    with bind_local_byok(LocalByokBundle(llm={"model": "retry-browser"})):
        retried = await api.retry_job(job.id, ws, db)
    assert retried["status"] == "RUNNING"
    assert await finished() == "SUCCEEDED"
    assert calls == [("first-browser", ws.id), ("retry-browser", ws.id)]
    assert not await service.process_next_note_job(factory)
    assert resolve_local_byok_llm() is None


@pytest.mark.asyncio
async def test_note_missing_configuration_is_not_a_malformed_model_reply():
    with pytest.raises(service.GenerationError, match=localized_message("errors.no_model_is_configured_for_this_study_tier_check")):
        await service.read_json("note", [], service.CardBatch, config={})


@pytest.mark.asyncio
async def test_note_length_error_is_distinct_from_invalid_json(monkeypatch):
    from types import SimpleNamespace

    async def exhausted(*args, **kwargs):
        return SimpleNamespace(ok=False, parsed=None, last_result=SimpleNamespace(finish_reason="length"))

    monkeypatch.setattr(service.AgentAdapter, "complete_structured", exhausted)
    with pytest.raises(service.GenerationError, match=localized_message("note.limit")):
        await service.read_json("note", [], service.CardBatch, config={"provider": "fixture", "api_key": "test"})


@pytest.mark.asyncio
async def test_session_note_watermark_incremental_merge_preserves_user_edits_and_summary(
    db_session, test_workspace, monkeypatch
):
    from app.ai.llm.adapter.types import LLMCallResult

    db, ws = db_session, test_workspace
    chat, q1, a1 = await conversation(db, ws)
    factory = async_sessionmaker(db.bind, expire_on_commit=False)

    # Initially no note yet, 1 completed assistant turn available
    initial_jobs = await api.session_jobs(chat.id, ws, db)
    assert initial_jobs["session_summary"]["has_note"] is False
    assert initial_jobs["session_summary"]["can_organize"] is True
    assert initial_jobs["session_summary"]["new_turn_count"] == 1

    calls: list[dict] = []

    async def fake_cfg(_billing_scope=None, *, session=None):
        return {"provider": "fixture", "api_key": "test-key", "model": "deepseek-chat"}

    async def fake_complete(self, messages, *, cfg, **kwargs):
        calls.append({"system": messages[0]["content"], "user": messages[-1]["content"], "span": kwargs.get("span_name")})
        if len(calls) == 1:
            return LLMCallResult(
                ok=True,
                content=f"# Pod 探针机制\n\n> **核心结论**：就绪探针失败只摘流量不重启。\n\n## 核心原理\n- 就绪失败会摘除服务流量。 [#{a1.id}]",
                finish_reason="stop",
                usage={"total_tokens": 110},
                meta={"reported_model": "deepseek-chat"},
            )
        return LLMCallResult(
            ok=True,
            content=(
                "# Pod 探针机制（含手写与新增）\n\n> **核心结论**：就绪探针摘流量，存活探针重启容器。\n\n"
                "## 核心原理\n- 就绪失败会摘除服务流量。 "
                f"[#{a1.id}]\n- 我的手写批注：线上超时建议 3s。\n- 存活探针失败才会触发容器重启。 [#{a2.id}]"
            ),
            finish_reason="stop",
            usage={"total_tokens": 140},
            meta={"reported_model": "deepseek-chat"},
        )

    monkeypatch.setattr(service, "_resolve_note_llm_config", fake_cfg)
    monkeypatch.setattr(service.AgentAdapter, "complete", fake_complete)

    # 1. First full-session compile
    j1 = await service.enqueue(db, ws.id, chat.id, "full-1", None)
    assert await service.process_next_note_job(factory)
    await db.refresh(j1)
    assert j1.status == "SUCCEEDED" and not j1.conflict
    assert calls[0]["span"] == "note_compile_single_pass"

    # 2. User manually edits the note
    v1 = await api.get_note(j1.note_id, ws, db)
    await api.edit_note(
        j1.note_id,
        api.EditIn(
            expected_version_id=v1["version_id"],
            title=v1["title"],
            body=v1["body"] + "\n- 我的手写批注：线上超时建议 3s。",
        ),
        ws,
        db,
    )

    # 3. Conversation continues with a new turn -> summary reports +1 new turn
    q2 = message(chat.id, "user", "那存活探针失败呢？")
    a2 = message(chat.id, "assistant", "存活探针失败会重启容器。")
    db.add_all([q2, a2])
    await db.commit()

    mid_jobs = await api.session_jobs(chat.id, ws, db)
    assert mid_jobs["session_summary"]["has_note"] is True
    assert mid_jobs["session_summary"]["new_turn_count"] == 1
    assert mid_jobs["session_summary"]["new_message_count"] == 2

    # 4. Trigger incremental update -> merges cleanly without USER conflict block and preserves user version in history
    j2 = await service.enqueue(db, ws.id, chat.id, "inc-2", None)
    assert await service.process_next_note_job(factory)
    await db.refresh(j2)
    assert j2.status == "SUCCEEDED" and not j2.conflict
    assert calls[1]["span"] == "note_compile_incremental"
    assert "我的手写批注：线上超时建议 3s" in calls[1]["user"]
    assert "存活探针失败会重启容器" in calls[1]["user"]

    latest = await api.get_note(j1.note_id, ws, db)
    assert "我的手写批注" in latest["body"]
    assert "存活探针失败才会触发容器重启" in latest["body"]
    assert len(latest["versions"]) == 3  # v1 MODEL -> v2 USER -> v3 MODEL merged

    after_jobs = await api.session_jobs(chat.id, ws, db)
    assert after_jobs["session_summary"]["new_turn_count"] == 0
    assert after_jobs["session_summary"]["new_message_count"] == 0
