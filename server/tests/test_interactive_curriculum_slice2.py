"""Slice 2 tests: 5-stage Ebbinghaus SRS, curriculum progress API, Pack-declarative 3-question
mastery gate workflow, anti-peek DB lock, counterfactual structured LLM sensitivity, and
honest no-key degradation.
"""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import event, select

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
    # FSRS-4.5 clean on-time progression: stage 0 -> 1 (1d) -> 2 -> 3 -> 4 -> 4 with strictly increasing stability
    stage, interval, streak, lapses = 0, 0, 0, 0
    prev_days = 0
    for idx, exp_stage in enumerate((1, 2, 3, 4, 4), start=1):
        tr = compute_next_srs_state(
            stage=stage, interval_days=interval, streak=streak, lapses=lapses, rating="good", now=t0
        )
        assert tr.stage == exp_stage
        if idx == 1:
            assert tr.interval_days == 1
        else:
            assert tr.interval_days > prev_days
        assert tr.streak == idx
        assert tr.lapses == 0
        assert tr.next_review_at == t0 + timedelta(days=tr.interval_days)
        prev_days = tr.interval_days
        stage, interval, streak, lapses = tr.stage, tr.interval_days, tr.streak, tr.lapses

    # Hard holds current stage, zeroes streak, compresses interval strictly below current (floor 1d)
    tr_hard = compute_next_srs_state(
        stage=3, interval_days=7, streak=3, lapses=0, rating="hard", now=t0
    )
    assert tr_hard.stage == 3
    assert 1 <= tr_hard.interval_days < 7
    assert tr_hard.streak == 0
    assert tr_hard.lapses == 0
    assert tr_hard.next_review_at == t0 + timedelta(days=tr_hard.interval_days)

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

    # Second good review -> stage 2 with increased FSRS interval
    v2 = await notes_api.review_card(card_id, notes_api.ReviewIn(rating="good", request_id="r-2"), test_workspace, db_session)
    assert v2["stage"] == 2 and v2["interval_days"] >= 2 and v2["streak"] == 2
    assert v2["scheduler_version"] == "fsrs-4.5"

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


