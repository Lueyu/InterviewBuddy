"""R1 黑盒验收测试：多步 ReAct 轨迹持久化、ReplayTransport 离线确定性回放、FrozenToolExecutor、Step-K 分叉与开发者透视台接口。

严格依据 ORIGINAL_REQUEST.md 与 SPEC.md §1 契约编写。
"""
from __future__ import annotations

import asyncio
import json
import secrets
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app import db as app_db
from app.ai.harness.loop.react import run_bounded_react_loop
from app.ai.harness.loop.react_helpers import BoundedReActBudget
from app.ai.harness.loop.replay_executor import FrozenToolExecutor
from app.ai.harness.loop.replay_service import compute_trajectory_diff, fork_trajectory_at_step
from app.ai.harness.loop.trajectory import TrajectoryCapture, persist_trajectory_capture
from app.ai.harness.tools import AgentToolContext, get_agent_tool_registry
from app.ai.llm.adapter.client import AgentAdapter
from app.ai.llm.adapter.replay_transport import (
    ReplayTransport,
    use_replay_transport,
)
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.main import app
from app.models.study_chat import StudySession
from app.models.study_notes import StudyNote, StudyNoteVersion
from app.models.trajectory import AgentTrajectory, AgentTrajectoryStep
from app.models.workspace import Workspace
from app.platform.auth.local_credentials import enroll


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


async def _create_workspace(session) -> Workspace:
    ws = Workspace(slug=_uid("r1-ws"), name="R1 Trajectory Test WS")
    session.add(ws)
    await session.flush()
    return ws


@pytest.mark.asyncio
async def test_r1_migration_file_exists_and_is_idempotent() -> None:
    mig = Path(__file__).resolve().parents[1] / "migrations" / "20261209_r1_trajectories.sql"
    assert mig.exists(), "Expected R1 SQL migration file 20261209_r1_trajectories.sql"
    sql_text = mig.read_text(encoding="utf-8")
    assert "agent_trajectories" in sql_text
    assert "agent_trajectory_steps" in sql_text
    assert "IF NOT EXISTS" in sql_text.upper()


