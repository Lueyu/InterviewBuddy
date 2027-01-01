"""Wire protocol envelopes, zero-code Tier-C manifest validation, and state models for EdgeWsHub."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import HTTPException

from app.domains.devices.task_kinds import scrub_payload_secrets

PolicyMode = Literal["ask", "workspace", "global"]
ApprovalTier = Literal["workspace", "ask"]
ApprovalDecision = Literal["allow_once", "deny"]
ApprovalStatus = Literal[
    "pending",
    "approved_by_user",
    "delivered",
    "acked",
    "executed",
    "denied",
    "delivery_failed",
    "outcome_unknown",
    "expired",
    "expired_on_disconnect",
]
RpcMethod = Literal[
    "call_local_plugin",
    "curriculum_author_start",
    "curriculum_author_status",
    "deep_scan_start",
    "deep_scan_status",
    "fast_search",
    "git_forensics",
    "list_tree",
    "llm_complete",
    "local_diagnose",
    "query_local_code_evidence",
    "read_skeletons",
    "read_slices",
    "read_symbol_slice",
    "repo_resolve_or_fetch",
    "repo_resolve_or_fetch_v2",
    "run_readonly_command",
    "sandbox_run",
    "search_text",
]

LEGACY_V1_RPC_METHODS: tuple[str, ...] = (
    "call_local_plugin",
    "fast_search",
    "git_forensics",
    "read_symbol_slice",
)

VALID_POLICY_MODES: frozenset[str] = frozenset({"ask", "workspace", "global"})
VALID_APPROVAL_TIERS: frozenset[str] = frozenset({"workspace", "ask"})
VALID_APPROVAL_DECISIONS: frozenset[str] = frozenset({"allow_once", "deny"})
VALID_RPC_METHODS: frozenset[str] = frozenset(
    {
        "call_local_plugin",
        "curriculum_author_start",
        "curriculum_author_status",
        "deep_scan_start",
        "deep_scan_status",
        "fast_search",
        "git_forensics",
        "list_tree",
        "llm_complete",
        "local_diagnose",
        "query_local_code_evidence",
        "read_skeletons",
        "read_slices",
        "read_symbol_slice",
        "repo_resolve_or_fetch",
        "repo_resolve_or_fetch_v2",
        "run_readonly_command",
        "sandbox_run",
        "search_text",
    }
)
REMOTE_LOCAL_ONLY_METHODS = frozenset({"self_upgrade", "local_repair", "local_agent_run", "run_local_command", "deep_research"})

def local_action_required_error() -> dict[str, Any]:
    return {"ok": False, "status": "error", "error_code": "LOCAL_ACTION_REQUIRED",
            "message": "This action must be started by the user in a trusted local terminal. Remote requests cannot authorize host changes or deep research."}

FORBIDDEN_PLUGIN_CODE_KEYS: frozenset[str] = frozenset(
    {
        "code",
        "source",
        "source_code",
        "script",
        "entrypoint",
        "entrypoint_code",
        "mcp_command",
        "bytecode",
        "bundle",
        "wheel",
        "tarball",
        "files",
    }
)
ASK_APPROVAL_TTL_SECONDS = 60


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def offline_error(message: str | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error_code": "DEVICE_OFFLINE",
        "message": message or "配对的电脑已断开，未取得本次请求的结果。请检查设备连接。",
    }


def daemon_upgrade_required_error(method: str, device_id: int) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error_code": "DAEMON_UPGRADE_REQUIRED",
        "message": f"当前在线的本地边缘守护进程不支持 `{method}` RPC（可能是旧版 v1 进程未重启），请先升级或重启本地守护进程。",
        "suggestions": [
            "若已装新版 CLI，直接执行 `interviewbuddy daemon restart`",
            "在「设置与设备」查看本机升级步骤，升级后重新连接",
        ],
        "ui_navigate": "/settings?tab=devices",
        "device_id": device_id,
        "transport": "wss",
    }


def default_rpc_timeout_ms(method: str) -> int:
    if method == "llm_complete":
        return 180_000
    if method in ("repo_resolve_or_fetch", "repo_resolve_or_fetch_v2"):
        return 150_000
    if method == "query_local_code_evidence":
        return 135_000
    if method in ("sandbox_run", "local_diagnose", "search_text", "fast_search"):
        return 30_000
    return 15_000


def clean_str_list(raw: Any, *, max_items: int = 64, max_len: int = 260, scrub: bool = True) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw[:max_items]:
        txt = str(item).strip()[:max_len]
        if not txt:
            continue
        val = str(scrub_payload_secrets(txt)) if scrub else txt
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def ensure_no_plugin_code_keys(payload: Mapping[str, Any]) -> None:
    """Reject any payload attempting to upload or mutate executable Tier-C plugin code."""
    offending = sorted(set(payload.keys()) & FORBIDDEN_PLUGIN_CODE_KEYS)
    if offending:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "CLOUD_PLUGIN_CODE_UPLOAD_FORBIDDEN",
                "message": f"Tier-C 本地插件遵循零源码上云契约，禁止传输可执行代码字段：{', '.join(offending)}",
            },
        )


def sanitize_tier_c_plugins(raw_plugins: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """Validate and scrub Tier-C plugin manifests from daemon `hello` (schemas only, 0 bytes code)."""
    cleaned: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw in (raw_plugins or ())[:64]:
        if not isinstance(raw, Mapping):
            continue
        ensure_no_plugin_code_keys(raw)
        pid = str(raw.get("plugin_id") or raw.get("id") or "").strip()[:120]
        if not pid or pid in seen_ids:
            continue
        seen_ids.add(pid)
        tools_out: list[dict[str, Any]] = []
        seen_tools: set[str] = set()
        for raw_tool in (raw.get("tools") or ())[:64]:
            if not isinstance(raw_tool, Mapping):
                continue
            ensure_no_plugin_code_keys(raw_tool)
            t_name = str(raw_tool.get("name") or "").strip()[:120]
            if not t_name or t_name in seen_tools:
                continue
            seen_tools.add(t_name)
            raw_schema = raw_tool.get("input_schema")
            schema = dict(raw_schema) if isinstance(raw_schema, Mapping) else {"type": "object", "properties": {}}
            if len(json.dumps(schema, ensure_ascii=False)) > 16_384:
                schema = {"type": "object", "properties": {}}
            tools_out.append(
                {
                    "name": t_name,
                    "description": str(scrub_payload_secrets(str(raw_tool.get("description") or "")[:600])),
                    "input_schema": scrub_payload_secrets(schema),
                }
            )
        cleaned.append(
            {
                "plugin_id": pid,
                "name": str(scrub_payload_secrets(str(raw.get("name") or pid)[:160])),
                "version": str(raw.get("version") or "0.1.0")[:40],
                "description": str(scrub_payload_secrets(str(raw.get("description") or "")[:800])),
                "local_enabled": bool(raw.get("enabled", True)),
                "tools": tools_out,
            }
        )
    return cleaned


@dataclass
class PendingAskApproval:
    approval_id: str
    workspace_id: int
    device_id: int
    device_name: str
    action_kind: str
    target_summary: str
    scope_key: str
    request_id: str | None
    created_at: datetime
    expires_at: datetime
    connection_epoch: int = 1
    conn_token: str = ""
    status: ApprovalStatus = "pending"
    decision: ApprovalDecision | None = None
    user_decided_at: datetime | None = None
    delivered_at: datetime | None = None
    acked_at: datetime | None = None
    executed_at: datetime | None = None
    delivery_error: str | None = None
    replay_allowed: bool = False

    def serialize(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "workspace_id": self.workspace_id,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "action_kind": self.action_kind,
            "target_summary": self.target_summary,
            "scope_key": self.scope_key,
            "request_id": self.request_id,
            "connection_epoch": self.connection_epoch,
            "status": self.status,
            "lifecycle_state": self.status,
            "decision": self.decision,
            "executed": self.status == "executed",
            "replay_allowed": self.replay_allowed,
            "delivery_error": self.delivery_error,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "user_decided_at": self.user_decided_at.isoformat() if self.user_decided_at else None,
            "delivered_at": self.delivered_at.isoformat() if self.delivered_at else None,
            "acked_at": self.acked_at.isoformat() if self.acked_at else None,
            "executed_at": self.executed_at.isoformat() if self.executed_at else None,
        }


@dataclass
class EdgeWsConnection:
    conn_token: str
    device_id: int
    workspace_id: int
    account_id: int | None
    device_name: str
    send_json: Callable[[dict[str, Any]], Awaitable[None]]
    close_ws: Callable[[int, str], Awaitable[None]]
    connection_epoch: int = 1
    policy_mode: PolicyMode = "workspace"
    authorized_roots: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)
    protocol_version: int = 1
    rpc_methods: list[str] = field(default_factory=list)
    managed_repos: list[str] = field(default_factory=list)
    local_models: list[dict[str, Any]] = field(default_factory=list)
    local_author_runners: list[dict[str, Any]] = field(default_factory=list)
    cli_fingerprint: str = ""
    codekit_fingerprint: str = ""
    combined_fingerprint: str = ""
    auto_upgrade_enabled: bool = False
    rtt_ms: int | None = None
    connected_at: datetime = field(default_factory=utcnow)
    last_seen_at: datetime = field(default_factory=utcnow)
    pending_pings: dict[str, float] = field(default_factory=dict)


@dataclass
class PendingRpc:
    request_id: str
    conn_token: str
    device_id: int
    future: asyncio.Future[dict[str, Any]]
    connection_epoch: int = 1
    on_progress: Callable[[dict[str, Any]], Any] | None = None
    on_stream: Callable[[dict[str, Any]], Any] | None = None


__all__ = [
    "ASK_APPROVAL_TTL_SECONDS",
    "ApprovalDecision",
    "ApprovalStatus",
    "ApprovalTier",
    "EdgeWsConnection",
    "FORBIDDEN_PLUGIN_CODE_KEYS",
    "LEGACY_V1_RPC_METHODS",
    "PendingAskApproval",
    "PendingRpc",
    "PolicyMode",
    "RpcMethod",
    "VALID_APPROVAL_DECISIONS",
    "VALID_APPROVAL_TIERS",
    "VALID_POLICY_MODES",
    "VALID_RPC_METHODS",
    "clean_str_list",
    "daemon_upgrade_required_error",
    "default_rpc_timeout_ms",
    "ensure_no_plugin_code_keys",
    "offline_error",
    "sanitize_local_author_runners",
    "sanitize_tier_c_plugins",
    "send_rpc_cancel",
    "utcnow",
]


async def send_rpc_cancel(conn: EdgeWsConnection, request_id: str) -> None:
    """Best-effort rpc_cancel frame so the daemon aborts timed-out/cancelled RPC work."""
    with suppress(Exception, asyncio.CancelledError):
        await conn.send_json({"type": "rpc_cancel", "request_id": request_id})


def sanitize_local_author_runners(raw_runners: Any) -> list[dict[str, Any]]:
    """Validate public metadata of locally whitelisted curriculum runners from daemon hello (zero shell strings)."""
    if not isinstance(raw_runners, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_runners[:16]:
        if not isinstance(item, Mapping):
            continue
        rid = str(item.get("runner_id") or "").strip()[:64]
        if not rid or rid in seen:
            continue
        seen.add(rid)
        out.append({
            "runner_id": rid,
            "label": str(scrub_payload_secrets(str(item.get("label") or rid)[:120])),
            "detected": bool(item.get("detected", True)),
            "enabled": bool(item.get("enabled", False)),
            "reason": str(scrub_payload_secrets(str(item.get("reason") or "")[:200])),
        })
    return out


def snapshot_meta(conn: EdgeWsConnection) -> dict[str, Any]:
    return {
        "connection_epoch": conn.connection_epoch,
        "policy_mode": conn.policy_mode, "authorized_roots": list(conn.authorized_roots),
        "protocol_version": conn.protocol_version, "rpc_methods": list(conn.rpc_methods),
        "managed_repos": list(conn.managed_repos),
        "cli_fingerprint": conn.cli_fingerprint,
        "codekit_fingerprint": conn.codekit_fingerprint,
        "combined_fingerprint": conn.combined_fingerprint,
        "auto_upgrade_enabled": conn.auto_upgrade_enabled,
    }
