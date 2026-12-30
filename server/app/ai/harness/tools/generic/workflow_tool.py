"""Generic workflow dispatch tool (`run_workflow`) gated by PolicyEngine."""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.policy import PolicyEngine
from app.ai.harness.policy.mode_guard import read_live_session_write_state, strictest_write_mode
from app.ai.harness.registry.settings import describe_type_schema
from app.ai.harness.tools.generic.errors import (
    build_deny_response,
    build_policy_principal,
    build_runtime_capabilities,
    build_secret_form_response,
    contains_raw_secret,
    persist_policy_proposal,
    resolve_harness_registry,
    resolve_pack_contract_for_session,
    summarize_value,
    teaching_error,
    write_config_audit_log,
)
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.ai.harness.tools.validation import extract_validation_fields, format_validation_error_summary


class RunWorkflowArgs(StrictToolArgs):
    workflow: str = Field(min_length=1, max_length=64, description="Registered WorkflowSpec name (e.g. mock, grill, import, exam, case, edge_code, project_deep_dive).")
    action: str = Field(min_length=1, max_length=64, description="Action declared on WorkflowSpec.actions.")
    params: dict[str, Any] = Field(default_factory=dict, description="Typed action parameters matching OpSpec.args_model.")


async def run_workflow_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: RunWorkflowArgs,
) -> dict[str, Any]:
    reg = resolve_harness_registry()
    wf = reg.workflows.get(args.workflow)
    if wf is None:
        return teaching_error(
            "UNKNOWN_WORKFLOW",
            f"未知工作流：{args.workflow!r}",
            expected_schema={"workflow": list(reg.workflows.names()), "action": "string", "params": "object"},
            suggestions=list(reg.workflows.names()),
            extra={"workflow": args.workflow, "action": args.action},
        )

    op = wf.actions.get(args.action)
    if op is None:
        return teaching_error(
            "UNKNOWN_WORKFLOW_ACTION",
            f"工作流 {wf.name!r} 不支持动作 {args.action!r}",
            expected_schema={"workflow": wf.name, "action": list(wf.actions.keys()), "params": "object"},
            suggestions=list(wf.actions.keys()),
            extra={"workflow": wf.name, "action": args.action},
        )

    try:
        parsed_params = op.args_model.model_validate(args.params)
    except ValidationError as exc:
        return teaching_error(
            "INVALID_WORKFLOW_PARAMS",
            f"{wf.name}.{op.name} 参数校验失败：{format_validation_error_summary(exc)}",
            expected_schema=describe_type_schema(op.args_model),
            suggestions=[f"检查 {op.args_model.__name__} 参数字段"],
            extra={
                "workflow": wf.name,
                "action": op.name,
                "validation_fields": extract_validation_fields(exc),
            },
        )

    dumped_params = parsed_params.model_dump(mode="json")
    if not op.secret and contains_raw_secret(dumped_params):
        return teaching_error(
            "RAW_SECRET_REJECTED",
            "检测到明文密钥或 Token，工作流参数严禁携带明文密钥。",
            suggestions=[op.ui_navigate or "/settings"],
        )

    principal = build_policy_principal(ctx)
    runtime = build_runtime_capabilities(ctx)
    live_mode, _ = await read_live_session_write_state(session, ctx.workspace_id, ctx.session_id)
    effective_write_mode = strictest_write_mode(runtime.session_write_mode, live_mode)
    if effective_write_mode != runtime.session_write_mode:
        runtime = replace(
            runtime,
            session_write_mode=effective_write_mode,
            settings_values={**dict(runtime.settings_values or {}), "session.write_mode": effective_write_mode},
        )
    pack = await resolve_pack_contract_for_session(session, ctx, registry=reg)
    decision = PolicyEngine().decide(principal, runtime, pack, (wf, op), payload=dumped_params)

    if decision.kind == "deny":
        return build_deny_response(decision, expected_schema=describe_type_schema(op.args_model))
    if decision.kind == "secret_form":
        return build_secret_form_response(
            decision,
            setting_path=f"{wf.name}.{op.name}",
            default_nav=op.ui_navigate or "/settings",
        )
    if decision.kind in ("hitl", "confirm_phrase"):
        proposal_title = f"{wf.name}.{op.name}"
        proposal_summary = op.description or f"执行工作流 {wf.name}.{op.name}"
        proposal_params = dumped_params
        diff_fields = [
            {"label": k, "before": "—", "after": summarize_value(v)}
            for k, v in list(proposal_params.items())[:6]
        ]
        extra_meta: dict[str, Any] = {"workflow": wf.name, "workflow_action": op.name}
        if op.prepare_proposal is not None:
            prep = await op.prepare_proposal(session, ctx, parsed_params)
            if isinstance(prep, Mapping) and prep.get("ok") is False:
                return teaching_error(
                    str(prep.get("error_code") or "PROPOSAL_REJECTED"),
                    str(prep.get("message") or f"{wf.name}.{op.name} 提案校验未通过。"),
                    expected_schema=describe_type_schema(op.args_model),
                    suggestions=prep.get("suggestions"),
                    extra={k: v for k, v in prep.items() if k not in {"ok", "error_code", "message", "suggestions"}},
                )
            if isinstance(prep, Mapping):
                if isinstance(prep.get("params"), Mapping):
                    proposal_params = op.args_model.model_validate(prep["params"]).model_dump(mode="json")
                if isinstance(prep.get("title"), str) and prep["title"].strip():
                    proposal_title = prep["title"].strip()
                if isinstance(prep.get("summary"), str) and prep["summary"].strip():
                    proposal_summary = prep["summary"].strip()
                if isinstance(prep.get("diff_fields"), list) and prep["diff_fields"]:
                    diff_fields = list(prep["diff_fields"])
                if isinstance(prep.get("extra_meta"), Mapping):
                    extra_meta.update(dict(prep["extra_meta"]))
        return await persist_policy_proposal(
            session,
            ctx=ctx,
            tool_name="run_workflow",
            decision=decision,
            title=proposal_title,
            summary=proposal_summary,
            arguments={"workflow": wf.name, "action": op.name, "params": proposal_params},
            diff_fields=diff_fields,
            required_role=op.required_role,
            extra_meta=extra_meta,
        )

    exec_ctx = ctx
    if wf.name == "voice_mock":
        sanitized_settings = dict(getattr(ctx, "settings_values", None) or {})
        raw_hard = sanitized_settings.get("voice.platform_hard_limit")
        raw_pref = sanitized_settings.get("voice.daily_mock_limit")
        if (
            isinstance(raw_hard, int)
            and not isinstance(raw_hard, bool)
            and raw_hard > 0
            and isinstance(raw_pref, int)
            and not isinstance(raw_pref, bool)
            and raw_pref > raw_hard
        ):
            sanitized_settings["voice.daily_mock_limit"] = raw_hard
            exec_ctx = replace(ctx, settings_values=sanitized_settings)
    raw_res = await op.handler(session, exec_ctx, parsed_params)
    res_dict = dict(raw_res) if isinstance(raw_res, dict) else {"result": raw_res}
    client_effects = (
        [e for e in res_dict.get("client_effects", []) if isinstance(e, dict)]
        if isinstance(res_dict.get("client_effects"), list)
        else []
    )
    if isinstance(res_dict.get("_client_effects"), list):
        client_effects.extend(e for e in res_dict["_client_effects"] if isinstance(e, dict) and e not in client_effects)

    _non_err_false_ok = frozenset({"pending_approval", "queued", "deferred", "degraded_no_llm"})
    raw_ok = bool(res_dict.get("ok", True))
    raw_status = str(res_dict.get("status") or "").strip()
    is_error = raw_status.lower() in ("error", "failed", "evaluation_failed") or (
        not raw_ok and raw_status.lower() not in _non_err_false_ok
    )

    audit_id: int | None = None
    can_undo = op.undo is not None and res_dict.get("undo_supported") is not False
    if op.undo is not None and raw_ok and not is_error:
        before_data = res_dict.get("before") if isinstance(res_dict.get("before"), dict) else dumped_params
        after_data = res_dict.get("after") if isinstance(res_dict.get("after"), dict) else dumped_params
        audit_row = await write_config_audit_log(
            session,
            ctx=ctx,
            domain=wf.name,
            action=f"{wf.name}.{op.name}",
            summary=str(res_dict.get("summary") or op.description or f"{wf.name}.{op.name}"),
            risk_tier=decision.risk_tier,
            target_ref=str(res_dict.get("target_ref") or f"{wf.name}:{op.name}"),
            before={
                "_undo_kind": "workflow_op",
                "_workflow": wf.name,
                "_action": op.name,
                "before": before_data,
            },
            after=after_data,
            undo_supported=can_undo,
        )
        audit_id = audit_row.id

    out_status = (
        "failed"
        if (is_error and raw_status.lower() == "failed")
        else ("error" if is_error else (raw_status or ("ok" if raw_ok else "error")))
    )
    out: dict[str, Any] = {
        "ok": False if is_error else raw_ok,
        "status": out_status,
        "workflow": wf.name,
        "action": op.name,
        **{k: v for k, v in res_dict.items() if k not in ("ok", "status", "_client_effects")},
    }
    if is_error and raw_status and raw_status.lower() not in ("error", "failed") and "detail" not in out:
        out["detail"] = raw_status
    if audit_id is not None:
        out["audit_id"] = audit_id
        out["undo_supported"] = can_undo
    if client_effects:
        out["_client_effects"] = client_effects
    return out


