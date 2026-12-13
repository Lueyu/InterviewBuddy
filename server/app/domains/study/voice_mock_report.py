"""Real-LLM post-interview diagnostic battle report generator with RAG & Project grounding."""
from __future__ import annotations

import json
import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.structured_output import run_structured_completion
from app.ai.rag.knowledge_v2 import retrieve_knowledge_v2
from app.domains.bank.taxonomy import ensure_workspace_skills
from app.domains.study.voice_mock_grounding import VoiceGroundingBundle, load_voice_grounding_bundle
from app.models import Exam, KnowledgeDocument, StudySession, Workspace
from app.platform.errors import classify_llm_error
from app.platform.security.outbound import OutboundPolicyError

_log = logging.getLogger(__name__)

_REPORT_SYSTEM_ZH = (
    "你是资深 AI 工程与技术面试主考官兼成长教练。请严格基于候选人本场语音模拟面试的真实问答记录、"
    "项目档案、目标岗位 JD、以及其个人知识库（RAG）检索到的资料，输出结构化 JSON 诊断战报。\n"
    "核心纪律：\n"
    "1. 绝不编造候选人未说过的数据、经历或指标；所有 evidence_quote 必须忠实摘自候选人口述内容。\n"
    "2. 面向非资深/转行学习者也要说人话：既指出真实面试官会扣分的硬伤，也给出可照着练的具体改口方法。\n"
    "3. overall_score (0-100) 必须与实际回答深度严格一致：空洞/答非所问给 20-45，基本概念对但缺量化/边界给 50-72，扎实有取舍给 73-86，生产级深度与清晰归因给 87-96。\n"
    "4. skill_assessments 必须优先映射到提供的 workspace_skills 中的 skill_key；仅评估本场实际涉及的技能域。\n"
    "5. improved_answer_90s 只能基于候选人提供的真实项目信息与知识库资料组织 90 秒口述示范；若缺少具体指标，用【待补充你的实测指标】标注，严禁替候选人编造虚假 QPS/延迟。\n"
    "6. coaching_plan 给出 3-4 条由浅入深的下一步教练任务，每条附可直接发给专属 Agent 的 suggested_chat_prompt。\n"
    "7. memory_signals 提炼 2-5 条值得长期写入 Agent 记忆的能力短板、项目隐患或已验证亮点，供后续持续针对性辅导。\n"
    "8. 只输出符合 JSON Schema 的纯 JSON 对象。"
)

_REPORT_SYSTEM_EN = (
    "You are a Staff Engineering interviewer and personal interview coach. Produce a strict JSON battle report "
    "grounded ONLY in the candidate's real voice interview turns, workspace projects, target JD, workspace skills, "
    "and retrieved RAG knowledge base snippets.\n"
    "Rules:\n"
    "1. Never fabricate candidate metrics or ownership. Quotes must come from the candidate's actual answers.\n"
    "2. Calibrate overall_score (0-100) strictly to real answer depth.\n"
    "3. Map skill_assessments to provided workspace_skills skill_key values actually evidenced in this interview.\n"
    "4. Ground improved_answer_90s in real project/RAG facts only; mark missing metrics explicitly as [insert real metric].\n"
    "5. Return pure JSON matching the schema."
)


class DimensionScoreItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=48)
    label: str = Field(min_length=1, max_length=48)
    score: int = Field(ge=0, le=100)
    evidence_quote: str = Field(default="", max_length=180)
    analysis: str = Field(min_length=4, max_length=260)


class SkillAssessmentItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill_key: str = Field(min_length=1, max_length=64)
    skill_name: str = Field(min_length=1, max_length=80)
    observed_level: float = Field(ge=0.5, le=5.0)
    verdict: Literal["STRONG", "PARTIAL", "WEAK"]
    strengths: list[str] = Field(default_factory=list, max_length=3)
    gaps: list[str] = Field(default_factory=list, max_length=4)
    evidence_quote: str = Field(default="", max_length=180)


class QuestionReviewItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn_index: int = Field(ge=1)
    question: str = Field(min_length=1, max_length=320)
    user_answer_summary: str = Field(default="", max_length=320)
    score_10: int = Field(ge=0, le=10)
    verdict: Literal["PASS", "PARTIAL", "WEAK"]
    what_worked: list[str] = Field(default_factory=list, max_length=3)
    missing_points: list[str] = Field(default_factory=list, max_length=4)
    interviewer_insight: str = Field(default="", max_length=260)
    improved_answer_90s: str = Field(default="", max_length=900)
    evidence_anchors: list[str] = Field(default_factory=list, max_length=4)


