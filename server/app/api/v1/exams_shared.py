"""考试中心 API 共享契约、常量与基础辅助函数。"""
from __future__ import annotations

import datetime as dt
import html as _html
import re as _re
import sys
from collections.abc import Sequence
from copy import deepcopy
from types import SimpleNamespace
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.assessment.exams import InterviewExamConfig, localized
from app.domains.assessment.expiration import (
    can_auto_submit_expired,
    exam_deadline,
    expire_or_auto_submit,
)
from app.domains.assessment.report_scores import feedback_failed
from app.domains.bank.practice import is_bank_practice_snapshot
from app.models import Exam, ExamQuestion, Workspace
from app.platform.i18n.core import message as localized_message
from app.platform.runtime.input_contracts import InputModel


def _parent_attr(name: str, default):
    """Resolve `name` on the facade module `app.api.v1.exams` for test monkeypatch parity."""
    parent = sys.modules.get("app.api.v1.exams")
    if parent is None:
        return default
    return getattr(parent, name, default)


class CreateExamReq(BaseModel):
    kind: str = Exam.KIND_DIAGNOSIS
    question_count: int = Field(default=3, ge=1, le=20)
    duration_minutes: int = Field(default=30, ge=1, le=240)
    skill_key: str | None = None
    exclude_question_ids: list[int] = Field(default_factory=list)
    retest_task_id: int | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)
    question_ids: list[int] = Field(default_factory=list, max_length=20)
    project_generation_id: int | None = None
    experienced_bank: bool = False
    practical_format: Literal["code", "case_proposal"] | None = None
    interview_agent: InterviewExamConfig | None = None


class SaveAnswerReq(BaseModel):
    order_no: int
    choice_index: int | None = Field(default=None, strict=True, ge=0)
    text_answer: str | None = Field(default=None, max_length=30000)
    structured_answer: dict | None = None
    transcript: str | None = Field(default=None, max_length=30000)
    expected_revision: int | None = Field(default=None, ge=0)


class SubmitExamReq(BaseModel):
    answers: list[SaveAnswerReq] = Field(default_factory=list, max_length=20)
    auto_timeout: bool = False


class ShadowReviewReq(InputModel):
    route: Literal["default", "study_strong"] = "default"
    use_cache: bool = False


EXAM_KINDS = {
    Exam.KIND_DIAGNOSIS: {"title": "独立诊断", "desc": "自适应选题, 定位当前能力差距", "default_minutes": 30},
    Exam.KIND_FOCUSED: {"title": "专项考试", "desc": "针对单一能力域的深入验证", "default_minutes": 20},
    Exam.KIND_BANK: {"title": "面经考试", "desc": "用面经题库组卷实战演练", "default_minutes": 45},
    Exam.KIND_PROJECT: {"title": "项目面试", "desc": "围绕项目经历的深挖式问答", "default_minutes": 40},
}
EXAM_HISTORY_PAGE_SIZE = 20


def _is_experienced_practice(exam: Exam) -> bool:
    return exam.kind == "practice" and any(
        (question.creation_snapshot or {}).get("experienced_bank_practice") is True
        for question in exam.questions
    )


def _is_bank_practice(exam: Exam) -> bool:
    return exam.kind == "practice" and any(
        is_bank_practice_snapshot(question.creation_snapshot or {}) for question in exam.questions
    )


def _bank_practice_filter():
    snapshot = ExamQuestion.creation_snapshot
    return (Exam.kind == "practice") & Exam.questions.any(
        snapshot.contains({"experienced_bank_practice": True}) | snapshot.contains({"bank_practice": True})
    )


def _exam_history_scope(ws: Workspace):
    return Exam.workspace_id == ws.id, or_(Exam.kind != "practice", _bank_practice_filter())


def _exam_history_query(ws: Workspace):
    return select(Exam).where(*_exam_history_scope(ws)).order_by(Exam.id.desc())


def _exam_deadline(exam: Exam) -> dt.datetime | None:
    _dt = _parent_attr("dt", dt)
    return exam_deadline(exam, timedelta_cls=_dt.timedelta)


def _maybe_expire(exam: Exam) -> bool:
    """Expire an active paper using its persisted deadline."""
    _dt = _parent_attr("dt", dt)
    deadline = _parent_attr("_exam_deadline", _exam_deadline)(exam)
    if exam.status == Exam.STATUS_ACTIVE and deadline and _dt.datetime.now(_dt.timezone.utc) >= deadline:
        exam.status = Exam.STATUS_EXPIRED
        return True
    return False


