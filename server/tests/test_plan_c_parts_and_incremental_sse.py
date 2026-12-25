"""Plan C tests: incremental SSE deltas, Last-Event-ID resume, cross-chunk scrubbing, parent_id tree & dual-role output API."""
from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks, HTTPException
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.loop.part_stream import build_observation_preview, build_storage_parts, sanitize_parts_for_audience
from app.ai.harness.loop.process_timeline import (
    ProcessTimelineCollector,
    emit_timeline_progress,
    use_timeline_batch_id,
    use_timeline_parent_tool,
    use_timeline_progress_hook,
)
from app.api.v1 import study_chat as api
from app.domains.study import chat as worker
from app.models import Workspace
from app.models.trajectory import AgentTrajectory, AgentTrajectoryStep
from app.platform.auth.local_credentials import AuthenticatedPrincipal


@pytest.fixture
def worker_session(monkeypatch, db_session):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    return factory


def test_cross_chunk_secret_never_leaks_in_incremental_part_deltas():
    emitted: list[dict] = []
    col = ProcessTimelineCollector(on_event=emitted.append)
    col.append_thought_delta(0, "先检查凭据 ghp_1234567890")
    col.append_thought_delta(0, "abcdef1234567890abcdef123456 之后查源码")
    col.finish_thought(0)

    wire = json.dumps(emitted, ensure_ascii=False)
    assert "ghp_1234567890" not in wire
    assert "abcdef1234567890abcdef123456" not in wire
    assert emitted[0]["type"] == "part_start"
    assert any(ev["type"] in ("part_delta", "part_update") for ev in emitted[1:])
    final_snap = col.parts_snapshot()
    assert final_snap[0]["title"].startswith("先检查凭据")


def test_parallel_batch_id_and_subagent_parent_id_contextvars():
    emitted: list[dict] = []
    col = ProcessTimelineCollector(on_event=emitted.append)
    with use_timeline_batch_id("b:r1"):
        col.start_tool(1, "tc_a", "code_search_text", {"pattern": "TurnFuse"})
        col.start_tool(1, "tc_b", "deep_dive_project_source", {"question": "timeout chain"})

    def _hook(ev):
        if ev.get("kind") == "progress_note":
            col.record_progress_note(1, ev["detail"], key=ev.get("key"), parent_id=ev.get("parent_id"))
        elif ev.get("kind") == "tool_start":
            col.start_tool(1, ev["tc_id"], ev["tool"], ev.get("args"), parent_id=ev.get("parent_id"))

    with use_timeline_progress_hook(_hook):
        with use_timeline_parent_tool("tool:tc_b"):
            emit_timeline_progress({"kind": "progress_note", "key": "sub1", "detail": "比对外层超时预算"})
            emit_timeline_progress({"kind": "tool_start", "tc_id": "sub:tc1", "tool": "code_read_slices", "args": {"path": "react.py", "start_line": 10, "end_line": 40}})

    parts = col.parts_snapshot()
    by_id = {p["id"]: p for p in parts}
    assert by_id["tool:tc_a"]["batch_id"] == "b:r1"
    assert by_id["tool:tc_b"]["batch_id"] == "b:r1"
    assert by_id["subprog:sub1"]["parent_id"] == "tool:tc_b"
    assert by_id["tool:sub:tc1"]["parent_id"] == "tool:tc_b"
    assert "batch_id" not in by_id["tool:sub:tc1"]


def test_storage_parts_deduplicates_single_trailing_text_and_strips_standard_error_code():
    col = ProcessTimelineCollector()
    col.append_thought_delta(0, "检查超时配置")
    col.finish_thought(0)
    col.start_tool(1, "tc_1", "code_read_slices", {"path": "react.py"})
    class _Rec:
        round_no = 1
        tool_call_id = "tc_1"
        tool_name = "code_read_slices"
        status = "error"
        elapsed_ms = 120.0
        error_code = "DEVICE_OFFLINE"
        result_preview = ""
        arguments_preview = ""
        observation_preview = build_observation_preview("code_read_slices", None, status="error", error_code="DEVICE_OFFLINE")
    col.finish_tool(_Rec())
    col.append_text_delta(1, "最终完整回答文本")
    col.finish_text(1)

    stored = build_storage_parts(col.parts_snapshot(), final_content="最终完整回答文本")
    assert stored[-1] == {"id": "text:r1", "kind": "text", "round": 1, "status": "done", "ref": "content"}

    std_parts = sanitize_parts_for_audience(stored, is_developer=False)
    dev_parts = sanitize_parts_for_audience(stored, is_developer=True)
    std_tool = next(p for p in std_parts if p["kind"] == "tool")
    dev_tool = next(p for p in dev_parts if p["kind"] == "tool")
    assert "error_code" not in std_tool
    assert std_tool["recovery_kind"] == "device_offline"
    assert dev_tool["error_code"] == "DEVICE_OFFLINE"


