"""Workspace-isolated frozen exam snapshot loader for study chat review context."""
from __future__ import annotations

import html
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Exam, ExamQuestion, Skill
from app.domains.study.context_snapshot import excerpt

_TAG_RE = re.compile(r"<[^>]+>")
_UNANSWERED_TEXT = "（本题未作答）"
_ANSWER_PREVIEW_CHARS = 120


def _strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = _TAG_RE.sub(" ", str(raw))
    return re.sub(r"\s+", " ", html.unescape(cleaned)).strip()


def _submitted_payload(eq: ExamQuestion) -> dict[str, Any] | None:
    ans = eq.answer
    frozen_sub = (eq.frozen_snapshot or {}).get("submitted_answer")
    if isinstance(frozen_sub, dict):
        return {
            "choice_index": frozen_sub.get("choice_index") if frozen_sub.get("choice_index") is not None else (ans.choice_index if ans else None),
            "text_answer": frozen_sub.get("text_answer") if frozen_sub.get("text_answer") is not None else (ans.text_answer if ans else None),
            "structured_answer": frozen_sub.get("structured_answer") if frozen_sub.get("structured_answer") is not None else (ans.structured_answer if ans else None),
            "transcript": frozen_sub.get("transcript") if frozen_sub.get("transcript") is not None else (ans.transcript if ans else None),
        }
    if ans is None:
        return None
    return {
        "choice_index": ans.choice_index,
        "text_answer": ans.text_answer,
        "structured_answer": ans.structured_answer,
        "transcript": ans.transcript,
    }


def _format_user_answer(eq: ExamQuestion) -> str:
    payload = _submitted_payload(eq)
    snap = eq.frozen_snapshot or eq.creation_snapshot or {}
    options = snap.get("options") if isinstance(snap.get("options"), list) else (
        eq.question.options if eq.question and isinstance(eq.question.options, list) else []
    )
    if payload is None:
        return _UNANSWERED_TEXT

    parts: list[str] = []
    structured = payload.get("structured_answer") if isinstance(payload.get("structured_answer"), dict) else {}
    choice_index = payload.get("choice_index")
    if choice_index is None and isinstance(structured.get("choice_index"), int) and not isinstance(structured.get("choice_index"), bool):
        choice_index = structured["choice_index"]

    if isinstance(structured.get("choice_indices"), list) and structured["choice_indices"]:
        labels = []
        for idx in structured["choice_indices"]:
            if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(options):
                labels.append(f"{chr(65 + idx)}. {options[idx]}")
            else:
                labels.append(f"选项索引 {idx}")
        parts.append("所选多选项：" + "；".join(labels))
    elif isinstance(choice_index, int) and not isinstance(choice_index, bool):
        if 0 <= choice_index < len(options):
            parts.append(f"所选项：{chr(65 + choice_index)}. {options[choice_index]}")
        else:
            parts.append(f"选项索引 {choice_index}")

    raw_blanks = structured.get("blanks")
    if isinstance(raw_blanks, list) and any(str(v or "").strip() for v in raw_blanks):
        blanks_str = " | ".join(
            f"空{i + 1}: {str(v or '').strip() or '(空)'}" for i, v in enumerate(raw_blanks)
        )
        parts.append("填空作答：" + blanks_str)

    reason_text = structured.get("reason").strip() if isinstance(structured.get("reason"), str) else ""
    if reason_text:
        parts.append("排错理由：" + reason_text)

    text_val = payload.get("text_answer").strip() if isinstance(payload.get("text_answer"), str) else ""
    transcript_val = payload.get("transcript").strip() if isinstance(payload.get("transcript"), str) else ""
    sec_lines = [
        f"【{sec.get('title') or f'第 {idx + 1} 部分'}】\n{str(sec.get('body') or sec.get('content') or '').strip()}"
        for idx, sec in enumerate(structured.get("sections") or [])
        if isinstance(sec, dict) and str(sec.get("body") or sec.get("content") or "").strip()
    ] if isinstance(structured.get("sections"), list) else []
    if text_val:
        if not reason_text or text_val != reason_text:
            parts.append(text_val)
    elif sec_lines:
        parts.append("\n\n".join(sec_lines))
    elif transcript_val:
        parts.append("语音转写原答：" + transcript_val)

    return "\n".join(parts).strip() or _UNANSWERED_TEXT


