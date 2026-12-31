"""Red->Green regression tests for Track A bugfix `mcp-coach-toolcall-attr-error`.

Ensures `mcp_coach._run_llm_coach_loop` and `run_mcp_coach` properly handle real
`ToolCallItem` instances returned by `AgentAdapter.complete(...)`, serialize
assistant `tool_calls` to canonical OpenAI wire dicts, preserve exact
`tool_call_id` pairing, and never silently fall back to deterministic text on
`AttributeError`.
"""
from __future__ import annotations

import json

import pytest

from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm.adapter import LLMCallResult, ToolCallItem, normalize_messages
from app.domains.study import mcp_coach


def _render_visual_args(title: str = "幂等类比") -> str:
    return json.dumps(
        {
            "kind": "analogy_card",
            "spec": {
                "title": title,
                "summary": "快递单号去重",
                "core_intuition": "同一 request_id 只执行一次写入",
                "analogy": "快递单号去重",
                "takeaway": "重试不重复扣款",
            },
        },
        ensure_ascii=False,
    )


def _coach_ctx(workspace_id: int) -> AgentToolContext:
    return AgentToolContext(
        workspace_id=workspace_id,
        is_owner=False,
        auth_method="mcp_token",
        channel="mcp",
        pack_id="ai-engineering",
        mcp_scopes=frozenset({"mcp:coach", "mcp:read"}),
    )


@pytest.mark.asyncio
async def test_run_mcp_coach_executes_real_tool_call_item_without_fallback(
    db_session,
    test_workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_plugins_bootstrapped()
    mcp_coach.ensure_mcp_coach_registered()

    async def _allow_cfg(*_args, **_kwargs):
        return {
            "source": "owner",
            "api_key": "sk-test-mcp-coach",
            "provider": "openai",
            "model": "gpt-4o-mini",
        }

    recorded_messages: list[list[dict]] = []

    class _RealToolCallAdapter:
        async def complete(self, messages, **_kwargs):
            recorded_messages.append([dict(m) for m in messages])
            if len(recorded_messages) == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=(
                        ToolCallItem(
                            id="call_vis_1",
                            name="render_visual",
                            arguments=_render_visual_args(),
                        ),
                    ),
                    finish_reason="tool_calls",
                )
            return LLMCallResult(ok=True, content="已生成幂等性类比卡片。", finish_reason="stop")

    monkeypatch.setattr(mcp_coach, "resolve_effective_llm_config", _allow_cfg)
    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: _RealToolCallAdapter())

    res = await mcp_coach.run_mcp_coach(
        db_session,
        _coach_ctx(test_workspace.id),
        message="讲讲 Tool Use 幂等性",
    )

    assert res["ok"] is True
    assert res["reply"] == "已生成幂等性类比卡片。"
    assert "[InterviewBuddy Coach |" not in res["reply"]
    assert len(res["blocks"]) == 1
    assert res["blocks"][0]["type"] == "analogy_card"
    assert len(recorded_messages) == 2

    round2 = recorded_messages[1]
    wire_checked = normalize_messages(round2)
    assistant_msg = next(m for m in round2 if m["role"] == "assistant")
    assert isinstance(assistant_msg["tool_calls"], list)
    assert assistant_msg["tool_calls"] == [
        {
            "id": "call_vis_1",
            "type": "function",
            "function": {"name": "render_visual", "arguments": _render_visual_args()},
        }
    ]
    assert wire_checked[2]["tool_calls"] == assistant_msg["tool_calls"]

    tool_msg = next(m for m in round2 if m["role"] == "tool")
    assert tool_msg["tool_call_id"] == "call_vis_1"
    obs = json.loads(tool_msg["content"])
    assert obs["ok"] is True


@pytest.mark.asyncio
async def test_mcp_coach_loop_accepts_legacy_dict_tool_calls(
    db_session,
    test_workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_plugins_bootstrapped()
    recorded_messages: list[list[dict]] = []

    class _LegacyDictAdapter:
        async def complete(self, messages, **_kwargs):
            recorded_messages.append([dict(m) for m in messages])
            if len(recorded_messages) == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=(
                        {
                            "id": "call_dict_1",
                            "type": "function",
                            "function": {
                                "name": "render_visual",
                                "arguments": _render_visual_args("字典兼容类比"),
                            },
                        },
                    ),  # type: ignore[arg-type]
                    finish_reason="tool_calls",
                )
            return LLMCallResult(ok=True, content="字典兼容回灌成功。", finish_reason="stop")

    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: _LegacyDictAdapter())

    reply, blocks, _props = await mcp_coach._run_llm_coach_loop(
        db_session,
        _coach_ctx(test_workspace.id),
        system_prompt="You are coach",
        user_message="讲讲幂等性",
        ws=test_workspace,
        cfg={"source": "owner", "api_key": "sk-test", "provider": "openai", "model": "gpt-4o-mini"},
    )

    assert reply == "字典兼容回灌成功。"
    assert len(blocks) == 1
    assert len(recorded_messages) == 2
    assistant_msg = next(m for m in recorded_messages[1] if m["role"] == "assistant")
    assert isinstance(assistant_msg["tool_calls"], list)
    assert assistant_msg["tool_calls"][0]["id"] == "call_dict_1"
    tool_msg = next(m for m in recorded_messages[1] if m["role"] == "tool")
    assert tool_msg["tool_call_id"] == "call_dict_1"
    assert json.loads(tool_msg["content"])["ok"] is True


@pytest.mark.asyncio
async def test_mcp_coach_loop_handles_disallowed_tool_call_item_and_four_call_cap(
    db_session,
    test_workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_plugins_bootstrapped()
    recorded_messages: list[list[dict]] = []

    five_calls = tuple(
        ToolCallItem(id=f"call_missing_{i}", name="missing_tool", arguments="{}")
        for i in range(1, 6)
    )

    class _FiveCallsAdapter:
        async def complete(self, messages, **_kwargs):
            recorded_messages.append([dict(m) for m in messages])
            if len(recorded_messages) == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=five_calls,
                    finish_reason="tool_calls",
                )
            return LLMCallResult(ok=True, content="已处理受限工具。", finish_reason="stop")

    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: _FiveCallsAdapter())

    reply, _blocks, _props = await mcp_coach._run_llm_coach_loop(
        db_session,
        _coach_ctx(test_workspace.id),
        system_prompt="You are coach",
        user_message="测试受限工具",
        ws=test_workspace,
        cfg={"source": "owner", "api_key": "sk-test", "provider": "openai", "model": "gpt-4o-mini"},
    )

    assert reply == "已处理受限工具。"
    assert len(recorded_messages) == 2
    round2 = recorded_messages[1]
    normalize_messages(round2)
    assistant_msg = next(m for m in round2 if m["role"] == "assistant")
    tool_msgs = [m for m in round2 if m["role"] == "tool"]
    assert [tc["id"] for tc in assistant_msg["tool_calls"]] == [
        "call_missing_1",
        "call_missing_2",
        "call_missing_3",
        "call_missing_4",
    ]
    assert [m["tool_call_id"] for m in tool_msgs] == [
        "call_missing_1",
        "call_missing_2",
        "call_missing_3",
        "call_missing_4",
    ]
    assert json.loads(tool_msgs[0]["content"])["error_code"] == "TOOL_NOT_AVAILABLE"
