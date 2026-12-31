"""Pack 3 tests — Grill 2.0 (Project 3-layer AI Agent Rubric + Non-AI Isolation + Interview Exp) & Memory 2.0."""
from __future__ import annotations

import json
from pathlib import Path
import pytest
from sqlalchemy import select

from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry

from app.ai.memory.long_term.budget_assembler import build_layered_memory_context
from app.ai.memory.long_term.consolidator import apply_autonomous_memory_write
from app.ai.memory.long_term.taxonomy import (
    classify_high_value_memory_group,
    detect_legacy_noise_memory,
)
from app.api.v1 import memory as memory_api
from app.api.v1 import study_chat as chat_api
from app.domains.study.grill_engine import (
    advance_grill_session_state,
    build_grill_turn_directive,
    normalize_grill_params,
    select_grill_rubric_pack,
)
from app.models import ImportItem, ImportSession, MemoryItem


def test_grill_param_normalization_handles_frontend_and_backend_aliases():
    assert normalize_grill_params({"target": "project", "intensity": "devil"}) == {
        "target": "project",
        "intensity": "devil",
    }
    assert normalize_grill_params({"focus": "architecture", "intensity": "standard"}) == {
        "target": "design",
        "intensity": "deep",
    }
    assert normalize_grill_params({"target": "面经", "intensity": "hardcore"}) == {
        "target": "interview_exp",
        "intensity": "devil",
    }


def _install_fixture_grill_packs(tmp_path: Path) -> None:
    """Write minimal declarative ai-engineering & management-consulting packs for isolated grill tests."""
    ai_dir = tmp_path / "ai-engineering"
    mc_dir = tmp_path / "management-consulting"
    for root, pid, ind, skill_name in (
        (ai_dir, "ai-engineering", "tech_ai", "sysdesign"),
        (mc_dir, "management-consulting", "management_consulting", "case"),
    ):
        (root / "rubrics").mkdir(parents=True, exist_ok=True)
        (root / "grill_trees").mkdir(parents=True, exist_ok=True)
        (root / "skills").mkdir(parents=True, exist_ok=True)
        (root / "pack.json").write_text(
            json.dumps({
                "id": pid, "version": "1.0.0", "name_zh": pid, "name_en": pid,
                "description_zh": pid, "description_en": pid, "industry_key": ind,
                "legacy_industry_aliases": [], "default_practical_format": "code" if ind == "tech_ai" else "case_proposal",
                "is_default": ind == "tech_ai",
                "tracks": [{"id": "ai_agent" if ind == "tech_ai" else "consulting", "name_zh": "T", "name_en": "T", "description_zh": "D", "description_en": "D"}],
                "allowed_tools": ["query_resources", "get_resource", "propose_resource_change", "propose_settings_patch", "run_workflow", "render_visual", "search_knowledge", "load_skill", "describe_capabilities", "get_settings"],
                "workflows": ["exam", "grill"],
                "pack_skills": [skill_name],
                "ui_capabilities": {"code_ide": ind == "tech_ai", "repo_scan": ind == "tech_ai", "docker_sandbox": False, "sandbox": False, "case_exhibit": ind != "tech_ai", "pptx_redaction": False, "voice_asr": False, "online_podcast": False},
            }),
            encoding="utf-8",
        )
        (root / "competencies.json").write_text(json.dumps({"version": "1.0.0", "domains": [{"key": "core", "name_zh": "核心", "name_en": "Core", "description_zh": "d", "description_en": "d", "dimensions": ["原理"]}]}), encoding="utf-8")
        (root / "rubrics" / "core.json").write_text(json.dumps({"version": "1.0.0", "rubrics": [{"id": "r1", "name_zh": "R", "name_en": "R", "rubric_zh": "R", "rubric_en": "R"}]}), encoding="utf-8")
        (root / "starter_bank.json").write_text(
            json.dumps({"version": "1.0.0", "questions": [{"id": f"{pid}-q1", "title": "Sample Q", "qtype": "open", "difficulty": 3, "domain": "core"}]}),
            encoding="utf-8",
        )
        (root / "skills" / f"{skill_name}.md").write_text(f"---\nname: {skill_name}\ntitle: /{skill_name}\ndescription: {skill_name}\n---\n\n# {skill_name}\n", encoding="utf-8")

    stages = [
        {"id": "functional", "label_zh": "第一层：功能层", "label_en": "L1", "hint_zh": "功能边界", "hint_en": "Functional"},
        {"id": "design", "label_zh": "第二层：设计层", "label_en": "L2", "hint_zh": "架构权衡", "hint_en": "Design"},
        {"id": "engineering", "label_zh": "第三层：工程层", "label_en": "L3", "hint_zh": "稳定性", "hint_en": "Eng"},
        {"id": "debrief", "label_zh": "第四层：复盘层", "label_en": "L4", "hint_zh": "盲区卡", "hint_en": "Debrief"},
    ]
    for folder, tid, target, hints, rzh in (
        (ai_dir, "tech_ai_agent", "project", ["ai_agent", "ai", "langchain", "agent"], "功能层/设计层/工程层考纲：禁止只堆 LangChain 名词，说清放弃了什么。"),
        (ai_dir, "tech_general", "project", ["backend", "go", "java"], "通用后端工程拷打考纲：聚焦高并发与稳定性。"),
        (ai_dir, "interview_exp", "interview_exp", ["mianjing"], "面经逐题拷打考纲。"),
        (mc_dir, "consulting_case", "project", ["consulting", "finance", "case"], "管理咨询 Case 拷打考纲：聚焦 MECE 与财务测算。"),
    ):
        (folder / "grill_trees" / f"{tid}.json").write_text(
            json.dumps({"id": tid, "target": target, "track_hints": hints, "label_zh": tid, "label_en": tid, "stages": stages, "rubric_zh": rzh, "rubric_en": tid}, ensure_ascii=False),
            encoding="utf-8",
        )
    ensure_plugins_bootstrapped()
    get_harness_registry().packs.load_from_dir(tmp_path)