def _summarize_user_answer(eq: ExamQuestion) -> tuple[bool, str]:
    formatted = _format_user_answer(eq)
    if not formatted or formatted == _UNANSWERED_TEXT:
        return False, ""
    compact = re.sub(r"\s+", " ", formatted).strip()
    if len(compact) <= _ANSWER_PREVIEW_CHARS:
        return True, compact
    return True, compact[:_ANSWER_PREVIEW_CHARS].rstrip() + "…"


def _format_reference_answer(eq: ExamQuestion) -> str:
    snap = eq.frozen_snapshot or eq.creation_snapshot or {}
    rubric = snap.get("rubric") if isinstance(snap.get("rubric"), dict) else (
        eq.question.rubric if eq.question and isinstance(eq.question.rubric, dict) else {}
    )
    options = snap.get("options") if isinstance(snap.get("options"), list) else (
        eq.question.options if eq.question and isinstance(eq.question.options, list) else []
    )
    parts: list[str] = []
    if isinstance(rubric.get("answer_index"), int):
        idx = rubric["answer_index"]
        if 0 <= idx < len(options):
            parts.append(f"正确选项：{chr(65 + idx)}. {options[idx]}")
    if isinstance(rubric.get("answer_indices"), list) and rubric["answer_indices"]:
        labels = [
            f"{chr(65 + i)}. {options[i]}" if isinstance(i, int) and 0 <= i < len(options) else str(i)
            for i in rubric["answer_indices"]
        ]
        parts.append("正确多选项：" + "；".join(labels))
    if isinstance(rubric.get("blanks"), list) and rubric["blanks"]:
        b_lines = []
        for idx, slot in enumerate(rubric["blanks"]):
            if isinstance(slot, dict):
                kws = slot.get("accepted_keywords") or []
                b_lines.append(f"空{idx + 1}({slot.get('label', '')}): {' / '.join(map(str, kws))}")
        if b_lines:
            parts.append("参考填空：" + "；".join(b_lines))
    ref_html = snap.get("answer_html") or (eq.question.answer_html if eq.question else None)
    if ref_html:
        parts.append(_strip_html(ref_html))
    return "\n".join(p for p in parts if p).strip()


def _extract_question_meta(eq: ExamQuestion, skill_names: dict[int, str]) -> dict[str, Any]:
    snap = eq.frozen_snapshot or eq.creation_snapshot or {}
    q = eq.question
    title = snap.get("title") or (q.title if q else f"Question #{eq.order_no}")
    qtype = snap.get("answer_format") or snap.get("qtype") or (q.qtype if q else "open")
    skill_id = snap.get("skill_id") or (q.skill_id if q else None)
    skill_name = skill_names.get(skill_id, "") if skill_id else ""
    ans = eq.answer
    fb = ans.feedback if (ans and isinstance(ans.feedback, dict)) else {}
    missed = []
    for item in (fb.get("missed_points") or []):
        if isinstance(item, str) and item.strip():
            missed.append(item.strip())
        elif isinstance(item, dict) and item.get("title"):
            missed.append(str(item["title"]).strip())
    return {
        "order_no": eq.order_no,
        "exam_question_id": eq.id,
        "question_id": eq.question_id,
        "format": qtype,
        "skill": skill_name,
        "title": str(title)[:240],
        "code_language": snap.get("code_language"),
        "starter_code": snap.get("starter_code"),
        "code_snippet": snap.get("code_snippet") or (q.rubric.get("code_snippet") if q and isinstance(q.rubric, dict) else None),
        "verdict": (ans.verdict if ans and ans.verdict else ("UNANSWERED" if ans is None else "UNKNOWN")),
        "points": ans.points if ans else None,
        "max_points": ans.max_points if ans else 5.0,
        "judge_version": ans.judge_version if ans else None,
        "missed_points": missed[:6],
        "advice": str(fb.get("advice") or "")[:240],
        "judge_reasoning": str(fb.get("judge_reasoning") or "")[:300],
    }