async def _expire_or_auto_submit(
    session: AsyncSession,
    ws: Workspace,
    exam: Exam,
    *,
    allow_expired_recovery: bool = False,
):
    """Auto-submit answered overdue exams for grading, or mark untouched papers EXPIRED."""
    _dt = _parent_attr("dt", dt)
    deadline = _parent_attr("_exam_deadline", _exam_deadline)(exam)
    return await expire_or_auto_submit(
        session,
        ws,
        exam,
        now=_dt.datetime.now(_dt.timezone.utc),
        deadline=deadline,
        allow_expired_recovery=allow_expired_recovery,
    )


def _exam_list_data(history: Sequence[Exam], counts: dict[str, int]) -> dict:
    # Match the locked detail endpoint on read. Loading the list must not change rows.
    _dt = _parent_attr("dt", dt)
    deadline_fn = _parent_attr("_exam_deadline", _exam_deadline)
    is_exp_fn = _parent_attr("_is_experienced_practice", _is_experienced_practice)
    exam_kinds = _parent_attr("EXAM_KINDS", EXAM_KINDS)
    now = _dt.datetime.now(_dt.timezone.utc)

    def summary(e: Exam) -> dict:
        deadline = deadline_fn(e) if e.status == Exam.STATUS_ACTIVE and e.kind != Exam.KIND_VOICE_MOCK else None
        overdue = bool(deadline and now >= deadline)
        status = (
            Exam.STATUS_SCORING
            if overdue and can_auto_submit_expired(e)
            else (Exam.STATUS_EXPIRED if overdue else e.status)
        )
        return {
            "id": e.id,
            "title": e.title,
            "kind": e.kind,
            "experienced_bank_practice": is_exp_fn(e),
            "status": status,
            "duration_minutes": e.duration_minutes,
            "deadline_at": deadline.isoformat() if deadline else None,
            "question_count": len(e.questions),
            "score": e.score,
            "created_at": e.created_at.isoformat(),
            "started_at": e.started_at.isoformat() if e.started_at else None,
            "completed_at": e.completed_at.isoformat() if e.completed_at else None,
            "source_note_id": e.source_note_id,
            "exam_phase": e.exam_phase,
            **({"interview_agent": True, "origin_session_id": e.interview_config.get("origin_session_id")}
               if e.interview_config else {}),
        }

    return {
        "kinds": [
            {
                "kind": kind,
                "title": meta["title"],
                "desc": meta["desc"],
                "default_minutes": meta["default_minutes"],
                "history_count": counts.get(kind, 0),
            }
            for kind, meta in exam_kinds.items()
        ],
        "history": [summary(e) for e in history],
    }


async def _get_own_exam(session: AsyncSession, ws: Workspace, exam_id: int, *, lock: bool = False) -> Exam:
    if lock:
        await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    query = select(Exam).where(Exam.id == exam_id, Exam.workspace_id == ws.id)
    if lock:
        query = query.with_for_update(of=Exam).execution_options(populate_existing=True)
    exam = (
        await session.execute(query)
    ).scalar_one_or_none()
    if exam is None:
        raise HTTPException(status_code=404, detail=localized_message("errors.exam_not_found"))
    return exam


def _delivered_source(exam: Exam, items=None) -> str | None:
    source = (exam.interview_config or {}).get("source")
    questions = exam.questions if items is None else items
    if source == "ai_live" and questions and all(
        (eq.frozen_snapshot or eq.creation_snapshot or {}).get("ai_live") is False for eq in questions
    ):
        return "bank"
    return source


def _assessment_question(eq: ExamQuestion):
    """Frozen assessment material, with a legacy fallback for old records."""
    q, snap = eq.question, eq.frozen_snapshot or getattr(eq, "creation_snapshot", None) or {}
    skill = q.skill
    rubric = deepcopy(snap.get("rubric", q.rubric) or {})
    gen_meta = q.generation_meta or {}
    return SimpleNamespace(
        id=snap.get("question_id", q.id),
        short_code=snap.get("short_code", q.short_code),
        canonical_question_id=snap.get("canonical_question_id", q.canonical_question_id or q.id),
        title=snap.get("title", q.title),
        qtype=snap.get("qtype", q.qtype),
        options=snap.get("options", q.options),
        rubric=rubric,
        answer_format=snap.get("answer_format"),
        code_snippet=snap.get("code_snippet") or gen_meta.get("code_snippet"),
        code_language=snap.get("code_language") or gen_meta.get("code_language"),
        starter_code=snap.get("starter_code") or gen_meta.get("starter_code"),
        blanks_count=len(rubric.get("blanks") or []) if snap.get("qtype", q.qtype) == "fill_blank" else 0,
        ai_live=bool(snap.get("ai_live", gen_meta.get("source") == "ai_live")),
        answer_html=snap.get("answer_html", q.answer_html),
        skill_id=snap.get("skill_id", q.skill_id),
        skill=SimpleNamespace(
            key=snap.get("skill_key", skill.key if skill else None) or "",
            name=snap.get("skill_name", skill.name if skill else None) or localized("未归属能力域", "No skill assigned"),
        ),
        difficulty=snap.get("difficulty", q.difficulty),
    )


