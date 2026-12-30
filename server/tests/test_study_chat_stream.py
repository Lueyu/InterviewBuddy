"""SSE streaming endpoint, lease expiry and relaxed timeout defaults for study chat."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_llm_stream_transport import CONFIG, DONE, Body, frame, install

from app.api.v1 import study_chat as api
from app.config import MAX_STUDY_TIMEOUT_SECONDS, get_settings
from app.models import Workspace
from app.models.study_chat import StudyMessage
from app.domains.study import chat as worker


@pytest.fixture
def worker_session(monkeypatch, db_session):
    """Point the background/stream SessionLocal at the isolated test database."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    return factory


@pytest.mark.asyncio
async def test_stream_endpoint_ownership_and_missing_reply(monkeypatch, db_session, test_workspace):
    ws = test_workspace

    async def no_open_practice(session, owner, row, question_text):
        pass

    monkeypatch.setattr(api, "mark_help", no_open_practice)
    sid = (await api.create(api.StartSession(topic="SSE"), db_session, ws))["id"]
    body = api.NewMessage(content="为什么使用 SSE", request_id="stream-1")
    queue = BackgroundTasks()
    ticket = await api.send(sid, body, queue, db_session, ws)
    rid = ticket["assistant_message_id"]

    # 同 workspace 可见, 返回 StreamingResponse(text/event-stream)
    response = await api.stream(sid, rid, db_session, ws)
    assert isinstance(response, StreamingResponse)
    assert response.media_type == "text/event-stream"

    # 跨 workspace 404
    other = Workspace(slug="other-" + ws.slug, name="Other")
    db_session.add(other)
    await db_session.commit()
    try:
        foreign_sid = (await api.create(api.StartSession(), db_session, other))["id"]
        with pytest.raises(HTTPException, match="404"):
            await api.stream(foreign_sid, rid, db_session, other)
        with pytest.raises(HTTPException, match="404"):
            await api.stream(sid, rid + 1000, db_session, ws)
    finally:
        await db_session.execute(delete(Workspace).where(Workspace.id == other.id))
        await db_session.commit()


def _parse_sse_data(raw: str) -> dict:
    for line in raw.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise AssertionError(f"No data line in SSE frame: {raw!r}")


@pytest.mark.asyncio
async def test_message_stream_emits_snapshot_then_terminates(worker_session, db_session, test_workspace):
    """message_stream mirrors the durable row and stops at a terminal status."""
    db, ws = db_session, test_workspace

    async def no_open_practice(session, owner, row, question_text):
        pass

    api.mark_help, saved = no_open_practice, api.mark_help
    try:
        sid = (await api.create(api.StartSession(topic="SSE"), db, ws))["id"]
        body = api.NewMessage(content="持续轮询的替代方案", request_id="stream-2")
        queue = BackgroundTasks()
        ticket = await api.send(sid, body, queue, db, ws)
        rid = ticket["assistant_message_id"]

        stream = worker.message_stream(rid)
        first = await stream.__anext__()
        assert '"status": "generating"' in first and f'"id": {rid}' in first
        await stream.aclose()

        # 让生成完成(直接改库), 新流的第一帧就是终态并随即结束
        await db.execute(update(StudyMessage).where(StudyMessage.id == rid).values(
            status="completed", content="完成内容", error=None, expires_at=None,
            coach={"trace": {"stage": "completed", "calls": []}}))
        await db.commit()
        frames = []
        async for sse_frame in worker.message_stream(rid):
            frames.append(sse_frame)
        assert frames and '"status": "completed"' in frames[0] and "完成内容" in frames[0]
    finally:
        api.mark_help = saved


@pytest.mark.asyncio
async def test_message_stream_forwards_live_reasoning_frames(worker_session, db_session, test_workspace):
    """推理增量走进程内队列实时下发, 且不落库(数据库仍只有最终文本)。"""
    db, ws = db_session, test_workspace

    async def no_open_practice(session, owner, row, question_text):
        pass

    api.mark_help, saved = no_open_practice, api.mark_help
    try:
        sid = (await api.create(api.StartSession(topic="SSE"), db, ws))["id"]
        body = api.NewMessage(content="实时推理帧", request_id="stream-live")
        queue = BackgroundTasks()
        ticket = await api.send(sid, body, queue, db, ws)
        rid = ticket["assistant_message_id"]

        stream = worker.message_stream(rid)
        first_task = asyncio.create_task(stream.__anext__())
        await asyncio.sleep(0)  # 让生成器订阅队列并挂起在 queue.get()
        live = {"id": rid, "status": "generating", "content": "", "model": None,
                "attempt": 1, "error": None, "stage": "generating", "reasoning": "先想清楚幂等键的语义"}
        worker._publish_live(rid, live)
        frame = await asyncio.wait_for(first_task, timeout=2)
        assert '"reasoning": "先想清楚幂等键的语义"' in frame
        await stream.aclose()
        # 推理只是瞬时展示, 不写数据库
        row = await db.scalar(select(StudyMessage).where(StudyMessage.id == rid))
        assert row.content == ""
    finally:
        api.mark_help = saved


