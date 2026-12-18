"""Tests for TraceSpan-backed Tool Call Reliability monitoring & RSI triage-tools track (Slice 1)."""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db as app_db
from app.ai.harness.loop.react_helpers import DEFAULT_REACT_BUDGET, execute_single_agent_tool
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.generic.workflow_tool import RUN_WORKFLOW_SPEC, RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.harness.tools.validation import extract_tool_target, extract_validation_fields
from app.ai.rsi.bad_cases import build_rsi_pull_bundle
from app.ai.rsi.tool_reliability import (
    classify_tool_error_code,
    compute_tool_error_fingerprint,
)
from app.ai.telemetry.chat_trace import persist_chat_otel_trace
from app.domains.study.chat.service import _enqueue_study_chat_online_eval
from app.models import RsiEvalJob, Trace, TraceSpan, Workspace

WORKTREE_ROOT = Path(__file__).resolve().parents[2]
CLI_PATH = WORKTREE_ROOT / "scripts" / "rsi" / "rsi_cli.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("rsi_cli_tool_rel_mod", CLI_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rsi_cli = _load_cli()


class _TestTraceSink:
    def __init__(self, factory: async_sessionmaker):
        self._factory = factory

    def open_session(self):
        return self._factory()


@pytest_asyncio.fixture
async def tool_rel_factory(db_session, test_workspace, monkeypatch):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    try:
        yield factory, test_workspace
    finally:
        async with factory.begin() as clean:
            await clean.execute(delete(RsiEvalJob).where(RsiEvalJob.target_id.like("msg:9944%")))
            await clean.execute(delete(Trace).where(Trace.short_code.like("TR-TOOLREL-%")))
            await clean.execute(delete(Workspace).where(Workspace.slug.like("tool-rel-%")))


@pytest.mark.asyncio
async def test_extract_tool_target_and_workflow_param_validation_fields(tool_rel_factory):
    factory, ws = tool_rel_factory
    ensure_plugins_bootstrapped()

    assert extract_tool_target("run_workflow", '{"workflow": "edge_code", "action": "scan_status"}') == "run_workflow:edge_code.scan_status"
    assert extract_tool_target("propose_resource_change", {"kind": "project", "op": "import_url"}) == "propose_resource_change:project.import_url"
    assert extract_tool_target("query_resources", {"kind": "study_note"}) == "query_resources:study_note"
    assert extract_tool_target("run_workflow", "{not-json") == "run_workflow"

    ctx = AgentToolContext(workspace_id=ws.id, session_id=441, is_owner=True)
    async with factory() as session:
        res = await run_workflow_tool(
            session,
            ctx,
            RunWorkflowArgs(workflow="edge_code", action="query_evidence", params={"repo": "agent-interview"}),
        )
    assert res["ok"] is False
    assert res["error_code"] == "INVALID_WORKFLOW_PARAMS"
    assert res["workflow"] == "edge_code"
    assert res["action"] == "query_evidence"
    assert res["validation_fields"] == ["question"]
    assert extract_validation_fields(res) == ["question"]

    # End-to-end through execute_single_agent_tool -> ReActStepRecord
    _wire, step, _prop = await execute_single_agent_tool(
        factory,
        ctx,
        tc_id="tc_441_query_evidence",
        tc_name="run_workflow",
        tc_arguments={"workflow": "edge_code", "action": "query_evidence", "params": {"repo": "agent-interview"}},
        round_no=2,
        registry={"run_workflow": RUN_WORKFLOW_SPEC},
        budget=DEFAULT_REACT_BUDGET,
    )
    assert step.status == "error"
    assert step.error_code == "INVALID_WORKFLOW_PARAMS"
    assert step.tool_target == "run_workflow:edge_code.query_evidence"
    assert step.validation_fields == ["question"]