async def load_exam_with_questions(
    session: AsyncSession,
    workspace_id: int,
    exam_id: int,
) -> tuple[Exam | None, dict[int, str]]:
    exam = await session.scalar(
        select(Exam)
        .options(
            selectinload(Exam.questions).selectinload(ExamQuestion.answer),
            selectinload(Exam.questions).selectinload(ExamQuestion.question),
        )
        .where(Exam.id == exam_id, Exam.workspace_id == workspace_id)
    )
    if exam is None:
        return None, {}
    skill_ids: set[int] = set()
    for eq in exam.questions:
        snap = eq.frozen_snapshot or eq.creation_snapshot or {}
        sid = snap.get("skill_id") or (eq.question.skill_id if eq.question else None)
        if isinstance(sid, int):
            skill_ids.add(sid)
    skill_names: dict[int, str] = {}
    if skill_ids:
        rows = (await session.execute(select(Skill.id, Skill.name).where(Skill.id.in_(skill_ids)))).all()
        skill_names = {int(r[0]): str(r[1]) for r in rows}
    return exam, skill_names


def build_exam_overview_dict(exam: Exam, skill_names: dict[int, str]) -> dict[str, Any]:
    sorted_eqs = sorted(exam.questions, key=lambda x: x.order_no)
    questions = [(_extract_question_meta(eq, skill_names), *_summarize_user_answer(eq)) for eq in sorted_eqs]
    weak_skills = []
    if isinstance(exam.summary, dict):
        overall = exam.summary.get("overall") if isinstance(exam.summary.get("overall"), dict) else {}
        weak_skills = list(overall.get("weak") or [])
    return {
        "exam_id": exam.id,
        "title": exam.title,
        "kind": exam.kind,
        "status": exam.status,
        "score": exam.score,
        "gained_points": exam.gained_points,
        "total_points": exam.total_points,
        "weak_domains": weak_skills[:6],
        "completed_at": exam.completed_at.isoformat() if exam.completed_at else None,
        "detail_fetch_hint": (
            f"概览仅含每题作答状态与摘要（has_user_answer/user_answer_preview），未展开不代表未作答；"
            f"查看任意题完整作答原文、评分细则与参考口径，请调用 get_resource(kind='exam', id='{exam.id}:<order_no>')（支持同轮并发查多题）。"
        ),
        "questions": [
            {
                "order_no": q["order_no"],
                "format": q["format"],
                "skill": q["skill"],
                "title": q["title"],
                "verdict": q["verdict"],
                "points": q["points"],
                "max_points": q["max_points"],
                "missed_points": q["missed_points"],
                "has_user_answer": has_ans,
                "user_answer_preview": preview,
                "detail_resource_id": f"{exam.id}:{q['order_no']}",
            }
            for q, has_ans, preview in questions
        ],
    }


def build_question_detail_dict(eq: ExamQuestion, skill_names: dict[int, str]) -> dict[str, Any]:
    meta = _extract_question_meta(eq, skill_names)
    ans = eq.answer
    fb = ans.feedback if (ans and isinstance(ans.feedback, dict)) else {}
    criteria = []
    for c in (fb.get("criterion_scores") or []):
        if isinstance(c, dict):
            criteria.append({
                "criterion_id": c.get("criterion_id"),
                "title": c.get("title") or c.get("criterion_id"),
                "score": c.get("score"),
                "max_score": c.get("max_score"),
                "reasoning_summary": str(c.get("reasoning_summary") or "")[:300],
                "why_not_higher": str(c.get("why_not_higher") or "")[:300],
                "answer_quotes": list(c.get("answer_quotes") or [])[:3],
            })
    return {
        **meta,
        "user_answer": _format_user_answer(eq),
        "reference_answer": _format_reference_answer(eq),
        "criterion_scores": criteria,
        "hit_points": list(fb.get("hit_points") or [])[:8],
        "evidence_refs": list(ans.evidence_refs or [])[:6] if ans else [],
        "test_verification": "NOT_EXECUTED" if meta["format"] == "code" else None,
    }


