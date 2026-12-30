"""Gate 2 Challenger empirical regression & boundary tests (R1–R3)."""
from __future__ import annotations

import asyncio
import json
import types

import pytest

from app.ai.harness import tools as tools_pkg
from app.ai.harness.loop.react import run_bounded_react_loop
from app.ai.harness.loop.react_helpers import BoundedReActBudget
from app.ai.harness.loop.trajectory import (
    build_tool_observation_entry,
    redact_trajectory_value,
)
from app.ai.harness.mcp.gateway import McpCircuitBreaker, McpPermissionGateway
from app.ai.harness.subagents.project_deep_dive import (
    PROJECT_DEEP_DIVE_TOOL_SPEC,
    SubagentBudgetError,
    TreeBudget,
    allocate_child_budget,
    deduct_from_parent,
    use_subagent_llm_caller,
    use_subagent_session_factory,
    use_tree_budget,
)
from app.ai.harness.loop.replay_executor import FrozenToolExecutor
from app.ai.harness.loop.replay_service import compute_trajectory_diff
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.ai.llm.adapter.client import AgentAdapter
from app.ai.llm.adapter.replay_transport import (
    ReplayTransport,
    use_replay_transport,
)
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.api.v1.trajectories import _serialize_step, _serialize_trajectory_summary
from app.domains.assessment.grading.sandbox_runner import is_coding_question, run_code_for_question
from app.domains.project.sources import _ensure_codekit
from app.models.trajectory import AgentTrajectory, AgentTrajectoryStep

_ensure_codekit()
from codekit.sandbox import DockerSandbox, SandboxConfig, SandboxExecRequest  # noqa: E402


class _AsyncDummySession:
    async def rollback(self) -> None:
        pass

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def scalar(self, *args, **kwargs):
        return None


class _DummySessionCtx:
    async def __aenter__(self) -> _AsyncDummySession:
        return _AsyncDummySession()

    async def __aexit__(self, *args) -> bool:
        return False


def test_decision_diff_token_delta_preserved_while_secrets_redacted() -> None:
    """Regression: redact_trajectory_value must NOT turn decision_diff['token_delta'] into '[REDACTED]'."""
    diff = compute_trajectory_diff(
        [
            {
                "step_index": 0,
                "messages": [{"role": "user", "content": "hi"}],
                "assistant_content": "parent answer",
                "tool_calls": [],
                "usage": {"total_tokens": 500},
            }
        ],
        [
            {
                "step_index": 0,
                "messages": [{"role": "user", "content": "hi"}],
                "assistant_content": "child answer",
                "tool_calls": [],
                "usage": {"total_tokens": 180},
            }
        ],
        fork_from_step=0,
        parent_total_tokens=500,
        child_total_tokens=180,
    )
    assert diff["token_delta"] == -320

    redacted_diff = redact_trajectory_value(diff)
    assert redacted_diff["token_delta"] == -320, (
        f"decision_diff['token_delta'] was corrupted by redactor: {redacted_diff['token_delta']!r}"
    )

    traj_row = AgentTrajectory(
        id=1,
        short_code="TRJ-DIFFTEST",
        workspace_id=1,
        kind="fork",
        status="COMPLETED",
        total_steps=1,
        total_tokens=180,
        decision_diff=diff,
    )
    summary_payload = _serialize_trajectory_summary(traj_row)
    assert summary_payload["decision_diff"]["token_delta"] == -320

    step_row = AgentTrajectoryStep(
        id=10,
        trajectory_id=1,
        step_index=0,
        round_no=1,
        messages=[{"role": "user", "content": "Bearer super_secret_token_987654321"}],
        assistant_content="sk-assistantsecret1234567890",
        tool_calls=[],
        tool_observations=[
            build_tool_observation_entry(
                tool_call_id="tc1",
                tool_name="read_file_lines",
                side_effect_level="READ_ONLY",
                status="ok",
                error_code=None,
                truncated=False,
                elapsed_ms=1.0,
                content="api_key=sk-toolobssecret1234567890",
            )
        ],
        finish_reason="stop",
        usage={"prompt_tokens": 100, "completion_tokens": 80, "total_tokens": 180},
    )
    step_payload = _serialize_step(step_row)
    dumped = json.dumps(step_payload)
    assert "super_secret_token" not in dumped
    assert "sk-assistantsecret" not in dumped
    assert "sk-toolobssecret" not in dumped
    assert step_payload["usage"]["total_tokens"] == 180


