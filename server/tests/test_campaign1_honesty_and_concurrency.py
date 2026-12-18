"""Campaign 1B-1 Worker C TDD suite: tool honesty, locks, concurrency, and state-machine invariants."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models import (
    BackgroundTask,
    Device,
    Exam,
    ExamQuestion,
    Project,
    ProjectAnalysis,
    Question,
    ScoringRun,
    ScoringStep,
    Skill,
    StudyMessage,
    StudySession,
    ToolInvocation,
    Trace,
    TraceSpan,
    Workspace,
)
from app.models.rsi import RsiEvalJob, RsiExperiment, RsiOnlineEval
from app.models.study_notes import StudyCard, StudyNote, StudyNoteVersion


@pytest.mark.asyncio
async def test_t2_01_t3_01_ws_llm_dispatch_epoch_and_cancel_cleanup() -> None:
    from app.domains.devices.ws_hub import EdgeWsHub
    from app.domains.devices.ws_llm_dispatch import dispatch_edge_llm_via_hub

    hub = EdgeWsHub()
    sent_frames: list[dict[str, Any]] = []
    send_started = asyncio.Event()
    send_release = asyncio.Event()

    async def _send_ok(frame: dict[str, Any]) -> None:
        sent_frames.append(frame)
        req_id = frame.get("request_id")
        if frame.get("type") == "rpc_request" and req_id:
            pending = hub._pending_rpcs[req_id]
            assert pending.connection_epoch == 2
            hub.handle_rpc_frame(
                101,
                {"type": "rpc_result", "request_id": req_id, "result": {"content": "ok"}},
            )

    async def _noop_close(_c: int, _r: str) -> None:
        return None

    # Register twice so connection_epoch == 2
    await hub.register_connection(
        device_id=101, workspace_id=1, account_id=None, device_name="d1",
        send_json=_send_ok, close_ws=_noop_close,
    )
    conn2 = await hub.register_connection(
        device_id=101, workspace_id=1, account_id=None, device_name="d1",
        send_json=_send_ok, close_ws=_noop_close,
    )
    assert conn2.connection_epoch == 2
    res = await dispatch_edge_llm_via_hub(
        hub, workspace_id=1, device_id=101, provider="openai", model="gpt-4o", payload={"messages": []},
    )
    assert res["ok"] is True
    assert sent_frames[0]["connection_epoch"] == 2

    # Now cancel DURING conn.send_json -> must pop _pending_rpcs and clean up drain_task
    async def _send_hang(frame: dict[str, Any]) -> None:
        send_started.set()
        await send_release.wait()

    await hub.register_connection(
        device_id=102, workspace_id=1, account_id=None, device_name="d2",
        send_json=_send_hang, close_ws=_noop_close,
    )
    before_tasks = set(asyncio.all_tasks())
    task = asyncio.create_task(
        dispatch_edge_llm_via_hub(
            hub, workspace_id=1, device_id=102, provider="openai", model="gpt-4o", payload={"messages": []},
        )
    )
    await asyncio.wait_for(send_started.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert not hub._pending_rpcs, "Cancelled send_json leaked PendingRpc entry"
    leaked = [t for t in (asyncio.all_tasks() - before_tasks) if not t.done()]
    assert not leaked, f"Cancelled send_json leaked background tasks: {leaked}"


@pytest.mark.asyncio
async def test_t3_03_devices_ws_ping_error_still_unregisters_connection(db_session, test_workspace, monkeypatch) -> None:
    from app.api.v1 import devices as devices_api
    from app.domains.devices.ws_hub import get_edge_ws_hub

    hub = get_edge_ws_hub()
    hub.clear()
    dev = Device(
        workspace_id=test_workspace.id,
        name="ping-fail-dev",
        token_prefix=f"ib_dev_{uuid4().hex[:8]}",
        token_hash=uuid4().hex * 2,
        scopes_json=["tasks:pull"],
        capabilities_json=["wss"],
    )
    db_session.add(dev)
    await db_session.commit()

    ping_called = asyncio.Event()
    receive_release = asyncio.Event()

    async def _fake_auth(_s, _tok, **_kw):
        return dev

    orig_sleep = asyncio.sleep

    async def _fast_sleep(_sec: float) -> None:
        await orig_sleep(0.01)

    orig_send_ping = hub.send_ping
    calls = 0

    async def _failing_ping(device_id: int) -> None:
        nonlocal calls
        calls += 1
        if calls >= 2:
            ping_called.set()
            raise RuntimeError("ping transport broken")
        await orig_send_ping(device_id)

    class _FakeWebSocket:
        headers = {"authorization": "Bearer fake"}
        query_params: dict[str, str] = {}

        async def accept(self) -> None:
            return None

        async def send_json(self, _payload: dict[str, Any]) -> None:
            return None

        async def receive_text(self) -> str:
            await asyncio.wait_for(receive_release.wait(), timeout=2.0)
            from fastapi import WebSocketDisconnect

            raise WebSocketDisconnect()

        async def close(self, code: int = 1000, reason: str = "") -> None:
            return None

    monkeypatch.setattr(devices_api, "authenticate_device_token", _fake_auth)
    monkeypatch.setattr(devices_api.asyncio, "sleep", _fast_sleep)
    monkeypatch.setattr(hub, "send_ping", _failing_ping)

    ws_task = asyncio.create_task(devices_api.device_outbound_ws_endpoint(_FakeWebSocket()))  # type: ignore[arg-type]
    try:
        await asyncio.wait_for(ping_called.wait(), timeout=2.0)
        await asyncio.sleep(0.05)
        receive_release.set()
        await asyncio.wait_for(ws_task, timeout=2.0)
        assert not hub.is_connected(dev.id), "Connection remained registered after ping_task failure!"
    finally:
        hub.clear()


@pytest.mark.asyncio
async def test_t1_11_edge_deep_scan_enforces_workspace_isolation(db_session, test_workspace) -> None:
    from app.domains.project.edge_deep_scan import EdgeDeepScanJobStore

    store = EdgeDeepScanJobStore()
    store.register_job(
        "scan_ws_iso",
        workspace_id=test_workspace.id,
        session_id=None,
        device_id=None,
        repo_alias="repo-a",
        mode="full",
    )
    other_ws = test_workspace.id + 999
    store.record_progress("scan_ws_iso", 77, {"stage": "hacked", "detail": "evil"}, workspace_id=other_ws)
    snap = store.get_job("scan_ws_iso", workspace_id=test_workspace.id)
    assert snap is not None
    assert snap["stage"] != "hacked" and snap["device_id"] is None

    done_wrong = await store.record_completion(
        db_session,
        job_id="scan_ws_iso",
        device_id=77,
        workspace_id=other_ws,
        status="failed",
        result={"ok": False, "message": "wrong tenant"},
    )
    assert done_wrong is None
    assert store.get_job("scan_ws_iso", workspace_id=test_workspace.id)["status"] == "running"

    store.record_progress("scan_ws_iso", 88, {"stage": "mapping", "detail": "ok"}, workspace_id=test_workspace.id)
    assert store.get_job("scan_ws_iso", workspace_id=test_workspace.id)["stage"] == "mapping"


@pytest.mark.asyncio
async def test_t2_03_mastery_gate_lock_ordering_and_timeout_budget(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.harness.tools.generic.workflow_tool import RUN_WORKFLOW_SPEC, RunWorkflowArgs, run_workflow_tool
    from app.ai.harness.tools.registry import AgentToolContext
    from app.domains.study.curriculum.importer import CurriculumCardIn, CurriculumLessonIn, import_curriculum_items
    from app.domains.study.curriculum.mastery_gate import (
        _load_active_target_cards,
        evaluate_mastery_gate,
        record_mastery_turn,
        start_mastery_gate,
    )
    from app.entrypoints import capability_plugins

    capability_plugins.bootstrap_all_plugins(reset=False)
    res = await import_curriculum_items(
        db_session,
        test_workspace,
        [
            CurriculumLessonIn(
                external_key=f"c1_mg_{uuid4().hex[:6]}",
                title="Mastery Gate Concurrency",
                body_markdown="## Sec 1\nBody text.",
                cards=[
                    CurriculumCardIn(external_card_key="k1", question="Q1", answer="A1", knowledge_point="KP1"),
                    CurriculumCardIn(external_card_key="k2", question="Q2", answer="A2", knowledge_point="KP2"),
                ],
            )
        ],
    )
    note_id = res["items"][0]["note_id"]

    # Check ORDER BY id ASC when lock=True
    executed_sql: list[str] = []
    sync_engine = db_session.bind.sync_engine

    def _capture(_conn, _cursor, statement, _params, _ctx, _many):
        executed_sql.append(statement)

    event.listen(sync_engine, "before_cursor_execute", _capture)
    try:
        cards = await _load_active_target_cards(db_session, test_workspace.id, note_id, [], lock=True)
        assert len(cards) == 2
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture)
    lock_queries = [q for q in executed_sql if "FOR UPDATE" in q.upper() and "study_cards" in q.lower()]
    assert lock_queries and "ORDER BY" in lock_queries[-1].upper()

    sess = StudySession(workspace_id=test_workspace.id, title="MG Timeout", context={})
    db_session.add(sess)
    await db_session.flush()
    await start_mastery_gate(db_session, test_workspace.id, sess.id, note_id=note_id)
    await record_mastery_turn(db_session, test_workspace.id, sess.id, round_no=1, question_text="Q1", user_answer="Ans")
    await db_session.commit()

    captured_timeout: dict[str, float] = {}

    async def _timeout_structured(self, _msgs, _schema, **kwargs):
        captured_timeout["timeout"] = float(kwargs.get("timeout") or 0)
        raise asyncio.TimeoutError()

    from app.ai.llm.adapter import AgentAdapter

    monkeypatch.setattr(AgentAdapter, "complete_structured", _timeout_structured)
    ds_cfg = {"provider": "deepseek", "model": "deepseek-chat", "api_key": "sk-test-fake", "base_url": "https://api.deepseek.com/v1"}
    direct = await evaluate_mastery_gate(db_session, test_workspace.id, sess.id, llm_config_override=ds_cfg)
    assert captured_timeout["timeout"] <= 45.0
    assert captured_timeout["timeout"] * 2 < float(RUN_WORKFLOW_SPEC.timeout_seconds or 165.0)
    assert direct["ok"] is False and direct.get("error_code") == "MASTERY_GATE_TIMEOUT"

    # Via run_workflow_tool -> normalized to status="error"
    monkeypatch.setattr(AgentAdapter, "_effective_for_workspace", lambda self, _ws, session=None: asyncio.sleep(0, result=ds_cfg))
    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=sess.id, channel="web", is_owner=True)
    wf_out = await run_workflow_tool(
        db_session, ctx, RunWorkflowArgs(workflow="study_mastery", action="evaluate", params={}),
    )
    assert wf_out["ok"] is False
    assert wf_out["status"] == "error"
    assert wf_out["error_code"] == "MASTERY_GATE_TIMEOUT"


@pytest.mark.asyncio
async def test_t2_04_systemic_non_error_failure_semantics(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.harness.loop.react_helpers import DEFAULT_REACT_BUDGET, execute_single_agent_tool
    from app.ai.harness.tools.generic import exec_tools
    from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs
    from app.ai.rsi.tool_reliability import collect_tool_call_clusters, summarize_tool_spans_for_cohort
    from app.ai.telemetry.chat_trace import _build_tool_span_detail, _emit_llm_and_tool_spans

    class _NoArgs(StrictToolArgs):
        pass

    async def _failing_custom_status(session, _ctx, _args):
        # Write a dirty row to prove react_helpers rolls back on non-"error" ok=False failure!
        session.add(StudySession(workspace_id=test_workspace.id, title="SHOULD_ROLLBACK_T2_04", context={}))
        await session.flush()
        return {"ok": False, "status": "evaluation_failed", "error_code": "MASTERY_EVALUATION_FAILED"}

    async def _queued_deferred(session, _ctx, _args):
        session.add(StudySession(workspace_id=test_workspace.id, title="SHOULD_COMMIT_QUEUED_T2_04", context={}))
        await session.flush()
        return {"ok": False, "status": "queued", "pending_execution": True, "task_id": "t_123"}

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web", is_owner=True)
    reg = {
        "fail_custom": AgentToolSpec(name="fail_custom", description="x", args_model=_NoArgs, side_effect_level="PROPOSAL_WRITE", handler=_failing_custom_status),
        "queue_ok": AgentToolSpec(name="queue_ok", description="x", args_model=_NoArgs, side_effect_level="PROPOSAL_WRITE", handler=_queued_deferred),
    }

    _, step_fail, _ = await execute_single_agent_tool(
        factory, ctx, tc_id="tc1", tc_name="fail_custom", tc_arguments={}, round_no=1, registry=reg, budget=DEFAULT_REACT_BUDGET,
    )
    assert step_fail.status == "error"
    assert step_fail.error_code == "MASTERY_EVALUATION_FAILED"
    rolled_back = await db_session.scalar(select(StudySession).where(StudySession.title == "SHOULD_ROLLBACK_T2_04"))
    assert rolled_back is None, "Dirty DB write was NOT rolled back on ok=False non-'error' failure!"

    _, step_q, _ = await execute_single_agent_tool(
        factory, ctx, tc_id="tc2", tc_name="queue_ok", tc_arguments={}, round_no=1, registry=reg, budget=DEFAULT_REACT_BUDGET,
    )
    assert step_q.status == "queued"
    committed = await db_session.scalar(select(StudySession).where(StudySession.title == "SHOULD_COMMIT_QUEUED_T2_04"))
    assert committed is not None

    # chat_trace marks ok=False non-pending step as ERROR span
    tr = Trace(short_code=f"TR-C1-{uuid4().hex[:8]}", workspace_id=test_workspace.id, kind="study_chat", title="t204", status="SUCCESS", is_eval=False)
    db_session.add(tr)
    await db_session.flush()
    spans = _emit_llm_and_tool_spans(
        db_session, tr, root_span_id="root1", base_dt=datetime.now(timezone.utc), cursor_ms=0,
        calls=[{"elapsed_ms": 10, "outcome": "completed", "requested_model": "gpt-4o"}],
        react_steps=[
            {"round": 1, "tool": "run_workflow", "ok": False, "status": "evaluation_failed", "error_code": "MASTERY_EVALUATION_FAILED", "elapsed_ms": 5, "arguments_preview": "{}", "result_preview": "err"},
            {"round": 1, "tool": "sandbox_run", "ok": False, "status": "queued", "elapsed_ms": 5},
        ],
    )
    tool_spans = [s for s in spans if s.span_kind == "TOOL"]
    assert tool_spans[0].status == TraceSpan.STATUS_ERROR
    assert tool_spans[0].detail.get("result_preview") == "err"
    assert tool_spans[1].status == TraceSpan.STATUS_OK
    assert _build_tool_span_detail({"tool": "x", "ok": False, "status": "evaluation_failed", "result_preview": "diag"}, model="m", healed_info=(False, None)).get("result_preview") == "diag"

    # tool_reliability counts legacy OK span whose detail carries ok=False non-pending failure
    tr2 = Trace(short_code=f"TR-C1B-{uuid4().hex[:8]}", workspace_id=test_workspace.id, kind="study_chat", title="t204b", status="SUCCESS", is_eval=False, release_sha="sha_t204")
    db_session.add(tr2)
    await db_session.flush()
    db_session.add_all([
        TraceSpan(trace_id=tr2.id, name="tool.custom_fail", span_kind="TOOL", status=TraceSpan.STATUS_OK, duration_ms=10,
                  detail={"tool_name": "custom_fail", "tool_target": "custom_fail", "ok": False, "tool_status": "evaluation_failed", "error_code": "MASTERY_EVALUATION_FAILED"}),
        TraceSpan(trace_id=tr2.id, name="tool.queued_ok", span_kind="TOOL", status=TraceSpan.STATUS_OK, duration_ms=10,
                  detail={"tool_name": "queued_ok", "tool_target": "queued_ok", "ok": False, "tool_status": "queued"}),
    ])
    await db_session.commit()
    clusters, summary = await collect_tool_call_clusters(db_session, cutoff=datetime.now(timezone.utc) - timedelta(hours=1))
    assert summary["total_errors"] >= 1
    assert any(c["tool_name"] == "custom_fail" for c in clusters)
    assert not any(c["tool_name"] == "queued_ok" for c in clusters)
    cohort = await summarize_tool_spans_for_cohort(db_session, since=datetime.now(timezone.utc) - timedelta(hours=1), release_sha="sha_t204")
    assert cohort["tool_errors"] == 1 and cohort["tool_actionable_errors"] == 1

    # exec_tools malformed envelope -> status="error", error_code="SANDBOX_RESULT_INCOMPLETE"
    async def _bad_rpc(**_kw):
        return {"ok": True, "device_id": 1, "result": {"stdout": "missing ok and status"}}

    monkeypatch.setattr(exec_tools, "_ensure_exec_wss_gateway", lambda: (_bad_rpc, lambda _ws: True))
    bad_sb = await exec_tools._dispatch_sandbox_exec(
        db_session, ctx, task_kind="sandbox.verify_code", task_payload={"code": "print(1)"}, device_id=1,
    )
    assert bad_sb["ok"] is False and bad_sb["status"] == "error" and bad_sb["error_code"] == "SANDBOX_RESULT_INCOMPLETE"


@pytest.mark.asyncio
async def test_t2_05_device_task_create_honest_queued_not_applied(db_session, test_workspace, monkeypatch) -> None:
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    from app.ai.harness.tools.generic.resource_tools import ProposeResourceChangeArgs, propose_resource_change_tool
    from app.ai.harness.tools.registry import AgentToolContext
    from app.domains.devices.plugin import DeviceTaskCreateArgs, create_device_task_op
    from app.entrypoints import capability_plugins

    capability_plugins.bootstrap_all_plugins(reset=False)
    dev = Device(
        workspace_id=test_workspace.id, name="t205-dev",
        token_prefix=f"ib_dev_{uuid4().hex[:8]}", token_hash=uuid4().hex * 2,
        scopes_json=["tasks:pull"], capabilities_json=["codekit", "source_disclosure_v1"],
    )
    db_session.add(dev)
    await db_session.flush()
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web", is_owner=True, paired_devices=(str(dev.id),))
    direct = await create_device_task_op(
        db_session, ctx, DeviceTaskCreateArgs(kind="project.scan", params={"repo": "demo"}),
    )
    assert direct["ok"] is False
    assert direct["status"] == "queued"
    assert direct["pending_execution"] is True
    assert direct["queued"] is True
    assert direct["dispatched_to_device"] is False
    assert direct["task_id"]

    via_tool = await propose_resource_change_tool(
        db_session, ctx,
        ProposeResourceChangeArgs(kind="device_task", op="create", params={"kind": "project.scan", "params": {"repo": "demo2"}}),
    )
    assert via_tool["ok"] is False
    assert via_tool["status"] == "queued"
    assert via_tool["pending_execution"] is True
    assert via_tool["task_id"]


@pytest.mark.asyncio
async def test_t2_07_t2_08_t2_09_code_bridge_exec_and_edge_workflow_honesty(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.harness.tools.generic import exec_tools
    from app.ai.harness.tools.registry import AgentToolContext
    from app.domains.project import code_bridge, edge_code_workflow
    from app.domains.project.edge_deep_scan import get_edge_scan_job_store

    # Seed project with EMPTY snapshot
    proj = Project(
        workspace_id=test_workspace.id, name="EmptySnap",
        repo_url="https://github.com/org/empty", owner="org", repo="empty", meta={"repo_alias": "empty-repo"},
    )
    db_session.add(proj)
    await db_session.flush()
    pa = ProjectAnalysis(
        workspace_id=test_workspace.id, project_id=proj.id, request_key=f"rk_{uuid4().hex[:8]}", status="SUCCESS",
        pipeline_version="legacy", report_status="VALID", snapshot={"files": []},
    )
    db_session.add(pa)
    await db_session.commit()

    monkeypatch.setattr(code_bridge, "workspace_allows_source_transfer", lambda _s, _w: asyncio.sleep(0, result=True))
    wss_calls: list[tuple[str, dict[str, Any]]] = []
    in_flight = 0
    max_in_flight = 0

    class _FakeHub:
        def has_live_connection(self, _ws: int) -> bool:
            return True

        async def dispatch_rpc(self, *, workspace_id: int, method: str, params: dict[str, Any], **kw: Any) -> dict[str, Any]:
            nonlocal in_flight, max_in_flight
            wss_calls.append((method, dict(params)))
            if method == "read_symbol_slice":
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                await asyncio.sleep(0.05)
                in_flight -= 1
                return {"ok": True, "result": {"path": params["path"], "start_line": 1, "end_line": 1, "content": "x=1"}}
            if method == "read_skeletons":
                return {"ok": True, "result": {"skeletons": [{"path": "a.py", "symbols": []}]}}
            if method == "read_slices":
                return {"ok": True, "result": {"slices": [{"path": "a.py", "start_line": 1, "end_line": 1, "content": "x=1"}]}}
            return {"ok": True, "result": {"matches": [{"path": "a.py", "line": 1, "excerpt": "hit"}]}}

    monkeypatch.setattr(code_bridge, "get_edge_ws_hub", lambda: _FakeHub())
    bridge = code_bridge.ProjectCodeSourceBridge()
    ctx = SimpleNamespace(workspace_id=test_workspace.id, project_id=proj.id, session_id=None, account_id=None)

    sk = await bridge.read_skeletons(db_session, ctx, paths=["a.py"])
    assert sk["ok"] is True and sk.get("transport") == "wss"
    sl = await bridge.read_slices(db_session, ctx, slices=[{"path": "a.py", "start_line": 1, "end_line": 5}])
    assert sl["ok"] is True and sl.get("transport") == "wss"
    sr = await bridge.search_text(db_session, ctx, query="hit")
    assert sr["ok"] is True and sr.get("transport") == "wss"

    # Bounded concurrency (<=4, >1) for read_symbol_slice batch
    sym_slices = [{"path": f"f{i}.py", "start_line": 1, "end_line": 10, "symbol": f"fn_{i}"} for i in range(6)]
    sym_res = await bridge.read_slices(db_session, ctx, slices=sym_slices)
    assert sym_res["ok"] is True and len(sym_res["slices"]) == 6
    assert 2 <= max_in_flight <= 4, f"Expected bounded concurrent dispatch 2..4, got {max_in_flight}"

    # T2-08: run_readonly_command fails closed if body.ok is missing or non-bool
    async def _malformed_ro_rpc(**_kw):
        return {"ok": True, "device_id": 1, "result": {"stdout": "no ok field"}}

    monkeypatch.setattr(exec_tools, "_ensure_exec_wss_gateway", lambda: (_malformed_ro_rpc, lambda _ws: True))
    ro_ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web", paired_devices=("1",), online_devices=("1",))
    ro_res = await exec_tools.run_readonly_command_tool(
        db_session, ro_ctx, exec_tools.RunReadonlyCommandArgs(repo="empty-repo", argv=["git", "log", "-n", "1"]),
    )
    assert ro_res["ok"] is False and ro_res["status"] == "error" and ro_res["error_code"] == "EDGE_RPC_MALFORMED_RESULT"

    # T2-09: edge_scan_status_wf treats dev_res status in ('failed','error') with missing result dict as ok=False, status='error'
    store = get_edge_scan_job_store()
    store.clear()

    class _FailStatusHub:
        def has_live_connection(self, _ws: int) -> bool:
            return True

        async def dispatch_rpc(self, **_kw):
            return {"ok": True, "device_id": 9, "result": {"status": "failed", "detail": "crash without result dict"}}

    monkeypatch.setattr(edge_code_workflow, "get_edge_ws_hub", lambda: _FailStatusHub())
    st_res = await edge_code_workflow.edge_scan_status_wf(
        db_session, ctx, edge_code_workflow.EdgeScanStatusArgs(job_id="scan_missing_res"),
    )
    assert st_res["ok"] is False and st_res["status"] == "error"


@pytest.mark.asyncio
async def test_t2_10_hitl_approval_failure_status_and_live_runtime_caps(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.harness.tools import hitl
    from app.models.config_audit import ConfigAuditLog

    # Seed paired device to verify live RuntimeCapabilities resolution
    dev = Device(
        workspace_id=test_workspace.id, name="hitl-dev",
        token_prefix=f"ib_dev_{uuid4().hex[:8]}", token_hash=uuid4().hex * 2,
        scopes_json=["tasks:pull"], capabilities_json=["docker", "codekit"],
    )
    db_session.add(dev)
    await db_session.flush()

    inv_offline = ToolInvocation(
        workspace_id=test_workspace.id, tool_call_id="c1", tool_name="custom_offline_tool",
        side_effect_level="PROPOSAL_WRITE", idempotency_key=f"k_off_{uuid4().hex[:8]}",
        status=ToolInvocation.STATUS_PENDING, arguments_json={}, summary_json={},
    )
    inv_perm = ToolInvocation(
        workspace_id=test_workspace.id, tool_call_id="c2", tool_name="custom_perm_fail_tool",
        side_effect_level="PROPOSAL_WRITE", idempotency_key=f"k_perm_{uuid4().hex[:8]}",
        status=ToolInvocation.STATUS_PENDING, arguments_json={}, summary_json={},
    )
    db_session.add_all([inv_offline, inv_perm])
    await db_session.commit()

    async def _commit_offline(_s, _inv, _at):
        return {"ok": False, "status": "error", "error_code": "DEVICE_OFFLINE", "message": "offline"}

    async def _commit_perm(_s, _inv, _at):
        return {"ok": False, "status": "error", "error_code": "INVALID_TARGET", "message": "boom"}

    hitl.register_hitl_committer("custom_offline_tool", _commit_offline)
    hitl.register_hitl_committer("custom_perm_fail_tool", _commit_perm)

    r_off = await hitl.approve_tool_invocation(db_session, test_workspace.id, inv_offline.id, channel="web")
    assert r_off["status"] == ToolInvocation.STATUS_PENDING
    assert r_off["can_approve"] is True

    r_perm = await hitl.approve_tool_invocation(db_session, test_workspace.id, inv_perm.id, channel="web")
    assert r_perm["status"] == "FAILED"
    assert r_perm["status"] != ToolInvocation.STATUS_EXECUTED

    # Generic workflow failure must NOT create undo_supported=True audit row AND receives live paired_devices
    seen_rt: dict[str, Any] = {}
    orig_commit_generic = hitl._commit_generic_invocation

    async def _spy_generic(session, inv, *, principal, runtime, pack, confirm_text):
        seen_rt["paired"] = runtime.paired_devices
        return await orig_commit_generic(session, inv, principal=principal, runtime=runtime, pack=pack, confirm_text=confirm_text)

    monkeypatch.setattr(hitl, "_commit_generic_invocation", _spy_generic)
    from app.ai.harness.contracts import OpSpec, WorkflowSpec
    from app.ai.harness.tools.generic.errors import resolve_harness_registry
    from pydantic import BaseModel

    class _P(BaseModel):
        x: str = "a"

    async def _wf_fail(_s, _ctx, _p):
        return {"ok": False, "status": "evaluation_failed", "error_code": "WF_FAIL"}

    async def _wf_undo(_s, _ctx, _b):
        return {"ok": True}

    reg = resolve_harness_registry()
    reg.workflows.register(WorkflowSpec(name="c1_fail_wf", description="t", actions={"go": OpSpec(name="go", args_model=_P, risk="T2", handler=_wf_fail, undo=_wf_undo)}))
    inv_wf = ToolInvocation(
        workspace_id=test_workspace.id, tool_call_id="c3", tool_name="run_workflow",
        side_effect_level="PROPOSAL_WRITE", idempotency_key=f"k_wf_{uuid4().hex[:8]}",
        status=ToolInvocation.STATUS_PENDING,
        arguments_json={"workflow": "c1_fail_wf", "action": "go", "params": {"x": "a"}},
        summary_json={},
    )
    db_session.add(inv_wf)
    await db_session.commit()
    try:
        r_wf = await hitl.approve_tool_invocation(
            db_session, test_workspace.id, inv_wf.id, channel="web", pack_id="__no_pack__",
        )
    finally:
        reg.workflows._items.pop("c1_fail_wf", None)
    assert str(dev.id) in seen_rt.get("paired", ())
    assert r_wf["status"] == "FAILED"
    assert r_wf.get("audit_id") is None
    bad_audit = await db_session.scalar(select(ConfigAuditLog).where(ConfigAuditLog.action == "c1_fail_wf.go"))
    assert bad_audit is None


@pytest.mark.asyncio
async def test_t2_12_scrubbed_root_cause_messages(db_session, test_workspace, monkeypatch, tmp_path: Path) -> None:
    from app.ai.harness.mcp.client import McpEvidenceClient
    from app.ai.harness.tools.registry import AgentToolContext
    from app.ai.rsi import online_judge, watchdog
    from app.domains.project import edge_deep_scan, source_ingest

    secret = "sk-proj-secret1234567890abcdefgh"
    boom_exc = RuntimeError(f"upstream failed with {secret} on host")

    # 1. edge_deep_scan
    store = edge_deep_scan.EdgeDeepScanJobStore()
    store.register_job("scan_t212", workspace_id=test_workspace.id, session_id=None, device_id=1, repo_alias="r", mode="full")

    async def _boom_persist(*_a, **_kw):
        raise boom_exc

    monkeypatch.setattr(edge_deep_scan, "persist_deep_scan_card", _boom_persist)
    done = await store.record_completion(
        db_session, job_id="scan_t212", device_id=1, workspace_id=test_workspace.id,
        status="completed", result={"ok": True, "card": {}},
    )
    assert done is not None and "RuntimeError: upstream failed" in done["message"] and secret not in done["message"]

    # 2. mcp/client
    client = McpEvidenceClient()

    async def _boom_mem(*_a, **_kw):
        raise boom_exc

    monkeypatch.setattr(client, "_call_memory", _boom_mem)
    monkeypatch.setattr(client.gateway, "authorize_call_with_session", lambda *_a, **_kw: asyncio.sleep(0, result=None))
    mcp_res = await client.call_evidence_tool(db_session, AgentToolContext(workspace_id=test_workspace.id), "search_bank", {})
    assert "RuntimeError: upstream failed" in mcp_res["reason"] and secret not in mcp_res["reason"]

    # 3. source_ingest
    async def _boom_vet(_u, **_kw):
        return _u

    class _BoomTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise boom_exc

    monkeypatch.setattr(source_ingest, "_vet_url_hop", _boom_vet)
    out_fetch = await source_ingest.safe_fetch_external_url("https://example.com/p", transport=_BoomTransport())
    assert "RuntimeError: upstream failed" in out_fetch.error_detail and secret not in out_fetch.error_detail

    # 4 & 5. online_judge + watchdog (clean up global RSI tables in finally so shared DB stays spotless)
    from sqlalchemy import delete as _sql_delete
    from app.models.rsi import RsiExperimentEvent

    job = RsiEvalJob(
        target_kind="study_chat", target_id=f"msg:{uuid4().hex[:8]}", workspace_id=test_workspace.id,
        is_eval=False, payload_snapshot={}, status=RsiEvalJob.STATUS_RUNNING, attempts=1, max_attempts=3,
        lease_owner="w1", lease_until=datetime.now(timezone.utc) + timedelta(seconds=120),
    )
    db_session.add(job)
    exp = RsiExperiment(
        slug=f"wd-t212-{uuid4().hex[:6]}", tier=RsiExperiment.TIER_2, target_domain="prompt",
        hypothesis="h", status=RsiExperiment.STATUS_SOAK, traffic_pct=100,
        release_sha="sha_new", baseline_release_sha="sha_old", prev_backup_dir="bkp",
    )
    db_session.add(exp)
    await db_session.commit()
    job_id = int(job.id)
    exp_id = int(exp.id)

    class _BoomAdapter:
        async def complete_structured(self, *_a, **_kw):
            raise boom_exc

    try:
        await online_judge.evaluate_rsi_job(
            db_session, job, adapter=_BoomAdapter(),
            cfg_override={"provider": "openai", "model": "gpt-4o", "api_key": "sk-x", "base_url": "https://api.openai.com/v1"},
        )
        await db_session.refresh(job)
        assert job.error_message and "RuntimeError: upstream failed" in job.error_message and secret not in job.error_message

        monkeypatch.setattr(watchdog, "invoke_tier2_rollback_script", lambda *_a, **_kw: (_ for _ in ()).throw(boom_exc))
        await watchdog.run_watchdog_once(
            db_session, health_status={"healthz_consecutive_failures": 2},
            rollback_script=tmp_path / "rb.ps1", install_dir=tmp_path, dry_run=True,
        )
        ev = await db_session.scalar(
            select(RsiExperimentEvent).where(RsiExperimentEvent.experiment_id == exp_id, RsiExperimentEvent.action == "auto_rollback")
        )
        assert ev is not None
        err_str = ev.detail.get("rollback_script_error", "")
        assert "RuntimeError: upstream failed" in err_str and secret not in err_str
    finally:
        await db_session.execute(_sql_delete(RsiOnlineEval).where(RsiOnlineEval.job_id == job_id))
        await db_session.execute(_sql_delete(RsiEvalJob).where(RsiEvalJob.id == job_id))
        await db_session.execute(_sql_delete(RsiExperimentEvent).where(RsiExperimentEvent.experiment_id == exp_id))
        await db_session.execute(_sql_delete(RsiExperiment).where(RsiExperiment.id == exp_id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_t1_05_shadow_review_requires_developer_tier(db_session, test_workspace, monkeypatch) -> None:
    from app.db import get_session
    from app.main import app
    from app.models import User
    from app.models.auth import AuthAccount, AuthSession
    from app.platform.auth.security import SESSION_COOKIE_PLAIN, auth_digest

    u = User(email=f"std_{uuid4().hex[:8]}@example.com", display_name="Std User")
    db_session.add(u)
    await db_session.flush()
    acct = AuthAccount(
        username=f"std_{uuid4().hex[:10]}", display_name="Std", user_id=u.id,
        workspace_id=test_workspace.id, is_owner=False, account_tier="standard", password_hash="x",
    )
    db_session.add(acct)
    await db_session.flush()
    raw_sess = f"std_sess_{uuid4().hex}"
    db_session.add(
        AuthSession(
            token_hash=auth_digest("session", raw_sess), account_id=acct.id,
            workspace_slug=test_workspace.slug, workspace_id=test_workspace.id,
            is_owner=False, auth_method="password", expires_at=datetime.now(timezone.utc) + timedelta(hours=2),
        )
    )
    exam = Exam(workspace_id=test_workspace.id, title="Std Exam", kind="bank", status=Exam.STATUS_COMPLETED)
    db_session.add(exam)
    await db_session.commit()

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def _override_db():
        async with factory() as s:
            yield s

    monkeypatch.setitem(app.dependency_overrides, get_session, _override_db)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test/api/v1",
            cookies={SESSION_COOKIE_PLAIN: raw_sess},
            headers={"X-Workspace": test_workspace.slug},
        ) as client:
            r_post = await client.post(f"/exams/{exam.id}/shadow-review", json={})
            r_get = await client.get(f"/exams/{exam.id}/shadow-reviews")
            assert r_post.status_code == 403 and r_post.json()["detail"]["code"] == "DEVELOPER_TIER_REQUIRED"
            assert r_get.status_code == 403 and r_get.json()["detail"]["code"] == "DEVELOPER_TIER_REQUIRED"
    finally:
        from sqlalchemy import delete

        await db_session.execute(delete(AuthSession).where(AuthSession.account_id == acct.id))
        await db_session.execute(delete(AuthAccount).where(AuthAccount.id == acct.id))
        await db_session.execute(delete(User).where(User.id == u.id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_t3_04_t3_10_t3_12_assessment_atomicity_double_retry_and_cancel_trace(
    db_session, test_workspace, monkeypatch,
) -> None:
    from app.domains.assessment import jobs as assessment_jobs
    from app.domains.assessment.live_tasks import lifecycle, persistence, state

    # T3-12: jobs.cancel finalizes RUNNING Trace as FAILED/CANCELLED
    tr = Trace(short_code=f"TR-CAN-{uuid4().hex[:8]}", workspace_id=test_workspace.id, kind="assessment_scoring", title="sc", status="RUNNING")
    db_session.add(tr)
    exam = Exam(workspace_id=test_workspace.id, title="Cancel Exam", kind="bank", status="SCORING")
    db_session.add(exam)
    await db_session.flush()
    run = ScoringRun(
        exam_id=exam.id, workspace_id=test_workspace.id, generation=1, status="RUNNING",
        mode="OFFICIAL", judge_version="v1", model_fingerprint="fp", input_hash="ih", trace_id=tr.id, meta={},
    )
    db_session.add(run)
    await db_session.flush()
    exam.active_scoring_run_id = run.id
    await db_session.commit()

    await assessment_jobs.cancel(db_session, test_workspace, exam)
    await db_session.commit()
    await db_session.refresh(tr)
    assert tr.status == "FAILED" and tr.fail_reason == "CANCELLED"

    # T3-10: concurrent retry_live_exam_task cannot create two replacement tasks
    tid = f"task_retry_{uuid4().hex[:8]}"
    bt = BackgroundTask(
        id=tid, workspace_id=test_workspace.id, kind=BackgroundTask.KIND_AI_LIVE_EXAM,
        status=BackgroundTask.STATUS_FAILED, title="Failed Live", target_count=3,
        config_json={"interview_agent": {"mode": "test", "source": "ai_live", "topic": "RAG", "question_types": ["single_choice"]}, "question_count": 3, "duration_minutes": 15},
    )
    db_session.add(bt)
    await db_session.commit()

    created_calls: list[str] = []

    async def _fake_create(session, ws, **_kw):
        new_id = f"new_{uuid4().hex[:8]}"
        created_calls.append(new_id)
        await session.commit()
        return {"id": new_id, "status": "queued"}

    async def _noop_action(*_a, **_kw):
        return None

    monkeypatch.setattr(lifecycle, "create_live_exam_task", _fake_create)
    monkeypatch.setattr(lifecycle, "record_user_action", _noop_action)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    async def _try_retry():
        async with factory() as s:
            ws_local = await s.get(Workspace, test_workspace.id)
            return await lifecycle.retry_live_exam_task(s, ws_local, tid)

    r1, r2 = await asyncio.gather(_try_retry(), _try_retry(), return_exceptions=True)
    ok_res = [r for r in (r1, r2) if isinstance(r, dict)]
    err_res = [r for r in (r1, r2) if isinstance(r, HTTPException)]
    assert len(ok_res) == 1 and len(err_res) == 1, f"r1={r1!r}, r2={r2!r}"
    assert err_res[0].status_code in (404, 409)
    assert len(created_calls) == 1

    # T3-04: _checkpoint locks row with FOR UPDATE & finalize_or_fail updates task atomically with issue_live_exam
    tid2 = f"task_atom_{uuid4().hex[:8]}"
    bt2 = BackgroundTask(
        id=tid2, workspace_id=test_workspace.id, kind=BackgroundTask.KIND_AI_LIVE_EXAM,
        status=BackgroundTask.STATUS_RUNNING, title="Atom Live", target_count=1,
        stages_json=state._default_stages(False, 1), thinking_log=[],
    )
    db_session.add(bt2)
    await db_session.commit()

    monkeypatch.setattr(state.app_db, "SessionLocal", factory)
    monkeypatch.setattr(persistence.app_db, "SessionLocal", factory)
    sql_log: list[str] = []
    sync_engine = db_session.bind.sync_engine

    def _cap(_c, _cur, stmt, _p, _ctx, _m):
        sql_log.append(stmt)

    event.listen(sync_engine, "before_cursor_execute", _cap)
    try:
        await state._checkpoint(tid2, stage="generating", progress_pct=50)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _cap)
    assert any("FOR UPDATE" in q.upper() and "background_tasks" in q.lower() for q in sql_log)

    # Verify atomic completion hook runs inside exams.issue_exam BEFORE commit
    from app.api.v1 import exams as exams_api
    from app.domains.assessment.exams import InterviewExamConfig
    from app.entrypoints.exam_hooks_catalog import register_default_exam_hooks

    register_default_exam_hooks()
    sk = await db_session.scalar(select(Skill).limit(1))
    if sk is None:
        sk = Skill(key=f"sk_{uuid4().hex[:6]}", name="RAG")
        db_session.add(sk)
        await db_session.flush()
    q_live = Question(
        short_code=f"Q-C1-{uuid4().hex[:8]}",
        workspace_id=test_workspace.id,
        skill_id=sk.id,
        qtype="single_choice",
        topic="rag",
        title="Atomic Q",
        options=["A. Alpha", "B. Beta", "C. Gamma", "D. Delta"],
        answer_html="A",
        rubric={"answer_index": 0, "max_points": 5},
        difficulty=2,
    )
    await db_session.commit()

    seen_in_same_tx: dict[str, Any] = {}
    orig_commit = None

    async def _noop_diag(*_a, **_kw):
        return None

    async def _noop_enqueue(*_a, **_kw):
        return None

    monkeypatch.setattr(persistence, "record_diagnostic", _noop_diag)
    monkeypatch.setattr("app.ai.rsi.online_judge.enqueue_rsi_eval_job", _noop_enqueue)

    # Spy on _checkpoint: after atomic persist, persistence must NOT need a post-commit _checkpoint(COMPLETED) race!
    post_checkpoints: list[str | None] = []
    orig_cp = persistence._checkpoint

    async def _spy_cp(t_id, **kw):
        post_checkpoints.append(kw.get("status"))
        return await orig_cp(t_id, **kw)

    monkeypatch.setattr(persistence, "_checkpoint", _spy_cp)
    await persistence.finalize_or_fail_live_exam_run(
        task_id=tid2, workspace_id=test_workspace.id,
        config_payload={"duration_minutes": 15, "idempotency_key": f"idem_{uuid4().hex[:8]}"},
        interview_cfg=InterviewExamConfig(mode="test", source="ai_live", topic="Atomic", question_types=["single_choice"]),
        lang="zh-CN", english=False, correlation_id=None, t_start=0.0,
        cfg={"provider": "deepseek", "model": "deepseek-chat"}, model_name="deepseek-chat", skill_name="RAG",
        target_total=1, first_round_accepted=1, accepted_questions=[q_live], accepted_titles_norm={"atomic q"},
        remaining_mix={}, round_idx=1, diag_failing_fields=[], diag_repairs_applied=[], diag_finish_reasons=[],
        diag_prompt_version=None, diag_prompt_sha256=None, diag_input_messages=[], diag_llm_rounds=[],
        diag_validation_items=[], diag_first_ttft_ms=None, fatal_error_obj=None, last_llm_result=None,
        stages=state._default_stages(False, 1), thinking_log=[], append_log=lambda _k, _t: None,
    )
    async with factory() as verify_s:
        bt2_done = await verify_s.get(BackgroundTask, tid2)
        assert bt2_done is not None
        assert bt2_done.status == BackgroundTask.STATUS_COMPLETED
        assert bt2_done.stage == "completed"
        assert bt2_done.progress_pct == 100
        assert bt2_done.result_exam_id is not None
    assert BackgroundTask.STATUS_COMPLETED not in post_checkpoints, "Completed status must commit atomically with Exam, not in a second post-commit _checkpoint!"


@pytest.mark.asyncio
async def test_t3_05_t1_09_study_chat_cancel_lease_and_bounded_import(db_session, test_workspace, monkeypatch) -> None:
    from fastapi import BackgroundTasks
    from app.api.v1 import study_chat as study_chat_api
    from app.api.v1 import study_chat_accept as accept_mod

    sess = StudySession(workspace_id=test_workspace.id, title="T3-05", context={})
    db_session.add(sess)
    await db_session.flush()
    user_m = StudyMessage(session_id=sess.id, role="user", action="explain", content="hi", request_id="req_t305_1", status="completed")
    reply_m = StudyMessage(
        session_id=sess.id, role="assistant", action="explain", content="", request_id="req_t305_1",
        status="generating", attempt=1, expires_at=datetime.now(timezone.utc) - timedelta(seconds=10),
        coach={"accept_version": 1, "cancelled": False, "trace": {"stage": "preparing"}},
    )
    db_session.add_all([user_m, reply_m])
    await db_session.commit()

    # T3-05b: Expired lease in Phase 3 marks reply failed instead of returning unscheduled generating ticket
    plan = accept_mod.AcceptedTurnPlan(
        ws_id=test_workspace.id, ws_is_eval=False, session_id=sess.id, user_id=user_m.id, reply_id=reply_m.id,
        attempt=1, accept_version=1, request_id="req_t305_1", content="hi", action="explain",
        agent_role=None, agent_question_id=None, purpose=None, submitted_at=0.0, corr_id=None, trace_hdr=None,
        accept_language=None, language="zh-CN", is_owner_caller=True, is_inventory_candidate=False,
        admission=None, base_sources=(), session_skill_ids=(), session_topic_empty=False,
        active_wf=None, workflow_binding=None, prior_cs=None, prior_texts=(), stage_question="",
    )
    mats = accept_mod.PreparedTurnMaterials(sources=[], skills=[], library={"sources": []}, library_trace={}, enriched_workflow_binding=None)
    bg = BackgroundTasks()
    tkt = await accept_mod.finalize_turn_materials_tx(
        db_session, plan, mats, bg, generate_reply_fn=lambda *_a, **_kw: asyncio.sleep(0),
        ticket_fn=lambda uid, r: {"user_id": uid, "reply_id": r.id, "status": r.status},
    )
    assert tkt["status"] == "failed", f"Expired Phase 3 returned {tkt['status']} instead of failed!"

    # T3-05a: CancelledError during Phase 2 runs shielded cleanup -> status="failed"
    reply_m2 = StudyMessage(
        session_id=sess.id, role="assistant", action="explain", content="", request_id="req_t305_2",
        status="generating", attempt=1, expires_at=datetime.now(timezone.utc) + timedelta(seconds=60),
        coach={"accept_version": 1, "cancelled": False, "trace": {"stage": "preparing"}},
    )
    db_session.add(reply_m2)
    await db_session.commit()
    plan2 = accept_mod.AcceptedTurnPlan(**{**plan.__dict__, "reply_id": reply_m2.id, "request_id": "req_t305_2"})

    async def _fake_accept(*_a, **_kw):
        return None, plan2

    async def _cancel_prep(*_a, **_kw):
        raise asyncio.CancelledError()

    monkeypatch.setattr(accept_mod, "accept_turn_short_tx", _fake_accept)
    monkeypatch.setattr(accept_mod, "prepare_turn_materials", _cancel_prep)

    with pytest.raises(asyncio.CancelledError):
        await study_chat_api.send(
            sess.id,
            study_chat_api.NewMessage(content="hello", request_id="req_t305_2"),
            BackgroundTasks(),
            db_session,
            test_workspace,
            None,
            None,
        )
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    async with factory() as verify_s:
        refreshed = await verify_s.get(StudyMessage, reply_m2.id)
        assert refreshed is not None and refreshed.status == "failed"

    # T1-09: import_materials checks ownership BEFORE reading files and enforces bounded read(limit+1)
    read_calls: list[int] = []

    class _SpyUpload:
        filename = "huge.txt"

        async def read(self, size: int = -1) -> bytes:
            read_calls.append(size)
            return b"A" * (size if size > 0 else 100)

    with pytest.raises(HTTPException) as exc_404:
        await study_chat_api.import_chat_materials(
            99999999, BackgroundTasks(), db_session, test_workspace, files=[_SpyUpload()],  # type: ignore[list-item]
        )
    assert exc_404.value.status_code == 404
    assert not read_calls, "Upload stream was read BEFORE session ownership check!"

    with pytest.raises(HTTPException) as exc_413:
        await study_chat_api.import_chat_materials(
            sess.id, BackgroundTasks(), db_session, test_workspace, files=[_SpyUpload()],  # type: ignore[list-item]
        )
    assert exc_413.value.status_code == 413
    assert read_calls and read_calls[0] > 0, "Upload read() was unbounded (-1) instead of bounded read(limit + 1)!"


@pytest.mark.asyncio
async def test_t3_09_t3_07_t3_08_t3_11_srs_rsi_and_approval_hygiene(db_session, test_workspace, monkeypatch, tmp_path: Path) -> None:
    from app.ai.rsi import attribution, online_judge, watchdog
    from app.domains.devices.ws_approval_state import ApprovalStateStore
    from app.domains.devices.ws_protocol import EdgeWsConnection
    from app.domains.study.curriculum import importer, srs

    # T3-09: recompute_note_mastery_status locks StudyNote FOR UPDATE
    imp = await importer.import_curriculum_items(
        db_session, test_workspace,
        [
            importer.CurriculumLessonIn(
                external_key=f"c1_srs_{uuid4().hex[:6]}",
                title="SRS Lock",
                body_markdown="## H2 One\nText\n## H2 Two\nText",
                cards=[importer.CurriculumCardIn(external_card_key="c1", question="Q", answer="A", knowledge_point="KP")],
            )
        ],
    )
    note_id = imp["items"][0]["note_id"]

    sqls: list[str] = []
    sync_engine = db_session.bind.sync_engine

    def _cap(_c, _cur, stmt, _p, _ctx, _m):
        sqls.append(stmt)

    event.listen(sync_engine, "before_cursor_execute", _cap)
    try:
        await srs.recompute_note_mastery_status(db_session, test_workspace.id, note_id)
        await db_session.commit()
    finally:
        event.remove(sync_engine, "before_cursor_execute", _cap)
    assert any("FOR UPDATE" in q.upper() and "study_notes" in q.lower() for q in sqls)

    # T3-11 (importer): list_curriculum_lessons does NOT select study_note_versions.body
    sqls.clear()
    event.listen(sync_engine, "before_cursor_execute", _cap)
    try:
        listing = await importer.list_curriculum_lessons(db_session, test_workspace.id)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _cap)
    assert any(it["note_id"] == note_id and it["section_count"] == 2 for it in listing["items"])
    assert not any("study_note_versions.body" in q.lower() for q in sqls), "list_curriculum_lessons loaded full StudyNoteVersion.body!"

    # T3-11 (ws_approval_state): sweep_expired prunes terminal records >10m old & caps terminal records
    store = ApprovalStateStore()
    conn = EdgeWsConnection(
        conn_token="t1", device_id=1, workspace_id=1, account_id=None, device_name="d",
        send_json=lambda _f: asyncio.sleep(0), close_ws=lambda _c, _r: asyncio.sleep(0),
    )
    rec_old = store.register(conn, {"approval_id": "appr_old", "action_kind": "read"}, pending_rpcs={})
    assert rec_old is not None
    rec_old.status = "denied"
    rec_old.user_decided_at = datetime.now(timezone.utc) - timedelta(minutes=15)
    store.sweep_expired(now=datetime.now(timezone.utc), active_connections={1: conn})
    assert "appr_old" not in store.records

    # T3-07: DEFAULT_JOB_LEASE_SECONDS >= 120, commit before LLM, and lease_owner fencing
    from sqlalchemy import delete as _sql_del
    from app.models.rsi import RsiExperimentEvent

    created_exp_ids: list[int] = []
    assert online_judge.DEFAULT_JOB_LEASE_SECONDS >= 120
    # Clear any stale queued/expired-running jobs from earlier tests so claim_next_rsi_eval_job targets our job only
    await db_session.execute(_sql_del(RsiEvalJob).where(RsiEvalJob.status.in_((RsiEvalJob.STATUS_QUEUED, RsiEvalJob.STATUS_RUNNING))))
    j = RsiEvalJob(
        target_kind="study_chat", target_id=f"fence:{uuid4().hex[:8]}", workspace_id=test_workspace.id,
        is_eval=False, payload_snapshot={}, status=RsiEvalJob.STATUS_QUEUED, attempts=0, max_attempts=3,
    )
    db_session.add(j)
    await db_session.commit()
    j_id = int(j.id)
    try:
        claimed = await online_judge.claim_next_rsi_eval_job(db_session, "worker-A")
        assert claimed is not None and claimed.id == j_id

        tx_state_during_llm: dict[str, bool] = {}
        factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

        class _StealLeaseAdapter:
            async def complete_structured(self, *_a, **_kw):
                tx_state_during_llm["in_tx"] = db_session.in_transaction()
                # Simulate another worker stealing the lease while LLM was running
                async with factory() as s2:
                    j2 = await s2.get(RsiEvalJob, claimed.id)
                    j2.lease_owner = "worker-B"
                    await s2.commit()
                return SimpleNamespace(
                    ok=True,
                    parsed=online_judge.StudyChatJudgeResult(
                        groundedness=4, tool_efficiency=4, instruction_following=4, helpfulness=4,
                        failure_tags=[], rationale="ok",
                    ),
                    usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
                )

        ev_fenced = await online_judge.evaluate_rsi_job(
            db_session, claimed, adapter=_StealLeaseAdapter(),
            cfg_override={"provider": "openai", "model": "gpt-4o", "api_key": "sk-x", "base_url": "https://api.openai.com/v1"},
        )
        assert tx_state_during_llm.get("in_tx") is False, "DB transaction remained open during external LLM call!"
        assert ev_fenced is None, "Stale lease_owner was allowed to write back RsiOnlineEval!"

        # T3-08: Watchdog offloads rollback script via to_thread and atomic claim prevents double rollback
        exp = RsiExperiment(
            slug=f"wd-conc-{uuid4().hex[:6]}", tier=RsiExperiment.TIER_2, target_domain="prompt",
            hypothesis="h", status=RsiExperiment.STATUS_SOAK, traffic_pct=100,
            release_sha="sha_c2", baseline_release_sha="sha_c1", prev_backup_dir="bkp",
        )
        db_session.add(exp)
        await db_session.commit()
        created_exp_ids.append(exp.id)
        rb_calls: list[int] = []

        def _slow_rb(*_a, **_kw):
            rb_calls.append(1)
            return {"returncode": 0, "stdout": "ok", "stderr": "", "dry_run": True}

        to_thread_used = {"called": False}
        orig_to_thread = watchdog.asyncio.to_thread

        async def _spy_to_thread(fn, *a, **kw):
            if fn is _slow_rb:
                to_thread_used["called"] = True
            return await orig_to_thread(fn, *a, **kw)

        monkeypatch.setattr(watchdog, "invoke_tier2_rollback_script", _slow_rb)
        monkeypatch.setattr(watchdog.asyncio, "to_thread", _spy_to_thread)

        async def _run_wd():
            async with factory() as s:
                return await watchdog.run_watchdog_once(
                    s, health_status={"healthz_consecutive_failures": 2},
                    rollback_script=tmp_path / "rb.ps1", install_dir=tmp_path, dry_run=True,
                )

        await asyncio.gather(_run_wd(), _run_wd())
        assert to_thread_used["called"] is True, "invoke_tier2_rollback_script was not offloaded via asyncio.to_thread!"
        assert len(rb_calls) == 1, f"Concurrent watchdogs executed rollback {len(rb_calls)} times instead of 1!"

        # T3-11 (attribution): build_rsi_overview bounds compute_experiment_comparison to <= 5
        ov_exps = [
            RsiExperiment(
                slug=f"ov-exp-{i}-{uuid4().hex[:6]}", tier=RsiExperiment.TIER_1, target_domain="prompt",
                hypothesis="h", status=RsiExperiment.STATUS_COMPLETED, traffic_pct=0,
            )
            for i in range(7)
        ]
        db_session.add_all(ov_exps)
        await db_session.commit()
        created_exp_ids.extend(e.id for e in ov_exps)
        comp_calls = 0
        orig_comp = attribution.compute_experiment_comparison

        async def _count_comp(session, e, **kw):
            nonlocal comp_calls
            comp_calls += 1
            return await orig_comp(session, e, **kw)

        monkeypatch.setattr(attribution, "compute_experiment_comparison", _count_comp)
        ov = await attribution.build_rsi_overview(db_session, days=14)
        assert len(ov["experiments"]) >= 7
        assert comp_calls <= 5, f"build_rsi_overview called compute_experiment_comparison {comp_calls} times (> 5)!"
    finally:
        await db_session.execute(_sql_del(RsiOnlineEval).where(RsiOnlineEval.job_id == j_id))
        await db_session.execute(_sql_del(RsiEvalJob).where(RsiEvalJob.id == j_id))
        if created_exp_ids:
            await db_session.execute(_sql_del(RsiExperimentEvent).where(RsiExperimentEvent.experiment_id.in_(created_exp_ids)))
            await db_session.execute(_sql_del(RsiExperiment).where(RsiExperiment.id.in_(created_exp_ids)))
        await db_session.commit()
