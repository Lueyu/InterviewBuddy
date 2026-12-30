"""PostgreSQL / HTTP regressions for a single shared interview transcript."""
import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app import db
from app.ai.llm.adapter import AgentAdapter, LLMCallResult
from app.api.deps import get_workspace
from app.api.v1 import study_chat, voice_mock
from app.domains.study.voice import mock_workflow as voice_mock_workflow, session as voice_session
from app.models import Exam, StudyMessage, StudySession


def client_for(workspace):
    app = FastAPI()
    app.include_router(voice_mock.router)
    app.include_router(study_chat.router)

    async def isolated_session():
        async with db.SessionLocal() as session:
            yield session

    app.dependency_overrides[get_workspace] = lambda: workspace
    app.dependency_overrides[db.get_session] = isolated_session
    app.dependency_overrides[study_chat.get_workspace_principal] = lambda: None
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_concurrent_answer_has_one_model_attempt_and_exact_receipt(db_session, test_workspace, monkeypatch):
    row = StudySession(workspace_id=test_workspace.id, title="口述", context={"active_model_id": "test-choice"})
    db_session.add(row)
    await db_session.commit()
    attempts = []
    original = voice_session.interview_voice_turn

    async def track(*args, **kwargs):
        attempts.append(args[1])
        return await original(*args, **kwargs)

    async def config(*args, **kwargs):
        assert kwargs["override_model_id"] == "test-choice"
        return {}

    monkeypatch.setattr(voice_session, "interview_voice_turn", track)
    monkeypatch.setattr(voice_mock_workflow, "resolve_effective_llm_config", config)
    async with client_for(test_workspace) as c:
        start = {"duration_minutes": 10, "session_id": row.id, "calibration_question_count": 0}
        responses = await asyncio.gather(*(c.post("/voice-mock/start", json=start) for _ in range(2)))
        assert all(r.status_code == 200 and r.json()["session_id"] == row.id for r in responses)
        assert responses[0].json()["exam_id"] == responses[1].json()["exam_id"]
        assert responses[0].json()["state"]["duration_minutes"] == 10
        assert "pinned_prefix" not in responses[0].text
        path = f"/voice-mock/{row.id}/turn"
        body = {"turn_id": "mobile-1", "expected_version": 0, "transcript": "我用缓存降低访问延迟。"}
        assert (await c.post(path, json={"transcript": "no cursor"})).status_code == 422
        assert (await c.post(path, json={**body, "transcript": " "})).status_code == 422
        left, right = await asyncio.gather(c.post(path, json=body), c.post(path, json=body))
        assert left.status_code == right.status_code == 200
        first = left.json()
        assert first == right.json()
        assert attempts == [body["transcript"]]
        assert first["generation_mode"] == "degraded_no_llm" and first["degraded_reason"] == "missing_key"
        assert first["state"]["version"] == first["state"]["turns_count"] == 1
        assert first["state"]["current_question_index"] == 1
        assert (await c.post(path, json={**body, "transcript": "另一个回答"})).status_code == 409
        assert (await c.post(path, json={**body, "turn_id": "different"})).status_code == 409
        assert attempts == [body["transcript"]]
        current = (await c.get("/voice-mock/current")).json()
        assert current["state"]["last_turn_id"] == body["turn_id"]
        assert current["interviewer_text"] == first["interviewer_text"]
        chat = study_chat.router.prefix + f"/{row.id}"
        double = await c.post(chat + "/messages", json={"request_id": "chat-1", "content": "旧路径"})
        assert double.status_code == 409
        assert (await c.patch(chat, json={"active_mode": "free"})).status_code == 409
        second = {**body, "transcript": "我用回放确认召回率。", "turn_id": "mobile-2", "expected_version": 1}
        reply = (await c.post(path, json=second)).json()
        assert reply["state"]["version"] == 2
        assert (await c.post(path, json=body)).json() == first
        assert len(attempts) == 2
        messages = (await db_session.scalars(select(StudyMessage).where(
            StudyMessage.session_id == row.id).order_by(StudyMessage.id))).all()
        assert [m.role for m in messages] == ["assistant", "user", "assistant", "user", "assistant"]
        assert [m.content for m in messages] == [responses[0].json()["interviewer_text"], body["transcript"],
                                                 first["interviewer_text"], second["transcript"], reply["interviewer_text"]]
        assert all(m.status == "completed" for m in messages)