@pytest.mark.asyncio
async def test_chat_trace_persists_enriched_tool_spans_and_judge_snapshot(tool_rel_factory):
    factory, ws = tool_rel_factory
    turn_row = SimpleNamespace(id=441, workspace_id=ws.id, active_mode="coach")
    turn = {
        "row": turn_row,
        "message_id": 99441,
        "attempt": 1,
        "action": "ask",
        "question": "帮我深度扫描本机 agent-interview 仓库并查进度",
        "coach": {"mode": "coach"},
        "sources": [],
    }
    trace_dict = {
        "latency": {"finalizing_ms": 23500},
        "calls": [
            {
                "provider": "deepseek",
                "reported_model": "deepseek-v4-flash",
                "elapsed_ms": 1200,
                "outcome": "completed",
                "finish_reason": "tool_calls",
                "usage": {"prompt_tokens": 1200, "completion_tokens": 100, "total_tokens": 1300},
            },
            {
                "provider": "deepseek",
                "reported_model": "deepseek-v4-flash",
                "elapsed_ms": 900,
                "retry_kind": "react_round_2",
                "outcome": "completed",
                "finish_reason": "tool_calls",
                "usage": {"prompt_tokens": 1500, "completion_tokens": 80, "total_tokens": 1580},
            },
            {
                "provider": "deepseek",
                "reported_model": "deepseek-v4-flash",
                "elapsed_ms": 1100,
                "retry_kind": "react_round_3",
                "outcome": "completed",
                "finish_reason": "stop",
                "usage": {"prompt_tokens": 1800, "completion_tokens": 220, "total_tokens": 2020},
            },
        ],
        "agent_react": {
            "rounds_used": 3,
            "tool_calls_executed": 3,
            "stop_reason": "completed",
            "steps": [
                {
                    "round": 1,
                    "tool": "run_workflow",
                    "tool_target": "run_workflow:edge_code.deep_scan",
                    "side_effect_level": "PROPOSAL_WRITE",
                    "status": "ok",
                    "elapsed_ms": 8100,
                    "error_code": None,
                    "validation_fields": [],
                    "arguments_preview": "edge_code.deep_scan",
                    "result_preview": "dispatched scan_abc",
                },
                {
                    "round": 2,
                    "tool": "run_workflow",
                    "tool_target": "run_workflow:edge_code.scan_status",
                    "side_effect_level": "PROPOSAL_WRITE",
                    "status": "error",
                    "elapsed_ms": 1,
                    "error_code": "INVALID_WORKFLOW_PARAMS",
                    "validation_fields": ["job_id"],
                    "arguments_preview": "edge_code.scan_status repo=agent-interview",
                    "result_preview": "edge_code.scan_status 参数校验失败：Field required",
                },
                {
                    "round": 3,
                    "tool": "run_workflow",
                    "tool_target": "run_workflow:edge_code.scan_status",
                    "side_effect_level": "PROPOSAL_WRITE",
                    "status": "ok",
                    "elapsed_ms": 15000,
                    "error_code": None,
                    "validation_fields": [],
                    "arguments_preview": "edge_code.scan_status job_id=scan_abc",
                    "result_preview": "completed",
                },
            ],
        },
    }

    await persist_chat_otel_trace(turn, trace_dict, status="completed", trace_sink=_TestTraceSink(factory))
    trace_id = trace_dict.get("trace_db_id")
    assert trace_id is not None

    async with factory() as session:
        spans = (
            await session.scalars(
                select(TraceSpan)
                .where(TraceSpan.trace_id == trace_id, TraceSpan.span_kind == "TOOL")
                .order_by(TraceSpan.id.asc())
            )
        ).all()
        assert len(spans) == 3

        ok_span, err_span, retry_span = spans
        assert ok_span.detail["tool_target"] == "run_workflow:edge_code.deep_scan"
        assert ok_span.detail["model"] == "deepseek-v4-flash"
        # Healthy OK spans must not bloat JSONB with previews
        assert "arguments_preview" not in ok_span.detail
        assert "result_preview" not in ok_span.detail

        assert err_span.status == TraceSpan.STATUS_ERROR
        assert err_span.detail["tool_target"] == "run_workflow:edge_code.scan_status"
        assert err_span.detail["error_code"] == "INVALID_WORKFLOW_PARAMS"
        assert err_span.detail["validation_fields"] == ["job_id"]
        assert err_span.detail["model"] == "deepseek-v4-flash"
        assert err_span.detail["tool_self_healed"] is True
        assert err_span.detail["healed_in_round"] == 3
        # Must NOT set `self_healed` (reserved for LLM retry healing in ops.py / tracing.py)
        assert "self_healed" not in err_span.detail
        assert "arguments_preview" in err_span.detail
        assert "result_preview" in err_span.detail

        assert retry_span.status == TraceSpan.STATUS_OK

        # Clean up created trace after asserting
        await session.execute(delete(Trace).where(Trace.id == trace_id))
        await session.commit()

    # Online Judge enqueue must receive tool_error_count + structured tool_errors
    await _enqueue_study_chat_online_eval(turn, trace_dict, content="已完成深度扫描", message_id=99441)
    async with factory() as session:
        job = await session.scalar(select(RsiEvalJob).where(RsiEvalJob.target_id == "msg:99441"))
        assert job is not None
        react_snap = job.payload_snapshot["react"]
        assert react_snap["tool_error_count"] == 1
        assert len(react_snap["tool_errors"]) == 1
        assert react_snap["tool_errors"][0]["tool_target"] == "run_workflow:edge_code.scan_status"
        assert react_snap["tool_errors"][0]["error_code"] == "INVALID_WORKFLOW_PARAMS"
        assert react_snap["tool_errors"][0]["validation_fields"] == ["job_id"]


