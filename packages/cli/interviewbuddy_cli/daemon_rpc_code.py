"""Source tree, skeleton, and bounded file-slice Edge RPC mixin."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from codekit import LocalRepoSourceProvider

from interviewbuddy_cli.daemon_lifecycle import (
    _MAX_FILE_READ_BYTES,
    _MAX_SLICE_LINES,
    _MAX_SLICES_PER_CALL,
    _daemon_attr,
)
from interviewbuddy_cli.local_policy import evaluate_edge_path_access
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scrub_outbound_payload,
)
from interviewbuddy_cli.state_db import load_device_policy


class DaemonCodeRpcMixin:
    """Mixin implementing zero-index live tree, skeleton, and slice inspection RPCs."""

    async def _rpc_list_tree(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        provider_cls = _daemon_attr("LocalRepoSourceProvider", LocalRepoSourceProvider)
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)

        sub_path = str(params.get("path") or "").strip()
        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="list_tree",
            repo=str(params.get("repo") or "") or None,
            rel_path=sub_path or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        max_depth = max(1, min(int(params.get("max_depth") or 3), 12))
        limit = max(1, min(int(params.get("limit") or 200), 500))
        try:
            res = await asyncio.to_thread(
                lambda: provider_cls(repo_root, allow_excerpts=True).list_tree(
                    path=sub_path,
                    max_depth=max_depth,
                    limit=limit,
                )
            )
        except ValueError as exc:
            return {"_rpc_error": True, "error_code": "INVALID_PATH", "message": str(exc)}

        safe_entries: list[dict[str, Any]] = []
        for item in res.get("entries") or ():
            rel = str(item.get("path") or "")
            if not rel:
                continue
            full = (repo_root / rel).resolve(strict=False)
            if repo_root not in full.parents and full != repo_root:
                continue
            if not blocklist_fn(full, home_dir=self.home_dir).allowed:
                continue
            safe_entries.append({"path": rel, "size": int(item.get("size") or 0)})

        return {
            "repo": repo_root.name,
            "entries": safe_entries,
            "total": len(safe_entries),
        }

    async def _rpc_read_skeletons(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        load_policy_fn = _daemon_attr("load_device_policy", load_device_policy)
        eval_access_fn = _daemon_attr("evaluate_edge_path_access", evaluate_edge_path_access)
        provider_cls = _daemon_attr("LocalRepoSourceProvider", LocalRepoSourceProvider)

        repo_param = str(params.get("repo") or "") or None
        raw_paths = params.get("paths") or ()
        if not isinstance(raw_paths, (list, tuple)):
            return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": "paths must be a list of relative paths"}
        paths = [str(p).strip() for p in raw_paths if str(p).strip()]
        for p in paths:
            chk_raw = blocklist_fn(p, home_dir=self.home_dir)
            if not chk_raw.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_raw.reason}

        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="read_skeletons",
            repo=repo_param,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        policy = load_policy_fn(self.ib_home)
        for p in paths:
            dec = eval_access_fn(policy, repo=repo_param, path=p, home_dir=self.home_dir, ib_home=self.ib_home)
            if not dec.allowed or dec.resolved_path is None:
                return {
                    "_rpc_error": True,
                    "error_code": dec.error_code or PRIVACY_BLOCKLIST_ERROR_CODE,
                    "message": dec.message,
                }
            if repo_root not in dec.resolved_path.parents and dec.resolved_path != repo_root:
                return {
                    "_rpc_error": True,
                    "error_code": "OUTSIDE_AUTHORIZED_WORKSPACE",
                    "message": f"Path escapes repository root: {p!r}",
                }
            chk = blocklist_fn(dec.resolved_path, home_dir=self.home_dir)
            if not chk.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}

        try:
            res = await asyncio.to_thread(
                lambda: provider_cls(repo_root, allow_excerpts=True).read_skeletons(paths=paths)
            )
        except ValueError as exc:
            return {"_rpc_error": True, "error_code": "INVALID_PATH", "message": str(exc)}

        return {
            "repo": repo_root.name,
            "skeletons": list(res.get("skeletons") or ()),
        }

    async def _rpc_read_slices(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        repo_param = str(params.get("repo") or "") or None
        raw_slices = params.get("slices")
        if raw_slices is None and params.get("path"):
            raw_slices = [
                {
                    "path": params.get("path"),
                    "start_line": params.get("start_line") or 1,
                    "end_line": params.get("end_line"),
                }
            ]
        if raw_slices is None:
            raw_slices = []
        if not isinstance(raw_slices, (list, tuple)):
            return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": "slices must be a list"}

        slice_specs: list[Mapping[str, Any]] = [sl for sl in list(raw_slices)[:_MAX_SLICES_PER_CALL] if isinstance(sl, Mapping)]
        for sl in slice_specs:
            sl_path = str(sl.get("path") or "").strip()
            if not sl_path:
                return {"_rpc_error": True, "error_code": "INVALID_PARAMS", "message": "Each slice requires a non-empty path"}
            chk_raw = blocklist_fn(sl_path, home_dir=self.home_dir)
            if not chk_raw.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_raw.reason}

        if not slice_specs:
            repo_root, _, err = await self._check_repo_policy_and_ask(
                request_id=request_id,
                action_kind="read_slices",
                repo=repo_param,
            )
            if err is not None or repo_root is None:
                return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}
            return {"repo": repo_root.name, "slices": []}

        approved_once = False
        repo_root_out: Path | None = None
        slices_out: list[dict[str, Any]] = []
        for sl in slice_specs:
            sl_path = str(sl.get("path") or "").strip()
            repo_root, target_file, err = await self._check_repo_policy_and_ask(
                request_id=request_id,
                action_kind="read_slices",
                repo=repo_param,
                rel_path=sl_path,
                already_approved=approved_once,
            )
            if err is not None or repo_root is None or target_file is None:
                return err or {"_rpc_error": True, "error_code": "FILE_NOT_FOUND", "message": f"Target unavailable: {sl_path}"}
            approved_once = True
            repo_root_out = repo_root

            if repo_root not in target_file.parents and target_file != repo_root:
                return {
                    "_rpc_error": True,
                    "error_code": "OUTSIDE_AUTHORIZED_WORKSPACE",
                    "message": f"Slice path escapes repository root: {sl_path!r}",
                }
            chk = blocklist_fn(target_file, home_dir=self.home_dir)
            if not chk.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}

            start_line = max(1, int(sl.get("start_line") or 1))
            raw_end = int(sl.get("end_line") or (start_line + 79))
            rel_norm = target_file.relative_to(repo_root).as_posix() if repo_root in target_file.parents else sl_path
            if not target_file.is_file():
                slices_out.append(
                    {
                        "path": rel_norm,
                        "found": False,
                        "start_line": start_line,
                        "end_line": start_line,
                        "total_lines": 0,
                        "content": "",
                    }
                )
                continue
            try:
                if target_file.stat().st_size > _MAX_FILE_READ_BYTES:
                    slices_out.append(
                        {
                            "path": rel_norm,
                            "found": False,
                            "start_line": start_line,
                            "end_line": start_line,
                            "total_lines": 0,
                            "content": "",
                            "reason": "file_too_large",
                        }
                    )
                    continue
                raw_bytes = target_file.read_bytes()
            except OSError:
                slices_out.append(
                    {
                        "path": rel_norm,
                        "found": False,
                        "start_line": start_line,
                        "end_line": start_line,
                        "total_lines": 0,
                        "content": "",
                    }
                )
                continue
            if b"\x00" in raw_bytes:
                slices_out.append(
                    {
                        "path": rel_norm,
                        "found": False,
                        "start_line": start_line,
                        "end_line": start_line,
                        "total_lines": 0,
                        "content": "",
                        "reason": "binary_file",
                    }
                )
                continue

            lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
            total = len(lines)
            if total == 0:
                lo, hi, content = 1, 0, ""
            else:
                lo = max(1, min(start_line, total))
                hi = max(lo, min(raw_end, total, lo + _MAX_SLICE_LINES - 1))
                content = scrub_fn("\n".join(lines[lo - 1 : hi]))
            slices_out.append(
                {
                    "path": rel_norm,
                    "found": True,
                    "start_line": lo,
                    "end_line": hi,
                    "total_lines": total,
                    "citation": f"{rel_norm}:{lo}-{hi}",
                    "content": content,
                }
            )

        assert repo_root_out is not None
        return {
            "repo": repo_root_out.name,
            "slices": slices_out,
        }
