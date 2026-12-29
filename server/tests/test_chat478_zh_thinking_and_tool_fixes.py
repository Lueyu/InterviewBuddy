"""Regressions for /chat/478: Chinese thinking directives and production tool reliability fixes."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select

from app.ai.harness.loop.budget_guard import BoundedReActBudget
from app.ai.harness.loop.react import run_bounded_react_loop
from app.ai.harness.loop.react_helpers import ReActStepRecord
from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.harness.routing.telemetry_sink import record_routing_decision
from app.ai.harness.tools import (
    AgentToolContext,
    AgentToolSpec,
    StrictToolArgs,
    agent_tools_prompt,
    validate_tool_arguments,
)
from app.ai.harness.tools.generic import (
    GET_SETTINGS_SPEC,
    PROPOSE_SETTINGS_PATCH_SPEC,
    QUERY_RESOURCES_SPEC,
    RUN_WORKFLOW_SPEC,
    GetResourceArgs,
    ProposeSettingsPatchArgs,
    QueryResourcesArgs,
    RunWorkflowArgs,
    get_resource_tool,
    propose_settings_patch_tool,
    query_resources_tool,
    run_workflow_tool,
)
from app.ai.llm.adapter import LLMCallResult, ToolCallItem
from app.domains.devices.ws_protocol import default_rpc_timeout_ms
from app.domains.learning.plugin_helpers import get_study_plan_cadence
from app.domains.study.chat.nl_context_resolver import FastSkillRouteDecision
from app.domains.study.curriculum.author_edge import list_available_runners
from app.domains.study.curriculum.author_workflow import AuthorCreateArgs, AuthorUpdateArgs
from app.models import DecisionRecord, StudyNote, StudyNoteVersion
from app.platform.i18n.core import message as i18n_message
from app.platform.i18n.generation import generation_message


def test_zh_thinking_language_directives_enforced():
    lang_rule = i18n_message("language", "zh-CN")
    out_rule = generation_message("study_chat.output_language", "zh-CN")
    turn_rule = generation_message("study_chat.current_turn", "zh-CN")
    react_rule = agent_tools_prompt("zh-CN", include_project_tools=True)
    react_no_proj = agent_tools_prompt("zh-CN", include_project_tools=False)

    for text in (lang_rule, out_rule, turn_rule, react_rule, react_no_proj):
        assert "思考" in text
        assert "简体中文" in text


def test_validate_tool_arguments_unwraps_stringified_containers_without_relaxing_scalars():
    parsed_wf, err_wf = validate_tool_arguments(
        RUN_WORKFLOW_SPEC,
        json.dumps({"workflow": "curriculum_author", "action": "create", "params": '{"topic": "TurnFuse"}'}),
    )
    assert err_wf is None and parsed_wf is not None
    assert parsed_wf.params == {"topic": "TurnFuse"}

    parsed_qr, err_qr = validate_tool_arguments(
        QUERY_RESOURCES_SPEC,
        json.dumps({"kind": "note", "filters": '{"kind": "curriculum"}'}),
    )
    assert err_qr is None and parsed_qr is not None
    assert parsed_qr.filters == {"kind": "curriculum"}

    parsed_gs, err_gs = validate_tool_arguments(
        GET_SETTINGS_SPEC,
        json.dumps({"paths": '["benchmark.study_plan_cadence"]'}),
    )
    assert err_gs is None and parsed_gs is not None
    assert parsed_gs.paths == ["benchmark.study_plan_cadence"]

    # Strict scalar rejection must remain intact (no bool -> int coercion, no NaN).
    _, bad_limit = validate_tool_arguments(QUERY_RESOURCES_SPEC, '{"kind": "note", "limit": true}')
    assert bad_limit is not None and bad_limit["error_code"] == "invalid_tool_arguments"
    _, bad_nan = validate_tool_arguments(
        RUN_WORKFLOW_SPEC,
        json.dumps({"workflow": "curriculum_author", "action": "create", "params": '{"n": NaN}'}),
    )
    assert bad_nan is not None and bad_nan["error_code"] == "invalid_tool_arguments"


@pytest.mark.asyncio
async def test_propose_settings_patch_accepts_json_stringified_cadence_object(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=True, channel="web")

    # Exact failure pattern from production /chat/478: gateway stringified dict value.
    res = await propose_settings_patch_tool(
        db_session,
        ctx,
        ProposeSettingsPatchArgs(
            path="benchmark.study_plan_cadence",
            value='{"daily_minutes": 360, "deadline": "2027-02-06", "weekend_minutes": null, "schedule_profile": "standard"}',
            reason="用户更新备考目标日期与工作日学习时长",
        ),
    )
    assert res["ok"] is True, res
    assert res["status"] == "applied"
    assert res["after"]["daily_minutes"] == 360
    assert res["after"]["deadline"] == "2027-02-06"
    assert "360" in res["_ui_config_card"]["message"] and "2027-02-06" in res["_ui_config_card"]["message"]

    saved = await get_study_plan_cadence(db_session, ctx)
    assert saved["daily_minutes"] == 360
    assert saved["deadline"] == "2027-02-06"

    # Malformed ISO date must fail cleanly with ValueError.
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        await propose_settings_patch_tool(
            db_session,
            ctx,
            ProposeSettingsPatchArgs(
                path="benchmark.study_plan_cadence",
                value='{"daily_minutes": 360, "deadline": "2027-99-99"}',
            ),
        )

    # JSON-stringified raw secret must still be rejected.
    secret_res = await propose_settings_patch_tool(
        db_session,
        ctx,
        ProposeSettingsPatchArgs(
            path="benchmark.study_plan_cadence",
            value='{"daily_minutes": 360, "deadline": "sk-proj-secret1234567890abcdef"}',
        ),
    )
    assert secret_res["ok"] is False and secret_res["error_code"] == "RAW_SECRET_REJECTED"


@pytest.mark.asyncio
async def test_resource_tools_normalize_study_note_alias_and_fix_schema(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    # Schema must advertise canonical `note`, not nonexistent `study_note`.
    schema = QUERY_RESOURCES_SPEC.to_openai_schema()
    kind_desc = schema["function"]["parameters"]["properties"]["kind"]["description"]
    assert "study_note" not in kind_desc
    assert "note" in kind_desc

    note = StudyNote(workspace_id=test_workspace.id, title="05 · TurnFuse", kind="curriculum")
    db_session.add(note)
    await db_session.flush()
    ver = StudyNoteVersion(
        note_id=note.id,
        title="05 · TurnFuse",
        body="TurnFuse body",
        plain_text="TurnFuse body",
        author="user",
        sources=[],
        session_ids=[],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id
    await db_session.flush()

    ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=True, channel="web")
    q_res = await query_resources_tool(db_session, ctx, QueryResourcesArgs(kind="study_note", limit=10))
    assert q_res["ok"] is True and q_res["kind"] == "note"
    assert any(it["id"] == note.id for it in q_res["items"])

    g_res = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="study_note", id=note.id))
    assert g_res["ok"] is True and g_res["kind"] == "note"

    bad_res = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="totally_bogus_kind", id=1))
    assert bad_res["ok"] is False and bad_res["error_code"] == "UNKNOWN_RESOURCE_KIND"


@pytest.mark.asyncio
async def test_curriculum_author_aliases_field_errors_and_runner_hint(db_session, test_workspace):
    ensure_plugins_bootstrapped()
    parsed = AuthorCreateArgs.model_validate({
        "title": "05B · TurnFuse 精讲",
        "outline": "覆盖墙钟与流静默熔断",
        "repo": "agent-interview",
        "content_format": "html_explorable",
    })
    assert parsed.topic == "05B · TurnFuse 精讲"
    assert parsed.user_instructions == "覆盖墙钟与流静默熔断"
    assert parsed.source_repo == "agent-interview"

    upd = AuthorUpdateArgs.model_validate({"note_id": 7, "title": "更新标题", "instructions": "补充例题"})
    assert upd.topic == "更新标题" and upd.user_instructions == "补充例题"

    runners = list_available_runners(test_workspace.id)
    assert "create_params_hint" in runners
    assert "topic" in runners["create_params_hint"]["required"]

    # Missing required field must name `topic` explicitly in message, not bare `Field required`.
    ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=True, channel="web")
    err_res = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(workflow="curriculum_author", action="create", params={}),
    )
    assert err_res["ok"] is False and err_res["error_code"] == "INVALID_WORKFLOW_PARAMS"
    assert "topic" in err_res["message"]


@pytest.mark.asyncio
async def test_failed_tool_call_dedup_honesty_and_transient_retry():
    from app.ai.harness.tools.generic import CODE_SEARCH_TEXT_SPEC

    class _DummyCtxMgr:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_a):
            return False

    # 1) Deterministic failure repeated identically -> MUST NOT masquerade as ok/duplicate_skipped.
    det_calls = 0

    async def _exec_det(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, **_kw):
        nonlocal det_calls
        det_calls += 1
        wire = {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": '{"ok": false, "error_code": "INVALID_SETTING_VALUE"}'}
        step = ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="PROPOSAL_WRITE", status="error", error_code="INVALID_SETTING_VALUE", elapsed_ms=1.0)
        return wire, step, None

    async def _llm_det(_msgs, _tools, tool_choice, round_no):
        if tool_choice == "none":
            return LLMCallResult(ok=True, content="honest failure", finish_reason="stop", usage={"total_tokens": 50})
        return LLMCallResult(
            ok=True,
            content="",
            tool_calls=[ToolCallItem(id=f"c_{round_no}", name="propose_settings_patch", arguments='{"path":"benchmark.study_plan_cadence","value":"bad"}')],
            usage={"total_tokens": 50},
        )

    out_det = await run_bounded_react_loop(
        initial_result=LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="c_0", name="propose_settings_patch", arguments='{"path":"benchmark.study_plan_cadence","value":"bad"}')], usage={"total_tokens": 50}),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "u"}],
        tools=[PROPOSE_SETTINGS_PATCH_SPEC.to_openai_schema()],
        llm_caller=_llm_det,
        session_factory=lambda: _DummyCtxMgr(),
        ctx=AgentToolContext(workspace_id=1),
        budget=BoundedReActBudget(max_rounds=4, max_tool_calls=6, max_total_tokens=16_000),
        tool_executor=_exec_det,
    )
    assert det_calls == 1
    assert len(out_det.steps) == 2
    assert out_det.steps[1].status == "error"
    assert out_det.steps[1].error_code == "duplicate_failed_call"

    # 2) Transient EDGE_RPC_TIMEOUT allows 1 clean retry and succeeds on retry.
    tr_calls = 0

    async def _exec_tr(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, **_kw):
        nonlocal tr_calls
        tr_calls += 1
        if tr_calls == 1:
            wire = {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": '{"ok": false, "error_code": "EDGE_RPC_TIMEOUT"}'}
            step = ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="error", error_code="EDGE_RPC_TIMEOUT", elapsed_ms=15000.0)
            return wire, step, None
        wire = {"role": "tool", "tool_call_id": tc_id, "name": tc_name, "content": '{"ok": true, "matches": [{"path": "a.py", "line": 1}]}'}
        step = ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=120.0)
        return wire, step, None

    async def _llm_tr(_msgs, _tools, tool_choice, round_no):
        if round_no == 1:
            return LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="t_1", name="code_search_text", arguments='{"query":"outcome_unknown"}')], usage={"total_tokens": 50})
        return LLMCallResult(ok=True, content="recovered after retry", finish_reason="stop", usage={"total_tokens": 50})

    out_tr = await run_bounded_react_loop(
        initial_result=LLMCallResult(ok=True, content="", tool_calls=[ToolCallItem(id="t_0", name="code_search_text", arguments='{"query":"outcome_unknown"}')], usage={"total_tokens": 50}),
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "u"}],
        tools=[CODE_SEARCH_TEXT_SPEC.to_openai_schema()],
        llm_caller=_llm_tr,
        session_factory=lambda: _DummyCtxMgr(),
        ctx=AgentToolContext(workspace_id=1),
        budget=BoundedReActBudget(max_rounds=4, max_tool_calls=6, max_total_tokens=16_000),
        tool_executor=_exec_tr,
    )
    assert tr_calls == 2
    assert [s.status for s in out_tr.steps] == ["error", "ok"]
    assert "recovered" in out_tr.final_text


@pytest.mark.asyncio
async def test_fast_skill_route_decision_persists_without_attribute_error(db_session, test_workspace):
    decision = FastSkillRouteDecision(role="coach", action="explain", panel_intent="plan", matched_rule_id="skill:plan")
    rec_id = await record_routing_decision(
        db_session,
        workspace_id=test_workspace.id,
        message_id=99478,
        attempt=1,
        question="/plan 更新目标日期",
        decision=decision,  # type: ignore[arg-type]
    )
    assert rec_id is not None
    row = await db_session.scalar(select(DecisionRecord).where(DecisionRecord.id == rec_id))
    assert row is not None
    assert row.chosen == "coach:explain:plan"
    assert default_rpc_timeout_ms("search_text") == 30_000
