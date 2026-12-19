"""Regression tests for deep Agent Harness audit fixes across loop, subagents, policy, routing, workflow, and tools."""
from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.ai.harness.contracts.specs import OpSpec, PackContract, PolicyPrincipal, RuntimeCapabilities, SettingSpec, WorkflowSpec
from app.ai.harness.loop.budget_guard import check_non_visual_dispatch_gates
from app.ai.harness.loop.react_helpers import BoundedReActBudget, BoundedReActOutcome, ReActStepRecord
from app.ai.harness.loop.termination import TurnStopReason
from app.ai.harness.loop.turn_runner import TurnDomainHooks, run_turn
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.harness.policy.mode_guard import read_live_session_write_state
from app.ai.harness.routing.router import route_hybrid_intent
from app.ai.harness.routing.spec_loader import parse_prompt_shared
from app.ai.harness.routing.vector_tier import (
    _PROTO_VEC_CACHE,
    _prototype_vectors,
    _score_with_query_vec,
    clear_prototype_vector_cache,
)
from app.ai.harness.subagents.project_deep_dive import (
    DeepDiveProjectSourceArgs,
    _exec_deep_dive_project_source,
    run_project_deep_dive_subagent,
)
from app.ai.harness.subagents.tree_budget import TreeBudget
from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.generic.errors import persist_policy_proposal
from app.ai.harness.tools.generic.exec_tools import SandboxRunArgs, _validate_sandbox_spec, sandbox_run_tool
from app.ai.harness.tools.generic.navigate_tool import UiNavigateArgs, ui_navigate_tool
from app.ai.harness.tools.generic.resource_tools import ProposeResourceChangeArgs, propose_resource_change_tool
from app.ai.harness.tools.generic.route_manifest import has_safe_internal_route_syntax, is_guarded_route
from app.ai.harness.tools.generic.search_tool import WEB_SEARCH_SPEC, _vet_origin
from app.ai.harness.tools.generic.settings_tools import ProposeSettingsPatchArgs, propose_settings_patch_tool
from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.hitl import approve_tool_invocation
from app.ai.harness.tools.toolset import ToolsetComposer
from app.ai.harness.workflow.mock_graph import MAX_STAGE_CLARIFICATIONS, MAX_STAGE_HINTS, evaluate_mock_turn_signals
from app.ai.harness.workflow.semantic_signals import MockAnswerSemanticSignals, extract_mock_semantic_signals
from app.ai.harness.workflow.session_mode import is_explicit_mode_exit
from app.ai.harness.workflow.voice_interviewer import _suggest as voice_suggest
from app.ai.llm.adapter import AgentAdapter, LLMCallResult, ToolCallItem
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.models import Project, StudySession, ToolInvocation, Workspace
from app.platform.security.outbound import ModelOutboundPolicy, OutboundPolicyError, PinnedModelTransport, parse_endpoint


# ---------------------------------------------------------------------------
# 1. PinnedModelTransport allow_query + web_search origin vetting & timeout
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_pinned_transport_allow_query_preserves_llm_ssrf_and_fixes_web_search_get(monkeypatch):
    policy = ModelOutboundPolicy(frozenset())
    ep = parse_endpoint("https://api.github.com")

    # Default transport (allow_query=False) MUST still reject '?' on LLM URLs
    strict_t = PinnedModelTransport(ep, policy)
    with pytest.raises(OutboundPolicyError):
        await strict_t.handle_async_request(httpx.Request("GET", "https://api.github.com/search/repositories?q=rag"))
    await strict_t.aclose()

    # allow_query=True permits query string on pinned origin, still rejects fragment/backslash/wrong host
    q_t = PinnedModelTransport(ep, policy, allow_query=True)

    async def _fake_super(self, request):
        return httpx.Response(200, json={"items": []})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _fake_super)
    ok_resp = await q_t.handle_async_request(
        httpx.Request("GET", "https://api.github.com/search/repositories?q=rag&per_page=5")
    )
    assert ok_resp.status_code == 200

    with pytest.raises(OutboundPolicyError):
        await q_t.handle_async_request(httpx.Request("GET", "https://api.github.com/search?q=1#frag"))
    with pytest.raises(OutboundPolicyError):
        await q_t.handle_async_request(httpx.Request("GET", "https://evil.example/search?q=1"))
    # allow_query=True MUST reject non-GET methods and oversized URLs (>4096 chars)
    with pytest.raises(OutboundPolicyError):
        await q_t.handle_async_request(httpx.Request("POST", "https://api.github.com/search?q=1"))
    with pytest.raises(OutboundPolicyError):
        await q_t.handle_async_request(httpx.Request("GET", "https://api.github.com/search?q=" + ("a" * 4100)))
    await q_t.aclose()

    # _vet_origin preserves exact reason code rather than generic swallowing
    origin, detail = await _vet_origin("http://not-allowed-remote.example/search?q=test")
    assert origin is None
    assert "OUTBOUND_HTTP_NOT_ALLOWED" in detail
    assert WEB_SEARCH_SPEC.timeout_seconds == 40.0


