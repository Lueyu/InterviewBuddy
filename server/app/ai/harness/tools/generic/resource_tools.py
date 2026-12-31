"""Generic resource tools (`query_resources`, `get_resource`, `propose_resource_change`)."""
from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from pydantic import Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PackContract, ResourceKind
from app.ai.harness.policy import PolicyEngine, PolicyTarget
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
    resolve_pack_contract,
    resolve_pack_contract_for_session,
    summarize_value,
    teaching_error,
    write_config_audit_log,
)
from app.ai.harness.tools.registry import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.ai.harness.tools.validation import extract_validation_fields, format_validation_error_summary

ResourceProposalPreparer = Callable[
    [AsyncSession, AgentToolContext, str, dict[str, Any]],
    Awaitable[dict[str, Any] | None],
]
WorkspacePackResolver = Callable[[int, str], PackContract | None]

_RESOURCE_PROPOSAL_PREPARERS: dict[str, ResourceProposalPreparer] = {}
_WORKSPACE_PACK_RESOLVER: WorkspacePackResolver | None = None


def register_resource_proposal_preparer(kind: str, preparer: ResourceProposalPreparer) -> None:
    """Register domain-layer pre-proposal validator and diff-preview builder for a ResourceKind."""
    _RESOURCE_PROPOSAL_PREPARERS[kind] = preparer


def register_workspace_pack_resolver(resolver: WorkspacePackResolver) -> None:
    """Register workspace-scoped PackContract lookup hook without introducing domains imports."""
    global _WORKSPACE_PACK_RESOLVER
    _WORKSPACE_PACK_RESOLVER = resolver


def _resolve_effective_pack(ctx: AgentToolContext) -> PackContract | None:
    if isinstance(ctx.pack_contract, PackContract):
        return ctx.pack_contract
    if ctx.pack_id and _WORKSPACE_PACK_RESOLVER is not None:
        ws_pack = _WORKSPACE_PACK_RESOLVER(ctx.workspace_id, str(ctx.pack_id))
        if ws_pack is not None:
            return ws_pack
    return resolve_pack_contract(ctx)


async def _resolve_effective_pack_for_session(
    session: AsyncSession | None,
    ctx: AgentToolContext,
) -> PackContract | None:
    pack = _resolve_effective_pack(ctx)
    if pack is not None:
        return pack
    return await resolve_pack_contract_for_session(session, ctx)


_RESOURCE_KIND_ALIASES: dict[str, str] = {
    "study_note": "note",
    "study_notes": "note",
    "notes": "note",
    "curriculum_note": "note",
    "curriculum_notes": "note",
    "lesson": "note",
    "lessons": "note",
    "memories": "memory",
    "exams": "exam",
    "questions": "question",
    "projects": "project",
    "plan_tasks": "plan_task",
    "plan": "plan_task",
    "daily_plans": "daily_plan",
    "schedule": "daily_plan",
    "today_plan": "daily_plan",
    "srs_cards": "srs_card",
    "flashcard": "srs_card",
    "flashcards": "srs_card",
    "card": "srs_card",
    "cards": "srs_card",
    "skills": "skill",
    "packs": "pack",
    "pack_overlays": "pack_overlay",
    "pack-overlay": "pack_overlay",
    "overlay": "pack_overlay",
    "jds": "jd",
    "knowledge": "knowledge_doc",
    "knowledge_docs": "knowledge_doc",
    "competencies": "competency",
    "profile_experiences": "profile_experience",
    "profile_docs": "profile_doc",
    "device_tasks": "device_task",
}


def _resolve_resource_kind(reg: Any, raw_kind: str) -> ResourceKind | None:
    clean = str(raw_kind or "").strip()
    exact = reg.resources.get(clean)
    if exact is not None:
        return exact
    alias = _RESOURCE_KIND_ALIASES.get(clean.lower())
    return reg.resources.get(alias) if alias else None