@pytest.mark.asyncio
async def test_pull_bundle_aggregates_tool_call_clusters_with_denominators_and_eval_isolation(tool_rel_factory, monkeypatch):
    factory, ws1 = tool_rel_factory
    monkeypatch.setattr("app.ai.rsi.bad_cases.get_release_sha", lambda: "sha-curr-tool")
    now = datetime.now(timezone.utc)

    async with factory.begin() as session:
        ws2 = Workspace(slug=f"tool-rel-ws2-{uuid4().hex[:6]}", name="Tool Rel WS2", is_eval=False)
        ws_eval = Workspace(slug=f"tool-rel-eval-{uuid4().hex[:6]}", name="Eval WS", is_eval=True)
        session.add_all([ws2, ws_eval])
        await session.flush()

        # Trace 1 (ws1, deepseek-v4-flash): scan_status fails (missing job_id) then self-heals + deep_scan hits DEVICE_OFFLINE
        tr1 = Trace(
            short_code=f"TR-TOOLREL-{uuid4().hex[:6]}",
            workspace_id=ws1.id,
            kind="study_chat",
            title="t1",
            trigger="study_chat",
            trigger_ref="session:441:msg:1",
            status=Trace.STATUS_SUCCESS,
            release_sha="sha-curr-tool",
            is_eval=False,
            started_at=now - timedelta(minutes=30),
        )
        # Trace 2 (ws2, historical span without model/tool_self_healed on TOOL span -> backfilled from sibling LLM + later OK span)
        tr2 = Trace(
            short_code=f"TR-TOOLREL-{uuid4().hex[:6]}",
            workspace_id=ws2.id,
            kind="study_chat",
            title="t2",
            trigger="study_chat",
            trigger_ref="session:442:msg:2",
            status=Trace.STATUS_SUCCESS,
            release_sha="sha-curr-tool",
            is_eval=False,
            started_at=now - timedelta(minutes=15),
        )
        # Trace 3 (ws1, claude-sonnet-4 healthy on scan_status + unhealed code_read_slices timeout)
        tr3 = Trace(
            short_code=f"TR-TOOLREL-{uuid4().hex[:6]}",
            workspace_id=ws1.id,
            kind="study_chat",
            title="t3",
            trigger="study_chat",
            trigger_ref="session:443:msg:3",
            status=Trace.STATUS_SUCCESS,
            release_sha="sha-curr-tool",
            is_eval=False,
            started_at=now - timedelta(minutes=10),
        )
        # Trace 4 (is_eval=True -> MUST be excluded completely)
        tr_eval = Trace(
            short_code=f"TR-TOOLREL-{uuid4().hex[:6]}",
            workspace_id=ws_eval.id,
            kind="study_chat",
            title="eval-only",
            status=Trace.STATUS_SUCCESS,
            release_sha="sha-curr-tool",
            is_eval=True,
            started_at=now - timedelta(minutes=5),
        )
        session.add_all([tr1, tr2, tr3, tr_eval])
        await session.flush()

        session.add_all([
            # tr1 spans
            TraceSpan(
                trace_id=tr1.id, span_kind="TOOL", name="tool.run_workflow", status="ERROR", duration_ms=1,
                started_at=now - timedelta(minutes=30),
                detail={
                    "tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.scan_status",
                    "tool_status": "error", "error_code": "INVALID_WORKFLOW_PARAMS",
                    "validation_fields": ["job_id"], "model": "deepseek-v4-flash", "tool_self_healed": True,
                    "arguments_preview": "repo=agent-interview", "result_preview": "Field required",
                },
            ),
            TraceSpan(
                trace_id=tr1.id, span_kind="TOOL", name="tool.run_workflow", status="OK", duration_ms=15000,
                started_at=now - timedelta(minutes=29),
                detail={
                    "tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.scan_status",
                    "tool_status": "ok", "model": "deepseek-v4-flash",
                },
            ),
            TraceSpan(
                trace_id=tr1.id, span_kind="TOOL", name="tool.run_workflow", status="ERROR", duration_ms=10,
                started_at=now - timedelta(minutes=28),
                detail={
                    "tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.deep_scan",
                    "tool_status": "error", "error_code": "DEVICE_OFFLINE", "model": "deepseek-v4-flash",
                    "tool_self_healed": False,
                },
            ),
            # tr2 spans (historical format: LLM carries model, TOOL omits model & tool_self_healed)
            TraceSpan(
                trace_id=tr2.id, span_kind="LLM", name="gen_ai.chat", status="OK", duration_ms=800,
                started_at=now - timedelta(minutes=15),
                detail={"model": "deepseek-v4-flash"},
            ),
            TraceSpan(
                trace_id=tr2.id, span_kind="TOOL", name="tool.run_workflow", status="ERROR", duration_ms=2,
                started_at=now - timedelta(minutes=15),
                detail={
                    "tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.scan_status",
                    "tool_status": "error", "error_code": "INVALID_WORKFLOW_PARAMS",
                    "validation_fields": ["job_id"],
                },
            ),
            TraceSpan(
                trace_id=tr2.id, span_kind="TOOL", name="tool.run_workflow", status="OK", duration_ms=8000,
                started_at=now - timedelta(minutes=14),
                detail={"tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.scan_status", "tool_status": "ok"},
            ),
            # tr3 spans
            TraceSpan(
                trace_id=tr3.id, span_kind="TOOL", name="tool.run_workflow", status="OK", duration_ms=5000,
                started_at=now - timedelta(minutes=10),
                detail={
                    "tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.scan_status",
                    "tool_status": "ok", "model": "claude-sonnet-4",
                },
            ),
            TraceSpan(
                trace_id=tr3.id, span_kind="TOOL", name="tool.code_read_slices", status="ERROR", duration_ms=20000,
                started_at=now - timedelta(minutes=9),
                detail={
                    "tool_name": "code_read_slices", "tool_target": "code_read_slices",
                    "tool_status": "error", "error_code": "TOOL_TIMEOUT", "model": "claude-sonnet-4",
                    "tool_self_healed": False,
                },
            ),
            # tr_eval span (must NOT appear in bundle)
            TraceSpan(
                trace_id=tr_eval.id, span_kind="TOOL", name="tool.eval_only_tool", status="ERROR", duration_ms=1,
                started_at=now - timedelta(minutes=5),
                detail={"tool_name": "eval_only_tool", "tool_status": "error", "error_code": "TOOL_EXECUTION_FAILED"},
            ),
        ])

    async with factory() as session:
        bundle = await build_rsi_pull_bundle(session, ops_summary_data={}, days=14, limit=50)

    assert "tool_call_clusters" in bundle
    assert "tool_reliability_summary" in bundle
    tsum = bundle["tool_reliability_summary"]
    # 7 non-eval TOOL spans total: 4 errors (3 actionable + 1 expected guard DEVICE_OFFLINE)
    assert tsum["total_calls"] == 7
    assert tsum["total_errors"] == 4
    assert tsum["actionable_errors"] == 3
    assert tsum["expected_guard_blocks"] == 1
    assert tsum["self_healed_errors"] == 2
    assert tsum["actionable_first_pass_rate"] == round(100.0 * 4 / 7, 1)

    clusters = bundle["tool_call_clusters"]
    assert all(c["tool_name"] != "eval_only_tool" for c in clusters)

    fp_scan = compute_tool_error_fingerprint("run_workflow:edge_code.scan_status", "INVALID_WORKFLOW_PARAMS", ["job_id"])
    by_fp = {c["fingerprint"]: c for c in clusters}
    assert fp_scan in by_fp
    c_scan = by_fp[fp_scan]
    assert c_scan["occurrence_count"] == 2
    assert c_scan["target_total_calls"] == 5  # 2 errors + 3 OKs across deepseek & claude
    assert c_scan["affected_workspace_count"] == 2
    assert c_scan["self_healed_count"] == 2
    assert c_scan["self_heal_rate"] == 100.0
    assert c_scan["error_family"] == "contract_friction"
    assert c_scan["validation_fields"] == ["job_id"]
    model_map = {m["model"]: m for m in c_scan["models"]}
    assert model_map["deepseek-v4-flash"]["cluster_errors"] == 2
    assert model_map["deepseek-v4-flash"]["target_calls"] == 4
    assert model_map["claude-sonnet-4"]["cluster_errors"] == 0
    assert model_map["claude-sonnet-4"]["target_first_pass_rate"] == 100.0


