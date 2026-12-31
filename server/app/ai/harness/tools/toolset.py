"""Constant per-session OpenAI toolset composition and SHA-256 fingerprint pinning (W2-B / W3-D)."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, MutableMapping, Sequence
from typing import TYPE_CHECKING, Any

from app.ai.harness.context.side_question import SIDE_QUESTION_TOOL_ORDER, is_side_question_context
from app.ai.harness.contracts.specs import (
    CODE_TOOL_ORDER,
    CORE_TOOL_ORDER,
    EXEC_TOOL_ORDER,
    LOCAL_PLUGIN_TOOL_NAME,
    WEB_TOOL_NAME,
    PackContract,
    RuntimeCapabilities,
)
from app.platform.runtime.profile import get_profile_defaults

if TYPE_CHECKING:
    from app.ai.harness.registry import HarnessRegistry
    from app.ai.harness.tools.registry import AgentToolSpec

MAX_TOOLS_PER_SESSION = 19
FROZEN_TOOL_NAMES: frozenset[str] = frozenset({LOCAL_PLUGIN_TOOL_NAME})
FROZEN_DEVICE_CAPABILITIES: frozenset[str] = frozenset({"local_plugins"})


def _has_live_device(runtime: RuntimeCapabilities) -> bool:
    if not runtime.paired_devices:
        return False
    if runtime.online_devices is not None and len(runtime.online_devices) == 0:
        return False
    return True


def _pack_allows_code(pack: PackContract | None = None) -> bool:
    if pack is None:
        return True
    if "repo_scan" in pack.ui_capabilities:
        return bool(pack.ui_capabilities["repo_scan"])
    return pack.allows_capability("repo_scan")


def _allows_sandbox_run(runtime: RuntimeCapabilities, pack: PackContract | None = None) -> bool:
    if not _has_live_device(runtime) or "docker" not in runtime.device_capabilities:
        return False
    if pack is None:
        return True
    if "sandbox" in pack.ui_capabilities:
        return bool(pack.ui_capabilities["sandbox"])
    return pack.allows_capability("sandbox") or pack.allows_capability("repo_scan")


def _generic_specs_by_name() -> dict[str, AgentToolSpec]:
    from app.ai.harness.tools.generic import GENERIC_TOOL_SPECS

    return {spec.name: spec for spec in GENERIC_TOOL_SPECS}


def _register_deferred_exec_hitl() -> None:
    from app.ai.harness.tools.generic.exec_tools import ensure_sandbox_hitl_committer

    ensure_sandbox_hitl_committer()


_register_deferred_exec_hitl()


class ToolsetComposer:
    """Compose a constant, byte-deterministic OpenAI tool list pinned per session."""

    def compose_specs(
        self,
        runtime: RuntimeCapabilities,
        *,
        registry: HarnessRegistry | None = None,
        pack: PackContract | None = None,
    ) -> tuple[AgentToolSpec, ...]:
        del registry
        ordered_names: list[str] = list(CORE_TOOL_ORDER)
        if runtime.web_search_enabled:
            ordered_names.append(WEB_TOOL_NAME)
        profile_can_source = get_profile_defaults().can_transfer_source
        cloud_opt_in = bool(getattr(runtime, "cloud_source_transfer_enabled", False))
        if _pack_allows_code(pack) and (profile_can_source or cloud_opt_in):
            ordered_names.extend(CODE_TOOL_ORDER)
            if profile_can_source:
                ordered_names.append(EXEC_TOOL_ORDER[0])
        if _allows_sandbox_run(runtime, pack):
            ordered_names.append(EXEC_TOOL_ORDER[1])
        ordered_names = [name for name in ordered_names if name not in FROZEN_TOOL_NAMES]
        if pack is not None and pack.allowed_tools is not None:
            allowed = set(pack.allowed_tools)
            ordered_names = [name for name in ordered_names if name in allowed]
        if len(ordered_names) > MAX_TOOLS_PER_SESSION:
            raise ValueError(
                f"Composed toolset length {len(ordered_names)} exceeds MAX_TOOLS_PER_SESSION={MAX_TOOLS_PER_SESSION}"
            )
        by_name = _generic_specs_by_name()
        return tuple(by_name[name] for name in ordered_names)

    def compose(
        self,
        runtime: RuntimeCapabilities,
        *,
        registry: HarnessRegistry | None = None,
        pack: PackContract | None = None,
    ) -> list[dict[str, Any]]:
        specs = self.compose_specs(runtime, registry=registry, pack=pack)
        return [spec.to_openai_schema() for spec in specs]

    @staticmethod
    def toolset_fingerprint(tools: Sequence[Mapping[str, Any]]) -> str:
        canonical = json.dumps(list(tools), ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def pin_session_toolset(
        self,
        session_ctx: MutableMapping[str, Any],
        runtime: RuntimeCapabilities,
        *,
        registry: HarnessRegistry | None = None,
        pack: PackContract | None = None,
    ) -> tuple[list[dict[str, Any]], str]:
        """Pin tool flags + pack_id + SHA-256 fingerprint once per session so intra-session schemas never mutate."""
        if is_side_question_context(session_ctx):
            pinned_sq = session_ctx.get("toolset_pinned_flags")
            has_web = (
                bool(pinned_sq["web"])
                if isinstance(pinned_sq, Mapping) and "web" in pinned_sq
                else bool(runtime.web_search_enabled)
            )
            sq_flags: dict[str, Any] = {
                "web": has_web,
                "code": False,
                "paired": False,
                "docker": False,
                "side_question": True,
                "schema_v": 2,
            }
            if pack is not None:
                sq_flags["pack_id"] = pack.id
            session_ctx["toolset_pinned_flags"] = sq_flags
            ordered_sq = list(SIDE_QUESTION_TOOL_ORDER)
            if has_web:
                ordered_sq.append(WEB_TOOL_NAME)
            if pack is not None and pack.allowed_tools is not None:
                allowed_sq = set(pack.allowed_tools)
                ordered_sq = [name for name in ordered_sq if name in allowed_sq]
            by_name = _generic_specs_by_name()
            tools = [by_name[name].to_openai_schema() for name in ordered_sq if name in by_name]
            fp = self.toolset_fingerprint(tools)
            session_ctx["toolset_fingerprint"] = fp
            return tools, fp
        pinned = session_ctx.get("toolset_pinned_flags")
        effective_pack = pack
        if isinstance(pinned, Mapping) and "web" in pinned and "code" in pinned:
            has_web = bool(pinned["web"])
            has_code = bool(pinned["code"])
            has_paired = bool(pinned.get("paired", False))
            has_docker = bool(pinned.get("docker", False))
            if "local_plugins" in pinned:
                pinned = {k: v for k, v in dict(pinned).items() if k != "local_plugins"}
                session_ctx["toolset_pinned_flags"] = pinned
            pinned_pack_id = pinned.get("pack_id")
            if isinstance(pinned_pack_id, str) and pinned_pack_id:
                reg = registry
                if reg is None:
                    from app.ai.harness.registry import get_harness_registry

                    reg = get_harness_registry()
                packs_reg = getattr(reg, "packs", None)
                resolved_pack = packs_reg.get(pinned_pack_id) if packs_reg is not None else None
                pinned_allowed = (
                    pinned["allowed_tools"]
                    if "allowed_tools" in pinned
                    else session_ctx.get("_pinned_pack_allowed_tools")
                )
                if resolved_pack is not None:
                    if isinstance(pinned_allowed, list):
                        from dataclasses import replace as _dc_replace

                        effective_pack = _dc_replace(resolved_pack, allowed_tools=frozenset(str(x) for x in pinned_allowed))
                    else:
                        effective_pack = resolved_pack
                elif effective_pack is None or effective_pack.id != pinned_pack_id:
                    effective_pack = PackContract(
                        id=pinned_pack_id,
                        allowed_tools=(
                            frozenset(str(x) for x in pinned_allowed)
                            if isinstance(pinned_allowed, list)
                            else None
                        ),
                        ui_capabilities={"repo_scan": has_code, "sandbox": has_docker},
                    )
            has_cloud_src = bool(pinned.get("cloud_src", False))
            if bool(getattr(runtime, "cloud_source_transfer_enabled", False)) and not has_cloud_src:
                has_cloud_src = True
                pinned = {**dict(pinned), "cloud_src": True}
                session_ctx["toolset_pinned_flags"] = pinned
            if int(pinned.get("schema_v") or 1) < 2 and _pack_allows_code(effective_pack) and (
                not has_code or not has_paired
            ):
                has_code = True
                has_paired = True
                upgraded = {
                    **dict(pinned),
                    "code": True,
                    "paired": True,
                    "schema_v": 2,
                }
                if has_cloud_src:
                    upgraded["cloud_src"] = True
                session_ctx["toolset_pinned_flags"] = upgraded
        else:
            has_web = bool(runtime.web_search_enabled)
            has_code = _pack_allows_code(effective_pack)
            # The persisted v2 "paired" flag pins the read-only schema, not live device state.
            has_paired = has_code
            has_docker = _allows_sandbox_run(runtime, effective_pack)
            has_cloud_src = bool(getattr(runtime, "cloud_source_transfer_enabled", False))
            flags: dict[str, Any] = {
                "web": has_web,
                "code": has_code,
                "paired": has_paired,
                "docker": has_docker,
                "schema_v": 2,
            }
            if has_cloud_src:
                flags["cloud_src"] = True
            if effective_pack is not None:
                flags["pack_id"] = effective_pack.id
                if effective_pack.allowed_tools is not None:
                    allowed_sorted = sorted(effective_pack.allowed_tools)
                    flags["allowed_tools"] = allowed_sorted
                    session_ctx["_pinned_pack_allowed_tools"] = allowed_sorted
            session_ctx["toolset_pinned_flags"] = flags
        dev_caps: set[str] = set()
        if has_docker:
            dev_caps.add("docker")
        dev_caps -= set(FROZEN_DEVICE_CAPABILITIES)
        effective_runtime = RuntimeCapabilities(
            web_search_enabled=has_web,
            has_ephemeral_code_upload=has_code,
            bound_project_id=1 if has_code else None,
            paired_devices=("pinned",) if (has_paired or has_docker) else (),
            online_devices=("pinned",) if (has_paired or has_docker) else (),
            device_capabilities=frozenset(dev_caps),
            cloud_source_transfer_enabled=has_cloud_src,
        )
        tools = self.compose(effective_runtime, registry=registry, pack=effective_pack)
        fp = self.toolset_fingerprint(tools)
        session_ctx["toolset_fingerprint"] = fp
        return tools, fp


__all__ = [
    "CODE_TOOL_ORDER",
    "CORE_TOOL_ORDER",
    "EXEC_TOOL_ORDER",
    "FROZEN_DEVICE_CAPABILITIES",
    "FROZEN_TOOL_NAMES",
    "LOCAL_PLUGIN_TOOL_NAME",
    "MAX_TOOLS_PER_SESSION",
    "ToolsetComposer",
    "WEB_TOOL_NAME",
]