def test_grill_rubric_pack_isolates_packs_and_falls_back_cleanly(tmp_path: Path):
    reg = ensure_plugins_bootstrapped()
    orig_packs = list(reg.packs.all())
    orig_cleared = reg.packs.explicitly_cleared
    try:
        # Empty registry uses minimal generic fallback (zero hardcoded multi-industry domain walls)
        reg.packs.clear()
        fallback = select_grill_rubric_pack(target="project", target_role="Any Role")
        assert fallback.id == "generic_project"

        # Declarative pack isolation from PackRegistry
        _install_fixture_grill_packs(tmp_path)
        ai_pack = select_grill_rubric_pack(target="project", target_role="AI Agent 应用开发工程师", pack_id="ai-engineering")
        assert ai_pack.id == "tech_ai_agent"
        assert [s.id for s in ai_pack.stages] == ["functional", "design", "engineering", "debrief"]
        assert "功能层" in ai_pack.rubric_zh and "设计层" in ai_pack.rubric_zh and "工程层" in ai_pack.rubric_zh
        assert "LangChain" in ai_pack.rubric_zh and "放弃了什么" in ai_pack.rubric_zh

        backend_pack = select_grill_rubric_pack(target="project", target_role="资深 Go 后端架构师", pack_id="ai-engineering")
        assert backend_pack.id == "tech_general"
        assert "LangChain" not in backend_pack.rubric_zh

        mc_pack = select_grill_rubric_pack(target="project", target_role="金融投行并购顾问", industry="management_consulting", pack_id="management-consulting")
        assert mc_pack.id == "consulting_case"
        assert "AI Agent" not in mc_pack.rubric_zh and "LangChain" not in mc_pack.rubric_zh

        exp_pack = select_grill_rubric_pack(target="interview_exp", target_role="AI Agent 应用开发工程师", pack_id="ai-engineering")
        assert exp_pack.id == "interview_exp"
    finally:
        reg.packs.clear()
        if orig_packs:
            for p in orig_packs:
                reg.packs.register(p, overwrite=True)
        elif not orig_cleared:
            reg.packs.load_default_packs()


