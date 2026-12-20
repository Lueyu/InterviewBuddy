"""平台运行时底座：租约执行监管、故障恢复隔离、PG 令牌桶限流、有界故障计数、输入边界、摘录原语、部署档位、消费熔断、存储配额与就绪探针。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.platform.runtime.capabilities import (
        RuntimeCapabilities,
        get_device_lookup_hook,
        resolve_runtime_capabilities,
        set_device_lookup_hook,
    )
    from app.platform.runtime.profile import (
        VALID_DEPLOYMENT_PROFILES,
        VALID_SECURITY_PROFILES,
        DeploymentProfile,
        ProfileDefaults,
        SecurityTier,
        get_deployment_profile,
        get_profile_defaults,
        get_security_profile,
        is_oss_local_profile,
    )
    from app.platform.runtime.recovery_control import ensure_oss_local_bootstrap


def __getattr__(name: str) -> Any:
    if name in (
        "DeploymentProfile",
        "ProfileDefaults",
        "SecurityTier",
        "VALID_DEPLOYMENT_PROFILES",
        "VALID_SECURITY_PROFILES",
        "get_deployment_profile",
        "get_profile_defaults",
        "get_security_profile",
        "is_oss_local_profile",
    ):
        from app.platform.runtime import profile

        return getattr(profile, name)
    if name == "ensure_oss_local_bootstrap":
        from app.platform.runtime import recovery_control

        return getattr(recovery_control, name)
    if name in ("RuntimeCapabilities", "get_device_lookup_hook", "resolve_runtime_capabilities", "set_device_lookup_hook"):
        from app.platform.runtime import capabilities

        return getattr(capabilities, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "DeploymentProfile",
    "ProfileDefaults",
    "RuntimeCapabilities",
    "SecurityTier",
    "VALID_DEPLOYMENT_PROFILES",
    "VALID_SECURITY_PROFILES",
    "capabilities",
    "edge_llm_bridge",
    "ensure_oss_local_bootstrap",
    "excerpts",
    "failure_signals",
    "get_deployment_profile",
    "get_device_lookup_hook",
    "get_profile_defaults",
    "get_security_profile",
    "input_contracts",
    "is_oss_local_profile",
    "job_queue",
    "lease_execution",
    "local_byok",
    "profile",
    "rate_limits",
    "readiness",
    "recovery_control",
    "resolve_runtime_capabilities",
    "set_device_lookup_hook",
    "spend_fuse",
    "storage_quota",
]
