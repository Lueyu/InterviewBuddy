"""Exam deadline resolution, answer presence checks, and automatic timeout grading."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging

from fastapi import HTTPException
from sqlalchemy import case, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.assessment import jobs
from app.models import Exam, ExamQuestion, ScoringRun, Workspace
from app.platform.runtime.recovery_control import require_normal

log = logging.getLogger("interviewbuddy.assessment_worker")


def exam_deadline(exam: Exam, *, timedelta_cls=dt.timedelta) -> dt.datetime | None:
    if exam.started_at is None or not exam.duration_minutes or exam.kind == Exam.KIND_VOICE_MOCK:
        return None
    grace_minutes = 0 if exam.interview_config else 2
    return exam.started_at + timedelta_cls(minutes=exam.duration_minutes + grace_minutes)


def is_exam_overdue(
    exam: Exam,
    *,
    now: dt.datetime | None = None,
    deadline: dt.datetime | None = None,
) -> bool:
    if exam.status != Exam.STATUS_ACTIVE or exam.kind == Exam.KIND_VOICE_MOCK:
        return False
    effective_deadline = deadline if deadline is not None else exam_deadline(exam)
    if effective_deadline is None:
        return False
    current_now = now or dt.datetime.now(dt.timezone.utc)
    return current_now >= effective_deadline


def question_has_answer(eq: ExamQuestion) -> bool:
    answer = eq.answer
    if answer is None:
        return False
    snapshot = eq.frozen_snapshot or eq.creation_snapshot or {}
    qtype = snapshot.get("qtype") or (eq.question.qtype if eq.question is not None else None) or "open"
    ans_fmt = snapshot.get("answer_format") or qtype
    sa = answer.structured_answer if isinstance(answer.structured_answer, dict) else {}

    if qtype in ("mcq", "single_choice"):
        return answer.choice_index is not None
    if qtype == "multi_choice":
        picks = sa.get("choice_indices")
        return isinstance(picks, list) and len(picks) > 0
    if qtype == "fill_blank":
        blanks = sa.get("blanks")
        if isinstance(blanks, list) and any(str(v or "").strip() for v in blanks):
            return True
        return bool((answer.text_answer or "").strip())
    if qtype == "spot_bug":
        if answer.choice_index is not None or sa.get("choice_index") is not None:
            return True
        if str(sa.get("reason") or "").strip():
            return True
        return bool((answer.text_answer or "").strip())
    if qtype == "case_proposal" or ans_fmt == "case_proposal":
        if (answer.text_answer or "").strip():
            return True
        sections = sa.get("sections")
        return isinstance(sections, list) and any(
            isinstance(sec, dict) and bool(str(sec.get("body") or sec.get("content") or "").strip())
            for sec in sections
        )
    text_val = (answer.text_answer or "").strip()
    if ans_fmt in ("code", "coding") and text_val:
        starter = str(snapshot.get("starter_code") or "").replace("\r\n", "\n").strip()
        if starter and text_val.replace("\r\n", "\n").strip() == starter:
            return False
    if text_val:
        return True
    return bool((answer.transcript or "").strip())


def exam_has_any_answer(exam: Exam) -> bool:
    return any(question_has_answer(eq) for eq in (exam.questions or ()))


def _study_practice_question_answered(eq: ExamQuestion) -> bool:
    """Mirror `jobs.enqueue` per-format non-empty checks for `study_practice_id` questions."""
    snap = eq.creation_snapshot or eq.frozen_snapshot or {}
    paper_type = str(snap.get("qtype") or "").strip().lower()
    answer = eq.answer
    if answer is None:
        return False
    sa = answer.structured_answer if isinstance(answer.structured_answer, dict) else {}
    text_val = (answer.text_answer or "").strip()
    if paper_type in ("mcq", "single_choice"):
        return answer.choice_index is not None
    if paper_type == "multi_choice":
        return bool(sa.get("choice_indices") or [])
    if paper_type == "fill_blank":
        return any(str(b).strip() for b in (sa.get("blanks") or []))
    if paper_type == "spot_bug":
        return answer.choice_index is not None or sa.get("choice_index") is not None or bool(text_val)
    if paper_type in ("open", "code", "case_proposal"):
        return bool(text_val)
    return question_has_answer(eq)


def can_auto_submit_expired(exam: Exam) -> bool:
    if exam.kind == Exam.KIND_VOICE_MOCK or exam.active_scoring_run_id is not None:
        return False
    questions = exam.questions or ()
    if not questions:
        return False
    for eq in questions:
        if not (eq.creation_snapshot or eq.frozen_snapshot):
            return False
        if eq.frozen_snapshot and (
            not eq.frozen_snapshot.get("question_version")
            or not (eq.frozen_snapshot.get("rubric") or {}).get("rubric_version")
            or not eq.frozen_snapshot.get("answer_revision_id")
        ):
            return False
        snap = eq.frozen_snapshot or eq.creation_snapshot or {}
        if snap.get("qtype") in ("open", "code", "case_proposal") and (snap.get("rubric") or {}).get("schema_version") != 2:
            return False
    if not exam_has_any_answer(exam):
        return False
    for eq in questions:
        if (eq.creation_snapshot or {}).get("study_practice_id") and not _study_practice_question_answered(eq):
            return False
    return True


async def expire_or_auto_submit(
    session: AsyncSession,
    ws: Workspace,
    exam: Exam,
    *,
    now: dt.datetime | None = None,
    deadline: dt.datetime | None = None,
    allow_expired_recovery: bool = False,
) -> ScoringRun | None:
    """Handle an overdue ACTIVE exam (or recover a legacy EXPIRED exam with saved answers).

    Caller must hold the canonical `Workspace -> Exam` row lock.
    Returns the enqueued/existing ScoringRun when auto-submitted, or None when expired/unchanged.
    """
    current_now = now or dt.datetime.now(dt.timezone.utc)
    if exam.kind == Exam.KIND_VOICE_MOCK:
        return None

    effective_deadline = deadline if deadline is not None else exam_deadline(exam)
    if exam.status == Exam.STATUS_ACTIVE:
        if effective_deadline is None or current_now < effective_deadline:
            return None
    elif exam.status == Exam.STATUS_EXPIRED:
        if not allow_expired_recovery:
            return None
    else:
        return None

    if exam.active_scoring_run_id is not None:
        return await session.get(ScoringRun, exam.active_scoring_run_id)

    if not can_auto_submit_expired(exam):
        exam.status = Exam.STATUS_EXPIRED
        return None

    was_active = exam.status == Exam.STATUS_ACTIVE
    exam_id = exam.id
    mode = "PRACTICE" if exam.kind == "practice" else "OFFICIAL"
    try:
        async with session.begin_nested():
            if exam.submitted_at is None:
                exam.submitted_at = min(current_now, effective_deadline) if effective_deadline else current_now
            run = await jobs.enqueue(session, ws, exam, mode=mode)
            run.meta = {**(run.meta or {}), "auto_submitted_on_timeout": True}
            await session.flush()
            return run
    except (HTTPException, ValueError) as exc:
        if not was_active:
            raise
        log.warning(
            "exam.timeout.auto_submit_fallback_expired exam_id=%s reason=%s",
            exam_id,
            getattr(exc, "detail", str(exc)),
        )
        # Savepoint rollback expires dirty ORM state in AsyncSession; reload eagerly to avoid MissingGreenlet.
        from sqlalchemy.orm import selectinload

        refreshed = await session.scalar(
            select(Exam)
            .where(Exam.id == exam_id)
            .options(selectinload(Exam.questions).selectinload(ExamQuestion.answer))
            .execution_options(populate_existing=True)
        )
        target = refreshed if refreshed is not None else exam
        target.status = Exam.STATUS_EXPIRED
        await session.flush()
        return None


async def sweep_expired_exams(
    factory,
    *,
    limit: int = 20,
    now: dt.datetime | None = None,
) -> int:
    """Background sweep: auto-submit answered overdue ACTIVE exams and expire untouched ones."""
    current_now = now or dt.datetime.now(dt.timezone.utc)
    grace_minutes = case((Exam.interview_config.is_(None), 2), else_=0)
    async with factory() as session:
        await require_normal(session)
        candidates = (
            await session.execute(
                select(Exam.id, Exam.workspace_id)
                .where(
                    Exam.status == Exam.STATUS_ACTIVE,
                    Exam.kind != Exam.KIND_VOICE_MOCK,
                    Exam.started_at.is_not(None),
                    Exam.duration_minutes > 0,
                    Exam.active_scoring_run_id.is_(None),
                    Exam.started_at + ((Exam.duration_minutes + grace_minutes) * text("interval '1 minute'")) <= current_now,
                )
                .order_by(Exam.id)
                .limit(limit)
            )
        ).all()

    processed = 0
    for exam_id, workspace_id in candidates:
        async with factory() as session:
            try:
                ws = await session.scalar(
                    select(Workspace)
                    .where(Workspace.id == workspace_id)
                    .with_for_update(skip_locked=True)
                )
                if ws is None:
                    continue
                exam = await session.scalar(
                    select(Exam)
                    .where(Exam.id == exam_id, Exam.workspace_id == workspace_id)
                    .with_for_update(of=Exam, skip_locked=True)
                    .execution_options(populate_existing=True)
                )
                if exam is None or exam.status != Exam.STATUS_ACTIVE or exam.active_scoring_run_id is not None:
                    await session.commit()
                    continue
                if not is_exam_overdue(exam, now=current_now):
                    await session.commit()
                    continue
                run = await expire_or_auto_submit(session, ws, exam, now=current_now)
                await session.commit()
                processed += 1
                if run is not None:
                    log.info(
                        "exam.timeout.auto_submitted exam_id=%s run_id=%s workspace_id=%s",
                        exam.id,
                        run.id,
                        ws.id,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                await session.rollback()
                log.exception("exam.timeout.sweep_item_failed exam_id=%s workspace_id=%s", exam_id, workspace_id)
                continue
    return processed
