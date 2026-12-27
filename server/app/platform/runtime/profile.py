"""Deployment profile gate (`DEPLOYMENT_PROFILE=cloud|self_hosted`) & security tier (`APP_SECURITY_PROFILE`), strictly confined to `platform/runtime/`."""
from __future__ import annotations

from dataclasses import dataclass, replace
import os
from typing import Literal

DeploymentProfile = Literal["cloud", "self_hosted"]
ObjectStoreBackend = Literal["oss", "local_disk"]
SecurityTier = Literal["hardened", "oss_local"]

VALID_DEPLOYMENT_PROFILES: frozenset[str] = frozenset({"cloud", "self_hosted"})
VALID_SECURITY_PROFILES: frozenset[str] = frozenset({"hardened", "oss_local"})
CLOUD_STORAGE_QUOTA_BYTES = 300 * 1024 * 1024
CLOUD_DAILY_SPEND_FUSE_CNY: float | None = None


@dataclass(frozen=True)
class ProfileDefaults:
    """Profile-level topology defaults without leaking topology branching into business logic."""

    topology: DeploymentProfile
    storage_quota_bytes: int | None
    object_store_backend: ObjectStoreBackend
    security_tier: SecurityTier
    daily_spend_fuse_cny: float | None
    require_account: bool
    invite_code_optional: bool
    demo_readonly: bool
    dreaming_default_enabled: bool
    dreaming_requires_byok: bool
    device_relay_repo_daily_limit: int | None

    @property
    def can_accept_code_archives(self) -> bool:
        return self.topology == "self_hosted"

    @property
    def can_transfer_source(self) -> bool:
        """Paired local Edge WSS computers imply user consent for read-only authorized source access."""
        return True

    @property
    def allows_cloud_byok_persistence(self) -> bool:
        """Tenant BYOK keys are stored Fernet-encrypted in PostgreSQL (never returned in plaintext)."""
        return True

    @property
    def allows_rag_provider_override(self) -> bool:
        """RAG embeddings/reranker stay platform env-managed on cloud 2C2G; editable only in self_hosted."""
        return self.topology == "self_hosted"

    @property
    def storage_quota_mb(self) -> int | None:
        if self.storage_quota_bytes is None:
            return None
        return self.storage_quota_bytes // (1024 * 1024)


_CLOUD_DEFAULTS = ProfileDefaults(
    topology="cloud",
    storage_quota_bytes=CLOUD_STORAGE_QUOTA_BYTES,
    object_store_backend="oss",
    security_tier="hardened",
    daily_spend_fuse_cny=None,
    require_account=True,
    invite_code_optional=True,
    demo_readonly=False,
    dreaming_default_enabled=False,
    dreaming_requires_byok=False,
    device_relay_repo_daily_limit=None,
)

_SELF_HOSTED_DEFAULTS = ProfileDefaults(
    topology="self_hosted",
    storage_quota_bytes=None,
    object_store_backend="local_disk",
    security_tier="oss_local",
    daily_spend_fuse_cny=None,
    require_account=False,
    invite_code_optional=True,
    demo_readonly=False,
    dreaming_default_enabled=True,
    dreaming_requires_byok=False,
    device_relay_repo_daily_limit=None,
)


def get_deployment_profile() -> DeploymentProfile:
    """Return validated deployment topology profile, defaulting to `'cloud'`."""
    raw = (os.environ.get("DEPLOYMENT_PROFILE") or "cloud").strip().lower()
    if raw not in VALID_DEPLOYMENT_PROFILES:
        raise ValueError(f"Invalid DEPLOYMENT_PROFILE: {raw!r}")
    return raw  # type: ignore[return-value]


def get_security_profile(deployment_profile: DeploymentProfile | None = None) -> SecurityTier:
    """Resolve `APP_SECURITY_PROFILE`, failing closed if `cloud` requests `oss_local`."""
    resolved = get_deployment_profile() if deployment_profile is None else deployment_profile
    if resolved not in VALID_DEPLOYMENT_PROFILES:
        raise ValueError(f"Invalid DEPLOYMENT_PROFILE: {resolved!r}")
    raw = (os.environ.get("APP_SECURITY_PROFILE") or "").strip().lower()
    if not raw:
        return "hardened" if resolved == "cloud" else "oss_local"
    if raw not in VALID_SECURITY_PROFILES:
        raise ValueError(f"Invalid APP_SECURITY_PROFILE: {raw!r}")
    if resolved == "cloud" and raw == "oss_local":
        raise ValueError("APP_SECURITY_PROFILE='oss_local' is forbidden when DEPLOYMENT_PROFILE='cloud'")
    return raw  # type: ignore[return-value]


def is_oss_local_profile(deployment_profile: DeploymentProfile | None = None) -> bool:
    """Return True only when the active deployment permits and selects `oss_local`."""
    return get_security_profile(deployment_profile) == "oss_local"


def get_profile_defaults(profile: DeploymentProfile | None = None) -> ProfileDefaults:
    """Return immutable topology defaults for the active or requested deployment profile."""
    resolved = get_deployment_profile() if profile is None else profile
    if resolved not in VALID_DEPLOYMENT_PROFILES:
        raise ValueError(f"Invalid DEPLOYMENT_PROFILE: {resolved!r}")
    security_tier = get_security_profile(resolved)
    base = _CLOUD_DEFAULTS if resolved == "cloud" else _SELF_HOSTED_DEFAULTS
    return base if base.security_tier == security_tier else replace(base, security_tier=security_tier)


__all__ = [
    "CLOUD_DAILY_SPEND_FUSE_CNY",
    "CLOUD_STORAGE_QUOTA_BYTES",
    "DeploymentProfile",
    "ObjectStoreBackend",
    "ProfileDefaults",
    "SecurityTier",
    "VALID_DEPLOYMENT_PROFILES",
    "VALID_SECURITY_PROFILES",
    "get_deployment_profile",
    "get_profile_defaults",
    "get_security_profile",
    "is_oss_local_profile",
]
