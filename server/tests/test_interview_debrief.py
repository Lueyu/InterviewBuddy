"""TDD tests for W5-C2: Post-Interview Debrief (`interview_debrief`) & KnowledgeLink(`asked_in`)."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.ai.harness.tools import approve_tool_invocation
from app.models import KnowledgeLink, LearningTask, MemoryItem, ProjectCard, Question, TelemetryEvent, ToolInvocation


@pytest.mark.asyncio
async def test_old_debrief_bank_filter_matches_private_label_without_rewriting_history(db_session, test_workspace):
    from app.api.v1.bank import list_bank
    from app.models.question import SOURCE_PRIVATE, SOURCE_PUBLIC

    title = f"复盘旧记录-{uuid4().hex}"
    old = Question(short_code=uuid4().hex, workspace_id=test_workspace.id, title=title,
                   topic="agent", tags=["red", "面经真题", "red"], source_type=SOURCE_PUBLIC,
                   generation_meta={"source": "interview_debrief", "debrief_id": 12})
    db_session.add(old)
    await db_session.flush()
    result = await list_bank(ws=test_workspace, session=db_session, q=title, sources=[SOURCE_PRIVATE], limit=10, offset=0)
    assert result["total"] == 1
    assert result["facets"]["sources"] == [{"name": SOURCE_PRIVATE, "count": 1}]
    assert result["items"][0]["source_type"] == SOURCE_PRIVATE
    assert result["items"][0]["tags"] == ["red", "面经真题", "需要补强"]
    assert old.source_type == SOURCE_PUBLIC and old.tags[-1] == "red"
    public = Question(source_type=SOURCE_PUBLIC, generation_meta=old.generation_meta, tags=old.tags)
    assert public.bank_source == SOURCE_PUBLIC and public.bank_tags == old.tags


@pytest.mark.asyncio
async def test_debrief_redaction_quick_notes_swap_speakers_three_color_audit_and_batch_commit(
    db_session, test_workspace, monkeypatch
) -> None:
    from app.domains.project import debrief_workflow as dw

    # Controlled structured transport; proves workflow contracts, not real model quality.
    import json
    from app.domains.project import debrief_audit as da
    async def complete(messages, schema, **kwargs):
        payload = json.loads(messages[-1]["content"])
        refs = [e["ref"] for e in payload["grounded_workspace_evidence"]]
        return SimpleNamespace(ok=True, usage={"total_tokens": 42}, parsed=schema(items=[
            {"qa_id": q["qa_id"], "color": "yellow" if i == 0 else "red",
             "reason": "受控模型夹具：此处需要核对项目事实和原始作答。", "cited_refs": refs[:1],
             "script_90s": "建议核对项目材料后说明检索机制与实测边界，个人职责需要另行确认。"}
            for i, q in enumerate(payload["qa_turns"])]))
    async def resolve(*args, **kwargs):
        return SimpleNamespace(active=True, adapter=SimpleNamespace(complete_structured=complete), model_id="controlled-fixture")
    monkeypatch.setattr(da, "resolve_workspace_llm_adapter", resolve)

    # Seed verifiable workspace evidence: ProjectCard + MemoryItem
    card = ProjectCard(
        workspace_id=test_workspace.id,
        card_id="rag-gateway-v2",
        commit_sha="abc12345",
        repo_name="agent-rag-gateway",
        summary="基于 RRF 混合检索 + Cross-Encoder 重排将召回率从 68% 提升至 91%，P99 控制在 180ms。",
        card_json={
            "highlights": ["RRF 混合检索将 Recall@5 从 68% 提升到 91%", "通过语义缓存命中率 42% 降低 LLM 成本 35%"],
            "tradeoffs": ["Cross-Encoder 精排增加 45ms P99 延迟，通过 top-30 截断与异步降级兜底"],
        },
        coverage_json={"architecture": 0.95},
        answerability_score=0.92,
        authorship_json={"author_pct": 85},
        risks_json=[],
        redaction_report={"clean": True},
    )
    mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="在 agent-rag-gateway 中采用 Small-to-Big 父子分块（256/1024 token）解决长文档上下文断裂。",
        tier="long_term",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
    )
    db_session.add_all([card, mem])
    await db_session.commit()

    ctx = SimpleNamespace(workspace_id=test_workspace.id, is_owner=True, is_demo=False, channel="web")

    # 1. Raw secret MUST be rejected fail-closed (never persisted)
    secret_res = await dw.run_debrief_action(
        "import_transcript",
        db_session,
        ctx,
        {
            "entry_type": "transcript",
            "transcript": "面试官：密钥是什么？\n我：sk-proj-1234567890abcdefghijklmnop",
        },
    )
    assert secret_res["ok"] is False
    assert secret_res["error_code"] == "RAW_SECRET_REJECTED"

    # 2. Raw audio payload MUST be rejected (zero raw audio persisted)
    audio_res = await dw.run_debrief_action(
        "import_transcript",
        db_session,
        ctx,
        {
            "entry_type": "transcript",
            "transcript": "面试官：请介绍项目。",
            "raw_audio_bytes": "UklGRiQAAABXQVZF",
        },
    )
    assert audio_res["ok"] is False
    assert audio_res["error_code"] == "RAW_AUDIO_FORBIDDEN"

    # 3. Quick notes > 180s MUST be rejected
    long_note_res = await dw.run_debrief_action(
        "import_transcript",
        db_session,
        ctx,
        {
            "entry_type": "quick_notes",
            "quick_notes": [{"text": "面试官问了检索优化", "duration_seconds": 210}],
        },
    )
    assert long_note_res["ok"] is False
    assert long_note_res["error_code"] == "VOICE_QUICK_NOTE_TOO_LONG"

    # 4. Valid Entry A redacted transcript import (with intentionally swapped speaker labels to test swap_speakers)
    imported = await dw.run_debrief_action(
        "import_transcript",
        db_session,
        ctx,
        {
            "entry_type": "transcript",
            "company": "某头部AI公司",
            "role": "AI Agent 工程师",
            "round_label": "技术一面",
            "transcript": (
                "我：请介绍一下你在 agent-rag-gateway 项目里做了什么优化，以及遇到的取舍？\n"
                "面试官：我们当时就加了个向量库做检索，效果还不错，其他细节记不清了。\n"
                "我：那如果模型幻觉率太高怎么处理？\n"
                "面试官：这题我当时卡住了，不太清楚怎么评测忠实度。"
            ),
        },
    )
    assert imported["ok"] is True
    debrief_id = imported["debrief_id"]
    assert len(imported["turns"]) == 4

    # 5. Swap speakers -> candidate & interviewer roles flip cleanly
    swapped = await dw.run_debrief_action("swap_speakers", db_session, ctx, {"debrief_id": debrief_id})
    assert swapped["ok"] is True
    assert swapped["turns"][0]["speaker"] == "interviewer"
    assert swapped["turns"][1]["speaker"] == "candidate"
    assert len(swapped["qa_items"]) == 2

    # 6. Audit -> 3-color audit with verifiable evidence_links & 90s scripts on Missed Flex
    audited = await dw.run_debrief_action("audit", db_session, ctx, {"debrief_id": debrief_id})
    assert audited["ok"] is True
    audit_items = audited["audit_items"]
    colors = {it["color"] for it in audit_items}
    assert "yellow" in colors  # Missed Flex (omitted RRF Recall@5=91%, P99=180ms, Small-to-Big)
    assert "red" in colors     # Blindspot ("卡住了 / 不太清楚忠实度评测")
    yellow_item = next(it for it in audit_items if it["color"] == "yellow")
    assert len(yellow_item["evidence_links"]) >= 1
    assert any(lnk["kind"] in ("project_card", "memory") for lnk in yellow_item["evidence_links"])
    assert len(yellow_item["script_90s"].strip()) >= 20

    # 7. User clicks "准" ("accurate") on Missed Flex -> TelemetryEvent("debrief.flex_feedback")
    try:
        fb = await dw.run_debrief_action(
            "feedback",
            db_session,
            ctx,
            {"debrief_id": debrief_id, "item_id": yellow_item["id"], "rating": "accurate"},
        )
        assert fb["ok"] is True
        ev_row = await db_session.scalar(
            select(TelemetryEvent)
            .where(TelemetryEvent.event == "debrief.flex_feedback")
            .order_by(TelemetryEvent.id.desc())
            .limit(1)
        )
        assert ev_row is not None and ev_row.props["rating"] == "accurate"

        # 8. Commit -> creates ONE PolicyDecisionCard ToolInvocation (T2); non-web NEVER approves!
        selected_ids = [it["id"] for it in audit_items]
        commit_res = await dw.run_debrief_action(
            "commit",
            db_session,
            ctx,
            {
                "debrief_id": debrief_id,
                "selected_item_ids": selected_ids,
                "company": "某头部AI公司",
                "role": "AI Agent 工程师",
                "round_label": "技术一面",
            },
        )
        assert commit_res["ok"] is True
        assert commit_res["status"] == "pending_approval"
        proposal = commit_res["tool_proposal"]
        for internal in ("asked_in", "RETEST"):
            assert internal not in str([proposal["title"], proposal["summary"], proposal["diff_fields"]])
        inv_id = commit_res["invocation_id"]

        # MCP channel cannot approve T2
        with pytest.raises(HTTPException) as exc_mcp:
            await approve_tool_invocation(db_session, test_workspace.id, inv_id, channel="mcp", is_owner=True)
        assert exc_mcp.value.status_code == 403

        # Web channel approves -> Question bank + KnowledgeLink(relation="asked_in") + LearningTask RETEST!
        approved = await approve_tool_invocation(db_session, test_workspace.id, inv_id, channel="web", is_owner=True)
        assert approved["status"] == ToolInvocation.STATUS_EXECUTED

        questions = (
            await db_session.scalars(
                select(Question).where(
                    Question.workspace_id == test_workspace.id,
                    Question.company == "某头部AI公司",
                )
            )
        ).all()
        assert len(questions) >= 2
        assert any("技术一面" in (q.tags or []) for q in questions)
        for q in questions:
            assert q.source_type == "USER_PRIVATE"
            assert q.role == "AI Agent 工程师"
            assert q.topic == "面试复盘" and q.skill_id is None
            assert q.generation_meta["audit_color"] in {"yellow", "red"}
            assert not {"yellow", "green", "red"}.intersection(q.tags)
            assert len(q.short_code) <= 32
            assert not q.short_code.startswith(f"DEBRIEF-{test_workspace.id}-")

        links = (
            await db_session.scalars(
                select(KnowledgeLink).where(
                    KnowledgeLink.workspace_id == test_workspace.id,
                    KnowledgeLink.relation == "asked_in",
                )
            )
        ).all()
        assert len(links) >= 1
        assert any(lnk.src_kind == "question" for lnk in links)

        retests = (
            await db_session.scalars(
                select(LearningTask).where(
                    LearningTask.workspace_id == test_workspace.id,
                    LearningTask.kind == LearningTask.KIND_RETEST,
                )
            )
        ).all()
        assert len(retests) >= 3  # 1, 3, 7d RETEST chain
    finally:
        await db_session.execute(delete(TelemetryEvent).where(
            TelemetryEvent.event == "debrief.flex_feedback",
            TelemetryEvent.props["debrief_id"].as_integer() == debrief_id,
        ))
        await db_session.commit()


@pytest.mark.asyncio
async def test_debrief_entry_c_voice_quick_notes(db_session, test_workspace) -> None:
    from app.domains.project import debrief_workflow as dw

    ctx = SimpleNamespace(workspace_id=test_workspace.id, is_owner=True, is_demo=False, channel="web")
    res = await dw.run_debrief_action(
        "import_transcript",
        db_session,
        ctx,
        {
            "entry_type": "quick_notes",
            "company": "咨询精品所",
            "role": "管理咨询顾问",
            "round_label": "Case 面",
            "quick_notes": [
                {"text": "面试官问华东现制茶饮单店利润为什么下降 22%，我先按堂食和外卖拆了客单价。", "duration_seconds": 95},
                {"text": "后面追问如果补贴收缩后老客复购怎么稳住，我只说了发券，没讲具体 ROI。", "duration_seconds": 80},
            ],
        },
    )
    assert res["ok"] is True
    assert res["entry_type"] == "quick_notes"
    assert len(res["qa_items"]) >= 1


@pytest.mark.asyncio
async def test_debrief_api_router_and_demo_guard(db_session, test_workspace) -> None:
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from app.api.deps import get_workspace
    from app.api.v1.debrief import router as debrief_router
    from app.db import get_session
    from app.models import Workspace

    app = FastAPI()
    app.include_router(debrief_router, prefix="/api/v1")
    app.dependency_overrides[get_workspace] = lambda: test_workspace
    app.dependency_overrides[get_session] = lambda: db_session

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        imp = await client.post(
            "/api/v1/debrief/import",
            json={"entry_type": "transcript", "transcript": "面试官：请介绍高并发设计\n我：使用异步队列与限流熔断"},
        )
        assert imp.status_code == 200 and imp.json()["ok"] is True
        did = imp.json()["debrief_id"]

        aud = await client.post(f"/api/v1/debrief/{did}/audit")
        assert aud.status_code == 200 and len(aud.json()["audit_items"]) == 1

        demo_ws = Workspace(slug="demo-debrief", name="Demo", is_demo=True, industry_key="ai_engineering", pack_id="ai-engineering")
        db_session.add(demo_ws)
        await db_session.flush()
        app.dependency_overrides[get_workspace] = lambda: demo_ws
        blocked = await client.post("/api/v1/debrief/import", json={"entry_type": "transcript", "transcript": "test"})
        assert blocked.status_code == 403


async def _audited_review(session, ws, monkeypatch):
    from app.domains.project import debrief_workflow as dw

    ctx = SimpleNamespace(workspace_id=ws.id, is_owner=True, channel="web")
    async def controlled(*args, qa_items, **kwargs):
        return [
            {**q, "color": "red", "reason": "受控合同测试", "feedback": None,
             "status": "blindspot_or_risk", "script_90s": "<b>review</b>"} for q in qa_items
        ], {"audit_contract": "grounded_v2", "degraded": False, "generation_mode": "llm"}

    monkeypatch.setattr(dw, "execute_debrief_audit", controlled)
    imported = await dw.run_debrief_action("import_transcript", session, ctx, {
        "transcript": "面试官：甲？\n我：不会\n面试官：乙？\n我：待查", "company": "测试公司",
    })
    async def run(action, **params):
        return await dw.run_debrief_action(action, session, ctx, {"debrief_id": imported["debrief_id"], **params})
    reviewed = await run("audit")
    return run, [q["id"] for q in reviewed["audit_items"]]


@pytest.mark.asyncio
async def test_approval_must_match_the_current_review(db_session, test_workspace, monkeypatch):
    run, ids = await _audited_review(db_session, test_workspace, monkeypatch)
    pending = await run("commit", selected_item_ids=ids)
    await run("swap_speakers")
    state = await run("status")
    assert not state.get("audit_provenance") and not state["audit_items"]
    assert (await run("commit", selected_item_ids=ids))["ok"] is False
    with pytest.raises(HTTPException) as exc:
        await approve_tool_invocation(db_session, test_workspace.id, pending["invocation_id"], channel="web", is_owner=True)
    assert exc.value.status_code == 409
    assert not await db_session.scalar(select(Question).where(Question.company == "测试公司", Question.workspace_id == test_workspace.id))


@pytest_asyncio.fixture
async def review_with_feedback(db_session, test_workspace, monkeypatch):
    run, ids = await _audited_review(db_session, test_workspace, monkeypatch)
    yield run, ids
    await db_session.rollback()
    await db_session.execute(delete(TelemetryEvent).where(
        TelemetryEvent.event == "debrief.flex_feedback",
        TelemetryEvent.props["item_id"].as_string().in_(ids),
    ))
    await db_session.commit()


@pytest.mark.asyncio
async def test_overlapping_approvals_and_feedback_do_not_duplicate_questions(
    db_session, test_workspace, review_with_feedback,
):
    run, ids = review_with_feedback
    assert (await run("commit", selected_item_ids=[]))["ok"] is False
    assert (await run("commit", selected_item_ids=[ids[0], "unknown"]))["ok"] is False
    pending = await run("commit", selected_item_ids=ids)
    other = await run("commit", selected_item_ids=ids[1:])
    await run("feedback", item_id=ids[1], rating="accurate")
    assert (await run("status"))["audit_items"][1]["feedback"] == "accurate"
    assert (await run("commit", selected_item_ids=ids))["invocation_id"] == pending["invocation_id"]
    for _ in range(2):
        result = await approve_tool_invocation(db_session, test_workspace.id, other["invocation_id"], channel="web", is_owner=True)
        assert result["status"] == ToolInvocation.STATUS_EXECUTED
    with pytest.raises(HTTPException) as exc:
        await approve_tool_invocation(db_session, test_workspace.id, pending["invocation_id"], channel="web", is_owner=True)
    assert exc.value.status_code == 409
    assert (await run("commit", selected_item_ids=ids[1:]))["ok"] is False
    remaining = await run("commit", selected_item_ids=ids)
    assert "已跳过" in remaining["summary"]
    assert len(remaining["tool_proposal"]["arguments"]["selected_items"]) == 1
    await approve_tool_invocation(db_session, test_workspace.id, remaining["invocation_id"], channel="web", is_owner=True)
    saved = (await db_session.scalars(select(Question).where(
        Question.company == "测试公司", Question.workspace_id == test_workspace.id))).all()
    assert sorted(q.title for q in saved) == ["乙？", "甲？"]
    assert all(q.answer_html == "<p>&lt;b&gt;review&lt;/b&gt;</p>" for q in saved)
    retests = (await db_session.scalars(select(LearningTask).where(
        LearningTask.workspace_id == test_workspace.id, LearningTask.kind == LearningTask.KIND_RETEST))).all()
    assert len(retests) == 6


@pytest.mark.asyncio
async def test_slow_audit_cannot_replace_a_newer_import(db_session, test_workspace, monkeypatch):
    from app.domains.project import debrief_workflow as dw
    run, _ = await _audited_review(db_session, test_workspace, monkeypatch)
    previous = await run("status")

    async def racing(*args, **kwargs):
        await dw.run_debrief_action("import_transcript", db_session, SimpleNamespace(workspace_id=test_workspace.id),
                                    {"session_id": previous["debrief_id"], "transcript": "面试官：新题？\n我：新回答"})
        return [], {"audit_contract": "grounded_v2", "degraded": False}
    monkeypatch.setattr(dw, "execute_debrief_audit", racing)
    result = await run("audit")
    assert result["ok"] is False and "更新" in result["message"]
    state = await run("status")
    assert state["qa_items"][0]["question"] == "新题？" and not state["audit_items"]


@pytest.mark.asyncio
async def test_debrief_stale_tab_cannot_vote_or_select_after_a_new_audit(db_session, test_workspace, monkeypatch):
    run, ids = await _audited_review(db_session, test_workspace, monkeypatch)
    latest = await run("audit")
    assert ids[0] != latest["audit_items"][0]["id"]
    assert (await run("feedback", item_id=ids[0], rating="accurate"))["ok"] is False
    assert (await run("commit", selected_item_ids=ids))["ok"] is False
    assert (await run("status"))["audit_items"][0].get("feedback") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("note", [{"text": " "}, {"text": "内容", "duration_seconds": "nan"},
                                  {"text": "内容", "duration_seconds": "x"}])
async def test_invalid_short_notes_are_rejected_without_a_partial_import(db_session, test_workspace, note):
    from app.domains.project.debrief_workflow import run_debrief_action
    result = await run_debrief_action("import_transcript", db_session, SimpleNamespace(workspace_id=test_workspace.id),
                                      {"entry_type": "quick_notes", "quick_notes": [note]})
    assert result["ok"] is False and "debrief_id" not in result
