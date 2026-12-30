"""Controlled adapter contracts for practice. These tests never contact a provider."""
from __future__ import annotations

import json
from copy import deepcopy
from unittest.mock import AsyncMock, create_autospec

import pytest

from app.ai.harness.workflow.mock_graph import VoiceMockTurnSignal, advance_voice_mock_director
from app.ai.harness.workflow.voice_interviewer import interview_voice_turn
from app.ai.llm.adapter import AgentAdapter, LLMCallResult
from app.ai.llm.billing import BillingScope, BudgetPolicyError

_CONFIG = {"provider": "openai", "model": "gpt-4o-mini", "api_key": "synthetic", "base_url": "https://example.invalid"}
_SCOPE = BillingScope(53, "voice_mock:practice:turn")
_BLUEPRINT = {
    "agenda_blocks": [{"id": "a", "target_minutes": 3}, {"id": "b", "target_minutes": 4}],
    "per_question_probe_safety_cap": 2,
    "min_questions": 8,
    "safety_max_turns": 10,
    "calibration_question_count": 2,
}
_PROBE = {
    "decision": "probe_deeper",
    "answer_quote": "缓存",
    "interviewer_text": "缓存失效时怎样限制回源请求？",
    "detected_habit_id": "tradeoff",
    "detected_habit_quote": "这段话并未出现",
}


def _state(**updates):
    return {
        "status": "active", "current_question_index": 0, "duration_minutes": 10,
        "agenda_items": [
            {"title": "热点数据如何处理？", "block_id": "a", "answer_key": "NEVER_SEND"},
            {"title": "请描述可观测性方案。", "block_id": "b"},
            {"title": "如何做故障演练？", "block_id": "b", "is_calibration": True},
        ],
        "total_calibration_count": 0,
        "pinned_prefix": "NEVER_SEND",
        "turn_logs": [{"transcript": "旧回答", "raw_transcript": "NEVER_SEND", "notes": "NEVER_SEND"}],
        **updates,
    }


def _response(**overrides):
    return LLMCallResult(
        ok=True, content=json.dumps({**_PROBE, **overrides}, ensure_ascii=False),
        finish_reason="stop", usage={"prompt_tokens": 21, "completion_tokens": 9, "total_tokens": 30},
    )


async def _run(state=None, *, response=None, elapsed=1, answer="用了多级缓存。", config=_CONFIG, hint=False):
    adapter = create_autospec(AgentAdapter, instance=True, spec_set=True)
    complete = adapter.complete
    complete.return_value = response or _response()
    complete.side_effect = response if isinstance(response, Exception) else None
    result = await interview_voice_turn(
        state or _state(), answer, elapsed_seconds=elapsed, blueprint=_BLUEPRINT,
        habits=[{"id": "tradeoff", "title_zh": "代价"}], adapter=adapter,
        llm_config=config, billing_scope=_SCOPE, hint=hint,
    )
    return result, complete


@pytest.mark.asyncio
async def test_one_answer_grounded_turn_no_private_fields_and_no_hallucinated_habit():
    state = _state()
    original = deepcopy(state)
    reply, complete = await _run(state)
    complete.assert_awaited_once()
    sent = complete.call_args
    assert sent.kwargs["billing_scope"] == _SCOPE
    assert sent.kwargs["cfg"] == {**_CONFIG, "thinking": "disabled"}
    assert "thinking" not in sent.kwargs
    prompt = sent.args[0][-1]["content"]
    assert "旧回答" in prompt and "用了多级缓存。" in prompt
    assert "NEVER_SEND" not in prompt and "synthetic" not in prompt
    assert reply.interviewer_text == _PROBE["interviewer_text"]
    assert reply.generation_mode == "llm" and reply.answer_quote == "缓存" and reply.tokens_used == 30
    assert reply.director.action == "probe_deeper"
    assert reply.director.state["current_question_index"] == 0
    assert reply.director.state["current_question_probe_count"] == 1
    assert reply.director.state["turns_count"] == 1
    assert not reply.director.state.get("habit_hits")
    assert state == original


