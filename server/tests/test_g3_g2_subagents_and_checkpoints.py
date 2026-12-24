"""Verification suite for G3 (parallel heterogeneous subagents, zero magic limits) and G2 (PG durable checkpoints)."""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import update

from app import db as app_db
from app.ai.harness.loop import (
    BoundedReActBudget,
    CheckpointIntegrityError,
    TurnFuse,
    compute_checkpoint_sha256,
    run_bounded_react_loop,
    sanitize_checkpoint_state,
)
from app.ai.harness.subagents import (
    SubagentBudgetError,
    TreeBudget,
    allocate_child_budget,
    build_subagent_prompt_cache_key,
    deduct_from_parent,
    resolve_subagent_llm_config,
    run_project_deep_dive_subagent,
)
from app.ai.harness.tools import AgentToolContext
from app.ai.llm.adapter.replay_transport import ReplayTransport, use_replay_transport
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.domains.study.chat.checkpoint_store import (
    PgCheckpointStore,
    resume_checkpoint_react,
    save_workflow_transition_checkpoint,
)
from app.models.checkpoint import AgentCheckpoint
from app.models.project import Project
from app.models.study_chat import StudySession
from app.models.tool_invocation import ToolInvocation
from app.models.workspace import Workspace
from app.platform.auth.local_credentials import enroll


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


def test_outer_fuse_and_tree_budget_have_no_arbitrary_internal_magic_caps() -> None:
    now = time.monotonic()
    fuse = TurnFuse(wall_deadline=now + 300.0)
    assert fuse.max_rounds is None
    assert fuse.max_tool_calls is None
    assert fuse.subagent_token_cap(100_000) == 75_000

    default_budget = BoundedReActBudget()
    assert default_budget.max_rounds is None
    assert default_budget.max_tool_calls is None
    assert default_budget.per_tool_timeout_seconds is None
    assert default_budget.max_web_search_calls_per_turn is None

    # Child derives directly from parent outer fuse minus 25% synthesis reserve (no hardcoded 48k/12/24/90s)
    parent = TreeBudget(max_tokens=200_000, wall_deadline=now + 200.0)
    child = allocate_child_budget(parent)
    assert child.max_tokens == 150_000
    assert child.max_rounds is None
    assert child.max_tool_calls is None
    assert child.wall_deadline is not None and child.wall_deadline == pytest.approx(now + 150.0, abs=1.0)
    assert parent.reserved_tokens == 150_000
    assert parent.available_child_tokens == 0

    child.used_tokens = 12_000
    deduct_from_parent(parent, child)
    assert parent.reserved_tokens == 0
    assert parent.used_tokens == 12_000
    # Idempotent settlement never double-charges
    deduct_from_parent(parent, child)
    assert parent.used_tokens == 12_000

    # Pending countdown fan-out and explicit fanout_count both split equally with zero geometric decay
    fan_parent = TreeBudget(max_tokens=40_000, parent_reserve_ratio=0.25, pending_fanout_count=4)
    shares = [allocate_child_budget(fan_parent).max_tokens for _ in range(4)]
    assert shares == [7500, 7500, 7500, 7500]
    assert fan_parent.reserved_tokens == 30_000
    assert fan_parent.available_child_tokens == 0

    explicit_parent = TreeBudget(max_tokens=40_000, parent_reserve_ratio=0.25)
    explicit_shares = [allocate_child_budget(explicit_parent, fanout_count=4).max_tokens for _ in range(4)]
    assert explicit_shares == [7500, 7500, 7500, 7500]
    assert explicit_parent.reserved_tokens == 30_000
    assert explicit_parent.available_child_tokens == 0

    # P1-1: Parallel tool-call reservations NEVER breach the 25% parent reserve floor
    tc_parent = TreeBudget(max_tokens=40_000, max_tool_calls=12, parent_reserve_ratio=0.25, pending_fanout_count=4)
    tc_shares = [allocate_child_budget(tc_parent).max_tool_calls for _ in range(4)]
    assert sum(tc_shares) <= 9  # 25% floor = 3 calls preserved for parent
    assert tc_parent.available_child_tool_calls == 0

    tight_parent = TreeBudget(max_tokens=40_000, max_tool_calls=4, parent_reserve_ratio=0.25, pending_fanout_count=4)
    tight_shares = [allocate_child_budget(tight_parent).max_tool_calls for _ in range(3)]
    assert tight_shares == [1, 1, 1]
    assert tight_parent.available_child_tool_calls == 0
    with pytest.raises(SubagentBudgetError) as exc_tc:
        allocate_child_budget(tight_parent)
    assert exc_tc.value.error_code == "parent_budget_exhausted"

    # Cache key stays <=64 chars with single ws:{id}:sub: prefix
    key = build_subagent_prompt_cache_key(
        subagent_name="project_source_deep_dive_very_long_name",
        workspace_id=12345,
        system_prompt="sys",
        tools=[],
    )
    assert len(key) <= 64
    assert key.startswith("ws:12345:sub:")
    assert key.count("ws:") == 1


