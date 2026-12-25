"""End-to-end tests for C5 + C8: Structured Bidirectional Memory, PG HNSW Semantic NLI & Dual-Role Isolation."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi import BackgroundTasks
from sqlalchemy import delete, event, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from test_llm_stream_transport import CONFIG, DONE, Body, frame, install

from app.ai.llm.adapter import AgentAdapter
from app.ai.memory.long_term import (
    MEMORY_EXTRACT_SYSTEM,
    MEMORY_NLI_SYSTEM,
    build_memory_context,
    extract_turn_memories_structured,
    find_similar_active_memories_pgvector,
    get_user_memory,
    persist_extracted_candidates,
    resolve_memory_conflict_nli,
)
from app.ai.memory.long_term import conflict as conflict_mod
from app.ai.rag.providers import reset_default_rag_providers, using_rag_providers
from rag_test_fakes import DeterministicHashEmbeddingProvider, DeterministicOverlapRerankProvider
from app.api.v1 import study_chat as chat_api
from app.api.v1.memory import ImportDialogReq, confirm_memory, delete_memory, import_dialog, list_memory
from app.domains.bank.review_memory import record_review_feedback
from app.domains.study import chat as chat_worker
from app.models import (
    Exam,
    ExamAnswer,
    ExamQuestion,
    ImportItem,
    ImportSession,
    MemoryItem,
    Project,
    Question,
    Skill,
    Workspace,
)
from app.models.study_chat import StudyMessage
from app.platform.auth.local_credentials import AuthenticatedPrincipal


@pytest.fixture(autouse=True)
def _use_deterministic_rag_providers():
    reset_default_rag_providers()
    with using_rag_providers(
        embedder=DeterministicHashEmbeddingProvider(),
        reranker=DeterministicOverlapRerankProvider(),
    ):
        yield
    reset_default_rag_providers()


def _sse_body(reply_text: str) -> Body:
    return Body([frame(reply_text), frame(finish="stop"), DONE])


def _json_completion(content_obj: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-c8-test",
            "model": CONFIG["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(content_obj, ensure_ascii=False),
                    },
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165},
        },
    )


@pytest.mark.asyncio
async def test_get_memory_is_strictly_read_only_no_sql_writes(db_session, test_workspace):
    """C5-1: GET /memory must execute zero DML/DDL/function side-effects and zero commits."""
    q = Question(
        short_code=f"c5-ro-{uuid4().hex[:12]}",
        workspace_id=test_workspace.id,
        title="Read-only purity check",
        topic="http",
        qtype="open",
    )
    exam = Exam(
        workspace_id=test_workspace.id,
        title="Completed exam without hook",
        kind="diagnosis",
        status="COMPLETED",
        completed_at=datetime.now(timezone.utc),
        questions=[ExamQuestion(question=q, order_no=1, answer=ExamAnswer(text_answer="My answer"))],
    )
    db_session.add(exam)
    await db_session.commit()

    executed_sql: list[str] = []
    sync_engine = db_session.bind.sync_engine

    def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        executed_sql.append(statement.strip())

    event.listen(sync_engine, "before_cursor_execute", _capture_sql)
    try:
        res = await list_memory(ws=test_workspace, session=db_session)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture_sql)

    assert res["items"] == []
    assert executed_sql, "Expected SELECT query on memory_items"
    for stmt in executed_sql:
        upper = stmt.upper()
        assert not upper.startswith(("INSERT", "UPDATE", "DELETE")), f"Write SQL leaked in GET /memory: {stmt}"
        assert "CAPTURE_EXAM_COMPLETION_MEMORY" not in upper


@pytest.mark.parametrize(("source", "meta", "expected"), [
    ("RULE_EXTRACT", {"source_kind": "text_import"}, "user_statement"),
    ("AI_AUTO", {"source_kind": "ephemeral_upload"}, "user_statement"),
    ("user_statement", {"corrected": True}, "user_statement"),
    ("SYSTEM", {"scope": "user_statement"}, "user_statement"),
    ("SYSTEM", {"provenance": "user_statement", "source_revision": "abc"}, "user_statement"),
    ("voice_mock_report", {"exam_id": 7}, "learning_record"),
    ("SYSTEM", {"scope": "repository_observation"}, "repository_observation"),
    ("RULE_EXTRACT", {"source_kind": "url_scan"}, "unverified"),
    ("RULE_EXTRACT", {}, "unverified"),
    ("RULE_EXTRACT", {"source_kind": "edge_wss_repo"}, "repository_observation"),
])
def test_project_memory_provenance_follows_material_not_extractor(source, meta, expected):
    from app.ai.memory.long_term.taxonomy import memory_provenance

    row = MemoryItem(mtype="ProjectUnderstanding", source=source, meta=meta)
    assert memory_provenance(row) == expected


@pytest.mark.parametrize("provenance", ["unverified", "learning_record", "user_statement"])
def test_project_source_tags_cannot_grant_code_evidence(provenance):
    from app.domains.study.source_verification import is_verified_code_source

    assert not is_verified_code_source({"kind": "project_code", "path": "src/demo.py", "provenance": provenance})


@pytest.mark.asyncio
async def test_build_memory_context_and_get_user_memory_boundaries(db_session, test_workspace):
    """C5-2: Unified budgeted context injects all eligible confirmed types with strict provenance."""
    now = datetime.now(timezone.utc)
    proj = Project(
        workspace_id=test_workspace.id,
        name="InterviewBuddyCore",
        repo_url="https://example.invalid/repo",
        owner="",
        repo="",
    )
    skill = Skill(key=f"c5-skill-{uuid4().hex[:8]}", name="Agent Memory")
    db_session.add_all([proj, skill])
    await db_session.flush()

    active_goal = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="CareerGoal",
        content="冲刺上海 AI Agent 后端研发岗",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now,
    )
    active_pref = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="先用生活大白话打比方，再给关键源码行",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now,
    )
    active_obs = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="LearningObservation",
        content="在分布式锁题型中曾遗漏 fencing token 校验",
        source="SYSTEM",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now,
    )
    active_proj_repo = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectUnderstanding",
        content="仓库使用 pg_advisory_xact_lock 控制工作区并发准入",
        source="SYSTEM",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now,
        meta={"project_id": proj.id, "source_revision": "abc1234", "scope": "repository_observation"},
    )
    unconfirmed_cand = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="CareerGoal",
        content="未确认候选：转行做游戏客户端",
        source="CHAT_AUTO",
        status="CANDIDATE",
        freshness="CURRENT",
    )
    stale_proj = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectIssue",
        content="已过期仓库观察：不应注入",
        source="SYSTEM",
        status="ACTIVE",
        freshness="NEEDS_REVIEW",
        confirmed_at=now,
        meta={"project_id": proj.id},
    )
    task_done = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="TaskCompletion",
        content="已记录考试完成：不应作为个性化记忆注入",
        source="SYSTEM",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now,
    )
    imp_source = ImportSession(
        short_code=f"C5-{uuid4().hex[:16]}",
        workspace_id=test_workspace.id,
        status="REVIEW",
    )
    imp_item = ImportItem(title="分布式锁场景题", suggested_skill_key=skill.key)
    imp_source.items = [imp_item]
    db_session.add_all(
        [active_goal, active_pref, active_obs, active_proj_repo, unconfirmed_cand, stale_proj, task_done, imp_source]
    )
    await db_session.flush()
    await record_review_feedback(
        db_session,
        test_workspace.id,
        import_id=imp_source.id,
        item_id=imp_item.id,
        skill_key=skill.key,
        action="reject",
        request_id=f"req-{uuid4().hex[:8]}",
        feedback="避免出纯背诵概念题，必须结合故障场景",
    )
    await db_session.commit()

    excerpts = await build_memory_context(
        db_session,
        test_workspace.id,
        query="帮我结合出题审核反馈设计一道分布式锁场景题",
        project_id=proj.id,
        skill_ids=[skill.id],
        token_budget=1200,
    )
    injected_ids = {item["id"] for item in excerpts if item["id"] > 0}
    assert injected_ids == {active_goal.id, active_pref.id, active_obs.id, active_proj_repo.id}
    assert any("题库审核历史偏好" in item["label"] for item in excerpts)

    by_id = {item["id"]: item for item in excerpts if item["id"] > 0}
    assert by_id[active_goal.id]["provenance"] == "user_statement"
    assert by_id[active_obs.id]["provenance"] == "learning_record"
    assert by_id[active_proj_repo.id]["provenance"] == "repository_observation"

    tight = await build_memory_context(db_session, test_workspace.id, query="目标岗位", token_budget=120)
    assert 1 <= len(tight) < len(excerpts)

    tool_unscoped = await get_user_memory(db_session, test_workspace.id, query="fencing token", limit=10)
    assert tool_unscoped["total_active"] == 3

    tool_out = await get_user_memory(
        db_session,
        test_workspace.id,
        query="fencing token",
        project_id=proj.id,
        skill_keys=[skill.key],
        limit=3,
    )
    assert tool_out["total_active"] == 4
    assert tool_out["returned"] == 3
    assert tool_out["truncated"] is True
    assert len(tool_out["review_feedback_cases"]) == 1

    class _StubFixtureSession:
        pass

    assert await build_memory_context(_StubFixtureSession(), test_workspace.id, query="test") == []

    from fastapi import HTTPException

    tampered = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="试图通过通用 confirm 覆盖仓库观察记忆",
        source="CHAT_AUTO",
        status="CANDIDATE",
        supersedes_id=active_proj_repo.id,
        freshness="CURRENT",
    )
    stale_rev_cand = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="更新讲解偏好但基线版本已变",
        source="CHAT_AUTO",
        status="CANDIDATE",
        supersedes_id=active_pref.id,
        meta={"supersedes_id": active_pref.id, "supersedes_revision": active_pref.revision + 9},
        freshness="CURRENT",
    )
    db_session.add_all([tampered, stale_rev_cand])
    await db_session.commit()

    with pytest.raises(HTTPException) as exc1:
        await confirm_memory(tampered.id, ws=test_workspace, session=db_session)
    assert exc1.value.status_code == 409

    with pytest.raises(HTTPException) as exc2:
        await confirm_memory(stale_rev_cand.id, ws=test_workspace, session=db_session)
    assert exc2.value.status_code == 409


@pytest.mark.asyncio
async def test_c8_structured_extractor_fail_closed_and_regex_removed(monkeypatch):
    """C8-1: Legacy regex tables removed; structured extractor fails closed offline & disables thinking."""
    assert not hasattr(conflict_mod, "_CHAT_TURN_RULES")
    assert not hasattr(conflict_mod, "_CORRECTION_CUE_RE")
    assert MEMORY_EXTRACT_SYSTEM and MEMORY_NLI_SYSTEM

    # Fail-closed when adapter/config missing or text too short
    assert await extract_turn_memories_structured("短句", adapter=AgentAdapter(), llm_config=CONFIG) == []
    assert await extract_turn_memories_structured("我在三甲医院影像科干了五年，现在转AI医疗产品。") == []

    captured: list[dict] = []

    async def _extract_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        captured.append(body)
        return _json_completion(
            {
                "facts": [
                    {
                        "memory_type": "DomainBackground",
                        "content": "拥有5年三甲医院临床影像科工作经验",
                        "semantic_topic": "clinical_imaging_experience",
                        "confidence": 0.93,
                        "is_correction": False,
                        "evidence_quote": "在三甲医院影像科干了五年",
                    },
                    {
                        "memory_type": "CareerGoal",
                        "content": "计划从临床影像转型为 AI 医疗产品经理",
                        "semantic_topic": "career_transition_medical_ai_pm",
                        "confidence": 0.91,
                        "is_correction": True,
                        "evidence_quote": "现在不打算继续临床了，想转AI医疗产品",
                    },
                    {
                        "memory_type": "Preference",
                        "content": "低置信度噪音应被过滤",
                        "semantic_topic": "low_conf_noise",
                        "confidence": 0.25,
                        "is_correction": False,
                        "evidence_quote": "",
                    },
                ]
            }
        )

    install(monkeypatch, None, handler=_extract_handler)
    deepseek_cfg = {**CONFIG, "provider": "deepseek", "model": "deepseek-v4-flash"}
    facts = await extract_turn_memories_structured(
        "我在三甲医院影像科干了五年，现在不打算继续临床了，想转AI医疗产品。",
        adapter=AgentAdapter(),
        llm_config=deepseek_cfg,
    )
    assert len(facts) == 2
    assert {f["mtype"] for f in facts} == {"DomainBackground", "CareerGoal"}
    assert facts[0]["semantic_topic"] == "clinical_imaging_experience"
    assert facts[1]["is_correction"] is True
    assert captured and captured[0].get("thinking") == {"type": "disabled"}


@pytest.mark.asyncio
async def test_c8_pgvector_hnsw_nli_add_supersede_noop_and_target_guard(monkeypatch, db_session, test_workspace):
    """C8-2: PG HNSW recalls active neighbors; NLI handles ADD/SUPERSEDE/NOOP, exact short-circuit & target guard."""
    now = datetime.now(timezone.utc)
    active_schedule = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="平时只有周二和周四晚上可以安排模拟面试练习",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now,
        meta={"semantic_topic": "interview_practice_schedule"},
    )
    active_domain = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="DomainBackground",
        content="目前负责新能源电池厂的MES产线排程系统",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now,
        meta={"semantic_topic": "industrial_mes_background"},
    )
    db_session.add_all([active_schedule, active_domain])
    await db_session.commit()

    # PG HNSW neighbor recall backfills active embeddings and ranks schedule neighbor first
    neighbors = await find_similar_active_memories_pgvector(
        db_session,
        workspace_id=test_workspace.id,
        content="周二和周四晚上没空安排模拟面试练习了，只能周末白天练模拟面试",
        limit=5,
    )
    assert neighbors, "Expected pgvector HNSW active neighbors"
    assert neighbors[0][0].id == active_schedule.id
    assert neighbors[0][1] > 0.5

    # Exact normalized duplicate -> immediate NOOP with ZERO LLM calls
    llm_calls = 0

    async def _fail_if_called(_req: httpx.Request) -> httpx.Response:
        nonlocal llm_calls
        llm_calls += 1
        return _json_completion({"decision": "ADD", "target_memory_id": None, "rationale": "x", "confidence": 0.9})

    install(monkeypatch, None, handler=_fail_if_called)
    exact_verdict = await resolve_memory_conflict_nli(
        {"mtype": "Preference", "content": "平时只有周二和周四晚上可以安排模拟面试练习！"},
        neighbors,
        adapter=AgentAdapter(),
        llm_config=CONFIG,
    )
    assert exact_verdict["decision"] == "NOOP"
    assert exact_verdict["target_memory_id"] == active_schedule.id
    assert llm_calls == 0

    # Hallucinated target_memory_id from LLM -> safely guarded to ADD
    async def _bad_id_handler(_req: httpx.Request) -> httpx.Response:
        return _json_completion(
            {"decision": "SUPERSEDE", "target_memory_id": 99999999, "rationale": "bad id", "confidence": 0.88}
        )

    install(monkeypatch, None, handler=_bad_id_handler)
    guarded = await resolve_memory_conflict_nli(
        {
            "mtype": "Preference",
            "content": "最近只能周末白天安排模拟面试",
            "semantic_topic": "interview_practice_schedule",
            "is_correction": True,
        },
        neighbors,
        adapter=AgentAdapter(),
        llm_config=CONFIG,
    )
    assert guarded["decision"] == "ADD"
    assert guarded["target_memory_id"] is None

    # Valid LLM SUPERSEDE verdict -> persist_extracted_candidates links supersedes_id & persists embedding_512
    async def _supersede_handler(_req: httpx.Request) -> httpx.Response:
        return _json_completion(
            {
                "decision": "SUPERSEDE",
                "target_memory_id": active_schedule.id,
                "rationale": "用户将模拟面试可用时段从工作日晚上更新为仅周末白天",
                "confidence": 0.94,
            }
        )

    install(monkeypatch, None, handler=_supersede_handler)
    created = await persist_extracted_candidates(
        db_session,
        test_workspace.id,
        [
            {
                "mtype": "Preference",
                "content": "模拟面试练习时间更新为仅周末白天有空，工作日晚上不再可用",
                "semantic_topic": "interview_practice_schedule",
                "confidence": 0.92,
                "is_correction": True,
            }
        ],
        adapter=AgentAdapter(),
        llm_config=CONFIG,
    )
    await db_session.commit()
    assert len(created) == 1
    assert created[0].status == MemoryItem.STATUS_CANDIDATE
    assert created[0].supersedes_id == active_schedule.id
    assert created[0].meta["nli_decision"] == "SUPERSEDE"
    assert created[0].meta["semantic_topic"] == "interview_practice_schedule"
    assert isinstance(created[0].embedding_json, list) and len(created[0].embedding_json) == 512

    has_vec = await db_session.scalar(
        text("SELECT embedding_512 IS NOT NULL FROM memory_items WHERE id = :mid"),
        {"mid": created[0].id},
    )
    assert has_vec is True

    # Offline fallback (adapter=None) handles high-sim duplicate NOOP & same-topic SUPERSEDE without regex
    offline_noop = await resolve_memory_conflict_nli(
        {"mtype": "Preference", "content": "仅周二和周四晚间可练模拟面试"},
        [(active_schedule, 0.95)],
        adapter=None,
    )
    assert offline_noop["decision"] == "NOOP"

    offline_sup = await resolve_memory_conflict_nli(
        {
            "mtype": "Preference",
            "content": "改成周日上午练习模拟面试",
            "semantic_topic": "interview_practice_schedule",
            "is_correction": True,
        },
        [(active_schedule, 0.78)],
        adapter=None,
    )
    assert offline_sup["decision"] == "SUPERSEDE"
    assert offline_sup["target_memory_id"] == active_schedule.id


@pytest.mark.asyncio
async def test_c8_dual_role_memory_api_scrubbing(db_session, test_workspace):
    """C8-3: GET /memory strips internal NLI/slot/confidence metadata for standard users, keeps _debug for developers."""
    row = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        content="讲解时请结合一线业务案例，不要堆砌理论概念",
        source="CHAT_AUTO",
        status="CANDIDATE",
        freshness="CURRENT",
        extract_confidence=0.91,
        meta={
            "scope": "user_statement",
            "slot": "pref_explanation_style",
            "semantic_topic": "pref_explanation_style",
            "nli_decision": "ADD",
            "nli_rationale": "new style preference",
            "cosine_similarity": 0.42,
            "change_reason": "从对话中识别的长期背景候选，确认后进入个性化上下文",
        },
    )
    db_session.add(row)
    await db_session.commit()

    std_principal = AuthenticatedPrincipal(
        credential_id="cred-std",
        generation="g1",
        kind="WORKSPACE",
        workspace_id=test_workspace.id,
        account_id=101,
        username="std_user",
        auth_method="password",
        account_tier="standard",
    )
    dev_principal = AuthenticatedPrincipal(
        credential_id="cred-dev",
        generation="g1",
        kind="WORKSPACE",
        workspace_id=test_workspace.id,
        account_id=102,
        username="dev_user",
        auth_method="password",
        account_tier="developer",
    )

    std_res = await list_memory(ws=test_workspace, principal=std_principal, session=db_session)
    assert len(std_res["items"]) == 1
    std_item = std_res["items"][0]
    assert std_item["extract_confidence"] is None
    assert "_debug" not in std_item
    for hidden_key in ("slot", "semantic_topic", "nli_decision", "nli_rationale", "cosine_similarity"):
        assert hidden_key not in (std_item["meta"] or {})
    assert std_item["meta"]["change_reason"] == "从对话中识别的长期背景候选，确认后进入个性化上下文"

    dev_res = await list_memory(ws=test_workspace, principal=dev_principal, session=db_session)
    assert len(dev_res["items"]) == 1
    dev_item = dev_res["items"][0]
    assert dev_item["extract_confidence"] == pytest.approx(0.91)
    assert dev_item["_debug"]["semantic_topic"] == "pref_explanation_style"
    assert dev_item["_debug"]["nli_decision"] == "ADD"
    assert dev_item["_debug"]["cosine_similarity"] == pytest.approx(0.42)


@pytest.mark.asyncio
async def test_chat_e2e_extract_confirm_conflict_supersede_and_withdraw(monkeypatch, db_session, test_workspace):
    """C5+C8 E2E: Structured extract -> confirm -> PG HNSW NLI supersede -> withdraw -> no longer cited."""
    other_ws = Workspace(slug=f"c5-other-{uuid4().hex[:10]}", name="Other WS")
    db_session.add(other_ws)
    await db_session.commit()

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(chat_worker, "SessionLocal", factory)

    async def _cfg():
        return CONFIG

    async def _noop_help(*_args, **_kwargs):
        return None

    monkeypatch.setattr(chat_worker, "get_llm_config", _cfg)
    monkeypatch.setattr(chat_api, "mark_help", _noop_help)

    chat_payloads: list[dict] = []

    async def _router_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        sys_text = str((body.get("messages") or [{}])[0].get("content") or "")
        user_text = str((body.get("messages") or [{}])[-1].get("content") or "")

        # Post-turn Memory 2.0 consolidator call
        if "Memory 2.0 curator" in sys_text:
            parsed_in = json.loads(user_text)
            u_turn = str(parsed_in.get("user_turn") or "")
            existing = parsed_in.get("existing_active_memories") or []
            if "北京 Java" in u_turn:
                return _json_completion(
                    {
                        "operations": [
                            {
                                "action": "ADD",
                                "mtype": "CareerGoal",
                                "tier": "long_term",
                                "content": "求职目标岗位是北京 Java 后端开发工程师",
                                "slot_key": "career_target_role",
                                "importance": 0.94,
                                "reason": "提取初始目标岗位",
                            }
                        ]
                    }
                )
            if "上海 AI Agent" in u_turn:
                target_id = existing[0]["id"] if existing else None
                return _json_completion(
                    {
                        "operations": [
                            {
                                "action": "UPDATE" if target_id else "ADD",
                                "mtype": "CareerGoal",
                                "tier": "long_term",
                                "content": "最新目标岗位已调整为上海 AI Agent 研发工程师",
                                "slot_key": "career_target_role",
                                "target_memory_id": target_id,
                                "importance": 0.95,
                                "reason": "用户显式更正目标岗位",
                            }
                        ]
                    }
                )
            return _json_completion({"operations": []})

        # Post-turn structured extraction call
        if "memory_extract_v2" in sys_text:
            if "北京 Java" in user_text:
                return _json_completion(
                    {
                        "facts": [
                            {
                                "memory_type": "CareerGoal",
                                "content": "求职目标岗位是北京 Java 后端开发工程师",
                                "semantic_topic": "career_target_role",
                                "confidence": 0.94,
                                "is_correction": False,
                                "evidence_quote": "我的求职目标岗位是北京 Java 后端开发工程师",
                            }
                        ]
                    }
                )
            if "上海 AI Agent" in user_text:
                return _json_completion(
                    {
                        "facts": [
                            {
                                "memory_type": "CareerGoal",
                                "content": "最新目标岗位已调整为上海 AI Agent 研发工程师",
                                "semantic_topic": "career_target_role",
                                "confidence": 0.95,
                                "is_correction": True,
                                "evidence_quote": "现在目标岗位改成上海 AI Agent 研发工程师了",
                            }
                        ]
                    }
                )
            return _json_completion({"facts": []})

        # Post-turn semantic NLI resolution call
        if "memory_nli_v1" in sys_text:
            parsed_in = json.loads(user_text)
            neighbors = parsed_in.get("existing_active_memories") or []
            if neighbors and "上海 AI Agent" in (parsed_in.get("candidate") or {}).get("content", ""):
                return _json_completion(
                    {
                        "decision": "SUPERSEDE",
                        "target_memory_id": neighbors[0]["memory_id"],
                        "rationale": "求职目标岗位与城市由北京 Java 更新为上海 AI Agent",
                        "confidence": 0.96,
                    }
                )
            return _json_completion(
                {"decision": "ADD", "target_memory_id": None, "rationale": "新事实", "confidence": 0.9}
            )

        chat_payloads.append(body)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_sse_body("收到，我们按你的最新背景推进。"),
        )

    install(monkeypatch, None, handler=_router_handler)

    try:
        async def _run_turn(req_id: str, text_in: str, *, session_id: int | None = None) -> StudyMessage:
            target_sid = session_id or (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]
            ticket = await chat_api.send(
                target_sid,
                chat_api.NewMessage(request_id=req_id, content=text_in),
                BackgroundTasks(),
                db_session,
                test_workspace,
            )
            await chat_worker.generate_reply(ticket["assistant_message_id"], ticket["attempt"])
            reply = await db_session.scalar(
                select(StudyMessage)
                .where(StudyMessage.id == ticket["assistant_message_id"])
                .execution_options(populate_existing=True)
            )
            assert reply is not None and reply.status == "completed"
            return reply

        # Turn 1: Implicit career goal lands safely as CANDIDATE (never silent ACTIVE), then user confirms it
        reply1 = await _run_turn("c5-t1", "我的求职目标岗位是北京 Java 后端开发工程师。")
        assert reply1.coach["trace"]["memory_context"]["injected_count"] == 0

        mem_list_1 = (await list_memory(ws=test_workspace, session=db_session))["items"]
        assert len(mem_list_1) == 1
        mem1 = mem_list_1[0]
        assert mem1["mtype"] == "CareerGoal"
        assert mem1["status"] == "CANDIDATE"
        assert mem1["supersedes_id"] is None
        assert "北京 Java" in mem1["content"]

        # Confirm candidate so it becomes ACTIVE for subsequent turns
        conf1 = await confirm_memory(mem1["id"], ws=test_workspace, session=db_session)
        assert conf1["status"] == "ACTIVE"

        # Turn 2a: Off-topic pure technical question in a fresh session must NOT bleed unrelated CareerGoal
        reply2_off = await _run_turn("c5-t2-off", "帮我讲讲什么是幂等键？")
        assert reply2_off.coach["trace"]["memory_context"]["memory_ids"] == []
        assert "北京 Java" not in json.dumps(chat_payloads[-1], ensure_ascii=False)

        # Turn 2b: Career-relevant question in a fresh session immediately injects autonomously persisted memory #1
        reply2 = await _run_turn("c5-t2", "针对我的求职目标岗位，Java 后端面试重点复习哪些内容？")
        assert reply2.coach["trace"]["memory_context"]["memory_ids"] == [mem1["id"]]
        assert "北京 Java" in json.dumps(chat_payloads[-1], ensure_ascii=False)

        # Multi-turn session sid_main verifies live atomic supersede -> withdraw in the SAME session too!
        sid_main = (await chat_api.create(chat_api.StartSession(), db_session, test_workspace))["id"]

        # Turn 3: Active memory #1 IS injected into study_chat context; user expresses conflicting update
        reply3 = await _run_turn(
            "c5-t3",
            "更正一下，我现在目标岗位改成上海 AI Agent 研发工程师了。",
            session_id=sid_main,
        )
        assert reply3.coach["trace"]["memory_context"]["memory_ids"] == [mem1["id"]]
        assert "北京 Java" in chat_payloads[-1]["messages"][-1]["content"]

        # Post-turn consolidator atomically supersedes #1 with new ACTIVE #2
        mem_list_3 = (await list_memory(ws=test_workspace, session=db_session))["items"]
        by_id_3 = {m["id"]: m for m in mem_list_3}
        mem2 = next(m for m in mem_list_3 if m["status"] == "ACTIVE")
        assert mem2["mtype"] == "CareerGoal"
        assert mem2["supersedes_id"] == mem1["id"]
        assert "上海 AI Agent" in mem2["content"]
        assert by_id_3[mem1["id"]]["status"] == "SUPERSEDED"
        assert by_id_3[mem1["id"]]["superseded_by"] == mem2["id"]

        # Turn 4 (same session sid_main!): Subsequent turn cites ONLY #2 ("上海 AI Agent"), never #1
        reply4 = await _run_turn("c5-t4", "按我的目标方向该优先准备哪些系统设计题？", session_id=sid_main)
        assert reply4.coach["trace"]["memory_context"]["memory_ids"] == [mem2["id"]]
        last_user_msg_4 = chat_payloads[-1]["messages"][-1]["content"]
        assert "上海 AI Agent" in last_user_msg_4
        assert "北京 Java" not in last_user_msg_4

        # User withdraws/deletes #2 -> Turn 5 (same session sid_main + fresh session!) cites NEITHER #1 NOR #2
        del_res = await delete_memory(mem2["id"], ws=test_workspace, session=db_session)
        assert del_res["status"] == "DISMISSED"

        reply5 = await _run_turn("c5-t5", "再讲讲超时重试退避策略。", session_id=sid_main)
        assert reply5.coach["trace"]["memory_context"]["injected_count"] == 0
        assert reply5.coach["trace"]["memory_context"]["memory_ids"] == []
        last_user_msg_5 = chat_payloads[-1]["messages"][-1]["content"]
        assert f'"memory_id": {mem2["id"]}' not in last_user_msg_5
        assert f'"memory_id": {mem1["id"]}' not in last_user_msg_5

        await _run_turn("c5-t6", "讲讲令牌桶限流。")
        assert "上海 AI Agent" not in json.dumps(chat_payloads[-1], ensure_ascii=False)
        assert "北京 Java" not in json.dumps(chat_payloads[-1], ensure_ascii=False)

        assert (await list_memory(ws=other_ws, session=db_session))["items"] == []
    finally:
        await db_session.execute(delete(Workspace).where(Workspace.id == other_ws.id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_import_dialog_also_links_conflict_supersedes_id(monkeypatch, db_session, test_workspace):
    """Dialog import endpoint shares PG HNSW + NLI conflict-linking pipeline with post-turn chat extraction."""
    now = datetime.now(timezone.utc)
    existing = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="ProjectDecision",
        content="我们项目选了 Redis Streams 做后台队列",
        source="USER",
        status="ACTIVE",
        freshness="CURRENT",
        confirmed_at=now,
        meta={"slot": "proj_queue", "semantic_topic": "proj_queue"},
    )
    db_session.add(existing)
    await db_session.commit()

    async def _fake_extract(_text: str, *, billing_scope=None):
        return [
            {
                "mtype": "ProjectDecision",
                "content": "我们项目决定改成 PostgreSQL 租约队列替代 Redis",
                "semantic_topic": "proj_queue",
                "is_correction": True,
                "confidence": 0.91,
            }
        ]

    monkeypatch.setattr("app.api.v1.memory._extract_memories", _fake_extract)
    monkeypatch.setattr("app.ai.llm.adapter.AgentAdapter.active", property(lambda self: False))
    res = await import_dialog(
        ImportDialogReq(text="我们项目决定改成 PostgreSQL 租约队列替代 Redis"),
        ws=test_workspace,
        session=db_session,
    )
    assert len(res["candidates"]) == 1
    assert res["candidates"][0]["supersedes_id"] == existing.id


pytestmark = pytest.mark.usefixtures("mock_private_billing")