@pytest.mark.asyncio
async def test_transition_keeps_exact_agenda_and_verified_habit_only():
    reply, complete = await _run(response=_response(
        decision="move_on", interviewer_text="你提到了多级缓存。", detected_habit_quote="多级缓存",
    ))
    complete.assert_awaited_once()
    assert reply.interviewer_text == "你提到了多级缓存。\n请描述可观测性方案。"
    assert reply.director.state["current_question_index"] == 1
    assert reply.director.state["current_block_index"] == 1
    assert reply.director.state["block_started_seconds"] == 1
    assert reply.director.state["habit_hits"] == [{"habit_id": "tradeoff", "quote": "多级缓存", "turn": 1}]
    assert "标尺题 0/0" in reply.director.tail_clock_directive


@pytest.mark.asyncio
@pytest.mark.parametrize(("config", "response", "reason", "calls"), [
    ({}, None, "missing_key", 0),
    ({"source": "unavailable"}, None, "upstream", 0),
    ({**_CONFIG, "source": "denied"}, None, "denied", 0),
    (_CONFIG, BudgetPolicyError("DAILY_BUDGET_EXHAUSTED"), "quota", 1),
    (_CONFIG, BudgetPolicyError("BILLING_UNAVAILABLE", status=503), "upstream", 1),
    (_CONFIG, LLMCallResult(False, error={"kind": "http", "status": 401}), "denied", 1),
    (_CONFIG, LLMCallResult(False, error={"kind": "http", "status": 503}), "upstream", 1),
    (_CONFIG, LLMCallResult(False, error={"kind": "http", "status": 429}), "upstream", 1),
    (_CONFIG, LLMCallResult(False, error={"kind": "http", "status": 429},
                            upstream_error={"upstream_code": "insufficient_quota"}), "quota", 1),
    (_CONFIG, TimeoutError("provider detail"), "upstream", 1),
    (_CONFIG, LLMCallResult(True, content='{"decision":"probe_deeper","reason":"内部判别意见"}'), "invalid_output", 1),
    (_CONFIG, _response(answer_quote="没说过"), "invalid_output", 1),
    (_CONFIG, _response(interviewer_text="能否解释一下你的取舍？"), "invalid_output", 1),
    (_CONFIG, _response(interviewer_text="缓存该怎么办？过期呢？"), "invalid_output", 1),
    (_CONFIG, _response(decision="hint"), "invalid_output", 1),
    (_CONFIG, _response(current_question_index=99), "invalid_output", 1),
    (_CONFIG, _response(decision="move_on", interviewer_text="你提到了缓存。请描述可观测性方案。"), "invalid_output", 1),
])
async def test_unavailable_or_untrusted_output_yields_only_next_original_question(config, response, reason, calls):
    reply, complete = await _run(response=response, config=config)
    assert complete.await_count == calls
    assert reply.generation_mode == "degraded_no_llm"
    assert reply.degraded_reason == reason
    assert reply.interviewer_text == _state()["agenda_items"][1]["title"]
    assert reply.director.state["turns_count"] == 1
    assert reply.director.action == "move_on"


@pytest.mark.asyncio
async def test_hint_never_advances_the_exam_or_uses_a_template():
    response = _response(decision="hint", answer_quote="热点数据", interviewer_text="先区分热点数据的读写频率。")
    hint, complete = await _run(answer="", hint=True, response=response)
    complete.assert_awaited_once()
    assert hint.director is None and hint.interviewer_text == "先区分热点数据的读写频率。"
    assert hint.generation_mode == "llm"
    missing, complete = await _run(answer="", hint=True, config={})
    complete.assert_not_awaited()
    assert missing.director is None and not missing.interviewer_text
    assert missing.degraded_reason == "missing_key"


