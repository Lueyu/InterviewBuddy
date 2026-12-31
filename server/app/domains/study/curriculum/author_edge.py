"""Edge WSS runner capability roster, dispatch, and incoming completion frame handlers."""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db as _app_db
from app.domains.config_control.cloud_source_policy import get_cloud_source_transfer_setting
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.project.edge_deep_scan import resolve_edge_forwardable_byok
from app.domains.study.curriculum.author_events import publish_author_task_event, serialize_author_task
from app.models import Workspace
from app.models.curriculum_author import CurriculumAuthorTask

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def list_available_runners(workspace_id: int, *, allow_repo_scan: bool = True) -> dict[str, Any]:
    """Return A2A Agent Card capability roster combining live Edge WSS runners + cloud/MCP/pack modes."""
    if not allow_repo_scan:
        return {
            "online_wss": False,
            "managed_repos": [],
            "authorized_roots": [],
            "runners": [
                {
                    "runner_id": "cloud_concept",
                    "runner_type": "cloud_concept",
                    "name": "云端商业知识库精讲引擎（行业指标卡 / 财务估值 / 框架精讲）",
                    "available": True,
                    "requires_edge_wss": False,
                    "supports_modes": ["concept_cloud", "update"],
                    "reason": "",
                },
                {
                    "runner_id": "task_pack",
                    "runner_type": "task_pack",
                    "name": "任务包导出与回贴（零耦合 · 任意外部对话）",
                    "available": True,
                    "requires_edge_wss": False,
                    "supports_modes": ["create", "update", "concept_cloud"],
                    "reason": "",
                },
            ],
            "create_params_hint": {
                "required": ["topic"],
                "optional": ["mode", "content_format", "user_instructions", "runner_type", "runner_id"],
                "note": "create 必填字段为 topic（非 title），补充大纲/要求写进 user_instructions；管理咨询请传 mode='concept_cloud', runner_type='cloud_concept', content_format='html_explorable'（禁止传 source_repo）。",
            },
        }
    hub = get_edge_ws_hub()
    telemetry = hub.get_workspace_live_telemetry(workspace_id)
    online_wss = bool(telemetry.get("online_wss"))
    rpc_methods = set(telemetry.get("rpc_methods") or ())
    edge_author_ready = online_wss and (
        "curriculum_author_start" in rpc_methods or bool(telemetry.get("local_author_runners"))
    )

    runners: list[dict[str, Any]] = [
        {
            "runner_id": "builtin",
            "runner_type": "builtin",
            "name": "InterviewBuddy 内置精讲引擎（本地 Edge）",
            "available": edge_author_ready,
            "requires_edge_wss": True,
            "supports_modes": ["create", "update"],
            "reason": "" if edge_author_ready else "需要本机运行最新 `interviewbuddy daemon start` 保持 Edge WSS 在线。",
        },
        {
            "runner_id": "cloud_concept",
            "runner_type": "cloud_concept",
            "name": "云端知识库精讲引擎（纯概念/资料模式）",
            "available": True,
            "requires_edge_wss": False,
            "supports_modes": ["concept_cloud", "update"],
            "reason": "",
        },
        {
            "runner_id": "mcp_pull",
            "runner_type": "mcp_pull",
            "name": "外部 IDE Agent 协作（MCP Pull-A2A · Antigravity / Cursor / WorkBuddy）",
            "available": True,
            "requires_edge_wss": False,
            "supports_modes": ["create", "update", "concept_cloud"],
            "reason": "",
        },
        {
            "runner_id": "task_pack",
            "runner_type": "task_pack",
            "name": "任务包导出与回贴（零耦合 · 豆包 / 任意外部对话）",
            "available": True,
            "requires_edge_wss": False,
            "supports_modes": ["create", "update", "concept_cloud"],
            "reason": "",
        },
    ]

    for local_runner in telemetry.get("local_author_runners") or ():
        if not isinstance(local_runner, dict):
            continue
        rid = str(local_runner.get("runner_id") or "").strip()
        if not rid or rid == "builtin":
            continue
        runners.append({
            "runner_id": rid,
            "runner_type": "cli_adapter",
            "name": str(local_runner.get("label") or rid),
            "available": bool(online_wss and local_runner.get("enabled") and local_runner.get("detected", True)),
            "enabled": bool(local_runner.get("enabled")),
            "detected": bool(local_runner.get("detected", True)),
            "requires_edge_wss": True,
            "supports_modes": ["create", "update"],
            "reason": str(local_runner.get("reason") or ""),
        })

    return {
        "online_wss": online_wss,
        "managed_repos": list(telemetry.get("managed_repos") or ()),
        "authorized_roots": list(telemetry.get("authorized_roots") or ()),
        "runners": runners,
        "create_params_hint": {
            "required": ["topic"],
            "optional": [
                "mode",
                "content_format",
                "source_repo",
                "focus_paths",
                "user_instructions",
                "runner_type",
                "runner_id",
            ],
            "note": "create 必填字段为 topic（非 title），补充大纲/要求写进 user_instructions（非 outline）；纯概念模式传 mode='concept_cloud', runner_type='cloud_concept'。",
        },
    }