# ---------------------------------------------------------------------------
# 2. ui_navigate guarded admin/diagnostics bypass hardening
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_ui_navigate_blocks_obfuscated_guarded_routes_for_standard_user(db_session, test_workspace):
    from app.ai.harness.tools.generic.route_manifest import normalize_legacy_route

    std_ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=False, account_tier="standard")
    for tricky in (
        "/settings/ADMIN",
        "/settings//admin",
        "/settings/./admin",
        "/settings/%61dmin",
        "/settings/%2561dmin",
        "/settings/.?tab=diagnostics",
        "/settings/anything?tab=diagnostics",
        "/DEV/TELEMETRY",
        "//dev/telemetry",
        "/%2fdev/telemetry",
        "/dev\\telemetry",
        "/settings/\x7f",
    ):
        assert is_guarded_route(tricky) or not has_safe_internal_route_syntax(tricky), tricky
        res = await ui_navigate_tool(db_session, std_ctx, UiNavigateArgs(target=tricky))
        assert res["ok"] is False, f"Bypassed guard for {tricky}: {res}"

    # Direct defense-in-depth checks on _normalized_route_path / is_guarded_route / normalize_legacy_route
    for guarded_direct in (
        "//dev/telemetry",
        "/%2fdev/telemetry",
        "/settings/%2561dmin",
        "/dev\\telemetry",
        "/settings/anything?tab=diagnostics",
    ):
        assert is_guarded_route(guarded_direct) is True, guarded_direct
    assert has_safe_internal_route_syntax("/settings/\x7f") is False
    # Case-insensitive legacy redirect drops conflicting tab=diagnostics
    assert normalize_legacy_route("/SETTINGS/DEVICES?tab=diagnostics") == "/settings?tab=devices"
    assert normalize_legacy_route("/SETTINGS/DEVICES?TAB=diagnostics&focus=llm") == "/settings?tab=devices&focus=llm"


# ---------------------------------------------------------------------------
# 3. ToolsetComposer Turn-2 sandbox_run stability & local_plugins cleanup
# ---------------------------------------------------------------------------
def test_toolset_composer_preserves_sandbox_run_across_turns_and_drops_local_plugins():
    composer = ToolsetComposer()
    pack = PackContract(id="sandbox_only_pack", ui_capabilities={"repo_scan": False, "sandbox": True})
    rt = RuntimeCapabilities(
        paired_devices=("dev-1",),
        online_devices=("dev-1",),
        device_capabilities=frozenset({"docker"}),
    )
    session_ctx: dict[str, Any] = {}
    tools_t1, fp_t1 = composer.pin_session_toolset(session_ctx, rt, pack=pack)
    names_t1 = [t["function"]["name"] for t in tools_t1]
    assert "sandbox_run" in names_t1

    tools_t2, fp_t2 = composer.pin_session_toolset(session_ctx, rt, pack=pack)
    names_t2 = [t["function"]["name"] for t in tools_t2]
    assert "sandbox_run" in names_t2
    assert fp_t1 == fp_t2

    # Legacy pinned dict with local_plugins must not resurrect local_plugins on cloud_src upgrade
    legacy_ctx: dict[str, Any] = {
        "toolset_pinned_flags": {"web": False, "code": True, "paired": True, "docker": False, "local_plugins": True, "schema_v": 2}
    }
    rt_cloud = RuntimeCapabilities(cloud_source_transfer_enabled=True)
    composer.pin_session_toolset(legacy_ctx, rt_cloud, pack=PackContract(id="p", ui_capabilities={"repo_scan": True}))
    assert "local_plugins" not in legacy_ctx["toolset_pinned_flags"]
    assert legacy_ctx["toolset_pinned_flags"]["cloud_src"] is True


