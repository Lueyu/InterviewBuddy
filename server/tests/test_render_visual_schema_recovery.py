"""Red->Green regression tests for render_visual schema normalization, self-healing feedback, and telemetry."""
from __future__ import annotations

import json
import os

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://test:test@127.0.0.1:5432/interviewbuddy_core_test",
)

import pytest

from app.entrypoints.runtime_assembly import register_runtime_hooks

register_runtime_hooks()

from app.ai.harness.loop.react import run_bounded_react_loop  # noqa: E402
from app.ai.harness.loop.react_helpers import (  # noqa: E402
    BoundedReActBudget,
    execute_visual_render_call,
)
from app.ai.harness.tools import AgentToolContext  # noqa: E402
from app.ai.harness.tools.generic.visual_tool import (  # noqa: E402
    RENDER_VISUAL_SPEC,
    validate_render_visual_call,
)
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem  # noqa: E402


class _DummyAsyncSessionCtx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def commit(self):
        return None

    async def rollback(self):
        return None


def _render_visual_tool_def() -> list[dict]:
    return [RENDER_VISUAL_SPEC.to_openai_schema()]


def _valid_diagram_spec(title: str = "Agent 状态机") -> dict:
    return {
        "title": title,
        "summary": "展示 ReAct 调度与工具自愈状态流转",
        "kind": "state",
        "basis": "teaching",
        "nodes": ["思考规划", "调用工具", "生成回答"],
        "edges": [[0, 1, "触发调用"], [1, 2, "汇总结果"]],
        "sources": [],
    }


def _valid_analogy_spec(title: str = "KV-Cache 类比") -> dict:
    return {
        "title": title,
        "summary": "用书签机制类比前缀缓存命中",
        "core_intuition": "系统前缀保持字节不变即可复用已算好的注意力键值张量。",
        "analogy": "像把做完批注的章节夹上固定书签，翻页时无需从第一页重读。",
    }


def _valid_table_spec(title: str = "索引策略对比") -> dict:
    return {
        "title": title,
        "summary": "对比 B-Tree 与倒排索引适用场景",
        "columns": ["维度", "B-Tree", "倒排索引"],
        "rows": [["查询类型", "范围/等值", "全文关键词"], ["更新开销", "较低", "中高"]],
    }


def test_stringified_json_spec_succeeds_and_keeps_strict_validation():
    spec = _valid_diagram_spec("字符串 Spec 图")
    block, err = execute_visual_render_call(
        "render_visual",
        {"kind": "diagram", "spec": json.dumps(spec, ensure_ascii=False)},
        sources=[],
        position=0,
    )
    assert err is None
    assert block is not None
    assert block["type"] == "diagram"
    assert block["title"] == "字符串 Spec 图"
    assert block["basis"] == "teaching"

    # Zero relaxation: stringified spec with project basis and unverified sources must still fail strictly.
    project_spec = {**spec, "basis": "project", "sources": [0]}
    bad_block, bad_err = execute_visual_render_call(
        "render_visual",
        json.dumps({"kind": "diagram", "spec": json.dumps(project_spec, ensure_ascii=False)}, ensure_ascii=False),
        sources=[{"kind": "scope_gap"}],
        position=0,
    )
    assert bad_block is None
    assert isinstance(bad_err, dict)
    assert bad_err["error_code"] == "VISUAL_VALIDATION_FAILED"
    assert bad_err["validation_fields"] == ["sources"]

    # Zero relaxation: stringified spec with invalid schema field must still fail strictly.
    invalid_spec = {**spec, "nodes": ["only_one"]}
    bad_block2, bad_err2 = execute_visual_render_call(
        "render_visual",
        {"kind": "diagram", "spec": json.dumps(invalid_spec, ensure_ascii=False)},
        sources=[],
        position=0,
    )
    assert bad_block2 is None
    assert isinstance(bad_err2, dict)
    assert bad_err2["error_code"] == "INVALID_VISUAL_SPEC"
    assert bad_err2["validation_fields"]


