"""Tier 0 read-only local repository exploration tools."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from codekit import LocalRepoSourceProvider
from codekit.exec_readonly import run_readonly_command as codekit_run_readonly
from codekit.fast_repo import build_zero_index_repo_map, fast_grep_repo
from codekit.sources import redact_source

from interviewbuddy_cli.local_agent_tools_types import LocalAgentContext
from interviewbuddy_cli.local_policy import evaluate_edge_path_access, load_device_policy
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scrub_outbound_payload,
)

_MAX_SLICE_LINES = 200
_MAX_SLICES_PER_CALL = 12


def _resolve_code_repo(ctx: LocalAgentContext, repo_arg: str | None) -> tuple[Path | None, dict[str, Any] | None]:
    if ctx.repo_root_override is not None:
        root = ctx.repo_root_override.resolve()
        chk = check_privacy_blocklist(root, home_dir=ctx.home_dir)
        if not chk.allowed:
            return None, {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
        return root, None
    policy = load_device_policy(ctx.ib_home)
    dec = evaluate_edge_path_access(policy, repo=repo_arg, ib_home=ctx.ib_home, home_dir=ctx.home_dir)
    if not dec.allowed or dec.resolved_path is None:
        return None, {
            "ok": False,
            "error_code": dec.error_code or "REPO_NOT_FOUND",
            "message": dec.message or f"Repository not found in authorized or managed roots: {repo_arg or '(default)'}",
        }
    repo_root = dec.resolved_path.resolve()
    chk = check_privacy_blocklist(repo_root, home_dir=ctx.home_dir)
    if not chk.allowed:
        return None, {"ok": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
    return repo_root, None


async def _tool_code_list_tree(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    rel_path = str(params.get("path") or "").strip()
    max_depth = max(1, min(int(params.get("max_depth") or 3), 8))
    limit = max(1, min(int(params.get("limit") or 180), 400))
    rmap = await asyncio.to_thread(
        lambda: build_zero_index_repo_map(
            repo_root, path_prefix=rel_path, max_depth=max_depth, limit=limit
        )
    )
    entries = [
        e
        for e in (rmap.get("entries") or ())
        if e.get("path") and check_privacy_blocklist(repo_root / str(e["path"]), home_dir=ctx.home_dir).allowed
    ]
    hotspots = [
        h
        for h in (rmap.get("hotspot_files") or ())
        if h.get("path") and check_privacy_blocklist(repo_root / str(h["path"]), home_dir=ctx.home_dir).allowed
    ]
    key_files = [
        kf
        for kf in (rmap.get("key_files") or ())
        if check_privacy_blocklist(repo_root / str(kf), home_dir=ctx.home_dir).allowed
    ]
    return scrub_outbound_payload(
        {
            "ok": True,
            "repo": repo_root.name,
            "total": int(rmap.get("total") or len(entries)),
            "languages": rmap.get("languages") or [],
            "directory_summary": rmap.get("directory_summary") or [],
            "key_files": key_files,
            "hotspot_files": hotspots,
            "entries": entries[:limit],
            "truncated": bool(rmap.get("truncated")),
        }
    )


async def _tool_code_read_skeletons(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    raw_paths = params.get("paths") or []
    if not isinstance(raw_paths, list) or not raw_paths:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "`paths` must be a non-empty list."}
    safe_paths: list[str] = []
    for raw_p in raw_paths[:12]:
        rel = str(raw_p or "").replace("\\", "/").strip().lstrip("/")
        if not rel or ".." in rel.split("/"):
            continue
        full = (repo_root / rel).resolve(strict=False)
        if repo_root not in full.parents and full != repo_root:
            continue
        if not check_privacy_blocklist(full, home_dir=ctx.home_dir).allowed:
            continue
        safe_paths.append(rel)
    if not safe_paths:
        return {"ok": False, "error_code": "NO_ALLOWED_PATHS", "message": "No valid non-blocked paths provided."}
    res = await asyncio.to_thread(
        LocalRepoSourceProvider(repo_root, allow_excerpts=True).read_skeletons,
        paths=safe_paths, inspect_source=ctx.inspect_slice if ctx.mode == "local_cli" else None,
    )
    return scrub_outbound_payload({"ok": True, "repo": repo_root.name, "skeletons": res.get("skeletons") or []})


async def _tool_code_read_slices(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    raw_slices = params.get("slices") or []
    if not isinstance(raw_slices, list) or not raw_slices:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "`slices` must be a non-empty list."}
    out_slices: list[dict[str, Any]] = []
    for item in raw_slices[:_MAX_SLICES_PER_CALL]:
        if not isinstance(item, Mapping):
            continue
        rel = str(item.get("path") or "").replace("\\", "/").strip().lstrip("/")
        if not rel or ".." in rel.split("/"):
            out_slices.append({"path": rel, "found": False, "error": "invalid_path"})
            continue
        full = (repo_root / rel).resolve(strict=False)
        if repo_root not in full.parents or not full.is_file():
            out_slices.append({"path": rel, "found": False})
            continue
        chk = check_privacy_blocklist(full, home_dir=ctx.home_dir)
        if not chk.allowed:
            out_slices.append({"path": rel, "found": False, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE})
            continue
        source = full.read_text(encoding="utf-8", errors="replace")
        lines = source.splitlines()
        total = len(lines)
        start_l = max(1, min(int(item.get("start_line") or 1), max(1, total)))
        end_l = max(start_l, min(int(item.get("end_line") or (start_l + 79)), total, start_l + _MAX_SLICE_LINES - 1))
        if ctx.inspect_slice is not None and ctx.mode == "local_cli":
            ctx.inspect_slice(rel, source, start_l, end_l)
        numbered = "\n".join(f"{ln}: {lines[ln - 1]}" for ln in range(start_l, end_l + 1)) if total > 0 else ""
        out_slices.append(
            {
                "path": rel,
                "found": True,
                "start_line": start_l,
                "end_line": end_l,
                "total_lines": total,
                "content": scrub_outbound_payload(redact_source(numbered)),
            }
        )
    return {"ok": True, "repo": repo_root.name, "slices": out_slices}


async def _tool_code_search_text(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    query = str(params.get("query") or "").strip()
    if not query:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "`query` must be non-empty."}
    path_prefix = str(params.get("path_prefix") or "").replace("\\", "/").strip().lstrip("/")
    limit = max(1, min(int(params.get("limit") or 30), 60))
    is_regex = bool(params.get("is_regex"))

    # Zero-index fast path (`git grep` / bounded scan; obeys .gitignore, zero SQLite).
    def _fast_search() -> dict[str, Any]:
        res = fast_grep_repo(
            repo_root,
            query,
            path_prefix=path_prefix,
            is_regex=is_regex,
            limit=limit,
            timeout=15.0,
            allowed=lambda p: check_privacy_blocklist(p, home_dir=ctx.home_dir).allowed,
        )
        inspect = ctx.inspect_slice if ctx.mode == "local_cli" else None
        if inspect and res.get("ok"):
            by_path: dict[str, list[int]] = {}
            for hit in res.get("matches") or ():
                hp = str(hit.get("path") or "")
                ln = int(hit.get("line") or 0)
                if hp and ln > 0:
                    by_path.setdefault(hp, []).append(ln)
            for hp, lines in by_path.items():
                full = (repo_root / hp).resolve(strict=False)
                if repo_root in full.parents and full.is_file():
                    with suppress(OSError):
                        inspect(hp, full.read_text(encoding="utf-8", errors="replace"), min(lines), max(lines))
        return res

    res = await asyncio.to_thread(_fast_search)
    if not res.get("ok"):
        return scrub_outbound_payload(res)
    return scrub_outbound_payload(
        {
            "ok": True,
            "repo": repo_root.name,
            "query": query,
            "engine": res.get("engine", "git_grep"),
            "truncated": bool(res.get("truncated")),
            "matches": res.get("matches") or [],
        }
    )


async def _tool_explore_subagent(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    if ctx.subagent_runner is None:
        return {
            "ok": False,
            "error_code": "SUBAGENT_UNAVAILABLE",
            "message": "Subagent delegation is not enabled in this execution context; explore directly using code tools.",
        }
    goal = str(params.get("goal") or "").strip()
    if not goal:
        return {"ok": False, "error_code": "INVALID_PARAMS", "message": "`goal` must be a non-empty exploration objective."}
    raw_focus = params.get("focus_paths")
    focus_paths = [
        str(p).replace("\\", "/").strip().lstrip("/")
        for p in (raw_focus if isinstance(raw_focus, list) else [])
        if str(p or "").strip()
    ][:12]
    return await ctx.subagent_runner(goal, focus_paths)


async def _tool_code_git_history(ctx: LocalAgentContext, params: Mapping[str, Any]) -> dict[str, Any]:
    repo_root, err = _resolve_code_repo(ctx, str(params.get("repo") or "") or None)
    if err is not None or repo_root is None:
        return err or {"ok": False, "error_code": "REPO_NOT_FOUND", "message": "Repo not found."}
    limit = max(1, min(int(params.get("limit") or 15), 30))
    res = await asyncio.to_thread(
        codekit_run_readonly,
        repo_root,
        ["git", "log", f"-n{limit}", "--oneline"],
        timeout_seconds=10.0,
    )
    return scrub_outbound_payload({"ok": bool(res.get("ok")), "repo": repo_root.name, **res})


__all__ = [
    "_MAX_SLICES_PER_CALL",
    "_MAX_SLICE_LINES",
    "_resolve_code_repo",
    "_tool_code_git_history",
    "_tool_code_list_tree",
    "_tool_code_read_skeletons",
    "_tool_code_read_slices",
    "_tool_code_search_text",
    "_tool_explore_subagent",
]