# ---------------------------------------------------------------------------
# 4. PolicyEngine: T0 readonly workflow query allowed; PackContract fails closed
# ---------------------------------------------------------------------------
def test_policy_engine_allows_t0_readonly_workflow_and_fails_closed_on_missing_parent():
    engine = PolicyEngine()
    principal = PolicyPrincipal(workspace_id=1, is_owner=False, account_tier="standard")
    runtime = RuntimeCapabilities()

    async def _noop(*_a, **_kw):
        return {}

    wf = WorkflowSpec(name="project_intake", description="intake", actions={})
    ro_op = OpSpec(name="start", risk="T0", args_model=SandboxRunArgs, handler=_noop, readonly=True)
    dec_wf = engine.decide(principal, runtime, None, (wf, ro_op))
    assert dec_wf.kind == "allow"

    ro_setting = SettingSpec(
        path="competency.estimated_level", scope="workspace", value_model=str,
        risk="T0", description="readonly level", getter=_noop, readonly=True,
    )
    dec_set = engine.decide(principal, runtime, None, ro_setting, payload={"value": "L5"})
    assert dec_set.kind == "deny" and dec_set.reason_code == "READONLY_FIELD"

    restricted_pack = PackContract(id="restricted", allowed_workflows=frozenset({"mock"}))
    orphan_target = PolicyTarget(name="unknown_op", risk="T0", target_kind="workflow", parent_name=None)
    dec_pack = engine.decide(principal, runtime, restricted_pack, orphan_target)
    assert dec_pack.kind == "deny" and dec_pack.reason_code == "PACK_FORBIDDEN"


# ---------------------------------------------------------------------------
# 5. Policy mode_guard + settings_tools legacy session_write_mode split-brain
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_legacy_session_write_mode_readonly_relaxes_cleanly_without_split_brain(db_session, test_workspace):
    sess = StudySession(
        workspace_id=test_workspace.id,
        title="Legacy Readonly",
        status="active",
        active_mode="free",
        context={"session_write_mode": "readonly"},
    )
    db_session.add(sess)
    await db_session.commit()

    # read_live_session_write_state uses strictest_write_mode even if mixed keys exist
    sess.context = {"write_mode": "normal", "session_write_mode": "readonly"}
    await db_session.commit()
    mode_live, _ver = await read_live_session_write_state(db_session, test_workspace.id, sess.id)
    assert mode_live == "readonly"

    # Proposing relaxation via settings_tools generates relax_binding despite legacy key
    ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=sess.id,
        message_id=None,
        tool_call_id="tc_relax_1",
        is_owner=True,
        session_write_mode="readonly",
    )
    prop = await propose_settings_patch_tool(
        db_session, ctx, ProposeSettingsPatchArgs(path="session.write_mode", value="normal", reason="unlock")
    )
    assert prop["status"] == "pending_approval"
    assert "confirmation_binding" in prop
    inv_id = prop["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()

    approved = await approve_tool_invocation(db_session, test_workspace.id, inv_id, channel="web", is_owner=True)
    assert approved["status"] == "EXECUTED"

    await db_session.refresh(sess)
    assert sess.context.get("write_mode") == "normal"
    assert "session_write_mode" not in sess.context


# ---------------------------------------------------------------------------
# 6. Resource & exec live DB readonly check + sandbox_run validation honesty + HITL guards
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_live_readonly_guard_sandbox_validation_and_hitl_honesty(db_session, test_workspace, monkeypatch):
    # Live DB readonly session blocks resource_tools and sandbox_run even if ctx says normal
    ro_sess = StudySession(
        workspace_id=test_workspace.id, title="Live RO", status="active", active_mode="free", context={"write_mode": "readonly"}
    )
    db_session.add(ro_sess)
    await db_session.commit()

    stale_ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=ro_sess.id,
        is_owner=True,
        session_write_mode="normal",
        paired_devices=("1",),
        online_devices=("1",),
        device_capabilities=frozenset({"docker"}),
    )
    sbx_ro = await sandbox_run_tool(db_session, stale_ctx, SandboxRunArgs(code="print(1)"))
    assert sbx_ro["ok"] is False and sbx_ro["error_code"] == "SESSION_READONLY"

    res_ro = await propose_resource_change_tool(
        db_session, stale_ctx, ProposeResourceChangeArgs(kind="plan_task", op="create", params={"title": "blocked"})
    )
    assert res_ro["ok"] is False and res_ro["error_code"] == "SESSION_READONLY"

    # Sandbox validation rejects dropped command/repo and >16 files upfront
    assert _validate_sandbox_spec(SandboxRunArgs(command=["pytest", "t.py"])) is not None
    assert _validate_sandbox_spec(SandboxRunArgs(repo="myrepo", code="print(1)")) is not None
    assert _validate_sandbox_spec(SandboxRunArgs(code="print(1)", files={f"f{i}.py": "x=1" for i in range(17)})) is not None

    # Demo workspace blocks non-generic HITL committer even if is_demo=False arg omitted
    demo_ws = Workspace(slug=f"demo-{uuid4().hex[:8]}", name="Demo WS", is_demo=True)
    db_session.add(demo_ws)
    await db_session.flush()
    inv = ToolInvocation(
        workspace_id=demo_ws.id,
        tool_name="sandbox_run",
        tool_call_id="tc_demo_sbx",
        idempotency_key=f"demo-{uuid4().hex}",
        arguments_json={"code": "print(1)"},
        summary_json={"title": "sbx", "risk_tier": "T2"},
        status=ToolInvocation.STATUS_PENDING,
    )
    db_session.add(inv)
    await db_session.commit()
    with pytest.raises(HTTPException) as demo_exc:
        await approve_tool_invocation(db_session, demo_ws.id, inv.id, channel="web")
    assert demo_exc.value.status_code == 403

    # Terminal HITL conflict must not overwrite can_approve=False back to True
    from app.ai.harness.policy.decisions import PolicyDecision

    done_inv = ToolInvocation(
        workspace_id=test_workspace.id,
        tool_name="propose_resource_change",
        tool_call_id="tc_term_1",
        idempotency_key=f"term-{uuid4().hex}",
        arguments_json={"kind": "memory", "op": "create"},
        summary_json={"title": "m"},
        status=ToolInvocation.STATUS_REJECTED,
    )
    db_session.add(done_inv)
    await db_session.commit()
    monkeypatch.setattr("app.ai.harness.tools.generic.errors.compute_generic_idem_key", lambda *_a, **_kw: done_inv.idempotency_key)
    dec_hitl = PolicyDecision(kind="hitl", reason_code="T2_HITL", message="approve", risk_tier="T2", can_approve=True)
    res_dup = await persist_policy_proposal(
        db_session,
        ctx=AgentToolContext(workspace_id=test_workspace.id),
        tool_name="propose_resource_change",
        decision=dec_hitl,
        title="m",
        summary="m",
        arguments={"kind": "memory", "op": "create"},
    )
    assert res_dup["_ui_proposal_block"]["can_approve"] is False


