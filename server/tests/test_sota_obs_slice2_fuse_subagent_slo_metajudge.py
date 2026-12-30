"""Slice 2 SOTA Observability tests: TurnFuse taxonomy, subagent spans, Prometheus, SLO, Judge meta-eval & TTL."""
from __future__ import annotations

import asyncio
import json
import secrets
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.loop.budget_guard import resolve_llm_error_stop_reason
from app.ai.harness.loop.react_helpers import BoundedReActBudget, execute_single_agent_tool
from app.ai.harness.subagents.project_deep_dive import (
    PROJECT_DEEP_DIVE_TOOL_SPEC,
    run_project_deep_dive_subagent,
    use_subagent_llm_caller,
)
from app.ai.harness.subagents.tree_budget import TreeBudget, use_tree_budget
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.ai.rag.context_cache import l1_get_query_embedding, l1_set_query_embedding
from app.ai.rsi.tool_reliability import collect_tool_call_clusters
from app.ai.telemetry.chat_trace import persist_chat_otel_trace
from app.ai.telemetry.trajectory_metrics import classify_stop_reason_bucket
from app.api import rate_limits as gate
from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models import (
    AgentMetric,
    AgentTrajectory,
    AgentTrajectoryStep,
    DecisionRecord,
    Exam,
    MessageFeedback,
    Project,
    RsiEvalJob,
    RsiOnlineEval,
    StudyMessage,
    StudySession,
    SystemDiagnostic,
    TelemetryEvent,
    Trace,
    TraceSpan,
)
from app.platform.db.observability_retention import (
    OBSERVABILITY_TABLES,
    collect_observability_table_stats,
    prune_observability_tables,
)
from app.platform.runtime.failure_signals import FailureCode, record_failure


class _InlineTraceSink:
    def __init__(self, factory: async_sessionmaker):
        self._factory = factory

    def open_session(self):
        return self._factory()