class JdAlignmentEval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    score_pct: int | None = Field(default=None, ge=0, le=100)
    summary: str = Field(default="", max_length=280)
    matched_points: list[str] = Field(default_factory=list, max_length=4)
    gap_points: list[str] = Field(default_factory=list, max_length=4)


class DeliveryFeedbackItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issue: str = Field(min_length=2, max_length=120)
    quote: str = Field(default="", max_length=160)
    fix: str = Field(min_length=2, max_length=220)


class CoachingPlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    priority: int = Field(ge=1, le=5)
    title: str = Field(min_length=2, max_length=100)
    skill_key: str = Field(default="", max_length=64)
    why: str = Field(min_length=2, max_length=220)
    action_type: Literal["chat_drill", "read_material", "project_deep_dive", "voice_retest"]
    suggested_chat_prompt: str = Field(min_length=4, max_length=280)
    linked_doc_titles: list[str] = Field(default_factory=list, max_length=3)


class MemorySignalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mtype: Literal["KnowledgeGapSignal", "LearningObservation", "ProjectIssue"]
    skill_key: str = Field(default="", max_length=64)
    project_name: str = Field(default="", max_length=80)
    content: str = Field(min_length=6, max_length=240)
    importance: float = Field(default=0.88, ge=0.4, le=1.0)


class VoiceReportEval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    overall_score: int = Field(ge=0, le=100)
    readiness_level: Literal["ready", "almost_ready", "needs_work", "foundational"]
    executive_summary: str = Field(min_length=10, max_length=420)
    dimension_scores: list[DimensionScoreItem] = Field(min_length=3, max_length=6)
    skill_assessments: list[SkillAssessmentItem] = Field(default_factory=list, max_length=8)
    question_reviews: list[QuestionReviewItem] = Field(default_factory=list, max_length=12)
    jd_alignment: JdAlignmentEval
    delivery_feedback: list[DeliveryFeedbackItem] = Field(default_factory=list, max_length=4)
    coaching_plan: list[CoachingPlanItem] = Field(default_factory=list, max_length=5)
    memory_signals: list[MemorySignalItem] = Field(default_factory=list, max_length=6)


async def _retrieve_rag_matches(
    session: AsyncSession,
    workspace_id: int,
    turns: list[dict[str, Any]],
    grounding: VoiceGroundingBundle,
) -> list[dict[str, Any]]:
    """Retrieve read-only RAG Knowledge Base snippets matching this interview's topics & gaps."""
    query_bits: list[str] = []
    for t in turns[:6]:
        q_txt = str(t.get("question") or t.get("title") or "").strip()
        a_txt = str(t.get("transcript") or "").strip()
        if q_txt:
            query_bits.append(q_txt[:80])
        if a_txt:
            query_bits.append(a_txt[:100])
    query_bits.extend(grounding.weak_skill_names[:3])
    query_bits.extend(grounding.jd_requirements[:2])
    query = " ".join(query_bits)[:420].strip()
    if not query:
        return []
    try:
        rag_res = await retrieve_knowledge_v2(
            session,
            workspace_id=workspace_id,
            query=query,
            include_public=False,
            top_k_docs=4,
            allow_llm_rewrite=False,
        )
    except Exception as exc:
        _log.debug("voice_mock RAG retrieval skipped (%s)", type(exc).__name__)
        return []

    raw_results = rag_res.get("results") if isinstance(rag_res, dict) else []
    if not raw_results:
        return []

    def _extract_doc_id(item: dict[str, Any]) -> int | None:
        for key in ("document_id", "doc_id", "source_id"):
            val = item.get(key)
            if str(val or "").isdigit():
                return int(val)
        return None

    doc_ids = [did for r in raw_results if (did := _extract_doc_id(r)) is not None]
    doc_titles: dict[int, str] = {}
    if doc_ids:
        rows = (
            await session.execute(
                select(KnowledgeDocument.id, KnowledgeDocument.title).where(
                    KnowledgeDocument.workspace_id == workspace_id,
                    KnowledgeDocument.id.in_(doc_ids),
                )
            )
        ).all()
        doc_titles = {int(r[0]): str(r[1] or "") for r in rows}

    matches: list[dict[str, Any]] = []
    seen_docs: set[int] = set()
    for item in raw_results:
        did = _extract_doc_id(item)
        if did is None or did in seen_docs:
            continue
        seen_docs.add(did)
        title = doc_titles.get(did) or str(item.get("title") or f"资料 #{did}")
        snippet = str(item.get("excerpt") or item.get("text") or item.get("snippet") or "").strip()[:240]
        matches.append(
            {
                "doc_id": did,
                "title": title[:100],
                "snippet": snippet,
                "section_path": str(item.get("section_path") or "")[:80],
                "source_kind": str(item.get("source_kind") or "knowledge_doc"),
            }
        )
        if len(matches) >= 4:
            break
    return matches


