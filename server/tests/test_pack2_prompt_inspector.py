"""Pack 2 tests — Real Prompt Debug payload, secret redaction, 120KB ceiling, and Owner/Dev gating."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.api.v1.study_chat import message_item
from app.ai.harness.context.debug_snapshot import (
    MAX_PROMPT_DEBUG_BYTES,
    PROMPT_DEBUG_VERSION,
    build_prompt_debug_payload,
    redact_prompt_debug_text,
)


def test_redact_prompt_debug_text_scrubs_secrets():
    raw = (
        "Using key sk-abc1234567890xyz and Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig "
        "api_key=super_secret_token_999 ghp_1234567890abcdef1234"
    )
    cleaned = redact_prompt_debug_text(raw)
    assert "sk-abc1234567890xyz" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "super_secret_token_999" not in cleaned
    assert "ghp_1234567890abcdef1234" not in cleaned
    assert "[REDACTED" in cleaned


def test_build_prompt_debug_payload_captures_real_breakdown_and_enforces_120kb_cap():
    huge_system = ("系统指令段落：" + ("A" * 500) + "\n") * 120  # ~60KB
    huge_msg = ("历史上下文：" + ("B" * 500) + "\n") * 200  # ~100KB
    messages = [
        {"role": "system", "content": huge_system + " API_TOKEN=my_secret_value_123456"},
        {"role": "user", "content": huge_msg},
    ]
    tools = [
        {"type": "function", "function": {"name": "read_project_file", "description": "Read repo file", "parameters": {"properties": {"path": {"type": "string"}}}}},
        {"type": "function", "function": {"name": "render_diagram", "description": "Render diagram", "parameters": {"properties": {"spec": {"type": "string"}}}}},
    ]
    selected = SimpleNamespace(
        tier="flash",
        context=64000,
        output_tokens=8000,
        config={"provider": "deepseek", "model": "deepseek-chat"},
    )
    call = {
        "provider": "deepseek",
        "requested_model": "deepseek-chat",
        "reported_model": "deepseek-flash",
        "tier": "flash",
        "thinking_mode": "disabled",
        "usage": {"prompt_tokens": 13498, "completion_tokens": 305, "cached_tokens": 512},
        "cached_tokens": 512,
        "cache_hit_rate": 0.456,
        "elapsed_ms": 2210,
        "first_visible_body_ms": 780,
        "finish_reason": "stop",
        "outcome": "completed",
    }
    turn = {
        "coach": {"active_skill": "grill"},
        "request_data": {
            "turns": [{"speaker": "user", "text": "上一轮回答"}],
            "earlier_excerpts": [{"id": 1, "speaker": "user", "excerpt": "更早消息"}],
            "pinned_facts": ["目标 AI Agent 社招"],
            "rolling_summary": "已讨论功能层",
        },
        "sources": [
            {
                "kind": "user_memory",
                "id": "mem:101",
                "label": "核心身份",
                "text": json.dumps({"memory_id": 101, "type": "Identity", "tier": "core", "content": "AI Agent 社招", "relevance_score": 0.91}, ensure_ascii=False),
            },
            {"kind": "project_file", "id": "f1", "label": "orchestrator.py", "text": "def _generate(): pass"},
        ],
        "memory_retrieval_meta": {
            "filtered_out_count": 4,
            "threshold": 0.55,
            "filtered_samples": [{"memory_id": 9, "mtype": "TaskCompletion", "score": 0.21, "content": "旧日志"}],
        },
    }
    trace = {
        "agent_role": "interviewer",
        "active_skills": ["grill"],
        "react_loop": {"steps": [{"step": 1, "tool": "read_project_file", "status": "ok", "duration_ms": 180}]},
    }

    payload = build_prompt_debug_payload(
        messages=messages,
        active_tools=tools,
        selected=selected,
        call=call,
        turn=turn,
        trace=trace,
        allowance=6000,
        total_available_tools=18,
        tools_pruned_reason="headroom_below_1024_dropped_tools",
        headroom_guard_triggered=True,
        tools_tokens_est=1840,
        saved_tool_tokens_est=7120,
    )

    assert payload["version"] == PROMPT_DEBUG_VERSION
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(serialized) <= MAX_PROMPT_DEBUG_BYTES, f"Exceeded 120KB cap: {len(serialized)}"
    assert "my_secret_value_123456" not in serialized.decode("utf-8")
    assert payload["call_summary"]["prompt_tokens_actual"] == 13498
    assert payload["call_summary"]["headroom_guard_triggered"] is True
    assert payload["tools"]["active_count"] == 2
    assert payload["tools"]["skipped_count"] == 16
    assert payload["memories"]["injected_count"] == 1
    assert payload["memories"]["filtered_out_count"] == 4
    assert len(payload["react_steps"]) == 1


def test_message_item_hides_prompt_debug_from_non_developer():
    row = SimpleNamespace(
        id=99,
        request_id="req-99",
        role="assistant",
        content="回复内容",
        status="completed",
        action="explain",
        sources=[],
        created_at=None,
        attempt=1,
        error=None,
        model="deepseek-chat",
        project_id=None,
        coach={
            "trace": {
                "stage": "completed",
                "prompt_debug": {
                    "version": PROMPT_DEBUG_VERSION,
                    "system_prompt": {"text": "SECRET SYSTEM PROMPT"},
                },
            }
        },
    )
    dev_item = message_item(row, is_developer=True)
    std_item = message_item(row, is_developer=False)
    assert dev_item["trace"]["prompt_debug"]["version"] == PROMPT_DEBUG_VERSION
    assert "trace" not in std_item
