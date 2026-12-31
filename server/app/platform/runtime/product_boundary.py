"""Single authoritative product capability boundary (D1A / IB-23).

Historical records and contracts remain readable and exportable while frozen
capabilities are blocked before reaching database or execution layers.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Literal

from fastapi import HTTPException

CapabilityStatus = Literal["active_new", "historical_readonly", "manual_only", "frozen"]
CAPABILITY_STATUSES: tuple[CapabilityStatus, ...] = (
    "active_new",
    "historical_readonly",
    "manual_only",
    "frozen",
)

PRODUCT_CAPABILITIES: dict[str, dict[str, Any]] = {
    "ai_engineering_pack": {
        "status": "active_new",
        "pack_id": "ai-engineering",
        "new_creation": True,
        "historical_read": True,
        "export_supported": True,
        "switch_to_ai_engineering": False,
        "summary_zh": "AI 工程主线：开放新建练习、模拟考核、本地源码核验与能力图谱。",
        "summary_en": "AI Engineering flagship track: open for new practice, mock exams, local source checks, and competency tracking.",
    },
    "management_consulting_pack": {
        "status": "active_new",
        "pack_id": "management-consulting",
        "new_creation": True,
        "historical_read": True,
        "export_supported": True,
        "switch_to_ai_engineering": False,
        "summary_zh": "管理咨询主线（MBB / 大厂战略与 BA）：开放新建 Case 实战、Exhibit 图表推演、PEI 深挖与方案写作考核。",
        "summary_en": "Management Consulting flagship track (MBB / Big-Tech Strategy & BA): open for new Case drills, Exhibit analysis, PEI coaching, and case-proposal exams.",
    },
    "workspace_pack_overlay": {
        "status": "active_new",
        "new_creation": True,
        "historical_read": True,
        "export_supported": True,
        "summary_zh": "已绑定官方职业包的声明式稀疏自定义补丁（/pack Overlay）：支持在 L0 安全天花板内定制流派、权重、Rubric、追问树、语音蓝图、病灶、热词与精讲模板，并支持 T2 Diff 审批、撤销与 JSON 导入导出。",
        "summary_en": "Workspace sparse declarative overlay (/pack) for the bound official Domain Pack: customize prompts, weights, rubrics, grill trees, voice blueprint, habits, ASR hotwords, and curriculum templates within L0 safety ceilings with T2 Diff approval, Undo, and JSON export/import.",
    },
    "manual_fact_correction": {
        "status": "manual_only",
        "new_creation": False,
        "historical_read": True,
        "export_supported": True,
        "summary_zh": "个人记忆编辑与事实纠错仅通过用户手动触发，不自动后台改写。",
        "summary_en": "Memory edits and factual corrections run only via explicit manual user actions.",
    },
    "custom_pack_creation": {
        "status": "frozen",
        "new_creation": False,
        "historical_read": True,
        "export_supported": True,
        "summary_zh": "自定义行业能力包创建与网页端规则保存已冻结；支持模板预览与 JSON 导出。",
        "summary_en": "Custom domain pack creation and web rule saving are frozen; template preview and JSON export remain available.",
    },
    "local_dynamic_plugins": {
        "status": "frozen",
        "new_creation": False,
        "historical_read": True,
        "export_supported": True,
        "summary_zh": "本地动态插件执行已冻结；已有本地插件配置可只读查看。",
        "summary_en": "Local dynamic plugin execution is frozen; existing local plugin configurations remain readable.",
    },
    "browser_extension_pairing": {
        "status": "frozen",
        "new_creation": False,
        "historical_read": True,
        "export_supported": False,
        "summary_zh": "浏览器扩展配对与新装已冻结；请使用网页导入或本机 CLI。",
        "summary_en": "Browser extension pairing and new installs are frozen; use direct Web import or host CLI instead.",
    },
    "nightly_auto_dreaming": {
        "status": "frozen",
        "new_creation": False,
        "historical_read": True,
        "export_supported": True,
        "summary_zh": "夜间自动记忆整理已冻结；历史报告仍可读取，手动纠错保留。",
        "summary_en": "Automatic nightly memory consolidation is frozen; historical reports and manual corrections remain available.",
    },
}

_ACTIVE_NEW_PACK_IDS: frozenset[str] = frozenset(
    str(entry["pack_id"])
    for entry in PRODUCT_CAPABILITIES.values()
    if entry.get("status") == "active_new" and entry.get("pack_id")
)

_FEATURE_CAPABILITY_MAP: dict[str, str] = {
    "custom_pack": "custom_pack_creation",
    "custom_pack_creation": "custom_pack_creation",
    "local_plugin": "local_dynamic_plugins",
    "local_dynamic_plugins": "local_dynamic_plugins",
    "tier_c_plugin": "local_dynamic_plugins",
    "mv3_installation": "browser_extension_pairing",
    "browser_extension_pairing": "browser_extension_pairing",
    "nightly_auto_dreaming": "nightly_auto_dreaming",
    "dreaming": "nightly_auto_dreaming",
}


def get_product_capability_matrix() -> dict[str, dict[str, Any]]:
    """Return a copy of the single authoritative product capability table."""
    return deepcopy(PRODUCT_CAPABILITIES)


def require_new_pack(pack_id: str | None) -> None:
    if pack_id and pack_id not in _ACTIVE_NEW_PACK_IDS:
        raise HTTPException(
            409,
            detail={
                "code": "PACK_CREATION_FROZEN",
                "pack_id": pack_id,
                "allowed_packs": sorted(_ACTIVE_NEW_PACK_IDS),
                "message": "当前仅开放官方旗舰职业方向（AI 工程、管理咨询）；自定义或未开放行业包仍保持冻结。",
            },
        )


def frozen(feature: str) -> None:
    cap_key = _FEATURE_CAPABILITY_MAP.get(feature)
    cap_entry = PRODUCT_CAPABILITIES.get(cap_key) if cap_key else None
    message = (
        str(cap_entry["summary_zh"])
        if cap_entry and cap_entry.get("summary_zh")
        else "此能力已冻结；已有记录和配置仍可读取、导出。"
    )
    detail: dict[str, Any] = {
        "code": "FEATURE_FROZEN",
        "feature": feature,
        "message": message,
    }
    if cap_key:
        detail["capability"] = cap_key
        detail["status"] = cap_entry["status"] if cap_entry else "frozen"
    raise HTTPException(409, detail=detail)


__all__ = [
    "CAPABILITY_STATUSES",
    "CapabilityStatus",
    "PRODUCT_CAPABILITIES",
    "frozen",
    "get_product_capability_matrix",
    "require_new_pack",
]
