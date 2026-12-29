"""Generic declarative setting tools (`get_settings`, `propose_settings_patch`) gated by PolicyEngine."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
import json
import types
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import SettingSpec
from app.ai.harness.policy import PolicyEngine
from app.ai.harness.policy.mode_guard import (
    MODE_RELAX_BINDING_KEY,
    build_mode_relax_binding,
    is_write_mode_relaxation,
    make_bound_tool_call_id,
    read_live_session_write_state,
    strictest_write_mode,
)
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
from app.ai.harness.tools.validation import _reject_nonfinite_json_constant, format_validation_error_summary
from app.platform.i18n.core import request_language
from app.platform.security.chat_secret_guard import redact_telemetry_text


class GetSettingsArgs(StrictToolArgs):
    paths: list[str] | None = Field(
        default=None,
        max_length=25,
        description="Optional list of dot-separated setting paths (e.g. ['ui.theme', 'llm_runtime.thinking_mode']).",
    )
    scope: Literal["session", "workspace", "account", "global"] | None = Field(
        default=None,
        description="Optional scope filter: session | workspace | account | global.",
    )


class ProposeSettingsPatchArgs(StrictToolArgs):
    path: str = Field(min_length=1, max_length=120, description="Target SettingSpec dot path.")
    value: Any = Field(
        default=None,
        description="Typed new value for the setting (pass JSON object/array/number/bool/string matching the setting schema; never pass raw secrets).",
    )
    reason: str = Field(default="", max_length=400, description="Brief explanation for the setting change.")


def _annotation_accepts_kind(annotation: Any, target: str) -> bool:
    """Return True if `annotation` (recursing through Union/Annotated) explicitly expects `dict`, `list`, or `bool`."""
    if annotation is Any or annotation is None:
        return False
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        return _annotation_accepts_kind(args[0], target) if args else False
    if origin in (Union, types.UnionType):
        return any(_annotation_accepts_kind(m, target) for m in get_args(annotation) if m is not type(None))
    if target == "dict":
        return origin in (dict, Mapping) or annotation is dict or (isinstance(annotation, type) and issubclass(annotation, BaseModel))
    if target == "list":
        return origin in (list, tuple, Sequence) or annotation in (list, tuple)
    if target == "bool":
        return annotation is bool
    return False


def _decode_json_string_setting_value(spec: SettingSpec, raw_value: Any) -> Any:
    """Decode JSON-stringified object/array/bool values emitted by OpenAI/XML relays only when the schema expects that container/bool."""
    if not isinstance(raw_value, str):
        return raw_value
    stripped = raw_value.strip()
    if not stripped:
        return raw_value
    if stripped.startswith("{") and stripped.endswith("}") and _annotation_accepts_kind(spec.value_model, "dict"):
        try:
            decoded = json.loads(stripped, parse_constant=_reject_nonfinite_json_constant)
            if isinstance(decoded, dict):
                return decoded
        except (json.JSONDecodeError, ValueError):
            return raw_value
    if stripped.startswith("[") and stripped.endswith("]") and _annotation_accepts_kind(spec.value_model, "list"):
        try:
            decoded = json.loads(stripped, parse_constant=_reject_nonfinite_json_constant)
            if isinstance(decoded, list):
                return decoded
        except (json.JSONDecodeError, ValueError):
            return raw_value
    if _annotation_accepts_kind(spec.value_model, "bool") and stripped.lower() in ("true", "false"):
        return stripped.lower() == "true"
    return raw_value


def _validate_and_coerce_setting(spec: SettingSpec, raw_value: Any) -> Any:
    candidate = _decode_json_string_setting_value(spec, raw_value)
    if isinstance(candidate, bool) and not _annotation_accepts_kind(spec.value_model, "bool"):
        raise ValueError(f"Boolean value cannot coerce to {spec.value_model!r}")
    return TypeAdapter(spec.value_model).validate_python(candidate)


async def get_settings_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: GetSettingsArgs,
) -> dict[str, Any]:
    reg = resolve_harness_registry()
    available_paths = list(reg.settings.paths())

    selected: list[SettingSpec] = []
    if args.paths:
        unknown = [p for p in args.paths if reg.settings.get(p) is None]
        if unknown:
            return teaching_error(
                "UNKNOWN_SETTING_PATH",
                f"未知设置项：{', '.join(unknown)}",
                expected_schema={"paths": available_paths, "scope": ["session", "workspace", "account", "global"]},
                suggestions=available_paths,
            )
        for p in args.paths:
            spec = reg.settings.get(p)
            if spec is not None and (args.scope is None or spec.scope == args.scope):
                selected.append(spec)
    else:
        for spec in reg.settings.all():
            if args.scope is None or spec.scope == args.scope:
                selected.append(spec)

    items: list[dict[str, Any]] = []
    for spec in selected:
        if spec.secret:
            items.append(
                {
                    "path": spec.path,
                    "scope": spec.scope,
                    "value": "***REDACTED***",
                    "secret": True,
                    "readonly": spec.readonly,
                    "secret_field": spec.secret_field or spec.path,
                    "ui_navigate": spec.ui_navigate,
                    "description": spec.description,
                }
            )
            continue
        val = await spec.getter(session, ctx)
        if contains_raw_secret(val):
            val = "***REDACTED***"
        item_entry: dict[str, Any] = {
            "path": spec.path,
            "scope": spec.scope,
            "value": val,
            "secret": False,
            "readonly": spec.readonly,
            "risk": spec.risk if isinstance(spec.risk, str) else "dynamic",
            "ui_navigate": spec.ui_navigate,
            "description": spec.description,
        }
        if spec.options_provider is not None:
            try:
                opts = [str(x) for x in await spec.options_provider(session, ctx) if str(x).strip()]
                if opts:
                    item_entry["available_options"] = opts
            except Exception:
                pass
        items.append(item_entry)

    nav_link = next((it.get("ui_navigate") for it in items if it.get("ui_navigate")), None) or "/settings"
    return {
        "ok": True,
        "status": "ok",
        "settings": items,
        "count": len(items),
        "_ui_config_card": {
            "card_kind": "status_card",
            "reason_code": "SETTINGS_READ",
            "message": f"Settings read ({len(items)})." if request_language() == "en" else f"已读取 {len(items)} 项设置。",
            "risk_tier": "T0",
            "approval_channel": "web",
            "scope": args.scope or "all",
            "settings_count": len(items),
            "paths": [it["path"] for it in items],
            "ui_navigate": nav_link,
            "link_to": nav_link,
        },
    }


async def propose_settings_patch_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: ProposeSettingsPatchArgs,
) -> dict[str, Any]:
    reg = resolve_harness_registry()
    spec = reg.settings.get(args.path)
    if spec is None:
        all_paths = list(reg.settings.paths())
        key_low = args.path.strip().lower().replace("_", ".")
        key_tokens = {t for t in key_low.split(".") if t}
        exact_prefix = [p for p in all_paths if key_low in p.lower() or p.lower() in key_low]
        tok_matched = [
            p
            for p in all_paths
            if p not in exact_prefix and bool(key_tokens & set(p.lower().split(".")))
        ]
        ordered_suggestions = exact_prefix + tok_matched + [
            p for p in all_paths if p not in exact_prefix and p not in tok_matched
        ]
        candidate_specs: list[dict[str, Any]] = []
        for p in ordered_suggestions[:3]:
            cand = reg.settings.get(p)
            if cand is not None:
                candidate_specs.append(
                    {
                        "path": cand.path,
                        "description": cand.description,
                        "expected_schema": describe_type_schema(cand.value_model),
                    }
                )
        return teaching_error(
            "UNKNOWN_SETTING_PATH",
            f"未知设置项：{args.path!r}。请直接使用完整顶级 SettingSpec.path（切勿把 JSON 子字段拼进 path）。",
            expected_schema={"path": "dot.separated.setting", "value": "typed value", "candidate_specs": candidate_specs},
            suggestions=ordered_suggestions,
        )

    principal = build_policy_principal(ctx)
    runtime = build_runtime_capabilities(ctx)
    pack = await resolve_pack_contract_for_session(session, ctx)
    engine = PolicyEngine()

    if spec.secret:
        decision = engine.decide(principal, runtime, pack, spec, payload={"value": None})
        if decision.kind == "deny":
            return build_deny_response(decision)
        return build_secret_form_response(decision, setting_path=spec.path, default_nav=spec.ui_navigate or "/settings")

    decoded_candidate = _decode_json_string_setting_value(spec, args.value)
    if contains_raw_secret(args.value) or contains_raw_secret(decoded_candidate):
        return teaching_error(
            "RAW_SECRET_REJECTED",
            "检测到明文密钥或 Token，严禁在对话或普通设置中存储，请通过安全掩码表单提交并轮换泄露密钥。",
            ui_navigate=spec.ui_navigate or "/settings",
            suggestions=[spec.ui_navigate or "/settings"],
        )

    if spec.readonly:
        decision = engine.decide(principal, runtime, pack, spec, payload={"value": args.value})
        return build_deny_response(decision, expected_schema=describe_type_schema(spec.value_model))

    try:
        coerced_val = _validate_and_coerce_setting(spec, decoded_candidate)
    except (ValidationError, ValueError, TypeError) as exc:
        if principal.is_demo:
            decision = engine.decide(principal, runtime, pack, spec, payload={"value": None})
            return build_deny_response(decision)
        err_detail = (
            format_validation_error_summary(exc)
            if isinstance(exc, ValidationError)
            else redact_telemetry_text(str(exc), max_len=240)
        )
        return teaching_error(
            "INVALID_SETTING_VALUE",
            f"设置 {spec.path!r} 的参数值校验失败：{err_detail}",
            expected_schema=describe_type_schema(spec.value_model),
            suggestions=[f"请先调用 describe_capabilities(scope='settings', query={spec.path!r}) 查看类型约束"],
        )

    check_val = coerced_val.model_dump(mode="json") if isinstance(coerced_val, BaseModel) else coerced_val
    if contains_raw_secret(check_val):
        return teaching_error(
            "RAW_SECRET_REJECTED",
            "检测到明文密钥或 Token，严禁在对话或普通设置中存储，请通过安全掩码表单提交并轮换泄露密钥。",
            ui_navigate=spec.ui_navigate or "/settings",
            suggestions=[spec.ui_navigate or "/settings"],
        )

    live_mode, live_version = await read_live_session_write_state(session, ctx.workspace_id, ctx.session_id)
    effective_write_mode = strictest_write_mode(runtime.session_write_mode, live_mode)
    if effective_write_mode != runtime.session_write_mode:
        runtime = replace(
            runtime,
            session_write_mode=effective_write_mode,
            settings_values={**dict(runtime.settings_values or {}), "session.write_mode": effective_write_mode},
        )

    decision = engine.decide(principal, runtime, pack, spec, payload={"value": coerced_val})
    if decision.kind == "deny":
        return build_deny_response(decision, expected_schema=describe_type_schema(spec.value_model))
    if decision.kind == "secret_form":
        return build_secret_form_response(decision, setting_path=spec.path, default_nav=spec.ui_navigate or "/settings")

    before_val = await spec.getter(session, ctx)

    if decision.kind in ("hitl", "confirm_phrase"):
        diff_fields = [
            {
                "label": spec.description or spec.path,
                "before": summarize_value(before_val),
                "after": summarize_value(coerced_val),
            }
        ]
        domain = spec.path.split(".", 1)[0]
        proposal_ctx = ctx
        proposal_args: dict[str, Any] = {"path": spec.path, "value": coerced_val, "reason": args.reason}
        extra_meta: dict[str, Any] = {"setting_path": spec.path, "domain": domain}
        relax_binding: dict[str, Any] | None = None
        effective_prior = (
            strictest_write_mode(effective_write_mode, before_val)
            if spec.path == "session.write_mode"
            else before_val
        )
        if spec.path == "session.write_mode" and is_write_mode_relaxation(effective_prior, coerced_val):
            relax_binding = build_mode_relax_binding(
                workspace_id=ctx.workspace_id,
                session_id=ctx.session_id,
                actor_account_id=ctx.account_id,
                actor_is_owner=bool(ctx.is_owner),
                prior_mode=str(effective_prior),
                target_mode=str(coerced_val),
                resource_version=live_version,
            )
            proposal_ctx = replace(
                ctx,
                tool_call_id=make_bound_tool_call_id(ctx.tool_call_id, relax_binding["single_use_nonce"]),
            )
            proposal_args.update(
                prior_mode=relax_binding["prior_mode"],
                resource_version=relax_binding["resource_version"],
            )
            extra_meta.update(
                {
                    MODE_RELAX_BINDING_KEY: relax_binding,
                    "prior_mode": relax_binding["prior_mode"],
                    "resource_version": relax_binding["resource_version"],
                    "expires_at": relax_binding["expires_at"],
                }
            )
        res_prop = await persist_policy_proposal(
            session,
            ctx=proposal_ctx,
            tool_name="propose_settings_patch",
            decision=decision,
            title=f"修改设置：{spec.path}",
            summary=args.reason or f"将 {spec.path} 修改为 {summarize_value(coerced_val)}",
            arguments=proposal_args,
            diff_fields=diff_fields,
            required_role=spec.required_role,
            extra_meta=extra_meta,
        )
        if relax_binding is not None and res_prop.get("current_status") == "PENDING_APPROVAL":
            res_prop["prior_mode"] = relax_binding["prior_mode"]
            res_prop["resource_version"] = relax_binding["resource_version"]
            res_prop["expires_at"] = relax_binding["expires_at"]
            res_prop["confirmation_binding"] = relax_binding
            blk = res_prop.get("_ui_proposal_block")
            if isinstance(blk, dict):
                blk["prior_mode"] = relax_binding["prior_mode"]
                blk["resource_version"] = relax_binding["resource_version"]
                blk["expires_at"] = relax_binding["expires_at"]
        return res_prop

    assert spec.setter is not None
    setter_res = await spec.setter(session, ctx, coerced_val)
    if isinstance(setter_res, dict) and (
        setter_res.get("ok") is False
        or str(setter_res.get("status") or "").strip().lower() in ("error", "failed")
    ):
        return {
            **dict(setter_res),
            "ok": False,
            "status": "error",
            "path": spec.path,
        }
    actual_before = setter_res.get("before", before_val) if isinstance(setter_res, dict) else before_val
    actual_after = (
        setter_res.get("after", setter_res.get("value", coerced_val))
        if isinstance(setter_res, dict)
        else coerced_val
    )
    summary_text = (
        str(setter_res.get("summary"))
        if isinstance(setter_res, dict) and setter_res.get("summary")
        else f"已更新设置 {spec.path}：{summarize_value(actual_before)} → {summarize_value(actual_after)}"
    )
    client_effects = (
        [e for e in setter_res.get("client_effects", []) if isinstance(e, dict)]
        if isinstance(setter_res, dict) and isinstance(setter_res.get("client_effects"), list)
        else []
    )
    if not client_effects and spec.client_effect:
        client_effects = [{"type": spec.client_effect, "value": actual_after}]

    domain = spec.path.split(".", 1)[0]
    audit_row = await write_config_audit_log(
        session,
        ctx=ctx,
        domain=domain,
        action="propose_settings_patch",
        summary=summary_text,
        risk_tier=decision.risk_tier,
        target_ref=spec.path,
        before={
            "_undo_kind": "setting",
            "_setting_path": spec.path,
            "path": spec.path,
            "value": actual_before,
        },
        after={"path": spec.path, "value": actual_after},
        setting_result=setter_res,
        undo_supported=True,
    )

    card = {
        **decision.to_card_payload(),
        "card_kind": "receipt",
        "audit_id": audit_row.id,
        "undo_supported": True,
        "setting_path": spec.path,
        "before_summary": summarize_value(actual_before),
        "after_summary": summarize_value(actual_after),
        "message": summary_text,
        "reason_code": decision.reason_code,
        "risk_tier": decision.risk_tier,
        "approval_channel": "web",
    }
    out_payload: dict[str, Any] = {
        "ok": True,
        "status": "applied",
        "path": spec.path,
        "before": actual_before,
        "after": actual_after,
        "audit_id": audit_row.id,
        "undo_supported": True,
        "summary": summary_text,
        "response_guidance": (
            "Confirm the saved preference briefly in the user's language using the summary. "
            "Keep field names, enum values and audit identifiers internal unless asked. "
            "Saving a preference does not verify provider behavior or enable one-turn overrides."
        ),
        "_ui_config_card": card,
        "_client_effects": client_effects,
    }
    if isinstance(setter_res, dict):
        for extra_k in (
            "policy",
            "platform_hard_limit",
            "personal_limit",
            "effective_limit",
            "clamped_by_platform",
            "byok_active",
            "limit_source",
            "resource_version",
        ):
            if extra_k in setter_res:
                out_payload[extra_k] = setter_res[extra_k]
    return out_payload


GET_SETTINGS_SPEC = AgentToolSpec(
    name="get_settings",
    description="Read current values of workspace, session, account, or global settings (secrets always masked).",
    args_model=GetSettingsArgs,
    side_effect_level="READ_ONLY",
    handler=get_settings_tool,
)

PROPOSE_SETTINGS_PATCH_SPEC = AgentToolSpec(
    name="propose_settings_patch",
    description="Change or propose changing a setting through PolicyEngine (T1 immediate with undo receipt, T2/T3 HITL approval, secrets via masked form).",
    args_model=ProposeSettingsPatchArgs,
    side_effect_level="PROPOSAL_WRITE",
    handler=propose_settings_patch_tool,
)
