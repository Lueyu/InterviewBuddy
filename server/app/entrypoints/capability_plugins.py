"""Explicit Tier-A CapabilityPlugin assembly entrypoint (9 first-party domain plugins)."""
from __future__ import annotations

from app.ai.harness.contracts import CapabilityPlugin
from app.ai.harness.registry import HarnessRegistry, get_harness_registry

TIER_A_PLUGIN_IDS: tuple[str, ...] = (
    "study",
    "learning",
    "bank",
    "assessment",
    "project",
    "config_control",
    "devices",
    "ingest",
    "authoring",
    "podcast",
)


def get_tier_a_plugins() -> tuple[CapabilityPlugin, ...]:
    """Lazily import all 9 ordered Tier-A plugins to avoid import-order circularities."""
    from app.domains.assessment.plugin import ASSESSMENT_PLUGIN
    from app.domains.authoring.plugin import AUTHORING_PLUGIN, register_authoring_runtime_hooks
    from app.domains.bank.plugin import BANK_PLUGIN
    from app.domains.config_control.plugin import CONFIG_CONTROL_PLUGIN
    from app.domains.devices.plugin import DEVICES_PLUGIN
    from app.domains.ingest.plugin import INGEST_PLUGIN
    from app.domains.learning.plugin import LEARNING_PLUGIN
    from app.domains.podcast.plugin import PODCAST_PLUGIN
    from app.domains.project.plugin import PROJECT_PLUGIN
    from app.domains.study.plugin import STUDY_PLUGIN

    register_authoring_runtime_hooks()
    return (
        STUDY_PLUGIN,
        LEARNING_PLUGIN,
        BANK_PLUGIN,
        ASSESSMENT_PLUGIN,
        PROJECT_PLUGIN,
        CONFIG_CONTROL_PLUGIN,
        DEVICES_PLUGIN,
        INGEST_PLUGIN,
        AUTHORING_PLUGIN,
        PODCAST_PLUGIN,
    )


def __getattr__(name: str) -> object:
    if name == "TIER_A_PLUGINS":
        return get_tier_a_plugins()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def bootstrap_all_plugins(
    reset: bool = False,
    *,
    registry: HarnessRegistry | None = None,
) -> HarnessRegistry:
    """Register all configured Tier-A capability plugins into the target HarnessRegistry."""
    reg = registry if registry is not None else get_harness_registry()
    if reset:
        reg.clear()
        from app.domains.authoring.plugin import clear_authoring_overlays

        clear_authoring_overlays()
    for plugin in get_tier_a_plugins():
        if not reg.has_plugin(plugin.id):
            reg.register_plugin(plugin)
    from app.ai.harness.tools.generic.exec_tools import register_exec_wss_gateway
    from app.ai.harness.tools.generic.local_plugin_tool import register_local_plugin_gateway
    from app.ai.memory.long_term import ensure_dreaming_hitl_committer
    from app.domains.config_control.cloud_source_policy import workspace_allows_source_transfer
    from app.domains.devices.service import lookup_workspace_devices
    from app.domains.devices.ws_hub import get_edge_ws_hub
    from app.domains.study.voice.mock_workflow import register_voice_mock_runtime_hooks
    from app.platform.runtime.capabilities import set_device_lookup_hook

    if reset:
        set_device_lookup_hook(lookup_workspace_devices)
    hub = get_edge_ws_hub()
    register_local_plugin_gateway(
        describe_fn=hub.describe_workspace_local_plugins,
    )
    register_exec_wss_gateway(
        dispatch_rpc_fn=hub.dispatch_rpc,
        has_live_fn=hub.has_live_connection,
        allows_source_fn=workspace_allows_source_transfer,
    )
    ensure_dreaming_hitl_committer()
    register_voice_mock_runtime_hooks()
    if reset and registry is None:
        reg.packs.load_default_packs()
    return reg
