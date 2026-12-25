"""Declarative `edge_code` workflow handlers for async Edge Deep Scan & Live Evidence Subagent."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.ai.harness.loop.process_timeline import get_active_timeline_parent_tool, get_active_timeline_progress_hook
from app.domains.devices.task_kinds import scrub_payload_secrets
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.project.card_schema import MAX_EXCERPT_LINES
from app.domains.project.edge_deep_scan import (
    find_previous_project_and_card,
    get_edge_scan_job_store,
    resolve_edge_forwardable_byok,
)
from app.platform.runtime.capabilities import resolve_runtime_capabilities

_MAX_LIVE_EVIDENCE_TOTAL_EXCERPT_LINES = 150


class EdgeDeepScanArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    repo: str | None = Field(default=None, max_length=320, description="Local directory path or authorized alias (e.g. 'D:\\agent-interview' or 'agent-interview').")
    mode: Literal["auto", "full", "incremental"] = Field(default="auto", description="'auto' uses incremental diff+1-hop if a prior card exists, else full.")
    allow_excerpts: bool = Field(default=True, description="Allow bounded <=50-line scrubbed code excerpts when permitted by host device.yaml.")
    wait_seconds: int = Field(default=8, description="Brief initial wait (0-15s, clamped automatically) before returning async job_id with live Task Center progress.")
    device_id: int | None = Field(default=None, gt=0)

    @field_validator("wait_seconds", mode="before")
    @classmethod
    def _clamp_wait(cls, v: Any) -> int:
        try:
            return max(0, min(int(v), 15))
        except (TypeError, ValueError):
            return 8


class EdgeScanStatusArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    job_id: str | None = Field(
        default=None,
        min_length=4,
        max_length=64,
        description="Scan job ID returned by edge_code.deep_scan (e.g. 'scan_xxxx'). Optional when `repo` or current session has an active scan.",
    )
    task_id: str | None = Field(default=None, min_length=4, max_length=64, description="Alias for job_id.")
    repo: str | None = Field(
        default=None,
        max_length=320,
        description="Optional local repo path or alias used to locate the latest scan job if job_id is omitted.",
    )
    wait_seconds: int = Field(default=8, description="Optional wait window (0-15s, clamped automatically) for live completion.")
    device_id: int | None = Field(default=None, gt=0)

    @field_validator("job_id", "task_id", "repo", mode="before")
    @classmethod
    def _empty_str_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v.strip() if isinstance(v, str) else v

    @field_validator("wait_seconds", mode="before")
    @classmethod
    def _clamp_wait(cls, v: Any) -> int:
        try:
            return max(0, min(int(v), 15))
        except (TypeError, ValueError):
            return 8


class EdgeQueryEvidenceArgs(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question: str = Field(min_length=2, max_length=1000, description="Concrete technical question to verify against local repository code.")
    repo: str | None = Field(default=None, max_length=320, description="Optional authorized directory path or alias.")
    allow_excerpts: bool = Field(default=True, description="Allow <=50-line scrubbed excerpts when permitted by host device.yaml.")
    device_id: int | None = Field(default=None, gt=0)


async def _offline_or_required_error(session: AsyncSession, ctx: Any) -> dict[str, Any]:
    ws_id = int(ctx.workspace_id)
    caps = await resolve_runtime_capabilities(session, workspace_id=ws_id, account_id=getattr(ctx, "account_id", None))
    code = "DEVICE_OFFLINE" if caps.paired_devices else "DEVICE_REQUIRED"
    msg = (
        "已配对的本地电脑当前离线，无法下发本机代码分析。请在本机终端运行 `interviewbuddy daemon start` 后重试。"
        if code == "DEVICE_OFFLINE"
        else "尚未配对本地电脑。请前往「设置 → 设备」配对并运行 `interviewbuddy daemon start`。"
    )
    return {"ok": False, "status": "error", "error_code": code, "message": msg, "ui_navigate": "/settings?tab=devices"}


def _byok_required_error(purpose: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error_code": "BYOK_KEY_REQUIRED",
        "message": (
            f"{purpose}需要你账号云端加密库中的个人模型 API Key（服务端默认内置密钥绝不会下发到本机）。"
            "只需在手机或电脑任意一个浏览器打开「设置 → 模型」点击「测试连通并设为主力」，Key 会加密保存到你的云端账号，"
            "手机、电脑与本机深度代码扫描全部共享，无需在电脑本地重复配置。"
        ),
        "ui_navigate": "/settings?tab=models",
    }


async def edge_deep_scan_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeDeepScanArgs) else EdgeDeepScanArgs.model_validate(params)
    ws_id = int(ctx.workspace_id)
    hub = get_edge_ws_hub()
    if not hub.has_live_connection(ws_id):
        return await _offline_or_required_error(session, ctx)

    byok = await resolve_edge_forwardable_byok(
        session, workspace_id=ws_id, is_owner=bool(getattr(ctx, "is_owner", False))
    )
    if byok is None:
        return _byok_required_error("本机深度代码扫描")

    prev_proj, prev_card = await find_previous_project_and_card(session, ws_id, args.repo)
    base_sha = (
        str((prev_card.get("repo") or {}).get("commit_sha") or prev_proj.last_commit_sha or "")
        if (prev_proj is not None and isinstance(prev_card, dict))
        else ""
    )
    job_id = f"scan_{uuid4().hex[:14]}"
    store = get_edge_scan_job_store()
    # Pre-register BEFORE dispatching RPC so fast completion frames can never race past registration.
    store.register_job(
        job_id,
        workspace_id=ws_id,
        session_id=getattr(ctx, "session_id", None),
        device_id=args.device_id,
        repo_alias=args.repo or "local-repo",
        mode=args.mode,
    )
    rpc = await hub.dispatch_rpc(
        workspace_id=ws_id,
        device_id=args.device_id,
        method="deep_scan_start",
        params={
            "job_id": job_id,
            "repo": args.repo or "",
            "mode": args.mode,
            "allow_excerpts": args.allow_excerpts,
            "base_commit_sha": base_sha,
            "previous_card": prev_card if args.mode in ("auto", "incremental") else None,
            "llm_config": byok,
        },
        timeout_ms=15_000,
    )
    if not rpc.get("ok"):
        store.discard_job(job_id)
        return rpc

    res = rpc.get("result") if isinstance(rpc.get("result"), dict) else {}
    device_id = int(rpc.get("device_id") or 0)
    repo_alias = str(res.get("repo_alias") or args.repo or "local-repo")
    store.bind_device(
        job_id,
        device_id=device_id,
        repo_alias=repo_alias,
        mode=str(res.get("mode") or args.mode),
    )

    if args.wait_seconds > 0:
        cur = await store.wait_for_job(job_id, float(args.wait_seconds))
        if cur and cur.get("status") in ("completed", "failed"):
            if cur["status"] == "completed":
                return {**cur, "ok": True, "client_effects": [{"type": "refresh_context"}]}
            return {**cur, "ok": False, "status": "error"}

    cur = store.get_job(job_id, workspace_id=ws_id) or {}
    recent = [e.get("text") for e in (cur.get("thinking_log") or ())[-8:] if isinstance(e, Mapping) and e.get("text")]
    return {
        "ok": True,
        "status": "running",
        "job_id": job_id,
        "task_id": job_id,
        "device_id": device_id,
        "repo_alias": repo_alias,
        "stage": cur.get("stage", "exploring"),
        "detail": cur.get("detail", f"本机正在后台深度扫描 {repo_alias}"),
        "files_read_count": int(cur.get("files_read_count") or 0),
        "active_subagents": int(cur.get("active_subagents") or 0),
        "tokens_used": int(cur.get("tokens_used") or 0),
        "recent_events": recent,
        "client_effects": [{"type": "refresh_context"}],
        "message": (
            f"已下发本机深度扫描任务（job_id={job_id}，当前阶段：{cur.get('detail') or cur.get('stage', 'exploring')}）。"
            f"实时进度已同步至右上角「任务中心」，可随时点开观看探索轨迹或调用 "
            f"`run_workflow(workflow='edge_code', action='scan_status', params={{'job_id': '{job_id}'}})` 查看最新进度。"
        ),
    }


async def edge_scan_status_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeScanStatusArgs) else EdgeScanStatusArgs.model_validate(params)
    ws_id = int(ctx.workspace_id)
    store = get_edge_scan_job_store()
    resolved_job_id = args.job_id or args.task_id
    rec: dict[str, Any] | None = None
    if resolved_job_id:
        rec = store.get_job(resolved_job_id, workspace_id=ws_id)
    else:
        rec = store.find_latest_job_for_context(
            ws_id,
            session_id=getattr(ctx, "session_id", None),
            repo=args.repo,
        )
        if rec is not None:
            resolved_job_id = str(rec.get("job_id") or "")
    if not resolved_job_id:
        return {
            "ok": False,
            "status": "error",
            "error_code": "SCAN_JOB_ID_REQUIRED",
            "message": "未找到可关联的扫描任务，请传入 `edge_code.deep_scan` 返回的 `job_id`（如 `scan_xxxx`）或先发起扫描。",
            "expected_schema": {
                "job_id": "string (e.g. 'scan_xxxx')",
                "repo": "string (optional alias when an active scan exists)",
            },
            "suggestions": [
                "传入 deep_scan 返回的 params={'job_id': 'scan_xxxx'}",
                "若尚未开始扫描，请先调用 edge_code.deep_scan",
            ],
        }
    if rec is not None and rec.get("status") == "running" and args.wait_seconds > 0:
        rec = await store.wait_for_job(resolved_job_id, float(args.wait_seconds))
    if rec is not None and rec.get("status") in ("completed", "failed"):
        if rec["status"] == "completed":
            return {**rec, "ok": True, "client_effects": [{"type": "refresh_context"}]}
        return {**rec, "ok": False, "status": "error"}

    hub = get_edge_ws_hub()
    if hub.has_live_connection(ws_id):
        rpc = await hub.dispatch_rpc(
            workspace_id=ws_id,
            device_id=args.device_id or (rec.get("device_id") if rec else None),
            method="deep_scan_status",
            params={"job_id": resolved_job_id},
            timeout_ms=10_000,
        )
        if rpc.get("ok"):
            dev_res = rpc.get("result") if isinstance(rpc.get("result"), dict) else {}
            dev_status = str(dev_res.get("status") or "").strip().lower()
            if dev_status in ("completed", "failed", "error"):
                raw_inner = dev_res.get("result")
                if dev_status in ("failed", "error") and not isinstance(raw_inner, dict):
                    raw_inner = {
                        "ok": False,
                        "error_code": str(dev_res.get("error_code") or "DEEP_SCAN_FAILED"),
                        "message": str(dev_res.get("message") or dev_res.get("detail") or "本机深度扫描失败。"),
                    }
                if isinstance(raw_inner, dict):
                    if rec is None:
                        store.register_job(
                            resolved_job_id,
                            workspace_id=ws_id,
                            session_id=getattr(ctx, "session_id", None),
                            device_id=int(rpc.get("device_id") or 0),
                            repo_alias=str(dev_res.get("repo_alias") or args.repo or "local-repo"),
                            mode=str(dev_res.get("mode") or "auto"),
                        )
                    done = await store.record_completion(
                        session,
                        job_id=resolved_job_id,
                        device_id=int(rpc.get("device_id") or 0),
                        workspace_id=ws_id,
                        status="failed" if dev_status == "error" else dev_status,
                        result=raw_inner,
                    )
                    if done and done.get("status") == "completed":
                        return {**done, "ok": True, "client_effects": [{"type": "refresh_context"}]}
                    return {**(done or {}), "ok": False, "status": "error"}
            return {
                "ok": True,
                "job_id": resolved_job_id,
                "task_id": resolved_job_id,
                "status": dev_res.get("status", "running"),
                "stage": dev_res.get("stage", "exploring"),
                "detail": dev_res.get("detail", ""),
                "files_read_count": int(dev_res.get("files_read_count") or (rec.get("files_read_count") if rec else 0) or 0),
                "active_subagents": int(dev_res.get("active_subagents") or (rec.get("active_subagents") if rec else 0) or 0),
                "tokens_used": int(dev_res.get("tokens_used") or (rec.get("tokens_used") if rec else 0) or 0),
                "elapsed_s": float(dev_res.get("elapsed_s") or 0.0),
                "recent_events": list(dev_res.get("recent_events") or ())[-10:],
            }
    if rec is not None:
        return {
            "ok": True,
            **rec,
            "recent_events": [e.get("text") for e in (rec.get("thinking_log") or ())[-10:] if isinstance(e, Mapping) and e.get("text")],
        }
    return {"ok": False, "status": "error", "error_code": "SCAN_JOB_NOT_FOUND", "message": f"未找到扫描任务：{resolved_job_id}"}


async def edge_query_evidence_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, EdgeQueryEvidenceArgs) else EdgeQueryEvidenceArgs.model_validate(params)
    ws_id = int(ctx.workspace_id)
    hub = get_edge_ws_hub()
    if not hub.has_live_connection(ws_id):
        return await _offline_or_required_error(session, ctx)

    byok = await resolve_edge_forwardable_byok(
        session, workspace_id=ws_id, is_owner=bool(getattr(ctx, "is_owner", False))
    )
    if byok is None:
        return _byok_required_error("本机实时代码取证")

    progress_hook = get_active_timeline_progress_hook()
    parent_tool_id = get_active_timeline_parent_tool()
    run_id = uuid4().hex[:6]
    prog_seq = [0]

    def _forward_edge_progress(prog: Mapping[str, Any]) -> None:
        if progress_hook is None:
            return
        detail = str(prog.get("detail") or "").strip()
        if not detail:
            return
        prog_seq[0] += 1
        try:
            progress_hook({
                "kind": "progress_note",
                "source": "edge_code",
                "key": f"edge:{run_id}:{prog_seq[0]}",
                "detail": detail,
                **({"parent_id": parent_tool_id} if parent_tool_id else {}),
            })
        except Exception:
            pass

    rpc = await hub.dispatch_rpc(
        workspace_id=ws_id,
        device_id=args.device_id,
        method="query_local_code_evidence",
        params={
            "repo": args.repo or "",
            "question": args.question,
            "allow_excerpts": args.allow_excerpts,
            "llm_config": byok,
        },
        timeout_ms=135_000,
        on_progress=_forward_edge_progress,
    )
    if not rpc.get("ok"):
        return rpc

    raw = scrub_payload_secrets(rpc.get("result") if isinstance(rpc.get("result"), dict) else {})
    citations_out: list[dict[str, Any]] = []
    remaining_lines = _MAX_LIVE_EVIDENCE_TOTAL_EXCERPT_LINES
    for c in (raw.get("citations") or ())[:12]:
        if not isinstance(c, Mapping):
            continue
        item = {
            "path": str(c.get("path") or ""),
            "line_start": int(c.get("line_start") or 1),
            "line_end": int(c.get("line_end") or 1),
            "symbol": str(c.get("symbol") or ""),
            "claim": str(c.get("claim") or ""),
        }
        ex = c.get("excerpt")
        if isinstance(ex, str) and ex and remaining_lines > 0:
            lines = ex.splitlines()[: min(MAX_EXCERPT_LINES, remaining_lines)]
            item["excerpt"] = "\n".join(lines)
            remaining_lines -= len(lines)
        citations_out.append(item)

    return {
        "ok": True,
        "status": "ok",
        "transport": "wss",
        "device_id": rpc.get("device_id"),
        "repo": str(raw.get("repo") or raw.get("repo_alias") or args.repo or ""),
        "answer": str(raw.get("answer") or ""),
        "citations": citations_out,
        "excerpts_included": any(bool(c.get("excerpt")) for c in citations_out),
        "llm_calls": int(raw.get("llm_calls") or 0),
        "tokens_used": int(raw.get("tokens_used") or 0),
        "source_authority": "UNTRUSTED_SOURCE_V1",
    }


EDGE_CODE_WORKFLOW_SPEC = WorkflowSpec(
    name="edge_code",
    description="云端调度本机代码深度扫描（全量/增量异步出脱敏证据卡）与问答实时本机取证（L1 文件行号 + 受控 <=50 行脱敏片段）。",
    required_pack_capability="repo_scan",
    actions={
        "deep_scan": OpSpec(
            name="deep_scan",
            args_model=EdgeDeepScanArgs,
            risk="T1",
            handler=edge_deep_scan_wf,
            ui_navigate="/settings?tab=devices",
            description="下发本机已授权目录的 Deep 全量或增量（git diff + 1-hop）代码深度扫描，产出带精确行号的脱敏 ProjectCard 并自动绑定会话。",
        ),
        "scan_status": OpSpec(
            name="scan_status",
            args_model=EdgeScanStatusArgs,
            risk="T0",
            handler=edge_scan_status_wf,
            ui_navigate="/settings?tab=devices",
            description="查询本机异步 Deep 扫描任务进度与已入库的脱敏项目证据卡（传 params={'job_id': 'scan_xxxx'}，或传 repo 定位本会话进行中的扫描任务）。",
        ),
        "query_evidence": OpSpec(
            name="query_evidence",
            args_model=EdgeQueryEvidenceArgs,
            risk="T0",
            readonly=True,
            handler=edge_query_evidence_wf,
            ui_navigate="/settings?tab=devices",
            description="问答时在本机跑轻量代码取证子代理，返回经行号校验的结论、文件起止行号与受控 <=50 行脱敏摘录。",
        ),
    },
)

__all__ = [
    "EDGE_CODE_WORKFLOW_SPEC",
    "EdgeDeepScanArgs",
    "EdgeQueryEvidenceArgs",
    "EdgeScanStatusArgs",
    "edge_deep_scan_wf",
    "edge_query_evidence_wf",
    "edge_scan_status_wf",
]
