"""设置与工作空间 API。

给前端"设置与工作空间"页提供真实数据:
- GET    /settings/overview   账号 + 工作空间 + 成员 + 统计 + 连接状态(只读, 不回显密钥)
- PATCH  /settings/workspace  更新工作空间名称 / 目标岗位 / 目标职级
- GET    /settings/export     导出当前工作空间全部数据(JSON 下载)
- DELETE /settings/workspace  删除工作空间(需要 confirm_slug 确认, 级联删除)

设计原则: 密钥只报告"是否已配置", 绝不回显值; 危险操作要求显式确认字段。
"""
from __future__ import annotations

from fastapi import APIRouter

from app.ai.harness.registry import get_harness_registry
from app.ai.llm.adapter import adapter, get_llm_config, set_llm_config_cache
from app.ai.llm.billing import BILLING_SETTING_KEY, BillingOverride, BillingScope, money
from app.ai.llm.endpoint_config import endpoint, resolve_llm_config
from app.ai.llm.presets import detect_preset_id, normalize_base_url, serialize_presets
from app.api.v1.settings_agent import router as _agent_router
from app.api.v1.settings_integrations import (
    AsrUpdate,
    GithubUpdate,
    TtsUpdate,
    _github_payload,
    get_asr_settings,
    get_gitcode_read_settings,
    get_github,
    get_tts_settings,
    reset_asr_settings,
    reset_gitcode_read_settings,
    reset_github,
    reset_tts_settings,
    test_asr_settings,
    test_tts_settings,
    update_asr_settings,
    update_gitcode_read_settings,
    update_github,
    update_tts_settings,
)
from app.api.v1.settings_integrations import router as _integrations_router
from app.api.v1.settings_llm import (
    LlmBillingInput,
    LlmReadiness,
    LlmTest,
    LlmUpdate,
    _build_billing_override,
    _endpoint_key_error,
    _hint,
    _llm_configured,
    _llm_payload,
    _merge_billing_setting,
    _persist_llm_and_billing,
    _validate_decimal_money,
    get_llm,
    get_llm_readiness,
    reset_llm,
    test_llm,
    update_llm,
)
from app.api.v1.settings_llm import router as _llm_router
from app.api.v1.settings_local_byok import (
    _OVERSEAS_HOSTS,
    LocalByokTestBody,
    _friendly_connectivity_hint,
    cleanup_legacy_cloud_byok_keys,
    test_local_byok_ephemeral,
)
from app.api.v1.settings_local_byok import router as _local_byok_router
from app.api.v1.settings_overview import (
    AccountUpdate,
    _owner_user,
    _row,
    delete_workspace,
    export_workspace,
    settings_overview,
    update_account,
    update_workspace,
)
from app.api.v1.settings_overview import router as _overview_router
from app.api.v1.settings_workspace_llm import (
    LlmSharingUpdate,
    WorkspaceLlmTest,
    WorkspaceLlmUpdate,
    _workspace_llm_payload,
    delete_workspace_llm,
    get_llm_sharing,
    get_workspace_llm,
    test_workspace_llm,
    update_llm_sharing,
    update_workspace_llm,
)
from app.api.v1.settings_workspace_llm import router as _workspace_llm_router
from app.api.v1.settings_workspaces import (
    WorkspaceCreate,
    WorkspaceDelete,
    WorkspaceDeleteOptional,
    WorkspaceUpdate,
    _allocate_account_workspace_slug,
    _delete_account_or_owner_workspace,
    _iso,
    _manageable_workspace,
    _sync_workspace_pack_and_industry,
    _workspace_view,
    create_personal_workspace,
    create_workspace,
    delete_workspace_by_id,
    list_workspaces,
    update_workspace_by_id,
)
from app.api.v1.settings_workspaces import router as _workspaces_router
from app.config import get_settings
from app.platform.auth.secret_storage import open_setting, seal_setting
from app.platform.repos.github_write import get_github_token, set_github_token_cache
from app.platform.runtime.product_boundary import require_new_pack
from app.platform.security.outbound import validate_model_url
from app.platform.workspace.setup import ensure_personal_workspace

router = APIRouter()
router.include_router(_workspaces_router)
router.include_router(_overview_router)
router.include_router(_agent_router)
router.include_router(_llm_router)
router.include_router(_workspace_llm_router)
router.include_router(_integrations_router)
router.include_router(_local_byok_router)

__all__ = [
    "AccountUpdate",
    "AsrUpdate",
    "BILLING_SETTING_KEY",
    "BillingOverride",
    "BillingScope",
    "GithubUpdate",
    "LlmBillingInput",
    "LlmReadiness",
    "LlmSharingUpdate",
    "LlmTest",
    "LlmUpdate",
    "LocalByokTestBody",
    "TtsUpdate",
    "WorkspaceCreate",
    "WorkspaceDelete",
    "WorkspaceDeleteOptional",
    "WorkspaceLlmTest",
    "WorkspaceLlmUpdate",
    "WorkspaceUpdate",
    "_OVERSEAS_HOSTS",
    "_allocate_account_workspace_slug",
    "_build_billing_override",
    "_delete_account_or_owner_workspace",
    "_endpoint_key_error",
    "_friendly_connectivity_hint",
    "_github_payload",
    "_hint",
    "_iso",
    "_llm_configured",
    "_llm_payload",
    "_manageable_workspace",
    "_merge_billing_setting",
    "_owner_user",
    "_persist_llm_and_billing",
    "_row",
    "_sync_workspace_pack_and_industry",
    "_validate_decimal_money",
    "_workspace_llm_payload",
    "_workspace_view",
    "adapter",
    "cleanup_legacy_cloud_byok_keys",
    "create_personal_workspace",
    "create_workspace",
    "delete_workspace",
    "delete_workspace_by_id",
    "delete_workspace_llm",
    "detect_preset_id",
    "endpoint",
    "ensure_personal_workspace",
    "export_workspace",
    "get_asr_settings",
    "get_gitcode_read_settings",
    "get_github",
    "get_github_token",
    "get_harness_registry",
    "get_llm",
    "get_llm_config",
    "get_llm_readiness",
    "get_llm_sharing",
    "get_settings",
    "get_tts_settings",
    "get_workspace_llm",
    "list_workspaces",
    "money",
    "normalize_base_url",
    "open_setting",
    "require_new_pack",
    "reset_asr_settings",
    "reset_gitcode_read_settings",
    "reset_github",
    "reset_llm",
    "reset_tts_settings",
    "resolve_llm_config",
    "router",
    "seal_setting",
    "serialize_presets",
    "set_github_token_cache",
    "set_llm_config_cache",
    "settings_overview",
    "test_asr_settings",
    "test_llm",
    "test_local_byok_ephemeral",
    "test_tts_settings",
    "test_workspace_llm",
    "update_account",
    "update_asr_settings",
    "update_gitcode_read_settings",
    "update_github",
    "update_llm",
    "update_llm_sharing",
    "update_tts_settings",
    "update_workspace",
    "update_workspace_by_id",
    "update_workspace_llm",
    "validate_model_url",
]
