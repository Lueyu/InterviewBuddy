"""Unified HarnessRegistry, VisualRegistry, CodeSourceBridge registration, and lazy bootstrap."""
from __future__ import annotations

from collections.abc import Callable
import threading
from typing import Any

from pydantic import BaseModel

from app.ai.harness.contracts.specs import (
    CapabilityPlugin,
    CodeSourceBridge,
    VisualKindSpec,
)
from app.ai.harness.registry.resources import ResourceRegistry, validate_resource_kind
from app.ai.harness.registry.settings import SettingsRegistry, describe_type_schema, validate_setting_spec
from app.ai.harness.registry.skills import SkillIndexRegistry, parse_skill_markdown
from app.ai.harness.registry.workflows import WorkflowRegistry, validate_workflow_spec
from app.ai.packs.registry import PackRegistry

_CODE_BRIDGE_METHODS = ("list_tree", "read_skeletons", "read_slices", "search_text")


class VisualRegistry:
    """In-memory fail-closed registry for declarative visual block kinds & validators."""

    def __init__(self) -> None:
        self._items: dict[str, VisualKindSpec] = {}
        self._aliases: dict[str, str] = {}

    def validate_spec(self, spec: VisualKindSpec) -> None:
        if not isinstance(spec.kind, str) or not spec.kind.strip():
            raise ValueError("VisualKindSpec.kind must be a non-empty string")
        if not (isinstance(spec.args_model, type) and issubclass(spec.args_model, BaseModel)):
            raise ValueError(f"VisualKindSpec {spec.kind!r} args_model must be a Pydantic BaseModel subclass")
        if not callable(spec.validator):
            raise ValueError(f"VisualKindSpec {spec.kind!r} requires a callable validator")

    def register(self, spec: VisualKindSpec) -> None:
        self.validate_spec(spec)
        if spec.kind in self._items or spec.kind in self._aliases:
            raise ValueError(f"Duplicate visual kind: {spec.kind!r}")
        for alias in spec.aliases:
            if alias in self._items or alias in self._aliases:
                raise ValueError(f"Duplicate visual alias: {alias!r}")
        self._items[spec.kind] = spec
        for alias in spec.aliases:
            self._aliases[alias] = spec.kind

    def resolve(self, kind: str) -> VisualKindSpec | None:
        canonical = self._aliases.get(kind, kind)
        return self._items.get(canonical)

    def all(self) -> tuple[VisualKindSpec, ...]:
        return tuple(self._items.values())

    def clear(self) -> None:
        self._items.clear()
        self._aliases.clear()

    def describe(self, query: str | None = None) -> list[dict[str, Any]]:
        terms = (query or "").casefold().split()
        out: list[dict[str, Any]] = []
        for spec in self._items.values():
            index = " ".join((spec.kind, *spec.aliases, spec.description)).casefold()
            if not all(term in index for term in terms):
                continue
            out.append(
                {
                    "kind": spec.kind,
                    "description": spec.description,
                    "aliases": list(spec.aliases),
                    "args_schema": describe_type_schema(spec.args_model),
                }
            )
        return out


