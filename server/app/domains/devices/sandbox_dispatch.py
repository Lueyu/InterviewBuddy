"""Paired-device sandbox verification dispatch for async code grading (zero server exec).

Respects ADR-0007 / ADR-0013 / ADR-0019 strictly:
- The server NEVER probes local Docker or runs untrusted candidate code.
- Enforces workspace non-demo and `sandbox` pack capability on BOTH WSS and mailbox paths.
- In-process API / inline grading dispatches synchronously over Edge WSS (`sandbox_run`).
- Standalone Worker processes check for an online Docker-capable paired device with
  `tasks:pull` scope in PG, enqueue a `sandbox.verify_code` mailbox task, wait boundedly
  for completion, cancel unclaimed `queued` tasks on timeout/cancellation, and NEVER
  auto-retry an in-flight/unconfirmed execution.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, update

from app import db as app_db
from app.ai.packs import pack_allows_capability
from app.domains.devices.pairing import DEVICE_ONLINE_WINDOW_SECONDS, utcnow
from app.domains.devices.service import enqueue_device_task
from app.domains.devices.task_kinds import DeviceTaskKind
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.models.device import Device, DeviceTask
from app.models.workspace import Workspace

logger = logging.getLogger("interviewbuddy.sandbox_dispatch")

_DENIED_RPC_CODES = frozenset({
    "USER_DENIED_LOCAL_READ",
    "DAEMON_UPGRADE_REQUIRED",
    "LOCAL_ACTION_REQUIRED",
    "LOCAL_POLICY_DENIED",
})

_WAKEUP_DEBOUNCE_SECONDS = 10.0
_last_wakeup_by_device: dict[int, tuple[frozenset[str], float]] = {}


class _CaseResult(BaseModel):
    model_config = ConfigDict(strict=True)
    name: str
    passed: bool
    stdout: str | None = None
    stderr: str | None = None
    error: str | None = None


class _ExecutionResult(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    ok: bool
    status: Literal[
        "passed",
        "failed",
        "no_test_cases",
        "timeout",
        "resource_exceeded",
        "security_blocked",
        "unavailable",
        "error",
    ]
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: float = Field(default=0.0, ge=0)
    acquire_ms: float = Field(default=0.0, ge=0)
    exec_mode: str = "device"
    passed_count: int = Field(default=0, ge=0)
    total_count: int = Field(default=0, ge=0)
    cleaned_up: bool = True
    test_results: list[_CaseResult] = Field(default_factory=list, max_length=20)


def _unconfirmed_result(*, transport: str, device_id: int | None = None, detail: str = "") -> dict[str, Any]:
    return {
        "ok": False,
        "status": "unconfirmed",
        "error_code": "EXECUTION_UNCONFIRMED",
        "server_exec": False,
        "transport": transport,
        "device_id": device_id,
        "stderr": detail[:300],
    }


def _validate_device_execution_result(
    raw: Any,
    *,
    expected_case_count: int,
    transport: str,
    device_id: int | None,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _unconfirmed_result(transport=transport, device_id=device_id, detail="Non-dict sandbox payload")
    try:
        parsed = _ExecutionResult.model_validate(raw)
    except ValidationError:
        return _unconfirmed_result(transport=transport, device_id=device_id, detail="Invalid sandbox payload schema")

    if not expected_case_count and not parsed.test_results:
        if parsed.status == "passed":
            parsed.status = "no_test_cases"
        parsed.passed_count = 0
        parsed.total_count = 0

    inconsistent = (
        (parsed.status == "no_test_cases" and (expected_case_count or parsed.test_results))
        or parsed.passed_count > parsed.total_count
        or parsed.ok != (parsed.status in {"passed", "no_test_cases"})
        or (
            parsed.status == "passed"
            and (
                not expected_case_count
                or parsed.total_count != expected_case_count
                or parsed.total_count != parsed.passed_count
                or len(parsed.test_results) != parsed.total_count
                or not all(t.passed for t in parsed.test_results)
            )
        )
    )
    if inconsistent:
        return _unconfirmed_result(transport=transport, device_id=device_id, detail="Inconsistent sandbox test counts")

    bounded_cases = [
        {
            "name": tc.name[:120],
            "passed": tc.passed,
            **({"stdout": tc.stdout[:400]} if tc.stdout is not None else {}),
            **({"stderr": tc.stderr[:400]} if tc.stderr is not None else {}),
            **({"error": tc.error[:400]} if tc.error is not None else {}),
        }
        for tc in parsed.test_results[:20]
    ]
    dumped = parsed.model_dump()
    dumped["stdout"] = dumped["stdout"][:4000]
    dumped["stderr"] = dumped["stderr"][:4000]
    dumped["test_results"] = bounded_cases
    return {
        **dumped,
        "transport": transport,
        "device_id": device_id,
        "server_exec": False,
    }


def _is_device_recently_seen_online(device: Device, *, now: datetime) -> bool:
    """Cross-process liveness check using DB heartbeat maintained by live WSS ping/disconnect."""
    if device.revoked_at is not None or device.last_seen_at is None:
        return False
    seen = device.last_seen_at
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return (now - seen).total_seconds() <= DEVICE_ONLINE_WINDOW_SECONDS


def _build_verify_params(req_payload: dict[str, Any]) -> dict[str, Any]:
    # Host-free exam code verification always uses `snippet_verify` so cloud deployments
    # (`can_transfer_source=False`) allow isolated snippet execution without a repo source grant.
    params: dict[str, Any] = {
        "purpose": "snippet_verify",
        "language": "python",
        "code": str(req_payload.get("code") or ""),
        "test_cases": list(req_payload.get("test_cases") or ()),
    }
    if req_payload.get("timeout_seconds") is not None:
        params["timeout_seconds"] = min(15.0, max(0.5, float(req_payload["timeout_seconds"])))
    if req_payload.get("stdin") is not None:
        params["stdin"] = str(req_payload["stdin"])
    return params


async def _check_workspace_sandbox_eligibility(workspace_id: int, factory: Any) -> tuple[bool, str | None]:
    """Fail-closed check ensuring workspace exists, is not demo, and enables `sandbox` capability."""
    try:
        async with factory() as session:
            ws = await session.get(Workspace, workspace_id)
            if ws is None or ws.is_demo:
                return False, "DEVICE_REQUIRED"
            if not pack_allows_capability(ws, "sandbox"):
                return False, "PACK_SANDBOX_DISABLED"
            return True, None
    except Exception as exc:
        logger.warning("sandbox workspace eligibility lookup unavailable: %s", type(exc).__name__)
        return False, "DEVICE_LOOKUP_UNAVAILABLE"


async def _cancel_queued_task(factory: Any, task_id: str, reason: str) -> bool:
    try:
        async with factory() as cancel_session:
            res = await cancel_session.execute(
                update(DeviceTask)
                .where(DeviceTask.id == task_id, DeviceTask.status == "queued")
                .values(status="rejected", error_message=reason[:300], updated_at=utcnow())
            )
            await cancel_session.commit()
            return (res.rowcount or 0) > 0
    except Exception:
        return False


async def dispatch_workspace_sandbox_verify(
    workspace_id: int,
    req_payload: dict[str, Any],
    *,
    session_factory: Any = None,
    timeout_seconds: float = 22.0,
    poll_interval_seconds: float = 0.35,
) -> dict[str, Any]:
    """Execute coding-question verification on the workspace's online paired Docker device."""
    params = _build_verify_params(req_payload)
    case_count = len(params["test_cases"])
    bounded_timeout = max(1.0, min(25.0, float(timeout_seconds)))
    factory = session_factory or app_db.SessionLocal

    eligible, deny_code = await _check_workspace_sandbox_eligibility(workspace_id, factory)
    if not eligible:
        return {
            "ok": False,
            "status": "unavailable",
            "error_code": deny_code or "DEVICE_REQUIRED",
            "server_exec": False,
        }

    hub = get_edge_ws_hub()
    conn = hub.find_online_device_with_capability(
        workspace_id=workspace_id,
        capability="docker",
        required_method="sandbox_run",
    )
    if conn is not None:
        if conn.policy_mode == "ask":
            return {
                "ok": False,
                "status": "denied",
                "error_code": "LOCAL_APPROVAL_REQUIRED",
                "server_exec": False,
                "transport": "wss",
                "device_id": conn.device_id,
                "stderr": "Device policy_mode is 'ask'; background async grading cannot block on interactive approval.",
            }
        rpc = await hub.dispatch_rpc(
            workspace_id=workspace_id,
            device_id=conn.device_id,
            method="sandbox_run",
            params={"task_kind": "sandbox.verify_code", **params},
            timeout_ms=int(bounded_timeout * 1000),
        )
        if not rpc.get("ok"):
            err_code = str(rpc.get("error_code") or "EXECUTION_UNCONFIRMED")
            if err_code in _DENIED_RPC_CODES:
                return {
                    "ok": False,
                    "status": "denied",
                    "error_code": err_code,
                    "server_exec": False,
                    "transport": "wss",
                    "device_id": conn.device_id,
                    "stderr": str(rpc.get("message") or "")[:300],
                }
            if err_code == "DEVICE_OFFLINE":
                return {
                    "ok": False,
                    "status": "unavailable",
                    "error_code": "DEVICE_OFFLINE",
                    "server_exec": False,
                    "transport": "wss",
                    "device_id": conn.device_id,
                }
            return _unconfirmed_result(
                transport="wss",
                device_id=conn.device_id,
                detail=str(rpc.get("message") or err_code),
            )
        return _validate_device_execution_result(
            rpc.get("result"),
            expected_case_count=case_count,
            transport="wss",
            device_id=conn.device_id,
        )

    task_id: str | None = None
    target_device_id: int | None = None
    try:
        async with factory() as session:
            devices = (
                await session.scalars(
                    select(Device)
                    .where(Device.workspace_id == workspace_id, Device.revoked_at.is_(None))
                    .order_by(Device.last_seen_at.desc().nullslast(), Device.id.asc())
                )
            ).all()
            if not devices:
                return {
                    "ok": False,
                    "status": "unavailable",
                    "error_code": "DEVICE_REQUIRED",
                    "server_exec": False,
                    "transport": "device_mailbox",
                }
            now = utcnow()
            online_docker = [
                d
                for d in devices
                if _is_device_recently_seen_online(d, now=now)
                and "docker" in (d.capabilities_json or ())
                and "tasks:pull" in (d.scopes_json or ())
            ]
            if not online_docker:
                return {
                    "ok": False,
                    "status": "unavailable",
                    "error_code": "DEVICE_OFFLINE",
                    "server_exec": False,
                    "transport": "device_mailbox",
                }
            target = online_docker[0]
            target_device_id = int(target.id)
            task = await enqueue_device_task(
                session,
                workspace_id=workspace_id,
                account_id=target.account_id,
                device_id=target_device_id,
                kind=DeviceTaskKind.SANDBOX_VERIFY_CODE,
                params=params,
            )
            task_id = str(task.id)
            await session.commit()
    except Exception as exc:
        logger.warning("sandbox device lookup/enqueue unavailable: %s", type(exc).__name__)
        return {
            "ok": False,
            "status": "unavailable",
            "error_code": "DEVICE_LOOKUP_UNAVAILABLE",
            "server_exec": False,
            "transport": "device_mailbox",
        }

    deadline = time.monotonic() + bounded_timeout
    sleep_step = max(0.05, min(1.0, float(poll_interval_seconds)))
    transient_errors = 0
    try:
        while time.monotonic() < deadline:
            await asyncio.sleep(min(sleep_step, max(0.01, deadline - time.monotonic())))
            try:
                async with factory() as poll_session:
                    row = await poll_session.get(DeviceTask, task_id)
                transient_errors = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                transient_errors += 1
                logger.debug("sandbox mailbox poll transient error (%s/3): %s", transient_errors, type(exc).__name__)
                if transient_errors >= 3:
                    cancelled = await _cancel_queued_task(
                        factory, task_id, "Cancelled after repeated mailbox poll errors before claim"
                    )
                    if cancelled:
                        return {
                            "ok": False,
                            "status": "unavailable",
                            "error_code": "DEVICE_LOOKUP_UNAVAILABLE",
                            "server_exec": False,
                            "transport": "device_mailbox",
                            "device_id": target_device_id,
                        }
                    return _unconfirmed_result(
                        transport="device_mailbox",
                        device_id=target_device_id,
                        detail=type(exc).__name__,
                    )
                continue

            if row is None:
                return _unconfirmed_result(
                    transport="device_mailbox",
                    device_id=target_device_id,
                    detail="Sandbox mailbox task missing",
                )
            if row.status == "done":
                return _validate_device_execution_result(
                    row.result_json,
                    expected_case_count=case_count,
                    transport="device_mailbox",
                    device_id=target_device_id,
                )
            if row.status == "rejected":
                return {
                    "ok": False,
                    "status": "denied",
                    "error_code": "DEVICE_DENIED",
                    "server_exec": False,
                    "transport": "device_mailbox",
                    "device_id": target_device_id,
                    "stderr": str(row.error_message or "")[:300],
                }
            if row.status in ("failed", "expired"):
                return _unconfirmed_result(
                    transport="device_mailbox",
                    device_id=target_device_id,
                    detail=str(row.error_message or row.status),
                )
    except asyncio.CancelledError:
        await _cancel_queued_task(factory, task_id, "Cancelled after async grading step was cancelled before claim")
        raise

    # Bounded wait elapsed: cancel ONLY if still unclaimed (`queued`); never cancel/retry if leased!
    if await _cancel_queued_task(factory, task_id, "Async code grading wait timed out before device claimed task"):
        return {
            "ok": False,
            "status": "unavailable",
            "error_code": "DEVICE_OFFLINE",
            "server_exec": False,
            "transport": "device_mailbox",
            "device_id": target_device_id,
        }

    return _unconfirmed_result(
        transport="device_mailbox",
        device_id=target_device_id,
        detail="Device claimed sandbox task but did not return before timeout; not retrying.",
    )