@pytest.mark.asyncio
async def test_r1_concurrent_replay_transport_isolation_and_frozen_policies() -> None:
    adapter = AgentAdapter()

    async def _run(idx: int) -> tuple[str | None, list[str], str | None]:
        tr = ReplayTransport(
            [
                {
                    "id": idx + 1,
                    "step_index": 0,
                    "messages": [{"role": "user", "content": f"q-{idx}"}],
                    "assistant_content": f"a-{idx}",
                    "tool_calls": [],
                    "finish_reason": "stop",
                    "usage": {"total_tokens": 10},
                }
            ],
            mode="frozen_recorded",
        )
        chunks: list[str] = []
        with use_replay_transport(tr):
            await asyncio.sleep(0.005 * ((idx % 3) + 1))
            res = await adapter.complete(
                [{"role": "user", "content": f"q-{idx}"}],
                stream=True,
                on_content=lambda c: chunks.append(c),
            )
        return res.content, chunks, res.meta.get("cost_basis")

    out = await asyncio.gather(*(_run(i) for i in range(8)))
    for i, (content, chunks, basis) in enumerate(out):
        assert content == f"a-{i}"
        assert chunks == [f"a-{i}"]
        assert basis == "replay_frozen"

    class _Args(StrictToolArgs):
        query: str = "x"

    calls: list[str] = []

    async def _ro(session, ctx, args):
        calls.append(f"ro:{args.query}")
        return {"ok": True, "status": "ok", "src": "live"}

    async def _wr(session, ctx, args):
        calls.append(f"wr:{args.query}")
        return {"ok": True, "status": "ok"}

    reg = {
        "search_bank": AgentToolSpec("search_bank", "ro", _Args, "READ_ONLY", _ro),
        "propose_study_note": AgentToolSpec("propose_study_note", "wr", _Args, "PROPOSAL_WRITE", _wr),
    }
    ctx = AgentToolContext(workspace_id=1)

    ex_only = FrozenToolExecutor([], policy="frozen_only")
    _, miss_rec, _ = await ex_only.execute_tool(
        lambda: _DummySessionCtx(),
        ctx,
        tc_id="t1",
        tc_name="search_bank",
        tc_arguments='{"query":"x"}',
        round_no=1,
        registry=reg,
        budget=BoundedReActBudget(),
    )
    assert miss_rec.error_code == "frozen_replay_tool_miss"
    assert calls == []

    ex_ro = FrozenToolExecutor([], policy="frozen_or_readonly")
    wire_ro, _, _ = await ex_ro.execute_tool(
        lambda: _DummySessionCtx(),
        ctx,
        tc_id="t2",
        tc_name="search_bank",
        tc_arguments='{"query":"ok_ro"}',
        round_no=1,
        registry=reg,
        budget=BoundedReActBudget(),
    )
    _, wr_rec, _ = await ex_ro.execute_tool(
        lambda: _DummySessionCtx(),
        ctx,
        tc_id="t3",
        tc_name="propose_study_note",
        tc_arguments='{"query":"blocked"}',
        round_no=1,
        registry=reg,
        budget=BoundedReActBudget(),
    )
    assert "live" in wire_ro["content"]
    assert wr_rec.error_code == "frozen_replay_write_blocked"
    assert calls == ["ro:ok_ro"]


@pytest.mark.asyncio
async def test_r2_sandbox_path_traversal_purpose_and_non_code_rejection() -> None:
    sbx = DockerSandbox(SandboxConfig(enabled=True))
    for bad_path in ("../etc/passwd", "/etc/passwd", "a/b\x00.py", "runner.py", "payload.json"):
        res = await sbx.execute_cold(
            SandboxExecRequest(
                purpose="readonly_unittest",
                code="print(1)",
                read_only_files={bad_path: "x"},
            )
        )
        assert res.status == "security_blocked"

    bad_req = types.SimpleNamespace(
        language="python",
        purpose="arbitrary_shell",
        code="print(1)",
        test_cases=[],
        read_only_files=None,
    )
    assert sbx.validate_request(bad_req) is not None  # type: ignore[arg-type]

    non_code_eq = types.SimpleNamespace(
        frozen_snapshot={"qtype": "short_answer"},
        creation_snapshot=None,
        question=None,
    )
    assert not is_coding_question(non_code_eq)
    with pytest.raises(ValueError):
        await run_code_for_question(non_code_eq, code="print(1)")


