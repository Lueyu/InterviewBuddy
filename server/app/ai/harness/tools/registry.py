"""Agent 工具契约、严格参数校验与可插拔注册表底座（B1，零业务域耦合）。"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import importlib
import json
import sys
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import Channel, PackContract, WriteMode
from app.ai.harness.tools.prompts import (  # noqa: F401
    _AGENT_REACT_GUIDANCE_EN,
    _AGENT_REACT_GUIDANCE_NO_PROJECT_EN,
    _AGENT_REACT_GUIDANCE_NO_PROJECT_ZH,
    _AGENT_REACT_GUIDANCE_ZH,
    agent_tools_prompt,
)

SideEffectLevel = Literal["READ_ONLY", "PROPOSAL_WRITE", "AUTONOMOUS_MEMORY_WRITE"]
VALID_SIDE_EFFECT_LEVELS = frozenset({"READ_ONLY", "PROPOSAL_WRITE", "AUTONOMOUS_MEMORY_WRITE"})
AGENT_TOOLS_VERSION = "k4-v2"
PROJECT_BOUND_TOOL_NAMES = frozenset({"search_code", "read_file_lines"})
PROJECT_DISCOVERY_TOOL_NAMES = frozenset({"get_project_dossier"})
EXAM_READ_TOOL_NAMES = frozenset({"list_recent_exams", "get_exam_detail"})
PLAN_GAP_READ_TOOL_NAMES = frozenset({"get_study_plan_status", "get_competency_gaps"})
NICHE_VISUAL_TOOL_NAMES = frozenset(
    {"render_interactive_lab", "render_metric_chart", "render_formula_breakdown", "render_mindmap"}
)
AUTONOMOUS_MEMORY_TOOL_NAMES = frozenset({"memory_save", "memory_update", "memory_forget"})
IMPORT_STAGING_TOOL_NAMES = frozenset({"get_session_import_checklist", "advance_import_question"})
FOLDER_READ_TOOL_NAMES = frozenset(
    {"list_authorized_folder", "search_authorized_folder", "read_authorized_folder_file"}
)
V5_ACTION_TOOL_NAMES = frozenset(
    {"adjust_interviewer_pressure", "upsert_study_plan", "manage_target_jd", "import_interview_notes"}
)
PROJECT_IMPORT_TOOL_NAMES = frozenset({"import_project", "inspect_remote_repo"})
WEB_SEARCH_TOOL_NAMES = frozenset({"web_search"})
CONFIG_CONTROL_TOOL_NAMES = frozenset(
    {
        "inspect_workspace_config",
        "manage_learning_goals",
    }
)
HITL_PROPOSAL_TOOL_NAMES = frozenset(
    {"propose_study_note", "propose_memory_candidate", "propose_practice_question"}
)


@dataclass(frozen=True)
class AgentToolContext:
    workspace_id: int
    session_id: int | None = None
    message_id: int | None = None
    project_id: int | None = None
    skill_ids: tuple[int, ...] = ()
    tool_call_id: str = ""
    is_owner: bool = False
    account_id: int | None = None
    account_tier: str = "standard"
    auth_method: str = "pat"
    channel: Channel = "web"
    client_name: str | None = None
    is_demo: bool = False
    session_write_mode: WriteMode = "normal"
    spend_fuse_tripped: bool = False
    paired_devices: tuple[str, ...] = ()
    online_devices: tuple[str, ...] | None = None
    device_capabilities: frozenset[str] = frozenset()
    pack_id: str | None = None
    pack_contract: PackContract | None = None
    settings_values: Mapping[str, Any] = field(default_factory=dict)
    has_ephemeral_code_upload: bool = False
    web_search_enabled: bool = False
    mcp_scopes: frozenset[str] | None = None


class StrictToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


ToolHandler = Callable[[AsyncSession, AgentToolContext, Any], Awaitable[dict[str, Any]]]


@dataclass(frozen=True)
class AgentToolSpec:
    name: str
    description: str
    args_model: type[StrictToolArgs]
    side_effect_level: SideEffectLevel
    handler: ToolHandler
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.side_effect_level not in VALID_SIDE_EFFECT_LEVELS:
            raise ValueError(f"Invalid side_effect_level {self.side_effect_level!r} for tool {self.name!r}")

    def to_openai_schema(self) -> dict[str, Any]:
        raw_schema = self.args_model.model_json_schema()
        raw_schema.pop("title", None)
        for prop in (raw_schema.get("properties") or {}).values():
            if isinstance(prop, dict):
                prop.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": raw_schema,
            },
        }

    def compute_idempotency_key(self, ctx: AgentToolContext, parsed_args: BaseModel) -> str:
        canonical = json.dumps(
            {
                "ws": ctx.workspace_id,
                "session": ctx.session_id,
                "message": ctx.message_id,
                "tool": self.name,
                "args": parsed_args.model_dump(mode="json"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


_EXTRA_TOOL_SPECS: dict[str, AgentToolSpec] = {}
_VISUAL_TOOLS_SCHEMAS: list[dict[str, Any]] = []
_VISUAL_VALIDATOR: Callable[..., tuple[dict[str, Any] | None, str | None]] | None = None
_MAX_VISUAL_BLOCKS: int = 2
_DEFAULT_CATALOG_BOOTSTRAPPED = False
_BOOTSTRAPPING_TOOLS = False
_TOOLS_BOOTSTRAPPER: Callable[[], None] | None = None


def _pkg():
    return sys.modules[__package__]


def register_tools_bootstrapper(loader: Callable[[], None]) -> None:
    """Register the entrypoint-owned default tools catalog bootstrapper (DI boundary)."""
    global _TOOLS_BOOTSTRAPPER
    if not callable(loader):
        raise ValueError("Tools bootstrapper must be callable")
    _TOOLS_BOOTSTRAPPER = loader


def has_tools_bootstrapper() -> bool:
    return _TOOLS_BOOTSTRAPPER is not None


def reset_tools_bootstrap_state(*, clear_bootstrapper: bool = False) -> None:
    """Reset tool bootstrap flags (used by isolated cold-start tests)."""
    global _DEFAULT_CATALOG_BOOTSTRAPPED, _BOOTSTRAPPING_TOOLS, _TOOLS_BOOTSTRAPPER
    _DEFAULT_CATALOG_BOOTSTRAPPED = False
    _BOOTSTRAPPING_TOOLS = False
    if clear_bootstrapper:
        _TOOLS_BOOTSTRAPPER = None


def ensure_default_tools_bootstrapped(*, strict: bool = False) -> bool:
    """Run entrypoint-registered tool catalog assembly once after package initialization completes."""
    global _DEFAULT_CATALOG_BOOTSTRAPPED, _BOOTSTRAPPING_TOOLS
    if _DEFAULT_CATALOG_BOOTSTRAPPED or _BOOTSTRAPPING_TOOLS:
        return _DEFAULT_CATALOG_BOOTSTRAPPED
    pkg = sys.modules.get(__package__)
    if pkg is None or not hasattr(pkg, "__all__"):
        return False
    if _TOOLS_BOOTSTRAPPER is None:
        if strict:
            raise RuntimeError(
                "Default agent tools bootstrapper is not registered; "
                "assemble tools from an entrypoint (main, worker, or mcp_stdio) first."
            )
        return False
    _BOOTSTRAPPING_TOOLS = True
    try:
        _TOOLS_BOOTSTRAPPER()
        _DEFAULT_CATALOG_BOOTSTRAPPED = True
        return True
    finally:
        _BOOTSTRAPPING_TOOLS = False


def register_read_only_tools(specs: Sequence[AgentToolSpec]) -> None:
    pkg = _pkg()
    existing = {s.name: s for s in pkg.READ_ONLY_TOOL_SPECS}
    for s in specs:
        existing[s.name] = s
    pkg.READ_ONLY_TOOL_SPECS = tuple(existing.values())


def register_agent_tool(spec: AgentToolSpec) -> None:
    """Register additional domain tools (e.g. K2 Tier-1 PROPOSAL_WRITE HITL tools)."""
    _EXTRA_TOOL_SPECS[spec.name] = spec


def register_visual_tools_provider(
    schemas: Sequence[Mapping[str, Any]],
    validator: Callable[..., tuple[dict[str, Any] | None, str | None]],
    *,
    max_blocks: int = 2,
) -> None:
    global _VISUAL_VALIDATOR, _MAX_VISUAL_BLOCKS
    _VISUAL_TOOLS_SCHEMAS[:] = [dict(s) for s in schemas]
    _VISUAL_VALIDATOR = validator
    _MAX_VISUAL_BLOCKS = max_blocks


def get_visual_tools_runtime() -> tuple[int, Callable[..., tuple[dict[str, Any] | None, str | None]] | None]:
    ensure_default_tools_bootstrapped()
    return _MAX_VISUAL_BLOCKS, _VISUAL_VALIDATOR


def get_agent_tool_registry(
    *,
    include_proposal_tools: bool = True,
    include_project_tools: bool = True,
    include_import_tools: bool = True,
    include_folder_tools: bool = True,
    include_project_discovery: bool = True,
    include_exam_tools: bool = True,
    include_v5_action_tools: bool = True,
    include_memory_tools: bool = True,
    include_plan_gap_tools: bool = True,
    include_deep_dive_subagent: bool = False,
    include_project_import_tools: bool = True,
    include_web_search_tools: bool = True,
    include_config_tools: bool = True,
) -> dict[str, AgentToolSpec]:
    ensure_default_tools_bootstrapped()
    from app.ai.harness.tools.generic import CODE_GENERIC_TOOL_SPECS, GENERIC_TOOL_SPECS

    code_names = {s.name for s in CODE_GENERIC_TOOL_SPECS}
    reg: dict[str, AgentToolSpec] = {}
    for spec in GENERIC_TOOL_SPECS:
        if spec.name == "web_search" and not include_web_search_tools:
            continue
        if spec.name in code_names and not include_project_tools:
            continue
        reg[spec.name] = spec

    for spec in _pkg().READ_ONLY_TOOL_SPECS:
        if (include_project_tools or spec.name not in PROJECT_BOUND_TOOL_NAMES) and (
            include_project_discovery or spec.name not in PROJECT_DISCOVERY_TOOL_NAMES
        ) and (include_exam_tools or spec.name not in EXAM_READ_TOOL_NAMES) and (
            include_plan_gap_tools or spec.name not in PLAN_GAP_READ_TOOL_NAMES
        ) and (include_import_tools or spec.name not in IMPORT_STAGING_TOOL_NAMES) and (
            include_folder_tools or spec.name not in FOLDER_READ_TOOL_NAMES
        ) and (include_config_tools or spec.name not in CONFIG_CONTROL_TOOL_NAMES):
            reg.setdefault(spec.name, spec)

    for name, spec in _EXTRA_TOOL_SPECS.items():
        if name in HITL_PROPOSAL_TOOL_NAMES and not include_proposal_tools:
            continue
        if name in AUTONOMOUS_MEMORY_TOOL_NAMES and not include_memory_tools:
            continue
        if name in IMPORT_STAGING_TOOL_NAMES and not include_import_tools:
            continue
        if name in FOLDER_READ_TOOL_NAMES and not include_folder_tools:
            continue
        if name in V5_ACTION_TOOL_NAMES and not include_v5_action_tools:
            continue
        if name in PROJECT_IMPORT_TOOL_NAMES and not include_project_import_tools:
            continue
        if name in WEB_SEARCH_TOOL_NAMES and not include_web_search_tools:
            continue
        if name in CONFIG_CONTROL_TOOL_NAMES and not include_config_tools:
            continue
        if name in PROJECT_BOUND_TOOL_NAMES and not include_project_tools:
            continue
        if name in PROJECT_DISCOVERY_TOOL_NAMES and not include_project_discovery:
            continue
        if name in EXAM_READ_TOOL_NAMES and not include_exam_tools:
            continue
        if name in PLAN_GAP_READ_TOOL_NAMES and not include_plan_gap_tools:
            continue
        reg.setdefault(name, spec)

    if include_deep_dive_subagent and include_project_tools:
        sub_mod = importlib.import_module("app.ai.harness.subagents.project_deep_dive")
        deep_dive_spec = sub_mod.PROJECT_DEEP_DIVE_TOOL_SPEC
        reg[deep_dive_spec.name] = deep_dive_spec
    return reg


def get_agent_openai_tools(
    *,
    include_proposal_tools: bool = True,
    include_project_tools: bool = True,
    include_import_tools: bool = True,
    include_folder_tools: bool = False,
    include_project_discovery: bool = True,
    include_exam_tools: bool = True,
    include_v5_action_tools: bool = True,
    include_memory_tools: bool = True,
    include_plan_gap_tools: bool = True,
    include_deep_dive_subagent: bool = False,
    include_project_import_tools: bool = False,
    include_web_search_tools: bool = False,
    include_config_tools: bool = True,
    pack: PackContract | None = None,
) -> list[dict[str, Any]]:
    del (
        include_proposal_tools,
        include_import_tools,
        include_folder_tools,
        include_project_discovery,
        include_exam_tools,
        include_v5_action_tools,
        include_memory_tools,
        include_plan_gap_tools,
        include_project_import_tools,
        include_config_tools,
    )
    from app.ai.harness.contracts.specs import RuntimeCapabilities
    from app.ai.harness.tools.toolset import ToolsetComposer

    runtime = RuntimeCapabilities(
        web_search_enabled=bool(include_web_search_tools),
        bound_project_id=1 if include_project_tools else None,
    )
    tools = ToolsetComposer().compose(runtime, pack=pack)
    if include_deep_dive_subagent and include_project_tools:
        sub_mod = importlib.import_module("app.ai.harness.subagents.project_deep_dive")
        tools.append(sub_mod.PROJECT_DEEP_DIVE_TOOL_SPEC.to_openai_schema())
    return tools


def get_study_chat_native_tools(
    *,
    include_proposal_tools: bool = True,
    include_project_tools: bool = True,
    include_visual_tools: bool = True,
    include_import_tools: bool = True,
    include_folder_tools: bool = False,
    include_project_discovery: bool = True,
    include_exam_tools: bool = True,
    include_v5_action_tools: bool = True,
    include_memory_tools: bool = True,
    include_plan_gap_tools: bool = True,
    include_niche_visual_tools: bool = True,
    include_deep_dive_subagent: bool = False,
    include_project_import_tools: bool = False,
    include_web_search_tools: bool = False,
    include_config_tools: bool = True,
    pack: PackContract | None = None,
) -> list[dict[str, Any]]:
    """Return constant ordered OpenAI tool list composed by `ToolsetComposer`."""
    del include_visual_tools, include_niche_visual_tools
    ensure_default_tools_bootstrapped()
    return get_agent_openai_tools(
        include_proposal_tools=include_proposal_tools,
        include_project_tools=include_project_tools,
        include_import_tools=include_import_tools,
        include_folder_tools=include_folder_tools,
        include_project_discovery=include_project_discovery,
        include_exam_tools=include_exam_tools,
        include_v5_action_tools=include_v5_action_tools,
        include_memory_tools=include_memory_tools,
        include_plan_gap_tools=include_plan_gap_tools,
        include_deep_dive_subagent=include_deep_dive_subagent,
        include_project_import_tools=include_project_import_tools,
        include_web_search_tools=include_web_search_tools,
        include_config_tools=include_config_tools,
        pack=pack,
    )


from app.ai.harness.tools.validation import (  # noqa: E402,F401
    _reject_nonfinite_json_constant,
    validate_tool_arguments,
)
