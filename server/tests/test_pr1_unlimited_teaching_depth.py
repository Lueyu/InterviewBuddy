"""PR 1 regression tests: lift length suppression, teaching-first prompts, model output_limit, and agent.md 1200-char cap."""
from __future__ import annotations

import pytest

from app.ai.harness.context.tool_gating import apply_turn_runtime_directives
from app.ai.memory.long_term.dream_induction import (
    AGENT_MD_EXTERNAL_HEADER,
    AGENT_MD_INTERNAL_HEADER,
    AGENT_MD_MAX_CHARS,
    AGENT_MD_MAX_ENTRY_CHARS,
    parse_and_render_agent_md,
)
from app.config import Settings
from app.domains.config_control.llm_runtime import MAX_RUNTIME_OUTPUT_TOKENS, OUTPUT_BUDGET_PRESETS
from app.domains.study.routing_policy import TutoringIntent, tutoring_profiles
from app.platform.i18n.core import message as localized_message


def test_thinking_disabled_decoupled_from_length_compression_in_zh_and_en() -> None:
    zh = apply_turn_runtime_directives(
        {"topic": "kv-cache"},
        effective_thinking="disabled",
        language="zh-CN",
        active_model="qwen3.5-plus",
    )
    zh_dir = zh["turn_directives"]["fast_reply_mode"]
    assert "不限制回答篇幅" in zh_dir
    assert "禁止为了求快而跳步" in zh_dir
    assert "保持简明扼要" not in zh_dir
    assert "不要铺陈四段式长文" not in zh_dir

    en = apply_turn_runtime_directives(
        {"topic": "kv-cache"},
        effective_thinking="disabled",
        language="en",
        active_model="qwen3.5-plus",
    )
    en_dir = en["turn_directives"]["fast_reply_mode"]
    assert "do NOT compress reply length" in en_dir
    assert "skip reasoning steps" in en_dir
    assert "concise supporting facts" not in en_dir


def test_tutoring_profiles_and_tool_fit_honor_model_output_limit_and_32k_defaults() -> None:
    from app.ai.harness.context.tool_fit import fit_candidate_with_tools

    settings = Settings()
    assert settings.study_output_budget == 48000
    assert settings.study_flash_output_tokens == 32000
    assert settings.study_strong_output_tokens == 32000
    assert MAX_RUNTIME_OUTPUT_TOKENS == 32000
    assert OUTPUT_BUDGET_PRESETS["standard"] == 24576
    assert OUTPUT_BUDGET_PRESETS["detailed"] == 32000

    intent = TutoringIntent("coach", "flash", (("direct_teaching", "direct"),), frozenset(), "not_required", 0)
    base_with_high_cap = {
        "provider": "compatible",
        "base_url": "https://api.example.invalid/v1",
        "api_key": "sk-test",
        "model": "qwen3.5-plus",
        "output_limit": 65536,
        "override_applied": True,
    }
    profiles_high, _ = tutoring_profiles(base_with_high_cap, settings, "auto", intent)
    assert profiles_high and profiles_high[0].output_tokens == 32000
    _, allow_high, _ = fit_candidate_with_tools(
        profiles_high[0], "SYS", 32000,
        turn={"action": "explain"}, request_data={"topic": "t"}, question="解释 KV Cache",
        coach={}, artifact=None, proactive_diagram=False, text_only_request=False,
        language="zh-CN", use_tools=False, fit_meta={},
    )
    assert allow_high == 32000

    base_with_small_cap = {**base_with_high_cap, "output_limit": 8192}
    profiles_small, _ = tutoring_profiles(base_with_small_cap, settings, "auto", intent)
    _, allow_small, _ = fit_candidate_with_tools(
        profiles_small[0], "SYS", 32000,
        turn={"action": "explain"}, request_data={"topic": "t"}, question="解释 KV Cache",
        coach={}, artifact=None, proactive_diagram=False, text_only_request=False,
        language="zh-CN", use_tools=False, fit_meta={},
    )
    assert allow_small == 8192

    base_no_cap = {k: v for k, v in base_with_high_cap.items() if k != "output_limit"}
    profiles_default, _ = tutoring_profiles(base_no_cap, settings, "auto", intent)
    assert profiles_default and profiles_default[0].output_tokens == settings.study_flash_output_tokens

    # Bool `output_limit=True` must be ignored (not treated as 1 token), and helper caps at 32000
    from app.ai.harness.context.tool_fit import effective_candidate_output_limit
    from types import SimpleNamespace

    assert effective_candidate_output_limit(SimpleNamespace(output_tokens=48000, config={"output_limit": True})) == 32000
    assert effective_candidate_output_limit(SimpleNamespace(output_tokens=32000, config={"output_limit": 8192})) == 8192
    assert effective_candidate_output_limit(SimpleNamespace(output_tokens=32000, config={"output_limit": 65536})) == 32000


def test_agent_md_sections_validator_and_renderer_align_with_1200_cap() -> None:
    from app.domains.learning.agent_md_sections import (
        MAX_AGENT_MD_COMBINED_CHARS,
        MAX_AGENT_MD_ITEM_CHARS,
        _render_dual_track_markdown,
        validate_raw_agent_md_content,
    )

    assert MAX_AGENT_MD_COMBINED_CHARS == 1200
    assert MAX_AGENT_MD_ITEM_CHARS >= 220
    rubric = "目标岗位 AI Agent 应用开发工程师 (P6) 标尺：严守架构权衡、真实量化指标与源码边界追问，不降标准。"
    rendered = _render_dual_track_markdown(
        [f"规则{i}：" + ("零跳步数值推演与反例拆解" * 10) for i in range(8)],
        [rubric],
    )
    assert len(rendered) <= 1200
    assert rubric in rendered
    validated = validate_raw_agent_md_content(rendered)
    assert validated["max_chars"] == 1200