@pytest.mark.asyncio
@pytest.mark.parametrize(("state", "elapsed", "reason"), [
    (_state(current_question_index=2), 10, "completed_agenda"),
    (_state(turns_count=9), 5, "safety_max_turns"),
    (_state(), 600, "duration_reached"),
    (_state(duration_minutes=20, base_duration_minutes=10), 1200, "duration_reached"),
])
async def test_last_turn_does_not_request_or_publish_another_question(state, elapsed, reason):
    reply, complete = await _run(state, elapsed=elapsed)
    complete.assert_not_awaited()
    assert reply.director.should_finish
    assert reply.director.finish_reason == reason
    assert reply.director.state["current_question_index"] == state["current_question_index"]
    assert reply.director.state["status"] == "finishing"
    assert not reply.interviewer_text and reply.generation_mode == "agenda"
    if reason == "completed_agenda":
        assert reply.director.state["completed_calibration_count"] == 1
        assert "calibration_counted" not in state["agenda_items"][-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [
    {"status": "paused"}, {"status": "finishing"}, {"status": "completed"},
    {"should_finish": True}, {"current_question_index": 3}, {"current_question_index": -1}, {"agenda_items": []},
])
async def test_no_illegal_source_state_advances(overrides):
    with pytest.raises(ValueError):
        await _run(_state(**overrides))


@pytest.mark.asyncio
async def test_explicit_extension_only_and_clock_based_probe_budget():
    state = _state(duration_minutes=20, base_duration_minutes=10, current_question_index=1, block_started_seconds=580)
    signal = VoiceMockTurnSignal(decision="probe_deeper")

    def advance(seconds):
        return advance_voice_mock_director(state, signal, elapsed_seconds=seconds, blueprint=_BLUEPRINT)

    assert advance(729).action == "probe_deeper"
    assert advance(730).action == "move_on"
    prohibited, _ = await _run(state, elapsed=730)
    assert prohibited.degraded_reason == "invalid_output" and prohibited.director.action == "move_on"
    with pytest.raises(ValueError):
        await _run(state, answer="   ")

@pytest.mark.asyncio
async def test_repeated_question_older_than_history_window_is_not_spoken_again():
    old = {"interviewer_text": _PROBE["interviewer_text"]}
    state = _state(turn_logs=[old, {}, {}, {}])
    reply, complete = await _run(state)
    complete.assert_awaited_once()
    assert _PROBE["interviewer_text"] not in complete.call_args.args[0][-1]["content"]
    assert reply.degraded_reason == "invalid_output"
    assert reply.interviewer_text == state["agenda_items"][1]["title"]


@pytest.mark.asyncio
async def test_wave5_probe_does_not_label_no_key_as_live_or_request_retest_approval(monkeypatch, db_session, test_workspace):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from acceptance.generality.run_wave5_twin_bench import _probe_voice_practice
    from app.api.deps import get_workspace
    from app.api.v1.voice_mock import router
    from app.db import get_session
    from app.domains.study.voice import mock_workflow as voice_mock_workflow

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[get_workspace] = lambda: test_workspace
    app.dependency_overrides[get_session] = lambda: db_session
    monkeypatch.setattr(voice_mock_workflow, "_resolve_llm_cfg_for_ws", AsyncMock(return_value={}))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        checks = await _probe_voice_practice(client)
    assert checks["voice_mock_live_llm"] is False
    assert checks["voice_mock_stuck_assisted"] is False
    assert checks["voice_mock_distinct_probes"] is False
    assert checks["voice_mock_modes"] == ["degraded_no_llm"] * 3
    assert checks["voice_mock_degraded_reasons"] == ["missing_key"] * 3
    assert checks["voice_mock_tokens_used"] == [None] * 3
    assert checks["voice_mock_replay_ok"] and checks["voice_mock_battle_report_ok"]
    assert checks["voice_mock_retest_blocked"]
