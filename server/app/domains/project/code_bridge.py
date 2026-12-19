"""ProjectCodeSourceBridge implementing CodeSourceBridge over DB ProjectAnalysis snapshots & authorized folders."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import time
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.config_control.cloud_source_policy import workspace_allows_source_transfer
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.project.sources import extract_generic_skeleton as _extract_generic_skeleton
from app.domains.project.sources import extract_python_skeleton as _extract_python_skeleton
from app.domains.project.sources import is_safe_source_path
from app.domains.study.authorized_folder import (
    has_authorized_folder,
    list_authorized_folder_files,
    read_authorized_folder_lines,
    search_authorized_folder_files,
)
from app.domains.study.project_evidence import Search, _allowed_path, _snapshot_files, _source_lines
from app.models import Project, ProjectAnalysis
from app.platform.runtime.capabilities import resolve_runtime_capabilities
from app.platform.runtime.profile import get_profile_defaults


def _can_use_session_folder(ctx: Any) -> bool:
    # An ordinary turn can be recorded for replay. Never give it a grant added later.
    return bool(getattr(ctx, "has_ephemeral_code_upload", False)) and has_authorized_folder(
        ctx.workspace_id, ctx.session_id,
    )


def _source_transfer_denied(empty_key: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error_code": "SOURCE_ANALYSIS_LOCAL_ONLY",
        "message": "云端默认不读取源码原文。如需开启本机源码联动，请前往「设置 → 设备与隐私」打开授权开关，并在本机 CLI 对目标目录执行 `--scope source` 授权。",
        "suggestions": ["前往 /settings?tab=devices 开启云端源码联动授权", "本机终端执行 interviewbuddy policy grant-repository <repo_url> --scope source --yes"],
        "ui_navigate": "/settings?tab=devices",
        empty_key: [],
    }


def _number_device_slice(item: Any) -> Any:
    """Match snapshot line labels only when the scrubbed device excerpt still maps 1:1."""
    if not isinstance(item, Mapping) or item.get("found") is False or item.get("excerpt_omitted"):
        return item
    start, end, content = item.get("start_line"), item.get("end_line"), item.get("content")
    if type(start) is not int or type(end) is not int or not (1 <= start <= end < start + 150):
        return item
    if not isinstance(content, str) or not content or content.count("\n") != end - start:
        return item
    numbered = "\n".join(f"{ln}: {line}" for ln, line in enumerate(content.split("\n"), start))
    return {**item, "content": numbered}


def _norm_safe_path(raw: str) -> str:
    norm = str(raw or "").replace("\\", "/").strip().lstrip("/")
    if not norm or ".." in norm.split("/") or not is_safe_source_path(norm) or not _allowed_path(norm):
        raise ValueError(f"不安全或受限制的代码路径：{raw!r}")
    return norm


def _resolve_repo_alias(repo: str | None, proj: Project | None) -> str | None:
    if repo and repo.strip():
        return repo.strip()
    if proj is not None:
        meta = proj.meta if isinstance(proj.meta, dict) else {}
        alias = str(meta.get("repo_alias") or "").strip()
        if alias:
            return alias
        if (proj.repo or "").strip():
            return proj.repo.strip()
        if (proj.name or "").strip():
            return proj.name.strip()
    return None


async def _resolve_project_and_analysis(
    session: AsyncSession,
    ctx: Any,
    repo: str | None = None,
) -> tuple[Project | None, ProjectAnalysis | None]:
    ws_id = int(ctx.workspace_id)
    pid = getattr(ctx, "project_id", None)
    stmt = select(Project).where(Project.workspace_id == ws_id, Project.archived_at.is_(None))
    proj: Project | None = None
    if repo and repo.strip():
        r_clean = repo.strip().lower()
        rows = (await session.scalars(stmt.order_by(Project.id.desc()).limit(20))).all()
        proj = next(
            (
                p
                for p in rows
                if r_clean == str(p.id)
                or r_clean == str((p.meta or {}).get("repo_alias") or "").strip().lower()
                or r_clean in str((p.meta or {}).get("repo_alias") or "").lower()
                or r_clean in (p.name or "").lower()
                or r_clean in (p.repo or "").lower()
                or r_clean in (p.repo_url or "").lower()
            ),
            None,
        )
    elif pid is not None:
        proj = await session.scalar(stmt.where(Project.id == int(pid)))
    else:
        rows = (await session.scalars(stmt.order_by(Project.id.desc()).limit(2))).all()
        proj = rows[0] if len(rows) == 1 else None
    if proj is None:
        return None, None
    aq = select(ProjectAnalysis).where(
        ProjectAnalysis.workspace_id == ws_id,
        ProjectAnalysis.project_id == proj.id,
        or_(
            (ProjectAnalysis.status == "SUCCESS") & (ProjectAnalysis.pipeline_version == "legacy"),
            ProjectAnalysis.report_status.in_(("VALID", "PARTIAL")),
        ),
    ).order_by((ProjectAnalysis.generation == proj.generation).desc())
    if proj.last_seen_sha:
        aq = aq.order_by((func.lower(ProjectAnalysis.source_revision) == proj.last_seen_sha.lower()).desc().nulls_last())
    if proj.latest_valid_analysis_id is not None:
        aq = aq.order_by((ProjectAnalysis.id == proj.latest_valid_analysis_id).desc())
    analysis = await session.scalar(aq.order_by(ProjectAnalysis.id.desc()).limit(1))
    return proj, analysis


def _load_snapshot_lines_map(analysis: ProjectAnalysis, proj: Project, query_terms: str = "") -> dict[str, tuple[str, list[str]]]:
    search = Search.from_question(query_terms or "")
    files, _ = _snapshot_files(analysis, proj, search)
    if files or query_terms:
        return files
    raw_snap = analysis.snapshot if isinstance(analysis.snapshot, dict) else {}
    out: dict[str, tuple[str, list[str]]] = {}
    limits: set[str] = set()
    for rec in (raw_snap.get("files") or [])[:256]:
        if not isinstance(rec, dict):
            continue
        p = rec.get("path")
        txt = rec.get("content")
        if isinstance(p, str) and isinstance(txt, str) and _allowed_path(p):
            lines = _source_lines(txt, limits)
            if lines:
                out[p] = (str(analysis.source_revision or ""), lines)
    return out


async def _dispatch_symbol_slices_batch(
    hub: Any, *, ws_id: int, repo_param: dict[str, Any], slices_in: Sequence[Mapping[str, Any]],
    allow_opt_in: bool, base_extra: dict[str, Any], empty_key: str, include_symbol: bool,
) -> dict[str, Any]:
    sem, deadline = asyncio.Semaphore(4), time.monotonic() + 60.0

    async def _one(sl: Mapping[str, Any]) -> dict[str, Any]:
        async with sem:
            rem_ms = int((deadline - time.monotonic()) * 1000)
            if rem_ms <= 0:
                return {"ok": False, "status": "error", "error_code": "EDGE_RPC_TIMEOUT", "message": "批量读取代码片段超过 60s 总预算。"}
            sl_params: dict[str, Any] = {**repo_param, "path": sl.get("path"), "start_line": sl.get("start_line", 1), "end_line": sl.get("end_line", 80)}
            if include_symbol and str(sl.get("symbol") or "").strip():
                sl_params["symbol"] = str(sl["symbol"]).strip()
            return await hub.dispatch_rpc(
                workspace_id=ws_id, method="read_symbol_slice", params=sl_params,
                timeout_ms=min(15_000, rem_ms), allow_cloud_source_opt_in=allow_opt_in,
            )

    try:
        results = await asyncio.wait_for(asyncio.gather(*(_one(sl) for sl in slices_in[:10])), timeout=60.0)
    except asyncio.TimeoutError:
        return {"ok": False, "status": "error", "error_code": "EDGE_RPC_TIMEOUT", "message": "批量读取代码片段超过 60s 总预算。", empty_key: []}
    for sl_res in results:
        if not sl_res.get("ok"):
            return {**sl_res, empty_key: []}
    return {"ok": True, "transport": "wss", **base_extra, "slices": [_number_device_slice(r.get("result") or {}) for r in results]}


async def _dispatch_via_device_wss(
    session: AsyncSession,
    ctx: Any,
    *,
    repo: str | None,
    proj: Project | None,
    params: dict[str, Any],
    fallback_error_code: str,
    empty_key: str,
) -> dict[str, Any]:
    del fallback_error_code
    ws_id = int(ctx.workspace_id)
    allow_opt_in = await workspace_allows_source_transfer(session, ws_id)
    if not allow_opt_in:
        return _source_transfer_denied(empty_key)
    acct_id = getattr(ctx, "account_id", None)
    resolved_repo = _resolve_repo_alias(repo, proj)
    hub = get_edge_ws_hub()
    if not hub.has_live_connection(ws_id):
        caps = await resolve_runtime_capabilities(session, workspace_id=ws_id, account_id=acct_id)
        if caps.paired_devices:
            return {
                "ok": False,
                "status": "error",
                "error_code": "DEVICE_OFFLINE",
                "message": "已配对的本地设备当前未建立实时 WSS 连接，无法读取本地源码；请在本地终端启动守护进程后重试。",
                "paired_devices": list(caps.paired_devices),
                "suggestions": ["在本地终端运行 `interviewbuddy daemon start`", "或前往 `/settings?tab=devices` 检查设备在线状态"],
                "ui_navigate": "/settings?tab=devices",
                empty_key: [],
            }
        return {
            "ok": False,
            "status": "error",
            "error_code": "DEVICE_REQUIRED",
            "message": "尚未配对并启动本地边缘设备，无法读取本地或仓库源码；请先完成设备配对并启动守护进程。",
            "suggestions": ["前往 `/settings?tab=devices` 配对本地设备", "在本地终端运行 `interviewbuddy daemon start`"],
            "ui_navigate": "/settings?tab=devices",
            empty_key: [],
        }

    op_name = str(params.get("op") or "search_text")
    base_extra = {"project_id": proj.id} if proj is not None else {}
    repo_param = {"repo": resolved_repo} if resolved_repo else {}

    if op_name == "list_tree":
        rpc_res = await hub.dispatch_rpc(
            workspace_id=ws_id,
            method="list_tree",
            params={
                **repo_param,
                "path": str(params.get("path") or ""),
                "max_depth": int(params.get("max_depth") or 3),
                "limit": int(params.get("limit") or 200),
            },
            allow_cloud_source_opt_in=allow_opt_in,
        )
        if not rpc_res.get("ok"):
            return {**rpc_res, empty_key: []}
        res_body = rpc_res.get("result") or {}
        raw_entries = res_body.get("entries") or res_body.get("files") or []
        norm_entries: list[dict[str, Any]] = []
        for entry in raw_entries:
            raw_p = entry if isinstance(entry, str) else (entry.get("path") if isinstance(entry, Mapping) else "")
            p_str = str(raw_p or "").replace("\\", "/").strip().lstrip("/")
            if not p_str or not is_safe_source_path(p_str) or not _allowed_path(p_str):
                continue
            norm_entries.append({"path": p_str} if isinstance(entry, str) else {**dict(entry), "path": p_str})
        return {
            **res_body,
            "ok": True,
            "transport": "wss",
            "elapsed_ms": rpc_res.get("elapsed_ms", 0),
            **base_extra,
            "entries": norm_entries,
        }

    if op_name == "read_skeletons":
        rpc_res = await hub.dispatch_rpc(
            workspace_id=ws_id,
            method="read_skeletons",
            params={**repo_param, "paths": list(params.get("paths") or ())},
            allow_cloud_source_opt_in=allow_opt_in,
        )
        if not rpc_res.get("ok"):
            return {**rpc_res, empty_key: []}
        res_body = rpc_res.get("result") or {}
        return {
            **res_body,
            "ok": True,
            "transport": "wss",
            "elapsed_ms": rpc_res.get("elapsed_ms", 0),
            **base_extra,
            "skeletons": res_body.get("skeletons") or [],
        }

    if op_name == "read_slices":
        slices_in = list(params.get("slices") or ())[:12]
        if any(isinstance(sl, Mapping) and str(sl.get("symbol") or "").strip() for sl in slices_in):
            return await _dispatch_symbol_slices_batch(
                hub, ws_id=ws_id, repo_param=repo_param, slices_in=slices_in,
                allow_opt_in=allow_opt_in, base_extra=base_extra, empty_key=empty_key, include_symbol=True,
            )
        rpc_res = await hub.dispatch_rpc(
            workspace_id=ws_id, method="read_slices", params={**repo_param, "slices": slices_in},
            allow_cloud_source_opt_in=allow_opt_in,
        )
        if not rpc_res.get("ok") and rpc_res.get("error_code") == "DAEMON_UPGRADE_REQUIRED":
            return await _dispatch_symbol_slices_batch(
                hub, ws_id=ws_id, repo_param=repo_param, slices_in=slices_in,
                allow_opt_in=allow_opt_in, base_extra=base_extra, empty_key=empty_key, include_symbol=False,
            )
        if not rpc_res.get("ok"):
            return {**rpc_res, empty_key: []}
        res_body = rpc_res.get("result") or {}
        return {
            **res_body,
            "ok": True,
            "transport": "wss",
            "elapsed_ms": rpc_res.get("elapsed_ms", 0),
            **base_extra,
            "slices": [_number_device_slice(sl) for sl in res_body.get("slices") or []],
        }

    query_text = str(params.get("query") or "").strip()
    search_params = {
        **repo_param,
        "query": query_text,
        "path_prefix": str(params.get("path_prefix") or ""),
        "limit": int(params.get("limit") or 30),
    }
    rpc_res = await hub.dispatch_rpc(workspace_id=ws_id, method="search_text", params=search_params, allow_cloud_source_opt_in=allow_opt_in)
    if not rpc_res.get("ok") and rpc_res.get("error_code") == "DAEMON_UPGRADE_REQUIRED":
        if not query_text:
            return {**rpc_res, empty_key: []}
        rpc_res = await hub.dispatch_rpc(workspace_id=ws_id, method="fast_search", params=search_params, allow_cloud_source_opt_in=allow_opt_in)
    if not rpc_res.get("ok"):
        return {**rpc_res, empty_key: []}
    res_body = rpc_res.get("result") or {}
    return {
        **res_body,
        "ok": True,
        "transport": "wss",
        "elapsed_ms": rpc_res.get("elapsed_ms", 0),
        **base_extra,
        empty_key: res_body.get(empty_key) or res_body.get("matches") or [],
    }


class ProjectCodeSourceBridge:
    """Safe read-only CodeSourceBridge over DB ProjectAnalysis snapshots, live Edge WSS & authorized folders."""

    async def list_tree(
        self,
        session: AsyncSession,
        ctx: Any,
        *,
        repo: str | None = None,
        path: str = "",
        max_depth: int = 3,
        limit: int = 200,
    ) -> dict[str, Any]:
        prefix = path.replace("\\", "/").strip().lstrip("/")
        if prefix and (".." in prefix.split("/") or not is_safe_source_path(prefix.removesuffix("/") + "/a.py")):
            raise ValueError(f"不安全路径前缀：{path!r}")
        proj, analysis = await _resolve_project_and_analysis(session, ctx, repo=repo)
        ws_id = int(ctx.workspace_id)
        sid = getattr(ctx, "session_id", None)
        cap = max(1, min(limit, 500))
        if not await workspace_allows_source_transfer(session, ws_id):
            tree = (proj.meta or {}).get("file_tree_sample", []) if proj is not None else []
            paths = [p for p in tree if isinstance(p, str) and _allowed_path(p) and (not prefix or p.startswith(prefix))]
            if paths:
                return {"ok": True, "project_id": proj.id, "entries": [{"path": p} for p in paths[:cap]], "source": "evidence_card"}
            return _source_transfer_denied("entries")

        if proj is not None and analysis is not None:
            fmap = await asyncio.to_thread(_load_snapshot_lines_map, analysis, proj)
            snap_paths = sorted(fmap.keys())
            if snap_paths:
                if prefix:
                    snap_paths = [p for p in snap_paths if p.startswith(prefix)]
                return {"ok": True, "project_id": proj.id, "entries": [{"path": p} for p in snap_paths[:cap]]}

        if get_edge_ws_hub().has_live_connection(ws_id):
            return await _dispatch_via_device_wss(
                session, ctx, repo=repo, proj=proj,
                params={"op": "list_tree", "path": prefix, "max_depth": max_depth, "limit": limit},
                fallback_error_code="snapshot_unavailable", empty_key="entries",
            )

        if proj is not None and isinstance(proj.meta, dict) and isinstance(proj.meta.get("file_tree_sample"), list):
            sample_paths = [str(p) for p in proj.meta["file_tree_sample"] if isinstance(p, str) and _allowed_path(p)]
            if sample_paths:
                if prefix:
                    sample_paths = [p for p in sample_paths if p.startswith(prefix)]
                return {"ok": True, "project_id": proj.id, "entries": [{"path": p} for p in sample_paths[:cap]]}

        if _can_use_session_folder(ctx):
            result = list_authorized_folder_files(ws_id, sid, prefix=prefix or None, limit=limit)
            if result.get("ok") is True:
                result["entries"] = result.pop("files", None)
            return result

        return await _dispatch_via_device_wss(
            session, ctx, repo=repo, proj=proj,
            params={"op": "list_tree", "path": prefix, "max_depth": max_depth, "limit": limit},
            fallback_error_code="project_not_bound" if proj is None else "snapshot_unavailable",
            empty_key="entries",
        )

    async def read_skeletons(
        self,
        session: AsyncSession,
        ctx: Any,
        *,
        repo: str | None = None,
        paths: Sequence[str] = (),
    ) -> dict[str, Any]:
        if not await workspace_allows_source_transfer(session, int(ctx.workspace_id)):
            return _source_transfer_denied("skeletons")
        clean_paths = [_norm_safe_path(p) for p in paths][:20]
        proj, analysis = await _resolve_project_and_analysis(session, ctx, repo=repo)
        if proj is None or analysis is None:
            return await _dispatch_via_device_wss(
                session, ctx, repo=repo, proj=proj,
                params={"op": "read_skeletons", "paths": clean_paths},
                fallback_error_code="snapshot_unavailable", empty_key="skeletons",
            )
        fmap = await asyncio.to_thread(_load_snapshot_lines_map, analysis, proj)
        if not fmap:
            return await _dispatch_via_device_wss(session, ctx, repo=repo, proj=proj, params={"op": "read_skeletons", "paths": clean_paths}, fallback_error_code="snapshot_unavailable", empty_key="skeletons")
        skeletons: list[dict[str, Any]] = []
        for p in clean_paths:
            hit = fmap.get(p)
            if hit is None:
                continue
            _, lines = hit
            text = "\n".join(lines)
            syms = _extract_python_skeleton(text) if p.endswith(".py") else _extract_generic_skeleton(lines)
            skeletons.append({"path": p, "total_lines": len(lines), "symbols": syms})
        return {"ok": True, "project_id": proj.id, "skeletons": skeletons}

    async def read_slices(
        self,
        session: AsyncSession,
        ctx: Any,
        *,
        repo: str | None = None,
        slices: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        if not await workspace_allows_source_transfer(session, int(ctx.workspace_id)):
            return _source_transfer_denied("slices")
        validated: list[tuple[str, int, int, str | None]] = []
        for sl in slices[:12]:
            p = _norm_safe_path(str(sl.get("path") or ""))
            s_ln = max(1, int(sl.get("start_line") or 1))
            e_ln = max(s_ln, int(sl.get("end_line") or (s_ln + 79)))
            if e_ln - s_ln + 1 > 150:
                raise ValueError("单次代码片段读取上限为 150 行。")
            sym = str(sl.get("symbol") or "").strip() or None
            validated.append((p, s_ln, e_ln, sym))
        proj, analysis = await _resolve_project_and_analysis(session, ctx, repo=repo)
        ws_id = int(ctx.workspace_id)
        sid = getattr(ctx, "session_id", None)
        slice_payloads = [
            {"path": p, "start_line": s, "end_line": e, **({"symbol": sym} if sym else {})}
            for p, s, e, sym in validated
        ]
        if proj is None:
            if _can_use_session_folder(ctx) and not (repo and get_edge_ws_hub().has_live_connection(ws_id)):
                out = []
                for p, s, e, _sym in validated:
                    item = read_authorized_folder_lines(ws_id, sid, path=p, start_line=s, end_line=e)
                    if item.get("ok") is not True:
                        return item
                    out.append(item)
                return {"ok": True, "slices": out}
            return await _dispatch_via_device_wss(
                session, ctx, repo=repo, proj=None,
                params={"op": "read_slices", "slices": slice_payloads},
                fallback_error_code="project_not_bound", empty_key="slices",
            )
        if analysis is None or any(sym for _, _, _, sym in validated) and get_edge_ws_hub().has_live_connection(ws_id):
            return await _dispatch_via_device_wss(
                session, ctx, repo=repo, proj=proj,
                params={"op": "read_slices", "slices": slice_payloads},
                fallback_error_code="snapshot_unavailable", empty_key="slices",
            )
        fmap = await asyncio.to_thread(_load_snapshot_lines_map, analysis, proj)
        if not fmap:
            return await _dispatch_via_device_wss(session, ctx, repo=repo, proj=proj, params={"op": "read_slices", "slices": slice_payloads}, fallback_error_code="snapshot_unavailable", empty_key="slices")
        out_slices: list[dict[str, Any]] = []
        for p, s_ln, e_ln, _sym in validated:
            hit = fmap.get(p)
            if hit is None:
                out_slices.append({"path": p, "found": False, "content": ""})
                continue
            rev, lines = hit
            total = len(lines)
            end_c = min(e_ln, total)
            chunk = [f"{ln}: {lines[ln - 1]}" for ln in range(s_ln, end_c + 1)] if s_ln <= total else []
            out_slices.append({
                "path": p, "found": True, "revision": rev,
                "start_line": s_ln, "end_line": end_c, "total_lines": total, "content": "\n".join(chunk),
            })
        return {"ok": True, "project_id": proj.id, "slices": out_slices}

    async def search_text(
        self,
        session: AsyncSession,
        ctx: Any,
        *,
        repo: str | None = None,
        query: str = "",
        path_prefix: str = "",
        limit: int = 30,
    ) -> dict[str, Any]:
        if not await workspace_allows_source_transfer(session, int(ctx.workspace_id)):
            return _source_transfer_denied("matches")
        q = (query or "").strip()
        if not q:
            raise ValueError("search_text 需要非空 query。")
        prefix = path_prefix.replace("\\", "/").strip().lstrip("/")
        if prefix and (".." in prefix.split("/") or not is_safe_source_path(prefix.removesuffix("/") + "/a.py")):
            raise ValueError(f"不安全路径前缀：{path_prefix!r}")
        proj, analysis = await _resolve_project_and_analysis(session, ctx, repo=repo)
        ws_id = int(ctx.workspace_id)
        sid = getattr(ctx, "session_id", None)
        if proj is None:
            if _can_use_session_folder(ctx) and not (repo and get_edge_ws_hub().has_live_connection(ws_id)):
                result = search_authorized_folder_files(ws_id, sid, query=q, path_prefix=prefix or None, max_results=limit)
                if result.get("ok") is True:
                    result["matches"] = result.pop("items", None)
                return result
            return await _dispatch_via_device_wss(
                session, ctx, repo=repo, proj=None,
                params={"op": "search_text", "query": q, "path_prefix": prefix, "limit": limit},
                fallback_error_code="project_not_bound", empty_key="matches",
            )
        if analysis is None:
            return await _dispatch_via_device_wss(
                session, ctx, repo=repo, proj=proj,
                params={"op": "search_text", "query": q, "path_prefix": prefix, "limit": limit},
                fallback_error_code="snapshot_unavailable", empty_key="matches",
            )
        fmap = await asyncio.to_thread(_load_snapshot_lines_map, analysis, proj)
        if not fmap:
            return await _dispatch_via_device_wss(session, ctx, repo=repo, proj=proj, params={"op": "search_text", "query": q, "path_prefix": prefix, "limit": limit}, fallback_error_code="snapshot_unavailable", empty_key="matches")
        q_low = q.lower()
        matches: list[dict[str, Any]] = []
        cap = max(1, min(limit, 50))
        for p, (_, lines) in sorted(fmap.items()):
            if prefix and not p.startswith(prefix):
                continue
            for idx, line in enumerate(lines, start=1):
                if q_low in line.lower():
                    matches.append({"path": p, "line": idx, "excerpt": line[:240]})
                    if len(matches) >= cap:
                        return {"ok": True, "project_id": proj.id, "matches": matches}
        return {"ok": True, "project_id": proj.id, "matches": matches}