@pytest.mark.asyncio
async def test_workflow_tool_honestly_flags_status_failed_without_ok_false(db_session, test_workspace, monkeypatch):
    async def _failing_handler(_s, _c, _a):
        return {"status": "failed", "message": "boom"}

    wf = WorkflowSpec(
        name="synthetic_wf",
        description="test",
        actions={"run": OpSpec(name="run", risk="T0", args_model=SandboxRunArgs, handler=_failing_handler)},
    )
    fake_reg = SimpleNamespace(workflows={"synthetic_wf": wf})
    monkeypatch.setattr("app.ai.harness.tools.generic.workflow_tool.resolve_harness_registry", lambda: fake_reg)
    out = await run_workflow_tool(
        db_session,
        AgentToolContext(workspace_id=test_workspace.id),
        RunWorkflowArgs(workflow="synthetic_wf", action="run", params={"code": "print(1)"}),
    )
    assert out["ok"] is False
    assert out["status"] == "failed"


# ---------------------------------------------------------------------------
# 7. Routing: slash role overrides, underspecified prefix stripping, None guard, vector cache
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_routing_slash_overrides_none_guard_and_vector_cache_safety():
    # parse_prompt_shared(None) must not raise AttributeError
    parsed_none = parse_prompt_shared(None)  # type: ignore[arg-type]
    assert parsed_none["kind"] == "message" and parsed_none["content"] == ""

    # /coach overrides stale selected_role on fallback
    d1 = await route_hybrid_intent("/coach 解释一下 CAP 定理", selected_role="interviewer")
    assert d1.role == "coach"

    # /exam and /resume slash commands survive fallback & override stale selected_role
    d2 = await route_hybrid_intent("/exam 分布式事务原理", selected_role=None)
    assert d2.role == "exam"

    d3 = await route_hybrid_intent("/resume 结合我的项目聊聊亮点", selected_role="interviewer")
    assert d3.role == "resume"

    # /coach prefix stripped before underspecified clarification check
    d4 = await route_hybrid_intent("/coach 帮我弄一下", selected_role="interviewer")
    assert d4.needs_clarification is True
    assert d4.role == "coach"

    # Vector cache rejects truncated responses without poisoning cache & handles NaN safely
    clear_prototype_vector_cache()

    class _TruncatedEmbedder:
        model_id = "test-trunc"
        base_url = "https://emb.example"
        dim = 4

        def embed_documents_sync(self, texts):
            return [[1.0, 0.0, 0.0, 0.0]]  # truncated!

    with pytest.raises(ValueError):
        _prototype_vectors(_TruncatedEmbedder())  # type: ignore[arg-type]
    assert not any("test-trunc" in k for k in _PROTO_VEC_CACHE)

    scored = _score_with_query_vec(
        "hello",
        [1.0, 0.0],
        [(("coach", "explain", None), [[math.nan, math.nan], [1.0, 0.0]])],
    )
    assert scored[0][1] > 0.8


