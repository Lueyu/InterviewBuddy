"""Tests for Bedside Voice Companion backend grounding, interruption directives, and study note synthesis."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.ai.llm.adapter.types import LLMCallResult
from app.domains.study.chat import _compose_request, _gather_sources, _load_turn
from app.domains.study.voice.companion import VOICE_COMPANION_CHANNEL
from app.domains.study.voice.companion_notes import build_voice_transcript_snapshot
from app.main import app
from app.models import (
    JdSource,
    MemoryItem,
    Project,
    ProjectAnalysis,
    ProjectCard,
    ProjectFinding,
    ProjectScan,
    StudyCard,
    StudyMessage,
    StudyNote,
    StudyNoteVersion,
    StudySession,
    Workspace,
)


async def _seed_workspace_with_project_and_jd(db_session, *, slug: str = "vc-ws"):
    ws = Workspace(slug=slug, name="Voice Companion WS", target_role="Senior AI Agent Engineer", target_level="P7")
    db_session.add(ws)
    await db_session.flush()

    proj = Project(
        workspace_id=ws.id,
        name="InterviewBuddy",
        repo_url="https://github.com/example/interviewbuddy",
        owner="example",
        repo="interviewbuddy",
        status="SUCCESS",
        meta={"description": "AI engineering interview prep platform with Edge WSS and hybrid RAG"},
    )
    db_session.add(proj)
    await db_session.flush()

    scan = ProjectScan(workspace_id=ws.id, project_id=proj.id, status="SUCCESS")
    db_session.add(scan)
    await db_session.flush()

    analysis = ProjectAnalysis(
        workspace_id=ws.id,
        project_id=proj.id,
        request_key=f"vc-analysis-{slug}",
        status="COMPLETED",
        report={"summary": "Three-phase short transaction study chat with BM25+Vector RRF recall and Edge WSS"},
    )
    db_session.add(analysis)
    await db_session.flush()
    proj.latest_valid_analysis_id = analysis.id

    finding = ProjectFinding(
        workspace_id=ws.id,
        project_id=proj.id,
        scan_id=scan.id,
        domain="agent_runtime",
        level="VERIFIED",
        title="Three-phase short tx avoids holding row locks across external LLM calls",
        file_path="server/app/api/v1/study_chat_accept.py",
    )
    db_session.add(finding)

    card = ProjectCard(
        workspace_id=ws.id,
        project_id=proj.id,
        card_id="card_ib_runtime",
        commit_sha="abc1234",
        repo_name="InterviewBuddy",
        summary="Four-layer DAG architecture with Edge WSS zero-source-upload code inspection",
        card_json={
            "key_decisions": [
                {"title": "Constant toolset + dynamic tail notice preserves Prefix KV-Cache"},
            ],
        },
        coverage_json={"files": 42},
        authorship_json={"owner_ratio": 1.0},
        risks_json=[{"title": "Single API process WS hub cannot route across replicas yet"}],
        redaction_report={"redacted": 0},
    )
    db_session.add(card)

    jd = JdSource(
        workspace_id=ws.id,
        title="上海 AI Agent 架构师",
        raw_text="要求精通 Multi-Agent 编排、上下文工程、RAG 混合召回与高并发异步任务治理。",
        status="active",
        parsed={"requirements": ["Multi-Agent 编排", "RAG 混合召回", "高并发短事务治理"]},
    )
    db_session.add(jd)
    await db_session.commit()
    return ws, proj, card, jd


@pytest.mark.asyncio
async def test_voice_companion_session_bootstrap_and_resume(db_session, enrolled_default_owner):
    ws, _proj, _card, jd = await _seed_workspace_with_project_and_jd(db_session, slug="vc-boot")
    transport = ASGITransport(app=app)
    headers = {"X-Workspace": ws.slug, "Authorization": f"Bearer {enrolled_default_owner}"}

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.post("/api/v1/voice-companion/sessions", headers=headers, json={"resume_latest": True})
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["resumed"] is False
        assert d1["channel"] == VOICE_COMPANION_CHANNEL
        assert "InterviewBuddy" in d1["grounding"]["project_names"]
        assert d1["grounding"]["project_cards_count"] == 1
        assert d1["grounding"]["active_jd_title"] == jd.title
        assert "asr_configured" in d1["audio"] and "tts_configured" in d1["audio"]

        # Second call resumes the same active voice_companion session
        r2 = await client.post("/api/v1/voice-companion/sessions", headers=headers, json={"resume_latest": True})
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["resumed"] is True
        assert d2["session_id"] == d1["session_id"]

        # resume_latest=False creates a fresh session
        r3 = await client.post("/api/v1/voice-companion/sessions", headers=headers, json={"resume_latest": False})
        assert r3.status_code == 200
        assert r3.json()["session_id"] != d1["session_id"]

        # Valid project_id creates a project-scoped session (does not resume unscoped session)
        r4 = await client.post(
            "/api/v1/voice-companion/sessions",
            headers=headers,
            json={"resume_latest": True, "project_id": _proj.id},
        )
        assert r4.status_code == 200
        d4 = r4.json()
        assert d4["resumed"] is False
        assert d4["session_id"] != r3.json()["session_id"]

        # Resuming with same project_id hits that scoped session
        r5 = await client.post(
            "/api/v1/voice-companion/sessions",
            headers=headers,
            json={"resume_latest": True, "project_id": _proj.id},
        )
        assert r5.status_code == 200
        assert r5.json()["resumed"] is True
        assert r5.json()["session_id"] == d4["session_id"]

        # Invalid or foreign project_id fails closed with 404
        other_ws = Workspace(slug="vc-other-ws", name="Other WS")
        db_session.add(other_ws)
        await db_session.flush()
        foreign_proj = Project(
            workspace_id=other_ws.id,
            name="ForeignProj",
            repo_url="https://github.com/example/foreign",
            owner="example",
            repo="foreign",
            status="SUCCESS",
        )
        archived_proj = Project(
            workspace_id=ws.id,
            name="ArchivedProj",
            repo_url="https://github.com/example/archived",
            owner="example",
            repo="archived",
            status="SUCCESS",
            archived_at=datetime.now(timezone.utc),
        )
        db_session.add_all([foreign_proj, archived_proj])
        await db_session.commit()

        for bad_pid in (999999, foreign_proj.id, archived_proj.id):
            r_bad = await client.post(
                "/api/v1/voice-companion/sessions",
                headers=headers,
                json={"project_id": bad_pid},
            )
            assert r_bad.status_code == 404, f"Expected 404 for project_id={bad_pid}, got {r_bad.status_code}"


@pytest.mark.asyncio
async def test_voice_companion_turn_grounds_projects_jd_and_interruption_progress(db_session):
    ws, _proj, _card, jd = await _seed_workspace_with_project_and_jd(db_session, slug="vc-turn")

    sess = StudySession(
        workspace_id=ws.id,
        title="语音伴学",
        status="active",
        active_mode="free",
        context={"channel": VOICE_COMPANION_CHANNEL, "mode": "auto", "topic": "", "source_type": "free"},
    )
    db_session.add(sess)
    await db_session.flush()

    prev_assistant = StudyMessage(
        session_id=sess.id,
        role="assistant",
        status="interrupted",
        action="explain",
        content="第一句先说幂等。第二句讲短事务拆解。第三句讲延迟重试。",
        request_id="req-prev",
        coach={"voice_context": {"channel": VOICE_COMPANION_CHANNEL}},
    )
    db_session.add(prev_assistant)
    await db_session.flush()

    # Casual spoken utterance intentionally WITHOUT keywords like "项目" / "代码" / "JD"
    user_msg = StudyMessage(
        session_id=sess.id,
        role="user",
        status="completed",
        action="explain",
        content="等等，分布式锁和短事务这块我还是有点绕，能结合我的经历掰开揉碎讲讲吗？",
        request_id="req-vc-2",
        coach={
            "parent_message_id": prev_assistant.id,
            "voice_context": {
                "channel": VOICE_COMPANION_CHANNEL,
                "interrupted_message_id": prev_assistant.id,
                "spoken_up_to": "第二句讲短事务拆解。",
                "spoken_sentence_index": 1,
                "total_sentences": 3,
            },
        },
    )
    db_session.add(user_msg)
    await db_session.flush()

    reply_msg = StudyMessage(
        session_id=sess.id,
        role="assistant",
        status="generating",
        attempt=1,
        action="explain",
        content="",
        request_id="req-vc-2",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        coach={
            "mode": "auto",
            "parent_message_id": user_msg.id,
            "response_language": "zh-CN",
            "voice_context": {
                "channel": VOICE_COMPANION_CHANNEL,
                "interrupted_message_id": prev_assistant.id,
                "spoken_up_to": "第二句讲短事务拆解。",
                "spoken_sentence_index": 1,
                "total_sentences": 3,
            },
        },
    )
    db_session.add(reply_msg)
    await db_session.commit()

    trace: dict = {"stage": "starting", "calls": [], "latency": {}}
    coach: dict = {}
    turn = await _load_turn(db_session, reply_msg.id, 1, coach, trace)
    assert turn is not None
    assert turn["is_voice_companion"] is True
    assert turn["project_relevant"] is True

    async def _noop_save(*_args, **_kwargs):
        return None

    await _gather_sources(db_session, turn, 30.0, _noop_save)

    # Proactive grounding even without explicit "项目" or action="jd"
    assert turn.get("project_dossier_summary"), "Project dossier should load automatically in voice_companion"
    assert turn["project_dossier_summary"][0]["name"] == "InterviewBuddy"
    assert turn.get("voice_companion_project_cards"), "ProjectCards should load automatically in voice_companion"
    assert any(s.get("kind") == "jd" and s.get("label") == jd.title for s in turn["sources"])

    _compose_request(turn, trace, "zh-CN")
    instruction = turn["instruction"]
    assert "<voice_companion_contract>" in instruction
    assert "2–5 分钟" in instruction  # Adaptive depth allowed up to 5 min (no rigid 120-240 cap)
    assert "严禁输出 Markdown 表格" in instruction

    td = turn["request_data"]["turn_directives"]
    assert "proactive_diagram" not in td
    assert turn["proactive_diagram"] is False
    assert td["voice_companion_project_cards"][0]["repo_name"] == "InterviewBuddy"
    ic = td["voice_interruption_context"]
    assert ic["interrupted_message_id"] == prev_assistant.id
    assert ic["spoken_up_to"] == "第二句讲短事务拆解。"
    assert "2/3" in ic["guidance"]


@pytest.mark.asyncio
async def test_voice_companion_finish_note_strict_llm_idempotency_and_zero_srs_memory_side_effects(
    db_session, monkeypatch, enrolled_default_owner
):
    ws, _proj, _card, _jd = await _seed_workspace_with_project_and_jd(db_session, slug="vc-note")
    sess = StudySession(
        workspace_id=ws.id,
        title="语音伴学",
        status="active",
        active_mode="free",
        context={"channel": VOICE_COMPANION_CHANNEL, "mode": "auto"},
    )
    db_session.add(sess)
    await db_session.flush()

    m1 = StudyMessage(
        session_id=sess.id,
        role="user",
        status="completed",
        action="explain",
        content="呃那个，我想聊聊我项目里那个三阶段短事务和锁粒度怎么在面试里讲清楚。",
        request_id="vc-m1",
    )
    m2 = StudyMessage(
        session_id=sess.id,
        role="assistant",
        status="interrupted",
        action="explain",
        content="核心思路是把慢速外部模型调用和材料拉取移出数据库行锁事务。在你的 InterviewBuddy 里就是 accept_turn_short_tx 先落票释放锁。后面还有租约隔离写回。",
        request_id="vc-m1",
    )
    m3 = StudyMessage(
        session_id=sess.id,
        role="user",
        status="completed",
        action="explain",
        content="我听到释放锁那里就打断了，租约写回如果晚到覆盖怎么办？",
        request_id="vc-m2",
        coach={
            "voice_context": {
                "channel": VOICE_COMPANION_CHANNEL,
                "interrupted_message_id": 0,  # updated after flush
                "spoken_up_to": "在你的 InterviewBuddy 里就是 accept_turn_short_tx 先落票释放锁。",
            }
        },
    )
    db_session.add_all([m1, m2])
    await db_session.flush()
    m3.coach["voice_context"]["interrupted_message_id"] = m2.id
    m4 = StudyMessage(
        session_id=sess.id,
        role="assistant",
        status="completed",
        action="explain",
        content="通过比较 attempt 和 accept_version 做写回围栏，过期尝试直接丢弃不覆盖最新重试。",
        request_id="vc-m2",
    )
    db_session.add_all([m3, m4])
    await db_session.commit()
    m2_id, m3_id, m4_id = m2.id, m3.id, m4.id

    # Verify interrupted turn with non-empty content + heard_up_to is preserved in snapshot
    snap = build_voice_transcript_snapshot([m1, m2, m3, m4])
    assert len(snap) == 4
    m2_snap = next(item for item in snap if item["id"] == m2.id)
    assert m2_snap["status"] == "interrupted"
    assert "accept_turn_short_tx" in m2_snap["heard_up_to"]

    transport = ASGITransport(app=app)
    headers = {"X-Workspace": ws.slug, "Authorization": f"Bearer {enrolled_default_owner}"}

    # 1. No LLM configured -> fail closed 503 (zero silent template fallback!)
    async def _no_llm(*_args, **_kwargs):
        return {"source": "unavailable"}

    monkeypatch.setattr("app.domains.study.voice.companion_notes.resolve_effective_llm_config", _no_llm)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_no_llm = await client.post(
            f"/api/v1/voice-companion/sessions/{sess.id}/finish-note",
            headers=headers,
            json={"request_id": "note-req-no-llm"},
        )
        assert r_no_llm.status_code == 503
        assert r_no_llm.json()["detail"]["code"] == "LLM_UNCONFIGURED"

    # 2. Real unified compiler LLM path
    llm_calls = 0

    async def _ok_llm(*_args, **_kwargs):
        return {"provider": "volcengine", "model": "doubao-seed-1-6", "api_key": "test-key", "base_url": "https://ark.cn-beijing.volces.com/api/v3"}

    async def _fake_complete(self, messages, **_kwargs):
        nonlocal llm_calls
        llm_calls += 1
        md = (
            "# 三阶段短事务与写回围栏复盘\n\n"
            "> **核心结论**：将耗时外部模型调用移出数据库短事务，并用写回围栏防止晚到写入覆盖。\n\n"
            "## 核心概念精炼\n"
            f"- 将耗时外部调用移出数据库短事务，避免长耗时锁竞争。 [#{m2_id}]\n\n"
            "## 结合我的项目 · 面试表达要点\n"
            f"- 面试讲 InterviewBuddy 时可围绕 accept_turn_short_tx 先落票放锁 + attempt/accept_version 写回围栏展开。 [#{m4_id}]\n\n"
            "## 本次暴露的盲区与追问风险\n"
            f"- 需补强租约过期后迟到写入的边界条件表达。 [#{m3_id}]"
        )
        return LLMCallResult(
            ok=True,
            content=md,
            finish_reason="stop",
            usage={"prompt_tokens": 200, "completion_tokens": 120, "total_tokens": 320},
            meta={"reported_model": "doubao-seed-1-6"},
        )

    monkeypatch.setattr("app.domains.study.voice.companion_notes.resolve_effective_llm_config", _ok_llm)
    monkeypatch.setattr("app.domains.study.voice.companion_notes.AgentAdapter.complete", _fake_complete)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_ok = await client.post(
            f"/api/v1/voice-companion/sessions/{sess.id}/finish-note",
            headers=headers,
            json={"request_id": "note-req-1", "end_session": True},
        )
        assert r_ok.status_code == 200, r_ok.text
        data = r_ok.json()
        assert data["ok"] is True
        assert data["replayed"] is False
        assert data["session_status"] == "ended"
        assert data["generation_mode"] == "llm"
        assert data["message_count"] == 4
        assert "## 核心概念精炼" in data["body"]
        assert "## 结合我的项目 · 面试表达要点" in data["body"]
        assert "## 本次暴露的盲区与追问风险" in data["body"]
        assert len(data["sources"]) == 3
        assert data["side_effects"] == {"srs_cards_created": 0, "memories_created": 0}
        assert llm_calls == 1

        # Idempotent replay must NOT call LLM again
        r_replay = await client.post(
            f"/api/v1/voice-companion/sessions/{sess.id}/finish-note",
            headers=headers,
            json={"request_id": "note-req-1", "end_session": True},
        )
        assert r_replay.status_code == 200
        assert r_replay.json()["replayed"] is True
        assert r_replay.json()["version_id"] == data["version_id"]
        assert llm_calls == 1

        # Conflicting note_id under same request_id -> 409
        r_conflict = await client.post(
            f"/api/v1/voice-companion/sessions/{sess.id}/finish-note",
            headers=headers,
            json={"request_id": "note-req-1", "note_id": 999999},
        )
        assert r_conflict.status_code == 409

    # Verify compact receipt persistence (no duplicated Markdown body inside StudySession.context)
    sess_id = sess.id
    ws_id = ws.id
    note_id = data["note_id"]
    db_session.expire_all()
    saved_sess = await db_session.get(StudySession, sess_id)
    assert saved_sess is not None
    stored_receipt = (saved_sess.context or {}).get("voice_note_receipts", {}).get("note-req-1")
    assert isinstance(stored_receipt, dict)
    assert stored_receipt["version_id"] == data["version_id"]
    assert "body" not in stored_receipt and "payload" not in stored_receipt

    # Verify sequential manual edit + re-organize preserves user version in history and advances cleanly,
    # while a true concurrent edit during Phase 2 LLM execution still triggers conflict=True protection.
    saved_note = await db_session.get(StudyNote, note_id)
    assert saved_note is not None
    user_ver = StudyNoteVersion(
        note_id=saved_note.id,
        base_version_id=saved_note.current_version_id,
        author="USER",
        title="用户手工改过的标题",
        body="用户手工批注内容",
        sources=[],
        session_ids=[sess_id],
        coverage=[m2_id],
        conflict=False,
    )
    db_session.add(user_ver)
    await db_session.flush()
    user_ver_id = user_ver.id
    saved_note.current_version_id = user_ver_id
    saved_note.title = user_ver.title
    await db_session.commit()

    # Simulate a true concurrent manual edit racing Phase 2 LLM call
    concurrent_injected = False
    orig_fake_complete = _fake_complete

    async def _racing_complete(self, messages, **kwargs):
        nonlocal concurrent_injected
        if not concurrent_injected:
            concurrent_injected = True
            from app.db import SessionLocal

            async with SessionLocal() as racer_db:
                racer_note = await racer_db.get(StudyNote, note_id)
                racer_ver = StudyNoteVersion(
                    note_id=note_id,
                    base_version_id=racer_note.current_version_id,
                    author="USER",
                    title="并发手改标题",
                    body="并发手改正文",
                    sources=[],
                    session_ids=[sess_id],
                    coverage=[m2_id],
                    conflict=False,
                )
                racer_db.add(racer_ver)
                await racer_db.flush()
                racer_note.current_version_id = racer_ver.id
                racer_note.title = racer_ver.title
                await racer_db.commit()
        return await orig_fake_complete(self, messages, **kwargs)

    monkeypatch.setattr("app.domains.study.voice.companion_notes.AgentAdapter.complete", _racing_complete)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_second = await client.post(
            f"/api/v1/voice-companion/sessions/{sess_id}/finish-note",
            headers=headers,
            json={"request_id": "note-req-2", "note_id": note_id, "end_session": True},
        )
        assert r_second.status_code == 200, r_second.text
        d2 = r_second.json()
        assert d2["conflict"] is True

    # In-flight concurrent USER edit must remain current_version_id (never clobbered)
    db_session.expire_all()
    refreshed_note = await db_session.get(StudyNote, note_id)
    assert refreshed_note is not None
    assert refreshed_note.title == "并发手改标题"

    # Verify DB state: StudyNote & StudyNoteVersion created; ZERO StudyCard and ZERO MemoryItem created
    note_count = await db_session.scalar(select(func.count(StudyNote.id)).where(StudyNote.workspace_id == ws_id))
    ver_count = await db_session.scalar(
        select(func.count(StudyNoteVersion.id)).where(StudyNoteVersion.note_id == note_id)
    )
    card_count = await db_session.scalar(select(func.count(StudyCard.id)).where(StudyCard.workspace_id == ws_id))
    mem_count = await db_session.scalar(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == ws_id))
    assert note_count == 1
    assert ver_count == 4
    assert card_count == 0
    assert mem_count == 0


@pytest.mark.asyncio
async def test_voice_companion_demo_workspace_fail_closed(db_session, enrolled_default_owner):
    demo_ws = await db_session.scalar(select(Workspace).where(Workspace.slug == "demo"))
    if demo_ws is None:
        demo_ws = Workspace(slug="demo", name="Demo WS", is_demo=True)
        db_session.add(demo_ws)
        await db_session.commit()
    else:
        demo_ws.is_demo = True
        await db_session.commit()

    transport = ASGITransport(app=app)
    headers = {"X-Workspace": "demo", "Authorization": f"Bearer {enrolled_default_owner}"}
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.post("/api/v1/voice-companion/sessions", headers=headers, json={})
        assert r1.status_code in (403, 404)
        r2 = await client.post(
            "/api/v1/voice-companion/sessions/1/finish-note",
            headers=headers,
            json={"request_id": "demo-req"},
        )
        assert r2.status_code in (403, 404)

    # Also verify defense-in-depth _guard_demo returns 403 directly on a demo workspace instance
    from fastapi import HTTPException

    from app.api.v1.voice_companion import _guard_demo

    with pytest.raises(HTTPException) as exc_info:
        _guard_demo(demo_ws)
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_study_chat_send_accepts_voice_context_and_enforces_replay_signature(
    db_session, monkeypatch, enrolled_default_owner
):
    ws, _proj, _card, _jd = await _seed_workspace_with_project_and_jd(db_session, slug="vc-send")
    sess = StudySession(
        workspace_id=ws.id,
        title="语音伴学",
        status="active",
        active_mode="free",
        context={"channel": VOICE_COMPANION_CHANNEL, "mode": "auto"},
    )
    db_session.add(sess)
    await db_session.commit()

    async def _noop_generate(*_args, **_kwargs):
        return None

    monkeypatch.setattr("app.api.v1.study_chat.generate_reply", _noop_generate)
    transport = ASGITransport(app=app)
    headers = {"X-Workspace": ws.slug, "Authorization": f"Bearer {enrolled_default_owner}"}
    payload = {
        "request_id": "vc-http-1",
        "content": "我想聊聊短事务设计",
        "voice_context": {
            "channel": VOICE_COMPANION_CHANNEL,
            "spoken_up_to": "第一句讲并发锁。",
            "spoken_sentence_index": 0,
            "total_sentences": 5,
        },
    }
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.post(f"/api/v1/study/sessions/{sess.id}/messages", headers=headers, json=payload)
        assert r1.status_code == 202, r1.text
        reply_id = r1.json()["assistant_message_id"]

        # Exact replay returns same ticket
        r2 = await client.post(f"/api/v1/study/sessions/{sess.id}/messages", headers=headers, json=payload)
        assert r2.status_code == 202
        assert r2.json()["assistant_message_id"] == reply_id

        # Same request_id with altered voice_context -> 409
        altered = {**payload, "voice_context": {**payload["voice_context"], "spoken_up_to": "改了另一句。"}}
        r3 = await client.post(f"/api/v1/study/sessions/{sess.id}/messages", headers=headers, json=altered)
        assert r3.status_code == 409

    saved_reply = await db_session.get(StudyMessage, reply_id)
    assert saved_reply is not None
    assert saved_reply.coach["voice_context"]["spoken_up_to"] == "第一句讲并发锁。"


@pytest.mark.asyncio
async def test_voice_companion_attaches_explicit_session_id_with_idor_isolation_and_debrief_retired(
    db_session, enrolled_default_owner
):
    ws, _proj, _card, _jd = await _seed_workspace_with_project_and_jd(db_session, slug="vc-attach")
    other_ws = Workspace(slug="vc-other", name="Other Workspace")
    db_session.add(other_ws)
    await db_session.flush()

    text_sess = StudySession(
        workspace_id=ws.id,
        title="Redis 缓存一致性复盘",
        status="active",
        active_mode="free",
        context={"mode": "auto"},
    )
    foreign_sess = StudySession(
        workspace_id=other_ws.id,
        title="Foreign Session",
        status="active",
        active_mode="free",
        context={"mode": "auto"},
    )
    db_session.add_all([text_sess, foreign_sess])
    await db_session.commit()

    transport = ASGITransport(app=app)
    headers = {"X-Workspace": ws.slug, "Authorization": f"Bearer {enrolled_default_owner}"}
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Attaching an active text chat session reuses it directly
        r_attach = await client.post(
            "/api/v1/voice-companion/sessions",
            headers=headers,
            json={"session_id": text_sess.id, "resume_latest": True},
        )
        assert r_attach.status_code == 200, r_attach.text
        body = r_attach.json()
        assert body["session_id"] == text_sess.id
        assert body["resumed"] is True
        assert body["title"] == "Redis 缓存一致性复盘"

        # Foreign workspace session_id must fail closed with 404 (IDOR-safe)
        r_idor = await client.post(
            "/api/v1/voice-companion/sessions",
            headers=headers,
            json={"session_id": foreign_sess.id, "resume_latest": True},
        )
        assert r_idor.status_code == 404

        # Active voice_mock session must NOT be attached (creates fresh session with resumed=False)
        vm_sess = StudySession(
            workspace_id=ws.id,
            title="Voice Mock",
            status="active",
            active_mode="voice_mock",
            context={"voice_mock": True},
        )
        db_session.add(vm_sess)
        await db_session.commit()
        r_vm = await client.post(
            "/api/v1/voice-companion/sessions",
            headers=headers,
            json={"session_id": vm_sess.id, "resume_latest": True},
        )
        assert r_vm.status_code == 200, r_vm.text
        assert r_vm.json()["resumed"] is False
        assert r_vm.json()["session_id"] != vm_sess.id

        # Demo workspace must still fail closed even when session_id is supplied
        demo_ws = await db_session.scalar(select(Workspace).where(Workspace.slug == "demo"))
        if demo_ws is None:
            demo_ws = Workspace(slug="demo", name="Demo WS", is_demo=True)
            db_session.add(demo_ws)
            await db_session.commit()
        r_demo = await client.post(
            "/api/v1/voice-companion/sessions",
            headers={"X-Workspace": "demo", "Authorization": f"Bearer {enrolled_default_owner}"},
            json={"session_id": text_sess.id},
        )
        assert r_demo.status_code in (403, 404)

        # Fresh session uses renamed default title "语音伴学" (never "床头语音")
        r_new = await client.post(
            "/api/v1/voice-companion/sessions",
            headers=headers,
            json={"resume_latest": False},
        )
        assert r_new.status_code == 200, r_new.text
        assert r_new.json()["title"] == "语音伴学"
        assert "床头" not in r_new.json()["title"]

        # Retired debrief endpoints return 404
        r_debrief = await client.post("/api/v1/debrief/import", headers=headers, json={})
        assert r_debrief.status_code == 404

