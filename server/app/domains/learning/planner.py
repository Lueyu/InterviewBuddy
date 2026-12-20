"""Plan from observed answer gaps, never from absence of domain evidence."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.eval.answer_gaps import criterion_observation, missed_criteria, point_title
from app.models import Evidence, LearningTask


async def plan_tasks_for_workspace(session: AsyncSession, workspace_id: int, limit: int = 3):
    """Only return actual work. UNKNOWN is a reason to diagnose, not to invent a gap."""
    return (await session.execute(select(LearningTask).where(
        LearningTask.workspace_id == workspace_id,
        LearningTask.kind != "RETEST", LearningTask.status.in_(("PENDING", "IN_PROGRESS")),
    ).order_by(LearningTask.id).limit(limit))).scalars().all()


async def plan_tasks_for_exam(session: AsyncSession, workspace_id: int, exam, limit: int = 3):
    """Persist each task's question, rubric criterion and real Evidence foreign keys."""
    existing = (await session.execute(select(LearningTask).where(
        LearningTask.workspace_id == workspace_id, LearningTask.source_exam_id == exam.id,
        LearningTask.kind != "RETEST",
    ).order_by(LearningTask.id))).scalars().all()
    if existing:
        return existing
    ordered_eqs = sorted(exam.questions, key=lambda item: (item.answer.points or 0) / max(item.answer.max_points or 5, .1) if item.answer else 0)
    scored_eqs = [eq for eq in ordered_eqs if eq.answer is not None and eq.answer.points is not None]
    expected_codes = [f"EV-X{exam.id}-{eq.order_no}" for eq in scored_eqs]
    evidence_by_code: dict[str, Evidence] = {}
    if expected_codes:
        evidence_by_code = {
            ev.short_code: ev
            for ev in (
                await session.scalars(
                    select(Evidence).where(
                        Evidence.workspace_id == workspace_id,
                        Evidence.short_code.in_(expected_codes),
                    )
                )
            ).all()
        }
    tasks = []
    for eq in scored_eqs:
        answer = eq.answer
        evidence = evidence_by_code.get(f"EV-X{exam.id}-{eq.order_no}")
        if evidence is None:
            continue
        snapshot = eq.frozen_snapshot or {}
        rubric = snapshot.get("rubric") or eq.question.rubric or {}
        feedback = answer.feedback if isinstance(answer.feedback, dict) else {}
        matches = missed_criteria(rubric, feedback)
        if not matches and answer.verdict != "CORRECT" and (snapshot.get("qtype") or eq.question.qtype) == "mcq":
            matches = [{"title": "本题选项判断", "detail": "说明选项依据，并用不同情境重新验证。"}]
        followups = feedback.get("followups") or []
        gap_type = (followups[0].get("kind") if followups and isinstance(followups[0], dict) else None) or "ObservedCriterionGap"
        for criterion in matches:
            if len(tasks) >= limit:
                break
            title = (criterion.get("title") if isinstance(criterion, dict) else str(criterion))[:160]
            if any(t.source_exam_question_id == eq.id and t.source_criterion == title for t in tasks):
                continue
            detail = (criterion.get("detail") or '；'.join(criterion.get('required_evidence') or [])) if isinstance(criterion, dict) else ""
            frozen_answer = snapshot.get("submitted_answer")
            if isinstance(frozen_answer, dict):
                excerpt = frozen_answer.get("text_answer") or frozen_answer.get("transcript") or ""
            else:
                excerpt = (evidence.meta or {}).get("answer_excerpt") or answer.text_answer or ""
            score, reason = criterion_observation(criterion, feedback)
            observation = {
                "exam_id": exam.id, "exam_question_id": eq.id, "question_id": eq.question_id,
                "evidence_id": evidence.id, "evidence_ref": evidence.short_code,
                "question_title": snapshot.get("title") or eq.question.title,
                "criterion": title, "criterion_detail": detail,
                "criterion_id":criterion.get('criterion_id') if isinstance(criterion,dict) else None,
                "rubric_version":rubric.get('rubric_version','legacy-unversioned'),
                "answer_revision_id":snapshot.get('answer_revision_id'),
                "criterion_result": score,
                "answer_excerpt": excerpt[:2000],
                "reasoning": reason,
                "points": answer.points, "max_points": answer.max_points,
                "judge_version": answer.judge_version,
                "scope_note": "这是本题的表现观察，不代表整个能力域等级。",
            }
            task = LearningTask(
                workspace_id=workspace_id, skill_id=evidence.skill_id,
                title=f"补强：{title}", kind="UNDERSTAND", status="PENDING",
                source_exam_id=exam.id, source_exam_question_id=eq.id, source_evidence_id=evidence.id,
                source_criterion=title, gap_type=gap_type, why_ref=evidence.short_code,
                why=f"第 {eq.order_no} 题未满足「{point_title(criterion)}」。{reason}",
                acceptance=f"用自己的话解释「{title}」，给一个可验证的实例；再独立回答一道新题。{detail}",
                est_minutes=25, content={"observation": observation, "steps": [
                    f"对照自己的原回答，定位「{title}」的缺失。", f"解释并练习：{detail or title}。",
                    "保存笔记或实践产物；学习完成后独立回答新题。",
                ]},
            )
            session.add(task)
            tasks.append(task)
        if len(tasks) >= limit:
            break
    await session.flush()
    # The goal links to the same scored observation; it creates no new grade or
    # mastery evidence. Keep existing task IDs and user progress intact.
    from app.domains.learning.feedback import ensure_goals_batch
    from app.models import Workspace
    workspace = await session.get(Workspace, workspace_id)
    if tasks and workspace is not None:
        ev_by_id = {ev.id: ev for ev in evidence_by_code.values()}
        eq_by_id = {eq.id: eq for eq in scored_eqs}
        for task, _goal, error in await ensure_goals_batch(
            session, workspace, tasks, evidence_by_id=ev_by_id, exam=exam, eq_by_id=eq_by_id
        ):
            if error is not None:
                if error.status_code != 409:
                    raise error
                # Older observations can remain readable without manufacturing a
                # versioned goal. Preparation explicitly requires source review.
                task.content = {
                    **(task.content or {}),
                    'goal_binding_status': 'NEEDS_REVIEW',
                    'goal_binding_reason': str(error.detail),
                }
    return tasks