@pytest.mark.asyncio
async def test_authoritative_clock_pause_expiration_and_terminal_recovery(db_session, test_workspace):
    async with client_for(test_workspace) as c:
        start = (await c.post("/voice-mock/start", json={"duration_minutes": 10, "calibration_question_count": 0})).json()
        sid = start["session_id"]
        path = f"/voice-mock/{sid}"
        row = await db_session.get(StudySession, sid)
        vm = dict(row.context["voice_mock"])
        vm["running_since"] = (datetime.now(timezone.utc) - timedelta(seconds=610)).isoformat()
        row.context = {**row.context, "voice_mock": vm}
        await db_session.commit()
        turn = {"turn_id": "stale", "expected_version": 0, "transcript": "已过时", "elapsed_seconds": 0}
        assert (await c.post(path + "/turn", json=turn)).status_code == 409
        paused = (await c.post(path + "/pause", json={"elapsed_seconds": 1})).json()
        assert paused["state"]["elapsed_seconds"] >= 610
        assert (await c.post(path + "/turn", json=turn)).status_code == 409
        resumed = (await c.post(path + "/resume")).json()
        assert resumed["state"]["elapsed_seconds"] >= 610
        for _ in range(2):
            assert (await c.post(path + "/extend")).json()["duration_minutes"] == 20
        for i in range(start["state"]["question_count"]):
            body = {**turn, "expected_version": i, "turn_id": f"v-{i}"}
            result = await c.post(path + "/turn", json=body)
            assert result.status_code == 200
        assert result.json()["should_finish"] is True
        assert (await c.get("/voice-mock/current")).json()["status"] == "finishing"
        assert (await c.post(path + "/turn", json=body)).json() == result.json()
        assert (await c.post(path + "/turn", json={**turn, "expected_version": i + 1})).status_code == 409
        await c.post(path + "/finish")
        assert (await c.get("/voice-mock/current")).json()["calibration_questions"] == []
        confirmed = await c.post(path + "/confirm-transcript", json={"confirmations": []})
        assert confirmed.json()["battle_report"]["score"] is None
        assert (await c.get("/voice-mock/current")).json()["session_id"] is None
        assert (await c.post(path + "/turn", json=body)).json() == result.json()
        exam = await db_session.get(Exam, start["exam_id"])
        assert exam.status == Exam.STATUS_COMPLETED and exam.score is None


@pytest.mark.asyncio
async def test_lost_database_write_after_provider_never_recharges(db_session, test_workspace, monkeypatch):
    from app.ai.harness.workflow import voice_interviewer

    calls = []
    real_snapshot = voice_session.snapshot

    async def configured(*args, **kwargs):
        return {"api_key": "test-double", "source": "byok"}

    async def provider(*args, **kwargs):
        calls.append(1)
        return voice_interviewer._Suggestion(
            decision="probe_deeper", answer_quote="缓存", interviewer_text="缓存失效时怎样恢复？",
        ), None, 42

    def fail_after_generation(*args):
        assert calls == [1]
        raise RuntimeError("simulated write failure")

    async with client_for(test_workspace) as c:
        start = (await c.post("/voice-mock/start", json={"fast_8q": True})).json()
        path = f"/voice-mock/{start['session_id']}/turn"
        body = {"turn_id": "lost-reply", "expected_version": 0, "transcript": "缓存热点数据。"}
        monkeypatch.setattr(voice_mock_workflow, "_resolve_llm_cfg_for_ws", configured)
        real_suggest = voice_interviewer._suggest

        async def controlled_suggest(*args, **kwargs):
            cfg = args[2]
            if cfg.get("api_key"):
                return await provider()
            return await real_suggest(*args, **kwargs)

        monkeypatch.setattr(voice_interviewer, "_suggest", controlled_suggest)
        monkeypatch.setattr(voice_session, "snapshot", fail_after_generation)
        with pytest.raises(RuntimeError, match="simulated write failure"):
            await c.post(path, json=body)
        monkeypatch.setattr(voice_session, "snapshot", real_snapshot)
        current = (await c.get("/voice-mock/current")).json()
        assert current["state"]["version"] == 0
        assert (await c.post(path, json={**body, "transcript": "变更"})).status_code == 409
        result = (await c.post(path, json=body)).json()
        assert result["state"]["version"] == 1 and result["degraded_reason"] == "unconfirmed"
        assert result["generation_mode"] == "degraded_no_llm"
        assert (await c.post(path, json=body)).json() == result
        assert calls == [1]


@pytest.mark.asyncio
async def test_two_grounded_replies_share_system_text_and_replay_once(db_session, test_workspace, monkeypatch):
    """Exercise the structured parser and HTTP persistence with the provider stubbed."""
    prompts = []
    probes = {"缓存": "缓存击穿时怎么限制回源？", "限流": "限流阈值怎么定？"}

    async def configured(*args):
        return {"api_key": "synthetic", "provider": "openai", "model": "gpt-4o-mini",
                "base_url": "https://example.invalid", "source": "byok"}

    async def respond(self, messages, *, billing_scope, **kwargs):
        assert billing_scope.workspace_id == test_workspace.id
        quote = list(probes)[len(prompts)]
        assert quote in messages[1]["content"]
        prompts.append(messages[0]["content"])
        return LLMCallResult(
            ok=True, content=json.dumps({"decision": "probe_deeper", "answer_quote": quote,
                                         "interviewer_text": probes[quote]}),
            finish_reason="stop", usage={"prompt_tokens": 21, "completion_tokens": 9, "total_tokens": 30},
        )

    monkeypatch.setattr(voice_mock_workflow, "_resolve_llm_cfg_for_ws", configured)
    monkeypatch.setattr(AgentAdapter, "complete", respond)
    async with client_for(test_workspace) as c:
        start = (await c.post("/voice-mock/start", json={"fast_8q": True})).json()
        assert start["prefix_sha256"] is None
        path = f"/voice-mock/{start['session_id']}/turn"
        for i, (quote, probe) in enumerate(probes.items()):
            body = {"turn_id": f"probe-{i}", "expected_version": i, "transcript": f"这里应该用{quote}。"}
            answer = (await c.post(path, json=body)).json()
            assert answer["generation_mode"] == "llm"
            assert answer["state"]["version"] == i + 1
            assert answer["state"]["current_question_index"] == 0
            assert answer["interviewer_text"] == probe and answer["answer_quote"] == quote
            assert answer["prefix_sha256"] == hashlib.sha256(prompts[0].encode()).hexdigest()
            assert (await c.post(path, json=body)).json() == answer
        assert len(prompts) == 2 and prompts[0] == prompts[1]