def test_grill_state_persists_detects_stall_visual_teach_and_exits(tmp_path: Path):
    reg = ensure_plugins_bootstrapped()
    orig_packs = list(reg.packs.all())
    orig_cleared = reg.packs.explicitly_cleared
    try:
        _install_fixture_grill_packs(tmp_path)
        s1 = advance_grill_session_state(
            None,
            explicit_grill_invoked=True,
            skill_params={"target": "project", "intensity": "devil"},
            user_text="/grill InterviewBuddy",
            session_context={"topic": "InterviewBuddy"},
            project_id=7,
            project_name="InterviewBuddy",
            target_role="AI Agent 应用开发工程师",
            pack_id="ai-engineering",
        )
        assert s1["active"] is True
        assert s1["rubric_pack_id"] == "tech_ai_agent"
        assert s1["current_stage_index"] == 0
        assert s1["stalled_this_turn"] is False

        # Turn 2: user stalls -> triggers visual breakdown + code evidence + fresh re-test directive
        s2 = advance_grill_session_state(
            s1,
            explicit_grill_invoked=False,
            skill_params=None,
            user_text="我现在不知道 harness 拦截后具体做哪些事情，能帮我讲讲吗？",
            session_context={"topic": "InterviewBuddy"},
            project_id=7,
            project_name="InterviewBuddy",
            target_role="AI Agent 应用开发工程师",
            pack_id="ai-engineering",
        )
        assert s2["active"] is True
        assert s2["stalled_this_turn"] is True
        assert s2["stall_count"] == 1
        directive = build_grill_turn_directive(s2, has_project_evidence=True)
        assert "render_visual" in directive and "code_read_slices" in directive
        assert "propose_resource_change" in directive
        limited = build_grill_turn_directive(s2, has_project_evidence=True, allow_code_tools=False)
        assert "code_read_slices" not in limited and "query_resources" in limited
        assert "烈度=devil" not in limited and "烈度=deep" not in limited

        # Turn 3: explicit stage transition -> advances to Design layer
        s3 = advance_grill_session_state(
            s2,
            explicit_grill_invoked=False,
            skill_params=None,
            user_text="懂了，进入下一层设计层吧",
            session_context={"topic": "InterviewBuddy"},
            project_id=7,
            project_name="InterviewBuddy",
            target_role="AI Agent 应用开发工程师",
            pack_id="ai-engineering",
        )
        assert s3["current_stage_index"] == 1

        # Turn 4: exit grill
        s4 = advance_grill_session_state(
            s3,
            explicit_grill_invoked=False,
            skill_params=None,
            user_text="退出 grill",
            session_context={"topic": "InterviewBuddy"},
            pack_id="ai-engineering",
        )
        assert s4["active"] is False
    finally:
        reg.packs.clear()
        if orig_packs:
            for p in orig_packs:
                reg.packs.register(p, overwrite=True)
        elif not orig_cleared:
            reg.packs.load_default_packs()


def test_memory_noise_detection_and_four_class_grouping():
    assert detect_legacy_noise_memory("TaskCompletion", "已记录考试完成：限时练习")[0] is True
    assert detect_legacy_noise_memory("BankReviewFeedback", "无具体题目")[0] is True
    assert detect_legacy_noise_memory(
        "ProjectUnderstanding",
        "项目「InterviewBuddy」核心亮点与指标：InterviewBuddy；Primary language: Python",
    )[0] is True
    assert detect_legacy_noise_memory(
        "ProjectDecision",
        "独立设计有界 ReAct Harness 替代 LangGraph，以换取流式 SSE 透明与 1024 token 输出保底",
    )[0] is False

    assert classify_high_value_memory_group("KnowledgeGapSignal", "缺少 LLM-as-a-Judge 消偏实践") == "capability"
    assert classify_high_value_memory_group("ProjectDecision", "选用 pgvector 混合检索替代独立向量库") == "project"
    assert classify_high_value_memory_group("CareerGoal", "目标一线大厂 AI Agent 应用开发社招") == "profile"
    assert classify_high_value_memory_group("StandingRule", "回答先给结论再给量化对比") == "focus"