async def wake_connected_devices_for_queued_tasks(
    *,
    session_factory: Any = None,
    debounce_seconds: float = _WAKEUP_DEBOUNCE_SECONDS,
) -> int:
    """Wake in-process Edge WSS connections for queued mailbox tasks with per-device debounce."""
    hub = get_edge_ws_hub()
    connected_ids = hub.connected_device_ids()
    if not connected_ids:
        _last_wakeup_by_device.clear()
        return 0
    connected_set = set(connected_ids)
    for stale_id in [did for did in _last_wakeup_by_device if did not in connected_set]:
        _last_wakeup_by_device.pop(stale_id, None)

    factory = session_factory or app_db.SessionLocal
    now = utcnow()
    async with factory() as session:
        rows = (
            await session.execute(
                select(DeviceTask.id, DeviceTask.workspace_id, DeviceTask.device_id).where(
                    DeviceTask.status == "queued",
                    DeviceTask.device_id.in_(connected_ids),
                    DeviceTask.expires_at > now,
                )
            )
        ).all()

    by_device: dict[int, tuple[int, set[str]]] = {}
    for task_id, ws_id, dev_id in rows:
        if dev_id is None:
            continue
        did = int(dev_id)
        entry = by_device.get(did)
        if entry is None:
            by_device[did] = (int(ws_id), {str(task_id)})
        else:
            entry[1].add(str(task_id))

    for idle_id in [did for did in _last_wakeup_by_device if did not in by_device]:
        _last_wakeup_by_device.pop(idle_id, None)

    now_mono = time.monotonic()
    woken = 0
    for did, (ws_id, task_ids) in by_device.items():
        frozen = frozenset(task_ids)
        prev = _last_wakeup_by_device.get(did)
        if prev is not None and prev[0] == frozen and (now_mono - prev[1]) < debounce_seconds:
            continue
        sent = await hub.notify_drain_tasks(ws_id, device_id=did)
        if sent > 0:
            _last_wakeup_by_device[did] = (frozen, now_mono)
            woken += sent
    return woken


async def run_device_mailbox_wakeup_loop(session_factory: Any, *, interval_seconds: float = 2.5) -> None:
    """Wake live WSS daemons when standalone workers enqueue device tasks (0 DB queries when idle)."""
    sleep_s = max(0.5, float(interval_seconds))
    while True:
        try:
            await asyncio.sleep(sleep_s)
            await wake_connected_devices_for_queued_tasks(session_factory=session_factory)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("device mailbox wakeup iteration skipped: %s", type(exc).__name__)


__all__ = [
    "dispatch_workspace_sandbox_verify",
    "run_device_mailbox_wakeup_loop",
    "wake_connected_devices_for_queued_tasks",
]
