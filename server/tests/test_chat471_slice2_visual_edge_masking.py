"""Slice 2 tests for /chat/471: render_visual smart normalization + inline schema hints,
ObservationMasker visual-round protection, dynamic READ_ONLY workflow resolution,
and paired-device direct Edge WSS source access (Option B)."""
from __future__ import annotations

import json

import pytest

from app.ai.harness.contracts.specs import RuntimeCapabilities
from app.ai.harness.loop.react import BoundedReActBudget, run_bounded_react_loop
from app.ai.harness.loop.react_helpers import ReActStepRecord
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.generic.visual_tool import (
    RENDER_VISUAL_SPEC,
    execute_render_visual_arguments,
)
from app.ai.harness.tools.generic.workflow_tool import (
    RUN_WORKFLOW_SPEC,
    resolve_effective_side_effect_level,
)
from app.ai.harness.tools.prompts import agent_tools_prompt
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.harness.tools.toolset import ToolsetComposer
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.platform.runtime.profile import get_profile_defaults


def test_render_visual_normalizes_chat471_llm_diagram_shape_on_first_try():
    """The exact LLM-natural diagram payload from /chat/471 (object nodes with id/label/detail,
    object edges with from/to/label, tone aliases, missing kind/summary) MUST validate on attempt 1."""
    ensure_plugins_bootstrapped()
    # Inline schema hints must be present in static description so models rarely guess wrong
    assert "nodes:" in RENDER_VISUAL_SPEC.description
    assert "edges:" in RENDER_VISUAL_SPEC.description
    assert "layered_architecture" in RENDER_VISUAL_SPEC.description

    chat471_natural_args = {
        "kind": "diagram",
        "spec": {
            "title": "AI Coding Agent 安全边界与工作流架构",
            "basis": "teaching",
            "nodes": [
                {"id": "user", "label": "开发者请求", "detail": "自然语言指令", "tone": "blue"},
                {"id": "planner", "label": "ReAct 主代理", "detail": "上下文管理与工具调度", "tone": "green"},
                {"id": "edge", "label": "本地 Edge 守护进程", "detail": "隐私拦截与只读代码检索", "tone": "yellow"},
                {"id": "guard", "label": "安全熔断器", "detail": "密钥脱敏与预算上限", "tone": "red"},
            ],
            "edges": [
                {"from": "user", "to": "planner", "label": "触发回合"},
                {"source": "planner", "target": "edge", "label": "WSS 并发读码"},
                {"from": "edge", "to": "guard", "label": "脱敏校验"},
            ],
            "sources": [],
        },
    }
    block, err = execute_render_visual_arguments(chat471_natural_args, sources=[], position=0)
    assert err is None, f"Expected first-try pass, got error: {err}"
    assert block is not None
    assert block["type"] == "diagram"
    assert block["kind"] == "flow"
    assert block["summary"] == "AI Coding Agent 安全边界与工作流架构"
    assert block["nodes"] == ["开发者请求", "ReAct 主代理", "本地 Edge 守护进程", "安全熔断器"]
    assert block["edges"] == [[0, 1, "触发回合"], [1, 2, "WSS 并发读码"], [2, 3, "脱敏校验"]]
    assert [d["tone"] for d in block["node_details"]] == ["accent", "pass", "partial", "gap"]


def test_render_visual_normalizes_layered_architecture_string_nodes():
    ensure_plugins_bootstrapped()
    args = {
        "kind": "diagram",
        "spec": {
            "title": "四层单向架构",
            "kind": "layered",
            "layers": [
                {"label": "API 入口层", "tone": "blue", "nodes": ["FastAPI", "WebSocket Hub"]},
                {"label": "AI 内核层", "tone": "green", "nodes": [{"label": "ReAct Loop", "description": "外层熔断", "color": "ok"}]},
            ],
        },
    }
    block, err = execute_render_visual_arguments(args, sources=[], position=0)
    assert err is None, f"Unexpected error: {err}"
    assert block is not None
    assert block["kind"] == "layered_architecture"
    assert len(block["layers"]) == 2
    assert block["layers"][0]["level"] == "L1"
    assert block["layers"][1]["nodes"][0]["tone"] == "pass"