async def resolve_fallback_exam_review_id(
    session: AsyncSession,
    workspace_id: int,
    session_id: int,
    question: str,
) -> int | None:
    """Resolve an implicit exam or latest completed voice-mock report when user asks for coaching/review."""
    if not re.search(
        r"复盘|考试|考卷|错题|成绩|得分|语音面|真人面|薄弱|针对性辅导|能力.*辅导|report|exam|review|voice\s*mock|coach\s*me",
        question,
        re.I,
    ):
        return None
    linked_id = await session.scalar(
        select(Exam.id)
        .where(
            Exam.workspace_id == workspace_id,
            Exam.status == Exam.STATUS_COMPLETED,
            Exam.interview_config["origin_session_id"].as_integer() == session_id,
        )
        .order_by(Exam.completed_at.desc(), Exam.id.desc())
        .limit(1)
    )
    if linked_id is not None:
        return int(linked_id)
    if re.search(r"语音面|真人面|薄弱|针对性辅导|能力|复盘|辅导|voice\s*mock|coach|weak", question, re.I):
        latest_voice = await session.scalar(
            select(Exam.id)
            .where(
                Exam.workspace_id == workspace_id,
                Exam.kind == Exam.KIND_VOICE_MOCK,
                Exam.status == Exam.STATUS_COMPLETED,
            )
            .order_by(Exam.completed_at.desc(), Exam.id.desc())
            .limit(1)
        )
        if latest_voice is not None:
            return int(latest_voice)
    return None


async def _load_voice_mock_review_sources(
    session: AsyncSession,
    workspace_id: int,
    exam: Exam,
) -> list[dict[str, Any]]:
    from app.ai.rag.knowledge_v2 import retrieve_knowledge_v2
    from app.models import StudySession

    summary = exam.summary if isinstance(exam.summary, dict) else {}
    report = summary.get("voice_battle_report") if isinstance(summary.get("voice_battle_report"), dict) else None
    if report is None:
        cfg = exam.interview_config if isinstance(exam.interview_config, dict) else {}
        sid = cfg.get("voice_session_id") or summary.get("session_id")
        if sid:
            srow = await session.get(StudySession, int(sid))
            if srow is not None and srow.workspace_id == workspace_id:
                vm = (srow.context or {}).get("voice_mock") or {}
                if isinstance(vm.get("battle_report"), dict):
                    report = vm["battle_report"]
    if not isinstance(report, dict):
        return []

    sources: list[dict[str, Any]] = [
        excerpt(
            "exam_report",
            exam.id,
            f"语音练习报告 · {exam.title}",
            {
                "exam_id": exam.id,
                "kind": exam.kind,
                "generation_mode": report.get("generation_mode"),
                "overall_score": report.get("overall_score"),
                "readiness_level": report.get("readiness_level"),
                "executive_summary": report.get("executive_summary"),
                "dimension_scores": (report.get("dimension_scores") or [])[:6],
                "skill_assessments": (report.get("skill_assessments") or [])[:8],
                "jd_match": report.get("jd_match"),
                "delivery_feedback": (report.get("delivery_feedback") or [])[:4],
                "coaching_plan": (report.get("coaching_plan") or [])[:5],
            },
            "voice_mock_report",
        )
    ]
    q_reviews = report.get("question_reviews") or []
    if q_reviews:
        sources.append(
            excerpt(
                "exam_question_assessment",
                exam.id,
                "语音面试逐题表现、失分点与 90 秒回答示范",
                q_reviews[:8],
                "voice_mock_report",
            )
        )
    rag_refs = list(report.get("rag_references") or [])
    weak_names = [
        str(s.get("skill_name") or s.get("skill_key") or "")
        for s in (report.get("skill_assessments") or [])
        if str(s.get("verdict") or "") in ("WEAK", "PARTIAL")
    ]
    if weak_names and not rag_refs:
        try:
            rag_out = await retrieve_knowledge_v2(
                session, workspace_id=workspace_id, query=" ".join(weak_names[:4]),
                include_public=False, top_k_docs=3, allow_llm_rewrite=False,
            )
            rag_refs = [
                {
                    "doc_id": r.get("document_id") or r.get("doc_id") or r.get("source_id"),
                    "title": r.get("title"),
                    "snippet": str(r.get("excerpt") or r.get("text") or "")[:240],
                }
                for r in (rag_out.get("results") or [])[:3]
            ]
        except Exception:
            rag_refs = []
    if rag_refs:
        sources.append(
            excerpt(
                "voice_rag_materials",
                exam.id,
                f"与语音面薄弱项匹配的个人知识库资料 ({len(rag_refs)} 份)",
                rag_refs[:4],
                "knowledge_base_rag",
            )
        )
    return sources


