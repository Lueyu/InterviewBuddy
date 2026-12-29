"""Regression suite for Chat 445 production audit findings (issues #1-#9)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.ai.harness.context.masking import (
    EVIDENCE_TOOL_OUTPUT_BUDGET,
    ToolOutputBudget,
    bound_tool_output,
    resolve_tool_output_budget,
)
from app.ai.harness.loop.evidence_sync import (
    merge_react_evidence_with_index_map,
    update_evidence_telemetry,
)
from app.ai.harness.loop.react_batch import can_parallelize_round
from app.ai.harness.tools import get_agent_tool_registry
from app.ai.rag.providers.remote_http import OpenAICompatibleEmbeddingProvider
from app.ai.rsi.judge_rubrics import _CHAT_JUDGE_SYSTEM
from app.ai.rsi.snapshots import build_study_chat_snapshot
from app.ai.telemetry.chat_trace import persist_chat_otel_trace
from app.ai.telemetry.tracing import finish_trace, start_trace
from app.api.v1.study_chat_accept_prep import _build_reply_coach_and_update_context
from app.domains.study.chat.nl_context_resolver import match_project_by_repo_name
from app.models.project import Project
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyNote
from app.models.trace import TraceSpan


def test_resolve_tool_output_budget_and_anti_fabrication_truncation_notice():
    default_b = ToolOutputBudget(max_chars=8_000, max_lines=220, head_lines=160, tail_lines=45)
    ev_b = resolve_tool_output_budget(
        "run_workflow",
        {"workflow": "edge_code", "action": "query_evidence", "ok": True},
        default_budget=default_b,
    )
    assert ev_b == EVIDENCE_TOOL_OUTPUT_BUDGET
    assert ev_b.max_chars >= 24_000

    note_b = resolve_tool_output_budget(
        "get_resource",
        {"kind": "note", "id": "7#code_flow", "ok": True},
        default_budget=default_b,
    )
    assert note_b == EVIDENCE_TOOL_OUTPUT_BUDGET

    exam_b = resolve_tool_output_budget(
        "get_resource",
        {"kind": "exam", "id": "42:2", "ok": True},
        default_budget=default_b,
    )
    assert exam_b == EVIDENCE_TOOL_OUTPUT_BUDGET

    other_b = resolve_tool_output_budget(
        "run_workflow",
        {"workflow": "mock", "action": "advance"},
        default_budget=default_b,
    )
    assert other_b == default_b

    obs = bound_tool_output("x\n" * 400, budget=ToolOutputBudget(max_chars=600, max_lines=20, head_lines=8, tail_lines=4))
    assert obs.truncated is True
    assert "do NOT attribute unseen details" in obs.content


def test_can_parallelize_round_allows_readonly_t0_workflow_ops_only():
    registry = get_agent_tool_registry(include_proposal_tools=True)
    assert "run_workflow" in registry

    q1 = SimpleNamespace(
        id="c1",
        name="run_workflow",
        arguments='{"workflow":"edge_code","action":"query_evidence","params":{"repo":"agent-interview","question":"dedup"}}',
    )
    q2 = SimpleNamespace(
        id="c2",
        name="run_workflow",
        arguments='{"workflow":"edge_code","action":"query_evidence","params":{"repo":"agent-interview","question":"fuse"}}',
    )
    assert can_parallelize_round([q1, q2], registry) is True

    # Mixed READ_ONLY tool + T0 edge_code.query_evidence is also safe to parallelize
    g1 = SimpleNamespace(id="c0", name="get_resource", arguments='{"kind":"note","id":"7#code_flow"}')
    assert can_parallelize_round([g1, q1], registry) is True

    # T1 mutating workflow op MUST stay serial
    deep = SimpleNamespace(
        id="c3",
        name="run_workflow",
        arguments='{"workflow":"edge_code","action":"deep_scan","params":{"repo":"agent-interview"}}',
    )
    assert can_parallelize_round([q1, deep], registry) is False

    # T0 workflow op that writes DB (readonly=False, e.g. edge_code.scan_status) MUST stay serial
    scan_status = SimpleNamespace(
        id="c4",
        name="run_workflow",
        arguments='{"workflow":"edge_code","action":"scan_status","params":{"repo":"agent-interview"}}',
    )
    assert can_parallelize_round([q1, scan_status], registry) is False

    # Unbootstrapped harness registry must fail closed (False) rather than raising RuntimeError
    with patch(
        "app.ai.harness.tools.generic.errors.resolve_harness_registry",
        side_effect=RuntimeError("unbootstrapped"),
    ):
        assert can_parallelize_round([q1, q2], registry) is False

    # project_deep_dive.start is counted as subagent fanout alongside deep_dive_project_source
    from app.ai.harness.loop.react_batch import _is_subagent_fanout_call

    dd_wf = SimpleNamespace(
        id="c5",
        name="run_workflow",
        arguments='{"workflow":"project_deep_dive","action":"start","params":{"question":"x"}}',
    )
    assert _is_subagent_fanout_call(dd_wf) is True
    assert _is_subagent_fanout_call(q1) is False


def test_evidence_sync_strips_project_gap_and_clears_stale_gap_reason():
    existing = [
        {"kind": "project_gap", "id": 0, "label": "项目未指定", "text": "请学习者选择具体项目"},
        {"kind": "user_memory", "id": 218, "label": "记忆", "text": "架构决策"},
    ]
    react_ev = [
        {
            "kind": "project_code",
            "id": "edge:agent-interview:server/app/ai/harness/loop/react.py:427-450",
            "path": "server/app/ai/harness/loop/react.py",
            "line_start": 427,
            "line_end": 450,
            "revision": "edge-live",
            "provenance": "repository_observation",
            "text": "if round_new_info_count == 0: hard_budget_stop = True",
        }
    ]
    merged, changed, idx_map = merge_react_evidence_with_index_map(existing, react_ev, project_id=None)
    assert changed is True
    assert all(s.get("kind") != "project_gap" for s in merged)
    assert any(s.get("kind") == "project_code" for s in merged)
    assert idx_map == {1: 0}

    trace = {
        "reason_codes": ["project_evidence_gap"],
        "reason": "代码证据不足，先说明材料缺口与可核实范围",
        "conditional_workflow": {
            "transition": "REQUIRE_PROJECT_BINDING",
            "badge_code": "NO_REPO -> BIND",
            "signals": {"project_bound": False, "code_span_count": 0, "scope_gap_count": 0},
        },
    }
    update_evidence_telemetry(trace, merged)
    assert trace["evidence"]["status"] == "code_available"
    assert "project_evidence_gap" not in trace["reason_codes"]
    assert "project_synthesis" in trace["reason_codes"]
    assert trace["conditional_workflow"]["transition"] == "SYNTHESIZE_STAR_DEFENSE"
    assert trace["conditional_workflow"]["signals"]["project_bound"] is True

    # Unknown reason_codes must not raise KeyError; explicit non-auto mode preserves custom reason
    custom_trace = {
        "mode": "deep_dive",
        "reason_codes": ["project_evidence_gap", "custom_unmapped_code"],
        "reason": "保留自定义说明",
    }
    update_evidence_telemetry(custom_trace, merged)
    assert custom_trace["reason"] == "保留自定义说明"
    auto_unknown = {"mode": "auto", "reason_codes": ["project_evidence_gap", "custom_unmapped_code"], "reason": "旧理由"}
    update_evidence_telemetry(auto_unknown, merged)
    assert "代码证据不足" not in auto_unknown["reason"]


@pytest.mark.asyncio
async def test_embedding_provider_caches_repeated_query_embeddings():
    provider = OpenAICompatibleEmbeddingProvider(
        base_url="https://api.siliconflow.cn/v1",
        api_key="test-key",
        model_id="BAAI/bge-m3",
        dim=4,
    )
    async_calls = 0

    async def _fake_post_async(_client, batch):
        nonlocal async_calls
        async_calls += 1
        return [[0.5, 0.5, 0.5, 0.5] for _ in batch]

    with (
        patch("app.ai.rag.providers.remote_http.validate_model_url", new=AsyncMock()),
        patch.object(provider, "_post_batch_async", side_effect=_fake_post_async),
    ):
        v1 = await provider.embed_query("能不能直接给我对照代码内容看一下")
        v2 = await provider.embed_query("能不能直接给我对照代码内容看一下")
        v3 = provider.embed_query_sync("能不能直接给我对照代码内容看一下")
    assert async_calls == 1
    assert v1 == v2 == v3
    # Mutating caller copy must not poison cache
    v1[0] = 99.0
    assert provider.embed_query_sync("能不能直接给我对照代码内容看一下")[0] == 0.5


@pytest.mark.asyncio
async def test_match_project_by_repo_name_and_study_session_isolation(db_session, test_workspace):
    workspace = test_workspace
    p1 = Project(workspace_id=workspace.id, name="agent-interview", repo_url="", owner="local", repo="agent-interview", status="SUCCESS")
    p2 = Project(workspace_id=workspace.id, name="other-repo", repo_url="https://github.com/u/other-repo", owner="u", repo="other-repo", status="SUCCESS")
    db_session.add_all([p1, p2])
    await db_session.flush()

    res = await match_project_by_repo_name(db_session, workspace.id, "agent-interview")
    assert res.project_id == p1.id
    assert res.project_name == "agent-interview"

    # Degenerate repo names that collapse to empty after stripping `.git` must never match
    empty_res = await match_project_by_repo_name(db_session, workspace.id, ".git")
    assert empty_res.project_id is None

    # Multi-lesson isolation: a session already bound to note_a must NOT steal last_study_session_id of note_b
    sess = StudySession(workspace_id=workspace.id, title="旧标题", status="active", active_mode="free", context={})
    db_session.add(sess)
    await db_session.flush()

    note_a = StudyNote(workspace_id=workspace.id, title="01 · RAG 精读", kind="curriculum", source_repo="agent-interview")
    note_b = StudyNote(workspace_id=workspace.id, title="05 · Bounded ReAct 精读", kind="curriculum", source_repo="agent-interview")
    db_session.add_all([note_a, note_b])
    await db_session.flush()

    u1 = StudyMessage(
        session_id=sess.id, request_id="r1", role="user", content="讲讲", status="completed", action="explain", coach={}, sources=[],
    )
    db_session.add(u1)
    await db_session.flush()

    body_a = SimpleNamespace(
        agent_role="coach", revision_of=None, request_id="r1",
        study_context=SimpleNamespace(
            note_id=note_a.id, active_section_id="pain", toc_outline=[], selected_excerpt=None, code_ref=None, action=None,
        ),
        voice_context=None, model_id=None, thinking_mode=None, disable_nl_project_bind=False,
        active_skills=[], active_skill=None, skill_params=None, skill_params_map=None,
        authorized_folder=None, context_attachments=None, content="讲讲",
    )
    scrub = SimpleNamespace(redacted=False, detected_kinds=[], suggested_card_kind=None)
    await _build_reply_coach_and_update_context(
        db_session, workspace, sess, u1.id, body_a,
        mode="auto", language="zh-CN", corr_id=None, trace_hdr=None, accept_version=1,
        principal=None, scrub_res=scrub, admission=None, workflow_binding=None, exam_review_binding=None,
    )
    assert note_a.last_study_session_id == sess.id
    assert sess.context.get("bound_study_note_id") == note_a.id
    assert sess.title == "01 · RAG 精读"

    u2 = StudyMessage(
        session_id=sess.id, request_id="r2", role="user", content="切到第5讲", status="completed", action="explain", coach={}, sources=[],
    )
    db_session.add(u2)
    await db_session.flush()

    body_b = SimpleNamespace(
        agent_role="coach", revision_of=None, request_id="r2",
        study_context=SimpleNamespace(
            note_id=note_b.id, active_section_id="pain", toc_outline=[], selected_excerpt=None, code_ref=None, action=None,
        ),
        voice_context=None, model_id=None, thinking_mode=None, disable_nl_project_bind=False,
        active_skills=[], active_skill=None, skill_params=None, skill_params_map=None,
        authorized_folder=None, context_attachments=None, content="切到第5讲",
    )
    await _build_reply_coach_and_update_context(
        db_session, workspace, sess, u2.id, body_b,
        mode="auto", language="zh-CN", corr_id=None, trace_hdr=None, accept_version=1,
        principal=None, scrub_res=scrub, admission=None, workflow_binding=None, exam_review_binding=None,
    )
    assert note_b.last_study_session_id is None
    assert sess.title == "01 · RAG 精读"


@pytest.mark.asyncio
async def test_trace_timestamps_reflect_true_start_and_never_invert(db_session, test_workspace):
    workspace = test_workspace
    t_start = datetime.now(timezone.utc) - timedelta(seconds=120)
    tr = await start_trace(db_session, workspace.id, "study_chat", "test", started_at=t_start)
    # Passing an artificially earlier finished_at must be clamped to >= started_at
    await finish_trace(db_session, tr, "SUCCESS", duration_ms=120_000, finished_at=t_start - timedelta(seconds=5))
    assert tr.finished_at >= tr.started_at

    # Expired ORM Trace object must NOT trigger lazy-load MissingGreenlet when duration_ms is passed
    tr2 = await start_trace(db_session, workspace.id, "study_chat", "expired_test")
    await db_session.flush()
    db_session.expire(tr2)
    await finish_trace(db_session, tr2, "FAILED", duration_ms=42)
    assert tr2.status == "FAILED"

    # Full persist_chat_otel_trace: root span ended_at <= now + 2s and started_at ~= now - total_ms
    from sqlalchemy import select
    from contextlib import asynccontextmanager

    sess = StudySession(workspace_id=workspace.id, title="t", status="active", active_mode="free", context={})
    db_session.add(sess)
    await db_session.flush()

    class _Sink:
        @asynccontextmanager
        async def open_session(self):
            yield db_session

    trace_dict = {
        "latency": {"finalizing_ms": 140_000, "gather_sources_ms": 1500, "hybrid_router_ms": 100},
        "calls": [{"elapsed_ms": 40_000, "reported_model": "qwen4-max", "provider": "custom"}],
        "agent_react": {"stop_reason": "completed", "rounds_used": 1, "tool_calls_executed": 1, "steps": []},
    }
    turn = {
        "row": sess,
        "message_id": 999,
        "question": "test",
        "attempt": 1,
        "action": "explain",
        "coach": {"mode": "auto"},
        "sources": [],
    }
    before = datetime.now(timezone.utc)
    await persist_chat_otel_trace(turn, trace_dict, status="completed", trace_sink=_Sink())
    after = datetime.now(timezone.utc)
    spans = (await db_session.scalars(select(TraceSpan).where(TraceSpan.trace_id == trace_dict["trace_db_id"]))).all()
    root = next(sp for sp in spans if sp.name == "turn.study_chat")
    s_dt = root.started_at if root.started_at.tzinfo else root.started_at.replace(tzinfo=timezone.utc)
    e_dt = root.ended_at if root.ended_at.tzinfo else root.ended_at.replace(tzinfo=timezone.utc)
    assert e_dt <= after + timedelta(seconds=2)
    assert s_dt <= before - timedelta(seconds=135)
    assert e_dt >= s_dt


def test_online_judge_snapshot_surfaces_tool_elapsed_and_truncation():
    snap = build_study_chat_snapshot(
        turn={
            "row": SimpleNamespace(id=445, active_mode="project"),
            "pack_id": "ai-engineering",
            "action": "project",
            "question": "能不能直接给我对照代码内容看一下",
            "sources": [],
            "coach": {
                "study_context": {
                    "note_id": 7,
                    "note_title": "05 · Bounded ReAct",
                    "active_section_id": "pain",
                    "selected_excerpt": "死循环烧预算事故",
                }
            },
        },
        trace={
            "calls": [{"reported_model": "qwen4-max"}],
            "agent_react": {
                "stop_reason": "completed",
                "rounds_used": 1,
                "tool_calls_executed": 2,
                "steps": [
                    {"tool": "run_workflow", "tool_target": "run_workflow:edge_code.query_evidence", "status": "ok", "round": 1, "elapsed_ms": 41531, "truncated": True},
                    {"tool": "run_workflow", "tool_target": "run_workflow:edge_code.query_evidence", "status": "ok", "round": 1, "elapsed_ms": 47031, "truncated": True},
                    *[
                        {"tool": "get_resource", "status": "ok", "round": 2, "elapsed_ms": 100, "truncated": False}
                        for _ in range(10)
                    ],
                ],
            },
        },
        content="reply",
        message_id=2834,
    )
    assert snap["react"]["total_tool_elapsed_ms"] == 89562
    assert snap["react"]["truncated_tool_count"] == 2
    assert len(snap["tool_outputs"]) == 6
    assert snap["tool_outputs"][0]["elapsed_ms"] == 41531
    assert snap["tool_outputs"][0]["truncated"] is True
    assert snap["study_context"]["note_id"] == 7
    assert "truncated" in _CHAT_JUDGE_SYSTEM
    assert "elapsed_ms" in _CHAT_JUDGE_SYSTEM
