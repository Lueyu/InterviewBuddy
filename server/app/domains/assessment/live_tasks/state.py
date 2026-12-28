"""AI Live 组卷后台任务并发控制、分批规划、增量 JSON 扫描器与检查点广播状态机。"""
from __future__ import annotations
import asyncio
import datetime as dt
import json
from contextlib import suppress
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import resolve_pack_id_for_workspace
from app.platform.errors import StructuredHttpError
from app.platform.runtime.product_boundary import require_new_pack
from app import db as app_db
from app.platform.i18n.core import request_language
from app.models.background_task import BackgroundTask
from app.models.exam import Exam
from app.models.workspace import Workspace
from app.ai.telemetry.http_middleware import current_correlation_id
from app.domains.assessment.exams import (
    InterviewExamConfig,
    QuestionFormat,
    localized,
    require_exam_pack_capabilities,
    resolve_live_exam_llm_config,
)


async def _lazy_run_live_exam_task(*args: Any, **kwargs: Any) -> None:
    from app.domains.assessment.live_tasks.runner import _run_live_exam_task
    await _run_live_exam_task(*args, **kwargs)

MAX_CONCURRENT_LIVE_EXAM_TASKS = 3
MAX_AUTO_RECOVERY_ROUNDS = 5
BATCH_SIZE = 4
MAX_THINKING_ENTRIES = 160

_HARD_NO_BANK_FALLBACK_CODES = frozenset({
    "AI_LIVE_LLM_UNCONFIGURED",
    "LLM_NOT_CONFIGURED",
    "LLM_AUTH_INVALID",
    "LLM_INSUFFICIENT_BALANCE",
    "LLM_MODEL_NOT_FOUND",
    "DAILY_BUDGET_EXHAUSTED",
    "DAILY_BUDGET_REQUIRED",
    "MODEL_OUTBOUND_POLICY",
    "OUTBOUND_HTTP_NOT_ALLOWED",
    "OUTBOUND_PRIVATE_IP_BLOCKED",
    "OUTBOUND_INVALID_URL",
    "RECOVERY_QUARANTINED",
    "BILLING_CONFIGURATION",
    "BILLING_SCOPE_REQUIRED",
    "OUTPUT_LIMIT_REQUIRED",
})

FORMAT_LABELS_ZH: dict[str, str] = {
    "single_choice": "单选题",
    "multi_choice": "多选题",
    "fill_blank": "填空题",
    "spot_bug": "代码排错",
    "open": "简答题",
    "code": "编码题",
    "case_proposal": "案例方案",
}
FORMAT_LABELS_EN: dict[str, str] = {
    "single_choice": "Single choice",
    "multi_choice": "Multi choice",
    "fill_blank": "Fill blank",
    "spot_bug": "Spot bug",
    "open": "Open",
    "code": "Code",
    "case_proposal": "Case proposal",
}

_ACTIVE_TASKS: dict[str, asyncio.Task[Any]] = {}
_SUBSCRIBERS: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}


def dynamic_timeout_seconds(target_count: int) -> int:
    """90 seconds per question, minimum 180s."""
    return max(180, int(target_count) * 90)


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _format_label(fmt: str, english: bool) -> str:
    table = FORMAT_LABELS_EN if english else FORMAT_LABELS_ZH
    return table.get(fmt, fmt)


def _mix_summary(mix: dict[str, int], english: bool) -> str:
    sep = ", " if english else " · "
    parts = [f"{_format_label(fmt, english)} {qty}" for fmt, qty in mix.items() if qty > 0]
    return sep.join(parts)


def plan_batches(mix: dict[QuestionFormat, int], batch_size: int = BATCH_SIZE) -> list[dict[QuestionFormat, int]]:
    """Split a target format mix into bounded batches (<= batch_size questions each)."""
    remaining: dict[QuestionFormat, int] = {k: v for k, v in mix.items() if v > 0}
    batches: list[dict[QuestionFormat, int]] = []
    while any(v > 0 for v in remaining.values()):
        batch: dict[QuestionFormat, int] = {}
        budget = max(1, batch_size)
        for fmt in list(remaining.keys()):
            qty = remaining[fmt]
            if qty <= 0 or budget <= 0:
                continue
            take = min(qty, budget)
            batch[fmt] = take
            remaining[fmt] = qty - take
            budget -= take
        if batch:
            batches.append(batch)
    return batches