async def dispatch_edge_author_task(
    db: AsyncSession,
    ws: Workspace,
    task: CurriculumAuthorTask,
    *,
    personalization: dict[str, Any],
    existing_lesson: dict[str, Any] | None,
    is_owner: bool,
    commit: bool = True,
) -> dict[str, Any]:
    """Dispatch `curriculum_author_start` over Edge WSS with forwarded BYOK (only for builtin, never .env)."""
    hub = get_edge_ws_hub()
    byok = (
        await resolve_edge_forwardable_byok(db, workspace_id=ws.id, is_owner=is_owner)
        if task.runner_type == "builtin"
        else None
    )
    rpc_params: dict[str, Any] = {
        "task_id": task.id,
        "mode": task.mode,
        "content_format": getattr(task, "content_format", "markdown") or "markdown",
        "runner_type": task.runner_type,
        "runner_id": task.runner_id,
        "external_key": task.external_key,
        "topic": task.topic,
        "domain_id": task.domain_id,
        "topic_id": task.topic_id,
        "order_no": task.order_no,
        "source_repo": task.source_repo,
        "focus_paths": list(task.focus_paths_json or []),
        "user_instructions": task.user_instructions,
        "personalization_packet": personalization,
        "existing_lesson": existing_lesson,
        "source_disclosure_allowed": get_cloud_source_transfer_setting(ws),
    }
    if byok is not None:
        rpc_params["byok"] = byok

    rpc_res = await hub.dispatch_rpc(
        workspace_id=ws.id,
        method="curriculum_author_start",
        params=rpc_params,
        timeout_ms=25_000,
        allow_cloud_source_opt_in=get_cloud_source_transfer_setting(ws),
    )
    if not rpc_res.get("ok"):
        task.status = CurriculumAuthorTask.STATUS_FAILED
        task.error_code = str(rpc_res.get("error_code") or "EDGE_DISPATCH_FAILED")
        task.error_message = str(rpc_res.get("message") or "无法向本机设备派发精讲任务")[:1000]
        task.finished_at = _utcnow()
        await (db.commit() if commit else db.flush())
        publish_author_task_event(task.id, "failed", serialize_author_task(task))
        return {
            "ok": False,
            "task": serialize_author_task(task),
            "error_code": task.error_code,
            "message": task.error_message,
        }

    task.status = CurriculumAuthorTask.STATUS_RUNNING
    task.started_at = _utcnow()
    task.claimed_by = f"edge:{task.runner_id}"
    task.progress_json = {
        "stage": "dispatched",
        "message": f"已派发至本机 {task.runner_id} 执行",
        "progress_pct": 10,
        "logs": [],
    }
    await (db.commit() if commit else db.flush())
    publish_author_task_event(task.id, "progress", serialize_author_task(task))
    return {"ok": True, "dispatched": True, "transport": "edge_wss", "edge_ack": rpc_res}


