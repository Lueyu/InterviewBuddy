"""One-paste Link Ingest workflow (`start`, `select_repos`, `poll`) emitting `IngestProgressCard` payloads."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.ingest.router import IngestRouteDecision, classify_ingest_url
from app.domains.project.ephemeral_scanner import _distill_dossier, scan_external_project_url
from app.domains.project.import_persistence import upsert_scanned_project_and_memories
from app.domains.project.source_ingest import fetch_external_source_bundle
from app.models import JdSource, MemoryItem, Project, StudySession, Workspace
from app.platform.security.chat_secret_guard import scrub_chat_secrets

_TEST_TRANSPORT: httpx.AsyncBaseTransport | None = None


class IngestStartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=3, max_length=2048)
    target_kind: Literal["auto", "project", "jd", "profile_experience"] = "auto"
    device_id: int | str | None = None
    name: str | None = Field(default=None, max_length=160)
    role_hint: str | None = Field(default=None, max_length=160)


class IngestSelectReposArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    urls: list[str] = Field(min_length=1, max_length=10)
    profile_url: str | None = Field(default=None, max_length=2048)
    device_id: int | str | None = None
    role_hint: str | None = Field(default=None, max_length=160)


class IngestPollArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(min_length=4, max_length=64)


def _ws_id(ctx: Any) -> int:
    return int(getattr(ctx, "workspace_id"))


def _scrub(text: str | None) -> str:
    return scrub_chat_secrets(text or "").scrubbed_text


def _build_progress_card(*, stage: str, title: str, summary: str, **extra: Any) -> dict[str, Any]:
    clean_summary = _scrub(summary)
    card: dict[str, Any] = {
        "card_kind": "ingest_progress",
        "stage": stage,
        "title": title,
        "summary": clean_summary,
        "message": clean_summary,
        "url": "",
        "link_type": "",
        "provider": "",
        "platform_label": "",
        "execution_location": "",
        "target_resource_kind": "project",
        "task_id": None,
        "project_id": None,
        "resource_kind": None,
        "resource_id": None,
        "queued_offline": False,
        "device_required": False,
        "ui_navigate": None,
        "verification_uri": "",
        "user_code": "",
        "repo_choices": [],
        "focus_path": "",
        "focus_ref": "",
        "guidance_zh": "",
        "fallback_actions": [],
        "error": None,
    }
    for k, v in extra.items():
        if k == "repo_choices":
            card[k] = list(v or [])[:3]
        elif k == "fallback_actions":
            card[k] = list(v or ())
        elif k in ("guidance_zh", "error"):
            card[k] = _scrub(v) if v else (None if k == "error" else "")
        else:
            card[k] = v
    return card


async def _lookup_workspace_device(session: AsyncSession, workspace_id: int, *, device_id: int | str | None = None) -> dict[str, Any]:
    device_model = getattr(models, "Device", None)
    if device_model is None:
        return {"paired": False, "online": False, "device_id": None}

    stmt = select(device_model)
    if hasattr(device_model, "revoked_at"):
        stmt = stmt.where(device_model.revoked_at.is_(None))
    if hasattr(device_model, "workspace_id"):
        stmt = stmt.where(device_model.workspace_id == workspace_id)
    elif hasattr(device_model, "account_id"):
        ws = await session.get(Workspace, workspace_id)
        acct_id = getattr(ws, "owner_account_id", None) if ws is not None else None
        if acct_id is not None:
            stmt = stmt.where(device_model.account_id == acct_id)
    if device_id is not None and str(device_id).isdigit():
        stmt = stmt.where(device_model.id == int(device_id))
    stmt = stmt.order_by(
        device_model.last_seen_at.desc().nullslast() if hasattr(device_model, "last_seen_at") else device_model.id.desc(),
        device_model.id.desc(),
    )
    rows = (await session.scalars(stmt.limit(5))).all()
    if not rows:
        return {"paired": False, "online": False, "device_id": None}

    cutoff = datetime.now(timezone.utc) - timedelta(seconds=60)
    online_row = None
    for row in rows:
        seen = getattr(row, "last_seen_at", None)
        if seen is not None:
            seen_utc = seen if seen.tzinfo is not None else seen.replace(tzinfo=timezone.utc)
            if seen_utc >= cutoff:
                online_row = row
                break
    chosen = online_row or rows[0]
    return {"paired": True, "online": online_row is not None, "device_id": getattr(chosen, "id", None)}


async def _enqueue_ingest_device_task(
    session: AsyncSession,
    *,
    workspace_id: int,
    account_id: int | None,
    device_id: int | None,
    decision: IngestRouteDecision,
) -> Any:
    from app.domains.devices.service import enqueue_device_task

    params: dict[str, Any] = {"url": decision.url}
    if decision.focus_path:
        params["focus_path"] = decision.focus_path
    if decision.branch:
        params["branch"] = decision.branch
    return await enqueue_device_task(
        session,
        workspace_id=workspace_id,
        account_id=account_id,
        kind="source.import_url",
        params=params,
        device_id=device_id,
    )


async def _load_device_task_row(session: AsyncSession, workspace_id: int, task_id: str) -> dict[str, Any] | None:
    from app.domains.devices.service import get_device_task

    return await get_device_task(session, workspace_id=workspace_id, task_id=task_id)


async def _create_placeholder_project(session: AsyncSession, ws: Workspace, decision: IngestRouteDecision, *, task_id: str | None) -> Project:
    slug = f"{decision.owner}/{decision.repo}".strip("/") or decision.host
    existing = await session.scalar(
        select(Project).where(Project.workspace_id == ws.id, Project.repo_url == decision.url, Project.archived_at.is_(None)).limit(1)
    )
    meta = {
        **(dict(existing.meta or {}) if existing else {}),
        "kind": decision.provider,
        "fetch_mode": "queued_offline",
        "fetch_status": "queued_offline",
        "source_url": decision.url,
        "focus_path": decision.focus_path,
        "focus_ref": decision.focus_ref,
        "queued_task_id": task_id,
    }
    if existing is not None:
        existing.meta = meta
        await session.flush()
        return existing
    row = Project(
        workspace_id=ws.id, name=(decision.repo or slug)[:255], repo_url=decision.url,
        owner=decision.owner[:255], repo=decision.repo[:255], branch=(decision.branch or "main")[:128], status="NEVER", meta=meta,
    )
    session.add(row)
    await session.flush()
    return row


def _route_card_fields(decision: IngestRouteDecision) -> dict[str, Any]:
    return {
        "url": decision.url,
        "link_type": decision.link_type,
        "provider": decision.provider,
        "platform_label": decision.platform_label,
        "execution_location": decision.execution_location,
        "focus_path": decision.focus_path,
        "focus_ref": decision.focus_ref,
    }


async def _persist_static_webpage(
    session: AsyncSession, ws: Workspace, decision: IngestRouteDecision,
    *, target_kind: str, name_override: str | None, role_hint: str | None,
) -> dict[str, Any]:
    bundle = await fetch_external_source_bundle(decision.to_legacy_parsed_dict(), transport=_TEST_TRANSPORT, workspace_id=ws.id)
    fstatus = str(bundle.get("fetch_status") or "")
    base_fields = {**_route_card_fields(decision), "target_resource_kind": target_kind}

    if fstatus in ("auth_required", "anti_bot_blocked", "login_wall_requires_capture"):
        card = _build_progress_card(
            stage="login_wall", title=f"{decision.platform_label} 页面受登录或反爬保护",
            summary=str(bundle.get("fetch_warning") or decision.guidance_zh), **base_fields,
            execution_location="browser_extension_or_screenshot",
            guidance_zh=str(bundle.get("platform_guidance") or decision.guidance_zh),
            fallback_actions=bundle.get("fallback_actions") or ("browser_extension", "screenshot_upload", "paste_text"),
        )
        return {"ok": True, "status": "login_wall", "route": decision.to_dict(), "card": card}

    if fstatus != "live" or not str(bundle.get("text") or "").strip():
        err_msg = str(bundle.get("fetch_warning") or "网页内容抓取失败，请尝试浏览器插件或直接粘贴正文。")
        card = _build_progress_card(
            stage="failed", title="网页导入失败", summary=err_msg, **base_fields,
            guidance_zh=decision.guidance_zh, fallback_actions=decision.fallback_actions, error=err_msg,
        )
        return {"ok": False, "status": "failed", "route": decision.to_dict(), "card": card}

    clean_text = _scrub(str(bundle["text"]))
    title = (name_override or str(bundle.get("name_hint") or decision.host)).strip()[:240]
    project_id: int | None = None

    if target_kind == "jd":
        jd_row = JdSource(
            workspace_id=ws.id, title=title, role=(role_hint or ws.target_role), level=ws.target_level,
            source_type="url", raw_text=clean_text, parsed={"url": decision.url, "provider": decision.provider}, status="RAW",
        )
        session.add(jd_row)
        await session.flush()
        res_id, card_title, card_summary = jd_row.id, f"已导入岗位 JD：{jd_row.title}", "已抓取静态网页正文并落为 JD 资源，可用于能力对标与模拟面试。"
    elif target_kind == "profile_experience":
        mem = MemoryItem(
            workspace_id=ws.id, mtype="EpisodicNote", content=clean_text[:4000], tier=MemoryItem.TIER_LONG_TERM,
            source="USER", source_ref=decision.url[:255], status=MemoryItem.STATUS_ACTIVE,
            meta={"resource_kind": "profile_experience", "title": title, "source_url": decision.url, "provider": decision.provider, "provenance": "user_statement"},
        )
        session.add(mem)
        await session.flush()
        res_id, card_title, card_summary = mem.id, f"已导入个人经历：{title}", "已将网页内容提取为个人经历档案（user_statement），可用于后续拷打。"
    else:
        dossier = _distill_dossier(
            name=title, text=clean_text, file_tree=[], source_kind="url_scan", file_kind=decision.provider,
            role_hint=(role_hint or ws.target_role),
            extra={"provider": decision.provider, "platform_label": decision.platform_label, "fetch_status": "live", "fetch_mode": "live"},
        )
        proj, _ = await upsert_scanned_project_and_memories(session, ws, dossier, repo_url=decision.url, kind=decision.provider, name_override=name_override)
        await session.flush()
        res_id = project_id = proj.id
        card_title, card_summary = f"已导入项目：{proj.name}", "已从公开网页提取项目摘要并更新上下文。"

    card = _build_progress_card(stage="done", title=card_title, summary=card_summary, **base_fields, project_id=project_id, resource_kind=target_kind, resource_id=res_id)
    out: dict[str, Any] = {"ok": True, "status": "done", "resource_kind": target_kind, "resource_id": res_id, "route": decision.to_dict(), "card": card, "client_effects": [{"type": "refresh_context"}]}
    if project_id is not None:
        out["project_id"] = project_id
    return out


async def _handle_code_ingest(
    session: AsyncSession, ctx: Any, ws: Workspace, decision: IngestRouteDecision,
    *, device_id: int | str | None, role_hint: str | None, name_override: str | None,
) -> dict[str, Any]:
    base_fields = _route_card_fields(decision)
    hub = get_edge_ws_hub()
    if decision.link_type == "code_repo" and hub.has_live_connection(ws.id):
        target_dev_id = int(device_id) if device_id is not None and str(device_id).isdigit() else None
        rpc_res = await hub.dispatch_rpc(
            workspace_id=ws.id,
            method="repo_resolve_or_fetch",
            params={"url": decision.url, "branch": decision.branch or "", "name": name_override or ""},
            device_id=target_dev_id,
            timeout_ms=150_000,
        )
        if not rpc_res.get("ok"):
            err_msg = str(rpc_res.get("message") or "本地边缘设备拉取仓库失败。")
            card = _build_progress_card(
                stage="failed", title="本地仓库导入失败", summary=err_msg, **base_fields,
                error=err_msg, ui_navigate="/settings?tab=devices",
            )
            return {"ok": False, "status": "failed", "error_code": rpc_res.get("error_code"), "route": decision.to_dict(), "card": card}
        res_data = rpc_res.get("result") if isinstance(rpc_res.get("result"), dict) else {}
        file_tree = [str(p) for p in (res_data.get("file_tree") or []) if isinstance(p, str) and p.strip()]
        stack_hints = [str(s) for s in (res_data.get("stack_hints") or res_data.get("stack") or []) if str(s).strip()]
        repo_alias = str(res_data.get("repo_alias") or decision.repo or name_override or decision.host).strip()
        summary_text = str(res_data.get("summary") or f"已通过本地设备同步仓库 {repo_alias}（{len(file_tree)} 个源码文件）。").strip()
        dossier = {
            "name": (name_override or "").strip() or str(res_data.get("name") or decision.repo or repo_alias),
            "provider": decision.provider, "platform_label": decision.platform_label, "repo_url": decision.url,
            "owner": decision.owner, "repo": decision.repo or repo_alias,
            "default_branch": str(res_data.get("branch") or decision.branch or "main"),
            "summary": summary_text, "stack": stack_hints, "file_tree_sample": file_tree[:200],
            "source_kind": "edge_wss_repo", "file_kind": decision.provider, "fetch_mode": "edge_wss_local",
            "fetch_status": "live_edge", "source_ready": True, "repo_alias": repo_alias,
            "source_origin": str(res_data.get("source_origin") or "edge_managed_clone"),
            "commit_sha": str(res_data.get("commit_sha") or ""),
        }
        proj, _ = await upsert_scanned_project_and_memories(
            session, ws, dossier, repo_url=decision.url, owner=decision.owner, repo=decision.repo or repo_alias,
            kind=decision.provider, name_override=name_override,
        )
        sess_id = getattr(ctx, "session_id", None)
        if sess_id is not None:
            study_sess = await session.get(StudySession, int(sess_id))
            if study_sess is not None and study_sess.workspace_id == ws.id:
                study_sess.context = {**(study_sess.context or {}), "project_id": proj.id, "last_imported_project_id": proj.id}
                await session.flush()
        card = _build_progress_card(
            stage="done", title=f"已同步本地仓库：{proj.name}", summary=summary_text, **base_fields,
            project_id=proj.id, resource_kind="project", resource_id=proj.id,
        )
        return {
            "ok": True, "status": "done", "project_id": proj.id, "repo_alias": repo_alias,
            "source_ready": True, "file_count": len(file_tree), "route": decision.to_dict(),
            "card": card, "client_effects": [{"type": "refresh_context"}],
        }

    if decision.link_type == "code_repo":
        dev_state = await _lookup_workspace_device(session, ws.id, device_id=device_id)
        err_code = "DEVICE_OFFLINE" if dev_state["paired"] else "DEVICE_REQUIRED"
        msg = (
            "已配对的本地设备当前未建立实时 WSS 连接，无法拉取代码仓库（零源码上云约束：云端禁止直接抓取代码仓库）。请先在本地终端执行 `interviewbuddy daemon start` 后重试。"
            if err_code == "DEVICE_OFFLINE"
            else "尚未配对并启动本地边缘守护进程，无法导入代码仓库（零源码上云约束：代码仅在本地设备拉取与解析）。请前往 `/settings?tab=devices` 完成配对并运行 `interviewbuddy daemon start`。"
        )
        card = _build_progress_card(
            stage="failed",
            title="本地边缘设备未在线，无法导入代码仓库",
            summary=msg,
            **base_fields,
            device_required=not bool(dev_state["paired"]),
            ui_navigate="/settings?tab=devices",
            guidance_zh="在本地终端运行 `interviewbuddy daemon start` 建立实时 WSS 隧道后重试。",
            error=msg,
        )
        return {
            "ok": False,
            "status": "failed",
            "error_code": err_code,
            "device_required": not bool(dev_state["paired"]),
            "ui_navigate": "/settings?tab=devices",
            "route": decision.to_dict(),
            "card": card,
        }

    if decision.link_type == "code_profile" and decision.cloud_reachable:
        bundle = await fetch_external_source_bundle(
            decision.to_legacy_parsed_dict(), transport=_TEST_TRANSPORT, workspace_id=ws.id,
            account_id=getattr(ctx, "account_id", None), is_owner=bool(getattr(ctx, "is_owner", False)),
        )
        top_repos = list((bundle.get("extra_meta") or {}).get("top_repos") or [])[:3]
        if top_repos:
            card = _build_progress_card(
                stage="shallow_ready", title=f"已发现 {decision.owner} 的 Top {len(top_repos)} 活跃仓库",
                summary="请选择要导入的仓库（或一键导入全部 Top 3）继续在本地设备深度拉取与分析。", **base_fields, repo_choices=top_repos,
            )
            return {"ok": True, "status": "shallow_ready", "route": decision.to_dict(), "repo_choices": top_repos, "card": card}

    dev_state = await _lookup_workspace_device(session, ws.id, device_id=device_id)
    task_id: str | None = None
    if dev_state["paired"]:
        task_row = await _enqueue_ingest_device_task(
            session,
            workspace_id=ws.id,
            account_id=getattr(ctx, "account_id", None) or getattr(ws, "owner_account_id", None),
            device_id=dev_state["device_id"],
            decision=decision,
        )
        if task_row is not None:
            task_id = getattr(task_row, "id", None) or (task_row.get("id") if isinstance(task_row, dict) else None)

    if dev_state["paired"] and dev_state["online"] and task_id is not None:
        card = _build_progress_card(
            stage="cloning", title=f"已下发本地设备安全拉取：{decision.repo or decision.host}",
            summary="本地设备在线，正在执行 source.import_url（只拉取、不执行仓库代码）。", **base_fields, task_id=task_id,
        )
        return {"ok": True, "status": "queued", "task_id": task_id, "route": decision.to_dict(), "card": card}

    if decision.cloud_reachable and decision.owner and decision.repo:
        dossier = await scan_external_project_url(
            decision.url, role_hint=(role_hint or ws.target_role), workspace_id=ws.id,
            account_id=getattr(ctx, "account_id", None), is_owner=bool(getattr(ctx, "is_owner", False)), transport=_TEST_TRANSPORT,
        )
        if dossier.get("fetch_status") == "live":
            proj, _ = await upsert_scanned_project_and_memories(
                session, ws, dossier, repo_url=decision.url, owner=decision.owner, repo=decision.repo, kind=decision.provider, name_override=name_override,
            )
            await session.flush()
            summary = f"已生成 {decision.platform_label} 云端浅卡" + ("；已排队等待本地设备上线后全量深度分析。" if dev_state["paired"] else "；配对本地设备后可进行全量源码深度分析。")
            card = _build_progress_card(
                stage="shallow_ready", title=f"浅卡已就绪：{proj.name}", summary=summary, **base_fields,
                task_id=task_id, project_id=proj.id, resource_kind="project", resource_id=proj.id,
                queued_offline=bool(dev_state["paired"]), device_required=not bool(dev_state["paired"]), ui_navigate="/settings/devices",
            )
            return {"ok": True, "status": "shallow_ready", "task_id": task_id, "project_id": proj.id, "route": decision.to_dict(), "card": card, "client_effects": [{"type": "refresh_context"}]}

    proj = await _create_placeholder_project(session, ws, decision, task_id=task_id)
    summary = (
        "本地设备当前离线，任务已排队并创建占位项目卡，电脑上线后将自动拉取并生成深度卡。"
        if dev_state["paired"]
        else "该代码链接需在本地设备运行 source.import_url，请先前往设置页配对本地设备。"
    )
    card = _build_progress_card(
        stage="queued_offline", title=f"等待本地设备拉取：{proj.name}", summary=summary, **base_fields,
        task_id=task_id, project_id=proj.id, resource_kind="project", resource_id=proj.id,
        queued_offline=True, device_required=not bool(dev_state["paired"]), ui_navigate="/settings/devices",
    )
    return {"ok": True, "status": "queued_offline", "task_id": task_id, "project_id": proj.id, "route": decision.to_dict(), "card": card, "client_effects": [{"type": "refresh_context"}]}


async def ingest_start_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, IngestStartArgs) else IngestStartArgs.model_validate(params)
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        raise ValueError("工作区不存在。")

    try:
        decision = classify_ingest_url(args.url)
    except ValueError as exc:
        return {"ok": False, "status": "failed", "error": str(exc), "card": _build_progress_card(stage="failed", title="链接校验失败", summary=str(exc), url=args.url, error=str(exc))}

    if decision.execution_location == "browser_extension_or_screenshot":
        card = _build_progress_card(
            stage="login_wall", title=f"{decision.platform_label} 需要本人浏览器抓取或截图导入", summary=decision.guidance_zh,
            **_route_card_fields(decision),
            target_resource_kind=decision.target_resource_kind if args.target_kind == "auto" else args.target_kind,
            guidance_zh=decision.guidance_zh, fallback_actions=decision.fallback_actions,
        )
        return {"ok": True, "status": "login_wall", "route": decision.to_dict(), "card": card}

    if decision.execution_location == "cloud":
        target_kind = decision.target_resource_kind if args.target_kind == "auto" else args.target_kind
        return await _persist_static_webpage(session, ws, decision, target_kind=target_kind, name_override=args.name, role_hint=args.role_hint)

    return await _handle_code_ingest(session, ctx, ws, decision, device_id=args.device_id, role_hint=args.role_hint, name_override=args.name)


async def ingest_select_repos_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, IngestSelectReposArgs) else IngestSelectReposArgs.model_validate(params)
    results = [await ingest_start_wf(session, ctx, IngestStartArgs(url=u, device_id=args.device_id, role_hint=args.role_hint)) for u in args.urls[:3]]
    ok_count = sum(1 for r in results if r.get("ok"))
    task_ids = [r["task_id"] for r in results if r.get("task_id")]
    project_ids = [r["project_id"] for r in results if r.get("project_id")]
    stage = "cloning" if task_ids else ("done" if project_ids else ("shallow_ready" if ok_count else "failed"))
    card = _build_progress_card(
        stage=stage,
        title=f"已提交 {len(results)} 个仓库导入任务", summary=f"成功调度 {ok_count}/{len(results)} 个仓库。",
        url=args.profile_url or (args.urls[0] if args.urls else ""), link_type="code_profile", execution_location="device",
    )
    return {
        "ok": ok_count > 0, "status": "ok" if ok_count > 0 else "failed",
        "results": results, "task_ids": task_ids, "project_ids": project_ids, "card": card,
    }


async def ingest_poll_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, IngestPollArgs) else IngestPollArgs.model_validate(params)
    row = await _load_device_task_row(session, _ws_id(ctx), args.task_id)
    if row is None:
        return {"ok": False, "status": "failed", "task_id": args.task_id, "card": _build_progress_card(stage="failed", title="未找到导入任务", summary=f"任务 #{args.task_id} 不存在。", task_id=args.task_id, error="TASK_NOT_FOUND")}

    if isinstance(row, dict):
        status = str(row.get("status") or "queued")
        pjson = dict(row.get("params") or row.get("params_json") or {})
        prog_json = dict(row.get("progress") or row.get("progress_json") or {})
        rjson = dict(row.get("result") or row.get("result_json") or {})
        err_msg = row.get("error_message")
    else:
        status = str(getattr(row, "status", "queued") or "queued")
        pjson = dict(getattr(row, "params_json", None) or {})
        prog_json = dict(getattr(row, "progress_json", None) or {})
        rjson = dict(getattr(row, "result_json", None) or {})
        err_msg = getattr(row, "error_message", None)
    merged_meta = {**prog_json, **rjson}
    stage_map = {
        "queued": "queued_offline", "leased": str(merged_meta.get("stage") or "cloning"),
        "awaiting_local_approval": "analyzing_url", "awaiting_user_auth": "awaiting_user_auth",
        "done": "done", "failed": "failed", "rejected": "failed", "expired": "failed",
    }
    stage = stage_map.get(status, "analyzing_url")
    title = "请在授权页输入设备码完成 GitHub 授权" if stage == "awaiting_user_auth" else ("项目深度卡导入完成" if stage == "done" else f"任务状态：{status}")
    summary = _scrub(str(merged_meta.get("summary") or merged_meta.get("error") or err_msg or title))
    raw_err = merged_meta.get("error") or err_msg
    card = _build_progress_card(
        stage=stage, title=title, summary=summary, url=str(pjson.get("url") or ""), task_id=args.task_id,
        project_id=rjson.get("project_id"), resource_id=rjson.get("card_id") or rjson.get("project_id"),
        verification_uri=str(merged_meta.get("verification_uri") or ""), user_code=str(merged_meta.get("user_code") or ""),
        error=_scrub(str(raw_err)) if stage == "failed" and raw_err else None,
    )
    return {"ok": stage != "failed", "status": status, "task_id": args.task_id, "card": card}


async def run_ingest_workflow(session: AsyncSession, ctx: Any, *, action: str = "start", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Direct helper matching `run_workflow('ingest', action=..., payload=...)`."""
    data = dict(payload or {})
    if action == "start":
        return await ingest_start_wf(session, ctx, data)
    if action == "select_repos":
        return await ingest_select_repos_wf(session, ctx, data)
    if action == "poll":
        return await ingest_poll_wf(session, ctx, data)
    raise ValueError(f"Unknown ingest workflow action: {action!r}")


__all__ = [
    "IngestPollArgs", "IngestSelectReposArgs", "IngestStartArgs",
    "ingest_poll_wf", "ingest_select_repos_wf", "ingest_start_wf", "run_ingest_workflow",
]