@pytest.mark.asyncio
async def test_first_body_precedes_checkpoint_and_live_cancel_survives_reload(
    monkeypatch, worker_session, db_session, test_workspace,
):
    from app.platform.auth.local_credentials import AuthenticatedPrincipal

    db, ws = db_session, test_workspace
    ws._auth_principal = AuthenticatedPrincipal(
        credential_id="test-dev", generation="g1", kind="OWNER", workspace_id=None, account_id=1, account_tier="developer"
    )
    monkeypatch.setattr(worker, "STREAM_POLL_SECONDS", 60)

    async def config():
        return CONFIG

    monkeypatch.setattr(worker, "get_llm_config", config)
    install(monkeypatch, Body([frame(reasoning_content="fixture reasoning") + frame(" \n") + frame("首段正文"),
                               frame(finish="stop") + DONE]))
    writing, release = asyncio.Event(), asyncio.Event()
    publish = worker.publish

    async def slow_checkpoint(message_id, attempt, **values):
        if values.get("content") == " \n首段正文" and values.get("status") is None:
            writing.set()
            await release.wait()
        return await publish(message_id, attempt, **values)

    monkeypatch.setattr(worker, "publish", slow_checkpoint)
    sid = (await api.create(api.StartSession(topic="向量检索", mode="flash"), db, ws))["id"]
    tasks = BackgroundTasks()
    sent = await api.send(sid, api.NewMessage(request_id="checkpoint", content="解释向量检索"), tasks, db, ws)
    rid = sent["assistant_message_id"]

    async def next_frame(stream):
        data = await asyncio.wait_for(anext(stream), 5)
        return _parse_sse_data(data)

    stream = (await api.stream(sid, rid, db, ws)).body_iterator
    assert (await next_frame(stream))["stage"] == "queued"
    generation = asyncio.create_task(tasks())
    try:
        await asyncio.wait_for(writing.wait(), 5)
        streamed_text = ""
        seen_types: list[str] = []
        for _ in range(12):
            ev = await next_frame(stream)
            seen_types.append(str(ev.get("type") or "snapshot"))
            if ev.get("type") == "part_start" and (ev.get("part") or {}).get("kind") == "text":
                streamed_text += str((ev.get("part") or {}).get("text") or "")
            elif ev.get("type") == "part_delta" and str(ev.get("part_id") or "").startswith("text:"):
                streamed_text += str(ev.get("delta") or "")
            elif ev.get("content"):
                streamed_text = str(ev["content"])
            if streamed_text == " \n首段正文":
                break
        assert streamed_text == " \n首段正文"
        assert "part_start" in seen_types or "part_delta" in seen_types
        assert (await api.detail(sid, db, ws))["messages"][-1]["content"] == ""

        resumed = (await api.stream(sid, rid, db, ws)).body_iterator
        try:
            resumed_init = await next_frame(resumed)
            assert resumed_init["type"] == "snapshot" and resumed_init["content"] == streamed_text
            assert (await api.interrupt(sid, rid, db, ws))["status"] == "interrupted"
            terminal = await next_frame(resumed)
            assert (terminal["status"], terminal["content"], terminal["reasoning"]) == (
                "interrupted", streamed_text, None)
            with pytest.raises(StopAsyncIteration):
                await next_frame(resumed)
        finally:
            await resumed.aclose()
    finally:
        release.set()
        await generation
        await stream.aclose()
    state = (await api.detail(sid, db, ws))["messages"][-1]
    assert (state["attempt"], state["status"], state["content"]) == (1, "interrupted", " \n首段正文")
    assert "fixture reasoning" not in json.dumps(state["trace"])