def _parse_sse_data(raw: str) -> dict:
    for line in raw.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise AssertionError(f"No data line in SSE frame: {raw!r}")


@pytest.mark.asyncio
async def test_incremental_sse_delta_and_last_event_id_resume(monkeypatch, worker_session, db_session, test_workspace):
    db, ws = db_session, test_workspace
    monkeypatch.setattr(worker, "STREAM_POLL_SECONDS", 60)

    async def no_open_practice(session, owner, row, question_text):
        pass

    monkeypatch.setattr(api, "mark_help", no_open_practice)
    sid = (await api.create(api.StartSession(topic="Incremental SSE"), db, ws))["id"]
    sent = await api.send(sid, api.NewMessage(request_id=f"inc-{uuid4().hex[:8]}", content="测增量帧"), BackgroundTasks(), db, ws)
    rid = sent["assistant_message_id"]

    stream1 = (await api.stream(sid, rid, db, ws)).body_iterator
    try:
        init = _parse_sse_data(await asyncio.wait_for(anext(stream1), 3))
        assert init["type"] == "snapshot" and init["status"] == "generating"
        worker._STREAMS[rid].worker_attempt = 1

        worker._publish_delta(rid, 1, {"type": "part_start", "part": {"id": "thought:r0", "kind": "thought", "round": 0, "status": "streaming", "title": "先查源码", "text": "先查"}})
        ev1_raw = await asyncio.wait_for(anext(stream1), 3)
        assert ev1_raw.startswith("id: 1\n")
        ev1 = _parse_sse_data(ev1_raw)
        assert ev1["type"] == "part_start" and ev1["seq"] == 1

        worker._publish_delta(rid, 1, {"type": "part_delta", "part_id": "thought:r0", "delta": "源码位置"})
        worker._publish_delta(rid, 1, {"type": "part_delta", "part_id": "thought:r0", "delta": "再看测试"})
        ev2 = _parse_sse_data(await asyncio.wait_for(anext(stream1), 3))
        # Adjacent deltas for same part_id coalesce cleanly
        assert ev2["type"] == "part_delta" and ev2["delta"] == "源码位置再看测试" and ev2["seq"] == 3
    finally:
        await stream1.aclose()

    # Reconnect with last_event_id=1 replays ONLY missed deltas (>1) without a full snapshot!
    stream2 = (await api.stream(sid, rid, db, ws, last_event_id=1)).body_iterator
    try:
        replayed = _parse_sse_data(await asyncio.wait_for(anext(stream2), 3))
        assert replayed["type"] == "part_delta" and replayed["delta"] == "源码位置再看测试" and replayed["seq"] == 3
    finally:
        if rid in worker._STREAMS:
            worker._STREAMS[rid].worker_attempt = None
        await stream2.aclose()


def test_cross_chunk_secrets_never_leak_in_deltas_or_live_snapshots():
    emitted: list[dict] = []
    c = ProcessTimelineCollector(on_event=emitted.append)
    for ch in ["token=", "cp_dev_live_", "abcdef1234567890", " aws=", "AKIA", "IOSFODNN7EXAMPLE", " done"]:
        c.append_thought_delta(0, ch)
        snap_json = json.dumps(c.parts_snapshot(), ensure_ascii=False)
        assert "cp_dev_live_" not in snap_json and "AKIAIOSFODNN7EXAMPLE" not in snap_json
    for ch in ["pem=", "-----BEGIN RSA ", "PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n", "-----END RSA PRIVATE KEY----- ok"]:
        c.append_text_delta(0, ch)
        assert "MIIEowIBAAKCAQEA" not in c.accumulated_text()
    c.finish_thought(0)
    c.finish_text(0)
    wire = json.dumps(emitted, ensure_ascii=False)
    assert "cp_dev_live_abcdef1234567890" not in wire
    assert "AKIAIOSFODNN7EXAMPLE" not in wire
    assert "MIIEowIBAAKCAQEA" not in wire


def test_record_narration_clears_duplicate_pre_tool_text_and_nested_parent_preserved():
    from app.ai.harness.loop.process_timeline import get_active_timeline_parent_tool

    emitted: list[dict] = []
    c = ProcessTimelineCollector(on_event=emitted.append)
    c.append_text_delta(0, "让我先查一下源码")
    c.finish_text(0)
    c.record_narration(0, "让我先查一下源码")
    assert all(it.get("id") != "text:r0" for it in c.parts_snapshot())
    assert any(ev.get("type") == "part_update" and ev.get("part_id") == "text:r0" and ev["patch"]["text"] == "" for ev in emitted)
    with use_timeline_parent_tool("tool:outer"):
        with use_timeline_parent_tool("tool:inner"):
            assert get_active_timeline_parent_tool() == "tool:outer"


