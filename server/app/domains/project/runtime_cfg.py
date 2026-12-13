"""Project runtime configuration, consent constants, model fingerprinting, and paired-device check."""
from __future__ import annotations

from sqlalchemy import select

from app import models
from app.ai.llm.endpoint_config import resolve_llm_config
from app.config import get_settings
from app.domains.project.jobs import fingerprint
from app.domains.study import routing_policy as study_routing
from app.models import AppSetting
from app.platform.auth.secret_storage import open_setting
from app.platform.repos.credentials import repository_credentials

CONSENT_VERSION = "source-analysis-v1"
DEFAULT_BUDGET = {"max_model_calls": 120, "max_source_bytes": 10_000_000}
SOURCE_NOTICE = (
    "启用后，本空间已导入但尚无报告的仓库，以及以后新导入的仓库，会逐个自动分析；"
    "必要源码片段将发送给你当前配置的模型服务。不会执行仓库代码；报告自动保存，长期记忆需你确认。"
    "单次分析默认最多 120 次模型调用、读取 1000 万字节，达到上限时暂停；"
    "每次模型请求还受私有模型每日货币预算约束。"
)

DEVICE_REQUIRED_DETAIL = {
    "code": "DEVICE_REQUIRED",
    "message": "源码深度分析在本地设备运行，请先在设置页配对本地设备或使用 CLI 上传项目卡。",
    "ui_navigate": "/settings/devices",
}


async def settings_for(session, workspace_id: int) -> dict:
    row = await session.get(AppSetting, f"project-autopilot:{workspace_id}")
    stored = row.value if row and isinstance(row.value, dict) else {}
    budget = {**DEFAULT_BUDGET, **(stored.get("budget") or {})}
    budget = {key: value if value is not None else DEFAULT_BUDGET.get(key) for key, value in budget.items()}
    return {
        "enabled": False,
        "consent_version": None,
        "consented_at": None,
        "check_interval_hours": 6,
        **stored,
        "budget": budget,
    }


async def runtime_config(session, workspace_id: int, require_consent: bool = True):
    from app.platform.runtime.profile import get_profile_defaults
    if not get_profile_defaults().can_transfer_source:
        raise PermissionError("SOURCE_ANALYSIS_LOCAL_ONLY: cloud accepts evidence cards; run source analysis in a self-hosted session")
    from app.platform.runtime.recovery_control import require_normal

    await require_normal(session)
    consent = await settings_for(session, workspace_id)
    if require_consent and (not consent["enabled"] or consent["consent_version"] != CONSENT_VERSION):
        raise PermissionError("请先确认将此项目的必要源码片段发送给模型服务")
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.ai.llm.adapter.config_store import get_llm_sharing_config
    from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner

    is_owner = await resolve_workspace_is_owner(session, workspace_id) if isinstance(session, AsyncSession) else True
    sharing_enabled = False
    if not is_owner:
        try:
            sharing_enabled = bool((await get_llm_sharing_config()).get("enabled"))
        except Exception:
            sharing_enabled = False
    env = get_settings()
    key = f"llm:{workspace_id}"
    row = await session.get(AppSetting, key)
    if row is None and (is_owner or sharing_enabled):
        key = "llm"
        row = await session.get(AppSetting, key)
    if is_owner or sharing_enabled:
        config = resolve_llm_config(env, open_setting(key, row.value) if row else None)
    else:
        config = open_setting(key, row.value) if row else {}
        if not isinstance(config, dict):
            config = {}
    if not config.get("api_key"):
        try:
            from app.ai.llm.model_registry import resolve_effective_llm_config

            v5_cfg = await resolve_effective_llm_config(workspace_id, is_owner=is_owner, session=session)
            if isinstance(v5_cfg, dict) and v5_cfg.get("api_key") and v5_cfg.get("model"):
                config = {**config, **{k: v for k, v in v5_cfg.items() if v is not None}}
        except Exception:
            pass
    config.pop("source", None)
    config["auto_profiles"] = {tier: study_routing.profile(config, tier) for tier in ("flash", "strong")}
    credentials = await repository_credentials(session, workspace_id)
    return config, credentials, consent


def model_fingerprint(config: dict) -> str:
    """Hash configured endpoint & routing fields without exposing credentials."""
    fields = {k: config.get(k) for k in ("provider", "base_url", "model", "api_key", "reasoning_effort")}
    if "auto_profiles" in config:
        fields["auto_profiles"] = config["auto_profiles"]
    return fingerprint(fields)


async def has_paired_device(session, workspace_id: int) -> bool:
    """Return True if workspace has an active paired local device registered."""
    device_model = getattr(models, "Device", None)
    if device_model is None:
        return False
    stmt = select(device_model.id).where(device_model.workspace_id == workspace_id)
    if hasattr(device_model, "revoked_at"):
        stmt = stmt.where(device_model.revoked_at.is_(None))
    return (await session.scalar(stmt.limit(1))) is not None


__all__ = [
    "CONSENT_VERSION",
    "DEFAULT_BUDGET",
    "DEVICE_REQUIRED_DETAIL",
    "SOURCE_NOTICE",
    "has_paired_device",
    "model_fingerprint",
    "runtime_config",
    "settings_for",
]
