"""Read-only candidate/source discovery queries for automatic retest mapping (Slice 1B)."""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import pack_allows_capability
from app.domains.assessment.exams.schemas import CODE_IDE_ONLY_FORMATS, CODE_TAGS, answer_format
from app.domains.assessment.retest_targets import task_origin
from app.domains.assessment.versions import question_snapshot
from app.domains.bank.practice import visible_question_workspace_clause
from app.domains.learning.exposure import exposed_families
from app.models import (
    Exam,
    ExamQuestion,
    LearningGoal,
    LearningTask,
    Question,
    RetestCriterionMapping,
    Skill,
    Workspace,
)

MAX_AUTO_MAP_CANDIDATES = 12
MAX_AUTO_MAP_TARGETS = 5


@dataclass(frozen=True)
class SourceTargetInfo:
    question_id: int
    question_title: str
    rubric_version: str
    criterion_id: str
    criterion: dict[str, Any]
    existing_mapping: RetestCriterionMapping | None


@dataclass(frozen=True)
class CandidateQuestionInfo:
    question_id: int
    title: str
    topic: str | None
    rubric_version: str
    criteria: list[dict[str, Any]]
    mapped_criterion_ids: frozenset[str]
    mapped_behaviors: frozenset[tuple[str, int]]


async def resolve_preview_retest_task(
    session: AsyncSession,
    workspace_id: int,
    task_id: int,
    *,
    today: dt.date,
    require_retest_kind: bool = False,
    idempotency_key: str | None = None,
    skill_key: str | None = None,
) -> LearningTask | None:
    """Return a task eligible for pre-lock auto-mapping, or None if not ready or already has an active exam."""
    if idempotency_key:
        existing_exam = (
            await session.execute(
                select(Exam.id).where(Exam.workspace_id == workspace_id, Exam.idempotency_key == idempotency_key)
            )
        ).scalar_one_or_none()
        if existing_exam is not None:
            return None

    preview_task = (
        await session.execute(
            select(LearningTask).where(LearningTask.id == task_id, LearningTask.workspace_id == workspace_id)
        )
    ).scalar_one_or_none()
    if preview_task is None or not preview_task.skill_id:
        return None
    if skill_key:
        skill_row = await session.get(Skill, preview_task.skill_id)
        if skill_row is None or skill_row.key != skill_key:
            return None

    preview_check = preview_task
    if preview_task.kind == "RETEST":
        if preview_task.status == "DONE" or (preview_task.due_date and preview_task.due_date > today):
            return None
        if not require_retest_kind and preview_task.retest_of is not None:
            parent_pre = await session.scalar(
                select(LearningTask).where(
                    LearningTask.id == preview_task.retest_of, LearningTask.workspace_id == workspace_id
                )
            )
            if parent_pre is None or parent_pre.status != "DONE":
                return None
    else:
        if require_retest_kind or preview_task.status != "DONE":
            return None
        existing_imm = (
            await session.execute(
                select(LearningTask).where(
                    LearningTask.workspace_id == workspace_id,
                    LearningTask.retest_of == preview_task.id,
                    LearningTask.kind == "RETEST",
                    LearningTask.retest_round == 0,
                )
            )
        ).scalar_one_or_none()
        preview_check = existing_imm or preview_task

    if preview_check.kind == "RETEST" and not require_retest_kind:
        attempts = (
            await session.execute(
                select(Exam.status)
                .where(Exam.workspace_id == workspace_id, Exam.retest_task_id == preview_check.id)
                .order_by(Exam.id.desc())
            )
        ).scalars().all()
        if any(status not in ("ABORTED", "EXPIRED") for status in attempts):
            return None
    return preview_check


