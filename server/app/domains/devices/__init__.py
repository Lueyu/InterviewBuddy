"""Device pairing, 9-kind task mailbox, Plan C BYOK handoff, pure CLI artifacts, and Tier-A CapabilityPlugin."""
from __future__ import annotations

import importlib
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    # Pure zero-DB installer & artifact helpers
    "ARTIFACT_FILENAMES": ("app.domains.devices.cli_artifacts", "ARTIFACT_FILENAMES"),
    "CLI_ARTIFACTS_ENV_VAR": ("app.domains.devices.cli_artifacts", "CLI_ARTIFACTS_ENV_VAR"),
    "DEFAULT_CONTAINER_ARTIFACTS_DIR": ("app.domains.devices.cli_artifacts", "DEFAULT_CONTAINER_ARTIFACTS_DIR"),
    "MANIFEST_FILENAME": ("app.domains.devices.cli_artifacts", "MANIFEST_FILENAME"),
    "build_cli_artifacts_dir": ("app.domains.devices.cli_artifacts", "build_cli_artifacts_dir"),
    "build_local_package_tarball": ("app.domains.devices.cli_artifacts", "build_local_package_tarball"),
    "compute_package_source_fingerprint": ("app.domains.devices.cli_artifacts", "compute_package_source_fingerprint"),
    "get_edge_bundle_manifest": ("app.domains.devices.cli_artifacts", "get_edge_bundle_manifest"),
    "load_verified_artifacts_from_dir": ("app.domains.devices.cli_artifacts", "load_verified_artifacts_from_dir"),
    "resolve_cli_artifacts_dir": ("app.domains.devices.cli_artifacts", "resolve_cli_artifacts_dir"),
    "build_pairing_commands": ("app.domains.devices.install_scripts", "build_pairing_commands"),
    "render_install_ps1": ("app.domains.devices.install_scripts", "render_install_ps1"),
    "render_install_sh": ("app.domains.devices.install_scripts", "render_install_sh"),
    # DB/FastAPI-backed domain services (loaded lazily so CLI/artifact tooling works offline)
    "export_device_byok_bundle": ("app.domains.devices.byok_handoff", "export_device_byok_bundle"),
    "DEVICES_PLUGIN": ("app.domains.devices.plugin", "DEVICES_PLUGIN"),
    "DeviceTaskCancelArgs": ("app.domains.devices.plugin", "DeviceTaskCancelArgs"),
    "DeviceTaskCreateArgs": ("app.domains.devices.plugin", "DeviceTaskCreateArgs"),
    "DeviceTaskItemModel": ("app.domains.devices.plugin", "DeviceTaskItemModel"),
    "BASE_DEVICE_SCOPES": ("app.domains.devices.service", "BASE_DEVICE_SCOPES"),
    "BYOK_READ_SCOPE": ("app.domains.devices.service", "BYOK_READ_SCOPE"),
    "DEVICE_ONLINE_WINDOW_SECONDS": ("app.domains.devices.service", "DEVICE_ONLINE_WINDOW_SECONDS"),
    "DEVICE_TOKEN_PREFIX": ("app.domains.devices.service", "DEVICE_TOKEN_PREFIX"),
    "PAIRING_TTL_MINUTES": ("app.domains.devices.service", "PAIRING_TTL_MINUTES"),
    "TASK_LEASE_MINUTES": ("app.domains.devices.service", "TASK_LEASE_MINUTES"),
    "TASK_TTL_HOURS": ("app.domains.devices.service", "TASK_TTL_HOURS"),
    "authenticate_device_token": ("app.domains.devices.service", "authenticate_device_token"),
    "cancel_device_task": ("app.domains.devices.service", "cancel_device_task"),
    "claim_next_task": ("app.domains.devices.service", "claim_next_task"),
    "complete_pairing": ("app.domains.devices.service", "complete_pairing"),
    "complete_task": ("app.domains.devices.service", "complete_task"),
    "enqueue_device_task": ("app.domains.devices.service", "enqueue_device_task"),
    "expire_stale_tasks": ("app.domains.devices.service", "expire_stale_tasks"),
    "fail_task": ("app.domains.devices.service", "fail_task"),
    "get_device_task": ("app.domains.devices.service", "get_device_task"),
    "is_device_online": ("app.domains.devices.service", "is_device_online"),
    "is_device_token": ("app.domains.devices.service", "is_device_token"),
    "list_device_tasks": ("app.domains.devices.service", "list_device_tasks"),
    "list_devices": ("app.domains.devices.service", "list_devices"),
    "lookup_workspace_devices": ("app.domains.devices.service", "lookup_workspace_devices"),
    "progress_task": ("app.domains.devices.service", "progress_task"),
    "reject_task": ("app.domains.devices.service", "reject_task"),
    "revoke_device": ("app.domains.devices.service", "revoke_device"),
    "serialize_device": ("app.domains.devices.service", "serialize_device"),
    "serialize_task": ("app.domains.devices.service", "serialize_task"),
    "set_device_byok_consent": ("app.domains.devices.service", "set_device_byok_consent"),
    "start_pairing": ("app.domains.devices.service", "start_pairing"),
    "update_device_heartbeat": ("app.domains.devices.service", "update_device_heartbeat"),
    "ACTIVE_TASK_STATUSES": ("app.domains.devices.task_kinds", "ACTIVE_TASK_STATUSES"),
    "DEVICE_TASK_KINDS": ("app.domains.devices.task_kinds", "DEVICE_TASK_KINDS"),
    "DEVICE_TASK_STATUSES": ("app.domains.devices.task_kinds", "DEVICE_TASK_STATUSES"),
    "DeviceTaskKind": ("app.domains.devices.task_kinds", "DeviceTaskKind"),
    "parse_task_kind": ("app.domains.devices.task_kinds", "parse_task_kind"),
    "scrub_payload_secrets": ("app.domains.devices.task_kinds", "scrub_payload_secrets"),
    "validate_and_scrub_task_result": ("app.domains.devices.task_kinds", "validate_and_scrub_task_result"),
    "validate_task_params": ("app.domains.devices.task_kinds", "validate_task_params"),
    "EdgeWsHub": ("app.domains.devices.ws_hub", "EdgeWsHub"),
    "get_edge_ws_hub": ("app.domains.devices.ws_hub", "get_edge_ws_hub"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    mod = importlib.import_module(mod_name)
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))


