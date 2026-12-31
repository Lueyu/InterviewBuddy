"""Shared self-healing teaching errors, PolicyPrincipal/Runtime builders, and ConfigAuditLog writer."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import (
    CODE_TOOL_ORDER,
    PackContract,
    PolicyPrincipal,
    RuntimeCapabilities,
)
from app.ai.harness.policy.decisions import PolicyDecision
from app.ai.harness.registry import HarnessRegistry, ensure_plugins_bootstrapped, get_harness_registry
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.telemetry.diagnostics import redact_sensitive_payload
from app.models import ConfigAuditLog, Workspace
from app.platform.i18n.core import request_language
from app.platform.runtime.profile import get_profile_defaults
from app.platform.security.chat_secret_guard import scrub_chat_secrets


def teaching_error(
    error_code: str,
    message: str,
    *,
    expected_schema: dict[str, Any] | None = None,
    suggestions: Sequence[str] | None = None,
    ui_navigate: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a uniform self-healing error payload so the agent recovers on the next step."""
    out: dict[str, Any] = {
        "ok": False,
        "status": "error",
        "error_code": error_code,
        "message": message,
        "expected_schema": expected_schema,
        "suggestions": [str(s) for s in (suggestions or ()) if str(s)],
    }
    if ui_navigate is not None:
        out["ui_navigate"] = ui_navigate
    if extra:
        for k, v in extra.items():
            out[k] = v
    return out


def source_read_error(ctx: AgentToolContext, name: str, result: dict[str, Any]) -> dict[str, Any]:
    """Keep the local consent example in the read-only card, outside model-authored prose."""
    if (name not in (*CODE_TOOL_ORDER, "run_readonly_command") or ctx.channel != "web" or ctx.is_demo
            or result.get("error_code") != "SOURCE_DISCLOSURE_NOT_AUTHORIZED"
            or result.get("ok") is not False or not get_profile_defaults().can_transfer_source):
        return result
    english = request_language() == "en"
    decision = PolicyDecision(
        kind="deny", reason_code=result["error_code"],
        message=(
            "Only if you agree to share source with the paired self-hosted server, verify its address and the "
            "repository URL. Replace REPO_URL with that URL and run this on the paired computer before retrying."
            if english else
            "仅当你同意向已配对的自托管服务提供源码时，请核对服务和仓库地址。"
            "用仓库地址替换 REPO_URL，在配对电脑的终端手动执行后再重试。"
        ),
    )
    card = decision.to_card_payload()
    card["title"] = "Source read denied" if english else "本次源码读取未获授权"
    card["items"] = [{
        "label": "Example" if english else "命令示例",
        "value": "interviewbuddy policy grant-repository REPO_URL --scope source --yes",
    }]
    return teaching_error(
        decision.reason_code, "本机拒绝向此服务提供该仓库源码，本次读取未取得新证据。路径或项目卡授权不包含源码。",
        suggestions=[
            "仅可在配对电脑的本机终端恢复，聊天和设备设置页都没有源码授权开关。"
            "由用户自行决定是否按下方授权提示恢复。不要编写命令、代填地址、索要粘贴文件或换工具绕过拒绝。"
        ],
        extra={"_ui_config_card": card},
    )


def resolve_harness_registry() -> HarnessRegistry:
    """Return active HarnessRegistry, lazily bootstrapping Tier-A plugins if completely empty."""
    reg = get_harness_registry()
    if (
        not reg.list_plugins()
        and not reg.settings.paths()
        and not reg.resources.kinds()
        and not reg.workflows.names()
        and not reg.skills.names()
        and not reg.visuals.all()
        and reg.get_code_bridge() is None
    ):
        ensure_plugins_bootstrapped()
    return reg


def build_policy_principal(ctx: AgentToolContext) -> PolicyPrincipal:
    channel = ctx.channel if ctx.channel in ("web", "cli", "mcp", "device") else "web"
    return PolicyPrincipal(
        is_owner=bool(ctx.is_owner),
        is_demo=bool(ctx.is_demo),
        channel=channel,  # type: ignore[arg-type]
        account_id=ctx.account_id,
        workspace_id=ctx.workspace_id,
        auth_method=ctx.auth_method,
        account_tier=ctx.account_tier,
    )


