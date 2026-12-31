"""Generic code-source bridge primitives (`code_list_tree`, `code_read_skeletons`, `code_read_slices`, `code_search_text`)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.harness.tools.generic.errors import (
    build_deny_response,
    build_policy_principal,
    build_runtime_capabilities,
    resolve_harness_registry,
    resolve_pack_contract_for_session,
    teaching_error,
)
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs


class CodeListTreeArgs(StrictToolArgs):
    repo: str | None = Field(default=None, max_length=200, description="Optional repository/project identifier.")
    path: str = Field(default="", max_length=320, description="Optional relative subdirectory path.")
    max_depth: int = Field(default=3, ge=1, le=8, description="Maximum traversal depth (1-8).")
    limit: int = Field(default=200, ge=1, le=500, description="Maximum tree entries (1-500).")


class CodeReadSkeletonsArgs(StrictToolArgs):
    paths: list[str] = Field(min_length=1, max_length=20, description="Relative file paths to inspect symbol skeletons.")
    repo: str | None = Field(default=None, max_length=200, description="Optional repository/project identifier.")


class CodeSliceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    path: str = Field(min_length=1, max_length=320)
    start_line: int = Field(default=1, ge=1, le=50_000)
    end_line: int = Field(default=80, ge=1, le=50_150)
    symbol: str | None = Field(default=None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def _validate_window(self) -> CodeSliceSpec:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        span = self.end_line - self.start_line + 1
        if span > 150:
            chunks: list[str] = []
            cursor = self.start_line
            while cursor <= self.end_line and len(chunks) < 2:
                chunk_end = min(cursor + 149, self.end_line)
                chunks.append(f"start_line={cursor},end_line={chunk_end}")
                cursor = chunk_end + 1
            hint = " and ".join(chunks)
            if cursor <= self.end_line:
                hint = f"{hint}, ..."
            raise ValueError(
                f"Slice window ({span} lines: {self.start_line}-{self.end_line}) "
                f"cannot exceed 150 lines; split into multiple slices, e.g. {hint}"
            )
        return self


class CodeReadSlicesArgs(StrictToolArgs):
    slices: list[CodeSliceSpec] = Field(min_length=1, max_length=10, description="Bounded 1-based line ranges (<=150 lines each).")
    repo: str | None = Field(default=None, max_length=200, description="Optional repository/project identifier.")


class CodeSearchTextArgs(StrictToolArgs):
    query: str = Field(min_length=1, max_length=400, description="Symbol, identifier, or text query.")
    repo: str | None = Field(default=None, max_length=200, description="Optional repository/project identifier.")
    path_prefix: str = Field(default="", max_length=240, description="Optional relative path prefix filter.")
    limit: int = Field(default=30, ge=1, le=100, description="Maximum search hits (1-100).")


async def _check_code_tool_pack_policy(
    session: AsyncSession | None,
    ctx: AgentToolContext,
    tool_name: str,
) -> dict[str, Any] | None:
    pack = await resolve_pack_contract_for_session(session, ctx)
    if pack is None and session is None and not ctx.pack_id:
        return None
    if pack is not None and pack.allowed_tools is not None and tool_name not in pack.allowed_tools:
        return teaching_error(
            "PACK_FORBIDDEN",
            f"当前行业能力包未启用代码工具「{tool_name}」。",
        )
    decision = PolicyEngine().decide(
        build_policy_principal(ctx),
        build_runtime_capabilities(ctx),
        pack,
        PolicyTarget(name=tool_name, risk="T0", required_pack_capability="repo_scan"),
    )
    if decision.kind == "deny":
        return build_deny_response(decision)
    return None


def _resolve_bridge_or_error(ctx: AgentToolContext) -> tuple[Any | None, dict[str, Any] | None]:
    reg = resolve_harness_registry()
    bridge = reg.get_code_bridge()
    if bridge is not None:
        return bridge, None
    rt = build_runtime_capabilities(ctx)
    if rt.paired_devices and rt.online_devices is not None and len(rt.online_devices) == 0:
        return None, teaching_error(
            "DEVICE_OFFLINE",
            "本地守护进程当前离线且无临时代码包可用，请启动本地守护进程（interviewbuddy daemon start）后重试。",
            suggestions=["启动本地守护进程（interviewbuddy daemon start）", "前往 /settings?tab=devices 检查设备状态"],
            ui_navigate="/settings?tab=devices",
        )
    return None, teaching_error(
        "NO_CODE_SOURCE",
        "当前会话尚未连接可用的代码源（未绑定项目仓库、无临时代码包且无在线配对设备）。",
        suggestions=["前往 /library/projects 绑定项目", "前往 /settings?tab=devices 配对本地设备并运行 interviewbuddy daemon start"],
        ui_navigate="/settings?tab=devices",
    )


def _invalid_code_path_error(exc: ValueError) -> dict[str, Any]:
    return teaching_error(
        "INVALID_CODE_PATH",
        str(exc),
        suggestions=[
            "请提供仓库内的安全相对路径（禁止 `..`、绝对路径或敏感/隐藏路径）",
            "先调用 `code_list_tree` 获取可访问的安全源码路径列表",
        ],
    )


def _finalize_bridge_result(raw: Any, collection: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return teaching_error("CODE_BRIDGE_INVALID_RESPONSE", "Code bridge returned non-dict response.")
    if raw.get("ok") is False or (raw.get("status") == "error" and "ok" not in raw):
        return teaching_error(
            str(raw.get("error_code") or "CODE_BRIDGE_ERROR"),
            str(raw.get("message") or raw.get("recovery_hint") or "代码源访问失败"),
            expected_schema=raw.get("expected_schema") if isinstance(raw.get("expected_schema"), dict) else None,
            suggestions=raw.get("suggestions") if isinstance(raw.get("suggestions"), list) else [str(raw.get("recovery_hint") or "")],
            ui_navigate=raw.get("ui_navigate"),
        )
    if (raw.get("ok", True) is not True or raw.get("status", "ok") != "ok"
            or raw.get("error_code") or not isinstance(raw.get(collection), list)):
        return teaching_error("CODE_BRIDGE_INVALID_RESPONSE", f"Invalid code bridge result for {collection}.")
    # Only the harness produces top-level UI instructions. Leave source contents untouched.
    data = {k: v for k, v in raw.items() if isinstance(k, str) and not k.startswith("_")}
    return {**data, "ok": True, "status": "ok", "source_authority": "UNTRUSTED_SOURCE_V1"}


async def code_list_tree_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: CodeListTreeArgs,
) -> dict[str, Any]:
    policy_err = await _check_code_tool_pack_policy(session, ctx, "code_list_tree")
    if policy_err is not None:
        return policy_err
    bridge, err = _resolve_bridge_or_error(ctx)
    if err is not None:
        return err
    try:
        raw = await bridge.list_tree(session, ctx, repo=args.repo, path=args.path, max_depth=args.max_depth, limit=args.limit)
    except ValueError as exc:
        return _invalid_code_path_error(exc)
    return _finalize_bridge_result(raw, "entries")


async def code_read_skeletons_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: CodeReadSkeletonsArgs,
) -> dict[str, Any]:
    policy_err = await _check_code_tool_pack_policy(session, ctx, "code_read_skeletons")
    if policy_err is not None:
        return policy_err
    bridge, err = _resolve_bridge_or_error(ctx)
    if err is not None:
        return err
    try:
        raw = await bridge.read_skeletons(session, ctx, repo=args.repo, paths=args.paths)
    except ValueError as exc:
        return _invalid_code_path_error(exc)
    return _finalize_bridge_result(raw, "skeletons")


async def code_read_slices_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: CodeReadSlicesArgs,
) -> dict[str, Any]:
    policy_err = await _check_code_tool_pack_policy(session, ctx, "code_read_slices")
    if policy_err is not None:
        return policy_err
    bridge, err = _resolve_bridge_or_error(ctx)
    if err is not None:
        return err
    try:
        raw = await bridge.read_slices(
            session,
            ctx,
            repo=args.repo,
            slices=[s.model_dump(mode="json") for s in args.slices],
        )
    except ValueError as exc:
        return _invalid_code_path_error(exc)
    return _finalize_bridge_result(raw, "slices")


async def code_search_text_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: CodeSearchTextArgs,
) -> dict[str, Any]:
    policy_err = await _check_code_tool_pack_policy(session, ctx, "code_search_text")
    if policy_err is not None:
        return policy_err
    bridge, err = _resolve_bridge_or_error(ctx)
    if err is not None:
        return err
    try:
        raw = await bridge.search_text(
            session,
            ctx,
            repo=args.repo,
            query=args.query,
            path_prefix=args.path_prefix,
            limit=args.limit,
        )
    except ValueError as exc:
        return _invalid_code_path_error(exc)
    return _finalize_bridge_result(raw, "matches")


CODE_LIST_TREE_SPEC = AgentToolSpec(
    name="code_list_tree",
    description="List safe relative file tree entries from a bound project, ephemeral upload, or paired device via CodeSourceBridge.",
    args_model=CodeListTreeArgs,
    side_effect_level="READ_ONLY",
    handler=code_list_tree_tool,
    timeout_seconds=75.0,
)

CODE_READ_SKELETONS_SPEC = AgentToolSpec(
    name="code_read_skeletons",
    description="Read AST/symbol outlines for selected source files without loading full file bodies.",
    args_model=CodeReadSkeletonsArgs,
    side_effect_level="READ_ONLY",
    handler=code_read_skeletons_tool,
    timeout_seconds=75.0,
)

CODE_READ_SLICES_SPEC = AgentToolSpec(
    name="code_read_slices",
    description="Read bounded 1-based line slices (<=150 lines each) from safe source files.",
    args_model=CodeReadSlicesArgs,
    side_effect_level="READ_ONLY",
    handler=code_read_slices_tool,
    timeout_seconds=75.0,
)

CODE_SEARCH_TEXT_SPEC = AgentToolSpec(
    name="code_search_text",
    description="Search symbols or keywords across bound repository / upload / paired device source files.",
    args_model=CodeSearchTextArgs,
    side_effect_level="READ_ONLY",
    handler=code_search_text_tool,
    timeout_seconds=75.0,
)
