"""Shared online repository import service for chat, library and resync."""
from __future__ import annotations
from typing import Any
from sqlalchemy.ext.asyncio import AsyncSession
from app.domains.config_control.cloud_source_policy import get_cloud_source_transfer_setting
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.project.card_import import import_project_card
from app.domains.project.import_persistence import upsert_scanned_project_and_memories
from app.models import Project, StudySession, Workspace
from app.platform.runtime.capabilities import resolve_runtime_capabilities
import logging
logger = logging.getLogger(__name__)

def _has_source_body(value: Any) -> bool:
    if isinstance(value, dict):
        return any((key in {"content", "raw_excerpt", "excerpt", "source", "source_text", "readme"} and bool(item)) or _has_source_body(item) for key, item in value.items())
    return isinstance(value, list) and any(_has_source_body(item) for item in value)

async def import_repository(session: AsyncSession, ctx: Any, ws: Workspace, args: Any, parsed: dict, target_url: str, serialize: Any, *, commit: bool = True) -> dict:
    if parsed.get("category") == "code_repo":
        hub = get_edge_ws_hub()
        if not hub.has_live_connection(ws.id):
            caps = await resolve_runtime_capabilities(
                session, workspace_id=ws.id, account_id=getattr(ctx, "account_id", None)
            )
            err_code = "DEVICE_OFFLINE" if caps.paired_devices else "DEVICE_REQUIRED"
            msg = (
                "已配对的本地设备当前离线，无法拉取代码仓库（零源码上云约束：云端禁止直接抓取代码仓库）。"
                if err_code == "DEVICE_OFFLINE"
                else "尚未配对并启动本地边缘设备，无法导入代码仓库（零源码上云约束：代码仅在本地设备拉取与分析）。"
            )
            return {
                "ok": False,
                "status": "error",
                "error_code": err_code,
                "source_ready": False,
                "message": msg,
                "suggestions": [
                    "在本地终端运行 `interviewbuddy daemon start` 后重试",
                    "前往 `/settings?tab=devices` 配对或检查本地设备连接状态",
                ],
                "ui_navigate": "/settings?tab=devices",
            }

        live = hub.get_workspace_live_telemetry(ws.id)
        device_id = next((int(raw) for raw in live.get("online_device_ids", []) if str(raw).isdigit() and "repo_resolve_or_fetch_v2" in hub.get_device_telemetry(int(raw)).get("rpc_methods", [])), None)
        if device_id is None:
            return {"ok": False, "status": "error", "error_code": "LOCAL_REPOSITORY_CONSENT_REQUIRED", "message": "请在本机手动更新并重启守护进程以支持仓库范围授权；未向旧客户端发送拉取请求。", "source_ready": False}
        allow_source = get_cloud_source_transfer_setting(ws)
        scope = "source" if allow_source else "evidence_card"
        rpc_res = await hub.dispatch_rpc(
            workspace_id=ws.id,
            device_id=device_id,
            method="repo_resolve_or_fetch_v2",
            params={"url": target_url, "branch": parsed.get("branch") or "", "name": args.name or "", "transfer_scope": scope},
            timeout_ms=150_000,
            _allow_auto_upgrade=False,
        )
        if not rpc_res.get("ok"):
            if rpc_res.get("error_code") == "LOCAL_REPOSITORY_CONSENT_REQUIRED":
                disclosure = "分析源码" if allow_source else "仅上传脱敏的项目摘要"
                return {
                    "ok": False, "status": "error", "error_code": "LOCAL_REPOSITORY_CONSENT_REQUIRED",
                    "source_ready": False, "ui_navigate": "/settings?tab=devices",
                    "message": (
                        f"设备已连接，但此仓库尚未授权。若同意{disclosure}，请核对仓库地址，"
                        f"用它替换 REPO_URL，在本机终端运行 interviewbuddy policy grant-repository REPO_URL "
                        f"--scope {scope} --yes 后重试。"
                    ),
                }
            return {
                "ok": False,
                "status": "error",
                "error_code": str(rpc_res.get("error_code") or "DEVICE_REPO_FETCH_FAILED"),
                "source_ready": False,
                "message": str(rpc_res.get("message") or "本地设备拉取仓库失败，未创建项目档案。"),
                "suggestions": list(
                    rpc_res.get("suggestions")
                    or ["检查本地 Git 凭据与仓库地址后重试", "在本地终端执行 `interviewbuddy daemon status` 检查状态"]
                ),
                "ui_navigate": str(rpc_res.get("ui_navigate") or "/settings?tab=devices"),
            }

        res_data = rpc_res.get("result") if isinstance(rpc_res.get("result"), dict) else {}
        if not res_data or (not allow_source and (res_data.get("transfer_scope") != "evidence_card" or _has_source_body(res_data))):
            return {"ok": False, "status": "error", "error_code": "EVIDENCE_CARD_REQUIRED", "message": "设备未返回允许传输的脱敏证据卡，未创建或替换项目。", "source_ready": False}
        if not str(res_data.get("commit_sha") or "").strip():
            return {"ok": False, "status": "error", "error_code": "SOURCE_REVISION_REQUIRED", "message": "设备未返回仓库版本，未创建或替换项目。", "source_ready": False}
        from app.domains.project.card_schema import parse_project_card_v1
        try:
            card = parse_project_card_v1(res_data.get("project_card"))
            if card.repo.commit_sha != res_data["commit_sha"]:
                raise ValueError("card revision does not match repository revision")
        except (ValueError, TypeError):
            return {"ok": False, "status": "error", "error_code": "EVIDENCE_CARD_REQUIRED", "message": "设备证据卡无效或版本不匹配，未创建或替换项目。", "source_ready": False}
        file_tree = [str(p) for p in (res_data.get("file_tree") or []) if isinstance(p, str) and p.strip()]
        stack_hints = [str(s) for s in (res_data.get("stack_hints") or res_data.get("stack") or []) if str(s).strip()]
        repo_alias = str(res_data.get("repo_alias") or parsed.get("repo") or args.name or "repo").strip()
        source_origin = str(res_data.get("source_origin") or "edge_managed_clone").strip()
        commit_sha = str(res_data.get("commit_sha") or "").strip()
        provider = str(parsed.get("provider") or "github")
        summary_text = str(
            res_data.get("summary") or f"已通过本地边缘设备同步仓库 {repo_alias}（共 {len(file_tree)} 个源码文件）。"
        ).strip()
        dossier = {
            "name": (args.name or "").strip() or str(res_data.get("name") or parsed.get("repo") or repo_alias),
            "provider": provider,
            "platform_label": str(parsed.get("platform_label") or provider),
            "repo_url": target_url,
            "owner": str(parsed.get("owner") or ""),
            "repo": str(parsed.get("repo") or repo_alias),
            "default_branch": str(res_data.get("branch") or parsed.get("branch") or "main"),
            "summary": summary_text,
            "stack": stack_hints,
            "file_tree_sample": file_tree[:200],
            "source_kind": "edge_wss_repo",
            "file_kind": provider,
            "fetch_mode": "edge_wss_local",
            "fetch_status": "live_edge",
            "source_ready": True,
            "repo_alias": repo_alias,
            "source_origin": source_origin,
            "commit_sha": commit_sha,
            "profile": dict(res_data.get("profile") or {}),
            "key_highlights": list(res_data.get("key_highlights") or []),
            "interview_probes": list(res_data.get("interview_probes") or []),
            "memories": list(res_data.get("memories") or []),
        }
        created_ids: list[int] = []
        project, mems = await upsert_scanned_project_and_memories(
            session,
            ws,
            dossier,
            repo_url=target_url,
            owner=dossier["owner"],
            repo=dossier["repo"],
            kind=provider,
            name_override=args.name,
            project_id=getattr(ctx, "target_import_project_id", None),
            commit=False,
            created_ids=created_ids,
        )
        proj_id = int(project.id)
        after_payload = {**serialize(project), "memories_count": len(mems)}

        raw_card = res_data.get("project_card")
        if isinstance(raw_card, dict):
            try:
                target_proj = await session.get(Project, proj_id)
                async with session.begin_nested():
                    await import_project_card(
                        session,
                        ws,
                        raw_card,
                        device_id=rpc_res.get("device_id"),
                        project=target_proj or project,
                        commit=False,
                    )
                if target_proj is not None:
                    after_payload = {**serialize(target_proj), "memories_count": len(mems)}
            except Exception as exc:
                await session.rollback()
                logger.warning(
                    "import_url_op project_card import failed for project=%s (%s): %s",
                    proj_id,
                    type(exc).__name__,
                    exc,
                )
                return {"ok": False, "status": "error", "error_code": "CARD_IMPORT_FAILED", "message": "证据卡保存失败，已保留原项目和记忆。", "source_ready": False}

        sess_id = getattr(ctx, "session_id", None)
        if sess_id is not None:
            study_sess = await session.get(StudySession, int(sess_id))
            if study_sess is not None and study_sess.workspace_id == ws.id:
                study_sess.context = {
                    **(study_sess.context or {}),
                    "project_id": proj_id,
                    "last_imported_project_id": proj_id,
                }
                await session.flush()

        if commit:
            await session.commit()
        return {
            "ok": True,
            "project_id": proj_id,
            "repo_alias": repo_alias,
            "source_ready": True,
            "source_transfer_allowed": allow_source,
            "source_origin": source_origin,
            "file_count": len(file_tree),
            "file_tree_sample": file_tree[:40],
            "stack": stack_hints,
            "commit_sha": commit_sha,
            "summary": summary_text,
            "target_ref": f"project:{proj_id}",
            "before": {"project_ids": created_ids},
            "undo_supported": bool(created_ids),
            "after": after_payload,
            "client_effects": [{"type": "refresh_context"}],
        }
