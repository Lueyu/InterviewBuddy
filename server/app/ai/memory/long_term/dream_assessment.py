"""Project recent, independently scored questions into traceable review suggestions."""
from __future__ import annotations

from math import isfinite

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager

from app.ai.eval.answer_gaps import criterion_observation, missed_criteria, point_title
from app.models import Evidence, Exam, ExamAnswer, ExamQuestion, MemoryItem, Question


def _credible(eq: ExamQuestion, evidence: Evidence | None) -> bool:
    answer = eq.answer
    if (answer.points is None or not isfinite(answer.max_points) or answer.max_points <= 0
            or not 0 <= answer.points <= answer.max_points):
        return False
    fb = answer.feedback if isinstance(answer.feedback, dict) else {}
    if fb.get("validation_status", "VALID") != "VALID":
        return False
    # Legacy answers predate canonical exam evidence codes.
    legacy = answer.judge_version in (None, "judge-v1", "rule-v1")
    if evidence is None:
        return legacy
    if evidence.kind != "EXAM_ANSWER" or not isinstance(evidence.meta or {}, dict):
        return False
    meta = evidence.meta or {}
    expected = {"exam_id": eq.exam_id, "exam_question_id": eq.id, "question_id": eq.question_id,
                "assessment_mode": "OFFICIAL", "assessed": True, "independent": True, "validation_status": "VALID"}
    if legacy:
        return all(meta.get(k, v) == v for k, v in expected.items())
    if answer.judge_version not in ("judge-v2", "rule-v2", "rule-semantic-v2") or fb.get("validation_status") != "VALID":
        return False
    snapshot = eq.frozen_snapshot or {}
    rubric = snapshot.get("rubric")
    if not isinstance(rubric, dict) or not rubric.get("rubric_version") or not snapshot.get("answer_revision_id"):
        return False
    expected.update(judge_version=answer.judge_version, score=answer.points, max_points=answer.max_points,
                    answer_revision_id=snapshot["answer_revision_id"], rubric_version=rubric["rubric_version"])
    return all(meta.get(k) == v for k, v in expected.items())


def _brief(text: str, limit: int = 180) -> str:
    clean = " ".join(text.split())
    if len(clean) <= limit:
        return clean
    end = max(clean.rfind(mark, 0, limit) for mark in ("。", "！", "？", ". "))
    return clean[:end + 1] if end >= 0 else clean[:limit - 1] + "…"


def _review(eq: ExamQuestion, evidence: Evidence | None) -> dict | None:
    snapshot = eq.frozen_snapshot or {}
    rubric = snapshot.get("rubric") or eq.question.rubric or {}
    if not isinstance(rubric, dict):
        return None
    feedback = eq.answer.feedback if isinstance(eq.answer.feedback, dict) else {}
    matches = missed_criteria(rubric, feedback)
    if not matches and (snapshot.get("qtype") or eq.question.qtype) == "mcq":
        matches = [{"title": "本题选项判断"}]
    if not matches:
        return None
    criterion = matches[0]
    raw_title = criterion.get("title") if isinstance(criterion, dict) else criterion
    _, reason = criterion_observation(criterion, feedback)
    return {
        "title": _brief(point_title(criterion), 110), "detail": _brief(reason),
        "skill_id": evidence.skill_id if evidence else eq.question.skill_id,
        "evidence_id": evidence.id if evidence else None,
        "evidence_ref": evidence.short_code if evidence else f"exam:{eq.exam_id}:q{eq.order_no}",
        "source_exam_id": eq.exam_id, "source_exam_question_id": eq.id,
        "source_criterion": raw_title,
        "observation": {
            "question_id": eq.question_id, "answer_revision_id": snapshot.get("answer_revision_id"),
            "criterion_id": criterion.get("criterion_id") if isinstance(criterion, dict) else None,
            "rubric_version": rubric.get("rubric_version"),
        },
    }


async def recent_gaps(session: AsyncSession, workspace_id: int) -> list[dict]:
    recent = select(Exam.id).where(
        Exam.workspace_id == workspace_id, Exam.status == Exam.STATUS_COMPLETED,
    ).order_by(Exam.completed_at.desc().nullslast(), Exam.id.desc()).limit(3).correlate(None)
    stmt = (select(ExamQuestion, Evidence)
            .join(Exam, Exam.id == ExamQuestion.exam_id)
            .join(ExamAnswer, ExamAnswer.exam_question_id == ExamQuestion.id)
            .join(Question, Question.id == ExamQuestion.question_id)
            .outerjoin(Evidence, and_(Evidence.workspace_id == workspace_id,
                       Evidence.short_code == func.concat("EV-X", ExamQuestion.exam_id, "-", ExamQuestion.order_no)))
            .where(ExamQuestion.exam_id.in_(recent),
                   (Question.workspace_id == workspace_id) | Question.workspace_id.is_(None))
            .options(contains_eager(ExamQuestion.answer), contains_eager(ExamQuestion.question))
            .execution_options(populate_existing=True)
            .order_by(Exam.completed_at.desc().nullslast(), Exam.id.desc(), ExamQuestion.order_no)
            .limit(60))
    seen, gaps = set(), []
    for eq, ev in await session.execute(stmt):
        key = eq.question.canonical_question_id or eq.question_id
        if key in seen or not _credible(eq, ev):
            continue
        seen.add(key)
        if eq.answer.verdict in ("WRONG", "PARTIAL") and (spot := _review(eq, ev)):
            gaps.append(spot)
    if not gaps:
        return []
    # Undo and explicit dismissal must also outlive the next automatic consolidation.
    withdrawn = set(await session.scalars(select(MemoryItem.source_ref).where(
        MemoryItem.workspace_id == workspace_id, MemoryItem.mtype == "KnowledgeGapSignal",
        MemoryItem.status.in_((MemoryItem.STATUS_DISMISSED, MemoryItem.STATUS_SUPERSEDED)),
        MemoryItem.source_ref.in_([s["evidence_ref"] for s in gaps]),
    )))
    return [s for s in gaps if s["evidence_ref"] not in withdrawn][:4]