async def collect_valid_source_targets(
    session: AsyncSession,
    ws: Workspace,
    task: LearningTask,
) -> list[SourceTargetInfo]:
    parent_task_id = task.retest_of if task.kind == "RETEST" else task.id
    goals = (
        list(
            (
                await session.scalars(
                    select(LearningGoal)
                    .where(
                        LearningGoal.workspace_id == task.workspace_id,
                        LearningGoal.source_task_id == parent_task_id,
                    )
                    .order_by(LearningGoal.id)
                )
            ).all()
        )
        if parent_task_id
        else []
    )
    origin = task_origin(task)
    origins: list[tuple[LearningGoal | None, dict[str, Any]]] = [(g, g.origin_refs or {}) for g in goals]
    primary_key = (origin["exam_question_id"], origin["criterion_id"])
    primary_idx = next(
        (i for i, (_, refs) in enumerate(origins) if (refs.get("exam_question_id"), refs.get("criterion_id")) == primary_key),
        None,
    )
    if primary_idx is None:
        origins.insert(0, (None, origin))
    elif primary_idx > 0:
        origins.insert(0, origins.pop(primary_idx))

    source_ids = {refs["exam_question_id"] for _, refs in origins if refs.get("exam_question_id")}
    if not source_ids:
        return []
    source_rows = (
        await session.scalars(
            select(ExamQuestion)
            .join(Exam)
            .where(
                ExamQuestion.id.in_(source_ids),
                Exam.workspace_id == task.workspace_id,
                Exam.status == Exam.STATUS_COMPLETED,
            )
        )
    ).all()
    source_by_id = {eq.id: eq for eq in source_rows}

    from app.domains.learning.feedback import assert_assessed_origin, assert_goal_sources

    valid_refs: list[tuple[ExamQuestion, str, dict[str, Any]]] = []
    seen_triples: set[tuple[int, str, str]] = set()
    for goal, refs in origins:
        eq = source_by_id.get(refs.get("exam_question_id"))
        if eq is None or eq.exam_id != refs.get("exam_id"):
            continue
        if goal is not None and (
            goal.status != "ACTIVE"
            or goal.evidence_status in {"DISPUTED", "STALE", "WITHDRAWN", "NEEDS_REVIEW"}
        ):
            continue
        frozen = eq.frozen_snapshot or {}
        rubric = frozen.get("rubric") or {}
        version = rubric.get("rubric_version")
        criterion_id = refs.get("criterion_id")
        if not (
            rubric.get("schema_version") == 2
            and version
            and version == refs.get("rubric_version")
            and (refs.get("question_id") is None or refs["question_id"] == eq.question_id)
            and (
                refs.get("answer_revision_id") is None
                or refs["answer_revision_id"] == frozen.get("answer_revision_id")
            )
        ):
            continue
        crit = next((c for c in rubric.get("criteria", []) if c.get("criterion_id") == criterion_id), None)
        if crit is None:
            continue
        try:
            if goal is not None:
                await assert_goal_sources(session, ws, goal)
            else:
                await assert_assessed_origin(session, ws.id, {**refs, "question_id": eq.question_id})
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            continue
        triple = (int(eq.question_id), str(version), str(criterion_id))
        if triple in seen_triples:
            continue
        seen_triples.add(triple)
        valid_refs.append((eq, str(version), crit))
        if len(valid_refs) >= MAX_AUTO_MAP_TARGETS:
            break

    if not valid_refs:
        return []

    triples = {(int(eq.question_id), ver, str(crit["criterion_id"])) for eq, ver, crit in valid_refs}
    existing_rows = (
        await session.scalars(
            select(RetestCriterionMapping).where(
                RetestCriterionMapping.workspace_id == task.workspace_id,
                tuple_(
                    RetestCriterionMapping.question_id,
                    RetestCriterionMapping.rubric_version,
                    RetestCriterionMapping.criterion_id,
                ).in_(triples),
            )
        )
    ).all()
    by_triple = {(r.question_id, r.rubric_version, r.criterion_id): r for r in existing_rows}

    out: list[SourceTargetInfo] = []
    for eq, ver, crit in valid_refs:
        frozen = eq.frozen_snapshot or {}
        cid = str(crit["criterion_id"])
        out.append(
            SourceTargetInfo(
                question_id=int(eq.question_id),
                question_title=str(frozen.get("title") or (eq.question.title if eq.question else ""))[:240],
                rubric_version=ver,
                criterion_id=cid,
                criterion=crit,
                existing_mapping=by_triple.get((int(eq.question_id), ver, cid)),
            )
        )
    return out


