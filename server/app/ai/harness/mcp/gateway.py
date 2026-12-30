"""MCP 权限网关、统一超时守卫与只读取证工具熔断器（R3）。"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
import json
from pathlib import PurePosixPath
import re
import time
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import CODE_TOOL_ORDER, EXEC_TOOL_ORDER, WEB_TOOL_NAME
from app.ai.harness.mcp.auth import (
    MCP_SCOPE_COACH,
    MCP_SCOPE_PROPOSE,
    MCP_SCOPE_READ,
)
from app.ai.telemetry.diagnostics import redact_sensitive_payload
from app.models import Project

if TYPE_CHECKING:
    from app.ai.harness.tools.registry import AgentToolContext

MCP_EVIDENCE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "search_bank",
        "read_note",
        "search_code",
        "read_file_lines",
        "get_user_memory",
    }
)

TRANSPORT_ERROR_CODES: frozenset[str] = frozenset(
    {
        "mcp_tool_timeout",
        "mcp_transport_error",
        "mcp_protocol_error",
        "mcp_server_error",
    }
)

CircuitState = Literal["CLOSED", "OPEN", "HALF_OPEN"]
PathValidatorFn = Callable[[str], bool]
SourceRedactorFn = Callable[[str], str]
ProjectOwnerCheckerFn = Callable[[AsyncSession, "AgentToolContext", int], Awaitable[bool]]

_TEXT_EXTENSIONS = frozenset(
    {
        ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".java",
        ".go", ".rs", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php",
        ".swift", ".kt", ".kts", ".scala", ".sh", ".ps1", ".sql", ".proto",
        ".graphql", ".vue", ".svelte", ".html", ".css", ".scss", ".md", ".rst",
        ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg", ".xml", ".gradle",
    }
)
_SKIP_PARTS = frozenset(
    {
        ".git", ".venv", "venv", "node_modules", "vendor", "dist", "build", ".next",
        "__pycache__", ".idea", ".vscode", ".ssh", ".aws", ".azure", "credentials",
        "secrets", "personal", "attachments", "exports", "backups", "data", "datasets",
        "logs", ".tmp", ".codex", ".agents",
    }
)
_SKIP_NAMES = frozenset(
    {
        "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock",
        "id_rsa", "id_ed25519", ".npmrc", ".pypirc", ".netrc",
    }
)
_SECRET_NAME_RE = re.compile(r"(^|[._-])(secrets?|credentials?|tokens?|passwords?)([._-]|$)", re.I)


def _default_is_safe_source_path(path: str) -> bool:
    if not isinstance(path, str) or not path or len(path) > 512 or path.endswith("/"):
        return False
    if "\\" in path or any(ord(c) < 32 for c in path) or ":" in path or path.startswith("/"):
        return False
    parts = path.split("/")
    if any(p in ("", ".", "..") or p.casefold() in _SKIP_PARTS for p in parts):
        return False
    name = parts[-1].casefold()
    if name.startswith(".env") or name in _SKIP_NAMES or _SECRET_NAME_RE.search(name):
        return False
    return PurePosixPath(name).suffix in _TEXT_EXTENSIONS or name in {
        "readme", "dockerfile", "makefile", "cmakelists.txt", "containerfile"
    }


def _default_redact_source(text: str) -> str:
    text = re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
        lambda m: "[REDACTED]" + "\n" * m.group(0).count("\n"),
        text,
        flags=re.S,
    )
    text = re.sub(
        r"(?i)\b(?:sk-[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{16,}|github_pat_[a-z0-9_]{16,}|AKIA[A-Z0-9]{16})\b",
        "[REDACTED]",
        text,
    )
    text = re.sub(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/'\"]+:[^\s/@'\"]+@", r"\1[REDACTED]@", text)
    text = re.sub(
        r"""(?im)(["']?(?:[\w-]*(?:api[_-]?key|access[_-]?key|client[_-]?secret|secret[_-]?key|password|passwd|token|authorization)[\w-]*)["']?\s*(?::[^=\n]{0,30})?\s*[:=]\s*)([^\n]+)""",
        lambda m: m.group(1) + '"[REDACTED]"',
        text,
    )
    return text


_DOMAIN_PATH_VALIDATOR: PathValidatorFn | None = None
_DOMAIN_SOURCE_REDACTOR: SourceRedactorFn | None = None
_DOMAIN_PROJECT_OWNER_CHECKER: ProjectOwnerCheckerFn | None = None


def register_mcp_domain_validators(
    *,
    path_validator: PathValidatorFn | None = None,
    source_redactor: SourceRedactorFn | None = None,
    project_owner_checker: ProjectOwnerCheckerFn | None = None,
) -> None:
    """Register domain-layer path/redaction/ownership hooks without `app.ai.* -> app.domains.*` imports."""
    global _DOMAIN_PATH_VALIDATOR, _DOMAIN_SOURCE_REDACTOR, _DOMAIN_PROJECT_OWNER_CHECKER
    if path_validator is not None:
        _DOMAIN_PATH_VALIDATOR = path_validator
    if source_redactor is not None:
        _DOMAIN_SOURCE_REDACTOR = source_redactor
    if project_owner_checker is not None:
        _DOMAIN_PROJECT_OWNER_CHECKER = project_owner_checker


def is_safe_mcp_source_path(norm_path: str) -> bool:
    if not _default_is_safe_source_path(norm_path):
        return False
    if _DOMAIN_PATH_VALIDATOR is not None:
        return bool(_DOMAIN_PATH_VALIDATOR(norm_path))
    return True


def _is_positive_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def _permission_denied(tool_name: str, reason: str, *, recovery_hint: str | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error_code": "mcp_permission_denied",
        "tool": tool_name,
        "reason": reason,
        "recovery_hint": recovery_hint
        or "Only the 5 allowlisted read-only evidence tools within the active workspace scope are permitted.",
    }


class McpUnauthorizedError(PermissionError):
    """Structured fail-closed unauthorized error raised when MCP caller identity/workspace is missing."""

    def __init__(
        self,
        message: str = "MCP caller context requires explicit authenticated principal and positive workspace_id.",
        *,
        error_code: str = "MCP_UNAUTHORIZED",
    ) -> None:
        self.error_code = error_code
        self.message = message
        super().__init__(json.dumps(self.to_payload(), ensure_ascii=False))

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "error",
            "error_code": self.error_code,
            "message": self.message,
        }