@pytest.mark.asyncio
async def test_react_executor_followup_round_respects_model_output_limit(monkeypatch) -> None:
    from types import SimpleNamespace
    from app.ai.harness.loop import react_executor as rx
    from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem

    seen_allowances: list[int] = []

    async def _fake_stream_attempt(_adapter, _cfg, _model, _msgs, allowance, _call, *_a, **_kw):
        seen_allowances.append(int(allowance))
        return LLMCallResult(ok=True, content="综合讲解完成。", finish_reason="stop"), []

    async def _fake_react_loop(*, base_messages, tools, llm_caller, **_kw):
        await llm_caller(base_messages, tools, None, 1)
        return SimpleNamespace(
            stop_reason="completed", rounds_used=1, tool_calls_executed=1,
            non_visual_tool_calls_executed=1, total_tokens_used=100,
            visual_blocks=[], proposal_blocks=[], visual_warnings=[],
            final_text="综合讲解完成。", steps=[], active_plan=None,
        )

    monkeypatch.setattr(rx, "run_stream_attempt", _fake_stream_attempt)
    monkeypatch.setattr(rx, "run_bounded_react_loop", _fake_react_loop)
    selected = SimpleNamespace(
        tier="flash",
        context=64000,
        output_tokens=32000,
        config={"provider": "compatible", "model": "small-cap-model", "output_limit": 8192},
    )
    first_result = LLMCallResult(
        ok=True,
        content="",
        finish_reason="tool_calls",
        tool_calls=(ToolCallItem(id="tc1", name="get_settings", arguments="{}"),),
    )
    trace: dict = {"calls": [], "latency": {}}
    turn = {"row": SimpleNamespace(id=1, workspace_id=1), "action": "explain", "question": "q", "sources": [], "artifact": None}
    ports = SimpleNamespace(
        is_turn_lease_active=lambda **_kw: _async_val(True),
        publish_live_snapshot=lambda *_a, **_kw: None,
        has_active_stream=lambda _m: False,
        build_tool_session_factory=lambda: None,
    )
    settings = SimpleNamespace(study_first_content_timeout_seconds=30.0, subagent_max_concurrent=2)
    await rx.execute_react_turn(
        adapter=None, cfg=selected.config, model="small-cap-model",
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        selected=selected, call_tools=[], sources=[], text_only_request=False,
        allowance=8192, result=first_result,
        deadline=9e12, settings=settings, turn=turn,
        message_id=1, attempt=1, index=0, missing=[],
        budget_ref=[32000], trace=trace, save=lambda *_a, **_kw: _async_val(None),
        ports=ports, per_call_output_cap=32000,
    )
    assert seen_allowances == [8192]


async def _async_val(v):
    return v


def test_teaching_simplify_and_base_prioritize_step_by_step_mastery() -> None:
    zh_simplify = localized_message("teaching.simplify", "zh-CN")
    assert "不设篇幅上限" in zh_simplify
    assert "严禁跳步" in zh_simplify
    assert "反例" in zh_simplify
    assert "短例子" not in zh_simplify

    en_simplify = localized_message("teaching.simplify", "en")
    assert "no artificial length cap" in en_simplify
    assert "never skip intermediate reasoning steps" in en_simplify
    assert "counterexample" in en_simplify
    assert "one short example" not in en_simplify

    zh_base = localized_message("teaching.base", "zh-CN")
    assert "把学习者彻底教会而非限制字数" in zh_base
    assert "严禁跳步" in zh_base


def test_agent_md_cap_1200_preserves_long_rules_and_external_rubric() -> None:
    assert AGENT_MD_MAX_CHARS == 1200
    assert AGENT_MD_MAX_ENTRY_CHARS >= 200

    long_sprint_rule = (
        "2027-02-06 冲刺唯一主线：只认 00 号路线图的 L01–L18 现成交互精讲 + 绑定题库 + "
        "C01–C04 压轴 + M01–M04 模面（25 纯工作日×5h 保底）。"
    )
    assert len(long_sprint_rule) > 90
    raw = (
        f"{AGENT_MD_INTERNAL_HEADER}\n"
        f"- {long_sprint_rule}\n\n"
        f"{AGENT_MD_EXTERNAL_HEADER}\n"
        "- 目标岗位 AI Agent 应用开发工程师 (P6) 标尺：严守架构权衡与源码追问，不降标准。\n"
    )
    rendered = parse_and_render_agent_md(raw, "遇到推导必须用具体数值演算和反例把因果讲透。")
    assert long_sprint_rule in rendered
    assert "保底）。" in rendered
    assert AGENT_MD_EXTERNAL_HEADER in rendered
    assert "不降标准。" in rendered
    assert len(rendered) <= AGENT_MD_MAX_CHARS

    # Stress test: many long internal entries still keep the external rubric intact
    many_entries = "\n".join(f"- 规则{i}：" + ("深度推导不跳步并配具体数值反例" * 8) for i in range(10))
    stress_raw = (
        f"{AGENT_MD_INTERNAL_HEADER}\n{many_entries}\n\n"
        f"{AGENT_MD_EXTERNAL_HEADER}\n- 考场标尺完整保留不可截断。\n"
    )
    stress_rendered = parse_and_render_agent_md(stress_raw, "新增一条讲解规则，验证不会截断外部考场标尺。")
    assert len(stress_rendered) <= AGENT_MD_MAX_CHARS
    assert "- 考场标尺完整保留不可截断。" in stress_rendered
