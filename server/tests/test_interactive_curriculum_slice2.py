"""Slice 2 tests: 5-stage Ebbinghaus SRS, curriculum progress API, Pack-declarative 3-question
mastery gate workflow, anti-peek DB lock, counterfactual structured LLM sensitivity, and
honest no-key degradation.
"""
from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from model_transport_fixtures import install_model_transport

from app.ai.harness.context.assembler import compose_context_request
from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm.structured_output import compile_strict_response_format
from app.api.v1 import study_notes as notes_api
from app.domains.study.curriculum import (
    CurriculumCardIn,
    CurriculumLessonIn,
    MasteryGateLLMOutput,
    abort_mastery_gate,
    apply_deterministic_mastery_verdict,
    build_curriculum_progress,
    compute_next_srs_state,
    evaluate_mastery_gate,
    import_curriculum_items,
    mark_mastery_peeked,
    record_mastery_turn,
    resolve_pack_mastery_rubric,
    start_mastery_gate,
)
from app.domains.study.curriculum.srs import utcnow
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.models import StudyMessage, StudySession
from app.models.study_notes import StudyCard, StudyNote

SYNTHETIC_LLM_CFG = {
    "provider": "openai",
    "model": "gpt-4o-mini",
    "base_url": "https://mastery-fixture.invalid/v1",
    "api_key": "sk-fixture-mastery-key-20261218",
}


def test_ebbinghaus_five_stage_scheduler_ladder_and_hard_again_rules():
    t0 = utcnow()
    # Stage 0 -> 1 (1d) -> 2 (3d) -> 3 (7d) -> 4 (14d) -> 4 (30d maintenance)
    expected_ladder = [(1, 1), (2, 3), (3, 7), (4, 14), (4, 30)]
    stage, interval, streak, lapses = 0, 0, 0, 0
    for idx, (exp_stage, exp_days) in enumerate(expected_ladder, start=1):
        tr = compute_next_srs_state(
            stage=stage, interval_days=interval, streak=streak, lapses=lapses, rating="good", now=t0
        )
        assert tr.stage == exp_stage
        assert tr.interval_days == exp_days
        assert tr.streak == idx
        assert tr.lapses == 0
        assert tr.next_review_at == t0 + timedelta(days=exp_days)
        stage, interval, streak, lapses = tr.stage, tr.interval_days, tr.streak, tr.lapses

    # Hard holds current stage, zeroes streak, halves interval (floor 1d)
    tr_hard = compute_next_srs_state(
        stage=3, interval_days=7, streak=3, lapses=0, rating="hard", now=t0
    )
    assert tr_hard.stage == 3
    assert tr_hard.interval_days == 3
    assert tr_hard.streak == 0
    assert tr_hard.lapses == 0
    assert tr_hard.next_review_at == t0 + timedelta(days=3)

    tr_hard_floor = compute_next_srs_state(
        stage=1, interval_days=1, streak=1, lapses=0, rating="hard", now=t0
    )
    assert tr_hard_floor.interval_days == 1

    # Again resets to stage 0, increments lapses, schedules +10m
    tr_again = compute_next_srs_state(
        stage=3, interval_days=7, streak=3, lapses=1, rating="again", now=t0
    )
    assert tr_again.stage == 0
    assert tr_again.interval_days == 0
    assert tr_again.streak == 0
    assert tr_again.lapses == 2
    assert tr_again.next_review_at == t0 + timedelta(minutes=10)