class HarnessRegistry:
    """Atomic, fail-closed central registry assembled from Tier-A CapabilityPlugins."""

    def __init__(self) -> None:
        self.settings = SettingsRegistry()
        self.resources = ResourceRegistry()
        self.workflows = WorkflowRegistry()
        self.skills = SkillIndexRegistry()
        self.visuals = VisualRegistry()
        self.packs = PackRegistry()
        self._plugins: dict[str, CapabilityPlugin] = {}
        self._code_bridge: CodeSourceBridge | None = None
        self._code_bridge_owner: str | None = None

    def has_plugin(self, plugin_id: str) -> bool:
        return plugin_id in self._plugins

    def list_plugins(self) -> tuple[CapabilityPlugin, ...]:
        return tuple(self._plugins.values())

    def register_visual(self, spec: VisualKindSpec) -> None:
        self.visuals.register(spec)

    def register_code_bridge(self, bridge: CodeSourceBridge, *, owner: str = "manual") -> None:
        for method in _CODE_BRIDGE_METHODS:
            if not callable(getattr(bridge, method, None)):
                raise ValueError(f"CodeSourceBridge from {owner!r} missing callable {method!r}")
        if self._code_bridge is not None:
            raise ValueError(f"CodeSourceBridge already registered by {self._code_bridge_owner!r}")
        self._code_bridge = bridge
        self._code_bridge_owner = owner

    def get_code_bridge(self) -> CodeSourceBridge | None:
        return self._code_bridge

    def _validate_plugin_atomic(self, plugin: CapabilityPlugin) -> list[Any]:
        if not isinstance(plugin.id, str) or not plugin.id.strip():
            raise ValueError("CapabilityPlugin.id must be a non-empty string")
        if plugin.id in self._plugins:
            raise ValueError(f"Duplicate plugin id: {plugin.id!r}")

        seen_settings = set(self.settings.paths())
        for spec in plugin.settings:
            validate_setting_spec(spec)
            if spec.path in seen_settings:
                raise ValueError(f"Duplicate setting path: {spec.path!r}")
            seen_settings.add(spec.path)

        seen_resources = set(self.resources.kinds())
        for res in plugin.resources:
            validate_resource_kind(res)
            if res.kind in seen_resources:
                raise ValueError(f"Duplicate resource kind: {res.kind!r}")
            seen_resources.add(res.kind)

        seen_workflows = set(self.workflows.names())
        for wf in plugin.workflows:
            validate_workflow_spec(wf)
            if wf.name in seen_workflows:
                raise ValueError(f"Duplicate workflow name: {wf.name!r}")
            seen_workflows.add(wf.name)

        skill_entries = []
        if plugin.skills_dir is not None:
            if not plugin.skills_dir.exists() or not plugin.skills_dir.is_dir():
                raise ValueError(f"Plugin {plugin.id!r} skills_dir does not exist: {plugin.skills_dir}")
            seen_skills = set(self.skills.names())
            for md_path in sorted(plugin.skills_dir.glob("*.md")):
                entry = parse_skill_markdown(md_path, plugin_id=plugin.id)
                if entry.name in seen_skills:
                    raise ValueError(f"Duplicate skill name: {entry.name!r}")
                seen_skills.add(entry.name)
                skill_entries.append(entry)

        seen_visuals = {v.kind for v in self.visuals.all()}
        for vis in plugin.visuals:
            self.visuals.validate_spec(vis)
            if vis.kind in seen_visuals or self.visuals.resolve(vis.kind) is not None:
                raise ValueError(f"Duplicate visual kind: {vis.kind!r}")
            seen_visuals.add(vis.kind)
            for alias in vis.aliases:
                if alias in seen_visuals or self.visuals.resolve(alias) is not None:
                    raise ValueError(f"Duplicate visual alias: {alias!r}")
                seen_visuals.add(alias)

        if plugin.code_bridge is not None:
            for method in _CODE_BRIDGE_METHODS:
                if not callable(getattr(plugin.code_bridge, method, None)):
                    raise ValueError(f"CodeSourceBridge in plugin {plugin.id!r} missing {method!r}")
            if self._code_bridge is not None:
                raise ValueError(f"CodeSourceBridge already registered by {self._code_bridge_owner!r}")

        return skill_entries

    def register_plugin(self, plugin: CapabilityPlugin) -> None:
        skill_entries = self._validate_plugin_atomic(plugin)
        for spec in plugin.settings:
            self.settings.register(spec)
        for res in plugin.resources:
            self.resources.register(res)
        for wf in plugin.workflows:
            self.workflows.register(wf)
        for entry in skill_entries:
            self.skills.register_entry(entry)
        for vis in plugin.visuals:
            self.visuals.register(vis)
        if plugin.code_bridge is not None:
            self.register_code_bridge(plugin.code_bridge, owner=plugin.id)
        self._plugins[plugin.id] = plugin

    def clear(self) -> None:
        self.settings.clear()
        self.resources.clear()
        self.workflows.clear()
        self.skills.clear()
        self.visuals.clear()
        self.packs.clear()
        self._plugins.clear()
        self._code_bridge = None
        self._code_bridge_owner = None

    def commit_from(self, staged: HarnessRegistry) -> None:
        """Atomically publish all sub-registries from a completely initialized staging registry."""
        self.settings = staged.settings
        self.resources = staged.resources
        self.workflows = staged.workflows
        self.skills = staged.skills
        self.visuals = staged.visuals
        self.packs = staged.packs
        self._plugins = dict(staged._plugins)
        self._code_bridge = staged._code_bridge
        self._code_bridge_owner = staged._code_bridge_owner

    def describe(self, scope: str = "all", query: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {"plugins": list(self._plugins.keys()), "has_code_bridge": self._code_bridge is not None}
        if scope in ("all", "settings"):
            out["settings"] = self.settings.describe(query)
        if scope in ("all", "resources"):
            out["resources"] = self.resources.describe(query)
        if scope in ("all", "workflows"):
            out["workflows"] = self.workflows.describe(query)
        if scope in ("all", "skills"):
            out["skills"] = self.skills.describe(query)
        if scope in ("all", "visuals"):
            out["visuals"] = self.visuals.describe(query)
        if scope in ("all", "packs"):
            out["packs"] = self.packs.describe(query)
        return out


_DEFAULT_HARNESS_REGISTRY = HarnessRegistry()
_PLUGINS_BOOTSTRAPPED = False
_BOOTSTRAPPING_PLUGINS = False
_PLUGIN_BOOTSTRAPPER: Callable[..., HarnessRegistry] | None = None
_BOOTSTRAP_LOCK = threading.RLock()


def get_harness_registry() -> HarnessRegistry:
    return _DEFAULT_HARNESS_REGISTRY


def register_plugin_bootstrapper(loader: Callable[..., HarnessRegistry]) -> None:
    """Register the entrypoint-owned Tier-A plugin assembly callback (DI boundary)."""
    global _PLUGIN_BOOTSTRAPPER
    if not callable(loader):
        raise ValueError("Plugin bootstrapper must be callable")
    _PLUGIN_BOOTSTRAPPER = loader


def has_plugin_bootstrapper() -> bool:
    return _PLUGIN_BOOTSTRAPPER is not None


def reset_plugin_bootstrap_state(*, clear_bootstrapper: bool = False) -> None:
    """Reset bootstrap flags and clear the default registry (used by isolated tests)."""
    global _PLUGINS_BOOTSTRAPPED, _BOOTSTRAPPING_PLUGINS, _PLUGIN_BOOTSTRAPPER
    with _BOOTSTRAP_LOCK:
        _DEFAULT_HARNESS_REGISTRY.clear()
        _PLUGINS_BOOTSTRAPPED = False
        _BOOTSTRAPPING_PLUGINS = False
        if clear_bootstrapper:
            _PLUGIN_BOOTSTRAPPER = None


def ensure_plugins_bootstrapped(reset: bool = False) -> HarnessRegistry:
    """Assemble into a staging registry and publish atomically only after complete initialization."""
    global _PLUGINS_BOOTSTRAPPED, _BOOTSTRAPPING_PLUGINS
    with _BOOTSTRAP_LOCK:
        if _BOOTSTRAPPING_PLUGINS and not reset:
            return _DEFAULT_HARNESS_REGISTRY
        if _PLUGINS_BOOTSTRAPPED and not reset and _DEFAULT_HARNESS_REGISTRY.list_plugins():
            return _DEFAULT_HARNESS_REGISTRY
        if not reset and _DEFAULT_HARNESS_REGISTRY.list_plugins():
            if not _DEFAULT_HARNESS_REGISTRY.packs.all():
                _DEFAULT_HARNESS_REGISTRY.packs.load_default_packs()
            _PLUGINS_BOOTSTRAPPED = True
            return _DEFAULT_HARNESS_REGISTRY
        if _PLUGIN_BOOTSTRAPPER is None:
            raise RuntimeError(
                "Harness plugin bootstrapper is not registered; "
                "assemble plugins from an entrypoint (main, worker, or mcp_stdio) first."
            )
        _BOOTSTRAPPING_PLUGINS = True
        try:
            staged = HarnessRegistry()
            built = _PLUGIN_BOOTSTRAPPER(reset=reset, registry=staged)
            target = built if isinstance(built, HarnessRegistry) else staged
            if reset or not target.packs.all():
                target.packs.load_default_packs()
            _DEFAULT_HARNESS_REGISTRY.commit_from(target)
            _PLUGINS_BOOTSTRAPPED = True
            return _DEFAULT_HARNESS_REGISTRY
        finally:
            _BOOTSTRAPPING_PLUGINS = False