async def load_exam_review_sources(
    session: AsyncSession,
    workspace_id: int,
    exam_id: int,
    *,
    order_no: int | None = None,
    rubric_criterion: str | None = None,
) -> list[dict[str, Any]]:
    """Build bounded provenance-tagged context excerpts for an active exam (and optional focused question)."""
    exam, skill_names = await load_exam_with_questions(session, workspace_id, exam_id)
    if exam is None:
        return []
    if exam.kind == Exam.KIND_VOICE_MOCK:
        voice_sources = await _load_voice_mock_review_sources(session, workspace_id, exam)
        if voice_sources:
            return voice_sources

    sources: list[dict[str, Any]] = []
    overview = build_exam_overview_dict(exam, skill_names)
    sources.append(
        excerpt(
            "exam_report",
            exam.id,
            f"考试诊断摘要 · {exam.title}",
            overview,
            "assessment",
        )
    )

    if order_no is not None:
        target = next((eq for eq in exam.questions if eq.order_no == order_no), None)
        if target is not None:
            detail = build_question_detail_dict(target, skill_names)
            sources.append(
                excerpt(
                    "exam_question_stem",
                    target.id,
                    f"本场考试第 {target.order_no} 题原题",
                    {
                        "exam_id": exam.id,
                        "order_no": target.order_no,
                        "format": detail["format"],
                        "skill": detail["skill"],
                        "title": detail["title"],
                        "code_language": detail["code_language"],
                        "code_snippet": detail["code_snippet"],
                        "reference_answer": detail["reference_answer"],
                    },
                    "question_material",
                )
            )
            sources.append(
                excerpt(
                    "exam_user_answer",
                    target.id,
                    f"本场考试第 {target.order_no} 题原答",
                    detail["user_answer"],
                    "user_statement",
                )
            )
            assessment_payload: dict[str, Any] = {
                "verdict": detail["verdict"],
                "points": detail["points"],
                "max_points": detail["max_points"],
                "judge_version": detail["judge_version"],
                "judge_reasoning": detail["judge_reasoning"],
                "advice": detail["advice"],
                "missed_points": detail["missed_points"],
                "criterion_scores": detail["criterion_scores"],
            }
            if detail["test_verification"]:
                assessment_payload["test_verification"] = detail["test_verification"]
            if rubric_criterion:
                assessment_payload["focused_rubric_criterion"] = rubric_criterion
            sources.append(
                excerpt(
                    "exam_question_assessment",
                    target.id,
                    f"本场考试第 {target.order_no} 题评分依据与失分点",
                    assessment_payload,
                    "assessment",
                )
            )
    return sources