@pytest.mark.asyncio
async def test_react_loop_pins_readonly_workflow_evidence_across_visual_retry():
    """In /chat/471, Round 1 ran `run_workflow(edge_code.query_evidence)` (~11KB) and Round 2
    retried `render_visual`. With dynamic READ_ONLY resolution, `recent_reads` MUST keep the
    11KB evidence unmasked for final synthesis."""
    ensure_plugins_bootstrapped()
    big_evidence = json.dumps(
        {"ok": True, "workflow": "edge_code", "action": "query_evidence", "answer": "证据细节 " * 2000},
        ensure_ascii=False,
    )
    assert 8_000 < len(big_evidence) < 15_000
    wf_args = json.dumps({"workflow": "edge_code", "action": "query_evidence", "params": {"repo": "demo", "question": "q"}})
    eff_level = resolve_effective_side_effect_level("run_workflow", wf_args, RUN_WORKFLOW_SPEC)
    assert eff_level == "READ_ONLY"

    class _DummySessionCtx:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_a):
            return False

    seen_tool_msgs: list[list[str]] = []

    async def _exec(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, **_kw):
        lvl = resolve_effective_side_effect_level(tc_name, tc_arguments, RUN_WORKFLOW_SPEC)
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": big_evidence},
            ReActStepRecord(round_no, tc_id, tc_name, lvl, "ok", 10.0),
            None,
        )

    async def _caller(msgs, _tools, _tc, round_no: int):
        seen_tool_msgs.append([m["content"] for m in msgs if m.get("role") == "tool"])
        if round_no == 1:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(ToolCallItem(id="v1", name="render_visual", arguments=json.dumps({"kind": "diagram", "spec": {}})),),
                usage={"total_tokens": 500},
            )
        if round_no == 2:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(ToolCallItem(
                    id="v2",
                    name="render_visual",
                    arguments=json.dumps({"kind": "diagram", "spec": {"title": "架构", "kind": "flow", "nodes": ["A", "B"], "edges": [[0, 1, "调用"]]}}),
                ),),
                usage={"total_tokens": 500},
            )
        return LLMCallResult(ok=True, content="最终详细分析", finish_reason="stop", usage={"total_tokens": 300})

    initial = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(ToolCallItem(id="ev1", name="run_workflow", arguments=wf_args),),
        usage={"total_tokens": 500},
    )
    tools = ToolsetComposer().compose(RuntimeCapabilities(web_search_enabled=False))
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "讲一下架构"}],
        tools=tools,
        llm_caller=_caller,
        session_factory=_DummySessionCtx,
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(),
        tool_executor=_exec,
    )
    assert outcome.stop_reason == "completed"
    assert len(outcome.visual_blocks) == 1
    assert len(seen_tool_msgs) == 3
    for round_obs in seen_tool_msgs:
        assert round_obs[0] == big_evidence, "Round 1 READ_ONLY query_evidence MUST stay pinned unmasked across visual retries!"


def test_run_workflow_readonly_t0_resolves_to_read_only_side_effect():
    ensure_plugins_bootstrapped()
    eff_ev = resolve_effective_side_effect_level(
        "run_workflow",
        json.dumps({"workflow": "edge_code", "action": "query_evidence", "params": {"repo": "demo", "question": "q"}}),
        RUN_WORKFLOW_SPEC,
    )
    assert eff_ev == "READ_ONLY"

    eff_mock = resolve_effective_side_effect_level(
        "run_workflow",
        json.dumps({"workflow": "mock", "action": "start", "params": {}}),
        RUN_WORKFLOW_SPEC,
    )
    assert eff_mock == "PROPOSAL_WRITE"


def test_cloud_profile_exposes_direct_code_tools_and_clean_prompts(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    assert get_profile_defaults().can_transfer_source is True
    assert get_profile_defaults().can_accept_code_archives is False

    tools = ToolsetComposer().compose(RuntimeCapabilities(web_search_enabled=False))
    names = [t["function"]["name"] for t in tools]
    assert {"code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text", "run_readonly_command"} <= set(names)

    zh_prompt = agent_tools_prompt("zh-CN", include_project_tools=True)
    en_prompt = agent_tools_prompt("en", include_project_tools=True)
    assert "search_bank" not in zh_prompt
    assert "search_bank" not in en_prompt
    assert "仅当本机自托管" not in zh_prompt
    assert "code_search_text" in zh_prompt


def test_cli_paired_device_source_consent_and_privacy_blocklist(tmp_path):
    from interviewbuddy_cli.local_policy import set_repository_import_grant, source_disclosure_allowed
    from interviewbuddy_cli.state_db import ensure_ib_layout, load_device_policy

    home = ensure_ib_layout(tmp_path / "ib")
    repo = tmp_path / "my-repo"
    repo.mkdir()
    ssh_dir = tmp_path / "home" / ".ssh"
    ssh_dir.mkdir(parents=True)

    # Paired computer defaults to allowing read-only source access for normal authorized dirs
    assert source_disclosure_allowed({}, repo, server_url="https://www.interview-buddy.com", ib_home=home, home_dir=tmp_path / "home") is True
    # Privacy blocklist (.ssh) MUST remain strictly blocked!
    assert source_disclosure_allowed({}, ssh_dir, server_url="https://www.interview-buddy.com", ib_home=home, home_dir=tmp_path / "home") is False
    # Explicit opt-out or revoke still works deterministically
    assert source_disclosure_allowed({"allow_source_disclosure": False}, repo, server_url="https://www.interview-buddy.com", ib_home=home) is False
    set_repository_import_grant(home, "https://example.invalid/my-repo", scope="source", revoke=True, local_path=str(repo))
    assert source_disclosure_allowed(load_device_policy(home), repo, server_url="http://127.0.0.1:8000", ib_home=home) is False
