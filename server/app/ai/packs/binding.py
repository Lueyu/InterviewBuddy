"""Single authoritative 1-account-1-career pack binding lock & declarative capability gates (ai layer)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import HTTPException

from app.ai.harness.contracts.specs import PackContract
from app.ai.packs.registry import PackRegistry
from app.ai.packs.resolver import (
    CONSULTING_PACK_ID,
    DEFAULT_PACK_ID,
    resolve_pack_contract,
    resolve_pack_id_for_workspace,
)

_FALLBACK_PACK_META: dict[str, tuple[str, str]] = {
    DEFAULT_PACK_ID: ("互联网技术 / AI 工程", "Tech & AI Engineering"),
    CONSULTING_PACK_ID: ("管理咨询", "Management Consulting"),
}

_FALLBACK_UI_CAPABILITIES: dict[str, dict[str, bool]] = {
    DEFAULT_PACK_ID: {
        "code_ide": True,
        "repo_scan": True,
        "docker_sandbox": True,
        "sandbox": True,
        "case_exhibit": False,
        "pptx_redaction": False,
        "voice_asr": True,
        "online_podcast": True,
    },
    CONSULTING_PACK_ID: {
        "code_ide": False,
        "repo_scan": False,
        "docker_sandbox": False,
        "sandbox": False,
        "case_exhibit": True,
        "pptx_redaction": True,
        "voice_asr": True,
        "online_podcast": True,
    },
}

_CAPABILITY_LABELS: dict[str, tuple[str, str]] = {
    "repo_scan": ("代码仓库扫描与源码取证", "repository scanning & source inspection"),
    "code_ide": ("代码编程题与代码沙箱", "coding IDE exams & code execution"),
    "sandbox": ("本地断网代码沙箱", "local networkless code sandbox"),
    "docker_sandbox": ("本地 Docker 代码沙箱", "local Docker sandbox"),
    "case_exhibit": ("管理咨询 Case 与 Exhibit 图表推演", "consulting Case & Exhibit analysis"),
    "pptx_redaction": ("咨询材料脱敏处理", "presentation redaction"),
    "voice_asr": ("语音模拟面试", "voice mock interviews"),
    "online_podcast": ("通勤播客学习", "commute podcast learning"),
}


def _ensure_pack_registry(registry: PackRegistry | None = None) -> PackRegistry:
    if registry is not None:
        return registry
    from app.ai.harness.registry import get_harness_registry

    packs_reg = get_harness_registry().packs
    if not packs_reg.all() and not packs_reg.explicitly_cleared:
        try:
            packs_reg.load_default_packs()
        except Exception:
            pass
    return packs_reg


def _read_onboarding_dict(ws: Any) -> dict[str, Any]:
    prefs = getattr(ws, "preferences", None)
    if isinstance(prefs, Mapping):
        raw = prefs.get("onboarding")
        if isinstance(raw, Mapping):
            return dict(raw)
    return {}


def _resolve_pack_names(pack_id: str, registry: PackRegistry) -> tuple[str, str]:
    loaded = registry.get_loaded(pack_id)
    if loaded is not None:
        return loaded.manifest.name_zh, loaded.manifest.name_en
    return _FALLBACK_PACK_META.get(pack_id, (pack_id, pack_id))


def resolve_workspace_ui_capabilities(
    ws: Any,
    *,
    registry: PackRegistry | None = None,
) -> dict[str, bool]:
    """Return the declarative ui_capabilities dict for a workspace from its Effective Pack."""
    from app.ai.packs.overlay import resolve_effective_loaded_pack

    reg = _ensure_pack_registry(registry)
    pack_id = resolve_pack_id_for_workspace(ws, registry=reg)
    ws_id = getattr(ws, "id", None) if not isinstance(ws, str) else None
    loaded = resolve_effective_loaded_pack(pack_id, workspace_id=ws_id, registry=reg) or reg.get_loaded(pack_id)
    if loaded is not None:
        return {str(k): bool(v) for k, v in loaded.manifest.ui_capabilities.model_dump().items()}
    contract = resolve_pack_contract(pack_id, registry=reg)
    if contract is not None and contract.ui_capabilities:
        return {str(k): bool(v) for k, v in contract.ui_capabilities.items()}
    return dict(_FALLBACK_UI_CAPABILITIES.get(pack_id, _FALLBACK_UI_CAPABILITIES[DEFAULT_PACK_ID]))


def pack_allows_capability(
    ws: Any,
    capability: str,
    *,
    registry: PackRegistry | None = None,
) -> bool:
    """Return True iff the workspace's resolved Effective Domain Pack enables `capability`."""
    from app.ai.packs.overlay import resolve_effective_pack_contract

    reg = _ensure_pack_registry(registry)
    pack_id = resolve_pack_id_for_workspace(ws, registry=reg)
    ws_id = getattr(ws, "id", None) if not isinstance(ws, str) else None
    contract = resolve_effective_pack_contract(pack_id, workspace_id=ws_id, registry=reg)
    if contract is not None:
        return bool(contract.allows_capability(capability))
    fallback = _FALLBACK_UI_CAPABILITIES.get(pack_id)
    if fallback is not None and capability in fallback:
        return bool(fallback[capability])
    return False