def build_runtime_capabilities(ctx: AgentToolContext) -> RuntimeCapabilities:
    return RuntimeCapabilities(
        paired_devices=tuple(ctx.paired_devices),
        online_devices=tuple(ctx.online_devices) if ctx.online_devices is not None else None,
        device_capabilities=frozenset(ctx.device_capabilities),
        spend_fuse_tripped=bool(ctx.spend_fuse_tripped),
        session_write_mode=ctx.session_write_mode if ctx.session_write_mode in ("normal", "readonly") else "normal",
        web_search_enabled=bool(ctx.web_search_enabled),
        has_ephemeral_code_upload=bool(ctx.has_ephemeral_code_upload),
        bound_project_id=ctx.project_id,
        settings_values=dict(ctx.settings_values),
    )


def resolve_pack_contract(ctx: AgentToolContext) -> PackContract | None:
    if isinstance(ctx.pack_contract, PackContract):
        return ctx.pack_contract
    if ctx.pack_id:
        from app.ai.packs.overlay import resolve_effective_pack_contract

        reg = resolve_harness_registry()
        packs_reg = getattr(reg, "packs", None)
        if packs_reg is not None:
            loaded = resolve_effective_pack_contract(
                str(ctx.pack_id),
                workspace_id=getattr(ctx, "workspace_id", None),
                registry=packs_reg,
            )
            if loaded is not None:
                return loaded
        from app.ai.packs.binding import fallback_pack_contract

        fallback = fallback_pack_contract(str(ctx.pack_id))
        if fallback is not None:
            return fallback
        return PackContract(id=str(ctx.pack_id))
    return None


async def resolve_pack_contract_for_session(
    session: AsyncSession | None,
    ctx: AgentToolContext,
    *,
    registry: Any = None,
) -> PackContract | None:
    """Resolve PackContract from ctx, falling back to DB Workspace when ctx.pack_id is unset."""
    pack = resolve_pack_contract(ctx)
    if pack is not None:
        return pack
    if registry is not None and getattr(registry, "packs", None) is None:
        return None
    if session is None or not ctx.workspace_id:
        return None
    try:
        ws = await session.get(Workspace, int(ctx.workspace_id))
    except Exception:
        ws = None
    if not isinstance(ws, Workspace):
        return None
    from app.ai.packs.binding import fallback_pack_contract
    from app.ai.packs.resolver import resolve_pack_id_for_workspace

    reg = registry if registry is not None else resolve_harness_registry()
    packs_reg = getattr(reg, "packs", None)
    if packs_reg is not None and not packs_reg.all() and not getattr(packs_reg, "explicitly_cleared", False):
        try:
            packs_reg.load_default_packs()
        except Exception:
            pass
    pid = resolve_pack_id_for_workspace(ws, registry=packs_reg)
    if packs_reg is not None:
        from app.ai.packs.overlay import resolve_effective_pack_contract

        loaded = resolve_effective_pack_contract(pid, workspace_id=int(ctx.workspace_id), registry=packs_reg) or packs_reg.get(pid)
        if loaded is not None:
            return loaded
    return fallback_pack_contract(pid) or PackContract(id=pid)


def contains_raw_secret(value: Any) -> bool:
    """Recursively scan strings for raw API keys, tokens, or private keys."""
    if isinstance(value, str):
        return bool(scrub_chat_secrets(value).redacted)
    if isinstance(value, Mapping):
        return any(contains_raw_secret(v) for v in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(contains_raw_secret(v) for v in value)
    return False


def summarize_value(val: Any, *, limit: int = 200) -> str:
    if val in (None, "", []):
        return "未设置"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (dict, list)):
        try:
            rendered = json.dumps(val, ensure_ascii=False, sort_keys=True, default=str)
        except Exception:
            rendered = str(val)
    else:
        rendered = str(val)
    return rendered[:limit]


async def write_config_audit_log(
    session: AsyncSession,
    *,
    ctx: AgentToolContext,
    domain: str,
    action: str,
    summary: str,
    risk_tier: str = "T1",
    target_ref: str | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    undo_supported: bool = False,
    setting_result: Any = None,
) -> ConfigAuditLog:
    """Persist redacted ConfigAuditLog row directly in the ai layer (zero domains imports)."""
    # A setter can change coupled preferences. Keep that extra state in the
    # redacted audit only. The tool and UI still receive the single typed value.
    if isinstance(setting_result, Mapping) and isinstance(setting_result.get("undo_state"), Mapping):
        state = setting_result["undo_state"]
        before = {**(before or {}), "setting_state": state["before"]}
        after = {**(after or {}), "setting_state": state["after"]}
    safe_before = redact_sensitive_payload(before or {}, max_str_bytes=4096)
    safe_after = redact_sensitive_payload(after or {}, max_str_bytes=4096)
    row = ConfigAuditLog(
        workspace_id=ctx.workspace_id,
        session_id=ctx.session_id,
        message_id=ctx.message_id,
        actor_account_id=ctx.account_id,
        domain=domain[:48],
        action=action[:64],
        risk_tier=risk_tier[:8],
        target_ref=(target_ref[:120] if target_ref else None),
        summary=summary[:1000],
        before_json=safe_before if isinstance(safe_before, dict) else {},
        after_json=safe_after if isinstance(safe_after, dict) else {},
        undo_supported=undo_supported,
    )
    session.add(row)
    await session.flush()
    return row


