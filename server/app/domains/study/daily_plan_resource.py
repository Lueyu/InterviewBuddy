"""ResourceKind (`daily_plan`) and extra `plan_task` ops (`reschedule`, `delete`) for STUDY_PLUGIN."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, ResourceKind
from app.ai.harness.tools.generic.search_links import (
    build_plan_item_url,
    build_srs_card_url,
)
from app.ai.telemetry.diagnostics import redact_sensitive_payload
from app.domains.learning.daily_plan import DEFAULT_CAPACITY, PREFERENCE_KEY
from app.domains.learning.personal_daily_plan import (
    DEFAULT_DEADLINE,
    LOCAL_TIME,
    build_plan,
    load_plan_items,
)
from app.domains.learning.twin_dashboard import build_due_retests, build_sprint_timeline
from app.models import Exam, LearningGoal, LearningTask, Skill, StudyCard, StudyNote, Workspace

_CORRUPTED_AUDIT_MARKERS = ("[REDACTED]", "[TRUNCATED_AT_64KB]")


def _has_corrupted_marker(val: Any) -> bool:
    if isinstance(val, str):
        return any(m in val for m in _CORRUPTED_AUDIT_MARKERS)
    if isinstance(val, dict):
        return any(_has_corrupted_marker(v) for v in val.values())
    if isinstance(val, list):
        return any(_has_corrupted_marker(v) for v in val)
    return False


def _audit_roundtrip_safe(payload: dict[str, Any]) -> bool:
    return redact_sensitive_payload(payload, max_str_bytes=4096) == payload


def _ctx_ws(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _normalize_item_kind(item: dict[str, Any]) -> str:
    source = str(item.get("source") or "")
    key = str(item.get("key") or "")
    title = str(item.get("title") or "")
    if source == "retest":
        return "retest"
    if source == "sprint" or "模拟面试" in title:
        return "mock"
    if key.endswith(":practice"):
        return "practice"
    if key.endswith(":review"):
        return "review"
    if key.endswith(":explain"):
        return "understand"
    return source or "task"


def _parse_iso_date(raw: Any, default: date) -> date:
    if isinstance(raw, str) and raw.strip():
        s = raw.strip().lower()
        if s == "today":
            return default
        try:
            return date.fromisoformat(s)
        except ValueError:
            return default
    return default


def _load_plan_state(ws: Workspace, today: date) -> dict[str, Any]:
    saved = (ws.preferences or {}).get(PREFERENCE_KEY)
    if isinstance(saved, dict) and saved:
        return dict(saved)
    return {
        "start_date": today.isoformat(),
        "deadline": max(today, DEFAULT_DEADLINE).isoformat(),
        "daily_minutes": DEFAULT_CAPACITY,
    }


async def _load_due_srs_summary(session: AsyncSession, ws_id: int, now_utc: datetime) -> dict[str, Any]:
    due_total = int(
        (
            await session.scalar(
                select(func.count(StudyCard.id)).where(
                    StudyCard.workspace_id == ws_id,
                    StudyCard.status == "ACTIVE",
                    StudyCard.next_review_at.is_not(None),
                    StudyCard.next_review_at <= now_utc,
                )
            )
        )
        or 0
    )
    grouped_rows = (
        await session.execute(
            select(StudyCard.note_id, StudyNote.title, StudyNote.topic_id, func.count(StudyCard.id))
            .join(StudyNote, StudyNote.id == StudyCard.note_id)
            .where(
                StudyCard.workspace_id == ws_id,
                StudyCard.status == "ACTIVE",
                StudyCard.next_review_at.is_not(None),
                StudyCard.next_review_at <= now_utc,
            )
            .group_by(StudyCard.note_id, StudyNote.title, StudyNote.topic_id)
            .order_by(func.count(StudyCard.id).desc(), StudyCard.note_id.asc())
            .limit(12)
        )
    ).all()
    by_topic = [
        {
            "note_id": int(nid),
            "note_title": str(ntitle),
            "topic_id": topic_id,
            "due_count": int(cnt),
            "url": build_srs_card_url(nid, srs_filter="due"),
        }
        for nid, ntitle, topic_id, cnt in grouped_rows
    ]
    return {"total": due_total, "by_topic": by_topic}


async def _load_recommended_lessons(
    session: AsyncSession,
    ws_id: int,
    due_by_topic: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    due_note_ids = [int(x["note_id"]) for x in due_by_topic[:5]]
    due_counts = {int(x["note_id"]): int(x["due_count"]) for x in due_by_topic}
    by_id: dict[int, tuple[int, str, str | None, str]] = {}
    if due_note_ids:
        due_rows = (
            await session.execute(
                select(StudyNote.id, StudyNote.title, StudyNote.topic_id, StudyNote.mastery_status).where(
                    StudyNote.workspace_id == ws_id,
                    StudyNote.id.in_(due_note_ids),
                    StudyNote.current_version_id.is_not(None),
                    StudyNote.mastery_status != "MASTERED",
                )
            )
        ).all()
        for r in due_rows:
            by_id[int(r[0])] = (int(r[0]), str(r[1]), r[2], str(r[3]))
    extra_rows = (
        await session.execute(
            select(StudyNote.id, StudyNote.title, StudyNote.topic_id, StudyNote.mastery_status)
            .where(
                StudyNote.workspace_id == ws_id,
                StudyNote.kind == "curriculum",
                StudyNote.current_version_id.is_not(None),
                StudyNote.mastery_status != "MASTERED",
            )
            .order_by(StudyNote.order_no.asc().nulls_last(), StudyNote.id.asc())
            .limit(20)
        )
    ).all()
    for r in extra_rows:
        by_id.setdefault(int(r[0]), (int(r[0]), str(r[1]), r[2], str(r[3])))
    ranked = sorted(
        by_id.values(),
        key=lambda r: (
            0 if r[3] == "IN_PROGRESS" else 1,
            0 if r[0] in due_note_ids else 1,
            -due_counts.get(r[0], 0),
            r[0],
        ),
    )
    return [
        {
            "note_id": nid,
            "title": title,
            "topic_id": topic_id,
            "mastery_status": mastery,
            "due_srs_count": due_counts.get(nid, 0),
            "url": build_plan_item_url("lesson", note_id=nid),
        }
        for nid, title, topic_id, mastery in ranked[:5]
    ]


class DailyPlanDayModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str
    is_today: bool
    minutes: int
    capacity_minutes: int
    items: list[dict[str, Any]] = Field(default_factory=list)


async def list_daily_plan_res(
    session: AsyncSession,
    ctx: Any,
    filters: dict[str, Any] | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Read-only unified daily learning plan (saved tasks, sprint, curriculum, due retests & due SRS)."""
    del limit
    ws_id = _ctx_ws(ctx)
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        return {"items": [], "total": 0}
    f = filters or {}
    now_utc = datetime.now(timezone.utc)
    today = datetime.now(LOCAL_TIME).date()
    ref_date = _parse_iso_date(f.get("date"), today)
    raw_days = f.get("days", 7)
    try:
        window_days = max(1, min(30, int(raw_days)))
    except (TypeError, ValueError):
        window_days = 7

    state = _load_plan_state(ws, today)
    plan_items = await load_plan_items(session, ws_id)
    # Pure in-memory read — never mutate ws.preferences or commit inside query_resources.
    plan = build_plan(state, today, plan_items, reschedule=False, capture_baseline=False)
    due_retests = await build_due_retests(session, ws_id, today=ref_date)
    due_retests_out = [
        {**rt, "url": build_plan_item_url("retest", task_id=rt.get("task_id"))}
        for rt in due_retests
    ]
    due_srs = await _load_due_srs_summary(session, ws_id, now_utc)
    recommended_lessons = await _load_recommended_lessons(session, ws_id, due_srs["by_topic"])
    sprint_timeline = build_sprint_timeline(ws, today=ref_date, plan=plan, due_retests=due_retests)

    start_iso = ref_date.isoformat()
    end_iso = (ref_date + timedelta(days=window_days - 1)).isoformat()
    today_iso = today.isoformat()

    day_rows: list[dict[str, Any]] = []
    for d in plan["days"]:
        d_iso = str(d["date"])
        items_raw = d.get("items") or []
        if not (start_iso <= d_iso <= end_iso):
            continue
        formatted_items = [
            {
                "key": it["key"],
                "title": it["title"],
                "kind": _normalize_item_kind(it),
                "source": it.get("source"),
                "stage": it.get("stage") or "",
                "minutes": int(it.get("minutes") or 25),
                "status": it.get("status"),
                "task_id": it.get("task_id"),
                "criteria": it.get("criteria") or "",
                "url": build_plan_item_url(
                    _normalize_item_kind(it),
                    key=str(it.get("key") or ""),
                    task_id=it.get("task_id"),
                ),
            }
            for it in items_raw
        ]
        day_rows.append(
            {
                "date": d_iso,
                "is_today": d_iso == today_iso,
                "minutes": int(d.get("minutes") or 0),
                "capacity_minutes": int(d.get("capacity_minutes") or state.get("daily_minutes") or DEFAULT_CAPACITY),
                "items": formatted_items,
            }
        )

    progress = plan.get("progress") or {}
    return {
        "items": day_rows,
        "total": len(day_rows),
        "today": today_iso,
        "target_date": start_iso,
        "days_window": window_days,
        "deadline": plan.get("deadline"),
        "daily_minutes": int(plan.get("daily_minutes") or DEFAULT_CAPACITY),
        "overdue_count": int(plan.get("overdue_count") or 0),
        "completed_count": int(progress.get("completed") or plan.get("completed_count") or 0),
        "total_plan_items": int(progress.get("total") or 0),
        "due_retests": due_retests_out,
        "due_srs": due_srs,
        "recommended_lessons": recommended_lessons,
        "sprint_timeline": sprint_timeline,
    }