def _submitted_answer(eq: ExamQuestion) -> dict:
    a = eq.answer
    return (eq.frozen_snapshot or {}).get("submitted_answer") or {
        "choice_index": a.choice_index if a else None,
        "text_answer": a.text_answer if a else None,
        "structured_answer": a.structured_answer if a else None,
        "transcript": a.transcript if a else None,
    }


def _answer_excerpt(submitted: dict) -> str:
    sa = submitted.get("structured_answer")
    if isinstance(sa, dict):
        if "choice_indices" in sa:
            picks = sa.get("choice_indices") or []
            return f"多选选项 {picks}" if picks else "未作答"
        if "blanks" in sa:
            vals = [str(v).strip() for v in (sa.get("blanks") or [])]
            return " | ".join(vals) if any(vals) else "未作答"
        if "choice_index" in sa or "reason" in sa:
            parts = []
            if sa.get("choice_index") is not None:
                parts.append(f"选项 {sa['choice_index']}")
            if (sa.get("reason") or "").strip():
                parts.append(str(sa["reason"]).strip())
            return " — ".join(parts) if parts else "未作答"
    if (submitted.get("text_answer") or "").strip():
        return str(submitted["text_answer"])
    if submitted.get("choice_index") is not None:
        return f"选项 {submitted['choice_index']}"
    return "未作答"


def _strip_html(text: str | None, limit: int = 800) -> str:
    if not text:
        return ""
    plain = _html.unescape(_re.sub(r"<[^>]+>", " ", text))
    plain = _re.sub(r"\s+", " ", plain).strip()
    return plain[:limit] + ("…" if len(plain) > limit else "")


def _frozen_rubric_summary(snapshot: dict | None) -> dict | None:
    """Expose only frozen labels after submission, never objective answer keys or scoring anchors."""
    if not isinstance(snapshot, dict):
        return None
    rubric = snapshot.get("rubric")
    if not isinstance(rubric, dict):
        return None
    version, maximum = rubric.get("rubric_version"), rubric.get("max_points")
    if not isinstance(version, str) or not version.strip():
        return None
    if type(maximum) not in (float, int) or not 0 < maximum <= 1000:
        return None
    summary = {"rubric_version": version, "max_points": maximum, "criteria": []}
    if snapshot.get("qtype") not in ("open", "code", "case_proposal") or rubric.get("schema_version") != 2:
        return summary

    # A free-text criterion title must not echo a saved reference answer.
    standard = rubric.get("reference_standard") or {}
    if not isinstance(standard, dict) or not isinstance(rubric.get("criteria"), list):
        return summary
    references = [snapshot.get("answer_html"), standard.get("legacy_reference")]
    sections = standard.get("sections")
    if isinstance(sections, list):
        references.extend(s.get("text") for s in sections if isinstance(s, dict))
    answers = {_strip_html(ref).casefold() for ref in references if isinstance(ref, str)} - {""}
    for criterion in rubric["criteria"]:
        if not isinstance(criterion, dict):
            continue
        cid, title = criterion.get("criterion_id"), criterion.get("title")
        if not isinstance(cid, str) or not cid.strip() or not isinstance(title, str) or not title.strip():
            continue
        label = _strip_html(title).casefold()
        if label and not any(answer in label for answer in answers):
            summary["criteria"].append({"criterion_id": cid, "title": title})
    return summary


def _interim_feedback(eq: ExamQuestion, succeeded: set[int]) -> dict:
    answer = eq.answer
    if (not answer or eq.order_no not in succeeded or answer.verdict not in ("CORRECT", "PARTIAL", "WRONG")
            or answer.points is None or not answer.max_points or not 0 <= answer.points <= answer.max_points
            or not answer.feedback or feedback_failed(answer.feedback)):
        return {}
    if (eq.frozen_snapshot or {}).get("qtype") in ("open", "code", "case_proposal"):
        return answer.feedback
    # Objective hits and misses can contain the answer key or accepted keywords.
    return {k: answer.feedback[k] for k in ("judge_reasoning", "advice") if k in answer.feedback}