# ---------------------------------------------------------------------------
# 8. Workflow: mock_graph exhausted clarify/stuck cap, multiline /coach exit, F6 quarantine
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_workflow_mock_cap_multiline_coach_exit_and_quarantine_fail_closed(monkeypatch):
    clarify_sem = MockAnswerSemanticSignals(
        is_clarifying_question=True,
        is_stuck_or_asking_hint=False,
        core_mechanism_depth="none",
        tradeoff_awareness="none",
        ready_for_early_advance=False,
    )
    ev = evaluate_mock_turn_signals(
        "请问需要考虑多机房吗？",
        step_index=2,
        step_name="技术问答",
        followup_count=0,
        hints_given=0,
        clarify_count=MAX_STAGE_CLARIFICATIONS,
        semantic_signals=clarify_sem,
    )
    assert ev.transition == "STAGE_CAP_REACHED"

    stuck_sem = MockAnswerSemanticSignals(
        is_clarifying_question=False,
        is_stuck_or_asking_hint=True,
        core_mechanism_depth="none",
        tradeoff_awareness="none",
        ready_for_early_advance=False,
    )
    ev_stuck = evaluate_mock_turn_signals(
        "还是不太会",
        step_index=3,
        step_name="系统设计",
        followup_count=0,
        hints_given=MAX_STAGE_HINTS,
        clarify_count=0,
        semantic_signals=stuck_sem,
    )
    assert ev_stuck.transition == "STAGE_CAP_REACHED"

    # Multiline /coach prompt exits interview/project mode
    assert is_explicit_mode_exit("/coach 帮我解释一下这段代码\ndef foo():\n    return 1") is True

    # F6 RECOVERY_QUARANTINED must propagate fail-closed (never swallowed)
    async def _raise_quarantine(*_a, **_kw):
        raise BudgetPolicyError("RECOVERY_QUARANTINED", status=503, phase="admission")

    monkeypatch.setattr("app.ai.harness.workflow.semantic_signals.run_structured_completion", _raise_quarantine)
    with pytest.raises(BudgetPolicyError) as q1:
        await extract_mock_semantic_signals(
            answer_text="test",
            step_index=2,
            step_name="技术问答",
            llm_config={"provider": "openai", "api_key": "sk-1", "base_url": "https://api.example.com", "model": "m"},
        )
    assert q1.value.code == "RECOVERY_QUARANTINED"

    monkeypatch.setattr("app.ai.harness.workflow.voice_interviewer.run_structured_completion", _raise_quarantine)
    with pytest.raises(BudgetPolicyError) as q2:
        await voice_suggest(
            {"question": "q"},
            AgentAdapter(),
            {"provider": "openai", "api_key": "sk-1", "base_url": "https://api.example.com", "model": "m"},
            BillingScope(1, "voice:test"),
        )
    assert q2.value.code == "RECOVERY_QUARANTINED"


