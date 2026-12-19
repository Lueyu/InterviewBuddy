"""W2 Track A regressions: IB-08, IB-14, IB-25, IB-26, IB-27, IB-28."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from app.ai.harness.contracts.specs import PackContract, PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.loop import BoundedReActBudget, ReActStepRecord, run_bounded_react_loop
from app.ai.harness.mcp import ALL_MCP_SCOPES, create_harness_mcp_server
from app.ai.harness.mcp.gateway import McpUnauthorizedError, authorize_harness_mcp_call, effective_mcp_scopes
from app.ai.harness.mcp.server import _extract_stdio_context, create_mcp_evidence_server
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.harness.policy.mode_guard import (
    MODE_RELAX_BINDING_KEY,
    apply_guarded_session_write_mode,
)
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools import (
    AgentToolContext,
    ToolsetComposer,
    approve_tool_invocation,
    reject_tool_invocation,
)
from app.ai.harness.tools.generic import (
    ProposeSettingsPatchArgs,
    RunWorkflowArgs,
    propose_settings_patch_tool,
    run_workflow_tool,
)
from app.ai.harness.tools.generic.local_plugin_tool import CallLocalPluginArgs, call_local_plugin_tool
from app.ai.llm.adapter import LLMCallResult, ToolCallItem
from app.api.deps import get_workspace
from app.api.v1 import mcp_http
from app.api.v1.voice_mock import router as voice_mock_router
from app.db import get_session
from app.domains.study import voice_mock_workflow as vmw
from app.domains.study.chat.ports import assemble_study_blocks_and_prose
from app.domains.study.coach_contract import (
    MAX_AUTO_RETAKE_CARDS_PER_SESSION,
    load_twin_session_pins,
    record_persisted_auto_retake_card,
    validate_coach_retake_card,
    validate_coach_retake_visual_call,
)
from app.domains.study.plugin import run_guarded_voice_mock_action
from app.models import AuthAccount, Exam, Project, StudyMessage, StudySession, ToolInvocation, User, Workspace
from app.platform.runtime import profile as profile_mod
from fastapi import FastAPI, HTTPException
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# IB-08: Relaxing Read-Only Requires Trusted Bound Single-Use Confirmation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib08_tightening_immediate_blocks_same_turn_and_old_proposals(db_session) -> None:
    ensure_plugins_bootstrapped()
    ws = Workspace(slug=_uid("ib08-t-ws"), name="IB08 Tighten WS", pack_id="ai-engineering")
    db_session.add(ws)
    await db_session.flush()
    ws_id = ws.id
    user = User(email=f"{_uid('ib08-t')}@example.com", display_name="Tighten Actor")
    db_session.add(user)
    await db_session.flush()
    acct = AuthAccount(username=_uid("ib08-ta"), display_name="Tighten Actor", user_id=user.id, workspace_id=ws_id, is_owner=True)
    sess = StudySession(workspace_id=ws_id, title="IB08 Tighten", context={})
    db_session.add_all([acct, sess])
    await db_session.commit()
    acct_id = acct.id

    # 1. Seed an old pending T2 proposal while session is writable ("normal")
    ctx = AgentToolContext(
        workspace_id=ws_id,
        session_id=sess.id,
        message_id=None,
        account_id=acct_id,
        is_owner=True,
        channel="web",
        session_write_mode="normal",
    )
    old_prop = await propose_settings_patch_tool(
        db_session,
        ctx,
        ProposeSettingsPatchArgs(path="benchmark.target_role", value="Staff AI Architect"),
    )
    assert old_prop["status"] == "pending_approval"
    old_inv_id = old_prop["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()

    # 2. In ONE ReAct turn: tool #1 tightens session.write_mode='readonly';
    #    tool #2 attempts a T1 write in the SAME batch -> MUST be blocked with SESSION_READONLY!
    composer = ToolsetComposer()
    tools = composer.compose(RuntimeCapabilities(web_search_enabled=False))
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    initial = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(
            ToolCallItem(
                id="tc-tighten",
                name="propose_settings_patch",
                arguments=json.dumps({"path": "session.write_mode", "value": "readonly"}),
            ),
            ToolCallItem(
                id="tc-subsequent-write",
                name="propose_settings_patch",
                arguments=json.dumps({"path": "ui.theme", "value": "dark"}),
            ),
        ),
        finish_reason="tool_calls",
    )

    async def _llm_after(*_args, **_kwargs):
        return LLMCallResult(ok=True, content="已切为只读并拦截后续写入。", tool_calls=(), finish_reason="stop")

    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "别写库并切暗色"}],
        tools=tools,
        llm_caller=_llm_after,
        session_factory=factory,
        ctx=ctx,
        budget=BoundedReActBudget(),
    )
    assert len(outcome.steps) == 2
    assert outcome.steps[0].status == "applied"
    assert outcome.steps[1].status == "error"
    assert outcome.steps[1].error_code == "SESSION_READONLY"

    await db_session.refresh(sess)
    assert sess.context["write_mode"] == "readonly"
    assert sess.context["write_mode_version"] == 1

    # 3. Old pending proposal created BEFORE tightening MUST now be denied on approval!
    with pytest.raises(HTTPException) as exc:
        await approve_tool_invocation(
            db_session,
            ws_id,
            old_inv_id,
            channel="web",
            is_owner=True,
            account_id=acct_id,
        )
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "SESSION_READONLY"


@pytest.mark.asyncio
async def test_ib08_relaxing_readonly_requires_bound_single_use_confirmation(db_session) -> None:
    ensure_plugins_bootstrapped()
    ws = Workspace(slug=_uid("ib08-r-ws"), name="IB08 Relax WS", pack_id="ai-engineering")
    db_session.add(ws)
    await db_session.flush()
    ws_id = ws.id
    user_a = User(email=f"{_uid('ib08-a')}@example.com", display_name="Actor A")
    user_b = User(email=f"{_uid('ib08-b')}@example.com", display_name="Actor B")
    db_session.add_all([user_a, user_b])
    await db_session.flush()
    acct_a = AuthAccount(username=_uid("ib08-aa"), display_name="Actor A", user_id=user_a.id, workspace_id=ws_id, is_owner=False)
    acct_b = AuthAccount(username=_uid("ib08-ab"), display_name="Actor B", user_id=user_b.id, workspace_id=ws_id, is_owner=False)
    sess = StudySession(
        workspace_id=ws_id,
        title="IB08 Relax",
        context={"write_mode": "readonly", "write_mode_version": 1},
    )
    db_session.add_all([acct_a, acct_b, sess])
    await db_session.commit()
    acct_a_id, acct_b_id, sess_id = acct_a.id, acct_b.id, sess.id

    ctx_a = AgentToolContext(
        workspace_id=ws_id,
        session_id=sess_id,
        message_id=None,
        account_id=acct_a_id,
        is_owner=False,
        channel="web",
        session_write_mode="readonly",
    )

    # 1. Direct unconfirmed setter call MUST fail closed
    with pytest.raises(HTTPException) as direct_exc:
        await apply_guarded_session_write_mode(db_session, ctx_a, "normal")
    assert direct_exc.value.status_code == 403
    assert direct_exc.value.detail["code"] == "READONLY_RELAX_CONFIRMATION_REQUIRED"

    # 2. Tool call proposing relaxation creates PENDING_APPROVAL proposal (does NOT commit!)
    prop1 = await propose_settings_patch_tool(
        db_session,
        ctx_a,
        ProposeSettingsPatchArgs(path="session.write_mode", value="normal", reason="req-1"),
    )
    assert prop1["ok"] is True
    assert prop1["status"] == "pending_approval"
    assert prop1["prior_mode"] == "readonly"
    assert prop1["resource_version"] == 1
    assert prop1["expires_at"]
    inv1_id = prop1["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()

    await db_session.refresh(sess)
    assert sess.context["write_mode"] == "readonly"

    # 3. Non-web channel approval MUST fail closed
    for bad_ch in ("mcp", "cli", "device"):
        with pytest.raises(HTTPException) as ch_exc:
            await approve_tool_invocation(
                db_session, ws_id, inv1_id, channel=bad_ch, account_id=acct_a_id, is_owner=False
            )
        assert ch_exc.value.status_code == 403
        assert ch_exc.value.detail["code"] == "APPROVAL_CHANNEL_FORBIDDEN"

    # 4. Different actor MUST fail closed
    with pytest.raises(HTTPException) as actor_exc:
        await approve_tool_invocation(
            db_session, ws_id, inv1_id, channel="web", account_id=acct_b_id, is_owner=False
        )
    assert actor_exc.value.status_code == 403
    assert actor_exc.value.detail["code"] == "CONFIRMATION_ACTOR_MISMATCH"
    await db_session.rollback()

    # 5. Expired confirmation MUST fail closed
    inv1_row = await db_session.get(ToolInvocation, inv1_id)
    assert inv1_row is not None
    orig_summary = dict(inv1_row.summary_json or {})
    expired_binding = {
        **dict(orig_summary[MODE_RELAX_BINDING_KEY]),
        "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(),
    }
    inv1_row.summary_json = {**orig_summary, MODE_RELAX_BINDING_KEY: expired_binding}
    await db_session.commit()
    with pytest.raises(HTTPException) as exp_exc:
        await approve_tool_invocation(
            db_session, ws_id, inv1_id, channel="web", account_id=acct_a_id, is_owner=False
        )
    assert exp_exc.value.status_code == 409
    assert exp_exc.value.detail["code"] == "CONFIRMATION_EXPIRED"
    await db_session.rollback()

    # 6. Rejected proposal MUST NOT relax mode
    inv1_row = await db_session.get(ToolInvocation, inv1_id)
    inv1_row.summary_json = orig_summary
    await db_session.commit()
    await reject_tool_invocation(db_session, ws_id, inv1_id, reason="user declined")
    with pytest.raises(HTTPException) as rej_exc:
        await approve_tool_invocation(
            db_session, ws_id, inv1_id, channel="web", account_id=acct_a_id, is_owner=False
        )
    assert rej_exc.value.status_code == 409
    await db_session.refresh(sess)
    assert sess.context["write_mode"] == "readonly"

    # 7. Create TWO proposals at v1 (p_valid & p_stale) -> approve p_valid -> succeeds ONCE -> tighten back to readonly (v3)
    prop_valid = await propose_settings_patch_tool(
        db_session,
        ctx_a,
        ProposeSettingsPatchArgs(path="session.write_mode", value="normal", reason="req-valid"),
    )
    prop_stale = await propose_settings_patch_tool(
        db_session,
        ctx_a,
        ProposeSettingsPatchArgs(path="session.write_mode", value="normal", reason="req-stale"),
    )
    inv_valid_id = prop_valid["_ui_proposal_block"]["invocation_id"]
    inv_stale_id = prop_stale["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()

    approved = await approve_tool_invocation(
        db_session, ws_id, inv_valid_id, channel="web", account_id=acct_a_id, is_owner=False
    )
    assert approved["status"] == "EXECUTED"
    await db_session.refresh(sess)
    assert sess.context["write_mode"] == "normal"
    assert sess.context["write_mode_version"] == 2

    # Tighten back to readonly (v2 -> v3)
    tighten_res = await propose_settings_patch_tool(
        db_session,
        AgentToolContext(
            workspace_id=ws_id,
            session_id=sess_id,
            account_id=acct_a_id,
            channel="web",
            session_write_mode="normal",
        ),
        ProposeSettingsPatchArgs(path="session.write_mode", value="readonly", reason="re-lock"),
    )
    assert tighten_res["status"] == "applied"
    await db_session.commit()
    await db_session.refresh(sess)
    assert sess.context["write_mode"] == "readonly"
    assert sess.context["write_mode_version"] == 3

    # 8. Replay of ALREADY EXECUTED approval MUST NOT relax mode again!
    replayed = await approve_tool_invocation(
        db_session, ws_id, inv_valid_id, channel="web", account_id=acct_a_id, is_owner=False
    )
    assert replayed["already_executed"] is True
    await db_session.refresh(sess)
    assert sess.context["write_mode"] == "readonly"

    # 9. Stale pending proposal bound to v1 MUST NOT unlock v3!
    with pytest.raises(HTTPException) as stale_exc:
        await approve_tool_invocation(
            db_session, ws_id, inv_stale_id, channel="web", account_id=acct_a_id, is_owner=False
        )
    assert stale_exc.value.status_code == 409
    assert stale_exc.value.detail["code"] == "STALE_MODE_VERSION"
    await db_session.rollback()
    await db_session.refresh(sess)
    assert sess.context["write_mode"] == "readonly"


# ---------------------------------------------------------------------------
# IB-14: Strict Monotonic Deadline & Cancel Check Before Every ReAct Action
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib14_expired_and_cancelled_react_zero_dispatch(db_session, test_workspace) -> None:
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")
    tools = ToolsetComposer().compose(RuntimeCapabilities(web_search_enabled=False))
    initial = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(ToolCallItem(id="tc-nav-1", name="ui_navigate", arguments=json.dumps({"target": "/settings"})),),
        finish_reason="tool_calls",
    )

    dispatched: list[str] = []
    llm_calls = 0

    async def _exec(_sf, _ctx, *, tc_id, tc_name, **_kw):
        dispatched.append(tc_id)
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": "{}"},
            ReActStepRecord(round_no=1, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def _llm(*_a, **_kw):
        nonlocal llm_calls
        llm_calls += 1
        return LLMCallResult(ok=True, content="done", tool_calls=())

    # 1. Expired deadline before loop starts -> ZERO dispatches
    out_exp = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "hi"}],
        tools=tools,
        llm_caller=_llm,
        session_factory=factory,
        ctx=ctx,
        budget=BoundedReActBudget(),
        wall_deadline=time.monotonic() - 0.1,
        tool_executor=_exec,
    )
    assert out_exp.stop_reason == "wall_time_exhausted"
    assert out_exp.tool_calls_executed == 0
    assert out_exp.rounds_used == 0
    assert dispatched == []
    assert llm_calls == 0

    # 2. Pre-cancelled before loop starts -> ZERO dispatches
    out_can = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "hi"}],
        tools=tools,
        llm_caller=_llm,
        session_factory=factory,
        ctx=ctx,
        budget=BoundedReActBudget(),
        wall_deadline=time.monotonic() + 30.0,
        cancel_check=lambda: True,
        tool_executor=_exec,
    )
    assert out_can.stop_reason == "cancelled"
    assert out_can.tool_calls_executed == 0
    assert out_can.rounds_used == 0
    assert dispatched == []
    assert llm_calls == 0


@pytest.mark.asyncio
async def test_ib14_tool1_consumes_deadline_tool2_never_starts_and_in_flight_marks_unknown(
    db_session, test_workspace
) -> None:
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")
    tools = ToolsetComposer().compose(RuntimeCapabilities(web_search_enabled=False))
    initial = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(
            ToolCallItem(id="tc-1", name="ui_navigate", arguments=json.dumps({"target": "/settings"})),
            ToolCallItem(id="tc-2", name="ui_navigate", arguments=json.dumps({"target": "/twin"})),
        ),
        finish_reason="tool_calls",
    )

    dispatched: list[str] = []
    seen_budgets: list[float] = []
    seen_remaining: list[float] = []
    llm_calls = 0

    async def _slow_exec(_sf, _ctx, *, tc_id, tc_name, budget, remaining_budget_seconds=None, **_kw):
        dispatched.append(tc_id)
        seen_budgets.append(budget.per_tool_timeout_seconds)
        if remaining_budget_seconds is not None:
            seen_remaining.append(remaining_budget_seconds)
        await asyncio.sleep(0.25)
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": "{}"},
            ReActStepRecord(round_no=1, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=250.0),
            None,
        )

    async def _llm(*_a, **_kw):
        nonlocal llm_calls
        llm_calls += 1
        return LLMCallResult(ok=True, content="done", tool_calls=())

    deadline = time.monotonic() + 0.08
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "hi"}],
        tools=tools,
        llm_caller=_llm,
        session_factory=factory,
        ctx=ctx,
        budget=BoundedReActBudget(per_tool_timeout_seconds=20.0),
        wall_deadline=deadline,
        tool_executor=_slow_exec,
    )
    assert dispatched == ["tc-1"], "Tool #2 MUST NOT start after tool #1 consumes the remaining deadline!"
    assert seen_budgets and seen_budgets[0] <= 0.12
    assert seen_remaining and 0.0 < seen_remaining[0] <= 0.12
    assert outcome.tool_calls_executed == 1
    assert outcome.stop_reason == "wall_time_exhausted"
    assert llm_calls == 0
    # Tool #1 in-flight timeout marks outcome_unknown & check_receipt_before_retry
    tool1_wire = next(m for m in outcome.messages_history if m.get("role") == "tool" and m.get("tool_call_id") == "tc-1")
    t1_payload = json.loads(tool1_wire["content"])
    assert t1_payload["error_code"] == "tool_timeout"
    assert t1_payload["outcome_unknown"] is True
    assert t1_payload["check_receipt_before_retry"] is True
    # Tool #2 gate observation confirms dispatched=False
    tool2_wire = next(m for m in outcome.messages_history if m.get("role") == "tool" and m.get("tool_call_id") == "tc-2")
    t2_payload = json.loads(tool2_wire["content"])
    assert t2_payload["error_code"] == "wall_time_exhausted"
    assert t2_payload["dispatched"] is False


@pytest.mark.asyncio
async def test_ib14_mid_batch_cancellation_stops_tool2_and_stream_attempt_respects_deadline(
    db_session, test_workspace
) -> None:
    from app.ai.harness.loop import run_stream_attempt
    from app.domains.study import chat as study_chat_pkg
    from app.domains.study.chat.channels import STREAM_LIVE_PUSH_SECONDS
    from app.domains.study.chat.ports import StudyTurnRuntimePorts

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")
    tools = ToolsetComposer().compose(RuntimeCapabilities(web_search_enabled=False))
    initial = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(
            ToolCallItem(id="tc-a", name="ui_navigate", arguments=json.dumps({"target": "/settings"})),
            ToolCallItem(id="tc-b", name="ui_navigate", arguments=json.dumps({"target": "/twin"})),
        ),
        finish_reason="tool_calls",
    )

    cancelled = False
    dispatched: list[str] = []

    async def _exec(_sf, _ctx, *, tc_id, tc_name, **_kw):
        nonlocal cancelled
        dispatched.append(tc_id)
        cancelled = True
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"ok": True})},
            ReActStepRecord(round_no=1, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def _llm(*_a, **_kw):
        raise AssertionError("LLM must not run after cancellation")

    out = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "hi"}],
        tools=tools,
        llm_caller=_llm,
        session_factory=factory,
        ctx=ctx,
        budget=BoundedReActBudget(),
        wall_deadline=time.monotonic() + 30.0,
        cancel_check=lambda: cancelled,
        tool_executor=_exec,
    )
    assert dispatched == ["tc-a"]
    assert out.stop_reason == "cancelled"
    assert out.tool_calls_executed == 1

    # Expired outer_deadline in run_stream_attempt -> ZERO adapter.complete calls
    class _FailAdapter:
        async def complete(self, *_a, **_kw):
            raise AssertionError("Adapter must not be called when outer_deadline is already expired")

    async def _noop_save(*_a, **_kw):
        return None

    res, frags = await run_stream_attempt(
        _FailAdapter(), {"provider": "openai", "model": "gpt-4o-mini"}, "gpt-4o-mini",
        [{"role": "user", "content": "hi"}], 256, {}, 10.0, 5.0,
        turn={"row": SimpleNamespace(workspace_id=test_workspace.id, id=1, context={}), "submitted_at": time.monotonic()},
        artifact=None, message_id=1, attempt=1, trace={"latency": {}}, save=_noop_save,
        ports=StudyTurnRuntimePorts(study_chat_pkg),
        live_push_interval_seconds=STREAM_LIVE_PUSH_SECONDS,
        outer_deadline=time.monotonic() - 0.5,
    )
    assert res.ok is False and (res.error or {}).get("kind") == "timeout"
    assert frags == []


# ---------------------------------------------------------------------------
# IB-25: Separate Voice Mock Platform Hard Limit vs Personal Reminder Preference
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib25_voice_mock_platform_hard_cap_vs_personal_limit_across_chat_and_rest(
    monkeypatch, db_session
) -> None:
    ensure_plugins_bootstrapped()
    capped_defaults = profile_mod.replace(profile_mod._CLOUD_DEFAULTS, daily_spend_fuse_cny=40.0)
    monkeypatch.setattr(vmw, "get_profile_defaults", lambda: capped_defaults)

    byok_flag = False

    async def _fake_byok(_session, _ws):
        return byok_flag

    monkeypatch.setattr(vmw, "_workspace_has_byok", _fake_byok)

    async def _make_ws(tag: str) -> Workspace:
        ws = Workspace(slug=_uid(f"ib25-{tag}"), name=f"IB25 {tag}", pack_id="ai-engineering", is_demo=False)
        db_session.add(ws)
        await db_session.commit()
        return ws

    async def _complete_room(ws: Workspace, sid: int) -> None:
        ctx_local = AgentToolContext(workspace_id=ws.id, channel="web", pack_id="ai-engineering")
        await run_guarded_voice_mock_action("finish", db_session, ctx_local, {"session_id": sid})
        await run_guarded_voice_mock_action("confirm_transcript", db_session, ctx_local, {"session_id": sid, "confirmations": []})
        await db_session.commit()

    def _rest_app(ws: Workspace) -> FastAPI:
        app = FastAPI()
        app.include_router(voice_mock_router, prefix="/api/v1")
        app.dependency_overrides[get_workspace] = lambda: ws
        app.dependency_overrides[get_session] = lambda: db_session
        return app

    # Case 1: Personal preference set to 5 and 50 MUST NOT widen platform hard cap (2)!
    ws_wide = await _make_ws("wide")
    chat_ctx = AgentToolContext(
        workspace_id=ws_wide.id,
        channel="web",
        pack_id="ai-engineering",
        settings_values={"voice.daily_mock_limit": 50, "voice.platform_hard_limit": 2},
    )
    for pref_val in (5, 50):
        patch_out = await propose_settings_patch_tool(
            db_session, chat_ctx, ProposeSettingsPatchArgs(path="voice.daily_mock_limit", value=pref_val)
        )
        assert patch_out["ok"] is True
        assert patch_out["personal_limit"] == pref_val
        assert patch_out["platform_hard_limit"] == 2
        assert patch_out["effective_limit"] == 2
        assert patch_out["clamped_by_platform"] is True
    await db_session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_rest_app(ws_wide)), base_url="http://test") as client:
        cur0 = (await client.get("/api/v1/voice-mock/current")).json()
        assert cur0["platform_hard_limit"] == 2
        assert cur0["personal_limit"] == 50
        assert cur0["effective_limit"] == 2
        assert cur0["clamped_by_platform"] is True

        # Start & finish 2 sessions (1 via REST, 1 via Chat run_workflow)
        r1 = (await client.post("/api/v1/voice-mock/start", json={"fast_8q": True})).json()
        assert r1["ok"] is True and r1["effective_limit"] == 2 and r1["platform_hard_limit"] == 2
        # Active session reuse works!
        r1_reuse = (await client.post("/api/v1/voice-mock/start", json={"fast_8q": True})).json()
        assert r1_reuse["session_id"] == r1["session_id"]
        await _complete_room(ws_wide, r1["session_id"])

        r2 = await run_workflow_tool(
            db_session, chat_ctx, RunWorkflowArgs(workflow="voice_mock", action="start", params={"fast_8q": True})
        )
        assert r2["ok"] is True and r2["effective_limit"] == 2 and r2["personal_limit"] == 50
        await db_session.commit()
        # Active session #2 is STILL reused even when used_today == effective_limit (2)!
        r2_reuse = await run_workflow_tool(
            db_session, chat_ctx, RunWorkflowArgs(workflow="voice_mock", action="start", params={"fast_8q": True})
        )
        assert r2_reuse["ok"] is True and r2_reuse["session_id"] == r2["session_id"]
        await _complete_room(ws_wide, r2["session_id"])

        # 3rd session MUST be blocked on BOTH Chat AND REST even though personal pref is 50!
        r3_rest = (await client.post("/api/v1/voice-mock/start", json={"fast_8q": True})).json()
        assert r3_rest["ok"] is False and r3_rest["error_code"] == "DAILY_MOCK_LIMIT_REACHED"
        assert r3_rest["platform_hard_limit"] == 2 and r3_rest["personal_limit"] == 50 and r3_rest["effective_limit"] == 2

        r3_chat = await run_workflow_tool(
            db_session, chat_ctx, RunWorkflowArgs(workflow="voice_mock", action="start", params={"fast_8q": True})
        )
        assert r3_chat["ok"] is False and r3_chat["error_code"] == "DAILY_MOCK_LIMIT_REACHED"
        assert r3_chat["platform_hard_limit"] == 2 and r3_chat["personal_limit"] == 50 and r3_chat["effective_limit"] == 2

    # Case 2: Personal self-cap of 1 tightens effective_limit below platform cap (min(2, 1) == 1)
    ws_one = await _make_ws("one")
    one_ctx = AgentToolContext(workspace_id=ws_one.id, channel="web", pack_id="ai-engineering")
    p_one = await propose_settings_patch_tool(
        db_session, one_ctx, ProposeSettingsPatchArgs(path="voice.daily_mock_limit", value=1)
    )
    assert p_one["platform_hard_limit"] == 2 and p_one["personal_limit"] == 1 and p_one["effective_limit"] == 1
    assert p_one["clamped_by_platform"] is False
    await db_session.commit()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_rest_app(ws_one)), base_url="http://test") as client:
        s1 = (await client.post("/api/v1/voice-mock/start", json={"fast_8q": True})).json()
        assert s1["ok"] is True and s1["effective_limit"] == 1
        await _complete_room(ws_one, s1["session_id"])

        s2_rest = (await client.post("/api/v1/voice-mock/start", json={"fast_8q": True})).json()
        assert s2_rest["ok"] is False and s2_rest["error_code"] == "DAILY_MOCK_LIMIT_REACHED"
        assert s2_rest["effective_limit"] == 1 and s2_rest["limit_source"] == "personal_limit"

        s2_chat = await run_workflow_tool(
            db_session, one_ctx, RunWorkflowArgs(workflow="voice_mock", action="start", params={"fast_8q": True})
        )
        assert s2_chat["ok"] is False and s2_chat["error_code"] == "DAILY_MOCK_LIMIT_REACHED"
        assert s2_chat["effective_limit"] == 1

    # Case 3: BYOK lifts platform_hard_limit -> None; unconfigured is unlimited, personal=5 allows 3rd run!
    byok_flag = True
    ws_byok = await _make_ws("byok")
    byok_ctx = AgentToolContext(workspace_id=ws_byok.id, channel="web", pack_id="ai-engineering")
    for _ in range(3):
        b_res = await run_workflow_tool(
            db_session, byok_ctx, RunWorkflowArgs(workflow="voice_mock", action="start", params={"fast_8q": True})
        )
        assert b_res["ok"] is True
        assert b_res["platform_hard_limit"] is None
        assert b_res["personal_limit"] is None
        assert b_res["effective_limit"] is None
        await db_session.commit()
        await _complete_room(ws_byok, b_res["session_id"])


@pytest.mark.asyncio
async def test_ib25_last_slot_concurrent_race_serializes(monkeypatch, db_session) -> None:
    capped_defaults = profile_mod.replace(profile_mod._CLOUD_DEFAULTS, daily_spend_fuse_cny=40.0)
    monkeypatch.setattr(vmw, "get_profile_defaults", lambda: capped_defaults)

    async def _no_byok(_s, _w):
        return False

    monkeypatch.setattr(vmw, "_workspace_has_byok", _no_byok)

    ws = Workspace(
        slug=_uid("ib25-race"),
        name="IB25 Race",
        pack_id="ai-engineering",
        is_demo=False,
        preferences={"voice": {"personal_daily_mock_limit": 1, "daily_mock_limit": 1}},
    )
    db_session.add(ws)
    await db_session.commit()
    ws_id = ws.id

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(workspace_id=ws_id, channel="web", pack_id="ai-engineering")

    async def _race_worker() -> dict[str, Any]:
        async with factory() as sub:
            res = await run_guarded_voice_mock_action("start", sub, ctx, {"fast_8q": True})
            await sub.commit()
            return res

    r1, r2 = await asyncio.gather(_race_worker(), _race_worker())
    assert r1["ok"] is True and r2["ok"] is True
    assert r1["session_id"] == r2["session_id"], "Concurrent last-slot callers must serialize and reuse the single slot!"
    exams = (await db_session.scalars(select(Exam).where(Exam.workspace_id == ws_id, Exam.kind == Exam.KIND_VOICE_MOCK))).all()
    assert len(exams) == 1


# ---------------------------------------------------------------------------
# IB-26: Frozen Capabilities & Toolset Consistency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib26_frozen_tools_excluded_and_offline_device_consistent(db_session, test_workspace) -> None:
    composer = ToolsetComposer()

    # 1. Even with local_plugins + docker online, frozen `call_local_plugin` is NEVER exposed!
    rt_online = RuntimeCapabilities(
        web_search_enabled=True,
        paired_devices=("mbp",),
        online_devices=("mbp",),
        device_capabilities=frozenset({"docker", "local_plugins"}),
    )
    names_online = [t["function"]["name"] for t in composer.compose(rt_online)]
    assert "call_local_plugin" not in names_online
    assert "sandbox_run" in names_online

    # 2. Legacy session_ctx pinned with `local_plugins: True` strips frozen tool cleanly!
    legacy_ctx: dict[str, Any] = {
        "toolset_pinned_flags": {"web": True, "code": True, "paired": True, "docker": True, "local_plugins": True, "schema_v": 2}
    }
    pinned_tools, _ = composer.pin_session_toolset(legacy_ctx, rt_online)
    assert all(t["function"]["name"] != "call_local_plugin" for t in pinned_tools)
    assert "local_plugins" not in legacy_ctx["toolset_pinned_flags"]

    # 3. Execution-time refusal of call_local_plugin remains intact (HTTP 409 FEATURE_FROZEN)
    tool_ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        paired_devices=("mbp",),
        online_devices=("mbp",),
        device_capabilities=frozenset({"local_plugins"}),
    )
    with pytest.raises(HTTPException) as exc_frozen:
        await call_local_plugin_tool(
            db_session, tool_ctx, CallLocalPluginArgs(plugin_id="p1", tool_name="t1", arguments={})
        )
    assert exc_frozen.value.status_code == 409
    assert exc_frozen.value.detail["code"] == "FEATURE_FROZEN"

    # 4. Offline paired device does NOT expose sandbox_run in candidate toolset AND PolicyEngine refuses execution!
    rt_offline = RuntimeCapabilities(
        web_search_enabled=True,
        paired_devices=("mbp",),
        online_devices=(),
        device_capabilities=frozenset({"docker"}),
    )
    names_offline = [t["function"]["name"] for t in composer.compose(rt_offline)]
    assert "sandbox_run" not in names_offline
    decision = PolicyEngine().decide(
        PolicyPrincipal(is_owner=True, channel="web"),
        rt_offline,
        PackContract(id="ai-engineering", capabilities=frozenset({"sandbox", "repo_scan"})),
        PolicyTarget(name="sandbox_run", risk="T2", required_pack_capability="sandbox", required_device_capability="docker"),
    )
    assert decision.kind == "deny" and decision.reason_code == "DEVICE_OFFLINE"


# ---------------------------------------------------------------------------
# IB-27: MCP Default Context Resolution & Fail-Closed Auth
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib27_mcp_default_context_fails_closed_no_typeerror_and_scopes_narrowed(
    monkeypatch, db_session
) -> None:
    ensure_plugins_bootstrapped()
    for var in ("INTERVIEWBUDDY_MCP_WORKSPACE_ID", "CAREERPILOT_MCP_WORKSPACE_ID"):
        monkeypatch.delenv(var, raising=False)

    # 1. Calling _extract_stdio_context with 0 args or server returns None (NEVER TypeError, NEVER ws=0)
    assert _extract_stdio_context() is None
    assert effective_mcp_scopes(None) == frozenset()

    # 2. Harness MCP server with default context=None fails closed WITHOUT TypeError
    unauth_harness = create_harness_mcp_server(context=None, session=db_session)
    async with create_connected_server_and_client_session(unauth_harness) as client:
        with pytest.raises(Exception) as list_exc:
            await client.list_tools()
        assert "TypeError" not in type(list_exc.value).__name__
        assert "TypeError" not in str(list_exc.value)

        with pytest.raises(Exception) as res_exc:
            await client.list_resources()
        assert "TypeError" not in str(res_exc.value)

        call_res = await client.call_tool("get_settings", {})
        assert call_res.isError is True
        sc = call_res.structuredContent or json.loads(call_res.content[0].text)
        assert sc["ok"] is False and sc["error_code"] == "MCP_UNAUTHORIZED"

    # 3. Evidence MCP server with ctx=None fails closed on list_tools and call_tool
    unauth_ev = create_mcp_evidence_server(session=db_session, ctx=None)
    async with create_connected_server_and_client_session(unauth_ev) as ev_client:
        with pytest.raises(Exception) as ev_list_exc:
            await ev_client.list_tools()
        assert "TypeError" not in str(ev_list_exc.value)

        ev_call = await ev_client.call_tool("get_user_memory", {"query": "test"})
        assert ev_call.isError is True
        ev_sc = ev_call.structuredContent or json.loads(ev_call.content[0].text)
        assert ev_sc["ok"] is False and ev_sc["error_code"] in ("MCP_UNAUTHORIZED", "mcp_permission_denied")

    # 4. Cross-workspace denial (top-level & nested params) + narrowed read-only scopes on BOTH servers
    ws1 = Workspace(slug=_uid("ib27-w1"), name="WS1", pack_id="ai-engineering")
    ws2 = Workspace(slug=_uid("ib27-w2"), name="WS2", pack_id="ai-engineering")
    db_session.add_all([ws1, ws2])
    await db_session.flush()
    proj2 = Project(workspace_id=ws2.id, name="OtherProj", repo_url="https://github.com/o/r", owner="o", repo="r")
    db_session.add(proj2)
    await db_session.commit()

    ctx_ws1 = AgentToolContext(workspace_id=ws1.id, channel="mcp", mcp_scopes=ALL_MCP_SCOPES)
    assert authorize_harness_mcp_call(ctx_ws1, "get_settings", {"workspace_id": ws2.id})["error_code"] == "CROSS_WORKSPACE_DENIED"
    assert authorize_harness_mcp_call(ctx_ws1, "query_resources", {"params": {"workspace_id": ws2.id}})["error_code"] == "CROSS_WORKSPACE_DENIED"

    harness_ok = create_harness_mcp_server(context=ctx_ws1, session=db_session)
    async with create_connected_server_and_client_session(harness_ok) as c_ok:
        listed = await c_ok.list_tools()
        names = {t.name for t in listed.tools}
        assert "get_settings" in names
        assert not ({"propose_settings_patch", "propose_resource_change", "run_workflow", "ask_coach"} & names)
        r_ok = await c_ok.call_tool("get_settings", {"paths": ["llm_runtime.thinking_mode"]})
        assert r_ok.isError is False
        r_cross = await c_ok.call_tool("get_settings", {"workspace_id": ws2.id})
        assert r_cross.isError is True
        assert (r_cross.structuredContent or json.loads(r_cross.content[0].text))["error_code"] == "CROSS_WORKSPACE_DENIED"

    # Legacy propose-only token (without mcp:read) narrows to empty scope -> denied on list_resources
    ctx_propose_only = AgentToolContext(workspace_id=ws1.id, channel="mcp", mcp_scopes=frozenset({"mcp:propose"}))
    harness_narrow = create_harness_mcp_server(context=ctx_propose_only, session=db_session)
    from mcp.shared.exceptions import McpError

    async with create_connected_server_and_client_session(harness_narrow) as c_narrow:
        with pytest.raises(McpError):
            await c_narrow.list_resources()

    # Evidence server denies cross-workspace project_id
    async def _dummy_search_code(_s, _c, _a):
        return {"ok": True, "items": []}

    ev_ok = create_mcp_evidence_server(session=db_session, ctx=ctx_ws1, tool_handlers={"search_code": _dummy_search_code})
    async with create_connected_server_and_client_session(ev_ok) as c_ev:
        listed_ev = await c_ev.list_tools()
        assert "search_code" in {t.name for t in listed_ev.tools}
        cross_ev = await c_ev.call_tool("search_code", {"query": "secret", "project_id": proj2.id})
        sc_ev = cross_ev.structuredContent or json.loads(cross_ev.content[0].text)
        assert sc_ev["ok"] is False and sc_ev["error_code"] == "mcp_permission_denied"

    # 5. HTTP MCP endpoint rejects malformed X-Workspace-Id fail-closed (400)
    app = FastAPI()
    app.include_router(mcp_http.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        bad_hdr = await http.post(
            "/mcp",
            headers={"X-Workspace-Id": "not-an-int"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert bad_hdr.status_code == 400
        assert bad_hdr.json()["detail"]["code"] == "INVALID_WORKSPACE_HEADER"

    # Direct _resolve_http_mcp_context without principal raises McpUnauthorizedError
    fake_server = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(scope={})))
    with pytest.raises(McpUnauthorizedError):
        await mcp_http._resolve_http_mcp_context(fake_server, db_session)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# IB-28: Untrusted Force Flag Ignored; Count Only After Persistence (No Replay Double-Count)
# ---------------------------------------------------------------------------


def test_ib28_untrusted_force_flag_ignored_and_trusted_expand_caps_to_one_card() -> None:
    untrusted_card = {
        "type": "coach_retake_card",
        "title": "模型合成强制卡",
        "content_points": ["要点1"],
        "evidence_anchors": ["mem:1"],
        "force_retake": True,
    }

    # 1. Silent preference (coach_feedback='off'): untrusted payload force_retake=True MUST be hidden!
    blk_silent, _ = validate_coach_retake_card(untrusted_card, coach_feedback="off", auto_retake_count=0)
    assert blk_silent is None

    # 2. Session auto-card cap reached (3): untrusted payload force_retake=True MUST be hidden!
    blk_cap, _ = validate_coach_retake_card(
        untrusted_card, coach_feedback="on", auto_retake_count=MAX_AUTO_RETAKE_CARDS_PER_SESSION
    )
    assert blk_cap is None

    # 3. Normal turn: untrusted payload force_retake=True is scrubbed to False so it CANNOT dodge auto-counting!
    blk_normal, err_normal = validate_coach_retake_card(untrusted_card, coach_feedback="on", auto_retake_count=0)
    assert err_normal is None and blk_normal is not None
    assert blk_normal["force_retake"] is False

    # 4. Visual call validator & visual_dedup assembly ignore untrusted force_retake (and untrusted coach_ctx force_retake!)
    silent_ctx = {
        "kind": "coach_context",
        "user_answer": "我的回答",
        "pack_id": "ai-engineering",
        "coach_feedback": "off",
        "auto_retake_count": 0,
        "force_retake": True,  # untrusted key without trusted_user_expand=True
    }
    vis_blk, vis_err = validate_coach_retake_visual_call(untrusted_card, [silent_ctx])
    assert vis_blk is None and vis_err == "suppressed"

    trace_silent: dict[str, Any] = {"coach_context": silent_ctx}
    _, _, out_silent = assemble_study_blocks_and_prose(
        raw_text="正文",
        sources=[],
        tool_blocks=[untrusted_card],
        proposal_blocks=[],
        text_only_request=False,
        max_blocks=4,
        extract_blocks_fn=lambda t, _s: (t, []),
        strip_dsml_fn=lambda t: (t, False),
        trace=trace_silent,
    )
    assert out_silent == []
    assert trace_silent.get("coach_retake_suppressed") is True

    # 5. Trusted explicit user expansion opens AT MOST ONE card per turn even if model emits 2!
    trusted_trace: dict[str, Any] = {
        "coach_context": {
            "kind": "coach_context",
            "user_answer": "我的回答",
            "pack_id": "ai-engineering",
            "coach_feedback": "off",
            "auto_retake_count": MAX_AUTO_RETAKE_CARDS_PER_SESSION,
            "trusted_user_expand": True,
        }
    }
    second_card = {**untrusted_card, "title": "第二张多余卡"}
    _, _, out_trusted = assemble_study_blocks_and_prose(
        raw_text="正文",
        sources=[],
        tool_blocks=[untrusted_card, second_card],
        proposal_blocks=[],
        text_only_request=False,
        max_blocks=4,
        extract_blocks_fn=lambda t, _s: (t, []),
        strip_dsml_fn=lambda t: (t, False),
        trace=trusted_trace,
    )
    assert len(out_trusted) == 1
    assert out_trusted[0]["force_retake"] is True
    assert trusted_trace.get("coach_retake_suppressed") is True


@pytest.mark.asyncio
async def test_ib28_auto_card_count_only_after_persistence_and_idempotent_on_replay(
    db_session, test_workspace
) -> None:
    sess = StudySession(workspace_id=test_workspace.id, title="IB28 Persist", context={"coach_feedback": "on"})
    db_session.add(sess)
    await db_session.flush()
    msg_gen = StudyMessage(
        session_id=sess.id,
        request_id=_uid("ib28-req"),
        role="assistant",
        content="draft",
        status="generating",
        action="explain",
        attempt=1,
    )
    db_session.add(msg_gen)
    await db_session.commit()

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    # 1. Message NOT yet persisted as 'completed' -> count MUST NOT increment!
    cnt_before, inc_before = await record_persisted_auto_retake_card(
        factory, session_id=sess.id, message_id=msg_gen.id
    )
    assert cnt_before == 0 and inc_before is False
    await db_session.refresh(sess)
    assert int((sess.context or {}).get("auto_retake_cards_count") or 0) == 0

    # 2. Mark message persisted as 'completed' -> count increments ONCE (0 -> 1)
    msg_gen.status = "completed"
    await db_session.commit()
    cnt_after, inc_after = await record_persisted_auto_retake_card(
        factory, session_id=sess.id, message_id=msg_gen.id
    )
    assert cnt_after == 1 and inc_after is True

    # 3. Reconnect / replay for SAME message_id MUST NOT double-count!
    cnt_replay, inc_replay = await record_persisted_auto_retake_card(
        factory, session_id=sess.id, message_id=msg_gen.id
    )
    assert cnt_replay == 1 and inc_replay is False

    # 4. Reloaded session pins reflect exact count = 1
    await db_session.refresh(sess)
    trace: dict[str, Any] = {}
    pins = await load_twin_session_pins(
        db_session, sess, dict(sess.context or {}), pack_id="ai-engineering", trace=trace, question="测试"
    )
    assert pins["auto_retake_cards_count"] == 1
    assert trace["coach_context"]["auto_retake_count"] == 1
    assert trace["coach_context"]["trusted_user_expand"] is False


@pytest.mark.asyncio
async def test_ib28_orchestrator_skips_count_when_completed_save_fails(
    db_session, test_workspace, monkeypatch
) -> None:
    from app.ai.harness.loop import run_turn
    from app.domains.study import chat as study_chat_pkg
    from app.domains.study.chat.ports import StudyTurnRuntimePorts, build_study_turn_hooks
    from app.domains.study.routing_policy import TutoringProfile, tutoring_intent

    sess = StudySession(workspace_id=test_workspace.id, title="IB28 Orch Fail", context={"coach_feedback": "on"})
    db_session.add(sess)
    await db_session.flush()
    msg = StudyMessage(
        session_id=sess.id,
        request_id=_uid("ib28-orch"),
        role="assistant",
        content="",
        status="generating",
        action="explain",
        attempt=1,
    )
    db_session.add(msg)
    await db_session.commit()

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(study_chat_pkg, "SessionLocal", factory)

    fake_profile = TutoringProfile(
        tier="flash",
        identity="fake:flash",
        config={"provider": "openai", "model": "gpt-4o-mini", "api_key": "k"},
        context=16000,
        output_tokens=2048,
        capabilities=frozenset({"stream"}),
    )

    async def _fake_resolve_cfg(_pkg, _turn, _deadline):
        return {"provider": "openai", "model": "gpt-4o-mini", "api_key": "k"}

    async def _fake_rt_prefs(_pkg, _turn, _settings):
        return {"effective_max_output_tokens": 1024, "override_active": False}

    monkeypatch.setattr(study_chat_pkg, "resolve_turn_llm_config", _fake_resolve_cfg)

    retake_block = {
        "id": "b1",
        "type": "coach_retake_card",
        "card_type": "coach_retake_card",
        "tool": "render_visual",
        "title": "自动重练卡",
        "summary": "先给结论再给量化指标",
        "content_points": ["先给结论再给量化指标"],
        "evidence_anchors": ["mem:1"],
        "force_retake": True,  # Untrusted model flag -> MUST be scrubbed to False & still count!
    }

    async def _fake_stream_attempt(*_a, **_kw):
        return (
            LLMCallResult(
                ok=True,
                content="这里可以压缩表述。",
                tool_calls=(
                    ToolCallItem(
                        id="tc-retake-1",
                        name="render_visual",
                        arguments=json.dumps({"kind": "coach_retake_card", "spec": retake_block}, ensure_ascii=False),
                    ),
                ),
                finish_reason="tool_calls",
                usage={"completion_tokens": 40},
            ),
            ["这里可以压缩表述。"],
        )

    async def _fake_react_turn(*_a, **_kw):
        dummy_outcome = SimpleNamespace(
            final_result=LLMCallResult(ok=True, content="这里可以压缩表述。"),
            tool_calls_executed=1,
            stop_reason="completed",
            memory_events=[],
            project_import=None,
            config_cards=[],
            client_effects=[],
        )
        return dummy_outcome, [dict(retake_block)], [], [], "这里可以压缩表述。"

    hooks = build_study_turn_hooks(
        tutoring_profiles_fn=lambda *_a, **_kw: ([fake_profile], {}),
        resolve_turn_tool_gating_fn=lambda *_a, **_kw: (False, False, False),
        run_stream_attempt_fn=_fake_stream_attempt,
        execute_react_turn_fn=_fake_react_turn,
    )
    monkeypatch.setattr(
        "app.domains.study.chat.turn_model_config.resolve_turn_runtime_prefs",
        _fake_rt_prefs,
    )

    trace: dict[str, Any] = {
        "latency": {},
        "calls": [],
        "preferred_tier": "flash",
        "reason": "test",
        "coach_context": {
            "kind": "coach_context",
            "user_answer": "我的回答",
            "pack_id": "ai-engineering",
            "coach_feedback": "on",
            "auto_retake_count": 0,
            "trusted_user_expand": False,
        },
    }
    turn: dict[str, Any] = {
        "row": sess,
        "message_id": msg.id,
        "attempt": 1,
        "mode": "auto",
        "action": "explain",
        "intent": tutoring_intent("explain", "帮我点评我的回答", None, [], None, False),
        "artifact": None,
        "question": "帮我点评我的回答",
        "sources": [],
        "prior": None,
        "coach": {},
        "request_data": {"history": [], "sources": [], "summary": ""},
        "instruction": "sys",
        "proactive_diagram": False,
        "submitted_at": time.monotonic(),
        "auto_retake_cards_count": 0,
    }
    settings = SimpleNamespace(
        study_output_budget=2048,
        study_relay_same_upstream=False,
        study_first_content_timeout_seconds=10.0,
        study_attempt_timeout_seconds=30.0,
    )

    async def _failing_save(stage: str, **values: Any) -> None:
        if stage == "completed":
            raise RuntimeError("simulated DB commit failure on completed save")

    async def _noop_fail(*_a, **_kw) -> None:
        return None

    with pytest.raises(RuntimeError, match="simulated DB commit failure"):
        await run_turn(
            turn,
            settings,
            time.monotonic() + 30.0,
            trace,
            _failing_save,
            _noop_fail,
            "zh-CN",
            ports=StudyTurnRuntimePorts(study_chat_pkg),
            hooks=hooks,
        )

    # Persistence failed -> auto_retake_cards_count MUST stay 0 and no stale *_next counter set!
    assert "auto_retake_cards_count_next" not in turn
    await db_session.refresh(sess)
    assert int((sess.context or {}).get("auto_retake_cards_count") or 0) == 0

    # Now succeed on save("completed") -> persists message status='completed' and increments count to 1!
    async def _succeeding_save(stage: str, **values: Any) -> None:
        if stage == "completed":
            async with factory() as s_commit:
                m_row = await s_commit.get(StudyMessage, msg.id)
                assert m_row is not None
                m_row.status = "completed"
                m_row.content = str(values.get("content") or "")
                await s_commit.commit()

    await run_turn(
        turn,
        settings,
        time.monotonic() + 30.0,
        trace,
        _succeeding_save,
        _noop_fail,
        "zh-CN",
        ports=StudyTurnRuntimePorts(study_chat_pkg),
        hooks=hooks,
    )
    await db_session.refresh(sess)
    assert int((sess.context or {}).get("auto_retake_cards_count") or 0) == 1
    assert turn["auto_retake_cards_count"] == 1