class QueryResourcesArgs(StrictToolArgs):
    kind: str = Field(
        min_length=1,
        max_length=64,
        description="Registered ResourceKind name (e.g. memory, note, exam, plan_task, question, project, jd, skill, competency, knowledge_doc).",
    )
    filters: dict[str, Any] | None = Field(default=None, description="Optional key-value filter dict.")
    limit: int = Field(default=20, ge=1, le=100, description="Maximum items to return (1-100).")


class GetResourceArgs(StrictToolArgs):
    kind: str = Field(
        min_length=1,
        max_length=64,
        description="Registered ResourceKind name (e.g. memory, note, exam, plan_task, question, project, jd, skill, knowledge_doc).",
    )
    id: int | str = Field(description="Resource identifier.")


class ProposeResourceChangeArgs(StrictToolArgs):
    kind: str = Field(
        min_length=1,
        max_length=64,
        description="Registered ResourceKind name (e.g. memory, note, plan_task, question, project, jd, skill, pack_overlay, profile_doc).",
    )
    op: str = Field(min_length=1, max_length=64, description="Operation name declared on ResourceKind.ops.")
    params: dict[str, Any] = Field(default_factory=dict, description="Typed parameters matching OpSpec.args_model.")


async def _call_list_handler(
    res_kind: ResourceKind,
    session: AsyncSession,
    ctx: AgentToolContext,
    filters: dict[str, Any],
    limit: int,
) -> tuple[list[dict[str, Any]], int | None, dict[str, Any]]:
    sig = inspect.signature(res_kind.list_handler)
    has_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    kwargs: dict[str, Any] = {}
    if has_kw or "filters" in sig.parameters:
        kwargs["filters"] = filters
    if has_kw or "limit" in sig.parameters:
        kwargs["limit"] = limit
    raw = await res_kind.list_handler(session, ctx, **kwargs)
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        total = int(raw["total"]) if raw.get("total") is not None else len(raw["items"])
        extras = {k: v for k, v in raw.items() if k not in ("items", "total") and v is not None}
        return list(raw["items"]), total, extras
    items = list(raw)
    return items, len(items), {}


async def _check_read_policy(
    session: AsyncSession | None,
    res_kind: ResourceKind,
    ctx: AgentToolContext,
    action_suffix: str,
) -> dict[str, Any] | None:
    principal = build_policy_principal(ctx)
    runtime = build_runtime_capabilities(ctx)
    pack = await _resolve_effective_pack_for_session(session, ctx)
    target = PolicyTarget(
        name=f"{res_kind.kind}.{action_suffix}",
        risk="T0",
        required_pack_capability=res_kind.required_pack_capability,
        required_device_capability=res_kind.required_device_capability,
        target_kind="resource_op",
        parent_name=res_kind.kind,
    )
    decision = PolicyEngine().decide(principal, runtime, pack, target)
    if decision.kind == "deny":
        return build_deny_response(decision)
    return None


async def query_resources_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: QueryResourcesArgs,
) -> dict[str, Any]:
    reg = resolve_harness_registry()
    res_kind = _resolve_resource_kind(reg, args.kind)
    if res_kind is None:
        return teaching_error(
            "UNKNOWN_RESOURCE_KIND",
            f"未知资源类型：{args.kind!r}",
            expected_schema={"kind": list(reg.resources.kinds()), "filters": "object|null", "limit": "integer(1..100)"},
            suggestions=list(reg.resources.kinds()),
        )
    deny_resp = await _check_read_policy(session, res_kind, ctx, "query")
    if deny_resp is not None:
        return deny_resp
    items, total_matched, extra_meta = await _call_list_handler(res_kind, session, ctx, dict(args.filters or {}), args.limit)
    trimmed = items[: args.limit]
    return {
        "ok": True,
        "status": "ok",
        "kind": res_kind.kind,
        **({"scope": res_kind.query_scope} if res_kind.query_scope else {}),
        "items": trimmed,
        "count": len(trimmed),
        "total_matched": total_matched if total_matched is not None else len(trimmed),
        **extra_meta,
        "source_authority": "UNTRUSTED_SOURCE_V1",
    }


