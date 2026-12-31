"""Unified ConfigAuditLog recording & registry-driven atomic Undo."""
from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import Channel, PackContract, PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.packs import (
    industry_key_for_pack,
    pack_id_for_industry,
    require_pack_switch_allowed,
    resolve_pack_id_for_workspace,
)
from app.ai.telemetry.diagnostics import redact_sensitive_payload
from app.domains.config_control.llm_runtime import runtime_undo_target, undo_runtime_edit
from app.domains.config_control.receipts import present_receipt
from app.models import ConfigAuditLog, Exam, StudySession, Workspace
from app.models.workspace_skill import WorkspaceSkill
from app.platform.runtime.product_boundary import require_new_pack


def serialize_audit(row: ConfigAuditLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "workspace_id": row.workspace_id,
        "session_id": row.session_id,
        "message_id": row.message_id,
        "domain": row.domain,
        "action": row.action,
        "risk_tier": row.risk_tier,
        "target_ref": row.target_ref,
        "summary": row.summary,
        "before": row.before_json or {},
        "after": row.after_json or {},
        "undo_supported": bool(row.undo_supported and row.undone_at is None),
        "undone_at": row.undone_at.isoformat() if row.undone_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def hydrate_undo_state(
    session: AsyncSession, workspace_id: int, session_id: int, messages: list[dict[str, Any]],
) -> None:
    """Overlay current undo state on chat cards without mutating the original message JSON."""
    groups = [
        (message, key, message[key])
        for message in messages for key in ("tool_proposals", "config_cards")
        if isinstance(message.get(key), list)
    ]
    ids = {
        card["audit_id"] for _, _, cards in groups for card in cards
        if isinstance(card, dict) and type(card.get("audit_id")) is int
    }
    if not ids:
        return
    undone = set(await session.scalars(select(ConfigAuditLog.id).where(
        ConfigAuditLog.workspace_id == workspace_id, ConfigAuditLog.session_id == session_id,
        ConfigAuditLog.id.in_(ids), ConfigAuditLog.undone_at.is_not(None),
    )))
    def overlay(card):
        if not isinstance(card, dict) or type(card.get("audit_id")) is not int:
            return card
        display = present_receipt(card)
        if card["audit_id"] in undone:
            return {**display, "undone": True, "undo_supported": False}
        return display

    for message, key, cards in groups:
        message[key] = [overlay(card) for card in cards]


async def record_config_audit(
    session: AsyncSession,
    *,
    workspace_id: int,
    domain: str,
    action: str,
    summary: str,
    risk_tier: str = "T1",
    target_ref: str | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    undo_supported: bool = False,
    session_id: int | None = None,
    message_id: int | None = None,
    actor_account_id: int | None = None,
) -> ConfigAuditLog:
    safe_before = redact_sensitive_payload(before or {}, max_str_bytes=4096)
    safe_after = redact_sensitive_payload(after or {}, max_str_bytes=4096)
    row = ConfigAuditLog(
        workspace_id=workspace_id,
        session_id=session_id,
        message_id=message_id,
        actor_account_id=actor_account_id,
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


async def list_config_audits(
    session: AsyncSession,
    workspace_id: int,
    *,
    domain: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    stmt = select(ConfigAuditLog).where(ConfigAuditLog.workspace_id == workspace_id)
    if domain:
        stmt = stmt.where(ConfigAuditLog.domain == domain.strip())
    rows = (
        await session.scalars(stmt.order_by(ConfigAuditLog.id.desc()).limit(max(1, min(limit, 100))))
    ).all()
    return [serialize_audit(r) for r in rows]


async def _restore_workspace_skill_targets(
    session: AsyncSession,
    workspace_id: int,
    prev_skills: list[Any],
) -> None:
    by_key = {str(s.get("key") or "").lower(): s for s in prev_skills if isinstance(s, dict)}
    if not by_key:
        return
    rows = (
        await session.scalars(select(WorkspaceSkill).where(WorkspaceSkill.workspace_id == workspace_id))
    ).all()
    for sk in rows:
        prev = by_key.get(sk.key.lower())
        if prev:
            sk.weight_pct = int(prev.get("weight_pct", sk.weight_pct))
            sk.target_level = float(prev.get("target_level", sk.target_level))
            sk.description = prev.get("focus_notes") or None


async def _undo_legacy_llm_runtime(
    session: AsyncSession, ws: Workspace, row: ConfigAuditLog, before: dict[str, Any]
) -> None:
    scope = str(before.get("scope") or "workspace")
    after = row.after_json or {}
    if scope == "session":
        srow = await session.scalar(select(StudySession).where(
            StudySession.workspace_id == ws.id, StudySession.id == row.session_id,
        ).with_for_update().execution_options(populate_existing=True))
        if srow is None:
            raise HTTPException(409, "原会话不存在，无法撤销。")
        ctx = srow.context or {}
        srow.context = {**ctx, "llm_runtime": undo_runtime_edit(ctx.get("llm_runtime"), before, after)}
    else:
        await session.refresh(ws, attribute_names=["preferences"], with_for_update=True)
        prefs = ws.preferences or {}
        ws.preferences = {**prefs, "llm_runtime": undo_runtime_edit(prefs.get("llm_runtime"), before, after)}


async def _undo_legacy_benchmark_profile(
    session: AsyncSession, ws: Workspace, _row: ConfigAuditLog, before: dict[str, Any]
) -> None:
    if "industry_key" in before and before["industry_key"] is not None and hasattr(ws, "industry_key"):
        from app.domains.bank.taxonomy import normalize_industry_key

        norm_ind = normalize_industry_key(str(before["industry_key"]))
        target_pack = pack_id_for_industry(norm_ind)
        require_new_pack(target_pack)
        s_cnt = int(await session.scalar(select(func.count(StudySession.id)).where(StudySession.workspace_id == ws.id)) or 0)
        e_cnt = int(await session.scalar(select(func.count(Exam.id)).where(Exam.workspace_id == ws.id)) or 0)
        require_pack_switch_allowed(ws, target_pack, session_count=s_cnt, exam_count=e_cnt)
        ws.pack_id = target_pack
        ws.industry_key = industry_key_for_pack(target_pack)
    ws.target_role = before.get("target_role") or ws.target_role
    ws.target_level = before.get("target_level") or ws.target_level
    if "onboarding" in before:
        cur_ob = (ws.preferences or {}).get("onboarding") if isinstance(ws.preferences, dict) else {}
        cur_lock = (cur_ob.get("pack_locked_at") or cur_ob.get("wizard_completed_at")) if isinstance(cur_ob, dict) else None
        restored_ob = dict(before["onboarding"]) if isinstance(before["onboarding"], dict) else {}
        if cur_lock and not restored_ob.get("pack_locked_at"):
            restored_ob["pack_locked_at"] = cur_lock
        ws.preferences = {**(ws.preferences or {}), "onboarding": restored_ob}
    prev_skills = before.get("skills")
    if isinstance(prev_skills, list) and prev_skills:
        await _restore_workspace_skill_targets(session, ws.id, prev_skills)


async def _undo_legacy_benchmark_targets(
    session: AsyncSession, ws: Workspace, _row: ConfigAuditLog, before: dict[str, Any]
) -> None:
    await _restore_workspace_skill_targets(session, ws.id, list(before.get("skills") or []))


LegacyUndoHandler = Callable[[AsyncSession, Workspace, ConfigAuditLog, dict[str, Any]], Awaitable[None]]

_LEGACY_UNDO_HANDLERS: dict[str, LegacyUndoHandler] = {
    "set_llm_runtime": _undo_legacy_llm_runtime,
    "update_learning_direction": _undo_legacy_benchmark_profile,
    "update_benchmark_profile": _undo_legacy_benchmark_profile,
    "update_benchmark_targets": _undo_legacy_benchmark_targets,
}


def _merge_client_effects(base: list[dict[str, Any]], extra: Any, fallback_effect: str | None = None) -> None:
    raw_effects = extra.get("client_effects") if isinstance(extra, dict) else (extra if isinstance(extra, list) else None)
    if isinstance(raw_effects, list):
        for eff in raw_effects:
            if isinstance(eff, dict) and eff not in base:
                base.append(eff)
        return
    if fallback_effect:
        eff = {"type": fallback_effect}
        if eff not in base:
            base.append(eff)


def _extract_setting_restore_value(before: dict[str, Any]) -> Any:
    if "value" in before:
        return before["value"]
    if "before" in before:
        return before["before"]
    return {k: v for k, v in before.items() if not k.startswith("_") and k != "path"}


def _extract_resource_before_payload(before: dict[str, Any]) -> dict[str, Any]:
    nested = before.get("before")
    base = {k: v for k, v in before.items() if not k.startswith("_") and k != "before"}
    if isinstance(nested, dict):
        return {**base, **nested}
    return base


def _enforce_undo_policy(
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    pack: PackContract | None,
    target: Any,
    payload: Mapping[str, Any] | None = None,
) -> None:
    decision = PolicyEngine().decide(principal, runtime, pack, target, payload=payload or {}, op_risk="T1")
    if decision.outcome != "allow":
        raise HTTPException(
            status_code=403,
            detail={
                "code": decision.reason_code or "POLICY_DENIED",
                "message": decision.message,
                "ui_navigate": decision.ui_navigate,
            },
        )


def _build_undo_context(
    ws: Workspace,
    row: ConfigAuditLog,
    *,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    pack: PackContract | None,
) -> Any:
    from app.ai.harness.tools.registry import AgentToolContext

    return AgentToolContext(
        workspace_id=ws.id,
        session_id=row.session_id,
        message_id=row.message_id,
        is_owner=principal.is_owner,
        account_id=principal.account_id,
        channel=principal.channel,
        is_demo=principal.is_demo,
        session_write_mode=runtime.session_write_mode,
        spend_fuse_tripped=runtime.spend_fuse_tripped,
        paired_devices=runtime.paired_devices,
        settings_values=runtime.settings_values,
        pack_id=pack.id if pack else None,
        pack_contract=pack,
    )


async def _invoke_op_undo(
    undo_fn: Callable[..., Awaitable[Any]], session: AsyncSession, ctx: Any, payload: dict[str, Any],
    *, expected_after: dict[str, Any] | None = None,
) -> Any:
    kwargs = {}
    try:
        sig = inspect.signature(undo_fn)
        if "expected_after" in sig.parameters:
            kwargs["expected_after"] = expected_after
        pos_count = sum(
            1
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    except (TypeError, ValueError):
        pos_count, has_varargs = 3, False
    if not has_varargs and pos_count == 2:
        return await undo_fn(ctx, payload, **kwargs)
    return await undo_fn(session, ctx, payload, **kwargs)


async def _dispatch_setting_undo(
    session: AsyncSession,
    ws: Workspace,
    row: ConfigAuditLog,
    before: dict[str, Any],
    *,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    pack: PackContract | None,
    client_effects: list[dict[str, Any]],
) -> None:
    setting_path = str(before.get("path") or before.get("_setting_path") or row.target_ref or "").strip()
    reg = get_harness_registry()
    spec = reg.settings.get(setting_path)
    if spec is None:
        ensure_plugins_bootstrapped()
        spec = reg.settings.get(setting_path)
    if spec is None:
        _enforce_undo_policy(principal, runtime, pack, PolicyTarget(name=setting_path or row.action, risk="T1"))
        raise HTTPException(409, f"暂不支持撤销设置项：{setting_path or row.action}")
    restore_val = _extract_setting_restore_value(before)
    _enforce_undo_policy(principal, runtime, pack, spec, payload={"value": restore_val})
    if spec.setter is None:
        raise HTTPException(409, f"暂不支持撤销设置项：{setting_path or row.action}")

    if setting_path in {"llm_runtime.thinking_mode", "llm_runtime.output_budget_preset", "llm_runtime.max_output_tokens"}:
        await session.refresh(ws, attribute_names=["preferences"], with_for_update=True)
        target, restore_val = runtime_undo_target(ws, setting_path, before, row.after_json or {})
        if target != setting_path:
            spec = reg.settings.require(target)
            _enforce_undo_policy(principal, runtime, pack, spec, payload={"value": restore_val})
    ctx = _build_undo_context(ws, row, principal=principal, runtime=runtime, pack=pack)
    try:
        res = await spec.setter(session, ctx, restore_val)
    except ValueError as exc:
        raise HTTPException(409, "原设置已不再适用，请核对当前配置。") from exc
    _merge_client_effects(client_effects, res, fallback_effect=spec.client_effect)


async def _dispatch_resource_op_undo(
    session: AsyncSession,
    ws: Workspace,
    row: ConfigAuditLog,
    before: dict[str, Any],
    *,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    pack: PackContract | None,
    client_effects: list[dict[str, Any]],
) -> None:
    kind = str(before.get("_resource_kind") or before.get("kind") or "").strip()
    op_name = str(before.get("_undo_op") or before.get("op") or "").strip()
    if (not kind or not op_name) and "." in row.action:
        a_kind, a_op = row.action.split(".", 1)
        kind = kind or a_kind.strip()
        op_name = op_name or a_op.strip()
    if not kind and row.target_ref and ":" in row.target_ref:
        kind = row.target_ref.split(":", 1)[0].strip()
    kind = kind or row.domain.strip()
    op_name = op_name or row.action.strip()

    reg = get_harness_registry()
    res_kind = reg.resources.get(kind)
    op_spec = reg.resources.get_op(kind, op_name)
    if res_kind is None or op_spec is None:
        ensure_plugins_bootstrapped()
        res_kind = reg.resources.get(kind)
        op_spec = reg.resources.get_op(kind, op_name)
    before_payload = _extract_resource_before_payload(before)
    if res_kind is None or op_spec is None:
        _enforce_undo_policy(
            principal,
            runtime,
            pack,
            PolicyTarget(name=f"{kind}.{op_name}", risk="T1", readonly=bool(res_kind and res_kind.readonly)),
            payload=before_payload,
        )
        raise HTTPException(409, f"暂不支持撤销资源操作：{kind}.{op_name}")
    _enforce_undo_policy(principal, runtime, pack, (res_kind, op_spec), payload=before_payload)
    if op_spec.undo is None:
        raise HTTPException(409, f"暂不支持撤销资源操作：{kind}.{op_name}")

    ctx = _build_undo_context(ws, row, principal=principal, runtime=runtime, pack=pack)
    # Approved changes wrap the handler receipt, direct changes store the result itself.
    after = row.after_json or {}
    res = await _invoke_op_undo(op_spec.undo, session, ctx, before_payload, expected_after=after.get("after", after))
    _merge_client_effects(client_effects, res)


async def _dispatch_workflow_op_undo(
    session: AsyncSession,
    ws: Workspace,
    row: ConfigAuditLog,
    before: dict[str, Any],
    *,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    pack: PackContract | None,
    client_effects: list[dict[str, Any]],
) -> None:
    wf_name = str(before.get("_workflow") or before.get("workflow") or "").strip()
    act_name = str(before.get("_action") or before.get("action") or "").strip()
    if (not wf_name or not act_name) and "." in row.action:
        a_wf, a_act = row.action.split(".", 1)
        wf_name = wf_name or a_wf.strip()
        act_name = act_name or a_act.strip()
    if (not wf_name or not act_name) and row.target_ref and ":" in row.target_ref:
        t_wf, t_act = row.target_ref.split(":", 1)
        wf_name = wf_name or t_wf.strip()
        act_name = act_name or t_act.strip()
    wf_name = wf_name or row.domain.strip()
    act_name = act_name or row.action.strip()

    reg = get_harness_registry()
    wf_spec = reg.workflows.get(wf_name)
    wf_op = reg.workflows.get_op(wf_name, act_name)
    if wf_spec is None or wf_op is None:
        ensure_plugins_bootstrapped()
        wf_spec = reg.workflows.get(wf_name)
        wf_op = reg.workflows.get_op(wf_name, act_name)
    before_payload = _extract_resource_before_payload(before)
    if wf_spec is None or wf_op is None:
        _enforce_undo_policy(principal, runtime, pack, PolicyTarget(name=f"{wf_name}.{act_name}", risk="T1"), payload=before_payload)
        raise HTTPException(409, f"暂不支持撤销工作流操作：{wf_name}.{act_name}")
    _enforce_undo_policy(principal, runtime, pack, (wf_spec, wf_op), payload=before_payload)
    if wf_op.undo is None:
        raise HTTPException(409, f"暂不支持撤销工作流操作：{wf_name}.{act_name}")

    ctx = _build_undo_context(ws, row, principal=principal, runtime=runtime, pack=pack)
    res = await _invoke_op_undo(wf_op.undo, session, ctx, before_payload)
    _merge_client_effects(client_effects, res)


async def undo_config_audit(
    session: AsyncSession,
    ws: Workspace,
    audit_id: int,
    *,
    is_owner: bool = False,
    account_id: int | None = None,
    channel: Channel = "web",
    spend_fuse_tripped: bool = False,
    pack_id: str | None = None,
    pack: PackContract | None = None,
) -> dict[str, Any]:
    row = await session.scalar(
        select(ConfigAuditLog)
        .where(ConfigAuditLog.id == audit_id, ConfigAuditLog.workspace_id == ws.id)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404, "配置变更记录不存在。")
    if row.undone_at is not None:
        return {"ok": True, "already_undone": True, "audit": serialize_audit(row), "client_effects": []}
    if not row.undo_supported:
        raise HTTPException(409, "该配置变更不支持一键撤销。")

    sess_ctx: dict[str, Any] = {}
    if row.session_id is not None:
        srow = await session.get(StudySession, row.session_id)
        if srow is not None and srow.workspace_id == ws.id and isinstance(srow.context, Mapping):
            sess_ctx = dict(srow.context)

    ws_prefs = ws.preferences if isinstance(ws.preferences, Mapping) else {}
    mem_prefs = ws_prefs.get("memory") if isinstance(ws_prefs.get("memory"), Mapping) else {}
    write_mode = (
        "readonly"
        if (sess_ctx.get("write_mode") == "readonly" or sess_ctx.get("session_write_mode") == "readonly")
        else "normal"
    )
    fuse_tripped = bool(spend_fuse_tripped or sess_ctx.get("spend_fuse_tripped") or ws_prefs.get("spend_fuse_tripped"))
    paired_devs = tuple(str(d) for d in (sess_ctx.get("paired_devices") or ()) if d)

    principal = PolicyPrincipal(
        is_owner=bool(is_owner),
        is_demo=bool(getattr(ws, "is_demo", False) or ws.slug == "demo"),
        channel=channel,
        account_id=account_id if account_id is not None else row.actor_account_id,
        workspace_id=ws.id,
    )
    runtime = RuntimeCapabilities(
        paired_devices=paired_devs,
        spend_fuse_tripped=fuse_tripped,
        session_write_mode=write_mode,
        settings_values={
            "memory.edit_approval": str(mem_prefs.get("edit_approval") or "required").strip().lower(),
            "session.write_mode": write_mode,
        },
    )
    from app.ai.packs.overlay import resolve_effective_pack_contract
    from app.domains.authoring.plugin import _hydrate_workspace_overlays

    await _hydrate_workspace_overlays(session, ws.id)
    reg = get_harness_registry()
    packs_reg = getattr(reg, "packs", None)
    eff_pack_id = pack_id or resolve_pack_id_for_workspace(ws, registry=packs_reg)
    resolved_pack = pack if pack is not None else (
        resolve_effective_pack_contract(eff_pack_id, workspace_id=ws.id, registry=packs_reg)
        if (eff_pack_id and packs_reg is not None)
        else None
    )

    before = dict(row.before_json or {})
    client_effects: list[dict[str, Any]] = [{"type": "refresh_context"}]
    undo_kind = before.get("_undo_kind")

    if undo_kind == "setting":
        await _dispatch_setting_undo(
            session, ws, row, before, principal=principal, runtime=runtime, pack=resolved_pack, client_effects=client_effects
        )
    elif undo_kind == "resource_op":
        await _dispatch_resource_op_undo(
            session, ws, row, before, principal=principal, runtime=runtime, pack=resolved_pack, client_effects=client_effects
        )
    elif undo_kind == "workflow_op":
        await _dispatch_workflow_op_undo(
            session, ws, row, before, principal=principal, runtime=runtime, pack=resolved_pack, client_effects=client_effects
        )
    elif undo_kind is None and row.action in _LEGACY_UNDO_HANDLERS:
        _enforce_undo_policy(principal, runtime, resolved_pack, PolicyTarget(name=f"legacy.{row.action}", risk="T1"), payload=before)
        await _LEGACY_UNDO_HANDLERS[row.action](session, ws, row, before)
    else:
        _enforce_undo_policy(principal, runtime, resolved_pack, PolicyTarget(name=row.action or "unknown", risk="T1"))
        raise HTTPException(409, f"暂不支持撤销操作类型：{row.action}")

    row.undone_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(row)
    return {
        "ok": True,
        "already_undone": False,
        "audit": serialize_audit(row),
        "client_effects": client_effects,
    }
