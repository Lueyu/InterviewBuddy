"""Immutable Harness contract dataclasses & protocols (ai layer; zero domains/api/entrypoints imports)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

RiskTier = Literal["T0", "T1", "T2", "T3"]
VALID_RISK_TIERS: frozenset[str] = frozenset({"T0", "T1", "T2", "T3"})

Channel = Literal["web", "cli", "mcp", "device"]
VALID_CHANNELS: frozenset[str] = frozenset({"web", "cli", "mcp", "device"})

SettingScope = Literal["session", "workspace", "account", "global"]
VALID_SETTING_SCOPES: frozenset[str] = frozenset({"session", "workspace", "account", "global"})

RequiredRole = Literal["any", "owner"]
VALID_REQUIRED_ROLES: frozenset[str] = frozenset({"any", "owner"})

WriteMode = Literal["normal", "readonly"]

CORE_TOOL_ORDER: tuple[str, ...] = (
    "describe_capabilities",
    "get_settings",
    "propose_settings_patch",
    "query_resources",
    "get_resource",
    "propose_resource_change",
    "run_workflow",
    "load_skill",
    "render_visual",
    "ui_navigate",
    "search_knowledge",
    "update_plan",
)
WEB_TOOL_NAME = "web_search"
CODE_TOOL_ORDER: tuple[str, ...] = (
    "code_list_tree",
    "code_read_skeletons",
    "code_read_slices",
    "code_search_text",
)
EXEC_TOOL_ORDER: tuple[str, ...] = (
    "run_readonly_command",
    "sandbox_run",
)
LOCAL_PLUGIN_TOOL_NAME = "call_local_plugin"
VALID_TIER_A_TOOL_NAMES: frozenset[str] = frozenset(
    (*CORE_TOOL_ORDER, WEB_TOOL_NAME, *CODE_TOOL_ORDER, *EXEC_TOOL_ORDER, LOCAL_PLUGIN_TOOL_NAME)
)

LEGACY_SKILL_ALIAS_DEFAULTS: Mapping[str, Mapping[str, Any]] = {
    "mock": {"target": "grill", "fallback": "grill", "params": {"mode": "mock"}},
    "star": {"target": "review", "fallback": "review", "params": {"mode": "star"}},
    "feynman": {"target": "review", "fallback": "review", "params": {"mode": "feynman"}},
    "postmortem": {"target": "review", "fallback": "review", "params": {"mode": "postmortem"}},
    "drill": {"target": "review", "fallback": "review", "params": {"mode": "drill"}},
    "jd": {"target": "plan", "fallback": "plan", "params": {"mode": "jd"}},
    "profile": {"target": "repo", "fallback": "grill", "params": {}},
    "sysdesign": {"target": "sysdesign", "fallback": "review", "params": {}},
}


@dataclass(frozen=True)
class PolicyPrincipal:
    is_owner: bool = False
    is_demo: bool = False
    channel: Channel = "web"
    account_id: int | None = None
    workspace_id: int | None = None
    auth_method: str = "pat"
    account_tier: str = "standard"

    def __post_init__(self) -> None:
        if self.channel not in VALID_CHANNELS:
            raise ValueError(f"Invalid principal channel: {self.channel!r}")


@dataclass(frozen=True)
class RuntimeCapabilities:
    paired_devices: tuple[str, ...] = ()
    online_devices: tuple[str, ...] | None = None
    device_capabilities: frozenset[str] = frozenset()
    spend_fuse_tripped: bool = False
    session_write_mode: WriteMode = "normal"
    web_search_enabled: bool = False
    has_ephemeral_code_upload: bool = False
    bound_project_id: int | None = None
    settings_values: Mapping[str, Any] = field(default_factory=dict)
    cloud_source_transfer_enabled: bool = False


@dataclass(frozen=True)
class PackContract:
    id: str
    name: str = ""
    name_zh: str = ""
    name_en: str = ""
    industry_key: str = "tech_ai"
    default_practical_format: str = "code"
    allowed_tools: frozenset[str] | None = None
    allowed_workflows: frozenset[str] | None = None
    allowed_settings: frozenset[str] | None = None
    allowed_resources: frozenset[str] | None = None
    capabilities: frozenset[str] = frozenset()
    ui_capabilities: Mapping[str, Any] = field(default_factory=dict)
    settings_defaults: Mapping[str, Any] = field(default_factory=dict)
    tracks: tuple[Mapping[str, Any], ...] = ()
    project_dimensions: tuple[str, ...] = ()
    pack_skills: tuple[str, ...] = ()
    system_prompt_zh: str = ""
    system_prompt_en: str = ""

    def allows_capability(self, capability: str) -> bool:
        if capability in self.ui_capabilities:
            return bool(self.ui_capabilities[capability])
        return capability in self.capabilities


@dataclass(frozen=True)
class SettingSpec:
    path: str
    scope: SettingScope
    value_model: Any
    description: str
    risk: RiskTier | Callable[..., RiskTier]
    getter: Callable[[AsyncSession, Any], Awaitable[Any]]
    setter: Callable[[AsyncSession, Any, Any], Awaitable[Any]] | None = None
    readonly: bool = False
    secret: bool = False
    required_role: RequiredRole = "any"
    client_effect: str | None = None
    required_pack_capability: str | None = None
    required_device_capability: str | None = None
    quota_gated: bool = False
    ui_navigate: str | None = None
    secret_field: str | None = None
    confirm_phrase: Callable[[Mapping[str, Any]], str] | None = None
    synonyms: tuple[str, ...] = ()
    options_provider: Callable[[AsyncSession, Any], Awaitable[Sequence[str]]] | None = None


@dataclass(frozen=True)
class OpSpec:
    name: str
    args_model: type[BaseModel]
    risk: RiskTier | Callable[..., RiskTier]
    handler: Callable[..., Awaitable[dict[str, Any]]]
    undo: Callable[..., Awaitable[Any]] | None = None
    confirm_phrase: Callable[[Mapping[str, Any]], str] | None = None
    required_role: RequiredRole = "any"
    required_pack_capability: str | Callable[[Mapping[str, Any]], str | None] | None = None
    required_device_capability: str | None = None
    quota_gated: bool = False
    ui_navigate: str | None = None
    secret: bool = False
    secret_field: str | None = None
    readonly: bool = False
    idempotent: bool = False
    description: str = ""
    prepare_proposal: Callable[[AsyncSession, Any, Any], Awaitable[dict[str, Any]]] | None = None


@dataclass(frozen=True)
class ResourceKind:
    kind: str
    description: str
    item_model: type[BaseModel]
    list_handler: Callable[..., Awaitable[list[dict[str, Any]] | dict[str, Any]]]
    get_handler: Callable[..., Awaitable[dict[str, Any] | None]]
    ops: Mapping[str, OpSpec] = field(default_factory=dict)
    required_pack_capability: str | None = None
    required_device_capability: str | None = None
    readonly: bool = False
    query_scope: str | None = None


@dataclass(frozen=True)
class WorkflowSpec:
    name: str
    description: str
    actions: Mapping[str, OpSpec] = field(default_factory=dict)
    required_pack_capability: str | None = None
    required_device_capability: str | None = None


@dataclass(frozen=True)
class SkillIndexEntry:
    name: str
    title: str
    description: str
    plugin_id: str
    path: Path
    command: str | None = None
    tags: tuple[str, ...] = ()
    pack_id: str | None = None
    description_en: str = ""


@dataclass(frozen=True)
class VisualKindSpec:
    kind: str
    description: str
    args_model: type[BaseModel]
    validator: Callable[..., tuple[dict[str, Any] | None, str | None]]
    aliases: tuple[str, ...] = ()


@runtime_checkable
class CodeSourceBridge(Protocol):
    async def list_tree(
        self,
        session: AsyncSession,
        ctx: Any,
        *,
        repo: str | None = None,
        path: str = "",
        max_depth: int = 3,
        limit: int = 200,
    ) -> dict[str, Any]: ...

    async def read_skeletons(
        self,
        session: AsyncSession,
        ctx: Any,
        *,
        repo: str | None = None,
        paths: Sequence[str] = (),
    ) -> dict[str, Any]: ...

    async def read_slices(
        self,
        session: AsyncSession,
        ctx: Any,
        *,
        repo: str | None = None,
        slices: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]: ...

    async def search_text(
        self,
        session: AsyncSession,
        ctx: Any,
        *,
        repo: str | None = None,
        query: str = "",
        path_prefix: str = "",
        limit: int = 30,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class CapabilityPlugin:
    id: str
    description: str = ""
    settings: tuple[SettingSpec, ...] = ()
    resources: tuple[ResourceKind, ...] = ()
    workflows: tuple[WorkflowSpec, ...] = ()
    skills_dir: Path | None = None
    visuals: tuple[VisualKindSpec, ...] = ()
    code_bridge: CodeSourceBridge | None = None
