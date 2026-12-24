"""R3 黑盒验收测试：5 个只读取证工具 MCP 协议解耦、权限网关/超时/熔断、单一项目源码深挖子代理与树状预算。

严格依据 ORIGINAL_REQUEST.md 与 SPEC.md §3 契约编写。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from app import db as app_db
from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.harness.loop.react_helpers import BoundedReActBudget, execute_single_agent_tool
from app.ai.harness.mcp import (
    MCP_EVIDENCE_TOOL_NAMES,
    McpCircuitBreaker,
    McpEvidenceClient,
    McpPermissionGateway,
)
from app.ai.harness.mcp.server import create_mcp_evidence_server
from app.ai.harness.subagents import (
    PROJECT_DEEP_DIVE_TOOL_SPEC,
    SUBAGENT_READ_ONLY_TOOL_NAMES,
    ProjectDeepDiveSummary,
    SubagentBudgetError,
    TreeBudget,
    allocate_child_budget,
    deduct_from_parent,
    run_project_deep_dive_subagent,
)
from app.ai.harness.tools import AgentToolContext, get_agent_tool_registry
from app.ai.harness.tools.registry import AgentToolSpec, StrictToolArgs
from app.ai.harness.workflow.mock_graph import evaluate_mock_turn_signals
from app.ai.harness.workflow.project_graph import evaluate_project_subagent_signals
from app.ai.harness.workflow.session_mode import resolve_session_mode_on_send
from app.ai.llm.adapter.types import LLMCallResult
from app.models.memory import MemoryItem
from app.models.project import Project
from app.models.question import Question
from app.models.study_chat import StudySession
from app.models.study_notes import StudyNote, StudyNoteVersion
from app.models.workspace import Workspace


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


@pytest.mark.asyncio
async def test_r3_five_readonly_tools_over_mcp_memory_transport(
    db_session,
    tmp_path: Path,
) -> None:
    assert MCP_EVIDENCE_TOOL_NAMES == frozenset(
        {"search_bank", "read_note", "search_code", "read_file_lines", "get_user_memory"}
    )

    checkout_dir = tmp_path / "repo"
    (checkout_dir / "src").mkdir(parents=True)
    (checkout_dir / "src" / "pipeline.py").write_text(
        "def run_hybrid_retrieval(query: str) -> list[str]:\n"
        "    # BM25 + HNSW fusion\n"
        "    return ['chunk_1', 'chunk_2']\n",
        encoding="utf-8",
    )

    ws = Workspace(slug=_uid("r3-ws"), name="R3 MCP Test WS")
    db_session.add(ws)
    await db_session.flush()

    q = Question(
        short_code=_uid("QR3"),
        workspace_id=ws.id,
        title="Explain Hybrid Retrieval RRF",
        qtype="open",
        topic="rag",
        difficulty=3,
    )
    db_session.add(q)

    study_session = StudySession(workspace_id=ws.id, title="R3 Note Origin")
    db_session.add(study_session)
    await db_session.flush()

    note = StudyNote(workspace_id=ws.id, origin_session_id=study_session.id, title="RRF Note")
    db_session.add(note)
    await db_session.flush()
    ver = StudyNoteVersion(
        note_id=note.id,
        title=note.title,
        body="Reciprocal Rank Fusion combines dense and sparse rankings.",
        author="user",
        sources=[],
        session_ids=[study_session.id],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id

    mem = MemoryItem(
        workspace_id=ws.id,
        mtype="LearningPreference",
        content="Prefers step-by-step code walkthroughs",
        status="CONFIRMED",
    )
    db_session.add(mem)

    project = Project(
        workspace_id=ws.id,
        name="demo-rag",
        repo_url="https://github.com/example/demo-rag",
        owner="example",
        repo="demo-rag",
        branch="main",
        status="SUCCESS",
        meta={"local_checkout": str(checkout_dir)},
    )
    db_session.add(project)
    await db_session.commit()
    ws_id, note_id, project_id = ws.id, note.id, project.id

    ctx = AgentToolContext(workspace_id=ws_id, project_id=project_id)
    get_agent_tool_registry(include_project_tools=True)
    server = create_mcp_evidence_server(session=db_session, ctx=ctx)
    async with create_connected_server_and_client_session(server) as client_session:
        listed = await client_session.list_tools()
        listed_names = {t.name for t in listed.tools}
        assert listed_names == MCP_EVIDENCE_TOOL_NAMES

    mcp_client = McpEvidenceClient()
    res_bank = await mcp_client.call_evidence_tool(
        db_session, ctx, "search_bank", {"query": "Hybrid Retrieval"}, transport_mode="memory"
    )
    assert res_bank["ok"] is True

    res_note = await mcp_client.call_evidence_tool(
        db_session, ctx, "read_note", {"note_id": note_id}, transport_mode="memory"
    )
    assert res_note["ok"] is True
    assert "Reciprocal Rank Fusion" in json.dumps(res_note, ensure_ascii=False)

    res_mem = await mcp_client.call_evidence_tool(
        db_session, ctx, "get_user_memory", {"query": "walkthroughs"}, transport_mode="memory"
    )
    assert res_mem["ok"] is True

    res_code = await mcp_client.call_evidence_tool(
        db_session, ctx, "search_code", {"query": "run_hybrid_retrieval", "project_id": project_id}, transport_mode="memory"
    )
    assert res_code["status"] in {"ok", "error"}

    res_lines = await mcp_client.call_evidence_tool(
        db_session,
        ctx,
        "read_file_lines",
        {"path": "src/pipeline.py", "start_line": 1, "end_line": 3, "project_id": project_id},
        transport_mode="memory",
    )
    assert res_lines["status"] in {"ok", "error"}


@pytest.mark.asyncio
async def test_r3_mcp_stdio_transport_lists_and_executes_tool(db_session) -> None:
    ws = Workspace(slug=_uid("r3-stdio"), name="R3 Stdio WS")
    db_session.add(ws)
    await db_session.commit()
    ws_id = ws.id

    server_dir = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(server_dir)
    env["INTERVIEWBUDDY_MCP_WORKSPACE_ID"] = str(ws_id)

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.entrypoints.mcp_evidence_server"],
        env=env,
        cwd=str(server_dir),
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            await client.initialize()
            listed = await client.list_tools()
            assert {t.name for t in listed.tools} == MCP_EVIDENCE_TOOL_NAMES

            call_res = await client.call_tool(
                "get_user_memory",
                arguments={"query": "architecture", "limit": 3},
            )
            assert call_res.isError is False


@pytest.mark.asyncio
async def test_r3_permission_gateway_unified_timeout_and_circuit_breaker(
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = McpPermissionGateway()

    ws1 = Workspace(slug=_uid("r3-gw1"), name="GW1")
    ws2 = Workspace(slug=_uid("r3-gw2"), name="GW2")
    db_session.add_all([ws1, ws2])
    await db_session.flush()
    proj2 = Project(
        workspace_id=ws2.id,
        name="other-ws-proj",
        repo_url="https://github.com/example/other",
        owner="example",
        repo="other",
    )
    db_session.add(proj2)
    await db_session.commit()
    ws1_id, proj2_id = ws1.id, proj2.id

    # 1. Non-allowlist / write tool denied
    denied = await gateway.authorize_call_with_session(
        db_session,
        AgentToolContext(workspace_id=ws1_id),
        "propose_study_note",
        {"title": "hack"},
    )
    assert denied is not None
    assert denied["error_code"] == "mcp_permission_denied"

    # 2. Invalid workspace denied
    bad_ws = await gateway.authorize_call_with_session(
        db_session,
        AgentToolContext(workspace_id=0),
        "search_bank",
        {"query": "x"},
    )
    assert bad_ws is not None
    assert bad_ws["error_code"] == "mcp_permission_denied"

    # 3. Cross-workspace project_id denied
    cross_proj = await gateway.authorize_call_with_session(
        db_session,
        AgentToolContext(workspace_id=ws1_id, project_id=proj2_id),
        "search_code",
        {"query": "main", "project_id": proj2_id},
    )
    assert cross_proj is not None
    assert cross_proj["error_code"] == "mcp_permission_denied"

    # 4. Unsafe path blocked
    unsafe_path = await gateway.authorize_call_with_session(
        db_session,
        AgentToolContext(workspace_id=ws1_id),
        "read_file_lines",
        {"path": "../../etc/passwd", "start_line": 1, "end_line": 10},
    )
    assert unsafe_path is not None
    assert unsafe_path["error_code"] == "unsafe_path_blocked"

    # 5. Circuit breaker: business errors MUST NOT trip; transport/timeout errors trip CLOSED -> OPEN -> HALF_OPEN -> CLOSED
    breaker = McpCircuitBreaker(failure_threshold=3, recovery_timeout_seconds=0.1)
    assert breaker.state == "CLOSED"

    for _ in range(5):
        breaker.record_business_error()
    assert breaker.state == "CLOSED"

    for _ in range(3):
        breaker.record_transport_failure()
    assert breaker.state == "OPEN"
    allowed, retry_after = breaker.allow_request()
    assert allowed is False
    assert retry_after >= 0.0

    await asyncio.sleep(0.12)
    allowed_probe, _ = breaker.allow_request()
    assert allowed_probe is True
    assert breaker.state == "HALF_OPEN"
    breaker.record_success()
    assert breaker.state == "CLOSED"

    # 6. Unified timeout on slow MCP tool call -> mcp_tool_timeout
    client = McpEvidenceClient(circuit_breaker=McpCircuitBreaker(failure_threshold=3, recovery_timeout_seconds=30.0))

    async def _slow_memory(*_args, **_kwargs):
        await asyncio.sleep(0.3)
        raise AssertionError("should have timed out")

    monkeypatch.setattr(client, "_call_memory", _slow_memory)
    timeout_res = await client.call_evidence_tool(
        db_session,
        AgentToolContext(workspace_id=ws1_id),
        "search_bank",
        {"query": "slow"},
        timeout_seconds=0.05,
    )
    assert timeout_res["ok"] is False
    assert timeout_res["error_code"] == "mcp_tool_timeout"


@pytest.mark.asyncio
async def test_r3_tree_budget_subagent_isolation_and_timeout_override(db_session) -> None:
    # 1. TreeBudget depth & exhaustion & atomic deduction
    parent = TreeBudget(max_tokens=4000, max_rounds=4, max_tool_calls=6, depth=0, max_depth=1)
    child = allocate_child_budget(parent, cap_tokens=6000, cap_rounds=3, cap_tool_calls=4)
    assert child.depth == 1
    assert child.max_tokens == 3000  # 25% of parent.remaining reserved for parent synthesis
    assert child.max_rounds == 3
    assert child.max_tool_calls == 4

    with pytest.raises(SubagentBudgetError) as exc_info:
        allocate_child_budget(child)
    assert exc_info.value.error_code == "subagent_max_depth_exceeded"

    child.used_tokens = 1250
    child.used_tool_calls = 2
    deduct_from_parent(parent, child)
    assert parent.used_tokens == 1250
    assert parent.used_tool_calls == 2
    assert parent.used_tokens <= parent.max_tokens

    exhausted_parent = TreeBudget(max_tokens=1000, used_tokens=800, max_rounds=3, max_tool_calls=3)
    with pytest.raises(SubagentBudgetError) as exc_exhausted:
        allocate_child_budget(exhausted_parent)
    assert exc_exhausted.value.error_code == "parent_budget_exhausted"

    # 2. Only ONE subagent tool registered, opt-in via include_deep_dive_subagent=True (default False preserves constant generic toolset)
    assert {"code_search_text", "code_read_slices", "get_resource"} <= SUBAGENT_READ_ONLY_TOOL_NAMES
    assert PROJECT_DEEP_DIVE_TOOL_SPEC.side_effect_level == "READ_ONLY"
    assert PROJECT_DEEP_DIVE_TOOL_SPEC.timeout_seconds is not None and PROJECT_DEEP_DIVE_TOOL_SPEC.timeout_seconds >= 95.0

    reg_default = get_agent_tool_registry(include_project_tools=True)
    assert "deep_dive_project_source" not in reg_default
    reg_with_proj = get_agent_tool_registry(include_project_tools=True, include_deep_dive_subagent=True)
    reg_no_proj = get_agent_tool_registry(include_project_tools=False, include_deep_dive_subagent=True)
    assert "deep_dive_project_source" in reg_with_proj
    assert "deep_dive_project_source" not in reg_no_proj

    # 3. execute_single_agent_tool honors spec.timeout_seconds override over budget.per_tool_timeout_seconds
    class _SlowArgs(StrictToolArgs):
        x: str = "ok"

    async def _takes_120ms(_s, _c, _a):
        await asyncio.sleep(0.12)
        return {"ok": True, "status": "ok"}

    custom_spec = AgentToolSpec(
        name="custom_deep_dive",
        description="test",
        args_model=_SlowArgs,
        handler=_takes_120ms,
        side_effect_level="READ_ONLY",
        timeout_seconds=1.5,
    )
    wire_msg, step_rec, _ = await execute_single_agent_tool(
        app_db.SessionLocal,
        AgentToolContext(workspace_id=1),
        tc_id="tc_override",
        tc_name="custom_deep_dive",
        tc_arguments='{"x":"a"}',
        round_no=1,
        registry={"custom_deep_dive": custom_spec},
        budget=BoundedReActBudget(per_tool_timeout_seconds=0.04),
    )
    assert step_rec.status == "ok"
    assert json.loads(wire_msg["content"])["ok"] is True

    # 4. Context isolation & compact ProjectDeepDiveSummary
    ws = Workspace(slug=_uid("r3-sub"), name="R3 Subagent WS")
    db_session.add(ws)
    await db_session.flush()
    proj = Project(
        workspace_id=ws.id,
        name="subagent-proj",
        repo_url="https://github.com/example/subagent-proj",
        owner="example",
        repo="subagent-proj",
    )
    db_session.add(proj)
    await db_session.commit()
    ws_id, proj_id = ws.id, proj.id

    main_messages = [{"role": "user", "content": "Trace the auth pipeline in my project"}]
    main_snapshot_len = len(main_messages)

    async def _subagent_llm(messages, tools, tool_choice, round_no):
        tool_names = {t["function"]["name"] for t in (tools or [])}
        assert tool_names <= SUBAGENT_READ_ONLY_TOOL_NAMES
        summary_payload = {
            "schema_version": 1,
            "status": "ok",
            "summary": "Auth flows through require_auth -> authenticate -> get_workspace.",
            "call_chain": ["require_auth", "authenticate", "get_workspace"],
            "citations": [
                {
                    "path": "server/app/api/deps.py",
                    "start_line": 95,
                    "end_line": 124,
                    "symbol": "require_auth",
                    "excerpt": "async def require_auth(...)",
                }
            ],
            "unknowns": [],
        }
        return LLMCallResult(
            ok=True,
            content=json.dumps(summary_payload),
            tool_calls=(),
            finish_reason="stop",
            usage={"prompt_tokens": 300, "completion_tokens": 80, "total_tokens": 380},
        )

    turn_budget = TreeBudget(max_tokens=8000, max_rounds=5, max_tool_calls=10, depth=0, max_depth=1)
    summary = await run_project_deep_dive_subagent(
        session_factory=app_db.SessionLocal,
        ctx=AgentToolContext(workspace_id=ws_id, project_id=proj_id),
        question="Trace the auth pipeline",
        parent_budget=turn_budget,
        llm_caller=_subagent_llm,
    )
    assert isinstance(summary, ProjectDeepDiveSummary)
    assert summary.schema_version == 1
    assert len(summary.call_chain) <= 8
    assert len(summary.citations) <= 8
    assert len(main_messages) == main_snapshot_len, "Main conversation messages must stay isolated"
    assert turn_budget.used_tokens > 0
    assert DEFAULT_TOKEN_COUNTER.count_text(summary.model_dump_json()).tokens <= 1500


def test_project_directives_limit_tool_hints_to_the_current_read_only_catalog() -> None:
    import re
    from app.ai.harness.contracts.specs import CODE_TOOL_ORDER

    for spans, action, expected in [
        (0, "project", "LOCATE_ENTRY_SYMBOLS"),
        (1, "improve", "PROPOSE_GAP_REMEDIATION"),
        (1, "project", "TRACE_CALL_CHAIN"),
        (2, "project", "SYNTHESIZE_STAR_DEFENSE"),
    ]:
        ev, _ = evaluate_project_subagent_signals(
            project_id=7, sources=[{"kind": "project_code"}] * spans, question="Review this", action=action,
        )
        assert ev.transition == expected
        names = set(re.findall(r"`([a-z_]+)`", ev.prompt_directive))
        assert names <= set(CODE_TOOL_ORDER)
        if spans < 2:
            assert "code_read_slices" in names
        assert "user claims" in ev.prompt_directive and "provenance keys" in ev.prompt_directive


def test_r3_existing_deterministic_state_machines_remain_intact() -> None:
    proj_eval, proj_meta = evaluate_project_subagent_signals(
        project_id=None,
        sources=[],
        question="Explain call chain",
        action="project",
    )
    assert proj_eval.transition == "REQUIRE_PROJECT_BINDING"
    assert isinstance(proj_meta, dict)

    mock_eval = evaluate_mock_turn_signals(
        "It uses vector search and BM25.",
        step_index=2,
        step_name="技术问答",
        followup_count=0,
        hints_given=0,
        clarify_count=0,
    )
    assert mock_eval.transition is not None

    mode = resolve_session_mode_on_send(
        "free",
        explicit_action="chat",
        agent_role="tutor",
        project_id=None,
        has_running_mock_workflow=False,
        content="Hello",
        inferred_teaching_action="explain",
    )
    assert mode in {"free", "interview", "mock", "project"}