async def handle_edge_author_progress_frame(workspace_id: int, payload: dict[str, Any]) -> None:
    from app.domains.study.curriculum.author_service import record_author_progress

    task_id = payload.get("task_id")
    if not isinstance(task_id, int):
        return
    async with _app_db.SessionLocal() as db:
        await record_author_progress(
            db,
            workspace_id,
            task_id,
            stage=str(payload.get("stage") or "running"),
            message=str(payload.get("message") or ""),
            progress_pct=int(payload.get("progress_pct") or 50),
            status=CurriculumAuthorTask.STATUS_RUNNING,
            extra=payload.get("extra") if isinstance(payload.get("extra"), dict) else None,
        )


async def handle_edge_author_completed_frame(workspace_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    from app.domains.study.curriculum.author_service import submit_author_artifact

    task_id = payload.get("task_id")
    if not isinstance(task_id, int):
        return {"ok": False, "error": "missing task_id"}
    async with _app_db.SessionLocal() as db:
        ws = await db.get(Workspace, workspace_id)
        if ws is None:
            return {"ok": False, "error": "workspace_not_found"}
        if payload.get("ok") and isinstance(payload.get("lesson"), dict):
            sub_res = await submit_author_artifact(
                db,
                ws,
                task_id,
                lesson_payload=payload["lesson"],
                stale_memory_proposals=payload.get("stale_memory_proposals") or [],
                telemetry=payload.get("telemetry") if isinstance(payload.get("telemetry"), dict) else {},
                submitted_by=str(payload.get("runner_id") or "edge_builtin"),
            )
            if sub_res.get("ok"):
                return sub_res
            # Push-Edge runner finished executing; do not strand the task in RUNNING on validation failure.
            task_fail = await db.scalar(
                select(CurriculumAuthorTask).where(
                    CurriculumAuthorTask.id == task_id,
                    CurriculumAuthorTask.workspace_id == workspace_id,
                )
            )
            if task_fail is not None and task_fail.status not in CurriculumAuthorTask.TERMINAL_STATUSES:
                val_errs = list((sub_res.get("validation") or {}).get("errors") or [])
                task_fail.status = CurriculumAuthorTask.STATUS_FAILED
                task_fail.error_code = "VALIDATION_FAILED"
                task_fail.error_message = ("; ".join(str(e) for e in val_errs[:4]) or "服务端教学块校验未通过")[:1000]
                task_fail.finished_at = _utcnow()
                await db.commit()
                publish_author_task_event(task_fail.id, "failed", serialize_author_task(task_fail))
            return sub_res
        task = await db.scalar(
            select(CurriculumAuthorTask).where(
                CurriculumAuthorTask.id == task_id,
                CurriculumAuthorTask.workspace_id == workspace_id,
            )
        )
        if task is not None and task.status not in CurriculumAuthorTask.TERMINAL_STATUSES:
            task.status = CurriculumAuthorTask.STATUS_FAILED
            task.error_code = str(
                payload.get("error_code")
                or ("DEGRADED_NO_LLM" if payload.get("generation_mode") == "degraded_no_llm" else "EDGE_AUTHOR_FAILED")
            )[:64]
            task.error_message = str(payload.get("error") or payload.get("message") or "本机精讲执行失败")[:1000]
            task.validation_json = payload.get("validation") if isinstance(payload.get("validation"), dict) else None
            task.result_json = {"telemetry": payload.get("telemetry") or {}}
            task.finished_at = _utcnow()
            await db.commit()
            publish_author_task_event(task.id, "failed", serialize_author_task(task))
        return {"ok": False, "error": str(payload.get("error") or "failed")}


__all__ = [
    "dispatch_edge_author_task",
    "handle_edge_author_completed_frame",
    "handle_edge_author_progress_frame",
    "list_available_runners",
]
