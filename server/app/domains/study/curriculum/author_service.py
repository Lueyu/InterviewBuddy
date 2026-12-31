"""Unified A2A Curriculum Authoring Task Service (create, list, claim, progress, submit, cancel)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import re
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.eval.curriculum_validator import (
    build_html_task_pack_markdown,
    build_task_pack_markdown,
    sanitize_lesson_for_cloud_policy,
    validate_curriculum_lesson,
    validate_explorable_lesson,
)
from app.ai.packs import pack_allows_capability, require_pack_capability, resolve_pack_id_for_workspace
from app.domains.config_control.cloud_source_policy import get_cloud_source_transfer_setting
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.study.curriculum.author_cloud_runner import (
    schedule_cloud_concept_task,
    schedule_cloud_concept_task_after_commit,
)
from app.domains.study.curriculum.author_edge import (
    dispatch_edge_author_task,
    handle_edge_author_completed_frame,
    handle_edge_author_progress_frame,
    list_available_runners,
)
from app.domains.study.curriculum.author_events import publish_author_task_event, serialize_author_task
from app.domains.study.curriculum.importer import CurriculumLessonIn, import_curriculum_items
from app.domains.study.curriculum.personalization import (
    build_learner_personalization_packet,
    create_stale_memory_proposals,
)
from app.models import Workspace
from app.models.curriculum_author import CurriculumAuthorTask
from app.models.study_notes import StudyCard, StudyNote, StudyNoteVersion

_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_VALID_MODES = frozenset({"create", "update", "concept_cloud"})
_VALID_RUNNER_TYPES = frozenset({"builtin", "cli_adapter", "mcp_pull", "task_pack", "cloud_concept"})


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_writable_workspace(ws: Workspace) -> None:
    if getattr(ws, "is_demo", False) or getattr(ws, "slug", "") == "demo":
        raise HTTPException(403, "演示工作区为只读模式，不允许生成或更新课程精讲。")


def _slugify_key(topic: str) -> str:
    ascii_part = _SLUG_RE.sub("_", (topic or "").lower()).strip("_")[:48]
    if ascii_part and len(ascii_part) >= 3:
        return ascii_part
    return f"lesson_{int(_utcnow().timestamp())}"


async def _load_existing_lesson_dict(
    db: AsyncSession,
    workspace_id: int,
    *,
    note_id: int | None = None,
    external_key: str | None = None,
) -> tuple[StudyNote | None, dict[str, Any] | None]:
    note: StudyNote | None = None
    if note_id is not None:
        note = await db.scalar(select(StudyNote).where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id))
    elif external_key:
        note = await db.scalar(
            select(StudyNote).where(StudyNote.workspace_id == workspace_id, StudyNote.external_key == external_key)
        )
    if note is None:
        return None, None
    ver = await db.get(StudyNoteVersion, note.current_version_id) if note.current_version_id else None
    cards = list(
        (
            await db.scalars(
                select(StudyCard)
                .where(
                    StudyCard.workspace_id == workspace_id,
                    StudyCard.note_id == note.id,
                    StudyCard.status != "DELETED",
                )
                .order_by(StudyCard.id.asc())
            )
        ).all()
    )
    return note, {
        "external_key": note.external_key or f"note_{note.id}",
        "title": ver.title if ver else note.title,
        "domain_id": note.domain_id,
        "topic_id": note.topic_id or note.external_key,
        "order_no": note.order_no,
        "source_repo": note.source_repo,
        "content_format": (getattr(ver, "content_format", "markdown") or "markdown") if ver else "markdown",
        "body_markdown": ver.semantic_body if ver else "",
        "cards": [
            {
                "external_card_key": c.external_card_key or f"card_{c.id}",
                "question": c.question,
                "answer": c.answer,
                "knowledge_point": c.knowledge_point,
                "card_kind": c.card_kind,
                "requires_dimensions": list(c.requires_dimensions or []),
            }
            for c in cards
        ],
    }


async def create_author_task(
    db: AsyncSession,
    ws: Workspace,
    *,
    mode: Literal["create", "update", "concept_cloud"] = "create",
    content_format: Literal["markdown", "html_explorable"] | None = None,
    topic: str = "",
    external_key: str | None = None,
    note_id: int | None = None,
    session_id: int | None = None,
    project_id: int | None = None,
    domain_id: str | None = None,
    topic_id: str | None = None,
    order_no: int | None = None,
    source_repo: str | None = None,
    focus_paths: list[str] | None = None,
    user_instructions: str = "",
    runner_type: str = "builtin",
    runner_id: str = "builtin",
    is_owner: bool = False,
    auto_dispatch: bool = True,
    commit: bool = True,
) -> dict[str, Any]:
    """Create and dispatch an A2A CurriculumAuthorTask with 4-layer personalization & fail-closed guards."""
    _ensure_writable_workspace(ws)
    if mode not in _VALID_MODES:
        raise HTTPException(422, f"Unsupported authoring mode: {mode}")
    if runner_type not in _VALID_RUNNER_TYPES:
        raise HTTPException(422, f"Unsupported runner_type: {runner_type}")

    if session_id is not None:
        from app.models.study_chat import StudySession

        sess_ok = await db.scalar(
            select(StudySession.id).where(StudySession.id == session_id, StudySession.workspace_id == ws.id)
        )
        if sess_ok is None:
            raise HTTPException(404, "未找到关联的学习会话或无权访问。")
    if project_id is not None:
        from app.models.project import Project

        proj_ok = await db.scalar(
            select(Project.id).where(Project.id == project_id, Project.workspace_id == ws.id)
        )
        if proj_ok is None:
            raise HTTPException(404, "未找到关联的项目档案或无权访问。")

    existing_note, existing_lesson = await _load_existing_lesson_dict(
        db, ws.id, note_id=note_id, external_key=external_key
    )
    if mode == "update" and existing_note is None:
        raise HTTPException(404, "未找到要更新的精讲讲义（请提供有效的 note_id 或 external_key）。")
    if mode == "update" and runner_type == "cloud_concept" and existing_note is not None and existing_note.source_repo:
        raise HTTPException(
            422,
            "云端纯概念模式无法直读本地代码仓以增量更新源码讲义；请改选内置本机精讲引擎、外部 IDE 协作或任务包模式。",
        )

    eff_format = (
        content_format
        if content_format in {"markdown", "html_explorable"}
        else (str(existing_lesson.get("content_format") or "markdown") if (mode == "update" and existing_lesson) else "markdown")
    )
    eff_ek = (external_key or (existing_note.external_key if existing_note else None) or _slugify_key(topic)).strip()[:120]
    eff_topic = (topic or (existing_note.title if existing_note else None) or eff_ek).strip()[:240]
    eff_domain = domain_id if domain_id is not None else (existing_note.domain_id if existing_note else None)
    eff_topic_id = str(topic_id or (existing_note.topic_id if existing_note else None) or eff_ek).strip()[:80]
    eff_order = order_no if order_no is not None else (existing_note.order_no if existing_note else None)
    if not pack_allows_capability(ws, "repo_scan") and (source_repo or focus_paths or runner_type not in {"cloud_concept", "task_pack"}):
        require_pack_capability(ws, "repo_scan")
    if mode == "concept_cloud" and runner_type in {"builtin", "cli_adapter"}:
        runner_type = "cloud_concept"
        runner_id = "cloud_concept"
    eff_repo = None if runner_type == "cloud_concept" else (source_repo if source_repo is not None else (existing_note.source_repo if existing_note else None))

    live_tel = get_edge_ws_hub().get_workspace_live_telemetry(ws.id)
    if runner_type in {"builtin", "cli_adapter"} and not live_tel.get("online_wss"):
        raise HTTPException(
            409,
            detail={
                "code": "DEVICE_OFFLINE",
                "message": (
                    "源码级精讲生成/更新需要在本机安全读码，当前无在线 Edge WSS 设备。"
                    "请在本机运行 `interviewbuddy daemon start` 或前往 `/settings?tab=devices` 检查连接，"
                    "或改选 `mcp_pull` / `task_pack` / `concept_cloud` 模式。"
                ),
                "recovery_command": "interviewbuddy daemon start",
                "settings_url": "/settings?tab=devices",
            },
        )

    personalization = await build_learner_personalization_packet(
        db,
        ws.id,
        topic=eff_topic,
        external_key=eff_ek,
        domain_id=eff_domain,
        note_id=existing_note.id if existing_note else None,
        pack_id=resolve_pack_id_for_workspace(ws),
    )

    task = CurriculumAuthorTask(
        workspace_id=ws.id,
        note_id=existing_note.id if existing_note else None,
        session_id=session_id,
        project_id=project_id,
        mode=mode,
        content_format=eff_format,
        runner_type=runner_type,
        runner_id=(runner_id or runner_type).strip()[:64],
        status=CurriculumAuthorTask.STATUS_QUEUED,
        external_key=eff_ek,
        topic=eff_topic,
        domain_id=eff_domain,
        topic_id=eff_topic_id,
        order_no=eff_order,
        source_repo=eff_repo,
        focus_paths_json=list(focus_paths or []),
        user_instructions=(user_instructions or "").strip()[:4000],
        personalization_snapshot_json=personalization,
        progress_json={"stage": "queued", "message": "任务已创建，等待执行", "progress_pct": 5, "logs": []},
    )
    db.add(task)
    if commit:
        await db.commit()
        await db.refresh(task)
    else:
        await db.flush()

    dispatch_meta: dict[str, Any] = {"dispatched": False}
    if auto_dispatch:
        if runner_type in {"builtin", "cli_adapter"}:
            edge_res = await dispatch_edge_author_task(
                db, ws, task, personalization=personalization, existing_lesson=existing_lesson, is_owner=is_owner, commit=commit
            )
            if not edge_res.get("ok"):
                return edge_res
            dispatch_meta = {k: v for k, v in edge_res.items() if k != "ok"}
        elif runner_type == "cloud_concept":
            if not commit:
                schedule_cloud_concept_task_after_commit(db, task.id, ws.id, existing_lesson=existing_lesson)
            else:
                schedule_cloud_concept_task(task.id, ws.id, existing_lesson=existing_lesson)
            dispatch_meta = {"dispatched": True, "transport": "cloud_async"}
        elif runner_type == "task_pack":
            pack_ctx = {
                "task_id": task.id,
                "mode": task.mode,
                "content_format": eff_format,
                "topic": task.topic,
                "external_key": task.external_key,
                "focus_paths": list(task.focus_paths_json or []),
                "user_instructions": task.user_instructions,
                "personalization_packet": personalization,
                "existing_lesson": existing_lesson,
            }
            dispatch_meta = {
                "dispatched": True,
                "transport": "task_pack",
                "task_pack_markdown": (
                    build_html_task_pack_markdown(pack_ctx)
                    if eff_format == "html_explorable"
                    else build_task_pack_markdown(pack_ctx)
                ),
            }
        elif runner_type == "mcp_pull":
            dispatch_meta = {
                "dispatched": True,
                "transport": "mcp_pull",
                "claim_hint": f"在 Antigravity / Cursor / WorkBuddy 中调用 ib_curriculum_claim_task(task_id={task.id})",
            }

    return {"ok": True, "task": serialize_author_task(task), **dispatch_meta}


async def list_author_tasks(
    db: AsyncSession, workspace_id: int, *, status: str | None = None, limit: int = 30
) -> list[dict[str, Any]]:
    stmt = select(CurriculumAuthorTask).where(CurriculumAuthorTask.workspace_id == workspace_id)
    if status:
        stmt = stmt.where(CurriculumAuthorTask.status == status.strip().upper())
    rows = list((await db.scalars(stmt.order_by(desc(CurriculumAuthorTask.id)).limit(max(1, min(limit, 100))))).all())
    return [serialize_author_task(r) for r in rows]


async def get_author_task(
    db: AsyncSession, workspace_id: int, task_id: int, *, include_snapshot: bool = False
) -> dict[str, Any]:
    row = await db.scalar(
        select(CurriculumAuthorTask).where(
            CurriculumAuthorTask.id == task_id,
            CurriculumAuthorTask.workspace_id == workspace_id,
        )
    )
    if row is None:
        raise HTTPException(404, f"精讲任务 #{task_id} 不存在或不属于当前工作区。")
    return serialize_author_task(row, include_snapshot=include_snapshot)


async def claim_author_task(
    db: AsyncSession, ws: Workspace, task_id: int, *, claimed_by: str, lease_seconds: int = 600
) -> dict[str, Any]:
    """Atomically claim a queued (or lease-expired) task for Pull-A2A MCP/external agents."""
    _ensure_writable_workspace(ws)
    now = _utcnow()
    task = await db.scalar(
        select(CurriculumAuthorTask)
        .where(CurriculumAuthorTask.id == task_id, CurriculumAuthorTask.workspace_id == ws.id)
        .with_for_update()
    )
    if task is None:
        raise HTTPException(404, f"精讲任务 #{task_id} 不存在。")
    if task.status in CurriculumAuthorTask.TERMINAL_STATUSES:
        raise HTTPException(409, f"精讲任务 #{task_id} 已处于终态 {task.status}，无法认领。")
    lease_active = task.lease_until is not None and task.lease_until > now
    if task.status in {CurriculumAuthorTask.STATUS_CLAIMED, CurriculumAuthorTask.STATUS_RUNNING} and lease_active and task.claimed_by != claimed_by:
        raise HTTPException(409, f"精讲任务 #{task_id} 正由 {task.claimed_by} 持有租约，请稍后再试。")

    task.status = CurriculumAuthorTask.STATUS_CLAIMED
    task.claimed_by = (claimed_by or "external_agent").strip()[:120]
    task.lease_until = now + timedelta(seconds=max(60, min(int(lease_seconds), 3600)))
    task.started_at = task.started_at or now
    task.progress_json = {**(task.progress_json or {}), "stage": "claimed", "message": f"已由 {task.claimed_by} 认领执行", "progress_pct": 15}
    await db.commit()
    await db.refresh(task)
    publish_author_task_event(task.id, "progress", serialize_author_task(task))

    _, existing_lesson = await _load_existing_lesson_dict(
        db, ws.id, note_id=task.note_id, external_key=task.external_key
    )
    return {
        "ok": True,
        "task": serialize_author_task(task),
        "envelope": {
            "task_id": task.id,
            "mode": task.mode,
            "content_format": getattr(task, "content_format", "markdown") or "markdown",
            "external_key": task.external_key,
            "topic": task.topic,
            "domain_id": task.domain_id,
            "topic_id": task.topic_id,
            "order_no": task.order_no,
            "source_repo": task.source_repo,
            "focus_paths": list(task.focus_paths_json or []),
            "user_instructions": task.user_instructions,
            "personalization_packet": dict(task.personalization_snapshot_json or {}),
            "existing_lesson": existing_lesson,
            "source_disclosure_allowed": get_cloud_source_transfer_setting(ws),
            "lease_until": task.lease_until.isoformat() if task.lease_until else None,
        },
    }


async def record_author_progress(
    db: AsyncSession,
    workspace_id: int,
    task_id: int,
    *,
    stage: str,
    message: str,
    progress_pct: int,
    status: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    task = await db.scalar(
        select(CurriculumAuthorTask).where(CurriculumAuthorTask.id == task_id, CurriculumAuthorTask.workspace_id == workspace_id)
    )
    if task is None or task.status in CurriculumAuthorTask.TERMINAL_STATUSES:
        return None
    prog = dict(task.progress_json or {})
    logs = list(prog.get("logs") or [])
    logs.append({"ts": _utcnow().isoformat(), "stage": stage, "message": message[:240], "pct": progress_pct})
    prog.update({"stage": stage, "message": message[:240], "progress_pct": max(0, min(100, int(progress_pct))), "logs": logs[-40:], **(extra or {})})
    task.progress_json = prog
    if status and status in {CurriculumAuthorTask.STATUS_RUNNING, CurriculumAuthorTask.STATUS_VALIDATING}:
        task.status = status
    await db.commit()
    snap = serialize_author_task(task)
    publish_author_task_event(task.id, "progress", snap)
    return snap


async def submit_author_artifact(
    db: AsyncSession,
    ws: Workspace,
    task_id: int,
    *,
    lesson_payload: dict[str, Any],
    stale_memory_proposals: list[dict[str, Any]] | None = None,
    telemetry: dict[str, Any] | None = None,
    submitted_by: str = "agent",
    validation_mode: Literal["repo_lesson", "concept_lesson", "capstone", "plan_doc"] | None = None,
) -> dict[str, Any]:
    """Validate off-lock, privacy-sanitize, idempotently import lesson, and emit T2 stale-memory proposals."""
    _ensure_writable_workspace(ws)
    # Phase 1: unlocked read + off-loop sanitization & validation (never hold FOR UPDATE across node --check).
    task_ro = await db.scalar(
        select(CurriculumAuthorTask)
        .where(CurriculumAuthorTask.id == task_id, CurriculumAuthorTask.workspace_id == ws.id)
    )
    if task_ro is None:
        raise HTTPException(404, f"精讲任务 #{task_id} 不存在。")
    if task_ro.status in CurriculumAuthorTask.TERMINAL_STATUSES:
        raise HTTPException(409, f"精讲任务 #{task_id} 已处于终态 {task_ro.status}，拒绝重复提交。")

    eff_val_mode = validation_mode or ("concept_lesson" if task_ro.mode == "concept_cloud" else "repo_lesson")
    source_allowed = get_cloud_source_transfer_setting(ws)
    is_html = (
        str(lesson_payload.get("content_format") or "").strip() == "html_explorable"
        or (getattr(task_ro, "content_format", "markdown") or "markdown") == "html_explorable"
    )
    base_payload = {**dict(lesson_payload), "content_format": "html_explorable"} if is_html else dict(lesson_payload)
    sanitized = sanitize_lesson_for_cloud_policy(base_payload, source_disclosure_allowed=source_allowed)
    sanitized.setdefault("external_key", task_ro.external_key)
    sanitized.setdefault("domain_id", task_ro.domain_id)
    sanitized["topic_id"] = str(sanitized.get("topic_id") or task_ro.topic_id or task_ro.external_key).strip()[:80]
    if sanitized.get("order_no") is None and task_ro.order_no is not None:
        sanitized["order_no"] = task_ro.order_no
    if not sanitized.get("source_repo") and task_ro.source_repo:
        sanitized["source_repo"] = task_ro.source_repo

    if task_ro.mode == "update":
        _, prev_lesson = await _load_existing_lesson_dict(db, ws.id, note_id=task_ro.note_id, external_key=task_ro.external_key)
        if prev_lesson and prev_lesson.get("cards"):
            prev_by_key = {str(c["external_card_key"]): c for c in prev_lesson["cards"] if c.get("external_card_key")}
            sub_cards = [c for c in (sanitized.get("cards") or []) if isinstance(c, dict)]
            sub_keys = {str(c.get("external_card_key")) for c in sub_cards}
            for pk, pc in prev_by_key.items():
                if pk not in sub_keys:
                    sub_cards.append(pc)
            sanitized["cards"] = sub_cards[:40]

    val = (
        await asyncio.to_thread(validate_explorable_lesson, sanitized)
        if is_html
        else await asyncio.to_thread(
            validate_curriculum_lesson,
            sanitized,
            repo_root=None,
            mode=eff_val_mode,
            check_disk=False,
            allow_redacted_code=not source_allowed,
        )
    )

    # Phase 2: short atomic FOR UPDATE lock to persist validation / import result.
    task = await db.scalar(
        select(CurriculumAuthorTask)
        .where(CurriculumAuthorTask.id == task_id, CurriculumAuthorTask.workspace_id == ws.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if task is None:
        raise HTTPException(404, f"精讲任务 #{task_id} 不存在。")
    if task.status in CurriculumAuthorTask.TERMINAL_STATUSES:
        raise HTTPException(409, f"精讲任务 #{task_id} 已处于终态 {task.status}，拒绝重复提交。")

    task.validation_json = val
    if not val["ok"]:
        task.progress_json = {**(task.progress_json or {}), "stage": "validation_failed", "message": f"校验未通过（{len(val['errors'])} 项错误），可修复后重新提交", "progress_pct": 85}
        await db.commit()
        publish_author_task_event(task.id, "progress", serialize_author_task(task))
        return {"ok": False, "status": "validation_failed", "validation": val, "task": serialize_author_task(task)}

    lesson_in = CurriculumLessonIn.model_validate(sanitized)
    import_res = await import_curriculum_items(db, ws, [lesson_in])
    first_item = (import_res.get("items") or [{}])[0]
    proposals_out = await create_stale_memory_proposals(
        db, ws.id, task_id=task.id, proposals=list(stale_memory_proposals or []), session_id=task.session_id
    )

    task.note_id = first_item.get("note_id") or task.note_id
    task.status = CurriculumAuthorTask.STATUS_COMPLETED
    task.finished_at = _utcnow()
    task.stale_memory_proposals_json = proposals_out
    task.progress_json = {**(task.progress_json or {}), "stage": "completed", "message": "精讲已通过验真并安全落库", "progress_pct": 100}
    task.result_json = {
        "submitted_by": submitted_by,
        "import_result": first_item,
        "telemetry": telemetry or {},
        "proposal_invocation_ids": [p["invocation_id"] for p in proposals_out if p.get("invocation_id")],
        "source_redacted": not source_allowed,
    }
    await db.commit()
    await db.refresh(task)
    snap = serialize_author_task(task)
    publish_author_task_event(task.id, "completed", snap)
    return {
        "ok": True,
        "status": "completed",
        "task": snap,
        "import_result": first_item,
        "validation": val,
        "stale_memory_proposals": proposals_out,
    }


async def cancel_author_task(db: AsyncSession, ws: Workspace, task_id: int) -> dict[str, Any]:
    _ensure_writable_workspace(ws)
    task = await db.scalar(
        select(CurriculumAuthorTask)
        .where(CurriculumAuthorTask.id == task_id, CurriculumAuthorTask.workspace_id == ws.id)
        .with_for_update()
    )
    if task is None:
        raise HTTPException(404, f"精讲任务 #{task_id} 不存在。")
    if task.status in CurriculumAuthorTask.TERMINAL_STATUSES:
        return {"ok": True, "task": serialize_author_task(task)}
    task.status = CurriculumAuthorTask.STATUS_CANCELLED
    task.finished_at = _utcnow()
    task.progress_json = {**(task.progress_json or {}), "stage": "cancelled", "message": "已取消任务"}
    await db.commit()
    snap = serialize_author_task(task)
    publish_author_task_event(task.id, "cancelled", snap)
    return {"ok": True, "task": snap}


__all__ = [
    "cancel_author_task",
    "claim_author_task",
    "create_author_task",
    "get_author_task",
    "handle_edge_author_completed_frame",
    "handle_edge_author_progress_frame",
    "list_author_tasks",
    "list_available_runners",
    "record_author_progress",
    "submit_author_artifact",
]