def _collect_answered_turns(
    vm: dict[str, Any],
    cal_results: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Combine turn_logs and confirmed calibration answers into an ordered Q&A list."""
    turns: list[dict[str, Any]] = []
    for idx, row in enumerate(vm.get("turn_logs") or [], start=1):
        ans = str(row.get("transcript") or "").strip()
        if not ans:
            continue
        turns.append(
            {
                "turn_index": idx,
                "block_id": str(row.get("block_id") or "general"),
                "title": str(row.get("title") or "")[:160],
                "question": str(row.get("question") or row.get("title") or "")[:320],
                "transcript": ans[:1800],
                "interviewer_followup": str(row.get("interviewer_text") or "")[:240],
                "assisted": False,
            }
        )
    # Merge any confirmed calibration transcripts that weren't in turn_logs (e.g. edited or direct confirm)
    existing_titles = {t["title"] for t in turns if t["title"]}
    for cal in cal_results:
        ans = str(cal.get("transcript") or "").strip()
        title = str(cal.get("title") or f"题 {cal.get('order_no')}")[:160]
        if not ans:
            continue
        if title in existing_titles:
            for t in turns:
                if t["title"] == title:
                    t["assisted"] = bool(cal.get("assisted"))
                    if ans != t["transcript"]:
                        t["confirmed_transcript"] = ans[:1800]
            continue
        turns.append(
            {
                "turn_index": len(turns) + 1,
                "block_id": "jd_calibration",
                "title": title,
                "question": title,
                "transcript": ans[:1800],
                "interviewer_followup": "",
                "assisted": bool(cal.get("assisted")),
            }
        )
    return turns


def _build_degraded_report(
    *,
    exam_row: Exam,
    sess_row: StudySession,
    vm: dict[str, Any],
    cal_results: list[dict[str, Any]],
    degraded_reason: str,
    rag_matches: list[dict[str, Any]] | None = None,
    grounding: VoiceGroundingBundle | None = None,
) -> dict[str, Any]:
    blocks: dict[str, int] = {}
    for turn in vm.get("turn_logs") or []:
        key = str(turn.get("block_id") or "general")
        blocks[key] = blocks.get(key, 0) + 1
    practice_results = [
        {**item, "score": None, "max_points": None, "independent": False, "assessment_mode": "PRACTICE"}
        for item in cal_results
    ]
    return {
        "exam_id": exam_row.id,
        "session_id": sess_row.id,
        "assessment_mode": "PRACTICE",
        "generation_mode": "degraded_no_llm",
        "degraded": True,
        "degraded_reason": degraded_reason,
        "model_id": None,
        "tokens_used": 0,
        "score": None,
        "overall_score": None,
        "readiness_level": None,
        "executive_summary": "",
        "independent_coverage": 0,
        "valid_answer_count": int(vm.get("valid_qa_count") or len(vm.get("turn_logs") or [])),
        "dimension_scores": [],
        "skill_assessments": [],
        "question_reviews": [],
        "jd_match": {"score_pct": None, "summary": "本场为语音练习，未做独立测评或岗位匹配评估。"},
        "block_breakdown": [{"block_id": k, "title": k, "turns": v} for k, v in blocks.items()],
        "calibration_results": practice_results,
        "habit_hits": list(vm.get("habit_hits") or []),
        "delivery_feedback": [],
        "scripts_90s": [],
        "rag_references": list(rag_matches or []),
        "project_alignment": [
            {"id": p["id"], "name": p["name"], "weak_point": p.get("weak_point", "")}
            for p in (grounding.projects if grounding else [])
        ],
        "coaching_plan": [],
        "memory_signals": [],
        "agent_sync": None,
        "retest_batch_proposal": None,
        "cost_summary": {
            "total_cost_cny": None,
            "llm_cost_cny": None,
            "asr_cost_cny": None,
            "tts_cost_cny": None,
            "asr_seconds": vm.get("asr_seconds"),
            "tts_chars": vm.get("tts_chars"),
            "status": "TOKEN_ONLY",
            "reason": "当前采用纯 Token 统计，无计费扣费。",
        },
    }


async def generate_voice_mock_battle_report(
    session: AsyncSession,
    ws: Workspace,
    sess_row: StudySession,
    exam_row: Exam,
    *,
    cal_results: list[dict[str, Any]],
    llm_config: dict[str, Any] | None,
    adapter: AgentAdapter | None = None,
    language: str = "zh-CN",
) -> tuple[dict[str, Any], VoiceGroundingBundle, list[dict[str, Any]]]:
    """Generate a real-LLM grounded battle report, or explicitly degrade with zero fake scores."""
    vm = (sess_row.context or {}).get("voice_mock") or {}
    grounding = await load_voice_grounding_bundle(session, ws)
    answered_turns = _collect_answered_turns(vm, cal_results)
    rag_matches = await _retrieve_rag_matches(session, ws.id, answered_turns, grounding)

    if not answered_turns:
        return (
            _build_degraded_report(
                exam_row=exam_row,
                sess_row=sess_row,
                vm=vm,
                cal_results=cal_results,
                degraded_reason="no_answered_turns",
                rag_matches=rag_matches,
                grounding=grounding,
            ),
            grounding,
            rag_matches,
        )

    if not llm_config or llm_config.get("source") in ("unavailable", "denied", "unconfirmed") or not str(llm_config.get("api_key") or "").strip():
        reason = "denied" if (llm_config or {}).get("source") == "denied" else "missing_key"
        return (
            _build_degraded_report(
                exam_row=exam_row,
                sess_row=sess_row,
                vm=vm,
                cal_results=cal_results,
                degraded_reason=reason,
                rag_matches=rag_matches,
                grounding=grounding,
            ),
            grounding,
            rag_matches,
        )

    ws_skills = await ensure_workspace_skills(session, ws)
    skills_catalog = [
        {"skill_key": r.key, "skill_name": r.name, "target_level": float(r.target_level or 3.0)}
        for r in ws_skills
    ]
    payload = {
        "role": grounding.target_role or "AI 工程师",
        "level": grounding.target_level or "",
        "active_jd": {
            "title": grounding.jd_title,
            "company": grounding.jd_company,
            "requirements": grounding.jd_requirements,
        },
        "workspace_skills": skills_catalog[:16],
        "projects": grounding.projects[:3],
        "rag_knowledge_snippets": [
            {"doc_id": m["doc_id"], "title": m["title"], "snippet": m["snippet"]}
            for m in rag_matches
        ],
        "detected_habit_hits": list(vm.get("habit_hits") or [])[:6],
        "interview_turns": answered_turns[:12],
    }

    sys_prompt = _REPORT_SYSTEM_EN if language == "en" else _REPORT_SYSTEM_ZH
    llm_adapter = adapter or AgentAdapter()
    async def _diag_degraded(reason_code: str, detail_msg: str = "") -> None:
        try:
            from app.ai.telemetry.diagnostics import record_diagnostic
            from app.models.system_diagnostic import SystemDiagnostic

            await record_diagnostic(
                category="voice_mock",
                severity="warning",
                outcome=SystemDiagnostic.OUTCOME_FAILED,
                error_code=f"VOICE_REPORT_{reason_code.upper()}"[:64],
                workspace_id=ws.id,
                model=str(llm_config.get("model") or "")[:120] or None,
                summary={
                    "headline": f"语音战报降级（{reason_code}）",
                    "exam_id": exam_row.id,
                    "session_id": sess_row.id,
                    "reason": reason_code,
                    "detail": detail_msg[:180],
                },
            )
        except Exception:
            pass

    try:
        result = await run_structured_completion(
            llm_adapter,
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            VoiceReportEval,
            cfg={**llm_config, "thinking": "disabled"},
            billing_scope=BillingScope(ws.id, f"voice_mock:{exam_row.id}:report"),
            span_name="voice.battle_report",
            prompt_bundle="voice.battle_report.v1",
            timeout=45.0,
            max_tokens=3200,
            inject_schema_hint=True,
            repair_shots=1,
        )
    except BudgetPolicyError as exc:
        reason = "quota" if exc.status_code == 429 else "upstream"
        await _diag_degraded(reason, type(exc).__name__)
        return (_build_degraded_report(exam_row=exam_row, sess_row=sess_row, vm=vm, cal_results=cal_results, degraded_reason=reason, rag_matches=rag_matches, grounding=grounding), grounding, rag_matches)
    except OutboundPolicyError:
        await _diag_degraded("denied", "OutboundPolicyError")
        return (_build_degraded_report(exam_row=exam_row, sess_row=sess_row, vm=vm, cal_results=cal_results, degraded_reason="denied", rag_matches=rag_matches, grounding=grounding), grounding, rag_matches)
    except Exception as exc:
        _log.warning("Voice mock report LLM failed (%s)", type(exc).__name__)
        await _diag_degraded("upstream", type(exc).__name__)
        return (_build_degraded_report(exam_row=exam_row, sess_row=sess_row, vm=vm, cal_results=cal_results, degraded_reason="upstream", rag_matches=rag_matches, grounding=grounding), grounding, rag_matches)

    if not result.ok or result.parsed is None:
        error = getattr(result.last_result, "error", None) or {}
        code, _, _ = classify_llm_error(error, upstream_error=getattr(result.last_result, "upstream_error", None))
        if code == "LLM_AUTH_INVALID":
            reason = "denied"
        elif code == "LLM_INSUFFICIENT_BALANCE" or error.get("code") == "DAILY_BUDGET_EXHAUSTED":
            reason = "quota"
        else:
            reason = "invalid_output" if result.validation_errors else "upstream"
        await _diag_degraded(reason, str(code or ""))
        return (_build_degraded_report(exam_row=exam_row, sess_row=sess_row, vm=vm, cal_results=cal_results, degraded_reason=reason, rag_matches=rag_matches, grounding=grounding), grounding, rag_matches)

    ev: VoiceReportEval = result.parsed
    usage = result.usage or getattr(result.last_result, "usage", None) or {}
    tokens_used = int(usage.get("total_tokens") or 0)
    llm_cost = float(result.cost_cny or 0.0) if result.cost_cny else None

    blocks: dict[str, int] = {}
    for turn in vm.get("turn_logs") or []:
        key = str(turn.get("block_id") or "general")
        blocks[key] = blocks.get(key, 0) + 1

    scripts_90s = [
        {
            "turn_index": qr.turn_index,
            "question": qr.question,
            "script": qr.improved_answer_90s,
            "evidence_anchors": list(qr.evidence_anchors),
        }
        for qr in ev.question_reviews
        if qr.improved_answer_90s.strip()
    ]

    report: dict[str, Any] = {
        "exam_id": exam_row.id,
        "session_id": sess_row.id,
        "assessment_mode": "VOICE_MOCK",
        "generation_mode": "llm",
        "degraded": False,
        "degraded_reason": None,
        "model_id": str(llm_config.get("model") or ""),
        "tokens_used": tokens_used,
        "score": int(ev.overall_score),
        "overall_score": int(ev.overall_score),
        "readiness_level": ev.readiness_level,
        "executive_summary": ev.executive_summary,
        "independent_coverage": 0,
        "valid_answer_count": len(answered_turns),
        "dimension_scores": [d.model_dump(mode="json") for d in ev.dimension_scores],
        "skill_assessments": [s.model_dump(mode="json") for s in ev.skill_assessments],
        "question_reviews": [q.model_dump(mode="json") for q in ev.question_reviews],
        "jd_match": ev.jd_alignment.model_dump(mode="json"),
        "block_breakdown": [{"block_id": k, "title": k, "turns": v} for k, v in blocks.items()],
        "calibration_results": [
            {**item, "assessment_mode": "VOICE_MOCK", "independent": False}
            for item in cal_results
        ],
        "habit_hits": list(vm.get("habit_hits") or []),
        "delivery_feedback": [df.model_dump(mode="json") for df in ev.delivery_feedback],
        "scripts_90s": scripts_90s,
        "rag_references": rag_matches,
        "project_alignment": [
            {"id": p["id"], "name": p["name"], "weak_point": p.get("weak_point", "")}
            for p in grounding.projects
        ],
        "coaching_plan": [cp.model_dump(mode="json") for cp in ev.coaching_plan],
        "memory_signals": [ms.model_dump(mode="json") for ms in ev.memory_signals],
        "agent_sync": None,
        "retest_batch_proposal": None,
        "cost_summary": {
            "total_cost_cny": None, "llm_cost_cny": None, "asr_cost_cny": None, "tts_cost_cny": None,
            "asr_seconds": vm.get("asr_seconds"), "tts_chars": vm.get("tts_chars"),
            "status": "TOKEN_ONLY", "reason": f"纯 Token 统计（{tokens_used} tokens，无计费）。",
        },
    }
    try:
        from app.ai.rsi.online_judge import enqueue_rsi_eval_job
        await enqueue_rsi_eval_job(
            target_kind="voice_report", target_id=f"voice_exam:{exam_row.id}", workspace_id=ws.id,
            payload_snapshot={"exam_id": exam_row.id, "model": report["model_id"], "score": report["score"], "summary": report["executive_summary"][:600], "turns": len(answered_turns)},
            session=session,
        )
    except Exception:
        pass
    return report, grounding, rag_matches