def compute_generic_idem_key(ctx: AgentToolContext, tool_name: str, payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        {
            "ws": ctx.workspace_id,
            "session": ctx.session_id,
            "message": ctx.message_id,
            "tool": tool_name,
            "payload": dict(payload),
        },
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def persist_policy_proposal(
    session: AsyncSession,
    *,
    ctx: AgentToolContext,
    tool_name: str,
    decision: PolicyDecision,
    title: str,
    summary: str,
    arguments: dict[str, Any],
    diff_fields: list[dict[str, str]] | None = None,
    required_role: str | None = None,
    extra_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist T2/T3 ToolInvocation(PENDING_APPROVAL) idempotently with unified PolicyDecisionCard metadata."""
    from app.ai.harness.tools.hitl import _persist_proposal_idempotent

    idem_key = compute_generic_idem_key(ctx, tool_name, arguments)
    summary_meta: dict[str, Any] = {
        "title": title,
        "summary": summary,
        "risk_tier": decision.risk_tier,
        "reason_code": decision.reason_code,
        "approval_channel": "web",
        "can_approve": decision.can_approve,
        "undo_supported": decision.undo_supported,
        "preview_fields": diff_fields or [],
    }
    if diff_fields:
        summary_meta["diff_fields"] = diff_fields
    if decision.confirm_phrase:
        summary_meta["confirm_phrase"] = decision.confirm_phrase
    if decision.ui_navigate:
        summary_meta["ui_navigate"] = decision.ui_navigate
    if required_role and required_role != "any":
        summary_meta["required_role"] = required_role
    if extra_meta:
        summary_meta.update(dict(extra_meta))

    res = await _persist_proposal_idempotent(
        session,
        ctx=ctx,
        tool_name=tool_name,
        idem_key=idem_key,
        args_dict=arguments,
        summary_meta=summary_meta,
    )
    block = res.get("_ui_proposal_block")
    if isinstance(block, dict):
        block.update(
            {
                "risk_tier": decision.risk_tier,
                "reason_code": decision.reason_code,
                "approval_channel": "web",
                "can_approve": bool(decision.can_approve and block.get("status") == "PENDING_APPROVAL"),
                "card_kind": "confirm_phrase" if decision.kind == "confirm_phrase" else "diff_approve",
            }
        )
        if decision.confirm_phrase:
            block["confirm_phrase"] = decision.confirm_phrase
        if diff_fields:
            block["diff_fields"] = diff_fields
        if decision.ui_navigate:
            block["ui_navigate"] = decision.ui_navigate
    return res


def build_deny_response(
    decision: PolicyDecision,
    *,
    expected_schema: dict[str, Any] | None = None,
    suggestions: Sequence[str] | None = None,
) -> dict[str, Any]:
    card = decision.to_card_payload()
    sug = list(suggestions or ())
    if decision.ui_navigate and decision.ui_navigate not in sug:
        sug.append(decision.ui_navigate)
    return teaching_error(
        decision.reason_code,
        decision.message,
        expected_schema=expected_schema,
        suggestions=sug,
        ui_navigate=decision.ui_navigate,
        extra={"_ui_config_card": card},
    )


def build_secret_form_response(
    decision: PolicyDecision,
    *,
    setting_path: str,
    default_nav: str = "/settings",
) -> dict[str, Any]:
    nav = decision.ui_navigate or default_nav
    secret_field = decision.secret_field or setting_path
    card = {
        **decision.to_card_payload(),
        "card_kind": "secret_form",
        "secret_field": secret_field,
        "setting_path": setting_path,
        "ui_navigate": nav,
        "link_to": nav,
        "approval_channel": "web",
        "can_approve": decision.can_approve,
    }
    return {
        "ok": True,
        "status": "secret_form",
        "path": setting_path,
        "secret_field": secret_field,
        "ui_navigate": nav,
        "message": decision.message,
        "_ui_config_card": card,
    }
