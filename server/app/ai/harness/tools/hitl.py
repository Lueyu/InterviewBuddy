"""Tier-1/T2/T3 人机协同（HITL）写提案幂等持久化、Web 通道守卫与策略再评估执行引擎（W2-B）。"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PackContract, PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.harness.policy.mode_guard import read_live_session_write_state, strictest_write_mode
from app.ai.harness.tools.generic.errors import (
    resolve_harness_registry,
    resolve_pack_contract_for_session,
    summarize_value,
    write_config_audit_log,
)
from app.ai.packs import resolve_pack_id_for_workspace
from app.ai.harness.tools.registry import AgentToolContext, ensure_default_tools_bootstrapped
from app.models import ToolInvocation, Workspace
from app.platform.runtime.capabilities import resolve_runtime_capabilities

HitlCommitter = Callable[[AsyncSession, ToolInvocation, datetime], Awaitable[dict[str, Any]]]
WorkspacePackResolver = Callable[[int, str], PackContract | None]
_HITL_COMMITTERS: dict[str, HitlCommitter] = {}
_WORKSPACE_PACK_RESOLVER: WorkspacePackResolver | None = None

_GENERIC_PROPOSAL_TOOLS = frozenset({"propose_settings_patch", "propose_resource_change", "run_workflow"})
_NON_ERR_FALSE_OK = frozenset({"pending_approval", "queued", "deferred", "degraded_no_llm"})
_TRANSIENT_OFFLINE_CODES = frozenset({"DEVICE_OFFLINE", "DEVICE_REQUIRED"})
_STATUS_FAILED = "FAILED"


def _is_commit_failure(res: Any) -> bool:
    st = str(res.get("status") or "").strip().lower() if isinstance(res, Mapping) else ""
    return isinstance(res, Mapping) and (st in ("error", "failed", "evaluation_failed") or (res.get("ok") is False and st not in _NON_ERR_FALSE_OK))


def register_hitl_committer(tool_name: str, committer: HitlCommitter) -> None:
    _HITL_COMMITTERS[tool_name] = committer


def register_workspace_pack_resolver(resolver: WorkspacePackResolver) -> None:
    """Register workspace-scoped PackContract resolver without importing domains."""
    global _WORKSPACE_PACK_RESOLVER
    _WORKSPACE_PACK_RESOLVER = resolver


def serialize_invocation(row: ToolInvocation) -> dict[str, Any]:
    summary = dict(row.summary_json or {})
    result_obj = row.result_json if isinstance(row.result_json, dict) else None
    out: dict[str, Any] = {
        "invocation_id": row.id,
        "workspace_id": row.workspace_id,
        "session_id": row.session_id,
        "message_id": row.message_id,
        "tool_call_id": row.tool_call_id,
        "tool_name": row.tool_name,
        "side_effect_level": row.side_effect_level,
        "idempotency_key": row.idempotency_key,
        "status": row.status,
        "title": summary.get("title", row.tool_name),
        "summary": summary.get("summary", ""),
        "preview_fields": summary.get("preview_fields", []),
        "arguments": row.arguments_json or {},
        "result": row.result_json,
        "reject_reason": row.reject_reason,
        "revision": row.revision,
        "approval_channel": "web",
        "can_approve": row.status == ToolInvocation.STATUS_PENDING,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        "executed_at": row.executed_at.isoformat() if row.executed_at else None,
        "rejected_at": row.rejected_at.isoformat() if row.rejected_at else None,
    }
    for key in ("risk_tier", "required_role", "confirm_phrase", "reason_code", "ui_navigate", "file_path"):
        if summary.get(key):
            out[key] = summary[key]
    if isinstance(summary.get("diff_fields"), list):
        out["diff_fields"] = summary["diff_fields"]
    if isinstance(summary.get("file_diff"), dict):
        out["file_diff"] = summary["file_diff"]
    if result_obj:
        if result_obj.get("audit_id") is not None:
            out["audit_id"] = result_obj["audit_id"]
        if isinstance(result_obj.get("client_effects"), list):
            out["client_effects"] = result_obj["client_effects"]
        if "file_path" not in out and result_obj.get("file_path"):
            out["file_path"] = result_obj["file_path"]
        if "file_diff" not in out and isinstance(result_obj.get("file_diff"), dict):
            out["file_diff"] = result_obj["file_diff"]
        if "diff_fields" not in out and isinstance(result_obj.get("diff_fields"), list):
            out["diff_fields"] = result_obj["diff_fields"]
    return out


async def _persist_proposal_idempotent(
    session: AsyncSession,
    *,
    ctx: AgentToolContext,
    tool_name: str,
    idem_key: str,
    args_dict: dict[str, Any],
    summary_meta: dict[str, Any],
) -> dict[str, Any]:
    stmt = (
        pg_insert(ToolInvocation)
        .values(
            workspace_id=ctx.workspace_id,
            session_id=ctx.session_id,
            message_id=ctx.message_id,
            tool_call_id=ctx.tool_call_id or "",
            tool_name=tool_name,
            side_effect_level="PROPOSAL_WRITE",
            idempotency_key=idem_key,
            status=ToolInvocation.STATUS_PENDING,
            arguments_json=args_dict,
            summary_json=summary_meta,
            revision=1,
        )
        .on_conflict_do_nothing(constraint="uq_tool_invocations_ws_idem")
    )
    await session.execute(stmt)
    await session.flush()

    inv = await session.scalar(
        select(ToolInvocation).where(
            ToolInvocation.workspace_id == ctx.workspace_id,
            ToolInvocation.idempotency_key == idem_key,
        )
    )
    assert inv is not None
    ui_card = serialize_invocation(inv)
    ui_card["type"] = "tool_proposal"
    return {
        "ok": True,
        "status": "pending_approval",
        "invocation_id": inv.id,
        "tool_name": tool_name,
        "side_effect_level": "PROPOSAL_WRITE",
        "idempotency_key": idem_key,
        "current_status": inv.status,
        "governance_notice": (
            "Proposal persisted as PENDING_APPROVAL. Do NOT state that the item has already been saved; "
            "inform the user they can review and click Approve on the confirmation card."
        ),
        "_ui_proposal_block": ui_card,
    }


def _collect_effects(res: Any, default_effect: str | None) -> list[dict[str, Any]]:
    effects: list[dict[str, Any]] = []
    if isinstance(res, Mapping) and isinstance(res.get("client_effects"), list):
        effects.extend(dict(item) for item in res["client_effects"] if isinstance(item, Mapping))
    if default_effect and not any(e.get("type") == default_effect for e in effects):
        effects.append({"type": default_effect})
    return effects


def _coerce_setting(value_model: Any, value: Any) -> Any:
    if isinstance(value, bool) and value_model is not bool:
        raise ValueError(f"Boolean value cannot coerce to {value_model!r}")
    if value_model is Any:
        return value
    return TypeAdapter(value_model).validate_python(value)


async def _commit_generic_invocation(
    session: AsyncSession,
    inv: ToolInvocation,
    *,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    pack: PackContract | None,
    confirm_text: str | None,
) -> dict[str, Any]:
    reg = resolve_harness_registry()
    args = dict(inv.arguments_json or {})
    summary = dict(inv.summary_json or {})
    tool_ctx = AgentToolContext(
        workspace_id=inv.workspace_id,
        session_id=inv.session_id,
        message_id=inv.message_id,
        tool_call_id=inv.tool_call_id,
        is_owner=principal.is_owner,
        account_id=principal.account_id,
        account_tier=principal.account_tier,
        auth_method=principal.auth_method,
        channel=principal.channel,
        is_demo=principal.is_demo,
        paired_devices=runtime.paired_devices,
        online_devices=runtime.online_devices,
        device_capabilities=runtime.device_capabilities,
        session_write_mode=runtime.session_write_mode,
        spend_fuse_tripped=runtime.spend_fuse_tripped,
        pack_id=pack.id if pack else None,
        pack_contract=pack,
    )
    engine = PolicyEngine()

    if inv.tool_name == "propose_settings_patch":
        path = str(args.get("path") or summary.get("setting_path") or "").strip()
        spec = reg.settings.get(path)
        if spec is None:
            raise HTTPException(status_code=400, detail={"code": "UNKNOWN_SETTING_PATH", "message": f"Unknown setting: {path}"})
        try:
            coerced = _coerce_setting(spec.value_model, args.get("value"))
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Invalid setting value for {path}: {exc}") from exc
        decision = engine.decide(principal, runtime, pack, spec, payload={"value": coerced})
        _enforce_approval_decision(decision, confirm_text, summary)
        if spec.setter is None:
            raise HTTPException(status_code=403, detail={"code": "READONLY_FIELD", "message": f"Setting {path} is read-only."})
        before_val = await spec.getter(session, tool_ctx) if spec.getter else None
        try:
            res = await spec.setter(session, tool_ctx, coerced)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if _is_commit_failure(res):
            return dict(res) if isinstance(res, Mapping) else {"ok": False, "status": "error"}
        if isinstance(res, Mapping) and "before" in res:
            before_val = res["before"]
        after_val = res.get("after", res.get("value", coerced)) if isinstance(res, Mapping) else coerced
        effects = _collect_effects(res, spec.client_effect)
        audit = await write_config_audit_log(
            session, ctx=tool_ctx, domain=spec.scope or "settings", action=f"setting.set:{spec.path}",
            summary=str(res.get("summary") if isinstance(res, Mapping) and res.get("summary") else f"{spec.path} -> {summarize_value(after_val)}"),
            risk_tier=decision.risk_tier, target_ref=spec.path,
            before={"_undo_kind": "setting", "_setting_path": spec.path, "path": spec.path, "value": before_val},
            after={"path": spec.path, "value": after_val}, setting_result=res, undo_supported=True,
        )
        return {
            "ok": True, "audit_id": audit.id, "undo_supported": True, "setting_path": spec.path,
            "before_summary": summarize_value(before_val), "after_summary": summarize_value(after_val),
            "client_effects": effects,
        }

    if inv.tool_name == "propose_resource_change":
        kind = str(args.get("kind") or "").strip()
        op = str(args.get("op") or "").strip()
        params = dict(args.get("params") or {})
        res_kind = reg.resources.get(kind)
        if res_kind is None or op not in res_kind.ops:
            raise HTTPException(status_code=400, detail={"code": "UNKNOWN_RESOURCE_OP", "message": f"Unknown {kind}.{op}"})
        op_spec = res_kind.ops[op]
        try:
            parsed = op_spec.args_model.model_validate(params)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=f"Invalid params for {kind}.{op}: {exc}") from exc
        decision = engine.decide(principal, runtime, pack, (res_kind, op_spec), payload=params)
        _enforce_approval_decision(decision, confirm_text, summary)
        try:
            res = await op_spec.handler(session, tool_ctx, parsed)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail={"code": "FORBIDDEN", "message": str(exc)}) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        effects = _collect_effects(res, getattr(op_spec, "client_effect", None))
        audit_id: int | None = None
        res_not_ok = _is_commit_failure(res) or (isinstance(res, Mapping) and res.get("ok") is False)
        can_undo = op_spec.undo is not None and not res_not_ok and not (isinstance(res, Mapping) and res.get("undo_supported") is False)
        if op_spec.undo is not None and not res_not_ok:
            before_snap = dict(res.get("before") or {}) if isinstance(res, Mapping) else {}
            after_snap = dict(res.get("after") or {}) if isinstance(res, Mapping) else {}
            target_ref = str(res.get("target_ref") or f"{res_kind.kind}:{op_spec.name}") if isinstance(res, Mapping) else res_kind.kind
            audit = await write_config_audit_log(
                session, ctx=tool_ctx, domain=res_kind.kind, action=f"resource.{res_kind.kind}.{op_spec.name}",
                summary=str(res.get("summary") if isinstance(res, Mapping) and res.get("summary") else f"{res_kind.kind}.{op_spec.name}"),
                risk_tier=decision.risk_tier, target_ref=target_ref,
                before={"_undo_kind": "resource_op", "_resource_kind": res_kind.kind, "_undo_op": op_spec.name, "op": op_spec.name, "before": before_snap},
                after={"op": op_spec.name, "after": after_snap}, undo_supported=can_undo,
            )
            audit_id = audit.id
        out = dict(res) if isinstance(res, Mapping) else {"ok": True, "result": res}
        out["client_effects"] = effects
        if audit_id is not None:
            out["audit_id"] = audit_id
            out["undo_supported"] = can_undo
        return out

    wf_name = str(args.get("workflow") or "").strip()
    action = str(args.get("action") or "").strip()
    params = dict(args.get("params") or {})
    wf_spec = reg.workflows.get(wf_name)
    if wf_spec is None or action not in wf_spec.actions:
        raise HTTPException(status_code=400, detail={"code": "UNKNOWN_WORKFLOW_ACTION", "message": f"Unknown {wf_name}.{action}"})
    op_spec = wf_spec.actions[action]
    try:
        parsed = op_spec.args_model(**params)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid workflow params: {exc}") from exc
    decision = engine.decide(principal, runtime, pack, (wf_spec, op_spec), payload=params)
    _enforce_approval_decision(decision, confirm_text, summary)
    try:
        res = await op_spec.handler(session, tool_ctx, parsed)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail={"code": "FORBIDDEN", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    effects = _collect_effects(res, getattr(op_spec, "client_effect", None))
    audit_id: int | None = None
    res_not_ok = _is_commit_failure(res) or (isinstance(res, Mapping) and res.get("ok") is False)
    can_undo = op_spec.undo is not None and (not isinstance(res, Mapping) or res.get("undo_supported") is not False)
    if op_spec.undo is not None and not res_not_ok:
        before_snap = dict(res.get("before") or {}) if isinstance(res, Mapping) else {}
        after_snap = dict(res.get("after") or {}) if isinstance(res, Mapping) else {}
        audit = await write_config_audit_log(
            session, ctx=tool_ctx, domain=wf_spec.name, action=f"{wf_spec.name}.{op_spec.name}",
            summary=str(res.get("summary") if isinstance(res, Mapping) and res.get("summary") else f"{wf_spec.name}.{op_spec.name}"),
            risk_tier=decision.risk_tier,
            target_ref=str(res.get("target_ref") or f"{wf_spec.name}:{op_spec.name}") if isinstance(res, Mapping) else f"{wf_spec.name}:{op_spec.name}",
            before={"_undo_kind": "workflow_op", "_workflow": wf_spec.name, "_action": op_spec.name, "before": before_snap},
            after=after_snap, undo_supported=can_undo,
        )
        audit_id = audit.id
    out = dict(res) if isinstance(res, Mapping) else {"ok": True, "result": res}
    out["client_effects"] = effects
    if audit_id is not None:
        out["audit_id"] = audit_id
        out["undo_supported"] = can_undo
    return out


def _enforce_approval_decision(decision: Any, confirm_text: str | None, summary: dict[str, Any]) -> None:
    if decision.kind == "deny":
        raise HTTPException(403, detail={"code": decision.reason_code or "POLICY_DENIED", "message": decision.message, "ui_navigate": decision.ui_navigate})
    if decision.kind == "secret_form":
        raise HTTPException(403, detail={"code": "SECRET_FORM_REQUIRED", "message": decision.message, "ui_navigate": decision.ui_navigate})
    phrase = str(decision.confirm_phrase or summary.get("confirm_phrase") or "").strip()
    if (decision.kind == "confirm_phrase" or phrase) and phrase and (confirm_text or "").strip() != phrase:
        raise HTTPException(422, detail=f"高危操作需精确输入确认口令「{phrase}」后才可执行。")


async def approve_tool_invocation(
    session: AsyncSession,
    workspace_id: int,
    invocation_id: int,
    *,
    expected_revision: int | None = None,
    is_owner: bool | None = None,
    confirm_text: str | None = None,
    channel: str = "web",
    is_demo: bool = False,
    session_write_mode: str = "normal",
    spend_fuse_tripped: bool = False,
    account_id: int | None = None,
    account_tier: str = "standard",
    auth_method: str = "pat",
    pack_id: str | None = None,
) -> dict[str, Any]:
    """Atomically approve and execute a pending HITL `ToolInvocation` on Web channel only."""
    normalized_channel = (channel or "").strip().lower()
    if normalized_channel != "web":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "APPROVAL_CHANNEL_FORBIDDEN",
                "message": "Write proposals can only be approved on the authenticated web UI.",
            },
        )

    ensure_default_tools_bootstrapped()
    ws = await session.get(Workspace, workspace_id, with_for_update=True)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    inv = await session.scalar(
        select(ToolInvocation)
        .where(ToolInvocation.id == invocation_id, ToolInvocation.workspace_id == workspace_id)
        .with_for_update()
    )
    if inv is None:
        raise HTTPException(status_code=404, detail="Tool invocation not found.")
    if inv.status == ToolInvocation.STATUS_EXECUTED:
        return {**serialize_invocation(inv), "already_executed": True}
    if inv.status == ToolInvocation.STATUS_REJECTED:
        raise HTTPException(status_code=409, detail="Proposal has already been rejected.")
    if inv.status == _STATUS_FAILED:
        raise HTTPException(status_code=409, detail="Proposal execution previously failed.")
    if expected_revision is not None and inv.revision != expected_revision:
        raise HTTPException(status_code=409, detail="Proposal revision conflict; refresh and retry.")

    summary = dict(inv.summary_json or {})
    live_mode, _ = await read_live_session_write_state(session, workspace_id, inv.session_id)
    effective_write_mode = strictest_write_mode(session_write_mode, live_mode)

    mem_approval = "required"
    if isinstance(ws.preferences, Mapping):
        mem_pref = ws.preferences.get("memory")
        if isinstance(mem_pref, Mapping) and mem_pref.get("edit_approval"):
            mem_approval = str(mem_pref["edit_approval"]).strip().lower()

    effective_owner = bool(is_owner)
    principal = PolicyPrincipal(
        account_id=account_id,
        workspace_id=workspace_id,
        is_owner=effective_owner,
        is_demo=bool(is_demo or getattr(ws, "is_demo", False)),
        channel="web",
        auth_method=auth_method,
        account_tier=account_tier,
    )
    live_rt = await resolve_runtime_capabilities(
        session, workspace_id=workspace_id, account_id=account_id, is_demo=principal.is_demo,
        session_write_mode=effective_write_mode,
    )
    runtime = RuntimeCapabilities(
        paired_devices=live_rt.paired_devices, online_devices=live_rt.online_devices,
        device_capabilities=live_rt.device_capabilities,
        session_write_mode=effective_write_mode,
        spend_fuse_tripped=bool(spend_fuse_tripped or live_rt.spend_fuse_tripped),
        web_search_enabled=live_rt.web_search_enabled,
        settings_values={"memory.edit_approval": mem_approval, "session.write_mode": effective_write_mode},
    )
    from app.ai.packs.overlay import resolve_effective_pack_contract

    reg = resolve_harness_registry()
    packs_reg = getattr(reg, "packs", None)
    effective_pack_id = pack_id or resolve_pack_id_for_workspace(ws, registry=packs_reg)
    pack = (
        resolve_effective_pack_contract(effective_pack_id, workspace_id=workspace_id, registry=packs_reg)
        if (effective_pack_id and packs_reg is not None)
        else None
    )
    if pack is None and effective_pack_id and _WORKSPACE_PACK_RESOLVER is not None:
        pack = _WORKSPACE_PACK_RESOLVER(workspace_id, str(effective_pack_id))
    if pack is None and effective_pack_id and packs_reg is not None:
        pack = packs_reg.get(effective_pack_id)
    if pack is None:
        pack = await resolve_pack_contract_for_session(
            session,
            AgentToolContext(workspace_id=workspace_id, pack_id=effective_pack_id),
            registry=reg,
        )

    sp = await session.begin_nested()
    try:
        if inv.tool_name in _GENERIC_PROPOSAL_TOOLS:
            committed_result = await _commit_generic_invocation(session, inv, principal=principal, runtime=runtime, pack=pack, confirm_text=confirm_text)
        else:
            if principal.is_demo:
                raise HTTPException(403, detail={"code": "DEMO_READ_ONLY", "message": "Demo mode is read-only."})
            if runtime.session_write_mode == "readonly":
                raise HTTPException(403, detail={"code": "SESSION_READONLY", "message": "Session is read-only."})
            if summary.get("required_role") == "owner" and not effective_owner:
                raise HTTPException(403, detail="该配置变更仅限系统管理员（Owner）批准执行。")
            confirm_phrase = str(summary.get("confirm_phrase") or "").strip()
            if confirm_phrase and (confirm_text or "").strip() != confirm_phrase:
                raise HTTPException(422, detail=f"高危操作需精确输入确认口令「{confirm_phrase}」后才可执行。")
            if inv.tool_name == "sandbox_run":
                sbx_args = dict(inv.arguments_json or {})
                sbx_decision = PolicyEngine().decide(
                    principal, runtime, pack,
                    PolicyTarget(
                        name="sandbox_run", risk="T2",
                        required_pack_capability="sandbox",
                        required_device_capability="docker", ui_navigate="/settings?tab=devices",
                    ),
                    payload=sbx_args,
                )
                allow_transient_offline = (
                    sbx_decision.kind == "deny"
                    and sbx_decision.reason_code == "DEVICE_OFFLINE"
                    and "docker" in runtime.device_capabilities
                )
                if not allow_transient_offline:
                    _enforce_approval_decision(sbx_decision, confirm_text, summary)
            committer = _HITL_COMMITTERS.get(inv.tool_name)
            if committer is None:
                raise HTTPException(400, detail=f"Unsupported proposal tool: {inv.tool_name}")
            committed_result = await committer(session, inv, datetime.now(timezone.utc))
    except BaseException:
        if sp.is_active:
            await sp.rollback()
        raise
    now = datetime.now(timezone.utc)
    failed = _is_commit_failure(committed_result)
    if sp.is_active:
        await (sp.rollback() if failed else sp.commit())
    err_code = str(committed_result.get("error_code") or "").strip() if isinstance(committed_result, Mapping) else ""
    next_status = (ToolInvocation.STATUS_PENDING if err_code in _TRANSIENT_OFFLINE_CODES else _STATUS_FAILED) if failed else ToolInvocation.STATUS_EXECUTED
    if await session.scalar(select(Workspace.id).where(Workspace.id == workspace_id)) is None:
        snap = serialize_invocation(inv)
        snap.update(status=next_status, result=committed_result, result_json=committed_result,
                    approved_at=None if next_status == ToolInvocation.STATUS_PENDING else now.isoformat(),
                    executed_at=now.isoformat() if next_status == ToolInvocation.STATUS_EXECUTED else None,
                    revision=(inv.revision or 1) + 1)
        session.expunge(inv)
        await session.commit()
        return {**snap, "already_executed": False}
    inv.status, inv.result_json = next_status, committed_result
    if next_status != ToolInvocation.STATUS_PENDING:
        inv.approved_at = now
    if next_status == ToolInvocation.STATUS_EXECUTED:
        inv.executed_at = now
    inv.revision = (inv.revision or 1) + 1
    await session.commit()
    await session.refresh(inv)
    return {**serialize_invocation(inv), "already_executed": False}


async def reject_tool_invocation(
    session: AsyncSession, workspace_id: int, invocation_id: int, *,
    reason: str | None = None, expected_revision: int | None = None,
) -> dict[str, Any]:
    """Atomically reject a pending Tier-1/T2/T3 `ToolInvocation`."""
    await session.execute(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())
    inv = await session.scalar(
        select(ToolInvocation).where(ToolInvocation.id == invocation_id, ToolInvocation.workspace_id == workspace_id).with_for_update()
    )
    if inv is None:
        raise HTTPException(404, "Tool invocation not found")
    if inv.status == ToolInvocation.STATUS_REJECTED:
        return {**serialize_invocation(inv), "already_rejected": True}
    if inv.status in (ToolInvocation.STATUS_EXECUTED, _STATUS_FAILED):
        raise HTTPException(409, "Completed or failed tool proposal cannot be rejected")
    if expected_revision is not None and inv.revision != expected_revision:
        raise HTTPException(409, f"Revision conflict: expected {expected_revision}, got {inv.revision}")
    inv.status, inv.rejected_at = ToolInvocation.STATUS_REJECTED, datetime.now(timezone.utc)
    inv.reject_reason = (reason or "").strip()[:300] or None
    inv.revision = int(inv.revision or 1) + 1
    await session.commit()
    return {**serialize_invocation(inv), "already_rejected": False}
