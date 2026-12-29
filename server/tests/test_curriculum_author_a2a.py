"""Isolated PG tests for A2A Curriculum Authoring, 4-Layer Personalization, T2 Stale Memory Loop & MCP/Chat Workflow."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

from codekit.curriculum_validator import REDACTED_WALKTHROUGH_MARKER
import pytest
from sqlalchemy import select

from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.hitl import approve_tool_invocation
from app.ai.harness.tools.registry import AgentToolContext
from app.domains.config_control.cloud_source_policy import apply_cloud_source_transfer_setting
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.study.curriculum.author_cloud_runner import execute_cloud_concept_task
from app.domains.study.curriculum.author_service import (
    cancel_author_task,
    claim_author_task,
    create_author_task,
    handle_edge_author_completed_frame,
    list_available_runners,
    submit_author_artifact,
)
from app.domains.study.curriculum.importer import CurriculumLessonIn, import_curriculum_items
from app.domains.study.curriculum.personalization import build_learner_personalization_packet
from app.models.curriculum_author import CurriculumAuthorTask
from app.models.evidence import Evidence
from app.models.memory import MemoryItem
from app.models.skill import Skill, SkillState
from app.models.study_notes import StudyCard, StudyNote, StudyNoteVersion
from app.models.tool_invocation import ToolInvocation
from app.models.workspace import Workspace


def _build_valid_lesson_payload(
    *,
    external_key: str = "demo_react_loop",
    title: str = "Bounded ReAct 精讲",
    code_body: str | None = None,
    card_prefix: str = "demo_c",
    card_count: int = 10,
) -> dict:
    snippet = code_body or "\n".join([
        "class TurnFuse:",
        "    def __init__(self, timeout_s: float = 90.0) -> None:",
        "        self.deadline = time.monotonic() + timeout_s",
        "        self.tokens_used = 0",
        "    def remaining(self) -> float:",
        "        return max(0.0, self.deadline - time.monotonic())",
        "    def is_expired(self) -> bool:",
        "        return self.remaining() <= 0.5",
    ])
    pad = "详细工程原理解析、边界失效分析与生产级兜底权衡说明。" * 100

    def tb(obj: dict) -> str:
        return "```teaching-block\n" + json.dumps(obj, ensure_ascii=False, indent=2) + "\n```"

    def cw(i: int) -> str:
        return "```code-walkthrough\n" + json.dumps({
            "title": f"走读 {i}",
            "language": "python",
            "start_line": 10,
            "code_ref": {"repo": "agent-interview", "path": "server/app/ai/harness/loop/turn_fuse.py", "symbol": "TurnFuse", "start_line": 10, "end_line": 17},
            "code": snippet,
            "annotations": [
                {"lines": "10-12", "title": "单调截止时钟", "body": "免疫 NTP 校时跳变。", "tone": "accent"},
                {"lines": "16-17", "title": "超时判定", "body": "低于 0.5s 立即止损。", "tone": "pass"},
            ],
        }, ensure_ascii=False, indent=2) + "\n```"

    body = "\n\n".join([
        "## 一、痛点与架构 {#pain}",
        pad,
        tb({"id": "d1", "type": "diagram", "kind": "flow", "title": "架构", "summary": "主链路", "nodes": ["A", "B", "C"], "edges": [[0, 1], [1, 2]]}),
        "## 二、底层原理 {#principle}",
        tb({"id": "a1", "type": "analogy_card", "title": "类比", "summary": "总电闸", "core_intuition": "外层熔断", "analogy": "实验室配电箱"}),
        tb({"id": "f1", "type": "formula_breakdown", "title": "公式", "summary": "墙钟夹紧", "latex": "T = D - t", "terms": [{"symbol": "D", "title": "死线", "explanation": "截止时间"}]}),
        tb({"id": "s1", "type": "step_stepper", "title": "推演", "summary": "三步", "steps": [{"label": "1", "note": "初始化"}, {"label": "2", "note": "探测"}, {"label": "3", "note": "收口"}]}),
        tb({"id": "t1", "type": "table", "title": "对比", "summary": "权衡", "columns": ["维度", "旧版", "新版"], "rows": [["步数", "5步", "无微上限"], ["缓存", "击穿", "恒定前缀"]]}),
        tb({"id": "c1", "type": "chart", "title": "指标", "summary": "提升", "unit": "%", "points": [["旧版", 42], ["新版", 96]]}),
        tb({"id": "m1", "type": "micro_check", "kind": "single_choice", "title": "单选", "summary": "辨析", "prompt": "为何用单调时钟？", "options": ["快", "防 NTP 回拨", "短"], "answer_index": 1, "explanation": "防回拨。"}),
        "## 三、源码走读 {#code_flow}",
        '```mermaid\nflowchart LR\n  N1["入口 (HTTP)"] --> N2["TurnFuse (外层熔断)"]\n```',
        cw(1), cw(2), cw(3),
        "## 四、踩坑与沙盘 {#pitfalls}",
        tb({
            "id": "l1", "type": "interactive_lab", "title": "沙盘", "summary": "实验",
            "controls": [{"id": "path", "label": "路径", "kind": "segmented", "options": ["fast", "deep"], "default": "fast"}],
            "scenarios": [
                {"when": {"path": "fast"}, "outcome": "50s 收口", "metrics": [{"label": "上限", "value": "50s"}]},
                {"when": {"path": "deep"}, "outcome": "120s 收口", "metrics": [{"label": "上限", "value": "120s"}]},
            ],
        }),
        tb({
            "id": "m2", "type": "micro_check", "kind": "fill_blank", "title": "填空", "summary": "机制",
            "prompt": "用 ___ 防回拨，用 ___ 控预算。",
            "blanks": [{"accepted_keywords": ["monotonic"]}, {"accepted_keywords": ["Token"]}],
            "explanation": "物理兜底。",
        }),
        '```self-check\n{"title": "自测1", "prompt": "为何禁盲目重试？", "answer": "防悬挂双写。"}\n```',
        "## 五、面试演练 {#interview}",
        tb({"id": "p1", "type": "interview_playbook", "title": "面试", "summary": "四层答法", "opening_pitch": "外层熔断。", "answer_layers": ["痛点", "原理", "代码", "数据"], "red_flags": ["漏说样本量", "混淆时钟"]}),
        tb({"id": "r1", "type": "coach_retake_card", "title": "重练", "summary": "90s 重练", "content_points": ["讲单调时钟", "讲样本量"], "script_90s": "我在项目里设计了 TurnFuse...", "evidence_anchors": ["server/app/ai/harness/loop/turn_fuse.py:L10-L17"]}),
        '```self-check\n{"title": "自测2", "prompt": "如何保 KV-Cache？", "answer": "仅切 tool_choice=none。"}\n```',
        tb({"id": "mm1", "type": "mindmap", "title": "脑图", "summary": "总览", "root": {"label": "TurnFuse"}, "branches": [{"label": "墙钟"}, {"label": "检查点"}]}),
    ])
    cards = [
        {
            "external_card_key": f"{card_prefix}{i:02d}",
            "question": f"追问 {i}：TurnFuse 边界如何工作？",
            "answer": f"答复 {i}：单调墙钟 + 256K Token 物理熔断。",
            "knowledge_point": f"边界机制 {i}",
            "card_kind": ["concept", "tradeoff", "code_mechanism", "failure_mode", "metric"][i % 5],
            "requires_dimensions": ["mechanism", "tradeoffs_or_cost"],
        }
        for i in range(1, card_count + 1)
    ]
    return {
        "external_key": external_key,
        "title": title,
        "domain_id": "D2_AGENT_ORCH",
        "topic_id": external_key,
        "order_no": 5,
        "source_repo": "agent-interview",
        "body_markdown": body,
        "cards": cards,
    }


@pytest.mark.asyncio
async def test_four_layer_personalization_and_t2_stale_memory_loop(db_session, test_workspace):
    workspace = test_workspace
    # Seed Layer 2 memories, Layer 3 weak skills + negative evidence + existing lesson with personal_notes_md & high lapses
    mem = MemoryItem(
        workspace_id=workspace.id,
        mtype="ProjectDecision",
        tier=MemoryItem.TIER_LONG_TERM,
        slot_key="react_max_rounds",
        content="InterviewBuddy ReAct 循环硬编码 max_rounds=5 来防止死循环。",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        importance=0.95,
    )
    db_session.add(mem)

    skill = await db_session.scalar(select(Skill).where(Skill.key == "agent"))
    if skill is None:
        skill = Skill(key="agent", name="Agent 编排")
        db_session.add(skill)
        await db_session.flush()
    db_session.add(
        SkillState(
            workspace_id=workspace.id,
            skill_id=skill.id,
            estimated_level=2.1,
            confidence=0.8,
            evidence_coverage=3,
            status=SkillState.STATUS_BELOW_TARGET,
        )
    )
    db_session.add(
        Evidence(
            short_code=f"EV-CUR-{workspace.id}",
            workspace_id=workspace.id,
            skill_id=skill.id,
            kind="EXAM_ANSWER",
            title="ReAct 熔断追问失分",
            detail="答漏了 outcome_unknown 与单调时钟夹紧。",
            grade="LOW",
            support=-0.7,
        )
    )
    await db_session.commit()

    # Seed existing curriculum lesson with personal_notes_md and SRS lapses
    old_lesson = _build_valid_lesson_payload(external_key="d2_react_test", card_prefix="old_k_")
    imp = await import_curriculum_items(db_session, workspace, [CurriculumLessonIn.model_validate(old_lesson)])
    note_id = imp["items"][0]["note_id"]
    note = await db_session.get(StudyNote, note_id)
    assert note is not None
    note.personal_notes_md = "我自己的笔记：下次面试一定要先讲华为备份容灾类比。"
    first_card = await db_session.scalar(
        select(StudyCard).where(StudyCard.note_id == note_id, StudyCard.external_card_key == "old_k_01")
    )
    assert first_card is not None
    first_card.lapses = 4
    first_card.stage = 2
    first_card.weak_tags = ["verified_metrics_or_bounds"]
    await db_session.commit()

    packet = await build_learner_personalization_packet(
        db_session, workspace.id, topic="Bounded ReAct TurnFuse", external_key="d2_react_test", note_id=note_id
    )
    assert packet["authority_hierarchy"] == "SOURCE_CODE > EMPIRICAL_EXAM > USER_MEMORY"
    assert any(m["memory_id"] == mem.id for m in packet["topic_memories"])
    assert len(packet["weakness_signals"]["weak_skills"]) >= 1
    assert len(packet["weakness_signals"]["low_score_evidence"]) >= 1
    assert any(c["external_card_key"] == "old_k_01" and c["lapses"] == 4 for c in packet["weakness_signals"]["high_lapse_cards"])
    assert "华为备份容灾" in packet["personal_notes_readonly_excerpt"]
    assert packet["personal_notes_policy"] == "READ_ONLY_NEVER_OVERWRITE"

    # Create Pull-A2A update task, claim it, and submit updated lesson + stale memory proposal
    created = await create_author_task(
        db_session,
        workspace,
        mode="update",
        note_id=note_id,
        runner_type="mcp_pull",
        runner_id="mcp_pull",
        user_instructions="更新到新版 TurnFuse",
    )
    assert created["ok"] is True
    task_id = created["task"]["task_id"]

    claimed = await claim_author_task(db_session, workspace, task_id, claimed_by="antigravity-ide")
    assert claimed["ok"] is True
    assert claimed["envelope"]["existing_lesson"]["external_key"] == "d2_react_test"

    # Submit updated lesson intentionally omitting old_k_01 to verify server-side SRS key preservation + T2 proposal creation!
    updated_lesson = _build_valid_lesson_payload(
        external_key="d2_react_test", title="Bounded ReAct 精讲 v2", card_prefix="new_k_", card_count=10
    )
    sub = await submit_author_artifact(
        db_session,
        workspace,
        task_id,
        lesson_payload=updated_lesson,
        stale_memory_proposals=[
            {
                "memory_id": mem.id,
                "old_claim": "硬编码 max_rounds=5",
                "verified_code_fact": "默认 max_rounds=None，改用 TurnFuse 单调墙钟与 256K Token 外层熔断。",
                "code_ref": "server/app/ai/harness/loop/turn_fuse.py:L12-L20",
                "suggested_content": "InterviewBuddy 已移除 max_rounds=5，改为 TurnFuse 外层物理保险丝（max_rounds=None、256K Token、90s 静默）。",
            }
        ],
        submitted_by="antigravity-ide",
    )
    assert sub["ok"] is True
    assert len(sub["stale_memory_proposals"]) == 1
    inv_id = sub["stale_memory_proposals"][0]["invocation_id"]

    # Verify T2 ToolInvocation created in PENDING_APPROVAL and original USER memory was NOT silently mutated!
    inv = await db_session.get(ToolInvocation, inv_id)
    assert inv is not None
    assert inv.status == ToolInvocation.STATUS_PENDING
    assert inv.tool_name == "propose_resource_change"
    assert inv.arguments_json["kind"] == "memory"
    assert inv.arguments_json["op"] == "update"
    assert inv.arguments_json["params"]["memory_id"] == mem.id

    await db_session.refresh(mem)
    assert "max_rounds=5" in mem.content  # Never silently overwritten!

    # Verify personal_notes_md and old_k_01 SRS progress (stage=2, lapses=4) are 100% preserved!
    await db_session.refresh(note)
    assert "华为备份容灾" in note.personal_notes_md
    await db_session.refresh(first_card)
    assert first_card.stage == 2 and first_card.lapses == 4


@pytest.mark.asyncio
async def test_fail_closed_offline_zero_source_redaction_and_chat_workflow(db_session, test_workspace):
    workspace = test_workspace
    # 1. Fail-closed offline when requesting builtin Edge runner with no WSS device
    with patch.object(get_edge_ws_hub(), "get_workspace_live_telemetry", return_value={"online_wss": False, "rpc_methods": [], "local_author_runners": []}):
        with pytest.raises(Exception) as exc_info:
            await create_author_task(
                db_session, workspace, mode="create", topic="ReAct", runner_type="builtin", runner_id="builtin"
            )
        assert "DEVICE_OFFLINE" in str(exc_info.value)

    # 2. Zero-source cloud privacy policy redacts raw private code bodies on submit
    apply_cloud_source_transfer_setting(workspace, False)
    await db_session.commit()

    created = await create_author_task(
        db_session, workspace, mode="create", topic="Zero-Source Lesson", external_key="zero_src_1", runner_type="task_pack", runner_id="task_pack"
    )
    assert created["ok"] is True
    assert "Task #" in created["task_pack_markdown"]
    tid = created["task"]["task_id"]

    sub = await submit_author_artifact(
        db_session,
        workspace,
        tid,
        lesson_payload=_build_valid_lesson_payload(external_key="zero_src_1"),
        submitted_by="task_pack_paste",
    )
    assert sub["ok"] is True
    assert sub["task"]["result"]["source_redacted"] is True
    note = await db_session.scalar(select(StudyNote).where(StudyNote.workspace_id == workspace.id, StudyNote.external_key == "zero_src_1"))
    ver = await db_session.get(StudyNoteVersion, note.current_version_id)
    assert REDACTED_WALKTHROUGH_MARKER in ver.body
    assert "self.deadline = time.monotonic()" not in ver.body

    # 3. Chat NL workflow dispatch (`run_workflow("curriculum_author", ...)`) works end-to-end
    ctx = AgentToolContext(
        workspace_id=workspace.id,
        session_id=None,
        tool_call_id="tc-cur-author-1",
        is_owner=True,
        pack_id="ai-engineering",
        session_write_mode="auto",
        settings_values={"session.write_mode": "auto"},
    )
    wf_runners = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="curriculum_author", action="list_runners", params={})
    )
    assert wf_runners["ok"] is True
    assert any(r["runner_id"] == "mcp_pull" for r in wf_runners["runners"])

    wf_create_proposal = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(
            workflow="curriculum_author",
            action="create",
            params={"topic": "MCP 协议精讲", "external_key": "mcp_wf_demo", "runner_type": "mcp_pull", "runner_id": "mcp_pull"},
        ),
    )
    assert wf_create_proposal["ok"] is True
    assert wf_create_proposal["status"] == "pending_approval"
    inv_id = wf_create_proposal["invocation_id"]
    await db_session.commit()

    approved = await approve_tool_invocation(
        db_session,
        workspace.id,
        inv_id,
        expected_revision=1,
        is_owner=True,
        channel="web",
        pack_id="ai-engineering",
    )
    assert approved["status"] == "EXECUTED"
    wf_tid = approved["result"]["task"]["task_id"]
    assert any(e.get("type") == "refresh_curriculum" and e.get("task_id") == wf_tid for e in approved.get("client_effects", []))

    wf_pack = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="curriculum_author", action="export_pack", params={"task_id": wf_tid})
    )
    assert wf_pack["ok"] is True and "MCP 协议精讲" in wf_pack["task_pack_markdown"]

    # 4. Cancel task works cleanly
    cancelled = await cancel_author_task(db_session, workspace, wf_tid)
    assert cancelled["task"]["status"] == CurriculumAuthorTask.STATUS_CANCELLED


@pytest.mark.asyncio
async def test_demo_workspace_readonly_and_cloud_concept_degraded_honesty(db_session):
    demo_ws = Workspace(slug="demo-author-test", name="Demo", is_demo=True)
    db_session.add(demo_ws)
    await db_session.commit()

    with pytest.raises(Exception) as exc:
        await create_author_task(
            db_session, demo_ws, mode="concept_cloud", topic="RAG", runner_type="cloud_concept", runner_id="cloud_concept"
        )
    assert "403" in str(exc.value) or "只读" in str(exc.value)

    # Normal workspace cloud_concept with no LLM credentials explicitly marks DEGRADED_NO_LLM (never fakes lesson)
    ws2 = Workspace(slug="cloud-concept-degraded", name="Normal", is_demo=False)
    db_session.add(ws2)
    await db_session.commit()
    created = await create_author_task(
        db_session, ws2, mode="concept_cloud", topic="混合检索原理", external_key="concept_rag_1", runner_type="cloud_concept", runner_id="cloud_concept", auto_dispatch=False
    )
    tid = created["task"]["task_id"]
    res = await execute_cloud_concept_task(tid, ws2.id, llm_config_override={})
    assert res["ok"] is False
    assert res["generation_mode"] == "degraded_no_llm"
    row = await db_session.get(CurriculumAuthorTask, tid)
    assert row is not None and row.status == CurriculumAuthorTask.STATUS_FAILED
    assert row.error_code == "DEGRADED_NO_LLM"


@pytest.mark.asyncio
async def test_hitl_approve_cloud_concept_schedules_only_after_outer_commit(db_session, monkeypatch):
    """P1 regression: SAVEPOINT commit inside approve_tool_invocation must NOT fire cloud_concept early."""
    from app import db as app_db
    from app.domains.study.curriculum import author_cloud_runner as acr

    ws = Workspace(slug="hitl-cloud-commit-test", name="HITL Cloud", is_demo=False)
    db_session.add(ws)
    await db_session.commit()

    scheduled: list[dict] = []

    def _capture_schedule(task_id: int, workspace_id: int, *, existing_lesson=None):
        scheduled.append({
            "task_id": task_id,
            "workspace_id": workspace_id,
            "in_nested_at_fire": db_session.sync_session.in_nested_transaction(),
        })

    monkeypatch.setattr(acr, "schedule_cloud_concept_task", _capture_schedule)

    ctx = AgentToolContext(
        workspace_id=ws.id,
        session_id=None,
        tool_call_id="tc-hitl-cloud-1",
        is_owner=True,
        pack_id="ai-engineering",
        session_write_mode="auto",
        settings_values={"session.write_mode": "auto"},
    )
    prop = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(
            workflow="curriculum_author",
            action="create",
            params={
                "topic": "05A Prefix KV-Cache",
                "external_key": "05a_hitl_cloud",
                "mode": "concept_cloud",
                "content_format": "html_explorable",
                "runner_type": "cloud_concept",
                "runner_id": "cloud_concept",
            },
        ),
    )
    assert prop["status"] == "pending_approval"
    inv_id = prop["invocation_id"]
    await db_session.commit()

    approved = await approve_tool_invocation(
        db_session,
        ws.id,
        inv_id,
        expected_revision=1,
        is_owner=True,
        channel="web",
        pack_id="ai-engineering",
    )
    assert approved["status"] == "EXECUTED"
    tid = approved["result"]["task"]["task_id"]

    # Must have fired exactly once AFTER the outermost commit (never during SAVEPOINT release)
    assert len(scheduled) == 1
    assert scheduled[0]["task_id"] == tid
    assert scheduled[0]["workspace_id"] == ws.id
    assert scheduled[0]["in_nested_at_fire"] is False

    # Independent connection MUST see the committed row immediately (no TASK_NOT_FOUND zombie QUEUED)
    async with app_db.SessionLocal() as indep_db:
        visible = await indep_db.get(CurriculumAuthorTask, tid)
        assert visible is not None
        assert visible.status == CurriculumAuthorTask.STATUS_QUEUED
        assert visible.content_format == "html_explorable"


@pytest.mark.asyncio
async def test_hitl_savepoint_rollback_discards_pending_cloud_concept_task(db_session, monkeypatch):
    """P1 regression: rolling back a nested SAVEPOINT must discard deferred cloud_concept dispatch."""
    from app.domains.study.curriculum import author_cloud_runner as acr

    ws = Workspace(slug="hitl-cloud-rollback-test", name="HITL Rollback", is_demo=False)
    db_session.add(ws)
    await db_session.commit()

    fired: list[int] = []
    monkeypatch.setattr(acr, "schedule_cloud_concept_task", lambda tid, _wid, **_kw: fired.append(tid))

    sp = await db_session.begin_nested()
    acr.schedule_cloud_concept_task_after_commit(db_session, 999999, ws.id)
    await sp.rollback()
    await db_session.commit()

    assert fired == []