class _IncrementalQuestionScanner:
    """Incremental JSON scanner extracting completed objects inside the `"questions": [...]` array."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_array = False
        self._array_pos = 0
        self._in_str = False
        self._escape = False
        self._obj_depth = 0
        self._obj_start = -1
        self._scan_pos = 0
        self.found_count = 0

    def feed(self, chunk: str) -> list[dict[str, Any]]:
        if not chunk:
            return []
        self._buf += chunk
        found: list[dict[str, Any]] = []

        if not self._in_array:
            key_idx = self._buf.find('"questions"')
            if key_idx < 0:
                return []
            bracket_idx = self._buf.find("[", key_idx + len('"questions"'))
            if bracket_idx < 0:
                return []
            self._in_array = True
            self._scan_pos = bracket_idx + 1

        n = len(self._buf)
        i = self._scan_pos
        while i < n:
            ch = self._buf[i]
            if self._in_str:
                if self._escape:
                    self._escape = False
                elif ch == "\\":
                    self._escape = True
                elif ch == '"':
                    self._in_str = False
            else:
                if ch == '"':
                    self._in_str = True
                elif ch == "{":
                    if self._obj_depth == 0:
                        self._obj_start = i
                    self._obj_depth += 1
                elif ch == "}":
                    if self._obj_depth > 0:
                        self._obj_depth -= 1
                        if self._obj_depth == 0 and self._obj_start >= 0:
                            raw_obj = self._buf[self._obj_start : i + 1]
                            self._obj_start = -1
                            try:
                                parsed = json.loads(raw_obj)
                                if isinstance(parsed, dict):
                                    self.found_count += 1
                                    found.append(parsed)
                            except Exception:
                                pass
                elif ch == "]" and self._obj_depth == 0:
                    self._scan_pos = i + 1
                    break
            i += 1
        self._scan_pos = i
        return found


def _default_stages(english: bool, total: int) -> list[dict[str, Any]]:
    return [
        {
            "key": "preparing",
            "label": "Load context & model" if english else "读取岗位与模型配置",
            "status": "running",
            "detail": "",
            "duration_ms": None,
        },
        {
            "key": "planning",
            "label": f"Plan mix ({total} Q)" if english else f"规划题型配比（{total} 题）",
            "status": "pending",
            "detail": "",
            "duration_ms": None,
        },
        {
            "key": "generating",
            "label": "Stream & validate items" if english else "流式生成与严格校验",
            "status": "pending",
            "detail": "",
            "duration_ms": None,
        },
        {
            "key": "repairing",
            "label": "Auto-fill / replace invalid" if english else "自动补齐失败题",
            "status": "pending",
            "detail": "",
            "duration_ms": None,
        },
        {
            "key": "persisting",
            "label": "Save paper & notify" if english else "写入试卷并推送通知",
            "status": "pending",
            "detail": "",
            "duration_ms": None,
        },
    ]


def _publish(task_id: str, event_type: str, payload: dict[str, Any]) -> None:
    queues = list(_SUBSCRIBERS.get(task_id) or ())
    if not queues:
        return
    msg = {"event": event_type, "data": payload}
    for q in queues:
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            with suppress(asyncio.QueueEmpty):
                q.get_nowait()
            with suppress(asyncio.QueueFull):
                q.put_nowait(msg)


def _elapsed_ms_for(row: BackgroundTask) -> int:
    start = row.started_at or row.created_at
    if not start:
        return 0
    end = row.finished_at or _utc_now()
    return max(0, int((end - start).total_seconds() * 1000))


def serialize_background_task(row: BackgroundTask) -> dict[str, Any]:
    active = row.status in (BackgroundTask.STATUS_QUEUED, BackgroundTask.STATUS_RUNNING)
    can_retry = row.kind == BackgroundTask.KIND_AI_LIVE_EXAM and row.status in (
        BackgroundTask.STATUS_FAILED, BackgroundTask.STATUS_CANCELLED
    )
    stages = list(row.stages_json or [])
    log = list(row.thinking_log or [])
    if row.kind == "import_interview_notes":
        # Normalize historical rows to the same stage contract as the task drawer.
        terminal = row.status in (BackgroundTask.STATUS_CANCELLED, BackgroundTask.STATUS_FAILED)
        stages = [
            {**st, "status": "done" if st.get("status") == "completed" else
             row.status if terminal and st.get("status") == "running" else st.get("status", "pending")}
            for st in stages if isinstance(st, dict)
        ]
    if row.kind == BackgroundTask.KIND_AI_LIVE_EXAM:
        # Older rows contain free-form model reasoning, question titles and unvalidated values.
        # Serve only known safe entries. Do not mutate the underlying historical snapshots.
        log = [
            {"ts_ms": entry.get("ts_ms", 0), "kind": entry["kind"], "text": entry.get("text", "")}
            for entry in log
            if isinstance(entry, dict) and (
                entry.get("kind") in ("plan", "repair", "cancelled")
                or (entry.get("progress_only") is True and entry.get("kind") in
                    ("stream", "validate", "persist", "done", "error"))
            )
        ]
        stages = [
            {**stage, "detail": ""} if stage.get("key") == "persisting" else stage
            for stage in stages if isinstance(stage, dict)
        ]
    if row.kind == "import_interview_notes" and row.status == BackgroundTask.STATUS_COMPLETED:
        result_url = "/library/notes"
    else:
        result_url = f"/exam/{row.result_exam_id}" if row.result_exam_id else None
    return {
        "id": row.id,
        "source": "background_task",
        "kind": row.kind,
        "status": row.status,
        "title": row.title,
        "stage": row.stage,
        "progress_pct": int(row.progress_pct or 0),
        "target_count": int(row.target_count or 0),
        "completed_count": int(row.completed_count or 0),
        "retry_round": int(row.retry_round or 0),
        "max_retry_rounds": int(row.max_retry_rounds or MAX_AUTO_RECOVERY_ROUNDS),
        "timeout_seconds": int(row.timeout_seconds or 300),
        "elapsed_ms": _elapsed_ms_for(row),
        "model_name": row.model_name,
        "origin_session_id": row.origin_session_id,
        "result_exam_id": row.result_exam_id,
        "result_url": result_url,
        "stages": stages,
        "thinking_log": log,
        "error_detail": row.error_detail,
        "can_cancel": active,
        "can_retry": can_retry,
        "can_fallback_bank": row.kind == BackgroundTask.KIND_AI_LIVE_EXAM and row.status == BackgroundTask.STATUS_FAILED,
        "config": dict(row.config_json or {}),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


async def count_active_live_exam_tasks(session: AsyncSession, workspace_id: int) -> int:
    count = await session.scalar(
        select(func.count(BackgroundTask.id)).where(
            BackgroundTask.workspace_id == workspace_id,
            BackgroundTask.kind == BackgroundTask.KIND_AI_LIVE_EXAM,
            BackgroundTask.status.in_((BackgroundTask.STATUS_QUEUED, BackgroundTask.STATUS_RUNNING)),
        )
    )
    return int(count or 0)


async def create_live_exam_task(
    session: AsyncSession,
    ws: Workspace,
    *,
    config: InterviewExamConfig,
    question_count: int,
    duration_minutes: int | None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Validate prerequisites & concurrency limit (<=3), persist task row, and spawn background runner."""
    lang = request_language()
    english = lang == "en"
    require_new_pack(resolve_pack_id_for_workspace(ws))
    require_exam_pack_capabilities(ws, config=config)

    if config.source != "ai_live":
        raise HTTPException(422, "Async task endpoint requires interview_agent.source='ai_live'.")
    from app.domains.assessment.exams.note_mastery import prepare_note_bound_exam_config
    req_dur = duration_minutes if duration_minutes is not None else (config.duration_minutes if config.duration_minutes is not None else 20)
    config, _, duration_minutes = await prepare_note_bound_exam_config(session, ws.id, config, fallback_count=question_count, requested_duration=req_dur)
    if config.origin_session_id is not None:
        from app.domains.study.practice import owned_session
        await owned_session(session, ws.id, config.origin_session_id)

    cfg = await resolve_live_exam_llm_config(ws.id)
    if cfg.get("source") == "none" or not all(cfg.get(k) for k in ("provider", "base_url", "model", "api_key")):
        raise StructuredHttpError("AI_LIVE_LLM_UNCONFIGURED")

    mix = config.target_mix(question_count)
    total = sum(mix.values())
    timeout_sec = dynamic_timeout_seconds(total)
    topic_label = config.topic.strip() or (config.skill_key or "").strip() or ("AI Engineering" if english else "综合能力")
    title = (
        f"AI Live Exam · {topic_label} ({total} Q)"
        if english
        else f"AI 实时出卷 · {topic_label}（{total} 题）"
    )[:200]

    task_id = f"task_{uuid4().hex[:16]}"
    config_payload = {
        "kind": Exam.KIND_BANK,
        "question_count": total,
        "duration_minutes": duration_minutes or config.duration_minutes or 20,
        "idempotency_key": idempotency_key,
        "interview_agent": {
            **config.model_dump(),
            "source": "ai_live",
            "question_mix": dict(mix),
            "duration_minutes": duration_minutes or config.duration_minutes or 20,
        },
        "lang": lang,
    }
    # Serialize deduplication and capacity on the same workspace lock. No model calls inside.
    await session.execute(select(Workspace.id).where(Workspace.id == ws.id).with_for_update())
    if idempotency_key:
        previous = await session.scalar(
            select(BackgroundTask).where(
                BackgroundTask.workspace_id == ws.id,
                BackgroundTask.kind == BackgroundTask.KIND_AI_LIVE_EXAM,
                BackgroundTask.config_json["idempotency_key"].as_string() == idempotency_key,
            ).order_by(BackgroundTask.created_at.desc()).limit(1)
        )
        if previous is not None:
            if previous.config_json.get("interview_agent") != config_payload["interview_agent"]:
                raise HTTPException(409, localized("本次重试的组卷设置已改变。", "This retry has different paper settings."))
            return serialize_background_task(previous)
        if await session.scalar(select(Exam.id).where(
            Exam.workspace_id == ws.id, Exam.idempotency_key == idempotency_key,
        )) is not None:
            raise HTTPException(409, localized("试卷已生成，请从最近的考核中打开。", "Open the existing paper in recent exams."))
    active_count = await count_active_live_exam_tasks(session, ws.id)
    if active_count >= MAX_CONCURRENT_LIVE_EXAM_TASKS:
        raise StructuredHttpError(
            "TASK_CONCURRENCY_LIMIT",
            context={"active_count": active_count, "max_concurrent": MAX_CONCURRENT_LIVE_EXAM_TASKS},
        )
    now = _utc_now()
    row = BackgroundTask(
        id=task_id,
        workspace_id=ws.id,
        kind=BackgroundTask.KIND_AI_LIVE_EXAM,
        status=BackgroundTask.STATUS_QUEUED,
        title=title,
        origin_session_id=config.origin_session_id,
        target_count=total,
        completed_count=0,
        retry_round=0,
        max_retry_rounds=MAX_AUTO_RECOVERY_ROUNDS,
        timeout_seconds=timeout_sec,
        stage="preparing",
        progress_pct=4,
        model_name=str(cfg.get("model") or "")[:120] or None,
        config_json=config_payload,
        stages_json=_default_stages(english, total),
        thinking_log=[],
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)

    serialized = serialize_background_task(row)
    _spawn_task_runner(task_id, ws.id, config_payload, lang, current_correlation_id())
    return serialized