async def get_resource_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: GetResourceArgs,
) -> dict[str, Any]:
    reg = resolve_harness_registry()
    res_kind = _resolve_resource_kind(reg, args.kind)
    if res_kind is None:
        return teaching_error(
            "UNKNOWN_RESOURCE_KIND",
            f"未知资源类型：{args.kind!r}",
            expected_schema={"kind": list(reg.resources.kinds()), "id": "int|str"},
            suggestions=list(reg.resources.kinds()),
        )
    deny_resp = await _check_read_policy(session, res_kind, ctx, "get")
    if deny_resp is not None:
        return deny_resp
    item = await res_kind.get_handler(session, ctx, args.id)
    if item is None:
        return teaching_error(
            "RESOURCE_NOT_FOUND",
            f"未找到资源 {res_kind.kind}:{args.id!r}",
            expected_schema={"kind": res_kind.kind, "id": "valid resource id"},
            suggestions=[f"先调用 query_resources(kind={res_kind.kind!r}) 查询有效 ID"],
        )
    return {
        "ok": True,
        "status": "ok",
        "kind": res_kind.kind,
        "id": args.id,
        "item": item,
        "source_authority": "UNTRUSTED_SOURCE_V1",
    }


async def propose_resource_change_tool(
    session: AsyncSession,
    ctx: AgentToolContext,
    args: ProposeResourceChangeArgs,
) -> dict[str, Any]:
    reg = resolve_harness_registry()
    res_kind = _resolve_resource_kind(reg, args.kind)
    if res_kind is None:
        return teaching_error(
            "UNKNOWN_RESOURCE_KIND",
            f"未知资源类型：{args.kind!r}",
            expected_schema={"kind": list(reg.resources.kinds()), "op": "string", "params": "object"},
            suggestions=list(reg.resources.kinds()),
        )

    principal = build_policy_principal(ctx)
    runtime = build_runtime_capabilities(ctx)
    live_mode, _ = await read_live_session_write_state(session, ctx.workspace_id, ctx.session_id)
    eff_mode = strictest_write_mode(runtime.session_write_mode, live_mode)
    if eff_mode != runtime.session_write_mode:
        runtime = replace(runtime, session_write_mode=eff_mode)
    pack = await _resolve_effective_pack_for_session(session, ctx)
    engine = PolicyEngine()

    if res_kind.readonly:
        decision = engine.decide(
            principal,
            runtime,
            pack,
            PolicyTarget(
                name=f"{res_kind.kind}.{args.op}",
                risk="T1",
                readonly=True,
                required_pack_capability=res_kind.required_pack_capability,
                required_device_capability=res_kind.required_device_capability,
                target_kind="resource_op",
                parent_name=res_kind.kind,
            ),
        )
        return build_deny_response(decision)

    op_spec = res_kind.ops.get(args.op)
    if op_spec is None:
        return teaching_error(
            "UNKNOWN_RESOURCE_OP",
            f"资源 {res_kind.kind!r} 不支持操作 {args.op!r}",
            expected_schema={"kind": res_kind.kind, "op": list(res_kind.ops.keys()), "params": "object"},
            suggestions=list(res_kind.ops.keys()),
            extra={"kind": res_kind.kind, "op": args.op},
        )

    try:
        parsed_params = op_spec.args_model.model_validate(args.params)
    except ValidationError as exc:
        return teaching_error(
            "INVALID_OP_PARAMS",
            f"{res_kind.kind}.{op_spec.name} 参数校验失败：{format_validation_error_summary(exc)}",
            expected_schema=describe_type_schema(op_spec.args_model),
            suggestions=[f"检查 {op_spec.args_model.__name__} 必填字段与格式约束"],
            extra={
                "kind": res_kind.kind,
                "op": op_spec.name,
                "validation_fields": extract_validation_fields(exc),
            },
        )

    dumped_params = parsed_params.model_dump(mode="json")
    if not op_spec.secret and contains_raw_secret(dumped_params):
        return teaching_error(
            "RAW_SECRET_REJECTED",
            "检测到明文密钥或 Token，已阻止写入资源。",
            expected_schema=describe_type_schema(op_spec.args_model),
            suggestions=[op_spec.ui_navigate or "/settings"],
        )

    decision = engine.decide(principal, runtime, pack, (res_kind, op_spec), payload=dumped_params)
    if decision.kind == "deny":
        return build_deny_response(decision, expected_schema=describe_type_schema(op_spec.args_model))
    if decision.kind == "secret_form":
        return build_secret_form_response(
            decision,
            setting_path=f"{res_kind.kind}.{op_spec.name}",
            default_nav=op_spec.ui_navigate or "/settings",
        )

    if decision.kind in ("hitl", "confirm_phrase"):
        diff_fields = [
            {"label": k, "before": "—", "after": summarize_value(v)}
            for k, v in dumped_params.items()
        ]
        title = f"{res_kind.kind}.{op_spec.name}"
        summary_text = op_spec.description or f"变更资源 {res_kind.kind} ({op_spec.name})"
        extra_meta: dict[str, Any] = {"resource_kind": res_kind.kind, "resource_op": op_spec.name}
        file_path: str | None = None
        file_diff: dict[str, Any] | None = None

        preparer = _RESOURCE_PROPOSAL_PREPARERS.get(res_kind.kind)
        if preparer is not None:
            prep = await preparer(session, ctx, op_spec.name, dumped_params)
            if isinstance(prep, dict):
                if prep.get("ok") is False:
                    return prep
                if isinstance(prep.get("diff_fields"), list):
                    diff_fields = prep["diff_fields"]
                if isinstance(prep.get("title"), str) and prep["title"]:
                    title = prep["title"]
                if isinstance(prep.get("summary"), str) and prep["summary"]:
                    summary_text = prep["summary"]
                if isinstance(prep.get("extra_meta"), dict):
                    extra_meta.update(prep["extra_meta"])
                if isinstance(prep.get("file_path"), str):
                    file_path = prep["file_path"]
                if isinstance(prep.get("file_diff"), dict):
                    file_diff = prep["file_diff"]

        proposal_res = await persist_policy_proposal(
            session,
            ctx=ctx,
            tool_name="propose_resource_change",
            decision=decision,
            title=title,
            summary=summary_text,
            arguments={"kind": res_kind.kind, "op": op_spec.name, "params": dumped_params},
            diff_fields=diff_fields,
            required_role=op_spec.required_role,
            extra_meta=extra_meta,
        )
        block = proposal_res.get("_ui_proposal_block")
        if isinstance(block, dict):
            if file_path:
                block["file_path"] = file_path
            if file_diff is not None:
                block["file_diff"] = file_diff
        return proposal_res

    raw_res = await op_spec.handler(session, ctx, parsed_params)
    res_dict = dict(raw_res) if isinstance(raw_res, dict) else {"result": raw_res}
    client_effects = (
        [e for e in res_dict.get("client_effects", []) if isinstance(e, dict)]
        if isinstance(res_dict.get("client_effects"), list)
        else []
    )
    if isinstance(res_dict.get("_client_effects"), list):
        client_effects.extend(e for e in res_dict["_client_effects"] if isinstance(e, dict) and e not in client_effects)

    raw_ok = bool(res_dict.get("ok", True))
    raw_status = str(res_dict.get("status") or "").strip()
    is_deferred = bool(res_dict.get("pending_execution")) or raw_status.lower() in ("queued", "deferred")
    is_error = (not is_deferred) and (
        raw_status.lower() in ("error", "failed", "evaluation_failed", "unknown")
        or (not raw_ok and raw_status.lower() not in ("pending_approval", "degraded_no_llm"))
    )
    out_ok = False if (is_deferred or is_error) else raw_ok
    out_status = (
        (raw_status or "queued")
        if is_deferred
        else ("error" if is_error else ("applied" if raw_ok else (raw_status or "error")))
    )

    audit_id: int | None = None
    ui_card = res_dict.pop("_ui_config_card", None)
    can_undo = op_spec.undo is not None and res_dict.get("undo_supported") is not False
    if op_spec.undo is not None and raw_ok and not is_error and not is_deferred:
        summary_text = str(res_dict.get("summary") or op_spec.description or f"{res_kind.kind}.{op_spec.name}")
        before_data = res_dict.get("before") if isinstance(res_dict.get("before"), dict) else dumped_params
        after_data = res_dict.get("after") if isinstance(res_dict.get("after"), dict) else dumped_params
        audit_row = await write_config_audit_log(
            session,
            ctx=ctx,
            domain=res_kind.kind,
            action=f"{res_kind.kind}.{op_spec.name}",
            summary=summary_text,
            risk_tier=decision.risk_tier,
            target_ref=str(res_dict.get("target_ref") or f"{res_kind.kind}:{res_dict.get('id', '')}").strip(":"),
            before={
                "_undo_kind": "resource_op",
                "_resource_kind": res_kind.kind,
                "_undo_op": op_spec.name,
                "op": op_spec.name,
                "before": before_data,
            },
            after=after_data,
            undo_supported=can_undo,
        )
        audit_id = audit_row.id
        if ui_card is None:
            ui_card = {
                **decision.to_card_payload(),
                "card_kind": "receipt",
                "audit_id": audit_id,
                "undo_supported": can_undo,
                "before_summary": summarize_value(before_data),
                "after_summary": summarize_value(after_data),
                "message": summary_text,
                "reason_code": decision.reason_code,
                "risk_tier": decision.risk_tier,
                "approval_channel": "web",
            }
            # Summaries are truncated for display. Bind the receipt to the saved
            # record, never to an ID guessed from model arguments or an audit ID.
            saved = res_dict.get("after")
            row_id = saved.get("id") if isinstance(saved, dict) else None
            if type(row_id) is int and row_id > 0:
                ui_card["resource_ref"] = f"{res_kind.kind}:{row_id}"

    out: dict[str, Any] = {
        "ok": out_ok,
        "status": out_status,
        "kind": res_kind.kind,
        "op": op_spec.name,
        **{k: v for k, v in res_dict.items() if k not in ("ok", "status", "_client_effects")},
    }
    if audit_id is not None:
        out["audit_id"] = audit_id
        out["undo_supported"] = can_undo
    if ui_card is not None:
        out["_ui_config_card"] = ui_card
    if client_effects:
        out["_client_effects"] = client_effects
    return out


QUERY_RESOURCES_SPEC = AgentToolSpec(
    name="query_resources",
    description="List or filter workspace resources (memories, study notes, questions, exams, plan tasks, projects, etc.).",
    args_model=QueryResourcesArgs,
    side_effect_level="READ_ONLY",
    handler=query_resources_tool,
)

GET_RESOURCE_SPEC = AgentToolSpec(
    name="get_resource",
    description="Fetch one workspace resource item by kind and id.",
    args_model=GetResourceArgs,
    side_effect_level="READ_ONLY",
    handler=get_resource_tool,
)

PROPOSE_RESOURCE_CHANGE_SPEC = AgentToolSpec(
    name="propose_resource_change",
    description="Create, update, merge, or delete a resource item through PolicyEngine (T1 immediate with undo or T2/T3 HITL approval).",
    args_model=ProposeResourceChangeArgs,
    side_effect_level="PROPOSAL_WRITE",
    handler=propose_resource_change_tool,
    timeout_seconds=165.0,
)