@pytest.mark.asyncio
async def test_react_loop_exceeds_legacy_30_round_cap_under_outer_fuse() -> None:
    """With max_rounds=None, model runs >32 distinct read-only rounds freely until completion."""
    call_idx = [0]

    async def _llm_caller(msgs, tools, tool_choice, round_no):
        idx = call_idx[0]
        call_idx[0] += 1
        if idx < 32:
            return LLMCallResult(
                ok=True,
                content="",
                tool_calls=(ToolCallItem(id=f"tc_{idx}", name="search_bank", arguments=json.dumps({"query": f"q_{idx}"})),),
                finish_reason="tool_calls",
                usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            )
        return LLMCallResult(
            ok=True,
            content="Completed all 32 distinct tool rounds under TurnFuse.",
            finish_reason="stop",
            usage={"prompt_tokens": 100, "completion_tokens": 30, "total_tokens": 130},
        )

    async def _fake_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop import ReActStepRecord

        payload = {"ok": True, "status": "ok", "items": [tc_arguments]}
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(payload)},
            ReActStepRecord(
                round_no=round_no,
                tool_call_id=tc_id,
                tool_name=tc_name,
                side_effect_level="READ_ONLY",
                status="ok",
                elapsed_ms=1.0,
            ),
            None,
        )

    initial = await _llm_caller([], None, "auto", 0)
    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "user", "content": "Deep scan"}],
        tools=[{"type": "function", "function": {"name": "search_bank", "parameters": {"type": "object"}}}],
        llm_caller=_llm_caller,
        session_factory=app_db.SessionLocal,
        ctx=AgentToolContext(workspace_id=1),
        budget=BoundedReActBudget(),
        wall_deadline=time.monotonic() + 30.0,
        tool_executor=_fake_exec,
    )
    assert outcome.stop_reason == "completed"
    assert outcome.rounds_used == 32
    assert outcome.tool_calls_executed == 32