def is_transport_failure_payload(payload: Mapping[str, Any] | None) -> bool:
    if not isinstance(payload, Mapping):
        return False
    code = str(payload.get("error_code") or "").strip()
    return code in TRANSPORT_ERROR_CODES


class McpPermissionGateway:
    """Enforces 5-tool read-only allowlist, workspace/project isolation, path safety, and secret redaction."""

    def __init__(
        self,
        *,
        allowed_tools: frozenset[str] = MCP_EVIDENCE_TOOL_NAMES,
        max_read_lines: int = 150,
    ) -> None:
        self.allowed_tools = allowed_tools
        self.max_read_lines = max_read_lines

    def authorize_call(
        self,
        ctx: AgentToolContext | None,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Synchronous gateway pre-checks before crossing the MCP boundary. Returns error dict or None."""
        if tool_name not in self.allowed_tools:
            return _permission_denied(
                tool_name,
                f"tool {tool_name!r} is not in the MCP read-only evidence allowlist",
            )

        if ctx is None or not _is_positive_int(ctx.workspace_id):
            return _permission_denied(
                tool_name,
                "valid positive workspace_id is required",
                recovery_hint="Bind a valid workspace_id before calling MCP evidence tools.",
            )

        args = dict(arguments or {})
        if "workspace_id" in args and args["workspace_id"] != ctx.workspace_id:
            return _permission_denied(tool_name, "cross-workspace argument mismatch")

        if "project_id" in args and args["project_id"] is not None:
            if not _is_positive_int(args["project_id"]):
                return _permission_denied(tool_name, "project_id must be a positive integer")

        if tool_name == "read_file_lines":
            raw_path = args.get("path")
            if not isinstance(raw_path, str) or not raw_path.strip():
                return {
                    "ok": False,
                    "status": "error",
                    "error_code": "invalid_tool_arguments",
                    "tool": tool_name,
                    "errors": [{"field": "path", "message": "non-empty path is required"}],
                    "recovery_hint": "Provide a valid repository-relative source path.",
                }
            norm_path = raw_path.strip().replace("\\", "/").lstrip("/")
            if not is_safe_mcp_source_path(norm_path):
                return {
                    "ok": False,
                    "status": "error",
                    "error_code": "unsafe_path_blocked",
                    "tool": tool_name,
                    "path": norm_path,
                    "recovery_hint": "Only safe repository-relative source paths without '..' or secret filenames are allowed.",
                }
            start_line = args.get("start_line", 1)
            end_line = args.get("end_line", 80)
            if not _is_positive_int(start_line) or not _is_positive_int(end_line):
                return {
                    "ok": False,
                    "status": "error",
                    "error_code": "invalid_tool_arguments",
                    "tool": tool_name,
                    "errors": [{"field": "start_line/end_line", "message": "line bounds must be positive integers"}],
                    "recovery_hint": f"Pass positive integer line numbers with end_line - start_line <= {self.max_read_lines}.",
                }
            if end_line < start_line or (end_line - start_line) > self.max_read_lines:
                return {
                    "ok": False,
                    "status": "error",
                    "error_code": "invalid_tool_arguments",
                    "tool": tool_name,
                    "errors": [
                        {
                            "field": "end_line",
                            "message": f"line window must satisfy 0 <= end_line - start_line <= {self.max_read_lines}",
                        }
                    ],
                    "recovery_hint": f"Request at most {self.max_read_lines} lines per call.",
                }

        return None

    async def authorize_call_with_session(
        self,
        session: AsyncSession | None,
        ctx: AgentToolContext | None,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Full gateway check including async project_id -> workspace_id ownership verification."""
        sync_err = self.authorize_call(ctx, tool_name, arguments)
        if sync_err is not None:
            return sync_err

        assert ctx is not None
        args = dict(arguments or {})
        if session is not None and tool_name in ("search_code", "read_file_lines"):
            req_pid = args.get("project_id")
            if _is_positive_int(req_pid):
                if _DOMAIN_PROJECT_OWNER_CHECKER is not None:
                    owned = await _DOMAIN_PROJECT_OWNER_CHECKER(session, ctx, req_pid)
                    if not owned:
                        return _permission_denied(tool_name, "project_id does not belong to the active workspace")
                else:
                    owner_ws = await session.scalar(select(Project.workspace_id).where(Project.id == req_pid))
                    if isinstance(owner_ws, int) and not isinstance(owner_ws, bool) and owner_ws != ctx.workspace_id:
                        return _permission_denied(tool_name, "project_id does not belong to the active workspace")
        return None

    def redact_output(self, payload: Mapping[str, Any], *, tool_name: str | None = None) -> dict[str, Any]:
        """Redact secrets and credentials from MCP tool results before returning to caller."""
        redacted = redact_sensitive_payload(
            dict(payload),
            max_str_bytes=65_536,
            max_depth=16,
            max_items=512,
        )
        if not isinstance(redacted, dict):
            return {"ok": False, "status": "error", "error_code": "mcp_invalid_payload"}
        redactor = _DOMAIN_SOURCE_REDACTOR or _default_redact_source
        if tool_name in ("search_code", "read_file_lines"):
            if isinstance(redacted.get("content"), str):
                redacted["content"] = redactor(redacted["content"])
            if isinstance(redacted.get("items"), list):
                cleaned_items: list[Any] = []
                for item in redacted["items"]:
                    if isinstance(item, dict):
                        copy_item = dict(item)
                        for txt_key in ("text", "excerpt", "content", "snippet"):
                            if isinstance(copy_item.get(txt_key), str):
                                copy_item[txt_key] = redactor(copy_item[txt_key])
                        cleaned_items.append(copy_item)
                    else:
                        cleaned_items.append(item)
                redacted["items"] = cleaned_items
        return redacted


@dataclass
class McpCircuitBreaker:
    """Three-state circuit breaker that trips ONLY on transport/protocol/timeout/unhandled server failures."""

    failure_threshold: int = 3
    recovery_timeout_seconds: float = 30.0
    clock: Callable[[], float] = time.monotonic
    name: str = "mcp_default"
    _state: CircuitState = field(default="CLOSED", init=False)
    _failure_count: int = field(default=0, init=False)
    _opened_at: float | None = field(default=None, init=False)
    _half_open_in_flight: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self.failure_threshold = max(1, int(self.failure_threshold))
        self.recovery_timeout_seconds = max(0.01, float(self.recovery_timeout_seconds))
        from app.platform.runtime.runtime_probes import register_mcp_breaker

        register_mcp_breaker(f"{self.name}:{id(self) & 0xFFFF:04x}", self)

    @property
    def state(self) -> CircuitState:
        if self._state == "OPEN" and self._opened_at is not None:
            if (self.clock() - self._opened_at) >= self.recovery_timeout_seconds:
                self._state = "HALF_OPEN"
                self._half_open_in_flight = False
        return self._state

    @property
    def failure_count(self) -> int:
        return self._failure_count

    def allow_request(self) -> tuple[bool, float]:
        """Return `(allowed, retry_after_seconds)`."""
        cur = self.state
        if cur == "CLOSED":
            return True, 0.0
        if cur == "OPEN":
            elapsed = (self.clock() - self._opened_at) if self._opened_at is not None else 0.0
            return False, max(0.0, self.recovery_timeout_seconds - elapsed)
        if self._half_open_in_flight:
            return False, 0.5
        self._half_open_in_flight = True
        return True, 0.0

    def record_success(self) -> None:
        self._state = "CLOSED"
        self._failure_count = 0
        self._opened_at = None
        self._half_open_in_flight = False

    def record_business_error(self) -> None:
        """Business errors prove MCP transport is healthy; never increment failure count."""
        if self._state == "HALF_OPEN":
            self.record_success()
        else:
            self._half_open_in_flight = False

    def record_transport_failure(self) -> None:
        self._half_open_in_flight = False
        if self._state == "HALF_OPEN":
            self._state = "OPEN"
            self._opened_at = self.clock()
            self._failure_count = max(self._failure_count + 1, self.failure_threshold)
            return
        self._failure_count += 1
        if self._failure_count >= self.failure_threshold:
            self._state = "OPEN"
            self._opened_at = self.clock()

    def reset(self) -> None:
        self.record_success()

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "failure_count": self._failure_count,
            "failure_threshold": self.failure_threshold,
            "recovery_timeout_seconds": self.recovery_timeout_seconds,
        }