def resolve_pack_default_practical_format(
    ws: Any,
    *,
    registry: PackRegistry | None = None,
) -> str:
    """Return the workspace pack's declarative default practical exam format (`code` or `case_proposal`)."""
    from app.ai.packs.overlay import resolve_effective_pack_contract

    reg = _ensure_pack_registry(registry)
    pack_id = resolve_pack_id_for_workspace(ws, registry=reg)
    ws_id = getattr(ws, "id", None) if not isinstance(ws, str) else None
    contract = resolve_effective_pack_contract(pack_id, workspace_id=ws_id, registry=reg)
    if contract is not None and contract.default_practical_format:
        return str(contract.default_practical_format)
    return "case_proposal" if pack_id == CONSULTING_PACK_ID else "code"


def build_pack_binding_state(
    ws: Any,
    *,
    session_count: int,
    exam_count: int,
    registry: PackRegistry | None = None,
) -> dict[str, Any]:
    """Compute the authoritative 1-account-1-career lock state for a workspace."""
    reg = _ensure_pack_registry(registry)
    pack_id = resolve_pack_id_for_workspace(ws, registry=reg)
    name_zh, name_en = _resolve_pack_names(pack_id, reg)
    ob = _read_onboarding_dict(ws)
    locked_at = ob.get("pack_locked_at") or ob.get("wizard_completed_at") or None
    locked = bool(
        ob.get("pack_locked_at")
        or ob.get("wizard_completed_at")
        or int(session_count or 0) > 0
        or int(exam_count or 0) > 0
    )
    if locked:
        message_zh = (
            f"当前账号已绑定「{name_zh}」，为保持题库、能力画像与长期记忆纯净，"
            "不支持中途切换职业方向；如需备战其他方向，建议新建账号。"
        )
        message_en = (
            f"This account is bound to {name_en}. To keep your question bank, competency profile, "
            "and long-term memory uncontaminated, career switching is disabled; please register a new account."
        )
    else:
        message_zh = f"当前已选择「{name_zh}」，完成初始化配置或开始首次练习/考试后将自动锁定职业方向。"
        message_en = (
            f"Currently selected: {name_en}. Your career binding locks automatically once onboarding "
            "completes or you start your first session/exam."
        )
    return {
        "pack_id": pack_id,
        "pack_name_zh": name_zh,
        "pack_name_en": name_en,
        "locked": locked,
        "locked_at": locked_at,
        "can_switch": not locked,
        "recommended_action": "register_new_account" if locked else None,
        "message_zh": message_zh,
        "message_en": message_en,
    }


def require_pack_switch_allowed(
    ws: Any,
    requested_pack_id: str,
    *,
    session_count: int,
    exam_count: int,
    registry: PackRegistry | None = None,
) -> None:
    """Enforce 1-account = 1-career lock; raise 409 PACK_BINDING_LOCKED on cross-pack mutation once locked."""
    state = build_pack_binding_state(
        ws,
        session_count=session_count,
        exam_count=exam_count,
        registry=registry,
    )
    clean_req = str(requested_pack_id or "").strip()
    if clean_req and clean_req != state["pack_id"] and state["locked"]:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "PACK_BINDING_LOCKED",
                "current_pack_id": state["pack_id"],
                "requested_pack_id": clean_req,
                "recommended_action": "register_new_account",
                "message": state["message_zh"],
                "message_zh": state["message_zh"],
                "message_en": state["message_en"],
            },
        )


def require_pack_capability(
    ws: Any,
    capability: str,
    *,
    registry: PackRegistry | None = None,
) -> None:
    """Fail-closed capability gate driven solely by PackContract.allows_capability / ui_capabilities."""
    reg = _ensure_pack_registry(registry)
    pack_id = resolve_pack_id_for_workspace(ws, registry=reg)
    if pack_allows_capability(ws, capability, registry=reg):
        return
    name_zh, name_en = _resolve_pack_names(pack_id, reg)
    cap_zh, cap_en = _CAPABILITY_LABELS.get(capability, (capability, capability))
    message_zh = f"当前职业方向「{name_zh}」未启用「{cap_zh}」能力，无法执行该操作。"
    message_en = f"Career track '{name_en}' does not enable '{cap_en}' ({capability})."
    raise HTTPException(
        status_code=403,
        detail={
            "code": "PACK_CAPABILITY_DISABLED",
            "pack_id": pack_id,
            "capability": capability,
            "message": message_zh,
            "message_zh": message_zh,
            "message_en": message_en,
        },
    )


def fallback_pack_contract(pack_id: str | None) -> PackContract | None:
    """Build a declarative PackContract from fallback capabilities when PackRegistry is cleared."""
    clean = str(pack_id or "").strip()
    caps = _FALLBACK_UI_CAPABILITIES.get(clean)
    if caps is None:
        return None
    name_zh, name_en = _FALLBACK_PACK_META.get(clean, (clean, clean))
    return PackContract(
        id=clean,
        name=name_en,
        name_zh=name_zh,
        name_en=name_en,
        industry_key="management_consulting" if clean == CONSULTING_PACK_ID else "tech_ai",
        default_practical_format="case_proposal" if clean == CONSULTING_PACK_ID else "code",
        capabilities=frozenset(k for k, v in caps.items() if v),
        ui_capabilities=dict(caps),
    )


__all__ = [
    "build_pack_binding_state",
    "fallback_pack_contract",
    "pack_allows_capability",
    "require_pack_capability",
    "require_pack_switch_allowed",
    "resolve_pack_default_practical_format",
    "resolve_workspace_ui_capabilities",
]