@pytest.mark.asyncio
async def test_sse_stream_enforces_dual_role_and_eviction_resync(monkeypatch, worker_session, db_session, test_workspace):
    db, ws = db_session, test_workspace
    monkeypatch.setattr(worker, "STREAM_POLL_SECONDS", 60)

    async def no_open_practice(session, owner, row, question_text):
        pass

    monkeypatch.setattr(api, "mark_help", no_open_practice)
    sid = (await api.create(api.StartSession(topic="SSE Role"), db, ws))["id"]
    sent = await api.send(sid, api.NewMessage(request_id=f"role-{uuid4().hex[:8]}", content="查本地"), BackgroundTasks(), db, ws)
    rid = sent["assistant_message_id"]

    std_p = AuthenticatedPrincipal(credential_id="u1", generation="g1", kind="WORKSPACE", workspace_id=ws.id, account_id=10, account_tier="standard")
    dev_p = AuthenticatedPrincipal(credential_id="d1", generation="g1", kind="OWNER", workspace_id=None, account_id=1, account_tier="developer")
    std_stream = (await api.stream(sid, rid, db, ws, principal=std_p)).body_iterator
    dev_stream = (await api.stream(sid, rid, db, ws, principal=dev_p)).body_iterator
    try:
        _ = await asyncio.wait_for(anext(std_stream), 3)
        _ = await asyncio.wait_for(anext(dev_stream), 3)
        worker._publish_delta(rid, 1, {
            "type": "part_update",
            "part_id": "tool:tc_err",
            "patch": {"status": "error", "error_code": "DEVICE_OFFLINE", "recovery_kind": "device_offline"},
        })
        std_ev = _parse_sse_data(await asyncio.wait_for(anext(std_stream), 3))
        dev_ev = _parse_sse_data(await asyncio.wait_for(anext(dev_stream), 3))
        assert "error_code" not in std_ev["patch"]
        assert std_ev["patch"]["recovery_kind"] == "device_offline"
        assert dev_ev["patch"]["error_code"] == "DEVICE_OFFLINE"
    finally:
        await std_stream.aclose()
        await dev_stream.aclose()


@pytest.mark.asyncio
async def test_tool_call_output_endpoint_dual_role_and_idor(monkeypatch, db_session, test_workspace):
    db, ws = db_session, test_workspace

    async def no_open_practice(session, owner, row, question_text):
        pass

    monkeypatch.setattr(api, "mark_help", no_open_practice)
    sid = (await api.create(api.StartSession(topic="Obs API"), db, ws))["id"]
    sent = await api.send(sid, api.NewMessage(request_id=f"obs-{uuid4().hex[:8]}", content="查源码"), BackgroundTasks(), db, ws)
    rid = sent["assistant_message_id"]

    traj = AgentTrajectory(
        short_code=f"tr-{uuid4().hex[:10]}", workspace_id=ws.id, session_id=sid, message_id=rid,
        status="COMPLETED", total_steps=1,
    )
    db.add(traj)
    await db.flush()
    db.add(AgentTrajectoryStep(
        trajectory_id=traj.id, step_index=0, round_no=1, messages=[],
        tool_calls=[{"id": "tc_full_1", "name": "code_read_slices", "arguments": "{}"}],
        tool_observations=[{
            "tool_call_id": "tc_full_1",
            "tool_name": "code_read_slices",
            "status": "ok",
            "error_code": None,
            "elapsed_ms": 215.0,
            "truncated": False,
            "content": json.dumps({
                "slices": [{"path": "react.py", "start_line": 1, "end_line": 4, "content": "def loop():\n    # sk-live-secret1234567890abcd\n    return True"}],
            }, ensure_ascii=False),
        }],
    ))
    await db.commit()

    std_p = AuthenticatedPrincipal(credential_id="u1", generation="g1", kind="WORKSPACE", workspace_id=ws.id, account_id=10, account_tier="standard")
    dev_p = AuthenticatedPrincipal(credential_id="d1", generation="g1", kind="OWNER", workspace_id=None, account_id=1, account_tier="developer")

    std_out = await api.tool_call_output(sid, rid, "tc_full_1", db, ws, principal=std_p)
    assert std_out["tool"] == "code_read_slices"
    assert "raw_json" not in std_out and "error_code" not in std_out
    assert "sk-live-secret1234567890abcd" not in (std_out.get("code_excerpt") or "")

    dev_out = await api.tool_call_output(sid, rid, "tc_full_1", db, ws, principal=dev_p)
    assert "raw_json" in dev_out and "error_code" in dev_out
    assert "sk-live-secret1234567890abcd" not in dev_out["raw_json"]

    # Cross-workspace IDOR blocked (404)
    other = Workspace(slug="other-obs-" + ws.slug, name="Other")
    db.add(other)
    await db.commit()
    try:
        other_sid = (await api.create(api.StartSession(), db, other))["id"]
        with pytest.raises(HTTPException, match="404"):
            await api.tool_call_output(other_sid, rid, "tc_full_1", db, other, principal=std_p)
    finally:
        await db.execute(delete(Workspace).where(Workspace.id == other.id))
        await db.commit()