# ---------------------------------------------------------------------------
# 9. Subagent context preservation, cancellation accounting, status overwrite, & loop guards
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_subagent_preserves_device_ctx_and_budget_on_cancel_and_honest_status(db_session, test_workspace, monkeypatch):
    from app import db as app_db

    proj = Project(
        workspace_id=test_workspace.id,
        name="sub-ctx-proj",
        owner="acme",
        repo="sub-ctx-proj",
        repo_url="https://github.com/acme/sub-ctx-proj",
    )
    db_session.add(proj)
    await db_session.commit()

    captured_sub_ctx: list[AgentToolContext] = []

    async def _fake_react_loop(**kwargs):
        captured_sub_ctx.append(kwargs["ctx"])
        raise asyncio.CancelledError

    monkeypatch.setattr("app.ai.harness.loop.react.run_bounded_react_loop", _fake_react_loop)

    async def _caller_with_tool(msgs, tools, tool_choice, round_no):
        return LLMCallResult(
            ok=True,
            content="",
            tool_calls=(ToolCallItem(id="tc1", name="code_list_tree", arguments="{}"),),
            usage={"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
        )

    parent_ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        project_id=proj.id,
        is_owner=True,
        paired_devices=("dev-99",),
        online_devices=("dev-99",),
        device_capabilities=frozenset({"source_disclosure_v1"}),
        session_write_mode="normal",
        web_search_enabled=True,
    )
    parent_tb = TreeBudget(max_tokens=10_000, max_rounds=5, max_tool_calls=10)
    with pytest.raises(asyncio.CancelledError):
        await run_project_deep_dive_subagent(
            session_factory=app_db.SessionLocal,
            ctx=parent_ctx,
            question="trace entry",
            parent_budget=parent_tb,
            llm_caller=_caller_with_tool,
        )
    assert len(captured_sub_ctx) == 1
    assert captured_sub_ctx[0].online_devices == ("dev-99",)
    assert captured_sub_ctx[0].paired_devices == ("dev-99",)
    assert captured_sub_ctx[0].session_write_mode == "readonly"
    assert captured_sub_ctx[0].web_search_enabled is False
    # Parent MUST still be charged for initial_res tokens even though inner loop was cancelled!
    assert parent_tb.used_tokens == 600

    # _exec_deep_dive_project_source must not let **payload clobber status="error" on no_project
    ws_empty = Workspace(slug=f"empty-{uuid4().hex[:8]}", name="Empty WS")
    db_session.add(ws_empty)
    await db_session.commit()
    res_no_proj = await _exec_deep_dive_project_source(
        db_session,
        AgentToolContext(workspace_id=ws_empty.id),
        DeepDiveProjectSourceArgs(question="trace architecture"),
    )
    assert res_no_proj["ok"] is False
    assert res_no_proj["status"] == "error"
    assert res_no_proj["summary_status"] == "no_project"
    assert res_no_proj["error_code"] == "project_not_bound"


def test_budget_guard_notifies_on_step_when_tool_budget_exhausted():
    seen: list[ReActStepRecord] = []
    hit = check_non_visual_dispatch_gates(
        ctx=AgentToolContext(workspace_id=1),
        tc_id="tc_cap",
        tc_name="search_knowledge",
        tc_arguments="{}",
        tc_sig=("search_knowledge", "{}"),
        seen_tool_signatures=set(),
        non_visual_tool_calls_executed=12,
        tool_name_counts={},
        readonly_violation_seen=False,
        batch_size=1,
        budget=BoundedReActBudget(max_tool_calls=12),
        registry={},
        tool_wire_msgs=[],
        steps=[],
        step_observations=[],
        round_no=1,
        on_step=seen.append,
    )
    assert hit == "budget"
    assert len(seen) == 1 and seen[0].error_code == "tool_call_budget_exhausted"