def test_flattened_kind_payload_normalizes_before_strict_validation():
    analogy_flat = {"kind": "analogy_card", **_valid_analogy_spec("扁平类比卡")}
    block, err = execute_visual_render_call(
        "render_visual",
        json.dumps(analogy_flat, ensure_ascii=False),
        sources=[],
        position=0,
    )
    assert err is None
    assert block is not None
    assert block["type"] == "analogy_card"
    assert block["title"] == "扁平类比卡"

    table_flat = {"kind": "table", **_valid_table_spec("扁平对比表")}
    t_block, t_err = execute_visual_render_call("render_visual", table_flat, sources=[], position=1)
    assert t_err is None
    assert t_block is not None
    assert t_block["type"] == "table"

    # Invalid extra key in flattened payload must still fail strict Pydantic validation (extra='forbid').
    bad_flat = {**analogy_flat, "rogue_untrusted_key": "should-not-pass"}
    bad_block, bad_err = execute_visual_render_call("render_visual", bad_flat, sources=[], position=0)
    assert bad_block is None
    assert isinstance(bad_err, dict)
    assert bad_err["error_code"] == "INVALID_VISUAL_SPEC"
    assert "<extra_field>" in bad_err["validation_fields"]
    assert "rogue_untrusted_key" not in json.dumps(bad_err, ensure_ascii=False)

    # Flattened diagram without nested diagram kind still fails strictly (zero relaxation).
    flat_diag = {
        "kind": "diagram",
        "title": "缺失内部类型",
        "summary": "扁平传参但未提供嵌套 diagram kind",
        "nodes": ["A", "B"],
        "edges": [[0, 1, "go"]],
    }
    d_block, d_err = execute_visual_render_call("render_visual", flat_diag, sources=[], position=0)
    assert d_block is None
    assert isinstance(d_err, dict)
    assert d_err["error_code"] == "INVALID_VISUAL_SPEC"
    assert "kind" in d_err["validation_fields"]
    assert isinstance(d_err.get("expected_schema"), dict)
    assert "nodes" in d_err["expected_schema"].get("properties", {})


def test_malformed_empty_spec_and_unknown_kind_return_structured_teaching_error():
    # Missing spec entirely on a known kind -> structured teaching_error with diagram expected_schema.
    block, err = execute_visual_render_call("render_visual", {"kind": "diagram"}, sources=[], position=0)
    assert block is None
    assert isinstance(err, dict), f"Expected structured teaching_error dict, got {err!r}"
    assert err["error_code"] == "INVALID_VISUAL_SPEC"
    assert err["validation_fields"] == ["spec"]
    assert isinstance(err.get("expected_schema"), dict)
    assert "nodes" in err["expected_schema"].get("properties", {})
    assert err.get("suggestions")

    # Non-JSON / non-object spec values -> structured teaching_error with resolved kind expected_schema.
    for bad_spec in ("not-json", "[1, 2, 3]", None, 42):
        blk, e = execute_visual_render_call(
            "render_visual",
            {"kind": "diagram", "spec": bad_spec},
            sources=[],
            position=0,
        )
        assert blk is None
        assert isinstance(e, dict)
        assert e["error_code"] == "INVALID_VISUAL_SPEC"
        assert e["validation_fields"] == ["spec"]
        assert "nodes" in e["expected_schema"].get("properties", {})

    # Empty object spec -> Pydantic ValidationError with exact missing validation_fields.
    blk_empty, err_empty = execute_visual_render_call(
        "render_visual",
        {"kind": "diagram", "spec": {}},
        sources=[],
        position=0,
    )
    assert blk_empty is None
    assert isinstance(err_empty, dict)
    assert err_empty["error_code"] == "INVALID_VISUAL_SPEC"
    assert set(err_empty["validation_fields"]) >= {"kind", "summary", "title"}
    assert "nodes" in err_empty["expected_schema"].get("properties", {})

    # Malformed top-level JSON -> structured teaching_error (never bare string).
    blk_bad_json, err_bad_json = execute_visual_render_call(
        "render_visual",
        '{"kind": "diagram", broken',
        sources=[],
        position=0,
    )
    assert blk_bad_json is None
    assert isinstance(err_bad_json, dict)
    assert err_bad_json["error_code"] == "INVALID_VISUAL_ARGUMENTS"
    assert err_bad_json["validation_fields"] == ["<root>"]
    assert isinstance(err_bad_json.get("expected_schema"), dict)

    # Unknown kind -> structured UNKNOWN_VISUAL_KIND with validation_fields=["kind"].
    blk_unk, err_unk = validate_render_visual_call("no_such_kind", {})
    assert blk_unk is None
    assert isinstance(err_unk, dict)
    assert err_unk["error_code"] == "UNKNOWN_VISUAL_KIND"
    assert err_unk["validation_fields"] == ["kind"]


