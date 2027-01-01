"""Incoming frame routing, epoch/approval handshake, offline mailbox drain, and RPC dispatch mixin."""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Mapping
from contextlib import suppress
from typing import Any
from uuid import uuid4

from interviewbuddy_cli.daemon_lifecycle import (
    REMOTE_LOCAL_ONLY_METHODS,
    _daemon_attr,
    _local_action_required,
)
from interviewbuddy_cli.daemon_llm_proxy import execute_local_llm_rpc
from interviewbuddy_cli.device_agent import DeviceAgentWorker
from interviewbuddy_cli.plugin_host import LocalPluginError
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    PrivacyBlocklistError,
    scan_arguments_for_blocked_paths,
    scrub_outbound_payload,
)

logger = logging.getLogger(__name__)


class DaemonRpcDispatchMixin:
    """Mixin handling WS frame dispatch, cross-device approvals, offline drain, and RPC routing."""

    def _schedule_offline_drain(self) -> asyncio.Task[Any] | None:
        if not self.enable_offline_drain:
            return None
        if self._drain_task is not None and not self._drain_task.done():
            self._drain_pending = True
            return self._drain_task
        task = asyncio.create_task(self._drain_offline_mailbox_tasks())
        self._drain_task = task
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return task

    async def _drain_offline_mailbox_tasks(self) -> int:
        if not self.enable_offline_drain:
            return 0
        worker_cls = _daemon_attr("DeviceAgentWorker", DeviceAgentWorker)
        total_drained = 0
        batch_size = 10
        async with self._drain_lock:
            while not self._stop_event.is_set():
                self._drain_pending = False

                def _poll_batch() -> int:
                    worker_kwargs: dict[str, Any] = {
                        "ib_home": self.ib_home,
                        "server_url": self.server_url,
                        "device_token": self.device_token,
                    }
                    try:
                        sig = inspect.signature(worker_cls)
                        if (
                            "fail_fast_on_uninteractive_confirm" in sig.parameters
                            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                        ):
                            worker_kwargs["fail_fast_on_uninteractive_confirm"] = True
                    except (TypeError, ValueError):
                        pass
                    worker = worker_cls(**worker_kwargs)
                    drained = 0
                    try:
                        for _ in range(batch_size):
                            if self._stop_event.is_set():
                                break
                            if not worker.poll_once(wait=0):
                                break
                            drained += 1
                    finally:
                        with suppress(Exception):
                            worker.close()
                    return drained

                try:
                    batch = await asyncio.to_thread(_poll_batch)
                    total_drained += batch
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.debug("Offline mailbox auto-drain skipped/failed: %s", exc)
                    break

                if batch < batch_size and not self._drain_pending:
                    break
        return total_drained

    def _record_server_epoch(self, msg: Mapping[str, Any]) -> None:
        raw_epoch = msg.get("connection_epoch")
        if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool) and raw_epoch >= 1:
            self._connection_epoch = raw_epoch

    async def _send_approval_ack(
        self,
        *,
        approval_id: str,
        request_id: str | None,
        accepted: bool,
        decision: str | None = None,
        reason: str | None = None,
    ) -> None:
        if self._ws is None:
            return
        frame: dict[str, Any] = {
            "type": "ask_approval_ack",
            "approval_id": approval_id,
            "accepted": bool(accepted),
        }
        if request_id:
            frame["request_id"] = request_id
        if self._connection_epoch is not None:
            frame["connection_epoch"] = self._connection_epoch
        if decision is not None:
            frame["decision"] = decision
        if reason is not None:
            frame["reason"] = reason
        with suppress(Exception):
            await self._send_json(frame)

    async def _dispatch_incoming_frame(self, msg: dict[str, Any]) -> None:
        mtype = str(msg.get("type") or "")
        if mtype == "welcome":
            self._record_server_epoch(msg)
            return
        if mtype == "ping":
            await self._send_json({"type": "pong", "nonce": msg.get("nonce"), "ts_ms": msg.get("ts_ms")})
            return
        if mtype == "hello_ack":
            self._record_server_epoch(msg)
            for p_ov in msg.get("plugin_policies") or ():
                if isinstance(p_ov, dict) and p_ov.get("plugin_id"):
                    self._cloud_plugin_policies[str(p_ov["plugin_id"])] = dict(p_ov)
            self._hello_ack_event.set()
            self._schedule_offline_drain()
            # Handshake is informational; never install or restart from cloud metadata.
            return
        if mtype == "drain_tasks":
            self._schedule_offline_drain()
            return
        if mtype == "plugin_policy_update":
            pid = str(msg.get("plugin_id") or "")
            if pid:
                self._cloud_plugin_policies[pid] = dict(msg)
            return
        if mtype == "ask_approval_decision":
            appr_id = str(msg.get("approval_id") or "")
            decision = str(msg.get("decision") or "deny")
            entry = self._pending_approvals.get(appr_id)
            if entry is None:
                await self._send_approval_ack(
                    approval_id=appr_id,
                    request_id=str(msg.get("request_id") or "") or None,
                    accepted=False,
                    reason="UNKNOWN_OR_EXPIRED_APPROVAL",
                )
                return
            bound_req_id = entry.get("request_id")
            bound_epoch = entry.get("connection_epoch")
            bound_seq = entry.get("local_seq")
            frame_epoch = msg.get("connection_epoch")
            frame_req_id = str(msg.get("request_id") or "").strip() or None
            frame_device_id = msg.get("device_id")

            if bound_seq != self._local_connect_seq:
                await self._send_approval_ack(
                    approval_id=appr_id, request_id=bound_req_id, accepted=False, reason="APPROVAL_EPOCH_MISMATCH"
                )
                return
            if frame_device_id is not None and self.device_id is not None and str(frame_device_id) != str(self.device_id):
                await self._send_approval_ack(
                    approval_id=appr_id, request_id=bound_req_id, accepted=False, reason="APPROVAL_DEVICE_MISMATCH"
                )
                return
            if frame_req_id and bound_req_id and frame_req_id != bound_req_id:
                await self._send_approval_ack(
                    approval_id=appr_id, request_id=bound_req_id, accepted=False, reason="APPROVAL_REQUEST_MISMATCH"
                )
                return
            expected_epoch = bound_epoch if bound_epoch is not None else self._connection_epoch
            if expected_epoch is not None:
                if (
                    isinstance(frame_epoch, bool)
                    or not isinstance(frame_epoch, int)
                    or frame_epoch != expected_epoch
                    or (self._connection_epoch is not None and frame_epoch != self._connection_epoch)
                ):
                    await self._send_approval_ack(
                        approval_id=appr_id, request_id=bound_req_id, accepted=False, reason="APPROVAL_EPOCH_MISMATCH"
                    )
                    return
            elif frame_epoch is not None and (isinstance(frame_epoch, bool) or not isinstance(frame_epoch, int) or frame_epoch < 1):
                await self._send_approval_ack(
                    approval_id=appr_id, request_id=bound_req_id, accepted=False, reason="APPROVAL_EPOCH_MISMATCH"
                )
                return

            self._pending_approvals.pop(appr_id, None)
            await self._send_approval_ack(
                approval_id=appr_id,
                request_id=bound_req_id,
                accepted=True,
                decision=decision,
            )
            fut = entry.get("future")
            if fut is not None and not fut.done():
                fut.set_result(decision)
            return
        if mtype == "rpc_cancel":
            cancel_id = str(msg.get("request_id") or "")
            pending_task = self._rpc_tasks.pop(cancel_id, None) if hasattr(self, "_rpc_tasks") else None
            if pending_task is not None and not pending_task.done():
                pending_task.cancel()
            return
        if mtype == "rpc_request":
            req_id = str(msg.get("request_id") or "")
            task = asyncio.create_task(self._handle_rpc_request(msg))
            self._active_tasks.add(task)
            if not hasattr(self, "_rpc_tasks"):
                self._rpc_tasks: dict[str, asyncio.Task[Any]] = {}
            if req_id:
                self._rpc_tasks[req_id] = task

            def _cleanup(done_task: asyncio.Task[Any], rid: str = req_id) -> None:
                self._active_tasks.discard(done_task)
                if rid and getattr(self, "_rpc_tasks", {}).get(rid) is done_task:
                    self._rpc_tasks.pop(rid, None)

            task.add_done_callback(_cleanup)

    async def _await_cross_device_ask_approval(
        self,
        *,
        request_id: str,
        action_kind: str,
        target_summary: str,
        scope_key: str,
    ) -> tuple[bool, str | None]:
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)
        approval_id = f"appr_{uuid4().hex[:14]}"
        bound_epoch = self._connection_epoch
        bound_seq = self._local_connect_seq
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending_approvals[approval_id] = {
            "future": fut,
            "request_id": request_id,
            "connection_epoch": bound_epoch,
            "local_seq": bound_seq,
        }
        try:
            req_frame: dict[str, Any] = {
                "type": "ask_approval_request",
                "approval_id": approval_id,
                "device_id": self.device_id,
                "request_id": request_id,
                "action_kind": action_kind,
                "target_summary": scrub_fn(target_summary)[:320],
                "scope_key": scrub_fn(scope_key)[:200],
                "expires_in_s": int(self.ask_timeout_seconds),
            }
            if bound_epoch is not None:
                req_frame["connection_epoch"] = bound_epoch
            await self._send_json(req_frame)
            decision = await asyncio.wait_for(fut, timeout=self.ask_timeout_seconds)
            if decision == "disconnected":
                return False, "APPROVAL_EXPIRED_ON_DISCONNECT"
            if decision == "allow_once":
                if self._local_connect_seq != bound_seq or (
                    bound_epoch is not None and self._connection_epoch != bound_epoch
                ):
                    return False, "APPROVAL_EPOCH_MISMATCH"
                return True, None
            return False, "USER_DENIED_LOCAL_READ"
        except asyncio.TimeoutError:
            return False, "APPROVAL_TIMEOUT"
        finally:
            self._pending_approvals.pop(approval_id, None)

    async def _handle_rpc_request(self, frame: Mapping[str, Any]) -> None:
        llm_rpc_fn = _daemon_attr("execute_local_llm_rpc", execute_local_llm_rpc)
        scan_args_fn = _daemon_attr("scan_arguments_for_blocked_paths", scan_arguments_for_blocked_paths)
        scrub_fn = _daemon_attr("scrub_outbound_payload", scrub_outbound_payload)

        request_id = str(frame.get("request_id") or "")
        method = str(frame.get("method") or "")
        params = frame.get("params") if isinstance(frame.get("params"), Mapping) else {}
        frame_epoch = frame.get("connection_epoch")
        req_ws = self._ws
        req_connect_seq = self._local_connect_seq
        raw_epoch = (
            frame_epoch
            if (isinstance(frame_epoch, int) and not isinstance(frame_epoch, bool) and frame_epoch >= 1)
            else self._connection_epoch
        )
        req_epoch: int | None = (
            int(raw_epoch)
            if (isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool) and raw_epoch >= 1)
            else None
        )

        async def _send_rpc_frame(payload: dict[str, Any]) -> bool:
            if (req_ws is not None and self._ws is None) or self._local_connect_seq != req_connect_seq:
                logger.debug(
                    "Dropping stale-epoch/disconnected RPC frame type=%s request_id=%s (req_seq=%s cur_seq=%s)",
                    payload.get("type"),
                    request_id,
                    req_connect_seq,
                    self._local_connect_seq,
                )
                return False
            out = dict(payload)
            if req_epoch is not None and "connection_epoch" not in out:
                out["connection_epoch"] = req_epoch
            try:
                await self._send_json(out)
                return True
            except Exception as send_exc:
                logger.debug(
                    "Outbound RPC frame send aborted (type=%s request_id=%s): %s",
                    payload.get("type"),
                    request_id,
                    send_exc,
                )
                return False

        if (
            self._connection_epoch is not None
            and frame_epoch is not None
            and (isinstance(frame_epoch, bool) or frame_epoch != self._connection_epoch)
        ):
            await _send_rpc_frame(
                {
                    "type": "rpc_error",
                    "request_id": request_id,
                    "connection_epoch": self._connection_epoch,
                    "error_code": "CONNECTION_EPOCH_MISMATCH",
                    "message": "RPC connection_epoch mismatch; ignoring stale-epoch frame.",
                }
            )
            return
        if method in REMOTE_LOCAL_ONLY_METHODS:
            error = _local_action_required()
            await _send_rpc_frame(
                {
                    "type": "rpc_error",
                    "request_id": request_id,
                    "error_code": error["error_code"],
                    "message": error["message"],
                }
            )
            return

        try:
            if method == "llm_complete":
                async def _emit_delta(delta: dict[str, Any]) -> None:
                    await _send_rpc_frame({"type": "rpc_stream", "request_id": request_id, "delta": delta})

                timeout_s = max(10.0, float(frame.get("timeout_ms") or 150_000) / 1000.0)
                llm_res = await llm_rpc_fn(
                    self.keychain,
                    params=params,
                    send_stream_delta=_emit_delta,
                    timeout=timeout_s,
                )
                if llm_res.get("_rpc_error"):
                    await _send_rpc_frame(
                        {
                            "type": "rpc_error",
                            "request_id": request_id,
                            "error_code": str(llm_res.get("error_code") or "LOCAL_LLM_ERROR"),
                            "message": str(llm_res.get("message") or "本机模型调用失败。"),
                        }
                    )
                else:
                    await _send_rpc_frame({"type": "rpc_result", "request_id": request_id, "result": llm_res})
                return

            # For curriculum_author_start, scan path-bearing fields only (lesson markdown prose
            # legitimately discusses `.env` / `.ssh` / `secrets` concepts without reading them).
            scan_target = (
                {k: params.get(k) for k in ("source_repo", "repo_path", "focus_paths") if k in params}
                if method == "curriculum_author_start"
                else params
            )
            arg_chk = scan_args_fn(scan_target, home_dir=self.home_dir)
            if not arg_chk.allowed:
                await _send_rpc_frame(
                    {
                        "type": "rpc_error",
                        "request_id": request_id,
                        "error_code": PRIVACY_BLOCKLIST_ERROR_CODE,
                        "message": arg_chk.reason,
                    }
                )
                return

            raw_timeout_ms = frame.get("timeout_ms")
            rpc_timeout_ms = (
                float(raw_timeout_ms)
                if isinstance(raw_timeout_ms, (int, float)) and not isinstance(raw_timeout_ms, bool) and raw_timeout_ms > 0
                else None
            )
            if method == "call_local_plugin":
                result = await self._rpc_call_local_plugin(request_id, params)
            elif method == "fast_search":
                result = await self._rpc_fast_search(request_id, params, timeout_ms=rpc_timeout_ms)
            elif method == "list_tree":
                result = await self._rpc_list_tree(request_id, params)
            elif method == "read_skeletons":
                result = await self._rpc_read_skeletons(request_id, params)
            elif method == "read_slices":
                result = await self._rpc_read_slices(request_id, params)
            elif method == "search_text":
                result = await self._rpc_search_text(request_id, params, timeout_ms=rpc_timeout_ms)
            elif method == "read_symbol_slice":
                result = await self._rpc_read_symbol_slice(request_id, params, timeout_ms=rpc_timeout_ms)
            elif method == "git_forensics":
                result = await self._rpc_git_forensics(request_id, params)
            elif method == "run_readonly_command":
                result = await self._rpc_run_readonly_command(request_id, params)
            elif method == "sandbox_run":
                result = await self._rpc_sandbox_run(request_id, params)
            elif method in {"repo_resolve_or_fetch", "repo_resolve_or_fetch_v2"}:
                result = await self._rpc_repo_resolve_or_fetch(request_id, params)
            elif method == "deep_research":
                result = await self._rpc_deep_research(request_id, params)
            elif method == "deep_scan_start":
                result = await self._rpc_deep_scan_start(request_id, params)
            elif method == "deep_scan_status":
                result = await self._rpc_deep_scan_status(request_id, params)
            elif method == "curriculum_author_start":
                result = await self._rpc_curriculum_author_start(request_id, params)
            elif method == "curriculum_author_status":
                result = await self._rpc_curriculum_author_status(request_id, params)
            elif method == "query_local_code_evidence":
                result = await self._rpc_query_local_code_evidence(request_id, params)
            elif method == "self_upgrade":
                result = await self._rpc_self_upgrade(request_id, params)
            elif method == "local_diagnose":
                result = await self._rpc_local_diagnose(request_id, params)
            elif method == "local_repair":
                result = await self._rpc_local_repair(request_id, params)
            elif method == "local_agent_run":
                result = await self._rpc_local_agent_run(request_id, params)
            elif method == "run_local_command":
                result = await self._rpc_run_local_command(request_id, params)
            else:
                await _send_rpc_frame(
                    {
                        "type": "rpc_error",
                        "request_id": request_id,
                        "error_code": "UNSUPPORTED_RPC_METHOD",
                        "message": f"Unsupported RPC method: {method!r}",
                    }
                )
                return

            if result.get("_rpc_error"):
                await _send_rpc_frame(
                    {
                        "type": "rpc_error",
                        "request_id": request_id,
                        "error_code": result["error_code"],
                        "message": result["message"],
                    }
                )
                return

            await _send_rpc_frame(
                {
                    "type": "rpc_result",
                    "request_id": request_id,
                    "result": await asyncio.to_thread(scrub_fn, result),
                }
            )
        except PrivacyBlocklistError as exc:
            await _send_rpc_frame(
                {
                    "type": "rpc_error",
                    "request_id": request_id,
                    "error_code": PRIVACY_BLOCKLIST_ERROR_CODE,
                    "message": str(exc),
                }
            )
        except LocalPluginError as exc:
            await _send_rpc_frame(
                {
                    "type": "rpc_error",
                    "request_id": request_id,
                    "error_code": exc.error_code,
                    "message": str(exc),
                }
            )
        except Exception as exc:
            await _send_rpc_frame(
                {
                    "type": "rpc_error",
                    "request_id": request_id,
                    "error_code": "EDGE_EXECUTION_ERROR",
                    "message": scrub_fn(str(exc))[:500],
                }
            )