@pytest.mark.asyncio
async def test_turn_runner_handles_none_http_status_and_react_salvaged_stop_reason():
    saved_events: list[tuple[str, dict[str, Any]]] = []

    async def _save(stage, **kw):
        saved_events.append((stage, kw))

    async def _fail(*_a, **_kw):
        return None

    cand = SimpleNamespace(
        tier="flash",
        identity="id1",
        config={"provider": "openai", "model": "m1", "api_key": "k", "base_url": "https://api.example.com"},
        capabilities=frozenset(),
        context=32000,
        output_tokens=2000,
    )

    class _Ports:
        async def resolve_llm_config(self, *_a, **_kw):
            return {"provider": "openai", "model": "m1"}

        async def resolve_runtime_prefs(self, *_a, **_kw):
            return {}

        def create_llm_adapter(self):
            return object()

        def build_tool_session_factory(self):
            return None

    # 1. error={"kind": "http", "status": None} must NOT crash with TypeError
    async def _err_stream(*_a, **_kw):
        return LLMCallResult(ok=False, error={"kind": "http", "status": None}), []

    hooks_err = TurnDomainHooks(
        tutoring_profiles_fn=lambda *_a: ([cand], {}),
        run_stream_attempt_fn=_err_stream,
        fit_messages_fn=lambda *_a, **_kw: [{"role": "user", "content": "hi"}],
    )
    turn_err = {
        "mode": "fast", "intent": SimpleNamespace(specialties=frozenset()), "artifact": None,
        "question": "hi", "sources": [], "prior": None, "coach": {}, "request_data": {},
        "proactive_diagram": False, "message_id": 1, "attempt": 1, "instruction": "sys",
        "submitted_at": 0.0, "row": SimpleNamespace(id=1, workspace_id=1),
    }
    trace_err: dict[str, Any] = {"latency": {}, "preferred_tier": "flash", "reason": "", "calls": []}
    stop_err = await run_turn(
        turn_err,
        SimpleNamespace(study_output_budget=2000, study_relay_same_upstream=False, study_attempt_timeout_seconds=30, study_first_content_timeout_seconds=10),
        999999999.0,
        trace_err,
        _save,
        _fail,
        "zh-CN",
        ports=_Ports(),  # type: ignore[arg-type]
        hooks=hooks_err,
    )
    assert stop_err == TurnStopReason.UPSTREAM_ERROR

    # 2. ReAct final_result with salvaged_truncation classifies as STREAM_SALVAGED
    async def _tool_stream(*_a, **_kw):
        return LLMCallResult(ok=True, content="", tool_calls=(ToolCallItem(id="t1", name="search_knowledge", arguments="{}"),)), []

    async def _salvaged_react(**_kw):
        outcome = BoundedReActOutcome(
            final_result=LLMCallResult(ok=True, content="salvaged answer", finish_reason="length", meta={"salvaged_truncation": True}),
            final_text="salvaged answer",
            rounds_used=1,
            tool_calls_executed=1,
            total_tokens_used=200,
            stop_reason="completed",
        )
        return outcome, [], [], [], "salvaged answer"

    hooks_sal = TurnDomainHooks(
        tutoring_profiles_fn=lambda *_a: ([cand], {}),
        run_stream_attempt_fn=_tool_stream,
        execute_react_turn_fn=_salvaged_react,
        fit_messages_fn=lambda *_a, **_kw: [{"role": "user", "content": "hi"}],
    )
    turn_sal = {**turn_err, "coach": {}}
    trace_sal: dict[str, Any] = {"latency": {}, "preferred_tier": "flash", "reason": "", "calls": []}
    stop_sal = await run_turn(
        turn_sal,
        SimpleNamespace(study_output_budget=2000, study_relay_same_upstream=False, study_attempt_timeout_seconds=30, study_first_content_timeout_seconds=10),
        999999999.0,
        trace_sal,
        _save,
        _fail,
        "zh-CN",
        ports=_Ports(),  # type: ignore[arg-type]
        hooks=hooks_sal,
    )
    assert stop_sal == TurnStopReason.STREAM_SALVAGED