@pytest.mark.asyncio
async def test_slice2_release_audit_regressions(db_session, test_workspace, monkeypatch):
    """Regression suite locking all Slice 2 release-audit P0/P1/P2 fixes."""
    bootstrap_all_plugins()

    # 1) P1-4: Consulting pack Zone 3 directive carries exact record_turn schema & ZERO code_read_slices
    consulting_turn = {
        "row": SimpleNamespace(id=901, workspace_id=test_workspace.id, title="Case Gate", context={
            "study_mastery": {
                "active": True,
                "run_id": "mg-consult-1",
                "note_id": 88,
                "note_title": "MECE 增长诊断",
                "current_round": 1,
                "questions_per_gate": 3,
                "peeked": False,
                "required_dimensions": [
                    {"key": "mece_structure", "label_zh": "MECE 拆解", "label_en": "MECE"},
                    {"key": "quantitative_sizing", "label_zh": "量化测算", "label_en": "Sizing"},
                    {"key": "synthesis_recommendation", "label_zh": "结论建议", "label_en": "Recommendation"},
                ],
                "turns": [],
                "card_prompts": [],
            },
        }),
        "reply": SimpleNamespace(id=12, role="assistant", project_id=None, action="explain"),
        "history": [SimpleNamespace(id=11, role="user", content="请开始第 1 问", project_id=None)],
        "sources": [],
        "action": "explain",
        "effective_role": "coach",
        "coach": {},
        "question": "请开始第 1 问",
        "pack_id": "management-consulting",
        "workspace_id": test_workspace.id,
        "core_memories": [],
        "user_memories": [],
        "active_skill_ids": [],
        "web_search_enabled": False,
    }
    compose_context_request(consulting_turn, {}, "zh-CN")
    c_guidance = consulting_turn["request_data"]["turn_directives"]["study_mastery_gate"]["guidance"]
    assert "round_no" in c_guidance and "question_text" in c_guidance and "user_answer" in c_guidance
    assert "mece_structure" in c_guidance
    assert "code_read_slices" not in c_guidance

    # Setup 2 curriculum lessons + chat session
    imported = await import_curriculum_items(
        db_session,
        test_workspace,
        [
            CurriculumLessonIn(
                external_key="audit-lesson-a",
                title="审计测试第 1 讲",
                body_markdown="## 1. 架构权衡\n" + ("长正文" * 200),
                cards=[
                    CurriculumCardIn(
                        external_card_key="audit-card-a",
                        knowledge_point="DeepSeek JSON Schema",
                        question="DeepSeek 非 json_schema 通道如何保证结构化输出？",
                        answer="传 inject_schema_hint=True 且 system prompt 包含 JSON 约束并关闭 thinking。",
                    )
                ],
            ),
            CurriculumLessonIn(
                external_key="audit-lesson-b",
                title="审计测试第 2 讲",
                body_markdown="## 1. 状态隔离\n跨讲次隔离测试。",
                cards=[
                    CurriculumCardIn(
                        external_card_key="audit-card-b",
                        knowledge_point="跨讲次隔离",
                        question="跨讲次开考后中止是否会污染成绩单？",
                        answer="不会，last_verdict 按 note_id 隔离。",
                    )
                ],
            ),
        ],
    )
    await db_session.commit()
    note_a_id = imported["items"][0]["note_id"]
    note_b_id = imported["items"][1]["note_id"]
    card_a = await db_session.scalar(
        select(StudyCard).where(StudyCard.workspace_id == test_workspace.id, StudyCard.note_id == note_a_id)
    )
    assert card_a is not None
    chat = StudySession(workspace_id=test_workspace.id, title="Audit Gate Session", context={})
    db_session.add(chat)
    await db_session.commit()
    chat_id = chat.id

    # 2) P1-5: build_curriculum_progress must NOT join study_note_versions and must scan study_cards ONCE
    sql_log: list[str] = []

    def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        sql_log.append(statement.lower())

    sync_engine = getattr(db_session.bind, "sync_engine", db_session.bind)
    event.listen(sync_engine, "before_cursor_execute", _capture_sql)
    try:
        prog = await build_curriculum_progress(db_session, test_workspace.id)
    finally:
        event.remove(sync_engine, "before_cursor_execute", _capture_sql)
    assert prog["summary"]["total_lessons"] >= 2
    assert not any("study_note_versions" in s for s in sql_log), sql_log
    card_selects = [s for s in sql_log if "from study_cards" in s]
    assert len(card_selects) == 1, card_selects

    # 3) P0-2: DeepSeek (`supports_json_schema=False`) gets json_object + <required_json_schema> + "JSON" + thinking disabled
    deepseek_payloads: list[dict] = []

    def _ds_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        deepseek_payloads.append(body)
        return httpx.Response(
            200,
            json={
                "id": "cmpl-ds-1",
                "model": "deepseek-chat",
                "choices": [{
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({
                            "raw_score": 86,
                            "dimensions": [
                                {"key": "mechanism", "covered": True, "verbatim_quote": "inject_schema_hint", "gap": ""},
                                {"key": "tradeoffs_or_cost", "covered": True, "verbatim_quote": "关闭 thinking", "gap": ""},
                                {"key": "verified_metrics_or_bounds", "covered": True, "verbatim_quote": "实测 400 清零", "gap": ""},
                            ],
                            "weak_tags": [],
                            "summary": "DeepSeek 通道结构化终评通过。",
                        }, ensure_ascii=False),
                    },
                }],
                "usage": {"prompt_tokens": 200, "completion_tokens": 100, "total_tokens": 300},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(_ds_handler))
    ds_cfg = {
        "provider": "deepseek",
        "model": "deepseek-chat",
        "base_url": "https://deepseek-fixture.invalid/v1",
        "api_key": "sk-fixture-deepseek-20261218",
    }
    await start_mastery_gate(db_session, test_workspace.id, chat_id, note_id=note_a_id, card_id=card_a.id)
    await record_mastery_turn(
        db_session, test_workspace.id, chat_id,
        round_no=1, question_text="DeepSeek 怎么防 400？",
        user_answer="开启 inject_schema_hint=True、system prompt 写明 JSON 并关闭 thinking，实测 400 清零。",
    )
    await db_session.commit()
    res_ds = await evaluate_mastery_gate(db_session, test_workspace.id, chat_id, llm_config_override=ds_cfg)
    await db_session.commit()
    assert res_ds["ok"] is True and res_ds["final_score"] == 86 and res_ds["verdict"] == "good"
    assert len(deepseek_payloads) == 1
    assert deepseek_payloads[0].get("response_format") == {"type": "json_object"}
    joined_msgs = "\n".join(str(m.get("content") or "") for m in deepseek_payloads[0].get("messages", []))
    assert "JSON" in joined_msgs and "<required_json_schema>" in joined_msgs

    # 4) P1-3: Idempotent replay on completed gate makes ZERO extra LLM calls
    res_replay = await evaluate_mastery_gate(db_session, test_workspace.id, chat_id, llm_config_override=ds_cfg)
    assert res_replay["ok"] is True and res_replay.get("idempotent_replay") is True
    assert res_replay["final_score"] == 86
    assert len(deepseek_payloads) == 1

    # 5) P2-1 + P1-3: Cross-note start+abort clears previous note's last_verdict & aborted gate rejects evaluate
    started_b = await start_mastery_gate(db_session, test_workspace.id, chat_id, note_id=note_b_id)
    assert started_b["state"]["last_verdict"] is None
    await abort_mastery_gate(db_session, test_workspace.id, chat_id, reason="switch_abort")
    await db_session.commit()
    with pytest.raises(ValueError, match="已结束或已中止"):
        await evaluate_mastery_gate(db_session, test_workspace.id, chat_id, llm_config_override=ds_cfg)
    assert len(deepseek_payloads) == 1

    # 6) P1-2: Explicit TimeoutError handling (never swallowed, SRS untouched)
    async def _raise_timeout(*_a, **_kw):
        raise asyncio.TimeoutError()

    await start_mastery_gate(db_session, test_workspace.id, chat_id, note_id=note_b_id)
    await record_mastery_turn(
        db_session, test_workspace.id, chat_id,
        round_no=1, question_text="超时边界", user_answer="测试超时不静默吞错。",
    )
    await db_session.commit()
    from app.ai.llm.adapter import AgentAdapter
    monkeypatch.setattr(AgentAdapter, "complete_structured", _raise_timeout)
    res_to = await evaluate_mastery_gate(db_session, test_workspace.id, chat_id, llm_config_override=ds_cfg)
    assert res_to["ok"] is False and res_to["status"] == "evaluation_failed"
    assert "超时" in res_to["error"]
    await abort_mastery_gate(db_session, test_workspace.id, chat_id, reason="cleanup")
    await db_session.commit()

    # 7) P2-4: peek HTTP 404 on missing session vs 409 on inactive gate
    from app.domains.study.curriculum.mastery_rubric import MasteryPeekArgs
    with pytest.raises(HTTPException) as exc_404:
        await notes_api.peek_session_mastery_gate(99999999, body=MasteryPeekArgs(), ws=test_workspace, db=db_session)
    assert exc_404.value.status_code == 404
    with pytest.raises(HTTPException) as exc_409:
        await notes_api.peek_session_mastery_gate(chat_id, body=MasteryPeekArgs(), ws=test_workspace, db=db_session)
    assert exc_409.value.status_code == 409


