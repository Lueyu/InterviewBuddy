"""Repository authorization, resolution/cloning, and git forensics RPC mixin."""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from codekit import LocalRepoSourceProvider, build_fast_card
from codekit.authorship import analyze_git_authorship
from codekit.exec_readonly import run_readonly_command
from codekit.git_fetch import (
    GitFetchError,
    GitFetchLimitError,
    GitFetchPolicyError,
    hardened_archive_fetch,
    hardened_git_clone,
)

from interviewbuddy_cli.auth_ladder import resolve_git_auth
from interviewbuddy_cli.daemon_lifecycle import _CLONE_SLUG_HASH_RE, _daemon_attr
from interviewbuddy_cli.device_agent import _safe_clone_slug
from interviewbuddy_cli.host_policy import evaluate_host_policy
from interviewbuddy_cli.local_policy import (
    MANAGED_REPOS_DIR_NAME,
    _normalize_git_repo_identity,
    evaluate_edge_path_access,
    list_managed_repos,
    match_local_repo_for_url,
    source_disclosure_allowed,
)
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scrub_outbound_payload,
)
from interviewbuddy_cli.state_db import load_device_policy


class DaemonRepoRpcMixin:
    """Mixin for repo policy gating, managed repo clone/resolve, and git forensics RPCs."""

    async def _check_repo_policy_and_ask(
        self,
        *,
        request_id: str,
        action_kind: str,
        repo: str | None,
        rel_path: str | None = None,
        already_approved: bool = False,
    ) -> tuple[Path | None, Path | None, dict[str, Any] | None]:
        load_policy_fn = _daemon_attr("load_device_policy", load_device_policy)
        eval_access_fn = _daemon_attr("evaluate_edge_path_access", evaluate_edge_path_access)
        disclosure_fn = _daemon_attr("source_disclosure_allowed", source_disclosure_allowed)

        policy = load_policy_fn(self.ib_home)
        repo_dec = eval_access_fn(policy, repo=repo, home_dir=self.home_dir, ib_home=self.ib_home)
        if not repo_dec.allowed or repo_dec.resolved_path is None:
            return None, None, {
                "_rpc_error": True,
                "error_code": repo_dec.error_code or PRIVACY_BLOCKLIST_ERROR_CODE,
                "message": repo_dec.message,
            }
        repo_root = repo_dec.resolved_path
        if not disclosure_fn(policy, repo_root, server_url=self.server_url, ib_home=self.ib_home, home_dir=self.home_dir):
            return None, None, {
                "_rpc_error": True,
                "error_code": "SOURCE_DISCLOSURE_NOT_AUTHORIZED",
                "message": (
                    "本机未授权向此服务器披露该仓库源码。卡片授权及路径授权不包含源码读取。"
                    "若同意向已配对的自托管服务提供源码，请核对仓库地址，用它替换 REPO_URL 后在本机终端运行 "
                    "`interviewbuddy policy grant-repository REPO_URL --scope source --yes`。"
                    "撤销授权后会立即拒绝新的读取请求。"
                ),
            }
        target_file: Path | None = None
        scope_key = repo_dec.scope_key
        if rel_path:
            file_dec = eval_access_fn(
                policy,
                repo=repo,
                path=rel_path,
                home_dir=self.home_dir,
                ib_home=self.ib_home,
            )
            if not file_dec.allowed or file_dec.resolved_path is None:
                return None, None, {
                    "_rpc_error": True,
                    "error_code": file_dec.error_code or PRIVACY_BLOCKLIST_ERROR_CODE,
                    "message": file_dec.message,
                }
            target_file = file_dec.resolved_path
            scope_key = file_dec.scope_key

        if repo_dec.requires_ask_approval and not already_approved:
            target_desc = f"{repo_root.name}/{rel_path}" if rel_path else repo_root.name
            ok, deny_code = await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind=action_kind,
                target_summary=f"{action_kind} on {target_desc}",
                scope_key=scope_key or repo_root.name,
            )
            if not ok:
                return None, None, {
                    "_rpc_error": True,
                    "error_code": deny_code or "USER_DENIED_LOCAL_READ",
                    "message": "用户在跨端审批中拒绝或超时未批准本次本地读取请求。",
                }
        return repo_root, target_file, None

    def _resolve_authorized_repo_for_edge(self, raw_repo: str | None) -> tuple[str, Path, bool] | dict[str, Any]:
        """Resolve an explicitly `policy add`-authorized root (or managed repo) with privacy blocklist check."""
        load_policy_fn = _daemon_attr("load_device_policy", load_device_policy)
        list_managed_fn = _daemon_attr("list_managed_repos", list_managed_repos)
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)

        policy = load_policy_fn(self.ib_home)
        target = str(raw_repo or "").strip()
        repos_map = policy.get("repos") if isinstance(policy.get("repos"), Mapping) else {}
        managed_list = list_managed_fn(self.ib_home, home_dir=self.home_dir)

        candidates: list[tuple[str, Path, bool]] = []
        for alias, entry in repos_map.items():
            if not isinstance(entry, Mapping) or not entry.get("path"):
                continue
            p = Path(str(entry["path"])).expanduser().resolve(strict=False)
            candidates.append((str(alias), p, bool(entry.get("allow_excerpts", False))))
        for m in managed_list:
            p = Path(str(m["path"])).expanduser().resolve(strict=False)
            candidates.append((str(m["alias"]), p, False))

        if not candidates:
            return {
                "_rpc_error": True,
                "error_code": "OUTSIDE_AUTHORIZED_WORKSPACE",
                "message": "本机尚未配置授权目录，请在本机终端运行 `interviewbuddy policy add <项目路径>`（自动热同步，无需重启）。",
            }

        chosen: tuple[str, Path, bool] | None = None
        if not target:
            if len(candidates) == 1:
                chosen = candidates[0]
            else:
                names = ", ".join(c[0] for c in candidates[:8])
                return {
                    "_rpc_error": True,
                    "error_code": "REPO_AMBIGUOUS",
                    "message": f"本机存在多个已授权目录（{names}），请指定要分析的目录别名或路径。",
                }
        else:
            t_low = target.lower()
            t_norm = target.replace("\\", "/").rstrip("/").lower()
            t_leaf = Path(target).name.lower() if ("\\" in target or "/" in target) else t_low
            t_resolved = Path(target).expanduser().resolve(strict=False) if ("\\" in target or "/" in target or ":" in target) else None
            for cand in candidates:
                alias, cpath, _allow_ex = cand
                c_norm = str(cpath).replace("\\", "/").rstrip("/").lower()
                if (
                    alias.lower() == t_low
                    or cpath.name.lower() == t_low
                    or c_norm == t_norm
                    or (t_resolved is not None and cpath == t_resolved)
                    or (t_leaf and (alias.lower() == t_leaf or cpath.name.lower() == t_leaf))
                ):
                    chosen = cand
                    break

        if chosen is None:
            hint_path = target or "<项目路径>"
            return {
                "_rpc_error": True,
                "error_code": "OUTSIDE_AUTHORIZED_WORKSPACE",
                "message": f"目录 `{hint_path}` 尚未加入本机授权白名单。请在本机终端运行 `interviewbuddy policy add {hint_path}`（约 2 秒自动同步，无需重启守护进程）。",
            }

        alias, resolved_path, allow_excerpts = chosen
        chk = blocklist_fn(resolved_path, home_dir=self.home_dir)
        if not chk.allowed:
            return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}
        if not resolved_path.is_dir():
            return {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": f"授权目录在磁盘上不存在：{alias}"}
        return alias, resolved_path, allow_excerpts

    async def _rpc_repo_resolve_or_fetch(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        load_policy_fn = _daemon_attr("load_device_policy", load_device_policy)
        eval_host_fn = _daemon_attr("evaluate_host_policy", evaluate_host_policy)
        match_local_fn = _daemon_attr("match_local_repo_for_url", match_local_repo_for_url)
        subprocess_mod = _daemon_attr("subprocess", subprocess)
        archive_fetch_fn = _daemon_attr("hardened_archive_fetch", hardened_archive_fetch)
        git_clone_fn = _daemon_attr("hardened_git_clone", hardened_git_clone)
        resolve_auth_fn = _daemon_attr("resolve_git_auth", resolve_git_auth)
        list_managed_fn = _daemon_attr("list_managed_repos", list_managed_repos)
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        fast_card_fn = _daemon_attr("build_fast_card", build_fast_card)
        provider_cls = _daemon_attr("LocalRepoSourceProvider", LocalRepoSourceProvider)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        url = str(params.get("url") or "").strip()
        if not url:
            return {"_rpc_error": True, "error_code": "INVALID_URL", "message": "Repository URL is required."}
        branch = str(params.get("branch") or "").strip() or None
        force_refresh = bool(params.get("force_refresh", False))

        policy = load_policy_fn(self.ib_home)
        transfer_scope = str(params.get("transfer_scope") or "evidence_card")
        if transfer_scope not in {"evidence_card", "source"}:
            return {"_rpc_error": True, "error_code": "INVALID_TRANSFER_SCOPE", "message": "Unknown repository transfer scope."}
        # Paired local computer counts as consent unless the user explicitly enabled strict per-repo grant gating.
        if policy.get("require_explicit_repo_grant") is True:
            grants = policy.get("repository_import_grants") or []
            purpose = "source_analysis" if transfer_scope == "source" else "repository_import"
            granted = any(
                isinstance(grant, dict)
                and grant.get("url") == url
                and grant.get("transfer_scope") == transfer_scope
                and grant.get("server_url") == self.server_url
                and grant.get("purpose") == purpose
                for grant in grants
            )
            if not granted:
                return {
                    "_rpc_error": True,
                    "error_code": "LOCAL_REPOSITORY_CONSENT_REQUIRED",
                    "message": (
                        "Explicit repository grant is enabled in local device policy. Replace REPO_URL "
                        "with the verified repository URL and run this command on the paired computer: "
                        f"`interviewbuddy policy grant-repository REPO_URL --scope {transfer_scope} --yes`. "
                        f"To revoke, run `interviewbuddy policy revoke-repository REPO_URL --scope {transfer_scope}`."
                    ),
                }
        cfg_path = self.ib_home / "device.yaml"
        trusted_pub = list(policy.get("trusted_public_hosts") or ()) + list(policy.get("trusted_hosts") or ())
        trusted_priv = list(policy.get("trusted_private_hosts") or ())

        host_dec = await asyncio.to_thread(
            eval_host_fn,
            url,
            trusted_hosts=trusted_pub,
            trusted_private_hosts=trusted_priv,
            config_path=cfg_path,
        )
        if not host_dec.allowed:
            return {
                "_rpc_error": True,
                "error_code": host_dec.reason_code,
                "message": host_dec.message,
            }

        await self._send_progress(request_id, {"stage": "matching_local", "url": url})
        matched = match_local_fn(policy, url, ib_home=self.ib_home, home_dir=self.home_dir)

        if matched is not None:
            alias, repo_root, source_origin = matched
            if force_refresh and source_origin == "managed_clone" and (repo_root / ".git").exists():
                def _nonfatal_refresh() -> None:
                    env = os.environ.copy()
                    env["GIT_TERMINAL_PROMPT"] = "0"
                    env["GIT_LFS_SKIP_SMUDGE"] = "1"
                    from interviewbuddy_cli.win_proc import subprocess_no_window_kwargs

                    no_win = subprocess_no_window_kwargs(subprocess_mod)
                    with suppress(Exception):
                        subprocess_mod.run(
                            ["git", "-C", str(repo_root), "fetch", "--depth", "1", "origin"],
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=15.0,
                            shell=False,
                            check=False,
                            **no_win,
                        )
                        subprocess_mod.run(
                            ["git", "-C", str(repo_root), "pull", "--ff-only"],
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=15.0,
                            shell=False,
                            check=False,
                            **no_win,
                        )

                await asyncio.to_thread(_nonfatal_refresh)
        else:
            await self._send_progress(request_id, {"stage": "cloning", "url": url})
            dest_dir = self.ib_home / MANAGED_REPOS_DIR_NAME / _safe_clone_slug(url)
            is_archive = urlsplit(url).path.lower().endswith((".zip", ".tar.gz", ".tgz"))
            cred_path = self.ib_home / "credentials"
            loop = asyncio.get_running_loop()

            def _do_fetch(token: str | None) -> Any:
                if is_archive:
                    return archive_fetch_fn(
                        url,
                        dest_dir,
                        auth_token=token,
                        trusted_hosts=trusted_pub,
                        trusted_private_hosts=trusted_priv,
                        config_path=cfg_path,
                    )
                return git_clone_fn(
                    url,
                    dest_dir,
                    branch=branch,
                    auth_token=token,
                    trusted_hosts=trusted_pub,
                    trusted_private_hosts=trusted_priv,
                    config_path=cfg_path,
                )

            def _clone_with_auth_fallback() -> Any:
                try:
                    return _do_fetch(None)
                except (GitFetchPolicyError, GitFetchLimitError):
                    raise
                except GitFetchError:
                    def _status_cb(payload: dict[str, Any]) -> None:
                        safe_prog = {k: v for k, v in payload.items() if k != "token"}
                        with suppress(Exception):
                            loop.call_soon_threadsafe(
                                lambda p=safe_prog: asyncio.create_task(self._send_progress(request_id, p))
                            )

                    auth = resolve_auth_fn(
                        host_dec.host,
                        credentials_path=cred_path,
                        status_callback=_status_cb,
                    )
                    if not auth.ok or not auth.token:
                        raise RuntimeError(
                            f"Git authentication failed for {host_dec.host}: {auth.message or auth.status}"
                        )
                    return _do_fetch(auth.token)

            try:
                fetch_res = await asyncio.to_thread(_clone_with_auth_fallback)
            except (GitFetchPolicyError, GitFetchLimitError) as exc:
                return {
                    "_rpc_error": True,
                    "error_code": "GIT_FETCH_BLOCKED",
                    "message": scrub_fn(str(exc))[:500],
                }
            except RuntimeError as exc:
                return {
                    "_rpc_error": True,
                    "error_code": "GIT_AUTH_FAILED",
                    "message": scrub_fn(str(exc))[:500],
                }

            repo_root = Path(fetch_res.local_path).resolve()
            source_origin = "managed_clone"
            alias = ""
            for m_entry in list_managed_fn(self.ib_home, home_dir=self.home_dir):
                if Path(str(m_entry["path"])).resolve() == repo_root:
                    alias = str(m_entry["alias"])
                    break
            if not alias:
                norm_id = _normalize_git_repo_identity(url)
                alias = _CLONE_SLUG_HASH_RE.sub("", dest_dir.name) or (norm_id[2] if norm_id else dest_dir.name)

        chk_root = blocklist_fn(repo_root, home_dir=self.home_dir)
        if not chk_root.allowed:
            return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_root.reason}

        await self._send_progress(request_id, {"stage": "indexing", "repo": alias})

        def _summarize_zero_index() -> tuple[dict[str, Any], dict[str, Any]]:
            card_out = fast_card_fn(repo_root, allow_excerpts=transfer_scope == "source")
            tree_out = provider_cls(repo_root, allow_excerpts=False).list_tree(max_depth=4, limit=200)
            return card_out, tree_out

        card, tree_res = await asyncio.to_thread(_summarize_zero_index)
        await self._send_roots_sync()

        safe_tree_entries = [
            str(e.get("path"))
            for e in (tree_res.get("entries") or ())
            if e.get("path") and blocklist_fn(repo_root / str(e["path"]), home_dir=self.home_dir).allowed
        ][:200]

        payload = {
            "repo_alias": alias,
            "repo_name": repo_root.name,
            "source_origin": source_origin,
            "commit_sha": str((card.get("repo") or {}).get("commit_sha") or ""),
            "branch": str((card.get("repo") or {}).get("branch") or branch or ""),
            "file_tree": safe_tree_entries,
            "file_count": len(safe_tree_entries),
            "stack_hints": list((card.get("repo") or {}).get("languages") or []),
            "summary": str(card.get("summary") or ""),
            "project_card": card,
            "excerpts_allowed": transfer_scope == "source",
            "transfer_scope": transfer_scope,
        }
        return scrub_fn(payload)

    async def _rpc_git_forensics(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        authorship_fn = _daemon_attr("analyze_git_authorship", analyze_git_authorship)
        readonly_cmd_fn = _daemon_attr("run_readonly_command", run_readonly_command)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="git_forensics",
            repo=str(params.get("repo") or "") or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}
        auth = authorship_fn(repo_root)
        log_out = readonly_cmd_fn(repo_root, ["git", "log", "-n", "10", "--oneline"])
        return {
            "repo": repo_root.name,
            "authorship": scrub_fn(auth),
            "recent_commits": scrub_fn(log_out.get("stdout", "").splitlines()),
        }

    def _policy_watch_signature(self) -> tuple[int, int]:
        yaml_path = self.ib_home / "device.yaml"
        repos_dir = self.ib_home / MANAGED_REPOS_DIR_NAME
        y_m = 0
        r_m = 0
        with suppress(OSError):
            if yaml_path.is_file():
                y_m = int(yaml_path.stat().st_mtime_ns)
        with suppress(OSError):
            if repos_dir.is_dir():
                r_m = int(repos_dir.stat().st_mtime_ns)
        return y_m, r_m

    async def _policy_watch_loop(self) -> None:
        last_sig = self._policy_watch_signature()
        while not self._stop_event.is_set() and self._ws is not None:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._policy_watch_interval_s)
            if self._stop_event.is_set() or self._ws is None:
                break
            cur_sig = self._policy_watch_signature()
            if cur_sig != last_sig:
                last_sig = cur_sig
                with suppress(Exception):
                    await self._send_roots_sync()

