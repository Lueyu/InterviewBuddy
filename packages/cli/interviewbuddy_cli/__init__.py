"""Host-native InterviewBuddy CLI, device agent, local policy evaluator, and ProjectCard uploader."""
from __future__ import annotations

from interviewbuddy_cli.byok_sync import (
    ModelExecutionPlan,
    NoModelKeyError,
    call_vendor_chat,
    clear_cloud_byok,
    clear_local_key,
    resolve_model_execution_plan,
    set_local_key,
    sync_cloud_byok,
)
from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient, derive_ws_url, restart_daemon
from interviewbuddy_cli.device_agent import DeviceAgentWorker, get_task_handler, register_task_handler
from interviewbuddy_cli.grill import build_redaction_preview, push_project_card, run_grill, run_research
from interviewbuddy_cli.keychain import CredentialsFileBackend, KeychainBackend, KeychainStore
from interviewbuddy_cli.local_agent import run_local_deep_research_agent, run_local_troubleshoot_agent
from interviewbuddy_cli.local_agent_tools import LOCAL_TOOL_REGISTRY, LocalAgentContext, execute_local_tool
from interviewbuddy_cli.local_policy import (
    LocalPolicyDecision,
    PrivacyBlocklistError,
    add_policy_root,
    check_privacy_blocklist,
    evaluate_edge_path_access,
    evaluate_task_policy,
    get_policy_status,
    remove_policy_root,
    scrub_outbound_payload,
    set_policy_mode,
)
from interviewbuddy_cli.mcp_bridge import install_mcp_config, run_mcp_stdio_server
from interviewbuddy_cli.plugin_host import LocalPluginError, LocalPluginHost
from interviewbuddy_cli.profile_sync import ProfileConflictError, ProfileSecretError, pull_profile, push_profile
from interviewbuddy_cli.runtime_upgrade import (
    PROCESS_COMBINED_FINGERPRINT,
    check_disk_code_drift,
    compute_installed_bundle_fingerprints,
    perform_same_origin_self_upgrade,
)
from interviewbuddy_cli.selfhost import run_selfhost_up
from interviewbuddy_cli.state_db import (
    DeviceStateDB,
    default_device_policy,
    ensure_ib_layout,
    load_config,
    load_device_policy,
    resolve_ib_home,
    save_config,
    save_device_policy,
)

__all__ = [
    "CredentialsFileBackend",
    "DeviceAgentWorker",
    "DeviceStateDB",
    "EdgeDaemonWsClient",
    "KeychainBackend",
    "KeychainStore",
    "LocalPluginError",
    "LocalPluginHost",
    "LocalPolicyDecision",
    "ModelExecutionPlan",
    "NoModelKeyError",
    "PrivacyBlocklistError",
    "ProfileConflictError",
    "ProfileSecretError",
    "add_policy_root",
    "build_redaction_preview",
    "call_vendor_chat",
    "check_privacy_blocklist",
    "clear_cloud_byok",
    "clear_local_key",
    "default_device_policy",
    "derive_ws_url",
    "ensure_ib_layout",
    "evaluate_edge_path_access",
    "evaluate_task_policy",
    "get_policy_status",
    "get_task_handler",
    "install_mcp_config",
    "load_config",
    "load_device_policy",
    "pull_profile",
    "push_profile",
    "push_project_card",
    "register_task_handler",
    "remove_policy_root",
    "resolve_ib_home",
    "resolve_model_execution_plan",
    "run_grill",
    "run_mcp_stdio_server",
    "run_research",
    "run_selfhost_up",
    "save_config",
    "save_device_policy",
    "scrub_outbound_payload",
    "set_local_key",
    "set_policy_mode",
    "sync_cloud_byok",
]
