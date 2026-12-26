"""Read-only execution, sandbox, deep scan/evidence jobs, diagnostics, and local plugin RPC mixin."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from contextlib import suppress
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from codekit.exec_readonly import run_readonly_command, validate_readonly_argv

from interviewbuddy_cli import device_agent
from interviewbuddy_cli.daemon_lifecycle import _daemon_attr, _local_action_required, _utc_iso
from interviewbuddy_cli.edge_evidence_agent import run_edge_deep_scan, run_edge_evidence_query
from interviewbuddy_cli.local_agent_tools import LocalAgentContext, execute_local_tool
from interviewbuddy_cli.local_policy import (
    evaluate_task_policy,
    get_policy_mode,
    source_disclosure_allowed,
)
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    check_privacy_blocklist,
    scrub_outbound_payload,
)
from interviewbuddy_cli.runtime_upgrade import spawn_detached_daemon_process
from interviewbuddy_cli.state_db import load_device_policy

logger = logging.getLogger(__name__)


class DaemonExecRpcMixin:
    """Mixin implementing command/sandbox execution, deep scan/evidence, and local ops RPCs."""

    async def _rpc_run_readonly_command(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        validate_argv_fn = _daemon_attr("validate_readonly_argv", validate_readonly_argv)
        run_cmd_fn = _daemon_attr("run_readonly_command", run_readonly_command)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        raw_argv = params.get("argv")
        if not isinstance(raw_argv, (list, tuple)) or not raw_argv or not all(isinstance(x, str) and x for x in raw_argv):
            return {
                "_rpc_error": True,
                "error_code": "DISALLOWED_READONLY_COMMAND",
                "message": "argv must be a non-empty list of non-empty strings",
            }
        argv_list = list(raw_argv)

        repo_root, _, err = await self._check_repo_policy_and_ask(
            request_id=request_id,
            action_kind="run_readonly_command",
            repo=str(params.get("repo") or "") or None,
        )
        if err is not None or repo_root is None:
            return err or {"_rpc_error": True, "error_code": "REPO_NOT_FOUND", "message": "Repo missing"}

        for tok in argv_list[1:]:
            if tok.startswith("-"):
                continue
            candidate_part = tok.split(":", 1)[-1] if ":" in tok else tok
            if candidate_part:
                chk_tok = blocklist_fn(candidate_part, home_dir=self.home_dir)
                if not chk_tok.allowed:
                    return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_tok.reason}
                joined = (repo_root / candidate_part).resolve(strict=False)
                chk_joined = blocklist_fn(joined, home_dir=self.home_dir)
                if not chk_joined.allowed:
                    return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk_joined.reason}

        ok_argv, argv_err = validate_argv_fn(repo_root, argv_list, registered_repos=[repo_root])
        if not ok_argv:
            return {
                "_rpc_error": True,
                "error_code": "DISALLOWED_READONLY_COMMAND",
                "message": argv_err or "Disallowed readonly command",
            }

        res = await asyncio.to_thread(
            run_cmd_fn,
            repo_root,
            argv_list,
            registered_repos=[repo_root],
        )
        if res.get("error_code") == "DISALLOWED_ARGUMENT":
            return {
                "_rpc_error": True,
                "error_code": "DISALLOWED_READONLY_COMMAND",
                "message": str(res.get("stderr") or "Disallowed readonly command"),
            }
        return {
            "ok": bool(res.get("ok")),
            "repo": repo_root.name,
            "exit_code": res.get("exit_code"),
            "stdout": scrub_fn(str(res.get("stdout") or "")),
            "stderr": scrub_fn(str(res.get("stderr") or "")),
            "truncated": bool(res.get("truncated", False)),
        }

    async def _rpc_sandbox_run(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        load_policy_fn = _daemon_attr("load_device_policy", load_device_policy)
        eval_task_fn = _daemon_attr("evaluate_task_policy", evaluate_task_policy)
        disclosure_fn = _daemon_attr("source_disclosure_allowed", source_disclosure_allowed)
        blocklist_fn = _daemon_attr("check_privacy_blocklist", check_privacy_blocklist)
        policy_mode_fn = _daemon_attr("get_policy_mode", get_policy_mode)
        dev_agent_mod = _daemon_attr("device_agent", device_agent)

        raw_kind = str(params.get("task_kind") or params.get("kind") or params.get("mode") or "").strip().lower()
        if raw_kind in ("sandbox.run_repo_tests", "run_repo_tests", "repo_tests"):
            kind = "sandbox.run_repo_tests"
        elif raw_kind in ("sandbox.verify_code", "verify_code", "snippet_verify"):
            kind = "sandbox.verify_code"
        else:
            return {
                "_rpc_error": True,
                "error_code": "UNSUPPORTED_SANDBOX_KIND",
                "message": f"Unsupported sandbox_run kind: {raw_kind!r}",
            }

        norm_params = dict(params)
        if kind == "sandbox.verify_code":
            allowed = {
                "task_kind",
                "kind",
                "mode",
                "purpose",
                "language",
                "code",
                "test_cases",
                "timeout_seconds",
                "stdin",
                "files",
                "read_only_files",
            }
            kinds = [params[k] for k in ("task_kind", "kind", "mode") if k in params]
            if set(params) - allowed or any(not isinstance(k, str) or k not in {"sandbox.verify_code", "verify_code", "snippet_verify"} for k in kinds):
                return {"_rpc_error": True, "error_code": "INVALID_SNIPPET_SCOPE", "message": "Snippet verification cannot include repository, command or host mount parameters."}
            if "read_only_files" not in norm_params and isinstance(norm_params.get("files"), Mapping) and norm_params["files"]:
                norm_params["read_only_files"] = dict(norm_params["files"])
        else:
            if norm_params.get("command") is None:
                norm_params.pop("command", None)
            if norm_params.get("argv") is None:
                norm_params.pop("argv", None)

        policy = load_policy_fn(self.ib_home)
        task_obj = {"id": f"rpc_{request_id}", "kind": kind, "params": norm_params}
        decision = eval_task_fn(task_obj, policy=policy, ib_home=self.ib_home)
        if not decision.allowed or decision.action == "reject":
            return {
                "_rpc_error": True,
                "error_code": decision.reason_code,
                "message": decision.message,
            }
        if decision.resolved_repo_path is not None:
            if not disclosure_fn(policy, decision.resolved_repo_path, server_url=self.server_url, ib_home=self.ib_home, home_dir=self.home_dir):
                return {"_rpc_error": True, "error_code": "SOURCE_DISCLOSURE_NOT_AUTHORIZED", "message": "Sandbox output requires a local source_analysis disclosure grant for this repository and server."}
            chk = blocklist_fn(decision.resolved_repo_path, home_dir=self.home_dir)
            if not chk.allowed:
                return {"_rpc_error": True, "error_code": PRIVACY_BLOCKLIST_ERROR_CODE, "message": chk.reason}

        if decision.action == "prompt_confirm" or policy_mode_fn(policy) == "ask":
            ok, deny_code = await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind=kind,
                target_summary=f"{kind} ({decision.scope_key})",
                scope_key=decision.scope_key or kind,
            )
            if not ok:
                return {
                    "_rpc_error": True,
                    "error_code": deny_code or "USER_DENIED_LOCAL_READ",
                    "message": "用户在跨端审批中拒绝或超时未批准本次沙箱执行请求。",
                }

        dummy_ctx = SimpleNamespace(ib_home=self.ib_home, policy=policy)
        if kind == "sandbox.run_repo_tests":
            res = await asyncio.to_thread(
                dev_agent_mod._handle_sandbox_run_repo_tests,
                task_obj,
                decision,
                dummy_ctx,  # type: ignore[arg-type]
            )
        else:
            pool_mgr = getattr(self, "_sandbox_pool_mgr", None)
            if pool_mgr is not None and pool_mgr.should_use_warm_pool(dev_agent_mod=dev_agent_mod):
                req_obj = dev_agent_mod._build_sandbox_verify_request(task_obj)
                exec_res = await pool_mgr.execute_verify_code(req_obj)
                res = dev_agent_mod._serialize_sandbox_result(exec_res)
            else:
                res = await asyncio.to_thread(
                    dev_agent_mod._handle_sandbox_verify_code,
                    task_obj,
                    decision,
                    dummy_ctx,  # type: ignore[arg-type]
                )
        return dict(res)

    async def _rpc_deep_research(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        return _local_action_required()

    async def _rpc_deep_scan_start(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        deep_scan_fn = _daemon_attr("run_edge_deep_scan", run_edge_deep_scan)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        resolved = self._resolve_authorized_repo_for_edge(str(params.get("repo") or "") or None)
        if isinstance(resolved, dict):
            return resolved
        alias, repo_root, policy_allow_excerpts = resolved
        llm_cfg = params.get("llm_config") if isinstance(params.get("llm_config"), Mapping) else None
        if self._local_agent_llm_caller is None and not (
            llm_cfg and llm_cfg.get("api_key") and llm_cfg.get("base_url") and llm_cfg.get("model")
        ):
            return {
                "_rpc_error": True,
                "error_code": "BYOK_KEY_REQUIRED",
                "message": "深度扫描需要你自己的模型 API Key，请先在网页「设置 → 模型」保存个人 Key。",
            }

        req_allow_ex = params.get("allow_excerpts")
        eff_allow_excerpts = bool(policy_allow_excerpts) and (True if req_allow_ex is None else bool(req_allow_ex))
        mode = str(params.get("mode") or "auto").strip().lower()
        if mode not in ("auto", "full", "incremental"):
            mode = "auto"
        base_commit_sha = str(params.get("base_commit_sha") or "").strip() or None
        previous_card = params.get("previous_card") if isinstance(params.get("previous_card"), Mapping) else None
        job_id = str(params.get("job_id") or f"scan_{uuid4().hex[:14]}").strip()

        # Keep ephemeral llm_config ONLY inside local closure (never stored in self._scan_jobs or disk!)
        transient_llm = dict(llm_cfg) if llm_cfg is not None else None
        if len(self._scan_jobs) >= 50:
            evict_id = next((k for k, v in self._scan_jobs.items() if v.get("status") != "running"), None)
            if evict_id is None:
                evict_id = next(iter(self._scan_jobs))
            self._scan_jobs.pop(evict_id, None)
        self._scan_jobs[job_id] = {
            "job_id": job_id,
            "repo_alias": alias,
            "status": "running",
            "mode": mode,
            "stage": "mapping",
            "detail": f"已在本地启动 {alias} 深度扫描任务",
            "files_read_count": 0,
            "active_subagents": 0,
            "tokens_used": 0,
            "llm_calls": 0,
            "elapsed_s": 0.0,
            "recent_events": [],
            "started_at": _utc_iso(),
            "updated_at": _utc_iso(),
        }

        async def _run_job() -> None:
            async def _on_prog(ev: dict[str, Any]) -> None:
                prev = self._scan_jobs.get(job_id, {})
                detail = str(ev.get("detail") or prev.get("detail") or "")[:300]
                stage = str(ev.get("stage") or prev.get("stage") or "exploring")
                events = list(prev.get("recent_events") or ())
                if detail:
                    entry = f"[{stage}] {detail}"
                    if not events or events[-1] != entry:
                        events.append(entry)
                        events = events[-30:]
                self._scan_jobs[job_id] = {
                    **prev,
                    "stage": stage,
                    "detail": detail,
                    "files_read_count": int(ev.get("files_read_count", prev.get("files_read_count", 0)) or 0),
                    "active_subagents": int(ev.get("active_subagents", prev.get("active_subagents", 0)) or 0),
                    "tokens_used": int(ev.get("tokens_used", prev.get("tokens_used", 0)) or 0),
                    "llm_calls": int(ev.get("llm_calls", prev.get("llm_calls", 0)) or 0),
                    "elapsed_s": float(ev.get("elapsed_s", prev.get("elapsed_s", 0.0)) or 0.0),
                    "model": str(ev.get("model") or prev.get("model") or ""),
                    "recent_events": events,
                    "updated_at": _utc_iso(),
                }
                if self._ws is not None:
                    with suppress(Exception):
                        await self._send_json(
                            {
                                "type": "scan_job_progress",
                                "job_id": job_id,
                                "repo_alias": alias,
                                "progress": scrub_fn(dict(ev)),
                            }
                        )

            try:
                outcome = await deep_scan_fn(
                    ib_home=self.ib_home,
                    repo_root=repo_root,
                    mode=mode,
                    base_commit_sha=base_commit_sha,
                    previous_card=previous_card,
                    allow_excerpts=eff_allow_excerpts,
                    llm_config=transient_llm,
                    llm_caller=self._local_agent_llm_caller,
                    home_dir=self.home_dir,
                    progress_callback=_on_prog,
                )
            except Exception as exc:
                outcome = {
                    "ok": False,
                    "error_code": "EDGE_DEEP_SCAN_ERROR",
                    "message": scrub_fn(f"{type(exc).__name__}: {str(exc)[:300]}"),
                }
            final_status = "completed" if outcome.get("ok") else "failed"
            self._scan_jobs[job_id] = {
                **self._scan_jobs.get(job_id, {}),
                "status": final_status,
                "stage": final_status,
                "updated_at": _utc_iso(),
                "result": outcome,
            }
            if self._ws is not None:
                with suppress(Exception):
                    await self._send_json(
                        {
                            "type": "scan_job_completed",
                            "job_id": job_id,
                            "repo_alias": alias,
                            "status": final_status,
                            "result": scrub_fn(outcome),
                        }
                    )

        task = asyncio.create_task(_run_job())
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return {
            "job_id": job_id,
            "repo_alias": alias,
            "status": "running",
            "mode": mode,
            "allow_excerpts": eff_allow_excerpts,
        }

    async def _rpc_deep_scan_status(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        del request_id
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)
        job_id = str(params.get("job_id") or "").strip()
        if not job_id or job_id not in self._scan_jobs:
            return {"_rpc_error": True, "error_code": "SCAN_JOB_NOT_FOUND", "message": f"未找到扫描任务：{job_id}"}
        return scrub_fn(dict(self._scan_jobs[job_id]))

    async def _rpc_query_local_code_evidence(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        evidence_fn = _daemon_attr("run_edge_evidence_query", run_edge_evidence_query)
        resolved = self._resolve_authorized_repo_for_edge(str(params.get("repo") or "") or None)
        if isinstance(resolved, dict):
            return resolved
        alias, repo_root, policy_allow_excerpts = resolved
        question = str(params.get("question") or "").strip()
        if not question:
            return {"_rpc_error": True, "error_code": "INVALID_QUESTION", "message": "缺少需要查证的问题。"}
        llm_cfg = params.get("llm_config") if isinstance(params.get("llm_config"), Mapping) else None
        req_allow_ex = params.get("allow_excerpts")
        eff_allow_excerpts = bool(policy_allow_excerpts) and (True if req_allow_ex is None else bool(req_allow_ex))

        async def _on_prog(ev: dict[str, Any]) -> None:
            await self._send_progress(request_id, ev)

        outcome = await evidence_fn(
            ib_home=self.ib_home,
            repo_root=repo_root,
            question=question,
            allow_excerpts=eff_allow_excerpts,
            llm_config=llm_cfg,
            llm_caller=self._local_agent_llm_caller,
            home_dir=self.home_dir,
            progress_callback=_on_prog,
        )
        if not outcome.get("ok"):
            return {
                "_rpc_error": True,
                "error_code": str(outcome.get("error_code") or "EVIDENCE_QUERY_FAILED"),
                "message": str(outcome.get("message") or "本机代码取证失败。"),
            }
        return {**outcome, "repo_alias": alias}

    def _build_remote_agent_ctx(
        self,
        request_id: str,
        *,
        allow_repair: bool,
        allow_shell: bool,
    ) -> LocalAgentContext:
        ctx_cls = _daemon_attr("LocalAgentContext", LocalAgentContext)

        async def _approval_cb(action_kind: str, target_summary: str, scope_key: str) -> tuple[bool, str | None]:
            return await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind=action_kind,
                target_summary=target_summary,
                scope_key=scope_key,
            )

        async def _progress_cb(prog: dict[str, Any]) -> None:
            await self._send_progress(request_id, prog)

        async def _respawn_cb() -> dict[str, Any]:
            return self._schedule_clean_respawn(delay_seconds=0.35)

        return ctx_cls(
            ib_home=self.ib_home,
            home_dir=self.home_dir,
            server_url=self.server_url,
            device_token=self.device_token,
            mode="remote_wss",
            allow_repair=allow_repair,
            allow_shell=allow_shell,
            auto_approve_local_shell=False,
            approval_callback=_approval_cb,
            progress_callback=_progress_cb,
            roots_sync_callback=self._send_roots_sync,
            respawn_callback=_respawn_cb,
            http_client=self._upgrade_http_client,
            pip_installer=self._upgrade_pip_installer,
        )

    def _schedule_clean_respawn(self, *, delay_seconds: float = 0.35) -> dict[str, Any]:
        if self._respawn_scheduled:
            return {"scheduled": True, "already_scheduled": True}
        self._respawn_scheduled = True

        async def _do_respawn() -> None:
            await asyncio.sleep(max(0.05, delay_seconds))
            spawner = self._respawn_fn or _daemon_attr("spawn_detached_daemon_process", spawn_detached_daemon_process)
            try:
                await asyncio.to_thread(spawner, self.ib_home)
            except Exception as exc:
                logger.warning("Daemon respawn failed: %s", exc)
                self._respawn_scheduled = False
                return
            self.request_stop()

        task = asyncio.create_task(_do_respawn())
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return {"scheduled": True, "delay_seconds": delay_seconds}

    def _schedule_handshake_self_heal(self, hello_ack_msg: Mapping[str, Any]) -> None:
        return

    async def _maybe_handshake_self_heal(self, hello_ack_msg: Mapping[str, Any]) -> None:
        return

    async def _rpc_self_upgrade(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        return _local_action_required()

    async def _rpc_local_diagnose(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        exec_tool_fn = _daemon_attr("execute_local_tool", execute_local_tool)
        ctx = self._build_remote_agent_ctx(request_id, allow_repair=False, allow_shell=False)
        include_server_probe = bool(params.get("include_server_probe", True))
        tail_lines = max(10, min(int(params.get("tail_lines") or 50), 150))
        runtime = await exec_tool_fn(ctx, "inspect_daemon_runtime", {"include_processes": True})
        logs = await exec_tool_fn(ctx, "inspect_local_logs", {"filename": "daemon.log", "tail_lines": tail_lines})
        idx_health = await exec_tool_fn(ctx, "probe_environment", {"probe": "index_health"})
        out: dict[str, Any] = {
            "ok": True,
            "runtime": runtime,
            "daemon_log": logs,
            "index_health": idx_health,
        }
        if include_server_probe:
            out["server_health"] = await exec_tool_fn(ctx, "probe_environment", {"probe": "server_health"})
        if params.get("repo"):
            out["repo_lookup"] = await exec_tool_fn(
                ctx, "probe_environment", {"probe": "find_local_repo", "target": str(params["repo"])}
            )
        return out

    async def _rpc_local_repair(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        return _local_action_required()

    async def _rpc_local_agent_run(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        return _local_action_required()

    async def _rpc_run_local_command(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        return _local_action_required()

    async def _rpc_call_local_plugin(self, request_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        load_policy_fn = _daemon_attr("load_device_policy", load_device_policy)
        policy_mode_fn = _daemon_attr("get_policy_mode", get_policy_mode)

        plugin_id = str(params.get("plugin_id") or "").strip()
        tool_name = str(params.get("tool_name") or "").strip()
        arguments = params.get("arguments") if isinstance(params.get("arguments"), Mapping) else {}
        cloud_ov = self._cloud_plugin_policies.get(plugin_id) or {}
        if cloud_ov.get("enabled") is False:
            return {
                "_rpc_error": True,
                "error_code": "LOCAL_PLUGIN_DISABLED",
                "message": f"Plugin {plugin_id!r} is disabled by cloud policy.",
            }

        policy = load_policy_fn(self.ib_home)
        local_mode = policy_mode_fn(policy)
        eff_tier = str(params.get("approval_tier") or cloud_ov.get("approval_tier") or "workspace")
        if local_mode == "ask" or eff_tier == "ask":
            ok, deny_code = await self._await_cross_device_ask_approval(
                request_id=request_id,
                action_kind="call_local_plugin",
                target_summary=f"Plugin {plugin_id}.{tool_name}",
                scope_key=f"plugin:{plugin_id}:{tool_name}",
            )
            if not ok:
                return {
                    "_rpc_error": True,
                    "error_code": deny_code or "USER_DENIED_LOCAL_READ",
                    "message": "用户在跨端审批中拒绝了本次本地插件调用。",
                }

        output = await self.plugin_host.execute_plugin_tool(plugin_id, tool_name, arguments)
        return output