@pytest.mark.asyncio
async def test_r3_gateway_circuit_breaker_and_subagent_isolation() -> None:
    gw = McpPermissionGateway()
    ctx = AgentToolContext(workspace_id=1, project_id=1)
    for denied_tool in ("propose_study_note", "update_memory", "unknown_tool"):
        res = gw.authorize_call(ctx, denied_tool, {})
        assert res is not None and res["error_code"] == "mcp_permission_denied"

    now = [100.0]
    cb = McpCircuitBreaker(failure_threshold=2, recovery_timeout_seconds=5.0, clock=lambda: now[0])
    for _ in range(5):
        cb.record_business_error()
    assert cb.state == "CLOSED" and cb.failure_count == 0
    cb.record_transport_failure()
    cb.record_transport_failure()
    assert cb.state == "OPEN"
    assert cb.allow_request()[0] is False
    now[0] += 5.1
    assert cb.state == "HALF_OPEN"
    assert cb.allow_request()[0] is True
    assert cb.allow_request()[0] is False
    cb.record_success()
    assert cb.state == "CLOSED"

    parent_b = TreeBudget(max_tokens=5000, max_rounds=4, max_tool_calls=6, depth=0, max_depth=1)
    child_b = allocate_child_budget(parent_b, cap_tokens=2000, cap_rounds=2, cap_tool_calls=3)
    with pytest.raises(SubagentBudgetError) as depth_exc:
        allocate_child_budget(child_b)
    assert depth_exc.value.error_code == "subagent_max_depth_exceeded"
    child_b.used_tokens = 400
    child_b.used_tool_calls = 2
    deduct_from_parent(parent_b, child_b)
    assert parent_b.used_tokens == 400 and parent_b.used_tool_calls == 2

    tools_pkg.ensure_default_tools_bootstrapped()
    orig_specs = tools_pkg.READ_ONLY_TOOL_SPECS
    marker = "RAW_SUBAGENT_READ_LINE_INTERNAL_ONLY"

    async def _fake_read_lines(session, tool_ctx, args):
        return {"ok": True, "status": "ok", "path": args.path, "content": f"1: {marker}"}

    tools_pkg.READ_ONLY_TOOL_SPECS = tuple(
        AgentToolSpec(s.name, s.description, s.args_model, s.side_effect_level, _fake_read_lines, s.timeout_seconds)
        if s.name == "read_file_lines"
        else s
        for s in orig_specs
    )
    try:
        async def _sub_llm(msgs, tools, tool_choice, rno):
            if rno == 0:
                return LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=(
                        ToolCallItem(
                            id="s1",
                            name="read_file_lines",
                            arguments='{"path":"app/main.py","start_line":1,"end_line":10}',
                        ),
                    ),
                    finish_reason="tool_calls",
                    usage={"total_tokens": 50},
                )
            return LLMCallResult(
                ok=True,
                content=json.dumps({"status": "ok", "summary": "Compact summary", "call_chain": [], "citations": [], "unknowns": []}),
                tool_calls=(),
                finish_reason="stop",
                usage={"total_tokens": 60},
            )

        async def _parent_llm(msgs, tools, tool_choice, rno):
            return LLMCallResult(ok=True, content="Main done", tool_calls=(), finish_reason="stop", usage={"total_tokens": 30})

        with use_tree_budget(TreeBudget(max_tokens=8000, max_rounds=4, max_tool_calls=6, depth=0, max_depth=1)) as p_b, \
             use_subagent_llm_caller(_sub_llm), \
             use_subagent_session_factory(lambda: _DummySessionCtx()):
            outcome = await run_bounded_react_loop(
                initial_result=LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=(
                        ToolCallItem(
                            id="p1",
                            name="deep_dive_project_source",
                            arguments='{"question":"trace main","project_id":1}',
                        ),
                    ),
                    finish_reason="tool_calls",
                    usage={"total_tokens": 20},
                ),
                base_messages=[{"role": "system", "content": "main"}, {"role": "user", "content": "trace"}],
                tools=[PROJECT_DEEP_DIVE_TOOL_SPEC.to_openai_schema()],
                llm_caller=_parent_llm,
                session_factory=lambda: _DummySessionCtx(),
                ctx=ctx,
            )
        parent_hist = json.dumps(outcome.messages_history)
        assert marker not in parent_hist
        assert "Compact summary" in parent_hist
        assert p_b.used_tokens == 110
        assert p_b.used_tool_calls == 1
    finally:
        tools_pkg.READ_ONLY_TOOL_SPECS = orig_specs