# ---------------------------------------------------------------------------
# 13. Exec & HITL review hardening: demo/readonly_exec/casefold/test_cases/fail-closed owner/docker
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_exec_tools_and_hitl_fail_closed_hardening(db_session, test_workspace):
    import asyncio

    from app.ai.harness.tools.generic.exec_tools import (
        RunReadonlyCommandArgs,
        SandboxRunArgs,
        _validate_sandbox_spec,
        run_readonly_command_tool,
        sandbox_run_tool,
    )
    from app.ai.harness.tools.generic.search_tool import _http_request_json

    # 1. run_readonly_command denies demo workspaces explicitly & denies missing readonly_exec capability
    demo_ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        is_demo=True,
        paired_devices=("42",),
        online_devices=("42",),
        device_capabilities=frozenset({"readonly_exec"}),
    )
    demo_res = await run_readonly_command_tool(
        db_session, demo_ctx, RunReadonlyCommandArgs(repo="myrepo", argv=["git", "log", "-n", "1"])
    )
    assert demo_res["ok"] is False and demo_res["error_code"] == "DEMO_READ_ONLY"

    no_cap_ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        paired_devices=("42",),
        online_devices=("42",),
        device_capabilities=frozenset({"docker"}),  # missing readonly_exec!
    )
    no_cap_res = await run_readonly_command_tool(
        db_session, no_cap_ctx, RunReadonlyCommandArgs(repo="myrepo", argv=["git", "log", "-n", "1"])
    )
    assert no_cap_res["ok"] is False and no_cap_res["error_code"] == "DEVICE_CAPABILITY_REQUIRED"

    # 2. _validate_sandbox_spec casefolds reserved filenames & bounds serialized test_cases bytes
    assert _validate_sandbox_spec(SandboxRunArgs(code="print(1)", files={"RUNNER.PY": "x"})) is not None
    assert _validate_sandbox_spec(SandboxRunArgs(code="print(1)", files={"Payload.JSON": "{}"})) is not None
    assert _validate_sandbox_spec(
        SandboxRunArgs(code="print(1)", test_cases=[{"blob": "x" * 70_000}])
    ) is not None

    # 3. _http_request_json enforces hard asyncio.wait_for timeout even on hung transports
    class _HangingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(5.0)
            return httpx.Response(200, json={})

    ok_to, st_to, _, detail_to = await _http_request_json(
        "GET", "https://api.github.com/search/repositories?q=x", headers={}, timeout=0.15, transport=_HangingTransport()
    )
    assert ok_to is False and st_to == 0 and "TimeoutError" in detail_to

    # 4. approve_tool_invocation: is_owner=None fails closed on owner-only proposal,
    #    mixed-case READONLY fails closed, and sandbox_run re-checks docker capability
    owner_inv = ToolInvocation(
        workspace_id=test_workspace.id,
        tool_call_id="tc_owner_fc",
        tool_name="synthetic_owner_tool",
        side_effect_level="PROPOSAL_WRITE",
        idempotency_key="idem_owner_fc_01",
        status=ToolInvocation.STATUS_PENDING,
        arguments_json={},
        summary_json={"required_role": "owner"},
        revision=1,
    )
    db_session.add(owner_inv)
    await db_session.flush()
    with pytest.raises(HTTPException) as own_none:
        await approve_tool_invocation(db_session, test_workspace.id, owner_inv.id, channel="web", is_owner=None)
    assert own_none.value.status_code == 403

    with pytest.raises(HTTPException) as ro_case:
        await approve_tool_invocation(
            db_session, test_workspace.id, owner_inv.id, channel="web", is_owner=True, session_write_mode="READONLY"
        )
    assert ro_case.value.status_code == 403
    assert ro_case.value.detail["code"] == "SESSION_READONLY"

    # sandbox_run proposal approved when workspace has NO paired docker device -> 403 DEVICE_CAPABILITY_REQUIRED
    sess = StudySession(workspace_id=test_workspace.id, title="Sbx Reeval", context={})
    db_session.add(sess)
    await db_session.flush()
    sbx_prop = await sandbox_run_tool(
        db_session,
        AgentToolContext(
            workspace_id=test_workspace.id,
            session_id=sess.id,
            channel="web",
            paired_devices=("99",),
            online_devices=("99",),
            device_capabilities=frozenset({"docker"}),
        ),
        SandboxRunArgs(code="print(1)"),
    )
    assert sbx_prop["ok"] is True
    sbx_inv_id = sbx_prop["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()
    with pytest.raises(HTTPException) as no_docker_exc:
        await approve_tool_invocation(db_session, test_workspace.id, sbx_inv_id, channel="web")
    assert no_docker_exc.value.status_code == 403
    assert no_docker_exc.value.detail["code"] == "DEVICE_CAPABILITY_REQUIRED"

    # 5. sandbox_run(queue_if_offline=True) with offline paired docker device MUST NOT bypass SESSION_READONLY
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from app.models.device import Device

    offline_dev = Device(
        workspace_id=test_workspace.id,
        name="offline-docker-dev",
        token_prefix=f"ib_dev_{uuid4().hex[:8]}",
        token_hash=uuid4().hex * 2,
        scopes_json=["tasks:poll"],
        capabilities_json=["docker", "readonly_exec"],
        repos_json=[],
        last_seen_at=datetime.now(timezone.utc) - timedelta(hours=2),
    )
    db_session.add(offline_dev)
    await db_session.flush()
    sbx_q_prop = await sandbox_run_tool(
        db_session,
        AgentToolContext(
            workspace_id=test_workspace.id,
            session_id=sess.id,
            channel="web",
            paired_devices=(str(offline_dev.id),),
            online_devices=(str(offline_dev.id),),
            device_capabilities=frozenset({"docker"}),
        ),
        SandboxRunArgs(code="print(2)", queue_if_offline=True),
    )
    assert sbx_q_prop["ok"] is True
    sbx_q_inv_id = sbx_q_prop["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()
    with pytest.raises(HTTPException) as offline_ro_exc:
        await approve_tool_invocation(
            db_session,
            test_workspace.id,
            sbx_q_inv_id,
            channel="web",
            session_write_mode="readonly",
        )
    assert offline_ro_exc.value.status_code == 403
    assert offline_ro_exc.value.detail["code"] == "SESSION_READONLY"
