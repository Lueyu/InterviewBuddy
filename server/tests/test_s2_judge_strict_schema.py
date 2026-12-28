"""Tests for S2: Strict `json_schema` constrained decoding, fallback caching, and safe fence unwrapping in rubric_judge."""
from __future__ import annotations

import json

import pytest

from app.ai.eval.rubric_contract import AssessmentJudgeError, compile_rubric
from app.ai.eval.rubric_judge import judge_frozen_answer, judge_open_answer
from app.ai.llm.adapter.types import LLMCallResult
from app.ai.llm.structured_output import clear_schema_capability_cache


def _sample_rubric():
    legacy = {
        "max_points": 10.0,
        "points": [
            {"title": "Retrieval", "detail": "Grounds answers in retrieved evidence."},
            {"title": "Abstention", "detail": "Refuses when evidence is missing."},
        ],
    }
    return compile_rubric(legacy, question_id=7, title="RAG safety", reference_answer="Cite sources or abstain.")


def _valid_judgement(rubric, *, text="Retrieve sources. Refuse unsupported answers."):
    return {
        "question_id": 7,
        "answer_revision_id": "rev-1",
        "rubric_version": rubric["rubric_version"],
        "judge_version": "judge-v2",
        "criterion_scores": [
            {
                "criterion_id": c["criterion_id"],
                "score": 3,
                "max_score": 4,
                "answer_quotes": ["Retrieve sources." if idx == 0 else "Refuse unsupported answers."],
                "satisfied_anchors": [f"{c['criterion_id']}:3"],
                "missing_points": ["Missing edge case."],
                "reasoning_summary": "Matches anchor.",
                "why_not_higher": "Missing edge case.",
            }
            for idx, c in enumerate(rubric["criteria"])
        ],
        "critical_errors": [],
        "strengths": ["Clear"],
        "improvements": ["Add edge cases"],
    }