def test_mastery_llm_schema_compiles_for_strict_json_schema_and_pack_isolation():
    bootstrap_all_plugins()
    compiled = compile_strict_response_format(MasteryGateLLMOutput)
    assert compiled is not None
    assert compiled["type"] == "json_schema"
    schema = compiled["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"raw_score", "dimensions", "weak_tags", "summary"}

    ai_ws = SimpleNamespace(pack_id="ai-engineering", industry_key="tech_ai")
    mc_ws = SimpleNamespace(pack_id="management-consulting", industry_key="management_consulting")
    ai_rubric = resolve_pack_mastery_rubric(ai_ws)
    mc_rubric = resolve_pack_mastery_rubric(mc_ws)
    assert [d["key"] for d in ai_rubric["required_dimensions"]] == [
        "mechanism",
        "tradeoffs_or_cost",
        "verified_metrics_or_bounds",
    ]
    # Legacy short alias keys on imported cards must normalize to Pack's 3 canonical Chinese dimensions without leaking raw keys
    aliased_rubric = resolve_pack_mastery_rubric(
        ai_ws, card_required_keys=["mechanism", "tradeoffs", "metric", "failure_mode"]
    )
    assert [d["key"] for d in aliased_rubric["required_dimensions"]] == [
        "mechanism",
        "tradeoffs_or_cost",
        "verified_metrics_or_bounds",
    ]
    assert "mece_structure" in [d["key"] for d in mc_rubric["required_dimensions"]]
    assert "mechanism" not in [d["key"] for d in mc_rubric["required_dimensions"]]


def test_deterministic_guard_caps_score_when_dimension_missing_or_peeked():
    req_dims = [
        {"key": "mechanism", "label_zh": "核心机制与边界条件", "label_en": "Mechanism"},
        {"key": "tradeoffs_or_cost", "label_zh": "方案权衡与成本代价", "label_en": "Tradeoffs"},
        {"key": "verified_metrics_or_bounds", "label_zh": "量化口径或诚实退路", "label_en": "Metrics"},
    ]
    missing_out = MasteryGateLLMOutput(
        raw_score=86,
        dimensions=[
            {"key": "mechanism", "covered": True, "verbatim_quote": "RRF uses 1/(k+rank)", "gap": ""},
            {"key": "tradeoffs_or_cost", "covered": False, "verbatim_quote": "", "gap": "未说明内存与延迟代价"},
            {"key": "verified_metrics_or_bounds", "covered": True, "verbatim_quote": "Recall@10 +12%", "gap": ""},
        ],
        weak_tags=["漏讲内存开销"],
        summary="机制清晰但缺少代价权衡。",
    )
    verdict_missing = apply_deterministic_mastery_verdict(
        missing_out,
        required_dimensions=req_dims,
        pass_score=80,
        missing_dimension_score_cap=60,
        peeked=False,
    )
    assert verdict_missing["final_score"] == 60
    assert verdict_missing["capped"] is True
    assert verdict_missing["verdict"] == "again"
    assert verdict_missing["missing_dimensions"] == ["tradeoffs_or_cost"]

    all_ok_out = MasteryGateLLMOutput(
        raw_score=91,
        dimensions=[
            {"key": "mechanism", "covered": True, "verbatim_quote": "RRF", "gap": ""},
            {"key": "tradeoffs_or_cost", "covered": True, "verbatim_quote": "2C2G memory", "gap": ""},
            {"key": "verified_metrics_or_bounds", "covered": True, "verbatim_quote": "P95 18ms", "gap": ""},
        ],
        weak_tags=[],
        summary="三维度完整闭环。",
    )
    verdict_peeked = apply_deterministic_mastery_verdict(
        all_ok_out,
        required_dimensions=req_dims,
        pass_score=80,
        missing_dimension_score_cap=60,
        peeked=True,
    )
    assert verdict_peeked["final_score"] == 60
    assert verdict_peeked["verdict"] == "again"
    assert "peeked_during_gate" in verdict_peeked["capped_reasons"]
    assert "通关中途偷看讲义" in verdict_peeked["weak_tags"]

    verdict_pass = apply_deterministic_mastery_verdict(
        all_ok_out,
        required_dimensions=req_dims,
        pass_score=80,
        missing_dimension_score_cap=60,
        peeked=False,
    )
    assert verdict_pass["final_score"] == 91
    assert verdict_pass["capped"] is False
    assert verdict_pass["verdict"] == "good"
    assert verdict_pass["passed"] is True


async def _seed_lesson_and_session(db_session, test_workspace):
    lesson = CurriculumLessonIn(
        external_key="d4_hybrid_rag_v2_s2",
        title="第 4 讲 · Hybrid RAG v2 检索架构",
        domain_id="d4_rag_retrieval",
        topic_id="d4_hybrid_rag_v2",
        order_no=4,
        source_repo="InterviewBuddy",
        body_markdown="# Hybrid RAG v2\n\n## 1. 核心机制 {#sec_mech}\n\nBM25 + HNSW + RRF(k=60)。",
        cards=[
            CurriculumCardIn(
                external_card_key="hnsw_iterative",
                question="为什么 pgvector HNSW 在租户过滤下需要 relaxed_order？代价是什么？",
                answer="防止后过滤召回塌陷；代价是极端稀疏过滤时扫图步数增加，需配 max_scan_tuples 护栏。",
                knowledge_point="HNSW iterative_scan",
                card_kind="tradeoff",
                requires_dimensions=["mechanism", "tradeoffs_or_cost", "verified_metrics_or_bounds"],
            )
        ],
    )
    res = await import_curriculum_items(db_session, test_workspace, [lesson])
    note_id = res["items"][0]["note_id"]
    card = await db_session.scalar(select(StudyCard).where(StudyCard.note_id == note_id))
    assert card is not None

    chat = StudySession(
        workspace_id=test_workspace.id,
        title="Hybrid RAG 3 问通关教室",
        context={},
    )
    db_session.add(chat)
    await db_session.commit()
    return note_id, card.id, chat.id


@pytest.mark.asyncio
async def test_srs_review_endpoint_advances_stages_and_regresses_mastery_on_lapse(db_session, test_workspace):
    note_id, card_id, _chat_id = await _seed_lesson_and_session(db_session, test_workspace)

    # First good review -> stage 1 (1d) and note promoted to MASTERED
    v1 = await notes_api.review_card(card_id, notes_api.ReviewIn(rating="good", request_id="r-1"), test_workspace, db_session)
    assert v1["stage"] == 1 and v1["interval_days"] == 1 and v1["streak"] == 1 and v1["is_due"] is False

    # Replay same request_id -> idempotent
    v1_replay = await notes_api.review_card(card_id, notes_api.ReviewIn(rating="good", request_id="r-1"), test_workspace, db_session)
    assert v1_replay["stage"] == 1 and v1_replay["next_review_at"] == v1["next_review_at"]

    # Conflict on same request_id with different rating -> 409
    with pytest.raises(HTTPException) as exc:
        await notes_api.review_card(card_id, notes_api.ReviewIn(rating="again", request_id="r-1"), test_workspace, db_session)
    assert exc.value.status_code == 409

    note = await db_session.get(StudyNote, note_id)
    assert note is not None and note.mastery_status == "MASTERED"

    # Second good review -> stage 2 (3d)
    v2 = await notes_api.review_card(card_id, notes_api.ReviewIn(rating="good", request_id="r-2"), test_workspace, db_session)
    assert v2["stage"] == 2 and v2["interval_days"] == 3 and v2["streak"] == 2

    # Lapse ('again') -> resets to stage 0, lapses=1, note regresses to IN_PROGRESS
    v3 = await notes_api.review_card(card_id, notes_api.ReviewIn(rating="again", request_id="r-3"), test_workspace, db_session)
    assert v3["stage"] == 0 and v3["lapses"] == 1 and v3["streak"] == 0
    await db_session.refresh(note)
    assert note.mastery_status == "IN_PROGRESS"

    # Verify /study/curriculum/progress aggregates accurately
    prog = await build_curriculum_progress(db_session, test_workspace.id)
    assert prog["summary"]["total_lessons"] == 1
    assert prog["summary"]["mastered_lessons"] == 0
    assert prog["summary"]["in_progress_lessons"] == 1
    assert prog["summary"]["weak_cards_count"] == 1
    assert prog["weak_cards"][0]["id"] == card_id


@pytest.mark.asyncio
async def test_mastery_gate_counterfactual_llm_sensitivity_antipeek_and_no_key_degradation(
    db_session, test_workspace, monkeypatch, mock_private_billing, synthetic_model_dns
):
    bootstrap_all_plugins()
    note_id, card_id, chat_id = await _seed_lesson_and_session(db_session, test_workspace)

    # 1) Start gate & verify Zone 3 directive does NOT mutate Zone 1 Prefix KV Cache
    started = await start_mastery_gate(db_session, test_workspace.id, chat_id, note_id=note_id, card_id=card_id)
    await db_session.commit()
    assert started["state"]["active"] is True
    assert started["state"]["questions_per_gate"] == 3

    srow = await db_session.get(StudySession, chat_id)
    assert srow is not None
    msg_user = StudyMessage(session_id=chat_id, request_id="req-u1", role="user", action="explain", content="我先讲 HNSW 过滤召回机制", status="completed")
    db_session.add(msg_user)
    await db_session.flush()

    turn_idle = {"action": "explain", "question": "q", "history": [msg_user], "row": SimpleNamespace(id=chat_id, context={})}
    turn_gate = {"action": "explain", "question": "q", "history": [msg_user], "row": srow}
    compose_context_request(turn_idle, {}, language="zh-CN")
    compose_context_request(turn_gate, {}, language="zh-CN")
    assert turn_idle["instruction"] == turn_gate["instruction"]
    assert "study_mastery_gate" not in turn_idle["request_data"].get("turn_directives", {})
    assert turn_gate["request_data"]["turn_directives"]["study_mastery_gate"]["active"] is True

    # 2) Honest no-key degradation (ADR 0002)
    await record_mastery_turn(
        db_session, test_workspace.id, chat_id,
        round_no=1, question_text="讲原理", user_answer="BM25 + HNSW + RRF",
    )
    await db_session.commit()
    degraded = await evaluate_mastery_gate(
        db_session, test_workspace.id, chat_id, llm_config_override={}
    )
    await db_session.commit()
    assert degraded["generation_mode"] == "degraded_no_llm"
    assert degraded["llm_calls"] == 0
    assert degraded["tokens_used"] == 0
    assert degraded["final_score"] is None
    assert degraded["verdict"] == "manual_self_check_required"
    card_after_degraded = await db_session.get(StudyCard, card_id)
    assert card_after_degraded is not None and card_after_degraded.stage == 0 and card_after_degraded.lapses == 0

    # 3) Counterfactual Real Structured LLM Transport:
    #    Inspect actual outbound HTTP request payload to verify sensitivity to candidate answers!
    seen_payloads: list[dict] = []

    def counterfactual_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_content = body["messages"][-1]["content"]
        payload = json.loads(user_content)
        seen_payloads.append(payload)
        transcript_text = json.dumps(payload["candidate_transcript"], ensure_ascii=False)
        has_cost = ("max_scan_tuples" in transcript_text) or ("内存" in transcript_text and "P95" in transcript_text)
        if has_cost:
            parsed = {
                "raw_score": 88,
                "dimensions": [
                    {"key": "mechanism", "covered": True, "verbatim_quote": "后过滤召回塌陷，开启 relaxed_order 续扫", "gap": ""},
                    {"key": "tradeoffs_or_cost", "covered": True, "verbatim_quote": "内存开销与 max_scan_tuples 尾延迟护栏", "gap": ""},
                    {"key": "verified_metrics_or_bounds", "covered": True, "verbatim_quote": "32 条离线评测 Recall@10 与 P95 延迟", "gap": ""},
                ],
                "weak_tags": [],
                "summary": "机制、代价权衡与实测口径均闭环达标。",
            }
        else:
            parsed = {
                "raw_score": 82,
                "dimensions": [
                    {"key": "mechanism", "covered": True, "verbatim_quote": "BM25 与 HNSW 通过 RRF 融合", "gap": ""},
                    {"key": "tradeoffs_or_cost", "covered": False, "verbatim_quote": "", "gap": "未说明内存翻倍与尾延迟护栏"},
                    {"key": "verified_metrics_or_bounds", "covered": True, "verbatim_quote": "Recall@10 提升", "gap": ""},
                ],
                "weak_tags": ["缺内存与尾延迟代价"],
                "summary": "机制准确，但漏讲了方案权衡与成本代价。",
            }
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-mastery-fixture",
                "model": "gpt-4o-mini",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(parsed, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 310, "completion_tokens": 140, "total_tokens": 450},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(counterfactual_handler))

    # Group A: Strong mechanism, missing cost/tradeoffs -> MUST be hard-capped <= 60 & 'again'
    await start_mastery_gate(db_session, test_workspace.id, chat_id, note_id=note_id, card_id=card_id)
    await record_mastery_turn(
        db_session, test_workspace.id, chat_id,
        round_no=1, question_text="讲机制", user_answer="BM25 与 HNSW 通过 RRF 融合，Recall@10 提升明显。",
    )
    await db_session.commit()
    res_a = await evaluate_mastery_gate(
        db_session, test_workspace.id, chat_id, llm_config_override=SYNTHETIC_LLM_CFG
    )
    await db_session.commit()
    assert res_a["ok"] is True, f"res_a failed: {res_a}"
    assert res_a["generation_mode"] == "llm"
    assert res_a["llm_calls"] > 0 and res_a["tokens_used"] == 450
    assert res_a["raw_score"] == 82
    assert res_a["final_score"] == 60
    assert res_a["capped"] is True
    assert res_a["verdict"] == "again"
    assert "缺内存与尾延迟代价" in res_a["weak_tags"]

    card_a = await db_session.get(StudyCard, card_id)
    assert card_a is not None and card_a.stage == 0 and card_a.lapses == 1
    assert "缺内存与尾延迟代价" in (card_a.weak_tags or [])

    # Group B: Complete mechanism + tradeoffs/cost + metrics -> >= 80 & 'good', advances stage & MASTERED
    await start_mastery_gate(db_session, test_workspace.id, chat_id, note_id=note_id, card_id=card_id)
    await record_mastery_turn(
        db_session, test_workspace.id, chat_id,
        round_no=1,
        question_text="完整闭环口述",
        user_answer="后过滤召回塌陷开启 relaxed_order 续扫，权衡内存与 max_scan_tuples 尾延迟护栏，在 32 条评测集核验了 Recall@10 与 P95 延迟。",
    )
    await db_session.commit()
    res_b = await evaluate_mastery_gate(
        db_session, test_workspace.id, chat_id, llm_config_override=SYNTHETIC_LLM_CFG
    )
    await db_session.commit()
    assert res_b["generation_mode"] == "llm"
    assert res_b["llm_calls"] > 0 and res_b["tokens_used"] == 450
    assert res_b["final_score"] == 88
    assert res_b["capped"] is False
    assert res_b["verdict"] == "good"
    assert res_b["note_mastery_status"] == "MASTERED"
    card_b = await db_session.get(StudyCard, card_id)
    assert card_b is not None and card_b.stage == 1 and card_b.streak == 1 and card_b.weak_tags == []

    # 4) Anti-peek DB lock: even with a perfect Group B answer, revealing card mid-gate forces cap 60 & 'again'
    await start_mastery_gate(db_session, test_workspace.id, chat_id, note_id=note_id, card_id=card_id)
    await record_mastery_turn(
        db_session, test_workspace.id, chat_id,
        round_no=1,
        question_text="完整闭环口述",
        user_answer="后过滤召回塌陷开启 relaxed_order 续扫，权衡内存与 max_scan_tuples 尾延迟护栏，P95 达标。",
    )
    await db_session.commit()
    # Direct `/cards/{id}/reveal` call (DB-level REVEAL event)
    await notes_api.reveal(card_id, test_workspace, db_session)
    res_peek = await evaluate_mastery_gate(
        db_session, test_workspace.id, chat_id, llm_config_override=SYNTHETIC_LLM_CFG
    )
    await db_session.commit()
    assert res_peek["peeked"] is True
    assert res_peek["raw_score"] == 88
    assert res_peek["final_score"] == 60
    assert res_peek["verdict"] == "again"
    assert "peeked_during_gate" in res_peek["capped_reasons"]
    assert res_peek["note_mastery_status"] == "IN_PROGRESS"

    # 5) Workflow dispatcher (`run_workflow("study_mastery", ...)`) + abort leaves SRS untouched
    wf_ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        session_id=chat_id,
        tool_call_id="tc-mastery-s2",
        is_owner=True,
        pack_id="ai-engineering",
        session_write_mode="auto",
        settings_values={"session.write_mode": "auto"},
    )
    wf_start = await run_workflow_tool(
        db_session,
        wf_ctx,
        RunWorkflowArgs(workflow="study_mastery", action="start", params={"note_id": note_id, "card_id": card_id}),
    )
    assert wf_start["ok"] is True and wf_start["workflow"] == "study_mastery"
    wf_peek = await mark_mastery_peeked(db_session, test_workspace.id, chat_id, card_id=card_id)
    assert wf_peek["peeked"] is True
    wf_abort = await abort_mastery_gate(db_session, test_workspace.id, chat_id, reason="cancel_test")
    await db_session.commit()
    assert wf_abort["status"] == "aborted"
    assert len(seen_payloads) == 3