async def run_with_mcp_timeout(
    coro: Awaitable[Any],
    *,
    timeout_seconds: float,
) -> Any:
    """Execute an MCP operation bounded by `asyncio.timeout`."""
    async with asyncio.timeout(max(0.01, float(timeout_seconds))):
        return await coro


MCP_COACH_TOOL_NAME = "ask_coach"
MCP_READ_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "describe_capabilities",
        "get_settings",
        "query_resources",
        "get_resource",
        "search_knowledge",
        "load_skill",
        "render_visual",
        "ui_navigate",
        WEB_TOOL_NAME,
        *CODE_TOOL_ORDER,
        EXEC_TOOL_ORDER[0],
    }
)
MCP_PROPOSE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "propose_settings_patch",
        "propose_resource_change",
        "run_workflow",
        EXEC_TOOL_ORDER[1],
    }
)


def required_scope_for_tool(tool_name: str) -> str:
    """Return the H1 MCP scope required to expose or invoke `tool_name`."""
    if tool_name == MCP_COACH_TOOL_NAME:
        return MCP_SCOPE_COACH
    if tool_name in MCP_READ_TOOL_NAMES:
        return MCP_SCOPE_READ
    if tool_name in MCP_PROPOSE_TOOL_NAMES:
        return MCP_SCOPE_PROPOSE
    return MCP_SCOPE_PROPOSE