@pytest.mark.asyncio
async def test_frozen_judge_uses_strict_json_schema_omits_prompt_schema_and_falls_back_with_cache():
    clear_schema_capability_cache()
    rubric = _sample_rubric()
    text = "Retrieve sources. Refuse unsupported answers."
    good_json = json.dumps(_valid_judgement(rubric, text=text), ensure_ascii=False)
    cfg = {
        "provider": "openai",
        "model": "gpt-4.1-mini",
        "base_url": "https://api.openai.test/v1",
        "api_key": "sk-test",
    }

    calls: list[dict] = []

    class StrictOkAdapter:
        async def complete(self, messages, **kwargs):
            calls.append({"messages": messages, "kwargs": kwargs})
            return LLMCallResult(ok=True, content=good_json, finish_reason="stop", usage={"prompt_tokens": 50, "completion_tokens": 40, "total_tokens": 90})

    res = await judge_frozen_answer(
        StrictOkAdapter(),
        question_id=7,
        answer_revision_id="rev-1",
        title="RAG safety",
        skill_name="RAG",
        rubric=rubric,
        text=text,
        llm_config=cfg,
    )
    assert res["validation_status"] == "VALID"
    assert res["request_meta"]["structured_output_mode"] == "json_schema"
    assert calls[0]["kwargs"]["response_format"]["type"] == "json_schema"
    assert "json_mode" not in calls[0]["kwargs"]
    # Strict mode omits redundant ~2.5KB schema blob from user prompt!
    sent_payload = json.loads(calls[0]["messages"][1]["content"])
    assert "output_schema" not in sent_payload

    # Now test automatic fallback on HTTP 400 schema_rejected + negative cache reuse on 2nd call
    clear_schema_capability_cache()
    fb_calls: list[dict] = []

    class RejectThenOkAdapter:
        async def complete(self, messages, **kwargs):
            fb_calls.append({"messages": messages, "kwargs": kwargs})
            if "response_format" in kwargs:
                return LLMCallResult(ok=False, error={"kind": "http", "status": 400, "schema_rejected": True})
            return LLMCallResult(ok=True, content=f"```json\n{good_json}\n```", finish_reason="stop", usage={"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100})

    res_fb = await judge_frozen_answer(
        RejectThenOkAdapter(),
        question_id=7,
        answer_revision_id="rev-1",
        title="RAG safety",
        skill_name="RAG",
        rubric=rubric,
        text=text,
        llm_config=cfg,
    )
    assert res_fb["validation_status"] == "VALID"
    assert res_fb["request_meta"]["structured_output_mode"] == "json_object_fallback"
    assert len(fb_calls) == 2
    assert "response_format" in fb_calls[0]["kwargs"]
    assert fb_calls[1]["kwargs"].get("json_mode") is True
    assert "output_schema" in json.loads(fb_calls[1]["messages"][1]["content"])

    # Second call hits negative cache -> straight to json_object in 1 network call!
    fb_calls.clear()
    res_cached = await judge_frozen_answer(
        RejectThenOkAdapter(),
        question_id=7,
        answer_revision_id="rev-1",
        title="RAG safety",
        skill_name="RAG",
        rubric=rubric,
        text=text,
        llm_config=cfg,
    )
    assert res_cached["validation_status"] == "VALID"
    assert res_cached["request_meta"]["structured_output_mode"] == "json_object"
    assert len(fb_calls) == 1
    assert fb_calls[0]["kwargs"].get("json_mode") is True
    clear_schema_capability_cache()


@pytest.mark.asyncio
async def test_frozen_and_open_judge_unwrap_fences_but_still_reject_duplicate_keys():
    rubric = _sample_rubric()
    text = "Retrieve sources. Refuse unsupported answers."
    good_json = json.dumps(_valid_judgement(rubric, text=text), ensure_ascii=False)

    class ThinkFencedAdapter:
        async def complete(self, messages, **kwargs):
            return LLMCallResult(ok=True, content=f"<think>checking anchors</think>\n```json\n{good_json}\n```", finish_reason="stop")

    res = await judge_frozen_answer(
        ThinkFencedAdapter(),
        question_id=7,
        answer_revision_id="rev-1",
        title="RAG safety",
        skill_name="RAG",
        rubric=rubric,
        text=text,
    )
    assert res["validation_status"] == "VALID"
    # P1-1: successful raw_response MUST be stored as clean unwrapped JSON so cache & outbox json.loads() never fail!
    rehydrated = json.loads(res["raw_response"])
    assert rehydrated["question_id"] == 7

    class DupKeyFencedAdapter:
        async def complete(self, messages, **kwargs):
            return LLMCallResult(ok=True, content='```json\n{"question_id":7,"question_id":8}\n```', finish_reason="stop")

    with pytest.raises(AssessmentJudgeError) as exc:
        await judge_frozen_answer(
            DupKeyFencedAdapter(),
            question_id=7,
            answer_revision_id="rev-1",
            title="RAG safety",
            skill_name="RAG",
            rubric=rubric,
            text=text,
        )
    assert exc.value.category == "INVALID_JSON"

    # Open answer judge also unwraps fenced JSON, rejects duplicate keys, uses workspace-aware probing,
    # and NEVER overrides adapter.complete's tenant routing with `cfg=...`.
    clear_schema_capability_cache()
    open_calls: list[dict] = []
    ws_probe_calls: list[int] = []
    global_probe_calls = 0

    class OpenStrictTenantAdapter:
        async def _effective(self):
            nonlocal global_probe_calls
            global_probe_calls += 1
            return {"provider": "openai", "model": "owner-global", "base_url": "https://owner.test/v1", "api_key": "sk-owner"}

        async def _effective_for_workspace(self, workspace_id, *, session=None):
            del session
            ws_probe_calls.append(workspace_id)
            return {"provider": "openai", "model": "gpt-4.1", "base_url": "https://tenant.test/v1", "api_key": "sk-tenant"}

        async def complete(self, messages, **kwargs):
            open_calls.append(kwargs)
            if "response_format" in kwargs and len(open_calls) == 1:
                return LLMCallResult(ok=False, error={"kind": "http", "status": 400, "schema_rejected": True})
            body = json.dumps({"points": 4.0, "reasoning": "Covered Retrieval clearly.", "hit": ["Retrieval"], "missing": ["Abstention"]})
            return LLMCallResult(ok=True, content=f"```json\n{body}\n```", finish_reason="stop")

    class _FakeTrace:
        workspace_id = 42

    open_res = await judge_open_answer(
        OpenStrictTenantAdapter(),
        title="RAG",
        skill_name="RAG",
        rubric={"max_points": 5.0, "points": [{"title": "Retrieval"}, {"title": "Abstention"}]},
        text="We retrieve evidence first.",
        trace=_FakeTrace(),
        session=object(),
    )
    assert open_res is not None and open_res["points"] == 4.0 and open_res["verdict"] == "CORRECT"
    assert ws_probe_calls == [42] and global_probe_calls == 0
    assert len(open_calls) == 2
    assert open_calls[0]["response_format"]["type"] == "json_schema"
    assert "cfg" not in open_calls[0] and "cfg" not in open_calls[1]
    assert open_calls[1].get("json_mode") is True

    # Duplicate keys & NaN rejected in judge_open_answer too
    class OpenBadJsonAdapter:
        async def complete(self, messages, **kwargs):
            return LLMCallResult(ok=True, content='{"points":4,"points":5,"reasoning":"dup","hit":[],"missing":[]}', finish_reason="stop")

    assert await judge_open_answer(
        OpenBadJsonAdapter(),
        title="RAG",
        skill_name="RAG",
        rubric={"max_points": 5.0, "points": [{"title": "Retrieval"}]},
        text="We retrieve evidence first.",
    ) is None

    # Non-schema HTTP 400 (e.g. context_too_long) must NOT fall back or poison negative schema cache
    clear_schema_capability_cache()
    non_schema_calls: list[dict] = []
    cfg_ns = {"provider": "openai", "model": "gpt-4.1-mini", "base_url": "https://ns.test/v1", "api_key": "sk-test"}

    class NonSchema400Adapter:
        async def complete(self, messages, **kwargs):
            non_schema_calls.append(kwargs)
            return LLMCallResult(ok=False, error={"kind": "http", "status": 400, "schema_rejected": False})

    with pytest.raises(AssessmentJudgeError) as exc_ns:
        await judge_frozen_answer(
            NonSchema400Adapter(),
            question_id=7,
            answer_revision_id="rev-1",
            title="RAG safety",
            skill_name="RAG",
            rubric=rubric,
            text=text,
            llm_config=cfg_ns,
        )
    assert exc_ns.value.category == "PROVIDER_REJECTED"
    assert len(non_schema_calls) == 1
    from app.ai.llm.structured_output import is_endpoint_schema_unsupported
    assert is_endpoint_schema_unsupported(cfg_ns) is False
    clear_schema_capability_cache()