@pytest.mark.asyncio
async def test_react_forwards_expected_schema_suggestions_and_records_step_telemetry():
    observed_tool_payloads: list[dict] = []
    valid_call_args = json.dumps({"kind": "diagram", "spec": _valid_diagram_spec("自愈成功状态图")}, ensure_ascii=False)

    async def llm_caller(msgs, passed_tools, tool_choice, round_no):
        for m in msgs:
            if m.get("role") == "tool" and m.get("tool_call_id") == "tc_vis_bad_1":
                observed_tool_payloads.append(json.loads(m["content"]))
        if round_no == 1:
            return LLMCallResult(
                ok=True,
                content="",
                finish_reason="tool_calls",
                tool_calls=(ToolCallItem(id="tc_vis_fix_2", name="render_visual", arguments=valid_call_args),),
            )
        return LLMCallResult(ok=True, content="已基于 schema 自愈生成状态图。", finish_reason="stop")

    bad_args = json.dumps(
        {
            "kind": "diagram",
            "spec": {
                "title": "坏图",
                "summary": "缺少 edges 且 node_details 类型错误",
                "kind": "state",
                "node_details": ["bad-item"],
                "untrusted-key-no-echo": "secret-val",
            },
        },
        ensure_ascii=False,
    )
    outcome = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(ToolCallItem(id="tc_vis_bad_1", name="render_visual", arguments=bad_args),),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "画个状态图"}],
        tools=_render_visual_tool_def(),
        llm_caller=llm_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=4, max_total_tokens=64_000, max_visual_schema_retries=2),
    )

    assert len(observed_tool_payloads) >= 1
    rej = observed_tool_payloads[0]
    assert rej["status"] == "rejected"
    assert rej["error_code"] == "invalid_visual_schema"
    assert isinstance(rej.get("expected_schema"), dict)
    assert "nodes" in rej["expected_schema"].get("properties", {})
    assert isinstance(rej.get("suggestions"), list) and len(rej["suggestions"]) >= 1
    assert isinstance(rej.get("validation_fields"), list) and len(rej["validation_fields"]) >= 1
    assert "<extra_field>" in rej["validation_fields"]
    assert "untrusted-key-no-echo" not in json.dumps(rej, ensure_ascii=False)

    # Telemetry fields populated on ReActStepRecord for RSI monitoring.
    assert len(outcome.steps) == 2
    err_step, ok_step = outcome.steps
    assert err_step.status == "error"
    assert err_step.error_code == "invalid_visual_schema"
    assert err_step.tool_target == "render_visual:diagram"
    assert "<extra_field>" in err_step.validation_fields
    assert err_step.result_preview
    assert "diagram" in err_step.result_preview
    assert ok_step.status == "rendered"
    assert ok_step.error_code is None
    assert ok_step.tool_target == "render_visual:diagram"
    assert len(outcome.visual_blocks) == 1
    assert outcome.stop_reason == "completed"


@pytest.mark.asyncio
async def test_react_visual_retry_cap_and_duplicate_suppression_remain_intact():
    # 1. Retry cap (max_visual_schema_retries=1) -> invalid_visual_schema then visual_schema_retry_exhausted.
    choices: list[str | None] = []

    async def bad_caller(msgs, passed_tools, tool_choice, round_no):
        choices.append(tool_choice)
        if tool_choice == "none":
            return LLMCallResult(ok=True, content="达到重试上限，改用纯文本讲解。", finish_reason="stop")
        return LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(
                    id=f"tc_bad_{round_no}",
                    name="render_visual",
                    arguments=json.dumps({"kind": "diagram", "spec": {"title": f"bad-{round_no}"}}),
                ),
            ),
        )

    outcome_cap = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(
                    id="tc_bad_0",
                    name="render_visual",
                    arguments=json.dumps({"kind": "diagram", "spec": {"title": "bad-0"}}),
                ),
            ),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "画图"}],
        tools=_render_visual_tool_def(),
        llm_caller=bad_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=5, max_total_tokens=64_000, max_visual_schema_retries=1),
    )
    assert [s.error_code for s in outcome_cap.steps] == ["invalid_visual_schema", "visual_schema_retry_exhausted"]
    assert outcome_cap.stop_reason == "visual_schema_retry_exhausted"
    assert choices == ["auto", "none"]
    assert all(s.validation_fields for s in outcome_cap.steps)
    assert all(s.tool_target == "render_visual:diagram" for s in outcome_cap.steps)
    assert "纯文本" in outcome_cap.final_text

    # 2. Duplicate suppression works across flattened and stringified-spec representations of the same card.
    spec = _valid_analogy_spec("重复检测卡片")
    dup_flat = json.dumps({"kind": "analogy_card", **spec}, ensure_ascii=False)
    dup_str_spec = json.dumps(
        {"kind": "analogy_card", "spec": json.dumps(spec, ensure_ascii=False)},
        ensure_ascii=False,
    )

    async def dup_caller(msgs, passed_tools, tool_choice, round_no):
        return LLMCallResult(ok=True, content="卡片已渲染完毕。", finish_reason="stop")

    outcome_dup = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True,
            content="",
            finish_reason="tool_calls",
            tool_calls=(
                ToolCallItem(id="tc_dup_1", name="render_visual", arguments=dup_flat),
                ToolCallItem(id="tc_dup_2", name="render_visual", arguments=dup_str_spec),
            ),
        ),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "类比卡片"}],
        tools=_render_visual_tool_def(),
        llm_caller=dup_caller,
        session_factory=lambda: _DummyAsyncSessionCtx(),
        ctx=AgentToolContext(workspace_id=1, session_id=1, message_id=1),
        budget=BoundedReActBudget(max_rounds=3, max_total_tokens=64_000),
    )
    assert len(outcome_dup.visual_blocks) == 1
    assert [s.status for s in outcome_dup.steps] == ["rendered", "rendered"]
    tool_obs = [json.loads(m["content"]) for m in outcome_dup.messages_history if m.get("role") == "tool"]
    assert tool_obs[0]["status"] == "rendered"
    assert tool_obs[1]["status"] == "duplicate_skipped"