async def get_daily_plan_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    """Return a single day's unified learning plan by 'today' or 'YYYY-MM-DD'."""
    today = datetime.now(LOCAL_TIME).date()
    raw = str(resource_id or "today").strip()
    if raw.lower() != "today":
        try:
            date.fromisoformat(raw)
        except ValueError:
            return None
    bundle = await list_daily_plan_res(session, ctx, filters={"date": raw, "days": 1})
    days = bundle.get("items") or []
    return {
        "date": raw if raw.lower() != "today" else today.isoformat(),
        "day": days[0] if days else None,
        "due_retests": bundle.get("due_retests") or [],
        "due_srs": bundle.get("due_srs") or {"total": 0, "by_topic": []},
        "recommended_lessons": bundle.get("recommended_lessons") or [],
        "sprint_timeline": bundle.get("sprint_timeline"),
    }


class PlanTaskRescheduleArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: int = Field(gt=0)
    due_date: str | None = Field(default=None, max_length=32)
    delay_days: int | None = Field(default=None, ge=-30, le=180)

    @model_validator(mode="after")
    def _require_target(self) -> PlanTaskRescheduleArgs:
        if self.due_date is None and self.delay_days is None:
            raise ValueError("请提供 due_date（YYYY-MM-DD）或 delay_days（顺延天数）。")
        return self


class PlanTaskDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: int = Field(gt=0)


async def _lock_task(session: AsyncSession, ctx: Any, task_id: int) -> LearningTask | None:
    return await session.scalar(
        select(LearningTask)
        .where(LearningTask.id == task_id, LearningTask.workspace_id == _ctx_ws(ctx))
        .with_for_update(of=LearningTask)
        .execution_options(populate_existing=True)
    )


async def _unchanged_task(
    session: AsyncSession,
    ctx: Any,
    before: dict[str, Any],
    expected: dict[str, Any] | None,
) -> LearningTask:
    tid = before.get("task_id")
    row = await _lock_task(session, ctx, tid) if type(tid) is int else None
    if row is None:
        raise HTTPException(404, "找不到该学习任务，无法撤销。")
    if not expected or _has_corrupted_marker(before) or _has_corrupted_marker(expected) or row.audit_snapshot() != expected:
        raise HTTPException(409, "任务已有其他更改或快照不完整，请先撤销后续操作或查看最新计划。")
    return row


async def reschedule_plan_task_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, PlanTaskRescheduleArgs) else PlanTaskRescheduleArgs.model_validate(params)
    row = await _lock_task(session, ctx, args.task_id)
    if row is None:
        raise ValueError("未找到该学习任务，请刷新计划再试。")
    before = row.audit_snapshot()
    before["task_id"] = before.pop("id")
    today = datetime.now(LOCAL_TIME).date()
    if args.due_date is not None:
        try:
            new_due = date.fromisoformat(args.due_date.strip())
        except ValueError as exc:
            raise ValueError("due_date 格式须为 YYYY-MM-DD。") from exc
    else:
        base_dt = row.due_date or today
        new_due = base_dt + timedelta(days=int(args.delay_days or 0))
    row.due_date = new_due
    await session.flush()
    return {
        "ok": True,
        "summary": f"已调整学习任务「{row.title}」截止日期为 {new_due.isoformat()}",
        "target_ref": f"plan_task:{row.id}",
        "before": before,
        "after": row.audit_snapshot(),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_reschedule_plan_task(
    session: AsyncSession,
    ctx: Any,
    before: dict[str, Any],
    *,
    expected_after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row = await _unchanged_task(session, ctx, before, expected_after)
    if "due_date" not in before:
        raise HTTPException(409, "缺少原截止日期记录，无法安全撤销。")
    row.due_date = date.fromisoformat(before["due_date"]) if before["due_date"] else None
    await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def delete_plan_task_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, PlanTaskDeleteArgs) else PlanTaskDeleteArgs.model_validate(params)
    row = await _lock_task(session, ctx, args.task_id)
    if row is None:
        raise ValueError("未找到该学习任务，请刷新计划再试。")
    if (
        await session.scalar(select(LearningTask.id).where(LearningTask.retest_of == row.id).limit(1))
        or await session.scalar(select(Exam.id).where(Exam.retest_task_id == row.id).limit(1))
        or await session.scalar(select(LearningGoal.id).where(LearningGoal.source_task_id == row.id).limit(1))
    ):
        raise ValueError("该任务已关联复测记录、学习目标或考试场次，不能删除。")
    before = {
        "task_id": int(row.id),
        "skill_id": row.skill_id,
        "title": row.title,
        "kind": row.kind,
        "status": row.status,
        "why": row.why,
        "est_minutes": row.est_minutes,
        "due_date": row.due_date.isoformat() if row.due_date else None,
        "acceptance": row.acceptance,
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        "source_exam_id": row.source_exam_id,
        "source_exam_question_id": row.source_exam_question_id,
        "source_evidence_id": row.source_evidence_id,
        "source_criterion": row.source_criterion,
        "gap_type": row.gap_type,
        "why_ref": row.why_ref,
        "retest_of": row.retest_of,
        "retest_round": row.retest_round,
        "content": row.content if isinstance(row.content, dict) else None,
    }
    snap = row.audit_snapshot()
    await session.delete(row)
    await session.flush()
    return {
        "ok": True,
        "summary": f"已删除学习任务：{snap['title']}",
        "target_ref": f"plan_task:{snap['id']}",
        "before": before,
        "after": {"deleted": True, "id": snap["id"], "title": snap["title"]},
        "undo_supported": _audit_roundtrip_safe(before),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_delete_plan_task(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ctx_ws(ctx)
    tid = before.get("task_id")
    if type(tid) is not int or "title" not in before or _has_corrupted_marker(before):
        raise HTTPException(409, "缺少完整原任务快照（或已被截断/脱敏），无法恢复。")
    if await session.get(LearningTask, tid) is not None:
        raise HTTPException(409, "原任务编号已被占用，无法恢复。")
    if before.get("skill_id") is not None and await session.get(Skill, int(before["skill_id"])) is None:
        raise HTTPException(409, "关联能力域已不存在，无法恢复原任务。")
    if before.get("source_exam_id") is not None and await session.get(Exam, int(before["source_exam_id"])) is None:
        raise HTTPException(409, "关联考试记录已不存在，无法恢复原任务。")
    restored = LearningTask(
        id=tid,
        workspace_id=ws_id,
        skill_id=before.get("skill_id"),
        title=str(before["title"]),
        kind=str(before.get("kind") or LearningTask.KIND_PRACTICE),
        status=str(before.get("status") or LearningTask.STATUS_PENDING),
        why=before.get("why"),
        est_minutes=int(before.get("est_minutes") or 25),
        due_date=date.fromisoformat(before["due_date"]) if before.get("due_date") else None,
        acceptance=before.get("acceptance"),
        completed_at=datetime.fromisoformat(before["completed_at"]) if before.get("completed_at") else None,
        source_exam_id=before.get("source_exam_id"),
        source_exam_question_id=before.get("source_exam_question_id"),
        source_evidence_id=before.get("source_evidence_id"),
        source_criterion=before.get("source_criterion"),
        gap_type=before.get("gap_type"),
        why_ref=before.get("why_ref"),
        retest_of=before.get("retest_of"),
        retest_round=before.get("retest_round") or 0,
        content=before.get("content") if isinstance(before.get("content"), dict) else None,
    )
    session.add(restored)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(409, "原任务关联外键已变更，无法安全恢复。") from exc
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


DAILY_PLAN_RESOURCE_KIND = ResourceKind(
    kind="daily_plan",
    description="统一每日学习日程聚合视图（只读：已保存任务 + 冲刺排期 + 推荐精讲 + 到期复测 + 到期 SRS 闪卡统计）。",
    query_scope="聚合今日及未来 N 天的完整安排（含 saved tasks、sprint、curriculum、due_retests、due_srs 分布）。",
    item_model=DailyPlanDayModel,
    list_handler=list_daily_plan_res,
    get_handler=get_daily_plan_res,
    ops={},
    readonly=True,
)

PLAN_TASK_EXTRA_OPS: dict[str, OpSpec] = {
    "reschedule": OpSpec(
        name="reschedule",
        args_model=PlanTaskRescheduleArgs,
        risk="T1",
        handler=reschedule_plan_task_op,
        undo=undo_reschedule_plan_task,
        description="调整学习任务截止日期或顺延 N 天（T1 可撤销）。",
    ),
    "delete": OpSpec(
        name="delete",
        args_model=PlanTaskDeleteArgs,
        risk="T2",
        handler=delete_plan_task_op,
        undo=undo_delete_plan_task,
        description="删除多余学习任务（T2 审批+可撤销）。",
    ),
}

__all__ = [
    "DAILY_PLAN_RESOURCE_KIND",
    "PLAN_TASK_EXTRA_OPS",
    "DailyPlanDayModel",
    "PlanTaskDeleteArgs",
    "PlanTaskRescheduleArgs",
    "delete_plan_task_op",
    "get_daily_plan_res",
    "list_daily_plan_res",
    "reschedule_plan_task_op",
    "undo_delete_plan_task",
    "undo_reschedule_plan_task",
]