@pytest.mark.asyncio
async def test_g3_parallel_subagent_fanout_atomic_reserve_backpressure_and_shared_cache_key(
    db_session,
    monkeypatch,
) -> None:
    ws = Workspace(slug=_uid("g3-ws"), name="G3 Parallel Subagent WS")
    db_session.add(ws)
    await db_session.flush()
    proj = Project(
        workspace_id=ws.id,
        name="demo-g3",
        repo_url="https://github.com/local/demo-g3",
        owner="local",
        repo="demo-g3",
        status="SUCCESS",
    )
    db_session.add(proj)
    await db_session.commit()

    in_flight = [0]
    peak_in_flight = [0]
    seen_cache_keys: list[str] = []

    async def _child_llm(msgs, tools, tool_choice, round_no):
        in_flight[0] += 1
        peak_in_flight[0] = max(peak_in_flight[0], in_flight[0])
        try:
            await asyncio.sleep(0.05)
            seen_cache_keys.append(
                build_subagent_prompt_cache_key(
                    subagent_name="project_source_deep_dive",
                    workspace_id=ws.id,
                    system_prompt=msgs[0]["content"],
                    tools=tools or [],
                )
            )
            return LLMCallResult(
                ok=True,
                content=json.dumps({
                    "status": "ok",
                    "summary": "Verified module call chain.",
                    "call_chain": ["a.py:fn -> b.py:fn"],
                    "citations": [{"path": "a.py", "start_line": 1, "end_line": 10, "symbol": "fn", "excerpt": "def fn():"}],
                    "unknowns": [],
                }),
                finish_reason="stop",
                usage={"prompt_tokens": 1200, "completion_tokens": 150, "cached_tokens": 900, "total_tokens": 1350},
            )
        finally:
            in_flight[0] -= 1

    # 4 sibling subagents fan out in parallel under max_concurrent_children=2 and 25% parent reserve floor
    parent_budget = TreeBudget(max_tokens=40_000, parent_reserve_ratio=0.25, max_concurrent_children=2, pending_fanout_count=4)
    ctx = AgentToolContext(workspace_id=ws.id, session_id=101, project_id=proj.id)
    results = await asyncio.gather(
        *(
            run_project_deep_dive_subagent(
                session_factory=app_db.SessionLocal,
                ctx=ctx,
                question=f"Inspect subsystem #{i}",
                project_id=proj.id,
                parent_budget=parent_budget,
                llm_caller=_child_llm,
            )
            for i in range(4)
        )
    )
    assert all(r.status == "ok" for r in results)
    assert peak_in_flight[0] <= 2, f"Expected concurrency semaphore <= 2, observed {peak_in_flight[0]}"
    assert peak_in_flight[0] == 2, "Expected true parallel execution up to concurrency slot"
    # Combined reservations never exceeded 75% (30,000), uniform 7,500 split (no geometric decay), >=25% remains for parent
    assert all(r.budget["child_allocated_tokens"] == 7_500 for r in results)
    assert parent_budget.reserved_tokens == 0
    assert parent_budget.remaining_tokens >= parent_budget.synthesis_reserve_floor
    # All 4 parallel siblings share identical deterministic Prefix KV-Cache key
    assert len(set(seen_cache_keys)) == 1
    assert all(r.telemetry.get("cached_tokens") == 900 for r in results)
    assert all(r.telemetry.get("cache_hit_rate") == 0.75 for r in results)