async def collect_eligible_candidates(
    session: AsyncSession,
    workspace_id: int,
    skill_id: int,
    source_question_ids: set[int],
    *,
    ws: Workspace | None = None,
) -> list[CandidateQuestionInfo]:
    ws_row = ws if ws is not None else await session.get(Workspace, workspace_id)
    allow_code_ide = True if ws_row is None else pack_allows_capability(ws_row, "code_ide")
    pool = (
        await session.scalars(
            select(Question)
            .where(
                visible_question_workspace_clause(workspace_id),
                Question.skill_id == skill_id,
                Question.qtype == "open",
            )
            .order_by(Question.id.desc())
        )
    ).all()
    if not pool:
        return []

    attempted = set(
        (
            await session.scalars(
                select(ExamQuestion.question_id).join(Exam).where(Exam.workspace_id == workspace_id)
            )
        ).all()
    )
    excluded = set(attempted) | set(source_question_ids)
    excluded |= await exposed_families(session, workspace_id, study_variants=False)
    by_id = {q.id: q for q in pool}

    def _canonical(q: Question) -> int:
        seen: set[int] = set()
        cur = q
        while cur.canonical_question_id and cur.id not in seen:
            seen.add(cur.id)
            parent = by_id.get(cur.canonical_question_id)
            if parent is None:
                return int(cur.canonical_question_id)
            cur = parent
        return int(cur.id)

    excluded |= {_canonical(by_id[qid]) for qid in list(excluded) if qid in by_id}

    eligible_questions: list[tuple[Question, dict[str, Any]]] = []
    seen_canonical: set[int] = set()
    for q in pool:
        if not allow_code_ide:
            norm_tags = {tag.strip().casefold() for tag in (q.tags or []) if isinstance(tag, str)}
            if q.qtype in CODE_IDE_ONLY_FORMATS or answer_format(q) in CODE_IDE_ONLY_FORMATS or (norm_tags & CODE_TAGS):
                continue
        if (q.generation_meta or {}).get("assessment_use") == "PRACTICE_ONLY":
            continue
        if (q.rubric or {}).get("review_required"):
            continue
        canon = _canonical(q)
        if q.id in excluded or canon in excluded or canon in seen_canonical:
            continue
        try:
            rubric = question_snapshot(q)["rubric"]
        except HTTPException:
            continue
        if rubric.get("schema_version") != 2 or not rubric.get("criteria"):
            continue
        seen_canonical.add(canon)
        eligible_questions.append((q, rubric))
        if len(eligible_questions) >= MAX_AUTO_MAP_CANDIDATES:
            break

    if not eligible_questions:
        return []

    cand_qids = [q.id for q, _ in eligible_questions]
    existing_cand_rows = (
        await session.scalars(
            select(RetestCriterionMapping).where(
                RetestCriterionMapping.workspace_id == workspace_id,
                RetestCriterionMapping.question_id.in_(cand_qids),
            )
        )
    ).all()
    rows_by_qver: dict[tuple[int, str], list[RetestCriterionMapping]] = {}
    for row in existing_cand_rows:
        rows_by_qver.setdefault((int(row.question_id), str(row.rubric_version)), []).append(row)

    candidates: list[CandidateQuestionInfo] = []
    for q, rubric in eligible_questions:
        rv = str(rubric["rubric_version"])
        q_rows = rows_by_qver.get((int(q.id), rv), [])
        candidates.append(
            CandidateQuestionInfo(
                question_id=int(q.id),
                title=str(q.title or "")[:240],
                topic=q.topic,
                rubric_version=rv,
                criteria=list(rubric["criteria"]),
                mapped_criterion_ids=frozenset(r.criterion_id for r in q_rows),
                mapped_behaviors=frozenset((r.behavior_key, int(r.behavior_version)) for r in q_rows),
            )
        )
    return candidates


__all__ = [
    "CandidateQuestionInfo",
    "MAX_AUTO_MAP_CANDIDATES",
    "MAX_AUTO_MAP_TARGETS",
    "SourceTargetInfo",
    "collect_eligible_candidates",
    "collect_valid_source_targets",
    "resolve_preview_retest_task",
]