def resolve_effective_side_effect_level(
    tc_name: str,
    tc_arguments: Any,
    spec: AgentToolSpec,
) -> str:
    """Resolve dynamic side-effect level so pure T0 read-only `run_workflow` ops behave as `READ_ONLY`."""
    if tc_name != "run_workflow":
        return spec.side_effect_level
    parsed: Mapping[str, Any] | None = None
    if isinstance(tc_arguments, Mapping):
        parsed = tc_arguments
    elif isinstance(tc_arguments, str):
        try:
            loaded = json.loads(tc_arguments)
            if isinstance(loaded, Mapping):
                parsed = loaded
        except Exception:
            parsed = None
    if parsed is None:
        return spec.side_effect_level
    wf_name = str(parsed.get("workflow") or "").strip()
    action_name = str(parsed.get("action") or "").strip()
    if not wf_name or not action_name:
        return spec.side_effect_level
    try:
        wf = resolve_harness_registry().workflows.get(wf_name)
    except RuntimeError:
        return spec.side_effect_level
    op = wf.actions.get(action_name) if wf is not None else None
    if op is not None and op.readonly and op.risk == "T0" and op.undo is None and not op.secret:
        return "READ_ONLY"
    return spec.side_effect_level


RUN_WORKFLOW_SPEC = AgentToolSpec(
    name="run_workflow",
    description="Start or advance a deterministic domain workflow (mock, grill, import, exam, case, edge_code, project_deep_dive) via PolicyEngine.",
    args_model=RunWorkflowArgs,
    side_effect_level="PROPOSAL_WRITE",
    handler=run_workflow_tool,
    timeout_seconds=165.0,
)