def test_triage_tools_four_way_classification_drift_expected_guards_and_cooldown(tmp_path: Path, capsys):
    assert classify_tool_error_code("DEVICE_OFFLINE") == "expected_guard"
    assert classify_tool_error_code("SOURCE_DISCLOSURE_NOT_AUTHORIZED") == "expected_guard"
    assert classify_tool_error_code("INVALID_WORKFLOW_PARAMS") == "contract_friction"
    assert classify_tool_error_code("TOOL_TIMEOUT") == "runtime_bug"
    assert classify_tool_error_code("TOOL_REPEAT_CAP_REACHED") == "loop_budget"

    now_iso = datetime.now(timezone.utc).isoformat()
    older_iso = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    fixed_ts = (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat()

    bundle = {
        "schema": "interviewbuddy.rsi_pull_bundle.v1",
        "pulled_at": now_iso,
        "current_release_sha": "sha-live",
        "bad_cases": [],
        "error_clusters": [],
        "tool_reliability_summary": {
            "total_calls": 40,
            "actionable_first_pass_rate": 72.5,
        },
        "tool_call_clusters": [
            # 1. Expected guard -> MUST be filtered out
            {
                "fingerprint": "tool:guard00000000001",
                "tool_name": "run_workflow",
                "tool_target": "run_workflow:edge_code.deep_scan",
                "error_code": "DEVICE_OFFLINE",
                "error_family": "expected_guard",
                "validation_fields": [],
                "occurrence_count": 12,
                "target_total_calls": 20,
                "cluster_error_rate": 60.0,
                "target_first_pass_rate": 100.0,
                "self_healed_count": 0,
                "self_heal_rate": 0.0,
                "affected_workspace_count": 4,
                "release_shas": ["sha-live"],
                "seen_on_current_release": True,
                "last_seen_at": now_iso,
                "models": [],
            },
            # 2. Contract friction across all models -> workflow / tier2_release
            {
                "fingerprint": "tool:contract00000001",
                "tool_name": "run_workflow",
                "tool_target": "run_workflow:edge_code.scan_status",
                "error_code": "INVALID_WORKFLOW_PARAMS",
                "error_family": "contract_friction",
                "validation_fields": ["job_id"],
                "occurrence_count": 6,
                "target_total_calls": 10,
                "cluster_error_rate": 60.0,
                "target_first_pass_rate": 40.0,
                "self_healed_count": 5,
                "self_heal_rate": 83.3,
                "affected_workspace_count": 3,
                "release_shas": ["sha-live"],
                "seen_on_current_release": True,
                "last_seen_at": now_iso,
                "models": [
                    {"model": "deepseek-v4-flash", "cluster_errors": 4, "target_calls": 6, "target_first_pass_rate": 33.3},
                    {"model": "qwen3-max", "cluster_errors": 2, "target_calls": 4, "target_first_pass_rate": 50.0},
                ],
            },
            # 3. Runtime bug -> bugfix / tier2_bugfix
            {
                "fingerprint": "tool:runtime000000001",
                "tool_name": "code_read_slices",
                "tool_target": "code_read_slices",
                "error_code": "TOOL_TIMEOUT",
                "error_family": "runtime_bug",
                "validation_fields": [],
                "occurrence_count": 4,
                "target_total_calls": 10,
                "cluster_error_rate": 40.0,
                "target_first_pass_rate": 60.0,
                "self_healed_count": 0,
                "self_heal_rate": 0.0,
                "affected_workspace_count": 2,
                "release_shas": ["sha-live"],
                "seen_on_current_release": True,
                "last_seen_at": now_iso,
                "models": [],
            },
            # 4. Cross-model drift (only flash fails; sonnet 100% first-pass) -> react / tier1_config
            {
                "fingerprint": "tool:drift00000000001",
                "tool_name": "propose_resource_change",
                "tool_target": "propose_resource_change:project.import_url",
                "error_code": "INVALID_OP_PARAMS",
                "error_family": "contract_friction",
                "validation_fields": ["url"],
                "occurrence_count": 4,
                "target_total_calls": 10,
                "cluster_error_rate": 40.0,
                "target_first_pass_rate": 60.0,
                "self_healed_count": 2,
                "self_heal_rate": 50.0,
                "affected_workspace_count": 2,
                "release_shas": ["sha-live"],
                "seen_on_current_release": True,
                "last_seen_at": now_iso,
                "models": [
                    {"model": "deepseek-v4-flash", "cluster_errors": 4, "target_calls": 5, "target_first_pass_rate": 20.0},
                    {"model": "claude-sonnet-4", "cluster_errors": 0, "target_calls": 5, "target_first_pass_rate": 100.0},
                ],
            },
            # 5. Stale release -> filtered out
            {
                "fingerprint": "tool:stale00000000001",
                "tool_name": "load_skill",
                "tool_target": "load_skill:mock",
                "error_code": "UNKNOWN_SKILL",
                "error_family": "contract_friction",
                "occurrence_count": 5,
                "target_total_calls": 5,
                "affected_workspace_count": 2,
                "release_shas": ["sha-old"],
                "seen_on_current_release": False,
                "last_seen_at": older_iso,
                "models": [],
            },
            # 6. Already fixed before last_seen -> skipped; 7. In cooldown -> skipped
            {
                "fingerprint": "tool:fixed00000000001",
                "tool_name": "get_resource",
                "tool_target": "get_resource:exam",
                "error_code": "RESOURCE_NOT_FOUND",
                "error_family": "contract_friction",
                "occurrence_count": 3,
                "target_total_calls": 10,
                "affected_workspace_count": 1,
                "release_shas": ["sha-live"],
                "seen_on_current_release": True,
                "last_seen_at": older_iso,
                "models": [],
            },
            {
                "fingerprint": "tool:cool000000000001",
                "tool_name": "web_search",
                "tool_target": "web_search",
                "error_code": "WEB_SEARCH_TURN_CAP_REACHED",
                "error_family": "loop_budget",
                "occurrence_count": 5,
                "target_total_calls": 10,
                "affected_workspace_count": 2,
                "release_shas": ["sha-live"],
                "seen_on_current_release": True,
                "last_seen_at": now_iso,
                "models": [],
            },
        ],
    }

    ledger_entries = [
        {"run_id": "r-fixed", "verdict": "KEEP", "ts": fixed_ts, "error_fingerprint": "tool:fixed00000000001"},
        {"run_id": "r-cool", "verdict": "ROLLED_BACK", "ts": fixed_ts, "error_fingerprint": "tool:cool000000000001"},
    ]

    tri = rsi_cli.triage_tool_call_clusters(bundle, ledger_entries=ledger_entries, top_k=5)
    assert tri["expected_guard_count"] == 1
    assert tri["stale_release_count"] == 1
    assert tri["already_fixed_count"] == 1
    assert tri["skipped_cooldown_count"] == 1
    assert tri["actionable_count"] == 3

    act_by_fp = {c["fingerprint"]: c for c in tri["actionable_clusters"]}
    assert act_by_fp["tool:contract00000001"]["verdict_class"] == "TOOL_CONTRACT_FRICTION"
    assert act_by_fp["tool:contract00000001"]["target_domain"] == "workflow"
    assert act_by_fp["tool:contract00000001"]["recommended_tier"] == "tier2_release"

    assert act_by_fp["tool:runtime000000001"]["verdict_class"] == "TOOL_RUNTIME_BUG"
    assert act_by_fp["tool:runtime000000001"]["target_domain"] == "bugfix"
    assert act_by_fp["tool:runtime000000001"]["recommended_tier"] == "tier2_bugfix"

    assert act_by_fp["tool:drift00000000001"]["verdict_class"] == "TOOL_MODEL_DRIFT"
    assert act_by_fp["tool:drift00000000001"]["target_domain"] == "react"
    assert act_by_fp["tool:drift00000000001"]["recommended_tier"] == "tier1_config"
    assert act_by_fp["tool:drift00000000001"]["drifting_models"] == ["deepseek-v4-flash"]
    assert act_by_fp["tool:drift00000000001"]["healthy_reference_models"] == ["claude-sonnet-4"]

    # Also surfaced in top-level `triage_pull_bundle`
    overall = rsi_cli.triage_pull_bundle(bundle, ledger_entries=ledger_entries, top_k=3)
    assert overall["tool_reliability_summary"]["actionable_count"] == 3
    assert overall["tool_reliability_summary"]["expected_guard_count"] == 1

    # End-to-end CLI subcommand `triage-tools`
    bundle_path = tmp_path / "pull-test.json"
    ledger_path = tmp_path / "ledger.jsonl"
    bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
    ledger_path.write_text("\n".join(json.dumps(e) for e in ledger_entries) + "\n", encoding="utf-8")

    rc = rsi_cli.main(["--ledger", str(ledger_path), "triage-tools", "--input", str(bundle_path), "--top-k", "5"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["actionable_count"] == 3
    assert cli_out["expected_guard_count"] == 1


@pytest.mark.asyncio
async def test_review_hardening_secret_redaction_polymorphic_heal_and_taxonomy_parity(tool_rel_factory):
    from app.ai.rsi import tool_reliability as tr_mod
    from app.platform.security.chat_secret_guard import redact_telemetry_text

    # 1. Server vs CLI taxonomy sets must remain 100% identical & pairwise disjoint
    assert tr_mod.EXPECTED_GUARD_ERROR_CODES == rsi_cli._TOOL_EXPECTED_GUARD_CODES
    assert tr_mod.CONTRACT_FRICTION_ERROR_CODES == rsi_cli._TOOL_CONTRACT_FRICTION_CODES
    assert tr_mod.RUNTIME_BUG_ERROR_CODES == rsi_cli._TOOL_RUNTIME_BUG_CODES
    assert tr_mod.LOOP_BUDGET_ERROR_CODES == rsi_cli._TOOL_LOOP_BUDGET_CODES
    sets = [
        tr_mod.EXPECTED_GUARD_ERROR_CODES,
        tr_mod.CONTRACT_FRICTION_ERROR_CODES,
        tr_mod.RUNTIME_BUG_ERROR_CODES,
        tr_mod.LOOP_BUDGET_ERROR_CODES,
    ]
    assert sum(len(s) for s in sets) == len(set().union(*sets))

    # 2. Correct real tool names + secret/PII sanitization in extract_tool_target & extract_validation_fields
    assert extract_tool_target("propose_settings_patch", {"path": "session.write_mode"}) == "propose_settings_patch:session.write_mode"
    assert extract_tool_target("get_settings", {"scope": "study"}) == "get_settings:study"
    assert extract_tool_target("ui_navigate", {"target": "/settings?tab=devices&token=secret"}) == "ui_navigate:/settings"
    assert extract_tool_target("call_local_plugin", {"plugin_id": "git", "tool_name": "status"}) == "call_local_plugin:git.status"
    assert extract_tool_target("render_visual", {"kind": "mermaid"}) == "render_visual:mermaid"
    assert "sk-proj-" not in extract_tool_target("run_workflow", {"workflow": "sk-proj-1234567890abcdefghij1234", "action": "user@example.com"})
    assert "user@example.com" not in extract_tool_target("run_workflow", {"workflow": "edge_code", "action": "user@example.com"})
    assert extract_validation_fields([
        {"field": "slices.0.path", "type": "missing"},
        {"field": "sk-proj-1234567890abcdefghij1234", "type": "extra_forbidden"},
    ]) == ["<extra_field>", "slices.*.path"]

    # 3. Pre-truncation secret & PII scrubbing (straddling max_len=180 boundary)
    raw_secret_blob = "x" * 165 + " Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.sig123456 email=a@b.com phone=13800138000"
    redacted = redact_telemetry_text(raw_secret_blob, max_len=180)
    assert "eyJhbGci" not in redacted
    assert "a@b.com" not in redacted
    assert "13800138000" not in redacted

    # 4. Polymorphic run_workflow unrelated success must NOT mark failed sub-target as self-healed,
    #    and RAW_SECRET_REJECTED must suppress arguments/result previews entirely.
    factory, ws = tool_rel_factory
    turn = {
        "row": SimpleNamespace(id=442, workspace_id=ws.id, active_mode="coach"),
        "message_id": 99442,
        "attempt": 1,
        "action": "ask",
        "question": "test polymorphic and secret suppression",
        "coach": {"mode": "coach"},
        "sources": [],
    }
    trace_dict = {
        "latency": {"finalizing_ms": 1000},
        "calls": [{"reported_model": "deepseek-v4-flash", "elapsed_ms": 500, "outcome": "completed"}],
        "agent_react": {
            "rounds_used": 2,
            "tool_calls_executed": 3,
            "stop_reason": "completed",
            "steps": [
                {
                    "round": 1, "tool": "run_workflow", "tool_target": "run_workflow:edge_code.deep_scan",
                    "side_effect_level": "PROPOSAL_WRITE", "status": "error", "elapsed_ms": 5,
                    "error_code": "INVALID_WORKFLOW_PARAMS", "validation_fields": ["repo"],
                    "arguments_preview": '{"api_key": "supersecretvalue999"}',
                    "result_preview": "contact alice@example.com",
                },
                {
                    "round": 1, "tool": "run_workflow", "tool_target": "run_workflow:grill.start",
                    "side_effect_level": "PROPOSAL_WRITE", "status": "ok", "elapsed_ms": 10,
                    "error_code": None, "validation_fields": [],
                },
                {
                    "round": 1, "tool": "run_workflow", "tool_target": "run_workflow:edge_code.deep_scan",
                    "side_effect_level": "PROPOSAL_WRITE", "status": "error", "elapsed_ms": 2,
                    "error_code": "RAW_SECRET_REJECTED", "validation_fields": [],
                    "arguments_preview": "sk-ant-secretvalue1234567890",
                    "result_preview": "rejected secret",
                },
            ],
        },
    }
    await persist_chat_otel_trace(turn, trace_dict, status="completed", trace_sink=_TestTraceSink(factory))
    trace_id = trace_dict["trace_db_id"]
    async with factory() as session:
        spans = (
            await session.scalars(
                select(TraceSpan).where(TraceSpan.trace_id == trace_id, TraceSpan.span_kind == "TOOL").order_by(TraceSpan.id.asc())
            )
        ).all()
        assert len(spans) == 3
        s_param, _s_grill, s_secret = spans
        assert s_param.detail["tool_self_healed"] is False
        assert "supersecretvalue999" not in (s_param.detail.get("arguments_preview") or "")
        assert "alice@example.com" not in (s_param.detail.get("result_preview") or "")
        assert "arguments_preview" not in s_secret.detail
        assert "result_preview" not in s_secret.detail
        await session.execute(delete(Trace).where(Trace.id == trace_id))
        await session.commit()

    # 5. Explicit empty `tool_call_clusters: []` must NOT fall back to legacy bad_cases synthesis
    empty_modern = {
        "pulled_at": datetime.now(timezone.utc).isoformat(),
        "tool_call_clusters": [],
        "bad_cases": [{"source": "system_diagnostic", "category": "study_chat", "repro_excerpt": {"validation": [{"passed": False, "tool": "run_workflow", "error_code": "TOOL_TIMEOUT"}]}}],
    }
    assert rsi_cli.triage_tool_call_clusters(empty_modern)["total_clusters"] == 0


@pytest.mark.asyncio
async def test_slice3_overview_cohort_attribution_and_watchdog_tool_guardrails(tool_rel_factory):
    from app.ai.rsi.attribution import build_rsi_overview, compute_experiment_comparison
    from app.ai.rsi.tool_reliability import summarize_tool_spans_for_cohort
    from app.ai.rsi.watchdog import evaluate_guardrails
    from app.models.rsi import RsiExperiment

    factory, ws = tool_rel_factory
    now = datetime.now(timezone.utc)

    async with factory.begin() as session:
        exp = RsiExperiment(
            slug=f"tool-rel-soak-{uuid4().hex[:6]}",
            tier=RsiExperiment.TIER_2,
            target_domain="workflow",
            hypothesis="Verify tool error cohort comparison and Watchdog guardrail",
            status=RsiExperiment.STATUS_SOAK,
            release_sha="sha-cand-3a",
            baseline_release_sha="sha-base-3a",
            created_at=now - timedelta(hours=1),
        )
        session.add(exp)
        await session.flush()
        exp_id = exp.id

        # Baseline release: 16 OK + 4 DEVICE_OFFLINE expected guards = 20 total (0% actionable error)
        tr_base = Trace(
            short_code=f"TR-TOOLREL-{uuid4().hex[:6]}",
            workspace_id=ws.id,
            kind="study_chat",
            title="base",
            status=Trace.STATUS_SUCCESS,
            release_sha="sha-base-3a",
            is_eval=False,
            started_at=now - timedelta(hours=2),
        )
        # Candidate release: 15 OK + 5 INVALID_WORKFLOW_PARAMS = 20 total (25% actionable error, after exp.created_at)
        tr_cand = Trace(
            short_code=f"TR-TOOLREL-{uuid4().hex[:6]}",
            workspace_id=ws.id,
            kind="study_chat",
            title="cand",
            status=Trace.STATUS_SUCCESS,
            release_sha="sha-cand-3a",
            is_eval=False,
            started_at=now - timedelta(minutes=5),
        )
        # Tier 1 canary trace + eval trace (eval trace MUST be ignored)
        tr_t1 = Trace(
            short_code=f"TR-TOOLREL-{uuid4().hex[:6]}",
            workspace_id=ws.id,
            kind="study_chat",
            title="t1-canary",
            status=Trace.STATUS_SUCCESS,
            experiment_id=exp_id,
            variant="canary",
            is_eval=False,
            started_at=now - timedelta(minutes=3),
        )
        tr_eval_cand = Trace(
            short_code=f"TR-TOOLREL-{uuid4().hex[:6]}",
            workspace_id=ws.id,
            kind="study_chat",
            title="eval-cand",
            status=Trace.STATUS_SUCCESS,
            release_sha="sha-cand-3a",
            is_eval=True,
            started_at=now - timedelta(minutes=4),
        )
        session.add_all([tr_base, tr_cand, tr_t1, tr_eval_cand])
        await session.flush()

        spans = []
        for _ in range(16):
            spans.append(TraceSpan(trace_id=tr_base.id, span_kind="TOOL", name="tool.run_workflow", status="OK", duration_ms=10, started_at=now - timedelta(hours=2), detail={"tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.scan_status", "tool_status": "ok"}))
        for _ in range(4):
            spans.append(TraceSpan(trace_id=tr_base.id, span_kind="TOOL", name="tool.run_workflow", status="ERROR", duration_ms=5, started_at=now - timedelta(hours=2), detail={"tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.deep_scan", "tool_status": "error", "error_code": "DEVICE_OFFLINE"}))
        for _ in range(15):
            spans.append(TraceSpan(trace_id=tr_cand.id, span_kind="TOOL", name="tool.run_workflow", status="OK", duration_ms=10, started_at=now - timedelta(minutes=5), detail={"tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.scan_status", "tool_status": "ok"}))
        for _ in range(5):
            spans.append(TraceSpan(trace_id=tr_cand.id, span_kind="TOOL", name="tool.run_workflow", status="ERROR", duration_ms=2, started_at=now - timedelta(minutes=5), detail={"tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.scan_status", "tool_status": "error", "error_code": "INVALID_WORKFLOW_PARAMS", "validation_fields": ["job_id"]}))
        for _ in range(2):
            spans.append(TraceSpan(trace_id=tr_t1.id, span_kind="TOOL", name="tool.run_workflow", status="ERROR", duration_ms=3, started_at=now - timedelta(minutes=3), detail={"tool_name": "run_workflow", "tool_target": "run_workflow:edge_code.deep_scan", "tool_status": "error", "error_code": "DEVICE_OFFLINE"}))
        spans.append(TraceSpan(trace_id=tr_eval_cand.id, span_kind="TOOL", name="tool.run_workflow", status="ERROR", duration_ms=1, started_at=now - timedelta(minutes=4), detail={"tool_name": "run_workflow", "tool_target": "run_workflow:eval_leak", "tool_status": "error", "error_code": "TOOL_EXECUTION_FAILED"}))
        session.add_all(spans)

    try:
        async with factory() as session:
            # Empty selector short-circuits safely with zero calls
            empty_cohort = await summarize_tool_spans_for_cohort(session, since=now - timedelta(hours=1))
            assert empty_cohort["tool_calls"] == 0
            assert empty_cohort["tool_actionable_error_rate_pct"] is None

            # Tier 1 variant filter excludes expected guard blocks from actionable errors
            t1_cohort = await summarize_tool_spans_for_cohort(
                session, since=now - timedelta(hours=1), experiment_id=exp_id, variant="canary",
            )
            assert t1_cohort["tool_calls"] == 2
            assert t1_cohort["tool_expected_guard_blocks"] == 2
            assert t1_cohort["tool_actionable_errors"] == 0
            assert t1_cohort["tool_actionable_error_rate_pct"] == 0.0

            exp_row = await session.get(RsiExperiment, exp_id)
            assert exp_row is not None
            comp = await compute_experiment_comparison(session, exp_row, window_hours=24)
            assert comp["control"]["tool_calls"] == 20
            assert comp["control"]["tool_actionable_errors"] == 0
            assert comp["control"]["tool_expected_guard_blocks"] == 4
            assert comp["control"]["tool_actionable_error_rate_pct"] == 0.0
            # tr_eval_cand (is_eval=True) MUST be excluded so canary tool_calls stays 20 (not 21)
            assert comp["canary"]["tool_calls"] == 20
            assert comp["canary"]["tool_actionable_errors"] == 5
            assert comp["canary"]["tool_actionable_error_rate_pct"] == 25.0
            assert comp["deltas"]["tool_actionable_error_rate_pp"] == 25.0

            # Watchdog breaches cleanly on +25pp actionable tool error surge (N=20 >= 15)
            verdict = evaluate_guardrails(comp, tier=RsiExperiment.TIER_2)
            assert verdict["breached"] is True
            assert any(r.startswith("tool_error_rate_delta:") for r in verdict["reasons"])

            # Under min sample threshold (N < 15) -> must NOT breach
            small_comp = {
                "canary": {"tool_calls": 10, "tool_actionable_error_rate_pct": 50.0},
                "deltas": {"tool_actionable_error_rate_pp": 50.0},
            }
            assert evaluate_guardrails(small_comp, tier=RsiExperiment.TIER_2)["breached"] is False

            # All-expected-guard cohort (20 calls, 0% actionable error) -> must NOT breach
            guard_only = {
                "canary": {"tool_calls": 20, "tool_expected_guard_blocks": 20, "tool_actionable_error_rate_pct": 0.0},
                "deltas": {"tool_actionable_error_rate_pp": 0.0},
            }
            assert evaluate_guardrails(guard_only, tier=RsiExperiment.TIER_2)["breached"] is False

            # Tier 1 moderate surge/abs held by low workspace diversity; catastrophic bypasses hold
            t1_held = evaluate_guardrails(
                {
                    "canary": {"distinct_workspaces": 1, "distinct_sessions": 2, "tool_calls": 20, "tool_actionable_error_rate_pct": 40.0},
                    "deltas": {"tool_actionable_error_rate_pp": 15.0},
                },
                tier=RsiExperiment.TIER_1,
            )
            assert t1_held["breached"] is False
            assert any(w.startswith("tool_error_rate_delta_held_by_low_ws:") for w in t1_held["warnings"])
            assert any(w.startswith("tool_error_rate_abs_held_by_low_ws:") for w in t1_held["warnings"])

            t1_catastrophic = evaluate_guardrails(
                {
                    "canary": {"distinct_workspaces": 1, "distinct_sessions": 2, "tool_calls": 20, "tool_actionable_error_rate_pct": 65.0},
                    "deltas": {"tool_actionable_error_rate_pp": 30.0},
                },
                tier=RsiExperiment.TIER_1,
            )
            assert t1_catastrophic["breached"] is True
            assert any(r.startswith("tool_error_rate_delta:") for r in t1_catastrophic["reasons"])
            assert any(r.startswith("tool_error_rate_abs:") for r in t1_catastrophic["reasons"])

            # /ops/rsi/overview surfaces non-empty actionable top_clusters (excluding DEVICE_OFFLINE)
            overview = await build_rsi_overview(session, days=14)
            tr_block = overview["tool_reliability"]
            assert tr_block["summary"]["total_calls"] >= 40
            assert tr_block["summary"]["expected_guard_blocks"] >= 4
            assert len(tr_block["top_clusters"]) >= 1
            assert all(c["error_family"] != "expected_guard" for c in tr_block["top_clusters"])
            assert any(c["error_code"] == "INVALID_WORKFLOW_PARAMS" for c in tr_block["top_clusters"])
    finally:
        async with factory.begin() as clean:
            await clean.execute(delete(RsiExperiment).where(RsiExperiment.id == exp_id))