@pytest.mark.asyncio
async def test_memory_cleanup_noise_and_consolidator_rejection(db_session, test_workspace):
    # Consolidator rejects low-value noise writes
    rej = await apply_autonomous_memory_write(
        db_session,
        test_workspace.id,
        mtype="Feedback",
        content="无具体题目",
        embed=False,
    )
    assert rej["status"] == "rejected"

    # Seed legacy noise + real capability memory
    m_noise1 = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="TaskCompletion",
        content="已记录考试完成：模拟考试",
        tier="long_term",
        source="SYSTEM",
        status="ACTIVE",
        freshness="CURRENT",
    )
    m_noise2 = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="BankReviewFeedback",
        content="无具体题目",
        tier="long_term",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
    )
    m_real = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="InterviewBuddy 采用自研有界 ReAct Harness 与 1024 token 保底裁剪，拒绝黑盒编排框架",
        tier="long_term",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
    )
    db_session.add_all([m_noise1, m_noise2, m_real])
    await db_session.commit()

    # Retrieval filters out legacy noise and returns retrieval_meta
    layered = await build_layered_memory_context(
        db_session,
        test_workspace.id,
        query="InterviewBuddy ReAct Harness 裁剪",
    )
    recalled_ids = layered["recalled_ids"]
    assert m_noise1.id not in recalled_ids
    assert m_noise2.id not in recalled_ids
    assert "retrieval_meta" in layered

    # GET /memory annotates legacy_noise_count
    listed = await memory_api.list_memory(ws=test_workspace, session=db_session, principal=None)
    assert listed["legacy_noise_count"] == 2

    # POST /memory/cleanup-noise archives only noise rows, leaving real memory ACTIVE
    cleaned = await memory_api.cleanup_legacy_noise_memories(req=None, ws=test_workspace, session=db_session)
    assert cleaned["archived_count"] == 2
    assert set(cleaned["archived_ids"]) == {m_noise1.id, m_noise2.id}

    refreshed_real = await db_session.scalar(select(MemoryItem).where(MemoryItem.id == m_real.id))
    assert refreshed_real.status == "ACTIVE"


@pytest.mark.asyncio
async def test_start_session_with_import_id_preloads_interview_exp_checklist(db_session, test_workspace):
    imp = ImportSession(
        workspace_id=test_workspace.id,
        short_code="IMP-GRILL-01",
        filename="字节AI一面面经.txt",
        status="REVIEW",
        meta={"parse_mode": "text", "interview_notes": ["面试官节奏很快，持续追问打断"]},
    )
    db_session.add(imp)
    await db_session.flush()
    db_session.add_all(
        [
            ImportItem(session_id=imp.id, title="项目介绍和深挖", suggested_skill_key="agent", status="DRAFT"),
            ImportItem(session_id=imp.id, title="Agent 评测体系怎么搭建", suggested_skill_key="eval", status="DRAFT"),
        ]
    )
    await db_session.commit()

    created = await chat_api.create(
        chat_api.StartSession(title="Grill 字节面经", import_id=imp.id),
        db_session,
        test_workspace,
    )
    staging = created["context"].get("interview_import")
    assert staging is not None
    assert staging["import_id"] == imp.id
    assert len(staging["items"]) == 2
    assert staging["interview_notes"] == ["面试官节奏很快，持续追问打断"]