def test_assembler_emits_curriculum_summon_hint_and_local_folder_directive():
    """Verify dynamic tail curriculum summon hint (session-preserving) and local_folder directive."""
    bootstrap_all_plugins()

    from app.ai.harness.context.assembler import ContextDomainHooks

    def _allow_source(_turn, request_data, _directives):
        request_data["device_status"] = {"online_wss": True, "source_transfer_allowed": True}

    hooks = ContextDomainHooks(apply_device_status_context_fn=_allow_source)

    base_row = SimpleNamespace(id=77, workspace_id=1, context={"pack_id": "ai-engineering"})
    turn_with_curr = {
        "row": base_row,
        "session_id": 77,
        "pack_id": "ai-engineering",
        "action": "explain",
        "question": "帮我打开精讲总作战计划并结合本机源码分析",
        "history": [],
        "sources": [],
        "coach": {
            "context_attachments": [
                {"kind": "local_folder", "ref_id": r"D:\agent-interview", "label": "agent-interview"},
            ]
        },
        "curriculum_summary": {
            "total_lessons": 33,
            "mastered_lessons": 2,
            "due_cards": 18,
            "next_lesson_id": 99,
            "next_lesson_title": "00 · 总作战计划",
            "next_lesson_order_no": 0,
        },
        "study_context": None,
        "online_wss": True,
    }
    trace_curr: dict = {}
    compose_context_request(turn_with_curr, trace_curr, language="zh-CN", hooks=hooks)
    req_data = turn_with_curr["request_data"]
    directives = req_data.get("turn_directives") or {}
    assert req_data["curriculum_available"]["total_lessons"] == 33
    assert req_data["curriculum_available"]["due_cards"] == 18
    assert "/chat/77?study_note=" in directives["curriculum_summon_hint"]
    assert "query_resources" in directives["curriculum_summon_hint"]
    assert "attached_local_folders" in directives
    assert "agent-interview" in directives["attached_local_folders"]

    # Zero-lesson workspace omits curriculum_available & curriculum_summon_hint completely
    turn_empty = {
        "row": base_row,
        "session_id": 77,
        "pack_id": "ai-engineering",
        "action": "explain",
        "question": "聊聊项目",
        "history": [],
        "sources": [],
        "coach": {},
        "curriculum_summary": None,
        "study_context": None,
    }
    compose_context_request(turn_empty, {}, language="zh-CN", hooks=hooks)
    assert "curriculum_available" not in turn_empty["request_data"]
    assert "curriculum_summon_hint" not in (turn_empty["request_data"].get("turn_directives") or {})

    # Consulting pack suppresses local_folder source directive even if passed
    mc_row = SimpleNamespace(id=78, workspace_id=2, context={"pack_id": "management-consulting"})
    turn_mc = {
        "row": mc_row,
        "session_id": 78,
        "pack_id": "management-consulting",
        "action": "explain",
        "question": "分析商业案例",
        "history": [],
        "sources": [],
        "coach": {"context_attachments": [{"kind": "local_folder", "ref_id": r"D:\secret", "label": "secret"}]},
    }
    compose_context_request(turn_mc, {}, language="zh-CN", hooks=hooks)
    assert "attached_local_folders" not in (turn_mc["request_data"].get("turn_directives") or {})