@pytest.mark.asyncio
async def test_slice2_subagent_nested_spans_backpressure_and_wire_hygiene(db_session, test_workspace):
    """Subagent records queue wait, reserve trigger & child steps into nested OTel spans without bloating wire JSON."""
    proj = Project(
        workspace_id=test_workspace.id,
        name="obs-sub-proj",
        owner="lueyu",
        repo="obs-sub-proj",
        branch="main",
        repo_url="https://github.com/lueyu/obs-sub-proj",
    )
    db_session.add(proj)
    await db_session.flush()
    sess = StudySession(workspace_id=test_workspace.id, title="Subagent Obs", context={"project_id": proj.id})
    db_session.add(sess)
    await db_session.flush()
    msg = StudyMessage(session_id=sess.id, request_id=f"req-{secrets.token_hex(4)}", action="explain", role="assistant", content="ok", status="completed")
    db_session.add(msg)
    await db_session.commit()

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=sess.id,
        message_id=msg.id,
        project_id=proj.id,
        is_owner=True,
    )

    call_n = [0]

    async def slow_caller(msgs, tools, tool_choice, round_no):
        call_n[0] += 1
        await asyncio.sleep(0.03)
        if round_no == 0 and call_n[0] == 1:
            return LLMCallResult(
                ok=True,
                content="",
                tool_calls=(ToolCallItem(id="tc-sub-1", name="query_resources", arguments='{"kind":"project"}'),),
                usage={"prompt_tokens": 300, "completion_tokens": 40, "cached_tokens": 180},
                meta={"reported_model": "qwen-flash"},
            )
        return LLMCallResult(
            ok=True,
            content=json.dumps({
                "status": "ok",
                "summary": "Verified call chain across runtime and executor.",
                "call_chain": ["runtime.py:run -> executor.py:step"],
                "citations": [],
                "unknowns": [],
            }),
            usage={"prompt_tokens": 400, "completion_tokens": 80, "cached_tokens": 300},
            meta={"reported_model": "qwen-flash"},
        )

    # 1. Parallel backpressure queue wait (`max_concurrent_children=1`, `pending_fanout_count=2`)
    parent_tb = TreeBudget(max_tokens=100_000, max_concurrent_children=1, pending_fanout_count=2)
    s1, s2 = await asyncio.gather(
        run_project_deep_dive_subagent(
            session_factory=factory, ctx=ctx, question="Inspect module A",
            project_id=proj.id, parent_budget=parent_tb, llm_caller=slow_caller,
        ),
        run_project_deep_dive_subagent(
            session_factory=factory, ctx=ctx, question="Inspect module B",
            project_id=proj.id, parent_budget=parent_tb, llm_caller=slow_caller,
        ),
    )
    assert s1.status == "ok" and s2.status == "ok"
    waits = sorted([s1.telemetry["queue_wait_ms"], s2.telemetry["queue_wait_ms"]])
    assert waits[1] >= 20.0, f"Expected second sibling to wait on concurrency semaphore, got {waits}"
    assert s1._trace_meta is not None
    assert any(st["kind"] == "llm" for st in s1._trace_meta["child_steps"])
    assert any(st["kind"] == "tool" and st["name"] == "query_resources" for st in s1._trace_meta["child_steps"])

    # 2. Parent synthesis reserve rejection sets reserve_triggered=True
    tight_tb = TreeBudget(max_tokens=1000, used_tokens=600, parent_reserve_ratio=0.25)
    s_denied = await run_project_deep_dive_subagent(
        session_factory=factory, ctx=ctx, question="Blocked by reserve",
        project_id=proj.id, parent_budget=tight_tb, llm_caller=slow_caller,
    )
    assert s_denied.status == "error"
    assert s_denied.telemetry["reserve_triggered"] is True
    assert s_denied.telemetry["stop_reason"] == "parent_budget_exhausted"

    # 3. `execute_single_agent_tool` pops `_subagent_trace_meta` out of wire JSON and attaches to ReActStepRecord
    call_n[0] = 0
    fresh_tb = TreeBudget(max_tokens=100_000, max_concurrent_children=2)
    with use_tree_budget(fresh_tb), use_subagent_llm_caller(slow_caller):
        wire_msg, step_rec, _prop = await execute_single_agent_tool(
            factory,
            ctx,
            tc_id="tc-parent-deepdive",
            tc_name="deep_dive_project_source",
            tc_arguments={"question": "Trace execution path", "project_id": proj.id},
            round_no=1,
            registry={"deep_dive_project_source": PROJECT_DEEP_DIVE_TOOL_SPEC},
            budget=BoundedReActBudget(),
        )
    assert "_subagent_trace_meta" not in wire_msg["content"]
    assert step_rec.subagent_meta is not None
    assert step_rec.subagent_meta["subagent"] == "project_source_deep_dive"
    assert len(step_rec.subagent_meta["child_steps"]) >= 2

    # 4. Persist via `persist_chat_otel_trace` and verify nested SUBAGENT_LLM / SUBAGENT_TOOL spans in PG
    trace_dict = {
        "latency": {"finalizing_ms": 250.0},
        "stop_reason": "completed",
        "generation_mode": "llm",
        "context_shrink_retry": {"react_round": 1},
        "prompt_debug": {"call_summary": {"headroom_guard_triggered": True}},
        "calls": [
            {
                "provider": "deepseek",
                "requested_model": "deepseek-chat",
                "reported_model": "deepseek-chat",
                "outcome": "completed",
                "elapsed_ms": 120.0,
                "cost": 0.002,
                "usage": {"prompt_tokens": 500, "completion_tokens": 50, "total_tokens": 550},
            }
        ],
        "agent_react": {
            "rounds_used": 1,
            "tool_calls_executed": 1,
            "total_tokens_used": 550,
            "stop_reason": "completed",
            "obs_masking_count": 2,
            "steps": [
                {
                    "round": 1,
                    "tool": step_rec.tool_name,
                    "tool_target": step_rec.tool_target,
                    "side_effect_level": step_rec.side_effect_level,
                    "status": step_rec.status,
                    "elapsed_ms": step_rec.elapsed_ms,
                    "truncated": False,
                    "error_code": None,
                    "subagent_meta": step_rec.subagent_meta,
                }
            ],
        },
    }
    await persist_chat_otel_trace(
        {"row": sess, "message_id": msg.id, "attempt": 1, "action": "explain", "question": "Trace path", "coach": {}},
        trace_dict,
        status="completed",
        trace_sink=_InlineTraceSink(factory),
    )
    assert trace_dict.get("trace_db_id") is not None

    spans = (
        await db_session.scalars(
            select(TraceSpan).where(TraceSpan.trace_id == trace_dict["trace_db_id"]).order_by(TraceSpan.id.asc())
        )
    ).all()
    root_sp = next(s for s in spans if s.name == "turn.study_chat")
    assert root_sp.detail["context_shrink_triggered"] is True
    assert root_sp.detail["obs_masking_count"] == 2
    assert root_sp.detail["headroom_tool_pruned"] is True
    assert root_sp.detail["turn_stop_reason"] == "completed"

    tool_sp = next(s for s in spans if s.name == "tool.deep_dive_project_source")
    assert isinstance(tool_sp.detail.get("subagent"), dict)
    assert "child_steps" not in tool_sp.detail["subagent"]

    sub_spans = [s for s in spans if s.parent_span_id == tool_sp.otel_span_id]
    assert len(sub_spans) >= 2
    assert any(s.span_kind == "SUBAGENT_LLM" and s.name == "subagent.llm" for s in sub_spans)
    assert any(s.span_kind == "SUBAGENT_TOOL" and s.name == "subagent.tool.query_resources" for s in sub_spans)


