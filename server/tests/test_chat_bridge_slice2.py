"""Slice 2 regressions: srs_card FSRS-4.5 loop, daily_plan aggregation, plan_task reschedule/delete, exam.start_retest."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.harness.tools import get_study_chat_native_tools
from app.ai.harness.tools.generic.resource_tools import (
    GetResourceArgs,
    ProposeResourceChangeArgs,
    QueryResourcesArgs,
    get_resource_tool,
    propose_resource_change_tool,
    query_resources_tool,
)
from app.ai.harness.tools.generic.search_links import (
    build_exam_url,
    build_plan_item_url,
    build_srs_card_url,
)
from app.ai.harness.tools.generic.errors import write_config_audit_log
from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.domains.config_control.audit import undo_config_audit
from app.domains.study.curriculum.srs import compute_next_srs_state, utcnow
from app.domains.study.daily_plan_resource import (
    delete_plan_task_op,
    reschedule_plan_task_op,
    undo_delete_plan_task,
    undo_reschedule_plan_task,
)
from app.domains.study.srs_ops import (
    create_srs_card_op,
    delete_srs_card_op,
    undo_create_srs_card,
    undo_delete_srs_card,
    undo_review_srs_card,
    undo_update_srs_card,
)
from app.models import (
    ConfigAuditLog,
    Exam,
    ExamQuestion,
    LearningGoal,
    LearningTask,
    Question,
    Skill,
    StudyCard,
    StudyCardEvent,
    StudyNote,
    StudyNoteVersion,
    StudySession,
    Trace,
    Workspace,
)
from app.models.question import SOURCE_PRIVATE

_LOCAL_TZ = timezone(timedelta(hours=8))


def _ctx(ws_id: int, *, session_id: int | None = None) -> AgentToolContext:
    return AgentToolContext(workspace_id=ws_id, session_id=session_id, is_owner=True)


async def _seed_note_and_cards(db_session, ws: Workspace, *, title: str = "05B 混合检索精讲"):
    now = utcnow()
    sess = StudySession(workspace_id=ws.id, title=title)
    db_session.add(sess)
    await db_session.flush()
    note = StudyNote(
        workspace_id=ws.id,
        origin_session_id=sess.id,
        title=title,
        kind="curriculum",
        topic_id="rag_retrieval",
        order_no=1,
        mastery_status="IN_PROGRESS",
        updated_at=now,
    )
    db_session.add(note)
    await db_session.flush()
    ver = StudyNoteVersion(
        note_id=note.id,
        title=title,
        body="## 混合检索\n\nBM25 与向量检索通过 RRF 倒数排名融合。",
        author="CURRICULUM",
        model="seed",
        sources=[],
        session_ids=[sess.id],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id

    due_card = StudyCard(
        workspace_id=ws.id,
        note_id=note.id,
        version_id=ver.id,
        topic_id="rag_retrieval",
        question="为什么 RRF 不需要归一化 BM25 与 Cosine 分数？",
        answer="SECRET_ANSWER_RRF_RANK_ONLY: 因为只依赖排名倒数 1/(k+rank)。",
        knowledge_point="RRF 倒数排名融合",
        status="ACTIVE",
        stage=1,
        interval_days=2,
        streak=1,
        lapses=0,
        last_reviewed_at=now - timedelta(days=3),
        next_review_at=now - timedelta(hours=2),
    )
    weak_card = StudyCard(
        workspace_id=ws.id,
        note_id=note.id,
        version_id=ver.id,
        topic_id="rag_retrieval",
        question="Dense Retrieval 出现零召回如何排查？",
        answer="SECRET_ANSWER_ZERO_RECALL: 检查向量维度、切块与过滤条件。",
        knowledge_point="向量召回排查",
        status="ACTIVE",
        stage=0,
        interval_days=0,
        streak=0,
        lapses=2,
        weak_tags=["漏答过滤条件"],
        next_review_at=now + timedelta(days=5),
    )
    future_card = StudyCard(
        workspace_id=ws.id,
        note_id=note.id,
        version_id=ver.id,
        topic_id="rag_retrieval",
        question="HNSW 的 efSearch 参数影响什么？",
        answer="SECRET_ANSWER_HNSW: 召回率与检索延迟权衡。",
        knowledge_point="HNSW 参数",
        status="ACTIVE",
        stage=2,
        interval_days=10,
        streak=2,
        lapses=0,
        next_review_at=now + timedelta(days=8),
    )
    db_session.add_all([due_card, weak_card, future_card])
    await db_session.flush()
    return sess, note, ver, due_card, weak_card, future_card


def test_constant_tool_ceiling_and_link_helpers():
    ensure_plugins_bootstrapped()
    tools = get_study_chat_native_tools()
    assert len(tools) <= 19
    assert build_srs_card_url(12, srs_filter="due") == "/chat?study_note=12&tab=srs&srs_filter=due"
    assert build_srs_card_url(12, srs_filter="weak") == "/chat?study_note=12&tab=srs&srs_filter=weak"
    assert build_srs_card_url(12, srs_filter="bogus") == "/chat?study_note=12&tab=srs&srs_filter=due"
    assert build_exam_url(34) == "/exam/34"
    assert build_plan_item_url("retest", task_id=7) == "/chat?skill=exam&retest_task_id=7"
    assert build_plan_item_url("lesson", note_id=9) == "/chat?study_note=9&tab=read"
    assert build_plan_item_url("mock", key="sprint:m1") == "/chat?skill=mock&item=sprint:m1"


def test_fsrs_easy_rating_outpaces_good_and_hard():
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    # Initial card (stage 0)
    tr_init_good = compute_next_srs_state(stage=0, interval_days=0, streak=0, lapses=0, rating="good", now=now)
    tr_init_easy = compute_next_srs_state(stage=0, interval_days=0, streak=0, lapses=0, rating="easy", now=now)
    assert tr_init_easy.interval_days > tr_init_good.interval_days == 1

    # Reviewed card (stage 2, interval 6)
    tr_hard = compute_next_srs_state(
        stage=2, interval_days=6, streak=2, lapses=0, rating="hard", now=now, last_reviewed_at=now - timedelta(days=6),
    )
    tr_good = compute_next_srs_state(
        stage=2, interval_days=6, streak=2, lapses=0, rating="good", now=now, last_reviewed_at=now - timedelta(days=6),
    )
    tr_easy = compute_next_srs_state(
        stage=2, interval_days=6, streak=2, lapses=0, rating="easy", now=now, last_reviewed_at=now - timedelta(days=6),
    )
    tr_again = compute_next_srs_state(
        stage=2, interval_days=6, streak=2, lapses=0, rating="again", now=now, last_reviewed_at=now - timedelta(days=6),
    )
    assert tr_again.interval_days == 0 and tr_again.delay_minutes == 10 and tr_again.lapses == 1
    assert tr_hard.interval_days < tr_good.interval_days < tr_easy.interval_days


@pytest.mark.asyncio
async def test_srs_card_query_hides_answer_and_supports_scopes_and_aliases(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    other_ws = Workspace(slug=f"other-srs-{uuid4().hex[:6]}", name="Other")
    db_session.add(other_ws)
    await db_session.flush()

    _, note, _, due_card, weak_card, future_card = await _seed_note_and_cards(db_session, test_workspace)
    await _seed_note_and_cards(db_session, other_ws, title="他租户笔记")

    ctx = _ctx(test_workspace.id)
    due_res = await query_resources_tool(
        db_session, ctx, QueryResourcesArgs(kind="srs_cards", filters={"scope": "due"}, limit=20)
    )
    assert due_res["ok"] is True
    assert due_res["kind"] == "srs_card"
    assert due_res["due_total"] == 1
    assert [it["id"] for it in due_res["items"]] == [due_card.id]
    assert "answer" not in due_res["items"][0]
    assert "SECRET_ANSWER" not in str(due_res["items"][0])
    assert due_res["items"][0]["url"] == f"/chat?study_note={note.id}&tab=srs&srs_filter=due"

    # List search must NOT probe hidden answer text (zero boolean-oracle spoiler leaks)
    ans_search = await query_resources_tool(
        db_session, ctx, QueryResourcesArgs(kind="srs_card", filters={"scope": "all", "query": "SECRET_ANSWER_HNSW"})
    )
    assert ans_search["items"] == []

    # Question/knowledge_point search still works cleanly
    kp_search = await query_resources_tool(
        db_session, ctx, QueryResourcesArgs(kind="srs_card", filters={"scope": "all", "query": "HNSW"})
    )
    assert [it["id"] for it in kp_search["items"]] == [future_card.id]
    assert "answer" not in kp_search["items"][0]

    # Weak scope returns card with lapses > 0 or weak_tags
    weak_res = await query_resources_tool(
        db_session, ctx, QueryResourcesArgs(kind="srs_card", filters={"scope": "weak"})
    )
    assert [it["id"] for it in weak_res["items"]] == [weak_card.id]
    assert weak_res["items"][0]["url"] == f"/chat?study_note={note.id}&tab=srs&srs_filter=weak"

    # Single card get reveals reference answer + all 4 FSRS rating previews
    detail = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="srs_card", id=due_card.id))
    assert detail["ok"] is True
    assert detail["item"]["answer"].startswith("SECRET_ANSWER_RRF_RANK_ONLY")
    assert set(detail["item"]["next_intervals"].keys()) == {"again", "hard", "good", "easy"}

    # Cross-workspace isolation
    foreign = await get_resource_tool(db_session, _ctx(other_ws.id), GetResourceArgs(kind="srs_card", id=due_card.id))
    assert foreign["ok"] is False and foreign["error_code"] == "RESOURCE_NOT_FOUND"

    # Active 3-question mastery gate hides reference answer from read-only get_resource
    gate_sess = StudySession(
        workspace_id=test_workspace.id,
        title="Mastery Gate Session",
        context={"study_mastery": {"active": True, "card_ids": [due_card.id], "note_id": note.id}},
    )
    db_session.add(gate_sess)
    await db_session.flush()
    gated_detail = await get_resource_tool(
        db_session, _ctx(test_workspace.id, session_id=gate_sess.id), GetResourceArgs(kind="srs_card", id=due_card.id)
    )
    assert gated_detail["ok"] is True
    assert "answer" not in gated_detail["item"]
    assert gated_detail["item"].get("answer_restricted") is True


@pytest.mark.asyncio
async def test_srs_card_review_t1_idempotent_undo_and_conflict(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    sess, note, _, due_card, _, _ = await _seed_note_and_cards(db_session, test_workspace)
    ctx = _ctx(test_workspace.id, session_id=sess.id)

    orig_stage = due_card.stage
    orig_interval = due_card.interval_days
    orig_next_review = due_card.next_review_at

    rev = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="srs_card",
            op="review",
            params={"card_id": due_card.id, "rating": "good", "request_id": "req-sl2-1"},
        ),
    )
    assert rev["ok"] is True
    assert rev["status"] == "applied"
    assert rev["audit_id"] > 0
    assert rev["undo_supported"] is True
    assert rev["stage"] == orig_stage + 1
    assert rev["interval_days"] > orig_interval
    assert rev["_client_effects"] == [{"type": "refresh_context"}]
    assert rev["url"] == f"/chat?study_note={note.id}&tab=srs&srs_filter=due"

    await db_session.refresh(due_card)
    assert due_card.stage == orig_stage + 1
    assert due_card.next_review_at > orig_next_review

    # Replay same request_id + rating is idempotent
    replay = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="srs_card",
            op="review",
            params={"card_id": due_card.id, "rating": "good", "request_id": "req-sl2-1"},
        ),
    )
    assert replay["ok"] is True and replay.get("deduplicated") is True

    # Undo through real ConfigAuditLog redaction -> undo_config_audit path
    await undo_config_audit(db_session, test_workspace, rev["audit_id"], is_owner=True)
    await db_session.refresh(due_card)
    assert due_card.stage == orig_stage
    assert due_card.interval_days == orig_interval
    assert due_card.lapses == 0
    assert due_card.streak == 1
    ev_after = await db_session.scalar(
        select(StudyCardEvent).where(StudyCardEvent.card_id == due_card.id, StudyCardEvent.request_id == "req-sl2-1")
    )
    assert ev_after is None

    # Blank request_id falls back cleanly instead of colliding on empty string
    r_blank1 = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="srs_card", op="review", params={"card_id": due_card.id, "rating": "hard", "request_id": "   "})
    )
    r_blank2 = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="srs_card", op="review", params={"card_id": due_card.id, "rating": "easy", "request_id": "   "})
    )
    assert r_blank1["ok"] is True and r_blank2["ok"] is True

    # session.write_mode=readonly denies T1 review writes
    ro_ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=sess.id, is_owner=True, session_write_mode="readonly")
    ro_denied = await propose_resource_change_tool(
        db_session, ro_ctx, ProposeResourceChangeArgs(kind="srs_card", op="review", params={"card_id": due_card.id, "rating": "good"})
    )
    assert ro_denied["ok"] is False and ro_denied["status"] == "error"

    # Conflict protection if card changes before undo
    due_card.lapses = 9
    await db_session.flush()
    with pytest.raises(HTTPException) as exc:
        await undo_review_srs_card(db_session, ctx, r_blank2["before"], expected_after=r_blank2["after"])
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_srs_card_create_update_delete_lifecycle_and_t2_gating(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    sess = StudySession(workspace_id=test_workspace.id, title="聊天制卡会话")
    db_session.add(sess)
    await db_session.flush()
    ctx = _ctx(test_workspace.id, session_id=sess.id)

    # T2 approval required for create & delete via propose_resource_change_tool
    pending_create = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="srs_card",
            op="create",
            params={"question": "BM25 k1 控制什么？", "answer": "词频饱和度。", "knowledge_point": "BM25 k1"},
        ),
    )
    assert pending_create["status"] == "pending_approval"

    # Direct op execution without note_id creates hidden anchor note + active card
    created = await create_srs_card_op(
        db_session,
        ctx,
        {"question": "BM25 b 控制什么？", "answer": "文档长度归一化。", "knowledge_point": "BM25 b"},
    )
    cid = created["after"]["id"]
    anchor_note_id = created["before"]["created_note_id"]
    anchor_note = await db_session.get(StudyNote, anchor_note_id)
    anchor_sess_id = anchor_note.origin_session_id
    assert anchor_note_id is not None and created["before"]["created_anchor_session"] is True

    # Write real ConfigAuditLog entry (runs redact_sensitive_payload) for create
    create_audit = await write_config_audit_log(
        db_session, ctx=ctx, domain="srs_card", action="resource.srs_card.create",
        summary="create card", risk_tier="T2", target_ref=f"srs_card:{cid}",
        before={"_undo_kind": "resource_op", "_resource_kind": "srs_card", "_undo_op": "create", "op": "create", "before": created["before"]},
        after={"op": "create", "after": created["after"]}, undo_supported=True,
    )

    # Update T1 + answer_sha256 conflict detection + real undo_config_audit
    upd = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="srs_card",
            op="update",
            params={"card_id": cid, "knowledge_point": "BM25 长度惩罚 b", "answer": "控制文档长度归一化力度。"},
        ),
    )
    assert upd["ok"] is True and upd["status"] == "applied"
    card = await db_session.get(StudyCard, cid)
    orig_ans = card.answer
    card.answer = "并发改写的新答案"
    await db_session.flush()
    with pytest.raises(HTTPException) as ans_conflict:
        await undo_update_srs_card(db_session, ctx, upd["before"], expected_after=upd["after"])
    assert ans_conflict.value.status_code == 409
    card.answer = orig_ans
    await db_session.flush()
    await undo_config_audit(db_session, test_workspace, upd["audit_id"], is_owner=True)
    await db_session.refresh(card)
    assert card.knowledge_point == "BM25 b"
    assert card.answer == "文档长度归一化。"

    # Updating FROM an oversized answer (>4096B) marks undo_supported=False (never advertises broken undo)
    long_upd = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="srs_card",
            op="update",
            params={"card_id": cid, "answer": "长答案" * 1500},
        ),
    )
    assert long_upd["ok"] is True and long_upd.get("undo_supported") is True
    over_long_prev_upd = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="srs_card",
            op="update",
            params={"card_id": cid, "answer": "文档长度归一化。"},
        ),
    )
    assert over_long_prev_upd["ok"] is True and over_long_prev_upd.get("undo_supported") is False
    # Verify card answer is back to original short answer for create_audit undo below
    await db_session.refresh(card)
    assert card.answer == "文档长度归一化。"

    # Delete T2 proposal check
    pending_del = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="srs_card", op="delete", params={"card_id": cid})
    )
    assert pending_del["status"] == "pending_approval"

    # Direct delete + real undo_config_audit (canonical lock order + expected_after)
    deleted = await delete_srs_card_op(db_session, ctx, {"card_id": cid})
    del_audit = await write_config_audit_log(
        db_session, ctx=ctx, domain="srs_card", action="resource.srs_card.delete",
        summary="delete card", risk_tier="T2", target_ref=f"srs_card:{cid}",
        before={"_undo_kind": "resource_op", "_resource_kind": "srs_card", "_undo_op": "delete", "op": "delete", "before": deleted["before"]},
        after={"op": "delete", "after": deleted["after"]}, undo_supported=True,
    )
    await db_session.refresh(card)
    assert card.status == "DELETED"
    await undo_config_audit(db_session, test_workspace, del_audit.id, is_owner=True)
    await db_session.refresh(card)
    assert card.status == "ACTIVE"

    # Undo create via real undo_config_audit deletes BOTH orphan note AND hidden anchor StudySession!
    await undo_config_audit(db_session, test_workspace, create_audit.id, is_owner=True)
    assert await db_session.get(StudyNote, anchor_note_id) is None
    assert await db_session.get(StudySession, anchor_sess_id) is None


@pytest.mark.asyncio
async def test_daily_plan_aggregates_readonly_and_plan_task_reschedule_delete(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    today = datetime.now(_LOCAL_TZ).date()
    orig_prefs = dict(test_workspace.preferences or {})

    _, note, _, _, _, _ = await _seed_note_and_cards(db_session, test_workspace)
    skill = await db_session.scalar(select(Skill).limit(1))
    if skill is None:
        skill = Skill(key=f"rag_{uuid4().hex[:4]}", name="RAG 检索", description="test")
        db_session.add(skill)
        await db_session.flush()

    saved_task = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="整理 05B RRF 实验数据",
        kind=LearningTask.KIND_PRACTICE,
        status=LearningTask.STATUS_PENDING,
        est_minutes=30,
        due_date=today,
        acceptance="产出对比表格",
    )
    retest_task = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="05B 异题复测",
        kind=LearningTask.KIND_RETEST,
        status=LearningTask.STATUS_PENDING,
        est_minutes=15,
        due_date=today,
        acceptance="独立新题作答",
    )
    db_session.add_all([saved_task, retest_task])
    await db_session.flush()

    ctx = _ctx(test_workspace.id)
    plan_res = await query_resources_tool(
        db_session,
        ctx,
        QueryResourcesArgs(kind="schedule", filters={"date": today.isoformat(), "days": 7}),
    )
    assert plan_res["ok"] is True
    assert plan_res["kind"] == "daily_plan"
    assert len(plan_res["items"]) == 7
    assert plan_res["due_srs"]["total"] == 1
    assert plan_res["due_srs"]["by_topic"][0]["note_id"] == note.id
    assert plan_res["due_srs"]["by_topic"][0]["url"] == f"/chat?study_note={note.id}&tab=srs&srs_filter=due"
    assert any(rt["task_id"] == retest_task.id and rt["url"] == f"/chat?skill=exam&retest_task_id={retest_task.id}" for rt in plan_res["due_retests"])
    assert any(ls["note_id"] == note.id and ls["url"] == f"/chat?study_note={note.id}&tab=read" for ls in plan_res["recommended_lessons"])
    # Read-only invariant: preferences untouched
    await db_session.refresh(test_workspace)
    assert dict(test_workspace.preferences or {}) == orig_prefs

    single_day = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="daily_plan", id="today"))
    assert single_day["ok"] is True and single_day["item"]["date"] == today.isoformat()
    bad_day = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="daily_plan", id="not-a-date"))
    assert bad_day["ok"] is False and bad_day["error_code"] == "RESOURCE_NOT_FOUND"
    trailing_day = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="daily_plan", id="2026-12-30xyz"))
    assert trailing_day["ok"] is False and trailing_day["error_code"] == "RESOURCE_NOT_FOUND"

    # plan_task.reschedule (T1 + real undo_config_audit)
    resched = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(kind="plan_task", op="reschedule", params={"task_id": saved_task.id, "delay_days": 3}),
    )
    assert resched["ok"] is True and resched["status"] == "applied"
    await db_session.refresh(saved_task)
    assert saved_task.due_date == today + timedelta(days=3)
    await undo_config_audit(db_session, test_workspace, resched["audit_id"], is_owner=True)
    await db_session.refresh(saved_task)
    assert saved_task.due_date == today

    # Deleting a task linked to LearningGoal is rejected
    linked_goal = LearningGoal(
        workspace_id=test_workspace.id,
        source_task_id=saved_task.id,
        origin_key=f"sl2-goal-{uuid4().hex[:6]}",
        skill_ids=[skill.id],
        target_behavior="完成实验数据对比",
        success_criteria_version="v1",
        status="ACTIVE",
    )
    db_session.add(linked_goal)
    await db_session.flush()
    with pytest.raises(ValueError):
        await delete_plan_task_op(db_session, ctx, {"task_id": saved_task.id})
    await db_session.delete(linked_goal)
    await db_session.flush()

    # plan_task.delete (T2 approval + direct delete + truncated-snapshot guard + undo)
    pending_del = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="plan_task", op="delete", params={"task_id": saved_task.id})
    )
    assert pending_del["status"] == "pending_approval"
    deleted = await delete_plan_task_op(db_session, ctx, {"task_id": saved_task.id})
    assert await db_session.get(LearningTask, saved_task.id) is None
    with pytest.raises(HTTPException) as trunc_exc:
        await undo_delete_plan_task(db_session, ctx, {**deleted["before"], "why": "abc\n...[TRUNCATED_AT_64KB]"})
    assert trunc_exc.value.status_code == 409
    await undo_delete_plan_task(db_session, ctx, deleted["before"])
    restored = await db_session.get(LearningTask, saved_task.id)
    assert restored is not None and restored.title == saved_task.title


@pytest.mark.asyncio
async def test_exam_start_retest_workflow_launches_reuses_and_validates(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    today = datetime.now(_LOCAL_TZ).date()
    tag = uuid4().hex[:6]

    skill = Skill(key=f"retest_sl2_{tag}", name=f"复测域 {tag}", description="test")
    db_session.add(skill)
    await db_session.flush()
    q = Question(
        workspace_id=test_workspace.id,
        short_code=f"SL2-RT-{tag}",
        title=f"异题复测题 {tag}：请解释两阶段提交与 Outbox 模式的权衡",
        qtype="open",
        topic="分布式事务",
        difficulty=3,
        skill_id=skill.id,
        source_type=SOURCE_PRIVATE,
        rubric={"max_points": 5, "points": [{"title": "一致性权衡", "detail": "比较 2PC 阻塞与 Outbox 最终一致性"}]},
    )
    due_rt = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="到期复测任务",
        kind=LearningTask.KIND_RETEST,
        status=LearningTask.STATUS_PENDING,
        due_date=today,
        acceptance="独立新题作答",
    )
    future_rt = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="未到期复测任务",
        kind=LearningTask.KIND_RETEST,
        status=LearningTask.STATUS_PENDING,
        due_date=today + timedelta(days=5),
        acceptance="独立新题作答",
    )
    done_rt = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="已完成复测任务",
        kind=LearningTask.KIND_RETEST,
        status=LearningTask.STATUS_DONE,
        due_date=today,
    )
    db_session.add_all([q, due_rt, future_rt, done_rt])
    await db_session.flush()

    ctx = _ctx(test_workspace.id)
    # Guardrails
    err_future = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="exam", action="start_retest", params={"task_id": future_rt.id})
    )
    assert err_future["ok"] is False and err_future["error_code"] == "RETEST_NOT_DUE"

    err_done = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="exam", action="start_retest", params={"task_id": done_rt.id})
    )
    assert err_done["ok"] is False and err_done["error_code"] == "RETEST_ALREADY_DONE"

    # Launch fresh retest exam
    started = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="exam", action="start_retest", params={"task_id": due_rt.id})
    )
    assert started["ok"] is True
    assert started["reused"] is False
    exam_id = started["exam_id"]
    assert started["navigate_url"] == f"/exam/{exam_id}"
    assert started["_ui_config_card"]["link_to"] == f"/exam/{exam_id}"
    assert started["_client_effects"] == [{"type": "refresh_context"}]

    # ExamQuestion created with unseen question
    eqs = (await db_session.scalars(select(ExamQuestion).where(ExamQuestion.exam_id == exam_id))).all()
    assert len(eqs) == 1 and eqs[0].question_id == q.id

    # Repeat call reuses existing exam idempotently
    reused = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="exam", action="start_retest", params={"task_id": due_rt.id})
    )
    assert reused["ok"] is True and reused["reused"] is True and reused["exam_id"] == exam_id

    # Task linked to Exam cannot be deleted
    with pytest.raises(ValueError):
        await delete_plan_task_op(db_session, ctx, {"task_id": due_rt.id})

    # Verify registered action visible in registry
    assert "start_retest" in get_harness_registry().workflows.get("exam").actions

    # Non-RETEST open parent rejected; DONE parent spawns immediate retest_round=0 check
    open_parent = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="未完成学习任务",
        kind=LearningTask.KIND_PRACTICE,
        status=LearningTask.STATUS_PENDING,
        due_date=today,
    )
    done_parent = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        title="已完成学习任务",
        kind=LearningTask.KIND_PRACTICE,
        status=LearningTask.STATUS_DONE,
        completed_at=utcnow(),
        due_date=today,
    )
    q2 = Question(
        workspace_id=test_workspace.id,
        short_code=f"SL2-RT2-{tag}",
        title=f"即时复测新题 {tag}",
        qtype="open",
        topic="分布式事务",
        difficulty=3,
        skill_id=skill.id,
        source_type=SOURCE_PRIVATE,
        rubric={"max_points": 5, "points": [{"title": "幂等键设计", "detail": "去重表与退避重试边界"}]},
    )
    db_session.add_all([open_parent, done_parent, q2])
    await db_session.flush()
    err_open = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="exam", action="start_retest", params={"task_id": open_parent.id})
    )
    assert err_open["ok"] is False and err_open["error_code"] == "TASK_NOT_COMPLETED"
    imm = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="exam", action="start_retest", params={"task_id": done_parent.id})
    )
    assert imm["ok"] is True and imm["mode"] == "immediate" and imm["navigate_url"] == f"/exam/{imm['exam_id']}"

    # Savepoint rollback on NO_UNSEEN_RETEST_QUESTION: zero orphan round-0 task or leaked trace
    empty_skill = Skill(key=f"empty_rt_{tag}", name=f"空题库域 {tag}", description="empty")
    db_session.add(empty_skill)
    await db_session.flush()
    empty_parent = LearningTask(
        workspace_id=test_workspace.id,
        skill_id=empty_skill.id,
        title="无题库已完成任务",
        kind=LearningTask.KIND_PRACTICE,
        status=LearningTask.STATUS_DONE,
        completed_at=utcnow(),
        due_date=today,
    )
    db_session.add(empty_parent)
    await db_session.flush()
    traces_before = len((await db_session.scalars(select(Trace).where(Trace.workspace_id == test_workspace.id))).all())
    no_q = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="exam", action="start_retest", params={"task_id": empty_parent.id})
    )
    assert no_q["ok"] is False and no_q["error_code"] == "NO_UNSEEN_RETEST_QUESTION"
    orphan_check = await db_session.scalar(
        select(LearningTask).where(LearningTask.retest_of == empty_parent.id)
    )
    assert orphan_check is None
    traces_after = len((await db_session.scalars(select(Trace).where(Trace.workspace_id == test_workspace.id))).all())
    assert traces_after == traces_before