def effective_mcp_scopes(ctx: AgentToolContext | None) -> frozenset[str]:
    """Restrict every MCP grant, including existing tokens and PATs, to read-only; fail closed when ctx is None."""
    if ctx is None:
        return frozenset()
    if ctx.mcp_scopes is None:
        return frozenset({MCP_SCOPE_READ})
    return frozenset(ctx.mcp_scopes) & {MCP_SCOPE_READ}


def authorize_harness_mcp_call(
    ctx: AgentToolContext | None,
    tool_name: str,
    arguments: Mapping[str, Any] | None = None,
) -> dict[str, str] | None:
    """Validate workspace binding, cross-workspace isolation, and H1 MCP token scope."""
    if ctx is None or not _is_positive_int(getattr(ctx, "workspace_id", None)):
        return {
            "error_code": "INVALID_WORKSPACE",
            "message": "MCP caller missing valid positive workspace_id.",
        }
    args = dict(arguments or {})
    nested_params = args.get("params") if isinstance(args.get("params"), Mapping) else None
    for container in (args, nested_params):
        if container is not None and "workspace_id" in container:
            req_ws = container["workspace_id"]
            if not _is_positive_int(req_ws) or req_ws != ctx.workspace_id:
                return {
                    "error_code": "CROSS_WORKSPACE_DENIED",
                    "message": "Cross-workspace arguments are rejected on the MCP channel.",
                }
    req_scope = required_scope_for_tool(tool_name)
    if req_scope not in effective_mcp_scopes(ctx):
        return {
            "error_code": "MCP_SCOPE_DENIED",
            "message": f"MCP token missing required scope `{req_scope}` for tool `{tool_name}`.",
        }
    return None