@pytest.mark.asyncio
async def test_slice2_ops_summary_slo_trajectory_metajudge_and_prometheus(
    db_session, test_workspace, secrets_key, monkeypatch
):
    """End-to-end check for TurnFuse buckets, tool efficiency, SLO, Judge meta-eval, /ops/health & /metrics."""
    assert classify_stop_reason_bucket("cancelled") == "user_cancelled"
    assert classify_stop_reason_bucket("wall_time_exhausted") == "fuse_wall_timeout"
    assert classify_stop_reason_bucket("stream_idle_timeout") == "fuse_idle_timeout"
    assert classify_stop_reason_bucket("tool_repeat_cap_reached") == "zero_progress_loop"
    assert (
        resolve_llm_error_stop_reason(
            "completed",
            LLMCallResult(ok=False, error={"kind": "timeout"}, meta={"stream_error": "stream_idle_timeout"}),
            wall_deadline=None,
        )
        == "stream_idle_timeout"
    )

    cfg = get_settings()
    owner_token = secrets.token_urlsafe(32)
    monkeypatch.setattr(cfg, "api_token", owner_token)
    await enroll_token(db_session, owner_token)

    # Clear any prior rows left on this shared xdist worker DB so global `/ops/*` counts are deterministic.
    await db_session.execute(DecisionRecord.__table__.update().values(trace_id=None))
    for model_cls in (
        TraceSpan,
        Trace,
        RsiOnlineEval,
        RsiEvalJob,
        MessageFeedback,
        StudyMessage,
        TelemetryEvent,
        Exam,
        AgentMetric,
    ):
        await db_session.execute(model_cls.__table__.delete())
    await db_session.commit()

    sess = StudySession(workspace_id=test_workspace.id, title="Slice2 Ops Check")
    db_session.add(sess)
    await db_session.flush()

    now = datetime.now(timezone.utc)
    # 6 assistant turns:
    # m1: completed + up + judge 4.5 (effective success, judge-human agreed; also has old failed attempt trace)
    # m2: completed + down + judge 4.4 (unsuccessful thumbs down, JUDGE BLINDSPOT)
    # m3: completed + up + judge 2.0 (unsuccessful low judge, JUDGE FALSE ALARM)
    # m4: completed + wall_time_exhausted + unhealed tool error (unsuccessful fuse + unhealed tool)
    # m5: failed (unsuccessful failed_or_interrupted)
    # m6: interrupted (unsuccessful failed_or_interrupted; counts in early_stop_rate_pct denominator)
    m1 = StudyMessage(session_id=sess.id, request_id=f"r1-{secrets.token_hex(3)}", action="explain", role="assistant", content="great", status="completed", created_at=now)
    m2 = StudyMessage(session_id=sess.id, request_id=f"r2-{secrets.token_hex(3)}", action="explain", role="assistant", content="bad", status="completed", created_at=now)
    m3 = StudyMessage(session_id=sess.id, request_id=f"r3-{secrets.token_hex(3)}", action="explain", role="assistant", content="liked", status="completed", created_at=now)
    m4 = StudyMessage(session_id=sess.id, request_id=f"r4-{secrets.token_hex(3)}", action="explain", role="assistant", content="partial", status="completed", created_at=now)
    m5 = StudyMessage(session_id=sess.id, request_id=f"r5-{secrets.token_hex(3)}", action="explain", role="assistant", content="", status="failed", created_at=now)
    m6 = StudyMessage(session_id=sess.id, request_id=f"r6-{secrets.token_hex(3)}", action="explain", role="assistant", content="cut", status="interrupted", created_at=now)
    db_session.add_all([m1, m2, m3, m4, m5, m6])
    await db_session.flush()

    # Traces: m1 has older failed trace (cost 0.01) + newer clean trace (cost 0.02); m4 has cost 0.01 -> total study_chat_cost_cny = 0.04
    t_m1_old = Trace(
        short_code=f"TR-{secrets.token_hex(4)}", workspace_id=test_workspace.id, kind="study_chat",
        title="m1 attempt1", trigger="study_chat", trigger_ref=f"session:{sess.id}:msg:{m1.id}",
        status="FAILED", cost_cny=0.01, started_at=now - timedelta(minutes=2), finished_at=now - timedelta(minutes=2),
    )
    t_m1_new = Trace(
        short_code=f"TR-{secrets.token_hex(4)}", workspace_id=test_workspace.id, kind="study_chat",
        title="m1 attempt2", trigger="study_chat", trigger_ref=f"session:{sess.id}:msg:{m1.id}",
        status="SUCCESS", cost_cny=0.02, started_at=now - timedelta(minutes=1), finished_at=now - timedelta(minutes=1),
    )
    t_m4 = Trace(
        short_code=f"TR-{secrets.token_hex(4)}", workspace_id=test_workspace.id, kind="study_chat",
        title="m4 fuse", trigger="study_chat", trigger_ref=f"session:{sess.id}:msg:{m4.id}",
        status="SUCCESS", cost_cny=0.01, started_at=now, finished_at=now,
    )
    t_cancel = Trace(
        short_code=f"TR-{secrets.token_hex(4)}", workspace_id=test_workspace.id, kind="study_chat",
        title="cancelled turn", trigger="study_chat", trigger_ref="session:0:msg:999999",
        status="FAILED", cost_cny=0.05, started_at=now, finished_at=now,
    )
    t_non_react = Trace(
        short_code=f"TR-{secrets.token_hex(4)}", workspace_id=test_workspace.id, kind="study_chat",
        title="non react salvaged", trigger="study_chat", trigger_ref="session:0:msg:999998",
        status="SUCCESS", cost_cny=0.0, started_at=now, finished_at=now,
    )
    db_session.add_all([t_m1_old, t_m1_new, t_m4, t_cancel, t_non_react])
    await db_session.flush()

    db_session.add_all([
        TraceSpan(
            trace_id=t_m1_old.id, name="turn.study_chat", span_kind="SERVER", status="ERROR",
            duration_ms=100, detail={"react_stop_reason": "wall_time_exhausted"},
        ),
        TraceSpan(
            trace_id=t_m1_new.id, name="turn.study_chat", span_kind="SERVER", status="OK",
            duration_ms=200,
            detail={
                "react_stop_reason": "completed",
                "context_shrink_triggered": False,
                "obs_masking_count": 0,
                "headroom_tool_pruned": False,
            },
        ),
        # Tool call on m1_new: one actionable error, then recovery LLM (waste = 1000-800 + 50 = 250), then healed ok
        TraceSpan(
            trace_id=t_m1_new.id, name="tool.code_read_slices", span_kind="TOOL", status="ERROR",
            duration_ms=120,
            detail={"tool_name": "code_read_slices", "tool_status": "error", "error_code": "INVALID_CODE_PATH", "tool_self_healed": True},
        ),
        TraceSpan(
            trace_id=t_m1_new.id, name="gen_ai.chat · tool_followup", span_kind="LLM", status="OK",
            duration_ms=150,
            detail={"prompt_tokens": 1000, "cached_tokens": 800, "completion_tokens": 50, "total_tokens": 1050},
        ),
        TraceSpan(
            trace_id=t_m1_new.id, name="tool.code_read_slices", span_kind="TOOL", status="OK",
            duration_ms=40,
            detail={"tool_name": "code_read_slices", "tool_status": "ok"},
        ),
        TraceSpan(
            trace_id=t_m1_new.id, name="tool.code_read_slices", span_kind="TOOL", status="OK",
            duration_ms=5,
            detail={"tool_name": "code_read_slices", "tool_status": "duplicate_skipped"},
        ),
        # m4: wall_time_exhausted + unhealed tool error + degraded_no_llm tool + subagent metadata
        TraceSpan(
            trace_id=t_m4.id, name="turn.study_chat", span_kind="SERVER", status="OK",
            duration_ms=500,
            detail={
                "react_stop_reason": "wall_time_exhausted",
                "context_shrink_triggered": True,
                "obs_masking_count": 1,
                "headroom_tool_pruned": True,
            },
        ),
        TraceSpan(
            trace_id=t_m4.id, name="tool.search_knowledge", span_kind="TOOL", status="ERROR",
            duration_ms=300,
            detail={"tool_name": "search_knowledge", "tool_status": "error", "error_code": "TOOL_TIMEOUT", "tool_self_healed": False},
        ),
        TraceSpan(
            trace_id=t_m4.id, name="tool.voice_coach", span_kind="TOOL", status="OK",
            duration_ms=20,
            detail={"tool_name": "voice_coach", "tool_status": "degraded_no_llm", "ok": False},
        ),
        TraceSpan(
            trace_id=t_m4.id, name="tool.deep_dive_project_source", span_kind="TOOL", status="OK",
            duration_ms=400,
            detail={
                "tool_name": "deep_dive_project_source",
                "tool_status": "ok",
                "subagent": {
                    "queue_wait_ms": 45.0,
                    "reserve_triggered": True,
                    "prompt_tokens": 1000,
                    "cached_tokens": 750,
                    "stop_reason": "token_budget_exhausted",
                },
            },
        ),
        # Cancelled turn MUST NOT inflate budget_hit_rate
        TraceSpan(
            trace_id=t_cancel.id, name="turn.study_chat", span_kind="SERVER", status="ERROR",
            duration_ms=50, detail={"react_stop_reason": "cancelled"},
        ),
        # Non-ReAct turn with turn_stop_reason only (`stream_salvaged`) captured in `turn_outcomes`
        TraceSpan(
            trace_id=t_non_react.id, name="turn.study_chat", span_kind="SERVER", status="OK",
            duration_ms=80, detail={"turn_stop_reason": "stream_salvaged"},
        ),
    ])

    # Feedback & Online Judge pairs (production `msg:<id>` format + legacy bare `<id>` compat)
    db_session.add_all([
        MessageFeedback(workspace_id=test_workspace.id, session_id=sess.id, message_id=m1.id, rating="up"),
        MessageFeedback(workspace_id=test_workspace.id, session_id=sess.id, message_id=m2.id, rating="down", reason_tag="inaccurate"),
        MessageFeedback(workspace_id=test_workspace.id, session_id=sess.id, message_id=m3.id, rating="up"),
    ])

    j1 = RsiEvalJob(target_kind="study_chat", target_id=f"msg:{m1.id}", workspace_id=test_workspace.id, status="COMPLETED")
    j2 = RsiEvalJob(target_kind="study_chat", target_id=f"msg:{m2.id}", workspace_id=test_workspace.id, status="COMPLETED")
    j3 = RsiEvalJob(target_kind="study_chat", target_id=str(m3.id), workspace_id=test_workspace.id, status="COMPLETED")
    j_q = RsiEvalJob(
        target_kind="study_chat", target_id="queued-job-s2", workspace_id=test_workspace.id,
        status="QUEUED", created_at=now - timedelta(seconds=90),
    )
    j_eval_q = RsiEvalJob(
        target_kind="study_chat", target_id="eval-queued-job-s2", workspace_id=test_workspace.id,
        status="QUEUED", is_eval=True, created_at=now - timedelta(hours=5),
    )
    db_session.add_all([j1, j2, j3, j_q, j_eval_q])
    await db_session.flush()

    db_session.add_all([
        RsiOnlineEval(
            job_id=j1.id, target_kind="study_chat", target_id=f"msg:{m1.id}", workspace_id=test_workspace.id,
            judge_model="judge-v1", rubric_version="v1", overall_score=4.5,
        ),
        RsiOnlineEval(
            job_id=j2.id, target_kind="study_chat", target_id=f"msg:{m2.id}", workspace_id=test_workspace.id,
            judge_model="judge-v1", rubric_version="v1", overall_score=4.4,
        ),
        RsiOnlineEval(
            job_id=j3.id, target_kind="study_chat", target_id=str(m3.id), workspace_id=test_workspace.id,
            judge_model="judge-v1", rubric_version="v1", overall_score=2.0,
        ),
    ])

    # Implicit feedback (including spoofed unsafe props that MUST be rejected) + positive adoption + exams
    db_session.add_all([
        TelemetryEvent(
            client_id="client_s2_01", event="chat.regenerate",
            props={"experiment_id": 7, "variant": "canary"}, created_at=now,
        ),
        TelemetryEvent(
            client_id="client_s2_02", event="chat.stop_stream",
            props={"experiment_id": "bad;drop", "variant": "evil spaces!"}, created_at=now,
        ),
        TelemetryEvent(
            client_id="client_s2_03", event="chat.quick_reask",
            props={"experiment_id": "\u00b2", "variant": "canary"}, created_at=now,
        ),
        TelemetryEvent(client_id="client_s2_01", event="chat.copy", created_at=now),
        TelemetryEvent(client_id="client_s2_01", event="mock.abandon", created_at=now),
        Exam(workspace_id=test_workspace.id, title="Mock 1", kind=Exam.KIND_DIAGNOSIS, status=Exam.STATUS_COMPLETED, created_at=now),
        Exam(workspace_id=test_workspace.id, title="Mock 2", kind=Exam.KIND_DIAGNOSIS, status=Exam.STATUS_COMPLETED, created_at=now),
        AgentMetric(
            kind="llm", provider="deepseek", model="deepseek-chat",
            duration_ms=200, total_tokens=500, prompt_tokens=400, completion_tokens=100,
            cost_cny=0.04, ok=True, created_at=now,
        ),
    ])
    await db_session.commit()

    # Touch RAG L1 cache & FailureCode so Prometheus gauges are non-zero
    l1_set_query_embedding("text-embed-s2", 4, "slice2 rag cache probe", [0.1, 0.2, 0.3, 0.4])
    assert l1_get_query_embedding("text-embed-s2", 4, "slice2 rag cache probe") is not None
    record_failure(FailureCode.OPS_ENGINE)

    # Tool reliability p95 & duplicate_skipped check
    clusters, tr_summary = await collect_tool_call_clusters(db_session, cutoff=now - timedelta(days=1))
    assert tr_summary["duplicate_skipped_calls"] >= 1
    assert any(c.get("p95_elapsed_ms", 0) >= 120 for c in clusters)

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(gate, "SessionLocal", factory)

    async def override_db():
        async with factory() as s:
            yield s

    monkeypatch.setitem(app.dependency_overrides, get_session, override_db)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        headers = {"X-Api-Token": owner_token}

        # 1. /ops/metrics/summary
        resp = await client.get("/api/v1/ops/metrics/summary?days=14", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()

        traj = data["trajectory"]
        # 4 turn.study_chat spans: 1 completed, 2 wall_time_exhausted, 1 cancelled -> fuse hits = 2/4 = 50.0% (NOT 75%!)
        assert traj["react"]["stop_reason_buckets"]["user_cancelled"] == 1
        assert traj["react"]["stop_reason_buckets"]["fuse_wall_timeout"] == 2
        assert traj["react"]["budget_hit_rate"] == 50.0
        assert traj["turn_outcomes"]["turns"] == 5
        assert traj["turn_outcomes"]["stop_reason_buckets"]["output_truncated"] == 1
        assert traj["tool_efficiency"]["duplicate_calls"] == 1
        assert traj["tool_efficiency"]["estimated_retry_waste_tokens"] == 250
        assert any(t["tool"] == "code_read_slices" and t["p95_ms"] == 120 for t in traj["tools"])
        assert traj["subagents"]["calls"] == 1
        assert traj["subagents"]["avg_queue_wait_ms"] == 45
        assert traj["subagents"]["reserve_trigger_rate"] == 100.0
        assert traj["subagents"]["avg_cache_hit_rate"] == 0.75
        assert traj["context_self_heal"]["context_shrink_count"] == 1
        assert traj["context_self_heal"]["obs_masking_turns"] == 1
        assert traj["context_self_heal"]["headroom_tool_prune_count"] == 1
        assert traj["degradation"]["degraded_no_llm_count"] == 1
        assert traj["degradation"]["degraded_no_llm_rate"] <= 100.0
        assert traj["rag"]["cache"]["l1_query_embed"]["hits"] >= 1

        fb = data["feedback"]
        assert fb["denominators"]["completed_assistant_turns"] == 4
        assert fb["denominators"]["interrupted_assistant_turns"] == 1
        assert fb["denominators"]["exams_in_window"] == 2
        assert fb["implicit_rates_pct"]["regenerate_rate_pct"] == 25.0
        # 1 chat.stop_stream / (4 completed + 1 interrupted) = 20.0%
        assert fb["implicit_rates_pct"]["early_stop_rate_pct"] == 20.0
        assert fb["implicit_rates_pct"]["mock_abandon_rate_pct"] == 50.0
        assert fb["positive_adoption"]["total"] == 1
        assert fb["implicit_by_variant"] == {"exp:7:canary": {"chat.regenerate": 1}}

        slo = data["slo"]
        assert slo["total_turns"] == 6
        assert slo["effective_successful_turns"] == 1
        assert slo["effective_turn_success_rate_pct"] == 16.7
        # 0.01 (m1 attempt1) + 0.02 (m1 attempt2) + 0.01 (m4) = 0.04; t_cancel (unmatched msg 999999) excluded!
        assert slo["study_chat_cost_cny"] == 0.04
        assert slo["cost_per_successful_turn_cny"] == 0.04
        assert slo["failure_breakdown"]["failed_or_interrupted"] == 2
        assert slo["failure_breakdown"]["fuse_or_loop_truncated"] == 1
        assert slo["failure_breakdown"]["unhealed_tool_error"] == 1
        assert slo["failure_breakdown"]["user_thumbs_down"] == 1
        assert slo["failure_breakdown"]["low_judge_score"] == 1

        # 2. /ops/rsi/overview (Judge Meta-Monitoring with production `msg:<id>` + bare `<id>`)
        ov_resp = await client.get("/api/v1/ops/rsi/overview?days=14", headers=headers)
        assert ov_resp.status_code == 200, ov_resp.text
        meta = ov_resp.json()["meta_eval"]
        assert meta["matched_pairs"] == 3
        assert meta["agreed_count"] == 1
        assert meta["judge_blindspot_count"] == 1
        assert meta["judge_blindspot_rate_pct"] == 100.0
        assert meta["false_alarm_count"] == 1
        assert meta["false_alarm_rate_pct"] == 50.0
        assert meta["score_distribution"]["sample_count"] == 3
        assert meta["by_judge_model"]["judge-v1"]["count"] == 3

        # 3. /ops/rsi/pull includes summary.slo and rsi_overview.meta_eval
        pull_resp = await client.get("/api/v1/ops/rsi/pull?days=14", headers=headers)
        assert pull_resp.status_code == 200, pull_resp.text
        pull_data = pull_resp.json()
        assert pull_data["summary"]["slo"]["effective_turn_success_rate_pct"] == 16.7
        assert pull_data["rsi_overview"]["meta_eval"]["judge_blindspot_count"] == 1

        # 4. /ops/health exposes observability_storage
        h_resp = await client.get("/api/v1/ops/health", headers=headers)
        assert h_resp.status_code == 200, h_resp.text
        storage = h_resp.json()["observability_storage"]
        assert storage["retention_days"] >= 1
        assert "agent_trajectories" in storage["tables"]
        assert "rsi_online_evals" in storage["tables"]

        # 5. /metrics exposes rsi_eval_jobs queue, RAG L1/L2 cache & internal FailureCode gauges
        m_resp = await client.get("/metrics", headers=headers)
        assert m_resp.status_code == 200, m_resp.text
        body = m_resp.text
        assert 'interviewbuddy_worker_queue_depth{queue="rsi_eval_jobs",status="QUEUED"} 1.0' in body
        assert 'queue="rsi_eval_jobs",status="COMPLETED"' not in body
        assert 'interviewbuddy_worker_queue_oldest_age_seconds{queue="rsi_eval_jobs"}' in body
        assert 'interviewbuddy_rag_cache_lookups_total{outcome="hit",tier="l1_query_embed"}' in body
        assert 'interviewbuddy_rag_cache_hit_rate{tier="l1_query_embed"}' in body
        assert 'interviewbuddy_internal_failure_signals_total{code="ops_engine_read"}' in body


@pytest.mark.asyncio
async def test_slice2_observability_retention_prunes_new_tables_and_preserves_active_jobs(db_session, test_workspace):
    """TTL retention expands cleanly to trajectories, telemetry_events, terminal rsi_eval_jobs & system_diagnostics."""
    for tbl in ("agent_trajectories", "telemetry_events", "rsi_eval_jobs", "system_diagnostics"):
        assert tbl in OBSERVABILITY_TABLES

    now = datetime.now(timezone.utc)
    old_ts = now - timedelta(days=120)
    fresh_ts = now - timedelta(days=2)

    old_traj = AgentTrajectory(
        short_code=f"TJ-{secrets.token_hex(4)}", workspace_id=test_workspace.id, created_at=old_ts,
    )
    fresh_traj = AgentTrajectory(
        short_code=f"TJ-{secrets.token_hex(4)}", workspace_id=test_workspace.id, created_at=fresh_ts,
    )
    db_session.add_all([old_traj, fresh_traj])
    await db_session.flush()
    db_session.add(AgentTrajectoryStep(trajectory_id=old_traj.id, step_index=0, round_no=1, messages=[]))

    old_tel = TelemetryEvent(client_id="client_old_01", event="page_view", created_at=old_ts)
    fresh_tel = TelemetryEvent(client_id="client_new_01", event="page_view", created_at=fresh_ts)

    old_done_job = RsiEvalJob(
        target_kind="study_chat", target_id=f"old-done-{secrets.token_hex(3)}",
        workspace_id=test_workspace.id, status="COMPLETED", created_at=old_ts,
    )
    old_queued_job = RsiEvalJob(
        target_kind="study_chat", target_id=f"old-q-{secrets.token_hex(3)}",
        workspace_id=test_workspace.id, status="QUEUED", created_at=old_ts,
    )
    fresh_done_job = RsiEvalJob(
        target_kind="study_chat", target_id=f"new-done-{secrets.token_hex(3)}",
        workspace_id=test_workspace.id, status="COMPLETED", created_at=fresh_ts,
    )

    old_diag = SystemDiagnostic(
        workspace_id=test_workspace.id,
        category=SystemDiagnostic.CATEGORY_STUDY_CHAT, outcome=SystemDiagnostic.OUTCOME_FAILED,
        created_at=old_ts,
    )
    fresh_diag = SystemDiagnostic(
        workspace_id=test_workspace.id,
        category=SystemDiagnostic.CATEGORY_STUDY_CHAT, outcome=SystemDiagnostic.OUTCOME_FAILED,
        created_at=fresh_ts,
    )
    db_session.add_all([old_tel, fresh_tel, old_done_job, old_queued_job, fresh_done_job, old_diag, fresh_diag])
    await db_session.flush()
    old_online_eval = RsiOnlineEval(
        job_id=old_done_job.id, target_kind="study_chat", target_id="msg:999001",
        workspace_id=test_workspace.id, judge_model="judge-v1", rubric_version="v1",
        overall_score=4.2, created_at=old_ts,
    )
    db_session.add(old_online_eval)
    await db_session.commit()

    res = await prune_observability_tables(
        db_session,
        retention_days=90,
        batch_size=10,
        now=now,
        tables=("agent_trajectories", "telemetry_events", "rsi_eval_jobs", "system_diagnostics"),
    )
    assert res.tables["agent_trajectories"].deleted == 1
    assert res.tables["telemetry_events"].deleted == 1
    assert res.tables["rsi_eval_jobs"].deleted == 1
    assert res.tables["system_diagnostics"].deleted == 1

    assert await db_session.get(AgentTrajectory, old_traj.id) is None
    assert await db_session.get(AgentTrajectory, fresh_traj.id) is not None
    assert (await db_session.scalar(select(func.count(AgentTrajectoryStep.id)).where(AgentTrajectoryStep.trajectory_id == old_traj.id))) == 0
    assert await db_session.get(TelemetryEvent, old_tel.id) is None
    assert await db_session.get(TelemetryEvent, fresh_tel.id) is not None
    assert await db_session.get(RsiEvalJob, old_done_job.id) is None
    assert (
        await db_session.scalar(select(func.count(RsiOnlineEval.id)).where(RsiOnlineEval.id == old_online_eval.id))
    ) == 0  # DB-side ON DELETE CASCADE verified!
    assert await db_session.get(RsiEvalJob, old_queued_job.id) is not None  # Active QUEUED job preserved!
    assert await db_session.get(RsiEvalJob, fresh_done_job.id) is not None
    assert await db_session.get(SystemDiagnostic, old_diag.id) is None
    assert await db_session.get(SystemDiagnostic, fresh_diag.id) is not None

    stats = await collect_observability_table_stats(db_session)
    assert stats["retention_days"] >= 1
    assert "agent_trajectories" in stats["tables"]