@pytest.mark.asyncio
async def test_r1_replay_transport_offline_short_circuit_and_validation() -> None:
    adapter = AgentAdapter()
    recorded = LLMCallResult(
        ok=True,
        content="Deterministic offline answer",
        tool_calls=(ToolCallItem(id="call_1", name="search_bank", arguments='{"query":"RAG"}'),),
        finish_reason="tool_calls",
        usage={"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165},
    )
    transport = ReplayTransport(
        steps=[
            {
                "step_index": 0,
                "messages": [{"role": "user", "content": "Explain RAG"}],
                "assistant_content": recorded.content,
                "tool_calls": [tc.to_wire() for tc in recorded.tool_calls],
                "finish_reason": recorded.finish_reason,
                "usage": recorded.usage,
            }
        ],
        mode="frozen_recorded",
    )

    # 1. Malformed messages must still fail configuration check even when ReplayTransport is active
    with use_replay_transport(transport):
        bad_res = await adapter.complete(
            [{"role": "invalid_role", "content": "hi"}],
            cfg={},
        )
    assert bad_res.ok is False
    assert bad_res.error == {"kind": "configuration"}

    # 2. Empty LLM credentials ({}) succeed offline in frozen_recorded mode and stream via on_content
    streamed: list[str] = []

    async def _on_chunk(chunk: str) -> None:
        streamed.append(chunk)

    meta_sink: dict = {}
    with use_replay_transport(transport):
        res = await adapter.complete(
            [{"role": "user", "content": "Explain RAG"}],
            cfg={},
            stream=True,
            on_content=_on_chunk,
            meta_sink=meta_sink,
        )

    assert res.ok is True
    assert res.content == "Deterministic offline answer"
    assert len(res.tool_calls) == 1
    assert res.tool_calls[0].name == "search_bank"
    assert "".join(streamed) == "Deterministic offline answer"
    assert res.meta.get("cost_cny") == 0.0
    assert res.meta.get("cost_basis") == "replay_frozen"
    assert res.meta.get("replay_mode") == "frozen_recorded"
    assert res.meta.get("replay_hit") is True
    assert meta_sink.get("cost_basis") == "replay_frozen"

    # 3. ContextVar isolation across concurrent tasks
    t_a = ReplayTransport(
        mode="frozen_recorded",
        responder=lambda *_args: LLMCallResult(ok=True, content="A", finish_reason="stop"),
    )
    t_b = ReplayTransport(
        mode="frozen_recorded",
        responder=lambda *_args: LLMCallResult(ok=True, content="B", finish_reason="stop"),
    )

    async def _run_isolated(tr: ReplayTransport) -> str:
        with use_replay_transport(tr):
            await asyncio.sleep(0.01)
            out = await adapter.complete([{"role": "user", "content": "ping"}], cfg={})
            return out.content or ""

    out_a, out_b = await asyncio.gather(_run_isolated(t_a), _run_isolated(t_b))
    assert (out_a, out_b) == ("A", "B")


@pytest.mark.asyncio
async def test_r1_multistep_and_zero_tool_call_trajectory_persistence_with_redaction(db_session) -> None:
    ws = await _create_workspace(db_session)
    study_session = StudySession(workspace_id=ws.id, title="R1 Study Session")
    db_session.add(study_session)
    await db_session.flush()

    note = StudyNote(workspace_id=ws.id, origin_session_id=study_session.id, title="RAG Architecture Note")
    db_session.add(note)
    await db_session.flush()
    ver = StudyNoteVersion(
        note_id=note.id,
        title=note.title,
        body="Hybrid retrieval uses BM25 + HNSW with secret sk-antigravitysecret1234567890",
        author="user",
        sources=[],
        session_ids=[study_session.id],
        coverage=[],
    )
    db_session.add(ver)
    await db_session.flush()
    note.current_version_id = ver.id
    await db_session.commit()
    ws_id, note_id, session_id = ws.id, note.id, study_session.id

    # Multi-step ReAct capture: Step 0 calls read_note -> Step 1 synthesizes final answer
    secret_header = "sk-live-supersecret9876543210abcd"
    base_messages = [
        {"role": "system", "content": "You are a tutor."},
        {"role": "user", "content": f"Read my note using token {secret_header}"},
    ]
    step0_result = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(ToolCallItem(id="tc_read_1", name="read_note", arguments=json.dumps({"note_id": note_id})),),
        finish_reason="tool_calls",
        usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
    )
    step1_result = LLMCallResult(
        ok=True,
        content="Here is the grounded answer from your note.",
        tool_calls=(),
        finish_reason="stop",
        usage={"prompt_tokens": 180, "completion_tokens": 30, "total_tokens": 210},
    )

    capture = TrajectoryCapture(
        model="deepseek-chat",
        provider="deepseek",
        prompt_bundle_version="v1",
    )
    capture.record_step(
        step_index=0,
        round_no=1,
        messages=base_messages,
        tools=[{"type": "function", "function": {"name": "read_note"}}],
        tool_choice="auto",
        result=step0_result,
        model="deepseek-chat",
        provider="deepseek",
    )

    async def _mock_llm_caller(messages, tools, tool_choice, round_no):
        return step1_result

    outcome = await run_bounded_react_loop(
        initial_result=step0_result,
        base_messages=base_messages,
        tools=[{"type": "function", "function": {"name": "read_note"}}],
        llm_caller=_mock_llm_caller,
        session_factory=app_db.SessionLocal,
        ctx=AgentToolContext(workspace_id=ws_id, session_id=session_id),
        budget=BoundedReActBudget(max_rounds=3, max_tool_calls=4),
        trajectory_capture=capture,
    )
    assert outcome.final_text == "Here is the grounded answer from your note."

    traj = await persist_trajectory_capture(
        db_session,
        capture,
        workspace_id=ws_id,
        session_id=session_id,
        kind="study_chat_react",
        replay_mode="live",
        stop_reason=outcome.stop_reason,
        final_text=outcome.final_text,
        total_tokens=outcome.total_tokens_used,
    )
    await db_session.commit()
    assert traj.total_steps == 2

    steps = (
        await db_session.execute(
            select(AgentTrajectoryStep)
            .where(AgentTrajectoryStep.trajectory_id == traj.id)
            .order_by(AgentTrajectoryStep.step_index.asc())
        )
    ).scalars().all()
    assert len(steps) == 2
    assert steps[0].step_index == 0
    assert len(steps[0].tool_calls) == 1
    assert len(steps[0].tool_observations) == 1
    assert steps[0].tool_observations[0]["tool_call_id"] == "tc_read_1"
    assert steps[0].tool_observations[0]["tool_name"] == "read_note"
    assert steps[1].step_index == 1
    assert steps[1].tool_calls == []
    # Secret redaction enforced on persisted messages & observations
    serialized = json.dumps([steps[0].messages, steps[0].tool_observations], ensure_ascii=False)
    assert secret_header not in serialized
    assert "sk-antigravitysecret1234567890" not in serialized

    # 0-tool-call turn persistence
    zero_capture = TrajectoryCapture(model="deepseek-chat", provider="deepseek")
    zero_capture.record_step(
        step_index=0,
        round_no=1,
        messages=[{"role": "user", "content": "What is attention?"}],
        tools=[],
        tool_choice="none",
        result=LLMCallResult(
            ok=True,
            content="Attention computes weighted values.",
            tool_calls=(),
            finish_reason="stop",
            usage={"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
        ),
        model="deepseek-chat",
        provider="deepseek",
    )
    zero_traj = await persist_trajectory_capture(
        db_session,
        zero_capture,
        workspace_id=ws_id,
        session_id=session_id,
        kind="study_chat_react",
        replay_mode="live",
    )
    await db_session.commit()
    assert zero_traj.total_steps == 1
    zero_steps = (
        await db_session.execute(
            select(AgentTrajectoryStep).where(AgentTrajectoryStep.trajectory_id == zero_traj.id)
        )
    ).scalars().all()
    assert len(zero_steps) == 1
    assert zero_steps[0].tool_calls == []
    assert zero_steps[0].tool_observations == []


@pytest.mark.asyncio
async def test_r1_frozen_tool_executor_policies_and_step_k_fork_diff(db_session) -> None:
    ws = await _create_workspace(db_session)
    parent = AgentTrajectory(
        short_code=_uid("TRJ"),
        workspace_id=ws.id,
        kind="study_chat_react",
        status="COMPLETED",
        model="deepseek-chat",
        provider="deepseek",
        total_steps=2,
        total_tokens=300,
        stop_reason="completed",
        final_text="Parent final answer",
    )
    db_session.add(parent)
    await db_session.flush()

    s0 = AgentTrajectoryStep(
        trajectory_id=parent.id,
        step_index=0,
        round_no=1,
        messages=[
            {"role": "system", "content": "Original system prompt"},
            {"role": "user", "content": "Find RAG notes"},
        ],
        tools=[
            {"type": "function", "function": {"name": "query_resources"}},
            {"type": "function", "function": {"name": "get_resource"}},
            {"type": "function", "function": {"name": "propose_resource_change"}},
        ],
        tool_choice="auto",
        model="deepseek-chat",
        assistant_content="",
        tool_calls=[
            {
                "id": "call_s0",
                "type": "function",
                "name": "query_resources",
                "arguments": '{"kind": "question", "filters": {"query": "RAG"}}',
            }
        ],
        tool_observations=[
            {
                "tool_call_id": "call_s0",
                "tool_name": "query_resources",
                "side_effect_level": "READ_ONLY",
                "status": "ok",
                "error_code": None,
                "truncated": False,
                "elapsed_ms": 42.5,
                "content": json.dumps({"ok": True, "status": "ok", "items": [{"id": 99, "title": "Frozen Hit"}]}),
            }
        ],
        finish_reason="tool_calls",
        usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
    )
    s1 = AgentTrajectoryStep(
        trajectory_id=parent.id,
        step_index=1,
        round_no=2,
        messages=[
            {"role": "system", "content": "Original system prompt"},
            {"role": "user", "content": "Find RAG notes"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_s0",
                        "type": "function",
                        "function": {"name": "query_resources", "arguments": '{"kind": "question", "filters": {"query": "RAG"}}'},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_s0", "content": s0.tool_observations[0]["content"]},
        ],
        tools=s0.tools,
        tool_choice="auto",
        model="deepseek-chat",
        assistant_content="Parent final answer",
        tool_calls=[],
        tool_observations=[],
        finish_reason="stop",
        usage={"prompt_tokens": 140, "completion_tokens": 40, "total_tokens": 180},
    )
    db_session.add_all([s0, s1])
    await db_session.commit()
    parent_id, ws_id, s0_id = parent.id, ws.id, s0.id

    registry = get_agent_tool_registry(include_proposal_tools=True)
    ctx = AgentToolContext(workspace_id=ws_id)
    budget = BoundedReActBudget()

    # 1. FrozenToolExecutor: hit returns elapsed_ms=0.0; miss in frozen_only returns frozen_replay_tool_miss
    executor = FrozenToolExecutor([s0, s1], policy="frozen_only")
    hit_wire, hit_rec, _ = await executor.execute_tool(
        app_db.SessionLocal,
        ctx,
        tc_id="call_s0",
        tc_name="query_resources",
        tc_arguments='{"filters":{"query":"RAG"},"kind":"question"}',  # canonical key/whitespace difference still matches
        round_no=1,
        registry=registry,
        budget=budget,
    )
    assert hit_rec.elapsed_ms == 0.0
    assert "Frozen Hit" in hit_wire["content"]

    miss_wire, miss_rec, _ = await executor.execute_tool(
        app_db.SessionLocal,
        ctx,
        tc_id="call_new",
        tc_name="propose_resource_change",
        tc_arguments='{"kind":"note","op":"propose","params":{"title":"Should not write","body_markdown":"body"}}',
        round_no=2,
        registry=registry,
        budget=budget,
    )
    miss_body = json.loads(miss_wire["content"])
    assert miss_body["ok"] is False
    assert miss_body["error_code"] == "frozen_replay_tool_miss"
    assert miss_rec.error_code == "frozen_replay_tool_miss"

    # frozen_or_readonly still blocks PROPOSAL_WRITE (propose_resource_change / propose_settings_patch) on miss
    ro_executor = FrozenToolExecutor([s0, s1], policy="frozen_or_readonly")
    write_wire, write_rec, _ = await ro_executor.execute_tool(
        app_db.SessionLocal,
        ctx,
        tc_id="call_write",
        tc_name="propose_resource_change",
        tc_arguments='{"kind":"memory","op":"create","params":{"mtype":"Preference","content":"mutate"}}',
        round_no=2,
        registry=registry,
        budget=budget,
    )
    write_body = json.loads(write_wire["content"])
    assert write_body["ok"] is False
    assert write_body["error_code"] == "frozen_replay_write_blocked"
    assert write_rec.error_code == "frozen_replay_write_blocked"

    # 2. Fork at Step K=1 with system_prompt_override and divergent decision
    seen_prompts: list[str] = []

    async def _fork_llm_caller(messages, tools, tool_choice, round_no):
        seen_prompts.append(str(messages[0].get("content", "")))
        return LLMCallResult(
            ok=True,
            content="Forked Step 1 answer with new prompt",
            tool_calls=(),
            finish_reason="stop",
            usage={"prompt_tokens": 90, "completion_tokens": 25, "total_tokens": 115},
        )

    fork_traj, fork_steps, diff = await fork_trajectory_at_step(
        db_session,
        parent_id,
        fork_from_step=1,
        llm_caller=_fork_llm_caller,
        system_prompt_override="New forked system prompt",
        model_override="deepseek-reasoner",
        tool_replay_policy="frozen_only",
        session_factory=app_db.SessionLocal,
    )
    await db_session.commit()

    assert seen_prompts and seen_prompts[0] == "New forked system prompt"
    assert fork_traj.kind == "fork"
    assert fork_traj.parent_trajectory_id == parent_id
    assert fork_traj.fork_from_step == 1
    assert len(fork_steps) == 2
    assert fork_steps[0].replayed_from_step_id == s0_id
    assert fork_steps[1].assistant_content == "Forked Step 1 answer with new prompt"
    assert diff["fork_from_step"] == 1
    assert diff["first_diverged_step"] == 1
    assert diff["final_answer_changed"] is True
    assert diff["steps"][0]["status"] == "inherited"

    # 3. Direct diff contract check
    direct_diff = compute_trajectory_diff([s0, s1], fork_steps, fork_from_step=1)
    assert direct_diff["first_diverged_step"] == 1


@pytest.mark.asyncio
async def test_r1_ops_trajectories_api_owner_auth_replay_and_fork(db_session) -> None:
    ws = await _create_workspace(db_session)
    traj = AgentTrajectory(
        short_code=_uid("TRJ"),
        workspace_id=ws.id,
        kind="study_chat_react",
        status="COMPLETED",
        model="deepseek-chat",
        provider="deepseek",
        total_steps=1,
        total_tokens=80,
        stop_reason="completed",
        final_text="Initial API trajectory answer",
    )
    db_session.add(traj)
    await db_session.flush()
    step0 = AgentTrajectoryStep(
        trajectory_id=traj.id,
        step_index=0,
        round_no=1,
        messages=[{"role": "user", "content": "Explain KV cache"}],
        tools=[],
        tool_choice="none",
        model="deepseek-chat",
        assistant_content="Initial API trajectory answer",
        tool_calls=[],
        tool_observations=[],
        finish_reason="stop",
        usage={"prompt_tokens": 50, "completion_tokens": 30, "total_tokens": 80},
    )
    db_session.add(step0)
    await db_session.commit()
    ws_token = "cp_ws_" + secrets.token_urlsafe(32)
    owner_token = "cp_own_" + secrets.token_urlsafe(32)
    await enroll(db_session, ws_token, workspace=ws.slug)
    await enroll(db_session, owner_token, workspace=None)
    await db_session.commit()
    traj_id = traj.id

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        # Non-owner forbidden (403)
        r_forbidden = await client.get(
            "/api/v1/ops/trajectories",
            headers={"X-Api-Token": ws_token},
        )
        assert r_forbidden.status_code == 403

        # Owner authorized
        r_list = await client.get(
            "/api/v1/ops/trajectories",
            headers={"X-Api-Token": owner_token},
        )
        assert r_list.status_code == 200
        list_data = r_list.json()
        assert any(item["id"] == traj_id for item in list_data["items"])

        r_detail = await client.get(
            f"/api/v1/ops/trajectories/{traj_id}",
            headers={"X-Api-Token": owner_token},
        )
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert len(detail["steps"]) == 1

        r_replay = await client.post(
            f"/api/v1/ops/trajectories/{traj_id}/replay",
            headers={"X-Api-Token": owner_token},
            json={"freeze_tools": True, "replay_mode": "frozen_recorded", "tool_replay_policy": "frozen_only"},
        )
        assert r_replay.status_code == 200
        replay_body = r_replay.json()
        assert replay_body["trajectory"]["parent_trajectory_id"] == traj_id
        assert replay_body["trajectory"]["replay_mode"] == "frozen_recorded"

        # Step-K Fork via HTTP endpoint using isolated ReplayTransport ContextVar responder
        fork_responder_transport = ReplayTransport(
            mode="frozen_recorded",
            responder=lambda msgs, _tools, _tc, _idx: LLMCallResult(
                ok=True,
                content="HTTP forked Step-0 response",
                tool_calls=(),
                finish_reason="stop",
                usage={"prompt_tokens": 45, "completion_tokens": 20, "total_tokens": 65},
            ),
        )
        with use_replay_transport(fork_responder_transport):
            r_fork = await client.post(
                f"/api/v1/ops/trajectories/{traj_id}/fork",
                headers={"X-Api-Token": owner_token},
                json={
                    "fork_from_step": 0,
                    "model_override": "deepseek-reasoner",
                    "system_prompt_override": "Forked HTTP prompt",
                    "freeze_tools": True,
                    "tool_replay_policy": "frozen_only",
                },
            )
        assert r_fork.status_code == 200
        fork_body = r_fork.json()
        assert fork_body["parent"]["id"] == traj_id
        assert fork_body["fork"]["kind"] == "fork"
        assert fork_body["fork"]["parent_trajectory_id"] == traj_id
        assert fork_body["fork"]["fork_from_step"] == 0
        assert fork_body["fork"]["final_text"] == "HTTP forked Step-0 response"
        assert fork_body["diff"]["first_diverged_step"] == 0
        assert fork_body["diff"]["final_answer_changed"] is True
        assert isinstance(fork_body["diff"]["token_delta"], int)