__all__ = [
    "ACTIVE_TASK_STATUSES",
    "ARTIFACT_FILENAMES",
    "BASE_DEVICE_SCOPES",
    "BYOK_READ_SCOPE",
    "CLI_ARTIFACTS_ENV_VAR",
    "DEFAULT_CONTAINER_ARTIFACTS_DIR",
    "DEVICES_PLUGIN",
    "DEVICE_ONLINE_WINDOW_SECONDS",
    "DEVICE_TASK_KINDS",
    "DEVICE_TASK_STATUSES",
    "DEVICE_TOKEN_PREFIX",
    "DeviceTaskCancelArgs",
    "DeviceTaskCreateArgs",
    "DeviceTaskItemModel",
    "DeviceTaskKind",
    "EdgeWsHub",
    "MANIFEST_FILENAME",
    "PAIRING_TTL_MINUTES",
    "TASK_LEASE_MINUTES",
    "TASK_TTL_HOURS",
    "authenticate_device_token",
    "build_cli_artifacts_dir",
    "build_local_package_tarball",
    "build_pairing_commands",
    "cancel_device_task",
    "claim_next_task",
    "complete_pairing",
    "complete_task",
    "compute_package_source_fingerprint",
    "enqueue_device_task",
    "expire_stale_tasks",
    "export_device_byok_bundle",
    "fail_task",
    "get_device_task",
    "get_edge_bundle_manifest",
    "get_edge_ws_hub",
    "is_device_online",
    "is_device_token",
    "list_device_tasks",
    "list_devices",
    "load_verified_artifacts_from_dir",
    "lookup_workspace_devices",
    "parse_task_kind",
    "progress_task",
    "reject_task",
    "render_install_ps1",
    "render_install_sh",
    "resolve_cli_artifacts_dir",
    "revoke_device",
    "scrub_payload_secrets",
    "serialize_device",
    "serialize_task",
    "set_device_byok_consent",
    "start_pairing",
    "update_device_heartbeat",
    "validate_and_scrub_task_result",
    "validate_task_params",
]