@pytest.mark.asyncio
async def test_connected_resume_cannot_end_on_terminal_frame_from_older_attempt(
    monkeypatch, worker_session, db_session, test_workspace,
):
    db, ws = db_session, test_workspace
    monkeypatch.setattr(worker, "STREAM_POLL_SECONDS", 60)
    sid = (await api.create(api.StartSession(topic="向量检索"), db, ws))["id"]
    sent = await api.send(sid, api.NewMessage(request_id="retry-fence", content="解释向量检索"),
                          BackgroundTasks(), db, ws)
    rid = sent["assistant_message_id"]
    stream = (await api.stream(sid, rid, db, ws)).body_iterator

    async def next_frame():
        return _parse_sse_data(await asyncio.wait_for(anext(stream), 5))

    try:
        assert (await next_frame())["attempt"] == 1
        await api.interrupt(sid, rid, db, ws)
        retried = await api.retry(sid, rid, BackgroundTasks(), db, ws)
        assert retried["attempt"] == 2
        worker._publish_live(rid, {"id": rid, "status": "completed", "attempt": 1, "content": "已作废",
                                   "model": None, "stage": "completed", "error": None, "reasoning": None})
        resumed = await next_frame()
        assert (resumed["attempt"], resumed["status"], resumed["content"]) == (2, "generating", "")
        assert await worker.publish(rid, 2, status="completed", content="重试成功", expires_at=None)
        terminal = await next_frame()
        assert (terminal["attempt"], terminal["status"], terminal["content"]) == (2, "completed", "重试成功")
        with pytest.raises(StopAsyncIteration):
            await next_frame()
    finally:
        await stream.aclose()


@pytest.mark.asyncio
async def test_durable_completion_wins_even_during_continuous_live_frames(
    monkeypatch, worker_session, db_session, test_workspace,
):
    db, ws = db_session, test_workspace
    monkeypatch.setattr(worker, "STREAM_POLL_SECONDS", 0.05)
    sid = (await api.create(api.StartSession(topic="向量检索"), db, ws))["id"]
    sent = await api.send(sid, api.NewMessage(request_id="durable-wins", content="解释向量检索"),
                          BackgroundTasks(), db, ws)
    rid = sent["assistant_message_id"]
    stream = (await api.stream(sid, rid, db, ws)).body_iterator
    assert _parse_sse_data(await anext(stream))["status"] == "generating"

    async def pulse():
        sequence = 0
        while True:
            sequence += 1
            worker._publish_live(rid, {"id": rid, "status": "generating", "attempt": 1, "content": "旧实时正文",
                                       "model": None, "stage": "generating", "error": None, "reasoning": str(sequence)})
            await asyncio.sleep(0.005)

    pulses = asyncio.create_task(pulse())
    try:
        await db.execute(update(StudyMessage).where(StudyMessage.id == rid).values(
            status="completed", content="已保存正文", expires_at=None))
        await db.commit()
        async with asyncio.timeout(3):
            frames = [_parse_sse_data(data) async for data in stream]
        terminal = frames[-1]
        assert (terminal["status"], terminal["content"], terminal["reasoning"]) == ("completed", "已保存正文", None)
    finally:
        pulses.cancel()
        await asyncio.gather(pulses, return_exceptions=True)
        await stream.aclose()