def test_visual_rejection_redacts_secrets_and_respects_secret_error_codes():
    from app.ai.harness.tools.generic.visual_tool import build_visual_rejection

    secret_val = "sk-proj-1234567890abcdef1234567890abcdef"
    err_code, warn, rej, _vf, arg_prev, res_prev = build_visual_rejection(
        "render_visual",
        {"kind": "diagram", "spec": {"title": secret_val}},
        {
            "error_code": "RAW_SECRET_REJECTED",
            "message": f"blocked secret {secret_val}",
            "suggestions": [f"remove {secret_val} from payload"],
        },
        exhausted=False,
    )
    assert err_code == "invalid_visual_schema"
    assert warn == "secret_rejected:render_visual"
    assert rej["reason"] == "secret_rejected:render_visual"
    assert "suggestions" not in rej
    assert secret_val not in warn
    assert secret_val not in json.dumps(rej, ensure_ascii=False)
    assert arg_prev == ""
    assert res_prev == ""

    # Even on normal error codes, any secret/PII in fallback warning, reason, or arguments must be redacted.
    _ec2, warn2, rej2, _vf2, arg_prev2, res_prev2 = build_visual_rejection(
        "render_diagram",
        json.dumps({"title": f"Bearer {secret_val}"}),
        f"validation_failed with email test.user@example.com and token={secret_val}",
        exhausted=False,
    )
    rej2_json = json.dumps(rej2, ensure_ascii=False)
    assert secret_val not in warn2
    assert secret_val not in rej2_json
    assert "test.user@example.com" not in warn2
    assert "test.user@example.com" not in rej2_json
    assert secret_val not in arg_prev2
    assert secret_val not in res_prev2
    assert "test.user@example.com" not in res_prev2

    # Structured suggestions on non-secret errors are also scrubbed for secrets/PII.
    _ec2b, warn2b, rej2b, _vf2b, _a2b, _r2b = build_visual_rejection(
        "render_visual",
        {"kind": "diagram", "spec": {}},
        {
            "error_code": "INVALID_VISUAL_SPEC",
            "message": f"bad diagram for test.user@example.com token={secret_val}",
            "suggestions": [f"do not send test.user@example.com or {secret_val}"],
        },
        exhausted=False,
    )
    rej2b_json = json.dumps(rej2b, ensure_ascii=False)
    assert secret_val not in warn2b and "test.user@example.com" not in warn2b
    assert secret_val not in rej2b_json and "test.user@example.com" not in rej2b_json
    assert isinstance(rej2b.get("suggestions"), list) and len(rej2b["suggestions"]) == 1

    # Oversized expected_schema is compactly bounded instead of bloating ReAct prompt context.
    huge_schema = {
        "type": "object",
        "required": ["title", "nodes"],
        "properties": {
            f"field_{i}": {"type": "string", "description": "x" * 300}
            for i in range(30)
        },
    }
    _ec3, _w3, rej3, _vf3, _a3, _r3 = build_visual_rejection(
        "render_visual",
        {"kind": "diagram", "spec": {}},
        {"error_code": "INVALID_VISUAL_SPEC", "message": "bad", "expected_schema": huge_schema},
        exhausted=False,
    )
    assert rej3["expected_schema"]["truncated"] is True
    assert rej3["expected_schema"]["required"] == ["title", "nodes"]
    assert len(json.dumps(rej3["expected_schema"], ensure_ascii=False)) < 3600
