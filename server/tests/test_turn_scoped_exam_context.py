"""Unit tests for turn-scoped exam context mounting, ambient exam pointers, and voice-mock resource lookup."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.harness.context.assembler import ContextDomainHooks, compose_context_request
from app.domains.study.exam_attachments import (
    build_turn_exam_review_binding,
    extract_all_exam_ids_from_attachments,
    load_voice_mock_resource_dict,
    merge_context_attachments,
    parse_exam_attachments,
)
from app.models import Exam


def test_parse_and_build_turn_exam_bindings_supports_exam_question_and_multi_dedup():
    attachments = [
        {"kind": "project", "ref_id": 9, "label": "AtlasRAG"},
        {"kind": "exam", "ref_id": "42", "label": "模拟考试 · 27.8%", "pinned": False},
        {
            "kind": "exam_question",
            "ref_id": "42:2",
            "label": "第 2 题 · 4-Zone 上下文",
            "meta": {"exam_id": 42, "order_no": 2, "rubric_criterion": "租户隔离"},
            "pinned": False,
        },
        # Duplicate of Q2 must be collapsed
        {"kind": "exam_question", "ref_id": "42:2", "label": "dup"},
        # Unpinned removal marker must be ignored
        {"kind": "exam", "ref_id": "99", "label": "old", "unpin": True},
        # Malformed id ignored without error
        {"kind": "exam", "ref_id": "not-an-id", "label": "bad"},
    ]
    parsed = parse_exam_attachments(attachments)
    assert [(p["exam_id"], p["order_no"]) for p in parsed] == [(42, None), (42, 2)]
    assert parsed[1]["rubric_criterion"] == "租户隔离"

    binding = build_turn_exam_review_binding(attachments, review_mode="interviewer")
    assert binding is not None
    assert binding["exam_id"] == 42
    assert binding["order_no"] is None
    assert binding["review_mode"] == "interviewer"
    assert len(binding["items"]) == 2
    assert binding["items"][1] == {"exam_id": 42, "order_no": 2, "rubric_criterion": "租户隔离"}


def test_merge_context_attachments_ephemeral_pin_and_unpin_lifecycle():
    # Turn 1: attach one ephemeral exam -> active this turn, NOT persisted into pinned_contexts
    pinned1, merged1 = merge_context_attachments(
        [],
        [{"kind": "exam", "ref_id": 42, "label": "模拟考试", "pinned": False}],
    )
    assert pinned1 == []
    assert [m["ref_id"] for m in merged1] == [42]

    # Turn 2: no incoming attachments -> empty (default does NOT re-attach!)
    pinned2, merged2 = merge_context_attachments(pinned1, None)
    assert pinned2 == []
    assert merged2 == []

    # Turn 3: user pins exam 42 -> saved in pinned_contexts
    pinned3, merged3 = merge_context_attachments(
        pinned2,
        [{"kind": "exam", "ref_id": 42, "label": "模拟考试", "pinned": True}],
    )
    assert len(pinned3) == 1 and pinned3[0]["ref_id"] == 42
    assert [m["ref_id"] for m in merged3] == [42]

    # Turn 4: user sends plain follow-up -> pinned exam 42 carries over automatically
    pinned4, merged4 = merge_context_attachments(pinned3, [])
    assert len(pinned4) == 1
    assert [m["ref_id"] for m in merged4] == [42]

    # Turn 5: user unpins exam 42 -> removed from pinned_contexts and excluded from this turn
    pinned5, merged5 = merge_context_attachments(
        pinned4,
        [{"kind": "exam", "ref_id": 42, "label": "模拟考试", "pinned": False, "unpin": True}],
    )
    assert pinned5 == []
    assert merged5 == []


def test_compose_context_request_ambient_exam_pointer_preserves_static_prefix():
    hooks = ContextDomainHooks(
        teaching_prompt_fn=lambda _action, _lang: "STATIC_TEACH",
    )

    turn_plain = {
        "session_id": 12,
        "pack_id": "ai-engineering",
        "action": "explain",
        "question": "帮我讲讲什么是分布式事务的两阶段提交",
        "sources": [],
        "coach": {},
        "history": [],
        "exam_review": None,
        "ambient_exam_ref": {
            "exam_id": 42,
            "title": "模拟考试 · Prefix KV-Cache",
            "kind": "diagnosis",
            "status": "COMPLETED",
            "score": 27.8,
            "question_count": 5,
            "source": "split_pane_open",
        },
        "review_mode": "socratic",
    }
    # Warm pack registry once so both turns compare steady-state prefix byte equality
    compose_context_request(dict(turn_plain), {}, "zh-CN", hooks=hooks)
    compose_context_request(turn_plain, {}, "zh-CN", hooks=hooks)
    req_data = turn_plain["request_data"]
    directives = req_data.get("turn_directives") or {}

    # No eager exam_review_directive; lightweight ambient handle sits in volatile Zone 4 only
    assert "exam_review_directive" not in directives
    assert req_data["ambient_exam_ref"]["exam_id"] == 42
    assert "NOT eagerly attached" in directives["ambient_exam_directive"]
    assert "get_resource(kind='exam', id='42:<order_no>')" in directives["ambient_exam_directive"]
    assert "Socratic" in directives["ambient_exam_directive"]
    # Static prefix stays byte-stable for KV-Cache
    assert "42" not in turn_plain["instruction"]
    assert "Prefix KV-Cache" not in turn_plain["instruction"]

    # Explicit attached turn uses exam_review_directive (including interviewer mode)
    turn_attached = {
        "session_id": 12,
        "action": "explain",
        "question": "深挖第 2 题",
        "sources": [],
        "coach": {},
        "history": [],
        "exam_review": {"exam_id": 42, "order_no": 2, "review_mode": "interviewer", "rubric_criterion": None},
        "ambient_exam_ref": None,
    }
    compose_context_request(turn_attached, {}, "zh-CN", hooks=hooks)
    att_directives = turn_attached["request_data"].get("turn_directives") or {}
    assert "exam_review_directive" in att_directives
    assert "ambient_exam_directive" not in att_directives
    assert "Interviewer follow-up mode" in att_directives["exam_review_directive"]
    assert turn_attached["instruction"] == turn_plain["instruction"]


@pytest.mark.asyncio
async def test_load_voice_mock_resource_dict_extracts_battle_report():
    exam = SimpleNamespace(
        id=88,
        title="语音模拟面 · AI Agent 架构",
        kind=Exam.KIND_VOICE_MOCK,
        status=Exam.STATUS_COMPLETED,
        score=76.0,
        completed_at=None,
        interview_config={},
        summary={
            "voice_battle_report": {
                "generation_mode": "llm",
                "overall_score": 76.0,
                "readiness_level": "ready_with_gaps",
                "executive_summary": "架构思路清晰，但容错细节偏弱。",
                "dimension_scores": [{"name": "系统设计", "score": 80}],
                "skill_assessments": [{"skill_key": "rag", "verdict": "PARTIAL"}],
                "question_reviews": [{"order_no": 1, "question": "RAG 召回排障", "verdict": "PARTIAL"}],
                "coaching_plan": ["补强重排延迟预算"],
            }
        },
    )
    fake_session = SimpleNamespace(get=AsyncMock(return_value=None))
    res = await load_voice_mock_resource_dict(fake_session, 1, exam)
    assert res is not None
    assert res["exam_id"] == 88
    assert res["kind"] == Exam.KIND_VOICE_MOCK
    assert res["executive_summary"] == "架构思路清晰，但容错细节偏弱。"
    assert res["question_reviews"][0]["question"] == "RAG 召回排障"
    assert res["user_answer_provenance"] == "user_statement"


@pytest.mark.asyncio
async def test_security_exam_attachment_ownership_extraction_and_unpin_precedence():
    # 1. pinned=True + unpin=True must unpin and NEVER persist into pinned_list
    pinned, merged = merge_context_attachments(
        [{"kind": "exam", "ref_id": 42, "label": "old", "pinned": True}],
        [
            {"kind": "exam", "ref_id": 42, "label": "old", "pinned": True, "unpin": True},
            {"kind": "exam", "ref_id": 999, "label": "foreign", "pinned": True, "unpin": True},
        ],
    )
    assert pinned == []
    assert merged == []

    # 2. Uncapped extractor catches 5th+ exam IDs AND mismatched meta.exam_id vs ref_id
    payload = [
        {"kind": "exam", "ref_id": 1},
        {"kind": "exam", "ref_id": 2},
        {"kind": "exam", "ref_id": 3},
        {"kind": "exam", "ref_id": 4},
        {"kind": "exam", "ref_id": 505},
        {"kind": "exam_question", "ref_id": "606:2", "meta": {"exam_id": 1, "order_no": 2}},
        {"kind": "exam", "ref_id": 707, "unpin": True},
    ]
    extracted = extract_all_exam_ids_from_attachments(payload)
    assert extracted == {1, 2, 3, 4, 505, 606}

    # 3. Malformed voice_session_id does not raise ValueError
    bad_exam = SimpleNamespace(
        id=89,
        title="损坏语音面",
        kind=Exam.KIND_VOICE_MOCK,
        status=Exam.STATUS_COMPLETED,
        score=None,
        completed_at=None,
        interview_config={"voice_session_id": "not-a-number"},
        summary={},
    )
    fake_session = SimpleNamespace(get=AsyncMock(return_value=None))
    assert await load_voice_mock_resource_dict(fake_session, 1, bad_exam) is None
    fake_session.get.assert_not_called()