@pytest.mark.asyncio
async def test_expire_message_if_stale_flips_expired_lease(worker_session, db_session, test_workspace):
    db, ws = db_session, test_workspace

    async def no_open_practice(session, owner, row, question_text):
        pass

    api.mark_help, saved = no_open_practice, api.mark_help
    try:
        sid = (await api.create(api.StartSession(topic="SSE"), db, ws))["id"]
        body = api.NewMessage(content="租约过期", request_id="stream-3")
        queue = BackgroundTasks()
        ticket = await api.send(sid, body, queue, db, ws)
        rid = ticket["assistant_message_id"]
        await db.execute(update(StudyMessage).where(StudyMessage.id == rid).values(
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        await db.commit()
        assert await worker.expire_message_if_stale(rid) is True
        state = await api.detail(sid, db, ws)
        assert state["messages"][-1]["status"] == "interrupted"
        assert await worker.expire_message_if_stale(rid) is False
    finally:
        api.mark_help = saved


def test_relaxed_timeout_defaults():
    """The study timeout is generous and capped by the shared constant."""
    settings = get_settings()
    assert settings.study_timeout_seconds == MAX_STUDY_TIMEOUT_SECONDS
    assert MAX_STUDY_TIMEOUT_SECONDS >= 600
    # lease_deadline 使用同一上限, 不含异常长租约
    deadline = worker.lease_deadline()
    assert deadline > datetime.now(timezone.utc)
    assert (deadline - datetime.now(timezone.utc)).total_seconds() <= MAX_STUDY_TIMEOUT_SECONDS + 60


def test_attempt_deadline_uses_full_outer_remaining_budget():
    from app.domains.study import chat as worker

    settings = get_settings().model_copy(update={"study_attempt_timeout_seconds": 10})
    assert worker.attempt_deadline(1800, 2, settings) == 1800
    assert worker.attempt_deadline(8, 2, settings) == 8
    assert worker.attempt_deadline(8, 1, settings) == 8
    assert worker.attempt_deadline(0, 2, settings) == 0


def test_visible_stream_text_fast_path_and_study_blocks_stripping():
    """Fast path skips regex when no study-blocks fence exists while still stripping fences and anchors."""
    from app.ai.harness.loop.stream_runner import _visible_stream_text

    assert _visible_stream_text("普通正文内容，无代码块。") == "普通正文内容，无代码块。"
    assert _visible_stream_text("前文\n```study-blocks\n{\"a\":1}\n```\n后文") == "前文\n\n后文"
    assert _visible_stream_text("前文\n```study-blo") == "前文"
    assert _visible_stream_text("前文\n[[visual:b1") == "前文"


@pytest.mark.asyncio
async def test_live_worker_stream_uses_relaxed_db_poll_interval(
    monkeypatch, worker_session, db_session, test_workspace,
):
    """In-process active worker streams must relax DB polling to STREAM_LIVE_POLL_SECONDS."""
    db, ws = db_session, test_workspace
    monkeypatch.setattr(worker, "STREAM_POLL_SECONDS", 0.03)
    monkeypatch.setattr(worker, "STREAM_LIVE_POLL_SECONDS", 5.0)
    sid = (await api.create(api.StartSession(topic="活流降频"), db, ws))["id"]
    sent = await api.send(sid, api.NewMessage(request_id="live-poll-relax", content="测试活流轮询"), BackgroundTasks(), db, ws)
    rid = sent["assistant_message_id"]

    orig_session_local = worker.SessionLocal
    poll_opens = 0

    def counting_session_local():
        nonlocal poll_opens
        poll_opens += 1
        return orig_session_local()

    monkeypatch.setattr(worker, "SessionLocal", counting_session_local)
    stream = (await api.stream(sid, rid, db, ws)).body_iterator
    try:
        init = _parse_sse_data(await asyncio.wait_for(anext(stream), 3))
        assert init["status"] == "generating"
        worker._STREAMS[rid].worker_attempt = 1
        for idx in range(4):
            await asyncio.sleep(0.04)
            worker._publish_delta(rid, 1, {
                "type": "part_delta" if idx > 0 else "part_start",
                **({"part": {"id": "text:r0", "kind": "text", "round": 0, "status": "streaming", "text": "a"}}
                   if idx == 0 else {"part_id": "text:r0", "delta": "b"}),
            })
            ev = _parse_sse_data(await asyncio.wait_for(anext(stream), 3))
            assert ev["id"] == rid
        # Over ~160ms with STREAM_POLL_SECONDS=0.03, unrelaxed polling would hit DB >= 4 times;
        # live worker channel should only have opened DB on initial snapshot (1) + at most 1 pre-worker tick.
        assert poll_opens <= 2, f"Expected relaxed DB polling during live worker stream, got {poll_opens} opens"
    finally:
        if rid in worker._STREAMS:
            worker._STREAMS[rid].worker_attempt = None
        await stream.aclose()


@pytest.mark.asyncio
async def test_live_worker_detach_triggers_immediate_db_reconcile(
    monkeypatch, worker_session, db_session, test_workspace,
):
    """When an active in-process worker detaches without a done frame, SSE must reconcile DB immediately."""
    db, ws = db_session, test_workspace
    monkeypatch.setattr(worker, "STREAM_POLL_SECONDS", 0.05)
    monkeypatch.setattr(worker, "STREAM_LIVE_POLL_SECONDS", 60.0)
    sid = (await api.create(api.StartSession(topic="脱离即收敛"), db, ws))["id"]
    sent = await api.send(sid, api.NewMessage(request_id="worker-detach-fast", content="测试脱离收敛"), BackgroundTasks(), db, ws)
    rid = sent["assistant_message_id"]

    channel = worker._STREAMS.setdefault(rid, worker._StreamChannel())
    channel.worker_attempt = 1
    stream = (await api.stream(sid, rid, db, ws)).body_iterator
    try:
        init = _parse_sse_data(await asyncio.wait_for(anext(stream), 3))
        assert init["status"] == "generating"
        await db.execute(update(StudyMessage).where(StudyMessage.id == rid).values(
            status="interrupted", content="中途停止", expires_at=None))
        await db.commit()
        # Simulate worker finally block detaching and waking listeners without a terminal live event
        channel.worker_attempt = None
        channel.latest = None
        for listener in list(channel.listeners):
            listener.set()
        terminal = _parse_sse_data(await asyncio.wait_for(anext(stream), 1.0))
        assert (terminal["status"], terminal["content"]) == ("interrupted", "中途停止")
    finally:
        await stream.aclose()


pytestmark = pytest.mark.usefixtures("mock_private_billing")