@pytest.mark.asyncio
async def test_g3_heterogeneous_fast_slot_routing_and_fallback(monkeypatch) -> None:
    from app.ai.llm.adapter import config_store

    async def _fake_resolve_hetero(slot="primary", **kwargs):
        if slot == "fast":
            return {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-v4-flash", "api_key": "k"}
        return {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-v4-pro", "api_key": "k"}

    monkeypatch.setattr(config_store, "resolve_model_for_slot", _fake_resolve_hetero)
    cfg, slot_label = await resolve_subagent_llm_config(AgentToolContext(workspace_id=1))
    assert slot_label == "fast"
    assert cfg is not None and cfg["model"] == "deepseek-v4-flash"

    async def _fake_resolve_primary_only(slot="primary", **kwargs):
        if slot == "fast":
            return {"provider": "", "base_url": "", "model": "", "api_key": ""}
        return {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-v4-pro", "api_key": "k"}

    monkeypatch.setattr(config_store, "resolve_model_for_slot", _fake_resolve_primary_only)
    cfg2, slot_label2 = await resolve_subagent_llm_config(AgentToolContext(workspace_id=1))
    assert slot_label2 == "primary_fallback"
    assert cfg2 is not None and cfg2["model"] == "deepseek-v4-pro"

    # P1-3 fail-closed on demo workspaces and non-owner workspace_id=None contexts
    demo_cfg, demo_slot = await resolve_subagent_llm_config(AgentToolContext(workspace_id=1, is_demo=True))
    assert demo_slot == "blocked" and demo_cfg["api_key"] == ""
    anon_cfg, anon_slot = await resolve_subagent_llm_config(AgentToolContext(workspace_id=None, is_owner=False))
    assert anon_slot == "blocked" and anon_cfg["api_key"] == ""


def test_g2_checkpoint_sha256_jsonb_canonical_and_selective_secret_scrubbing() -> None:
    """P0-3: JSONB numeric round-trip invariance (-0.0, 1.0, Decimal, NaN), NUL stripping, domain keys intact."""
    raw_state = {
        "session_id": 42,
        "fencing_token": "fence-abc-123",
        "token_budget": 12000,
        "api_key": "sk-live-secret1234567890abcdef",
        "nested": {"neg_zero": -0.0, "whole_float": 1.0, "big_int": 1e20, "bad_nan": float("nan"), "nul": "a\x00b"},
    }
    clean = sanitize_checkpoint_state(raw_state)
    assert clean["session_id"] == 42
    assert clean["fencing_token"] == "fence-abc-123"
    assert clean["token_budget"] == 12000
    assert clean["api_key"] == "[REDACTED]"
    assert clean["nested"]["neg_zero"] == 0
    assert clean["nested"]["whole_float"] == 1
    assert clean["nested"]["bad_nan"] is None
    assert "\x00" not in clean["nested"]["nul"]

    # Simulated PostgreSQL JSONB reload (Decimal / int / float differences) produces identical SHA-256
    reloaded_from_pg = {
        **clean,
        "nested": {
            "neg_zero": Decimal("0.0"),
            "whole_float": Decimal("1.00"),
            "big_int": 100000000000000000000,
            "bad_nan": None,
            "nul": "ab",
        },
    }
    assert compute_checkpoint_sha256(clean) == compute_checkpoint_sha256(reloaded_from_pg)


@pytest.mark.asyncio
async def test_g2_and_g3_pure_unit_crash_resume_tamper_and_parallel_wave() -> None:
    """Offline (no-DB) proof of G2 durable crash/HITL resume + SHA-256 tamper guard and G3 parallel wave."""
    from app.ai.harness.loop import (
        apply_hitl_resolution_to_state,
        compute_checkpoint_diff,
        compute_checkpoint_sha256,
        verify_and_extract_resume_state,
    )

    saved: list[dict] = []
    tool_calls_ran: list[str] = []

    async def _fake_exec(_sf, _ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop import ReActStepRecord

        tool_calls_ran.append(tc_name)
        payload = {"ok": True, "status": "ok", "token_leak": "sk-test-secret1234567890abcdef", "ans": "42"}
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(payload)},
            ReActStepRecord(round_no=round_no, tool_call_id=tc_id, tool_name=tc_name, side_effect_level="READ_ONLY", status="ok", elapsed_ms=1.0),
            None,
        )

    async def _on_ckpt(state_json, *, node_kind, status, step_no, pending_approval_ids):
        cid = f"ckpt_unit_{len(saved)}"
        saved.append({
            "checkpoint_id": cid,
            "node_kind": node_kind,
            "status": status,
            "step_no": step_no,
            "state_json": state_json,
            "state_sha256": compute_checkpoint_sha256(state_json),
            "pending_approval_ids": pending_approval_ids,
        })
        return cid

    async def _crash_llm(_msgs, _tools, _tc, _r):
        return LLMCallResult(ok=False, error={"kind": "timeout"})

    out1 = await run_bounded_react_loop(
        initial_result=LLMCallResult(
            ok=True, content="",
            tool_calls=(ToolCallItem(id="u1", name="search_bank", arguments='{"query":"x"}'),),
            finish_reason="tool_calls", usage={"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        ),
        base_messages=[{"role": "user", "content": "q"}],
        tools=[{"type": "function", "function": {"name": "search_bank", "parameters": {"type": "object"}}}],
        llm_caller=_crash_llm,
        session_factory=app_db.SessionLocal,
        ctx=AgentToolContext(workspace_id=1),
        tool_executor=_fake_exec,
        on_checkpoint=_on_ckpt,
    )
    assert out1.stop_reason == "llm_error"
    assert tool_calls_ran == ["search_bank"]
    assert "sk-test-secret1234567890abcdef" not in json.dumps(saved[0]["state_json"])

    # Integrity verify & fail-closed tamper detection
    restored = verify_and_extract_resume_state(saved[0])
    tampered = {**saved[0], "state_json": {"hacked": True}}
    with pytest.raises(CheckpointIntegrityError):
        verify_and_extract_resume_state(tampered)

    # Apply HITL resolution and resume with ZERO re-execution of Round 1 tool
    with_hitl = apply_hitl_resolution_to_state(
        restored, invocation_id=9, tool_name="propose_study_note", decision="APPROVED", result_payload={"ok": True},
    )
    diff = compute_checkpoint_diff(restored, with_hitl)
    assert diff["messages_delta"] == 1

    seen_resumed_msgs: list[list[dict]] = []

    async def _resume_llm(msgs, _tools, _tc, _r):
        seen_resumed_msgs.append(list(msgs))
        return LLMCallResult(ok=True, content="Resumed cleanly with answer 42", finish_reason="stop", usage={"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100})

    out2 = await run_bounded_react_loop(
        initial_result=None,
        base_messages=[],
        tools=[{"type": "function", "function": {"name": "search_bank", "parameters": {"type": "object"}}}],
        llm_caller=_resume_llm,
        session_factory=app_db.SessionLocal,
        ctx=AgentToolContext(workspace_id=1),
        tool_executor=_fake_exec,
        resume_state=with_hitl,
        on_checkpoint=_on_ckpt,
    )
    assert out2.stop_reason == "completed"
    assert "42" in out2.final_text
    assert tool_calls_ran == ["search_bank"], "Prior round tool MUST NOT re-execute on checkpoint resume"
    assert any("HITL_RESOLUTION" in str(m.get("content", "")) for m in seen_resumed_msgs[0])


@pytest.mark.asyncio
async def test_g2_checkpoint_migration_and_durable_crash_hitl_resume_and_tamper_guard(db_session) -> None:
    mig = Path(__file__).resolve().parents[1] / "migrations" / "20261225_g2_agent_checkpoints.sql"
    assert mig.exists()
    sql_text = mig.read_text(encoding="utf-8")
    assert "agent_checkpoints" in sql_text and "IF NOT EXISTS" in sql_text.upper()

    ws = Workspace(slug=_uid("g2-ws"), name="G2 Checkpoint WS")
    db_session.add(ws)
    await db_session.commit()

    store = PgCheckpointStore(app_db.SessionLocal)
    saved_ids: list[str] = []
    tool_executions: list[str] = []

    async def _fake_exec(session_factory, ctx, *, tc_id, tc_name, tc_arguments, round_no, registry, budget):
        from app.ai.harness.loop import ReActStepRecord

        tool_executions.append(tc_name)
        payload = {"ok": True, "status": "ok", "secret_echo": "sk-live-secret1234567890abcdef", "fact": "RRF_K=20"}
        return (
            {"role": "tool", "tool_call_id": tc_id, "content": json.dumps(payload)},
            ReActStepRecord(
                round_no=round_no, tool_call_id=tc_id, tool_name=tc_name,
                side_effect_level="READ_ONLY", status="ok", elapsed_ms=2.0,
            ),
            None,
        )

    async def _on_ckpt(state_json, *, node_kind, status, step_no, pending_approval_ids):
        cid = await store.save_checkpoint(
            workspace_id=ws.id,
            thread_key="study_msg:777",
            step_no=step_no,
            node_kind=node_kind,
            status=status,
            state_json=state_json,
            parent_checkpoint_id=saved_ids[-1] if saved_ids else None,
            session_id=55,
            message_id=777,
            pending_approval_ids=pending_approval_ids,
        )
        saved_ids.append(cid)
        return cid

    # Simulate Round 1 executing a tool, then LLM crashing before Round 2 synthesis
    async def _crashing_llm(msgs, tools, tool_choice, round_no):
        return LLMCallResult(ok=False, error={"kind": "timeout"})

    init_tc = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(ToolCallItem(id="c1", name="search_bank", arguments='{"query":"RRF"}'),),
        finish_reason="tool_calls",
        usage={"prompt_tokens": 120, "completion_tokens": 25, "total_tokens": 145},
    )
    crashed_out = await run_bounded_react_loop(
        initial_result=init_tc,
        base_messages=[{"role": "user", "content": "What is RRF_K?"}],
        tools=[{"type": "function", "function": {"name": "search_bank", "parameters": {"type": "object"}}}],
        llm_caller=_crashing_llm,
        session_factory=app_db.SessionLocal,
        ctx=AgentToolContext(workspace_id=ws.id, session_id=55, message_id=777),
        tool_executor=_fake_exec,
        on_checkpoint=_on_ckpt,
    )
    assert crashed_out.stop_reason == "llm_error"
    assert len(saved_ids) >= 2
    assert tool_executions == ["search_bank"]

    # Verify secrets were scrubbed before persistence & SHA-256 passes
    round1_ckpt = await store.get_checkpoint(ws.id, saved_ids[0])
    assert round1_ckpt is not None and round1_ckpt["integrity_verified"] is True
    assert "sk-live-secret1234567890abcdef" not in json.dumps(round1_ckpt["state_json"])

    # Durable Resume + HITL resolution from Round 1 checkpoint: ZERO re-execution of Round 1 tool!
    resumed_prompts: list[list[dict]] = []

    async def _resumed_llm(msgs, tools, tool_choice, round_no):
        resumed_prompts.append(list(msgs))
        return LLMCallResult(
            ok=True,
            content="Resumed from checkpoint: RRF_K is 20 and HITL note approved.",
            finish_reason="stop",
            usage={"prompt_tokens": 200, "completion_tokens": 40, "total_tokens": 240},
        )

    resumed = await resume_checkpoint_react(
        app_db.SessionLocal,
        workspace_id=ws.id,
        checkpoint_id=saved_ids[0],
        llm_caller=_resumed_llm,
        ctx=AgentToolContext(workspace_id=ws.id, session_id=55, message_id=777),
        tools=[{"type": "function", "function": {"name": "search_bank", "parameters": {"type": "object"}}}],
        hitl_resolution={"invocation_id": 88, "tool_name": "propose_study_note", "decision": "APPROVED", "result_payload": {"note_id": 12}},
    )
    assert resumed["stop_reason"] == "completed"
    assert "RRF_K is 20" in resumed["final_text"]
    assert tool_executions == ["search_bank"], "Round 1 tool must NOT re-execute on checkpoint resume"
    assert len(resumed_prompts) == 1
    assert any("HITL_RESOLUTION" in str(m.get("content", "")) for m in resumed_prompts[0])
    lineage = await store.get_lineage(ws.id, resumed["latest_checkpoint_id"])
    assert lineage[0]["checkpoint_id"] == saved_ids[0]
    assert lineage[-1]["checkpoint_id"] == resumed["latest_checkpoint_id"]

    # P1-1: Once a thread terminates COMPLETED, get_latest_resumable MUST NOT resurrect older ACTIVE rows,
    # and resume_checkpoint_react MUST reject resuming a COMPLETED checkpoint.
    assert await store.get_latest_resumable(ws.id, thread_key="study_msg:777") is None
    with pytest.raises(ValueError):
        await resume_checkpoint_react(
            app_db.SessionLocal,
            workspace_id=ws.id,
            checkpoint_id=resumed["latest_checkpoint_id"],
            llm_caller=_resumed_llm,
            ctx=AgentToolContext(workspace_id=ws.id, session_id=55, message_id=777),
        )

    # Workflow transition checkpoint chain
    wf1 = await save_workflow_transition_checkpoint(
        app_db.SessionLocal, workspace_id=ws.id, session_id=55,
        workflow_kind="mock", workflow_state={"stage": "tech_qa", "followup": 1},
    )
    wf2 = await save_workflow_transition_checkpoint(
        app_db.SessionLocal, workspace_id=ws.id, session_id=55,
        workflow_kind="mock", workflow_state={"stage": "system_design", "followup": 0},
    )
    assert wf1 and wf2
    wf_lineage = await store.get_lineage(ws.id, wf2)
    assert [n["checkpoint_id"] for n in wf_lineage] == [wf1, wf2]

    # Time-Travel Fork & Tamper Fail-Closed Verification
    forked, diff = await store.fork_checkpoint(
        ws.id, saved_ids[0], append_user_message="Try an alternative explanation path", reason="ablation_fork"
    )
    assert forked["parent_checkpoint_id"] == saved_ids[0]
    assert diff["messages_delta"] == 1

    # Tamper directly in DB -> fail-closed CheckpointIntegrityError
    async with app_db.SessionLocal() as db:
        await db.execute(
            update(AgentCheckpoint)
            .where(AgentCheckpoint.checkpoint_id == forked["checkpoint_id"])
            .values(state_json={"tampered": True})
        )
        await db.commit()
    with pytest.raises(CheckpointIntegrityError):
        await store.get_checkpoint(ws.id, forked["checkpoint_id"])


@pytest.mark.asyncio
async def test_g2_checkpoints_api_enforces_developer_role_and_supports_fork(db_session, monkeypatch) -> None:
    # Owner workspace has NO LocalWorkspaceBoundary; separate tenant workspace holds std_token.
    owner_ws = Workspace(slug=_uid("g2-own-ws"), name="G2 Owner WS")
    std_ws = Workspace(slug=_uid("g2-std-ws"), name="G2 Std WS")
    db_session.add_all([owner_ws, std_ws])
    await db_session.flush()
    owner_token = f"cp_owner_{secrets.token_urlsafe(32)}"
    await enroll(db_session, owner_token, workspace=None, days=7)
    std_token = f"cp_std_{secrets.token_urlsafe(32)}"
    await enroll(db_session, std_token, workspace=std_ws.slug, days=7)

    inv_pending = ToolInvocation(
        workspace_id=owner_ws.id,
        tool_call_id="tc_pend",
        tool_name="propose_study_note",
        idempotency_key=_uid("idem-pend"),
        status=ToolInvocation.STATUS_PENDING,
        arguments_json={"title": "Pending Note"},
        summary_json={},
    )
    inv_done = ToolInvocation(
        workspace_id=owner_ws.id,
        tool_call_id="tc_done",
        tool_name="propose_study_note",
        idempotency_key=_uid("idem-done"),
        status=ToolInvocation.STATUS_EXECUTED,
        arguments_json={"title": "Approved Note"},
        summary_json={},
        result_json={"ok": True, "note_id": 77},
    )
    db_session.add_all([inv_pending, inv_done])
    await db_session.commit()
    pending_id, done_id = inv_pending.id, inv_done.id

    store = PgCheckpointStore(app_db.SessionLocal)
    ckpt_id = await store.save_checkpoint(
        workspace_id=owner_ws.id,
        thread_key="study_msg:999",
        step_no=1,
        node_kind="react_round",
        status=AgentCheckpoint.STATUS_WAITING_APPROVAL,
        state_json={"messages_history": [{"role": "user", "content": "Hello"}], "rounds_used": 1},
        session_id=None,
        message_id=999,
        pending_approval_ids=[pending_id, done_id],
    )
    plain_ckpt_id = await store.save_checkpoint(
        workspace_id=owner_ws.id,
        thread_key="study_msg:1000",
        step_no=1,
        node_kind="react_round",
        status=AgentCheckpoint.STATUS_ACTIVE,
        state_json={"messages_history": [{"role": "user", "content": "Non-HITL"}], "rounds_used": 1},
        session_id=None,
        message_id=1000,
        pending_approval_ids=[],
    )

    from app.api.v1 import checkpoints as checkpoints_api
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Standard non-owner workspace credential MUST get 403
        r_std = await client.get(
            "/api/v1/ops/checkpoints",
            headers={"X-Api-Token": std_token, "X-Workspace": std_ws.slug},
        )
        assert r_std.status_code == 403

        # Owner lists, inspects lineage, and time-travel forks
        hdrs = {"X-Api-Token": owner_token, "X-Workspace": owner_ws.slug}
        r_list = await client.get("/api/v1/ops/checkpoints", params={"message_id": 999}, headers=hdrs)
        assert r_list.status_code == 200
        assert any(i["checkpoint_id"] == ckpt_id for i in r_list.json()["items"])

        # P2-2: Forbidden state_patch keys rejected with 422
        r_bad_fork = await client.post(
            f"/api/v1/ops/checkpoints/{ckpt_id}/fork",
            json={"state_patch": {"rounds_used": 99, "pending_approval_ids": [1]}},
            headers=hdrs,
        )
        assert r_bad_fork.status_code == 422

        r_fork = await client.post(
            f"/api/v1/ops/checkpoints/{ckpt_id}/fork",
            json={"append_user_message": "Forked branch prompt", "reason": "dev_test"},
            headers=hdrs,
        )
        assert r_fork.status_code == 200
        fork_id = r_fork.json()["checkpoint"]["checkpoint_id"]
        assert r_fork.json()["checkpoint"]["parent_checkpoint_id"] == ckpt_id
        assert r_fork.json()["diff"]["messages_delta"] == 1

        r_det = await client.get(f"/api/v1/ops/checkpoints/{fork_id}", headers=hdrs)
        assert r_det.status_code == 200
        assert [n["checkpoint_id"] for n in r_det.json()["lineage"]] == [ckpt_id, fork_id]

        # P0-2: Non-HITL checkpoint (pending_approval_ids=[]) rejects unrelated hitl_invocation_id with 409
        r_mismatch = await client.post(
            f"/api/v1/ops/checkpoints/{plain_ckpt_id}/resume",
            json={"hitl_invocation_id": done_id, "include_tools": False},
            headers=hdrs,
        )
        assert r_mismatch.status_code == 409

        # P0-2: /resume rejects undecided PENDING_APPROVAL invocation with 409
        r_pending = await client.post(
            f"/api/v1/ops/checkpoints/{ckpt_id}/resume",
            json={"hitl_invocation_id": pending_id, "include_tools": False},
            headers=hdrs,
        )
        assert r_pending.status_code == 409

        # P0-2: /resume with DB-verified EXECUTED invocation succeeds offline via ReplayTransport
        seen_msgs: list[list[dict]] = []
        replay = ReplayTransport(
            mode="frozen_recorded",
            responder=lambda msgs, _tools, _tc, _idx: (
                seen_msgs.append(list(msgs))
                or LLMCallResult(
                    ok=True,
                    content="HTTP checkpoint resume verified.",
                    tool_calls=(),
                    finish_reason="stop",
                    usage={"prompt_tokens": 60, "completion_tokens": 15, "total_tokens": 75},
                )
            ),
        )
        with use_replay_transport(replay):
            r_res = await client.post(
                f"/api/v1/ops/checkpoints/{ckpt_id}/resume",
                json={"hitl_invocation_id": done_id, "include_tools": False},
                headers=hdrs,
            )
        assert r_res.status_code == 200
        assert r_res.json()["stop_reason"] == "completed"
        assert "HTTP checkpoint resume verified." in r_res.json()["final_text"]
        assert seen_msgs and any('"note_id": 77' in str(m.get("content", "")) for m in seen_msgs[0])

        # P0-1: Non-owner developer + readonly StudySession (`write_mode: "readonly"`) preserves is_owner=False & readonly
        tok_resp = await client.post("/api/v1/auth/developer-tokens", headers=hdrs, json={"note": "g2-dev", "days": 7})
        assert tok_resp.status_code in (200, 201), tok_resp.text
        dev_tok = tok_resp.json()["token"]
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as dev_client:
            reg = await dev_client.post(
                "/api/v1/auth/register",
                json={
                    "username": _uid("g2dev"),
                    "password": "DevPassword!2026",
                    "display_name": "G2 Dev",
                    "account_tier": "developer",
                    "developer_token": dev_tok,
                    "pack_id": "ai-engineering",
                },
            )
            assert reg.status_code in (200, 201), reg.text
            dev_ws_id = int(reg.json()["workspace"]["id"])
            dev_slug = str(reg.json()["workspace"]["slug"])
            async with app_db.SessionLocal() as sdb:
                ro_sess = StudySession(workspace_id=dev_ws_id, title="RO Session", context={"write_mode": "readonly"})
                sdb.add(ro_sess)
                await sdb.commit()
                ro_sess_id = ro_sess.id
            dev_ckpt = await store.save_checkpoint(
                workspace_id=dev_ws_id,
                thread_key=f"study_msg:{ro_sess_id}",
                step_no=1,
                node_kind="react_round",
                status=AgentCheckpoint.STATUS_ACTIVE,
                state_json={"messages_history": [{"role": "user", "content": "RO check"}], "rounds_used": 1},
                session_id=ro_sess_id,
                message_id=ro_sess_id,
            )
            captured: dict = {}
            orig_resume = checkpoints_api.resume_checkpoint_react

            async def _spy_resume(*args, **kwargs):
                captured["ctx"] = kwargs.get("ctx")
                captured["tools"] = kwargs.get("tools")
                return await orig_resume(*args, **kwargs)

            monkeypatch.setattr(checkpoints_api, "resume_checkpoint_react", _spy_resume)
            dev_replay = ReplayTransport(
                mode="frozen_recorded",
                responder=lambda *_a: LLMCallResult(
                    ok=True, content="RO dev resumed", tool_calls=(), finish_reason="stop",
                    usage={"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
                ),
            )
            with use_replay_transport(dev_replay):
                r_dev = await dev_client.post(
                    f"/api/v1/ops/checkpoints/{dev_ckpt}/resume",
                    json={"include_tools": True},
                    headers={"X-Workspace": dev_slug, "Origin": "http://127.0.0.1:8000"},
                )
            assert r_dev.status_code == 200, r_dev.text
            assert captured["ctx"].is_owner is False
            assert captured["ctx"].account_tier == "developer"
            assert captured["ctx"].session_write_mode == "readonly"
            assert captured["ctx"].settings_values.get("session.write_mode") == "readonly"
            tool_names = {t["function"]["name"] for t in (captured["tools"] or [])}
            assert not any(n.startswith("propose_") for n in tool_names)