def _spawn_task_runner(
    task_id: str,
    workspace_id: int,
    config_payload: dict[str, Any],
    lang: str,
    correlation_id: str | None,
) -> asyncio.Task[Any]:
    runner = asyncio.create_task(
        _lazy_run_live_exam_task(task_id, workspace_id, config_payload, lang, correlation_id),
        name=f"live-exam-{task_id}",
    )
    _ACTIVE_TASKS[task_id] = runner

    def _cleanup(_fut: asyncio.Task[Any]) -> None:
        if _ACTIVE_TASKS.get(task_id) is runner:
            _ACTIVE_TASKS.pop(task_id, None)

    runner.add_done_callback(_cleanup)
    return runner


async def _checkpoint(
    task_id: str,
    *,
    status: str | None = None,
    stage: str | None = None,
    progress_pct: int | None = None,
    completed_count: int | None = None,
    retry_round: int | None = None,
    model_name: str | None = None,
    stages: list[dict[str, Any]] | None = None,
    thinking_log: list[dict[str, Any]] | None = None,
    result_exam_id: int | None = None,
    error_detail: dict[str, Any] | None = None,
    started_at: dt.datetime | None = None,
    finished_at: dt.datetime | None = None,
    event_type: str = "progress",
) -> dict[str, Any] | None:
    """Persist task state in a short-lived transaction and broadcast to live SSE subscribers."""
    async with app_db.SessionLocal() as db:
        row = await db.scalar(select(BackgroundTask).where(BackgroundTask.id == task_id).with_for_update())
        if row is None:
            return None
        # Do not overwrite a user cancellation with progress updates.
        if row.status == BackgroundTask.STATUS_CANCELLED and status != BackgroundTask.STATUS_CANCELLED:
            return serialize_background_task(row)
        if status is not None:
            row.status = status
        if stage is not None:
            row.stage = stage
        if progress_pct is not None:
            row.progress_pct = max(0, min(100, int(progress_pct)))
        if completed_count is not None:
            row.completed_count = int(completed_count)
        if retry_round is not None:
            row.retry_round = int(retry_round)
        if model_name is not None:
            row.model_name = model_name[:120]
        if stages is not None:
            row.stages_json = stages
        if thinking_log is not None:
            row.thinking_log = thinking_log[-MAX_THINKING_ENTRIES:]
        if result_exam_id is not None:
            row.result_exam_id = result_exam_id
        if error_detail is not None:
            row.error_detail = error_detail
        if started_at is not None and row.started_at is None:
            row.started_at = started_at
        if finished_at is not None:
            row.finished_at = finished_at
        row.updated_at = _utc_now()
        await db.commit()
        await db.refresh(row)
        snap = serialize_background_task(row)
    _publish(task_id, event_type, snap)
    return snap


def _mark_stage(
    stages: list[dict[str, Any]],
    key: str,
    status: str,
    *,
    detail: str | None = None,
    duration_ms: int | None = None,
) -> list[dict[str, Any]]:
    updated: list[dict[str, Any]] = []
    for item in stages:
        copy_item = dict(item)
        if copy_item["key"] == key:
            copy_item["status"] = status
            if detail is not None:
                copy_item["detail"] = detail
            if duration_ms is not None:
                copy_item["duration_ms"] = duration_ms
        updated.append(copy_item)
    return updated


def _map_status(raw: str) -> str:
    low = (raw or "").strip().lower()
    if low in {"queued", "pending"}:
        return "queued"
    if low in {"running", "scoring", "generating", "synthesizing", "analyzing", "in_progress"}:
        return "running"
    if low in {"completed", "complete", "done", "ready", "scored"}:
        return "completed"
    if low in {"cancelled", "canceled", "aborted"}:
        return "cancelled"
    return "failed"


