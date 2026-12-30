"""伴学回合并发准入控制与生命周期事件（W2-B 零关键词正则门控）。"""
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import JSONB

from app.config import get_settings
from app.models.study_chat import StudyMessage, StudySession
from app.platform.i18n.core import request_language
from app.platform.runtime.runtime_probes import record_concurrency_event, record_study_active_peak


async def admit_generation(session, workspace_id, *, is_eval: bool = False, exclude_message_id: int | None = None):
    """Caller holds the Workspace row lock until its turn is committed."""
    settings = get_settings()
    await session.execute(select(func.pg_advisory_xact_lock(20261128, 1101)))
    active_preds = [
        StudyMessage.role == "assistant",
        StudyMessage.status == "generating",
        StudyMessage.expires_at > func.clock_timestamp(),
    ]
    if exclude_message_id is not None:
        active_preds.append(StudyMessage.id != int(exclude_message_id))
    active = select(StudySession.workspace_id).join(
        StudyMessage, StudyMessage.session_id == StudySession.id,
    ).where(*active_preds).subquery()
    total, workspace = (await session.execute(select(
        func.count(), func.count().filter(active.c.workspace_id == workspace_id),
    ).select_from(active))).one()
    ws_limit = settings.study_generation_eval_workspace_limit if is_eval else settings.study_generation_workspace_limit
    global_limit = settings.study_generation_eval_global_limit if is_eval else settings.study_generation_global_limit
    if workspace >= ws_limit or total >= global_limit:
        if not is_eval:
            record_concurrency_event("study_capacity_429")
        detail = (
            "学习回复正在生成，请稍后重试。"
            if request_language() == "zh-CN"
            else "Study generation capacity is full. Retry shortly."
        )
        raise HTTPException(429, detail, headers={"Retry-After": "2"})
    if not is_eval:
        record_study_active_peak(int(total) + 1)
    return {
        "workspace_id": workspace_id,
        "workspace_limit": ws_limit,
        "global_accepted_limit": global_limit,
    }


def generation_event(trace, event, attempt):
    trace["lifecycle"] = [*(trace.get("lifecycle") or [])[-31:], {
        "event": event, "attempt": attempt, "at": datetime.now(timezone.utc).isoformat(),
    }]


def interrupted_coach(event):
    trace = func.coalesce(StudyMessage.coach["trace"], literal({}, type_=JSONB))
    events = func.coalesce(StudyMessage.coach["trace"]["lifecycle"], literal([], type_=JSONB))
    terminal = func.jsonb_build_object(
        "stage", "interrupted", "error_kind", event, "lifecycle",
        events.op("||")(func.jsonb_build_array(func.jsonb_build_object(
            "event", event, "attempt", StudyMessage.attempt, "at", func.clock_timestamp(),
        ))),
    )
    return StudyMessage.coach.op("||")(func.jsonb_build_object("trace", trace.op("||")(terminal)))


__all__ = [
    "admit_generation",
    "generation_event",
    "interrupted_coach",
]
