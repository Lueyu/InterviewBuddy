"""Workspace sparse Pack Overlay (`packs/<pack_id>/overlay.json`) T2 HITL ops & inspection API (domains layer)."""
from __future__ import annotations

import json
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, ResourceKind
from app.ai.packs.overlay import (
    OVERLAY_SECTION_KEYS,
    PACK_OVERLAY_EXPECTED_SCHEMA,
    PackOverlayValidationError,
    apply_pack_overlay,
    is_overlay_empty,
    merge_overlay_patches,
    reset_overlay_sections,
    summarize_pack_overlay,
)
from app.domains.authoring.pack_overlay_cache import (
    build_overlay_human_diff,
    clear_pack_overlay_cache,
    evict_missing_workspace_overlays,
    get_cached_workspace_pack_overlay,
    get_official_base_pack,
    human_overlay_label_zh,
    hydrate_overlay_doc_into_cache,
    overlay_doc_path,
    parse_existing_overlay,
    resolve_bound_base_pack,
    resolve_workspace_pack_overlay_contract,
    serialize_overlay_json,
    set_cached_workspace_pack_overlay,
    sync_and_diff_live_pack_overlay,
)
from app.domains.authoring.validators import (
    MAX_AUTHORED_CONTENT_BYTES,
    AuthoringValidationError,
    build_file_diff_preview,
    chunk_text,
    unchunk_text,
    validate_no_secrets,
)
from app.platform.workspace.authored_store import AuthoredVersionConflictError, get_authored_store


class PackOverlayItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pack_id: str
    file_path: str
    version: int = 0
    has_overlay: bool = False
    custom_relaxed_rubric: bool = False
    modules: list[dict[str, Any]] = Field(default_factory=list)


class PackOverlayPatchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pack_id: str | None = Field(default=None, max_length=64, validation_alias=AliasChoices("pack_id", "id"))
    patch: dict[str, Any] = Field(default_factory=dict)
    replace: bool = Field(default=False)
    summary: str = Field(default="", max_length=200)
    expected_version: int | None = Field(default=None, ge=0)


class PackOverlayResetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pack_id: str | None = Field(default=None, max_length=64, validation_alias=AliasChoices("pack_id", "id"))
    sections: list[str] | None = Field(default=None, max_length=24)
    expected_version: int | None = Field(default=None, ge=0)


def _translate_overlay_error(exc: PackOverlayValidationError) -> AuthoringValidationError:
    return AuthoringValidationError(
        exc.error_code, exc.message, expected_schema=exc.expected_schema, suggestions=exc.suggestions,
    )


def _check_patch_size(patch: dict[str, Any], *, label: str) -> None:
    try:
        raw_bytes = len(json.dumps(patch, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise AuthoringValidationError("PACK_OVERLAY_SCHEMA_INVALID", f"{label} 不是合法 JSON 对象：{exc}", expected_schema=PACK_OVERLAY_EXPECTED_SCHEMA) from exc
    if raw_bytes > MAX_AUTHORED_CONTENT_BYTES:
        raise AuthoringValidationError(
            "CONTENT_TOO_LARGE",
            f"{label} 超出体积上限（{raw_bytes} > {MAX_AUTHORED_CONTENT_BYTES} 字节）。",
            expected_schema={"max_bytes": MAX_AUTHORED_CONTENT_BYTES},
            suggestions=["精简补丁内容，保持单份补丁 <= 128 KB。"],
        )


async def prepare_pack_overlay_proposal(
    session: AsyncSession, ctx: Any, op_name: str, params: dict[str, Any],
) -> dict[str, Any]:
    ws_id = int(ctx.workspace_id)
    store = get_authored_store(session)
    try:
        if op_name == "patch":
            args = PackOverlayPatchArgs.model_validate(params)
            _ws, base = await resolve_bound_base_pack(session, ws_id, args.pack_id)
            path = overlay_doc_path(base.manifest.id)
            existing_doc = await store.get(ws_id, path)
            if args.expected_version is not None and (existing_doc.version if existing_doc else 0) != args.expected_version:
                return {
                    "ok": False, "status": "error", "error_code": "AUTHORED_VERSION_CONFLICT",
                    "message": f"版本冲突：期望 v{args.expected_version}，当前为 v{existing_doc.version if existing_doc else 0}。",
                    "suggestions": ["先调用 get_resource(kind='pack_overlay', id='active') 获取最新版本号后重试。"],
                }
            before_ov = parse_existing_overlay(base, existing_doc)
            if not args.patch:
                raise AuthoringValidationError(
                    "PACK_OVERLAY_EMPTY_PATCH",
                    "patch 不能为空；请至少提供一个需要自定义的补丁字段。",
                    expected_schema=PACK_OVERLAY_EXPECTED_SCHEMA,
                    suggestions=["例如传入 {'asr_hotwords_patch': {'add': ['SSSG', 'WACC']}} 或 {'system_prompt_append_zh': '...'}。"],
                )
            _check_patch_size(args.patch, label=path)
            try:
                next_ov = merge_overlay_patches(before_ov, args.patch, base=base, replace=args.replace)
                apply_pack_overlay(base, next_ov, overlay_version=(existing_doc.version if existing_doc else 0) + 1)
            except PackOverlayValidationError as exc:
                raise _translate_overlay_error(exc) from exc
            after_text = serialize_overlay_json(next_ov)
            validate_no_secrets(after_text, label=path)
            _df, file_diff = build_file_diff_preview(
                file_path=path, resource_kind="pack_overlay", op="patch",
                before_content=existing_doc.content if existing_doc else None,
                after_content=after_text, before_version=existing_doc.version if existing_doc else None,
            )
            human_diff = build_overlay_human_diff(base, before_ov, next_ov, path=path, op_name="patch")
            return {
                "title": f"自定义职业包 · {base.manifest.name_zh}",
                "summary": args.summary.strip() or f"自定义 {base.manifest.name_zh} 职业包配置（/pack Overlay）",
                "file_path": path, "file_diff": file_diff, "diff_fields": human_diff,
                "extra_meta": {"file_path": path, "file_diff": file_diff, "authored_kind": "pack_overlay", "authored_op": "patch"},
            }
        if op_name == "reset":
            args_r = PackOverlayResetArgs.model_validate(params)
            _ws, base = await resolve_bound_base_pack(session, ws_id, args_r.pack_id)
            path = overlay_doc_path(base.manifest.id)
            existing_doc = await store.get(ws_id, path)
            if args_r.expected_version is not None and (existing_doc.version if existing_doc else 0) != args_r.expected_version:
                return {
                    "ok": False, "status": "error", "error_code": "AUTHORED_VERSION_CONFLICT",
                    "message": f"版本冲突：期望 v{args_r.expected_version}，当前为 v{existing_doc.version if existing_doc else 0}。",
                    "suggestions": ["先调用 get_resource(kind='pack_overlay', id='active') 获取最新版本号后重试。"],
                }
            before_ov = parse_existing_overlay(base, existing_doc)
            try:
                after_ov = reset_overlay_sections(before_ov, args_r.sections, base=base)
            except PackOverlayValidationError as exc:
                raise _translate_overlay_error(exc) from exc
            after_text = serialize_overlay_json(after_ov) if after_ov is not None else "{}\n"
            _df, file_diff = build_file_diff_preview(
                file_path=path, resource_kind="pack_overlay", op="reset",
                before_content=existing_doc.content if existing_doc else None,
                after_content=after_text, before_version=existing_doc.version if existing_doc else None,
            )
            human_diff = build_overlay_human_diff(base, before_ov, after_ov, path=path, op_name="reset")
            sec_label = "全部恢复默认" if not args_r.sections else f"重置模块：{'、'.join(human_overlay_label_zh(s) for s in args_r.sections)}"
            return {
                "title": f"恢复默认职业包配置 · {base.manifest.name_zh}",
                "summary": f"{base.manifest.name_zh}（{sec_label}）",
                "file_path": path, "file_diff": file_diff, "diff_fields": human_diff,
                "extra_meta": {"file_path": path, "file_diff": file_diff, "authored_kind": "pack_overlay", "authored_op": "reset"},
            }
    except AuthoringValidationError as exc:
        return exc.to_error_dict()
    return {"ok": False, "status": "error", "error_code": "UNKNOWN_OP", "message": f"Unsupported pack_overlay op: {op_name}"}


async def apply_workspace_pack_overlay_patch(
    session: AsyncSession,
    workspace_id: int,
    *,
    pack_id: str | None = None,
    patch: dict[str, Any],
    replace: bool = False,
    expected_version: int | None = None,
    summary: str = "",
) -> dict[str, Any]:
    """Shared transactional patch applier used by both T2 HITL tool and REST Settings API."""
    ws_id = int(workspace_id)
    store = get_authored_store(session)
    _ws, base = await resolve_bound_base_pack(session, ws_id, pack_id)
    path = overlay_doc_path(base.manifest.id)
    _check_patch_size(patch, label=path)
    existing_doc = await store.get(ws_id, path)
    before_ov = parse_existing_overlay(base, existing_doc)
    try:
        next_ov = merge_overlay_patches(before_ov, patch, base=base, replace=replace)
        eff = apply_pack_overlay(base, next_ov, overlay_version=(existing_doc.version if existing_doc else 0) + 1)
    except PackOverlayValidationError as exc:
        raise _translate_overlay_error(exc) from exc
    after_text = serialize_overlay_json(next_ov)
    validate_no_secrets(after_text, label=path)
    doc = await store.put(ws_id, path, after_text, expected_version=expected_version)
    set_cached_workspace_pack_overlay(ws_id, base.manifest.id, next_ov, version=doc.version, content_sha256=doc.content_sha256)
    _df, file_diff = build_file_diff_preview(
        file_path=path, resource_kind="pack_overlay", op="patch",
        before_content=existing_doc.content if existing_doc else None,
        after_content=doc.content, before_version=existing_doc.version if existing_doc else None,
    )
    human_diff = build_overlay_human_diff(base, before_ov, next_ov, path=path, op_name="patch")
    before_snap: dict[str, Any] = {
        "op": "patch", "pack_id": base.manifest.id, "file_path": path, "existed": existing_doc is not None,
        **(chunk_text(existing_doc.content) if existing_doc is not None else {}),
    }
    return {
        "ok": True, "pack_id": base.manifest.id, "file_path": path, "version": doc.version,
        "custom_relaxed_rubric": eff.custom_relaxed_rubric, "relaxed_rubric_reasons": list(eff.relaxed_rubric_reasons),
        "modules": summarize_pack_overlay(base, next_ov), "file_diff": file_diff, "diff_fields": human_diff,
        "summary": summary.strip() or f"已更新 {base.manifest.name_zh} 自定义补丁 (v{doc.version})",
        "target_ref": f"pack_overlay:{base.manifest.id}", "before": before_snap,
        "after": {"pack_id": base.manifest.id, "file_path": path, "version": doc.version, "content_sha256": doc.content_sha256, "custom_relaxed_rubric": eff.custom_relaxed_rubric},
        "client_effects": [{"type": "refresh_context"}],
    }


async def reset_workspace_pack_overlay(
    session: AsyncSession,
    workspace_id: int,
    *,
    pack_id: str | None = None,
    sections: list[str] | None = None,
    expected_version: int | None = None,
) -> dict[str, Any]:
    """Shared transactional reset used by T2 HITL tool and REST Settings API."""
    ws_id = int(workspace_id)
    store = get_authored_store(session)
    _ws, base = await resolve_bound_base_pack(session, ws_id, pack_id)
    path = overlay_doc_path(base.manifest.id)
    existing_doc = await store.get(ws_id, path)
    if expected_version is not None and (existing_doc.version if existing_doc else 0) != expected_version:
        raise AuthoredVersionConflictError(f"版本冲突：期望 v{expected_version}，当前为 v{existing_doc.version if existing_doc else 0}。")
    before_ov = parse_existing_overlay(base, existing_doc)
    try:
        after_ov = reset_overlay_sections(before_ov, sections, base=base)
    except PackOverlayValidationError as exc:
        raise _translate_overlay_error(exc) from exc
    if after_ov is None:
        if existing_doc is not None:
            await store.delete(ws_id, path)
        set_cached_workspace_pack_overlay(ws_id, base.manifest.id, None)
        new_version, after_text, new_sha = 0, "{}\n", ""
    else:
        after_text = serialize_overlay_json(after_ov)
        doc = await store.put(ws_id, path, after_text, expected_version=expected_version)
        set_cached_workspace_pack_overlay(ws_id, base.manifest.id, after_ov, version=doc.version, content_sha256=doc.content_sha256)
        new_version, new_sha = doc.version, doc.content_sha256
    _df, file_diff = build_file_diff_preview(
        file_path=path, resource_kind="pack_overlay", op="reset",
        before_content=existing_doc.content if existing_doc else None,
        after_content=after_text, before_version=existing_doc.version if existing_doc else None,
    )
    human_diff = build_overlay_human_diff(base, before_ov, after_ov, path=path, op_name="reset")
    before_snap: dict[str, Any] = {
        "op": "reset", "pack_id": base.manifest.id, "file_path": path, "existed": existing_doc is not None,
        **(chunk_text(existing_doc.content) if existing_doc is not None else {}),
    }
    return {
        "ok": True, "pack_id": base.manifest.id, "file_path": path, "version": new_version,
        "has_overlay": after_ov is not None, "modules": summarize_pack_overlay(base, after_ov),
        "file_diff": file_diff, "diff_fields": human_diff, "summary": f"已重置 {base.manifest.name_zh} 职业包补丁",
        "target_ref": f"pack_overlay:{base.manifest.id}", "before": before_snap,
        "after": {"pack_id": base.manifest.id, "file_path": path, "version": new_version, "content_sha256": new_sha},
        "client_effects": [{"type": "refresh_context"}],
    }


async def patch_pack_overlay_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, PackOverlayPatchArgs) else PackOverlayPatchArgs.model_validate(params)
    try:
        return await apply_workspace_pack_overlay_patch(
            session, int(ctx.workspace_id), pack_id=args.pack_id, patch=args.patch,
            replace=args.replace, expected_version=args.expected_version, summary=args.summary,
        )
    except AuthoredVersionConflictError as exc:
        raise ValueError(f"版本冲突，请重新读取最新 /pack 配置后再试：{exc}") from exc


async def reset_pack_overlay_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, PackOverlayResetArgs) else PackOverlayResetArgs.model_validate(params)
    try:
        return await reset_workspace_pack_overlay(
            session, int(ctx.workspace_id), pack_id=args.pack_id, sections=args.sections, expected_version=args.expected_version,
        )
    except AuthoredVersionConflictError as exc:
        raise ValueError(f"版本冲突，请重新读取最新 /pack 配置后再试：{exc}") from exc


async def undo_pack_overlay_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id, store = int(ctx.workspace_id), get_authored_store(session)
    pid = str(before.get("pack_id") or "").strip()
    path = str(before.get("file_path") or (overlay_doc_path(pid) if pid else "")).strip()
    if not before.get("existed"):
        if path:
            await store.delete(ws_id, path)
        if pid:
            set_cached_workspace_pack_overlay(ws_id, pid, None)
    elif path and (prev_content := unchunk_text(before)) is not None:
        base = get_official_base_pack(pid)
        doc = await store.put(ws_id, path, prev_content)
        if base is not None:
            set_cached_workspace_pack_overlay(ws_id, pid, parse_existing_overlay(base, doc), version=doc.version, content_sha256=doc.content_sha256)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def serialize_workspace_pack_overlay(
    session: AsyncSession, workspace_id: int, pack_id: str | None = None,
) -> dict[str, Any]:
    """Build complete inspection/export snapshot for `/pack 查看` and Settings UI."""
    ws, base = await resolve_bound_base_pack(session, int(workspace_id), pack_id)
    path = overlay_doc_path(base.manifest.id)
    doc = await get_authored_store(session).get(int(workspace_id), path)
    ov = parse_existing_overlay(base, doc)
    set_cached_workspace_pack_overlay(
        int(workspace_id), base.manifest.id, ov,
        version=doc.version if doc is not None else 0,
        content_sha256=doc.content_sha256 if doc is not None else "",
    )
    eff = apply_pack_overlay(base, ov, overlay_version=doc.version if doc is not None else 0)
    export_obj = json.loads(serialize_overlay_json(ov)) if ov is not None else {"schema_version": 1, "base_pack_id": base.manifest.id}
    return {
        "pack_id": base.manifest.id, "name_zh": base.manifest.name_zh, "name_en": base.manifest.name_en,
        "file_path": path, "version": doc.version if doc is not None else 0,
        "has_overlay": ov is not None and not is_overlay_empty(ov),
        "readonly": bool(ws is not None and (ws.is_demo or ws.slug == "demo")),
        "updated_at": doc.updated_at.isoformat() if (doc is not None and doc.updated_at) else None,
        "custom_relaxed_rubric": eff.custom_relaxed_rubric,
        "relaxed_rubric_reasons": list(eff.relaxed_rubric_reasons),
        "modules": summarize_pack_overlay(base, ov),
        "overlay": export_obj,
        "export_json": json.dumps(export_obj, ensure_ascii=False, indent=2),
        "customizable_sections": list(OVERLAY_SECTION_KEYS),
        "effective_summary": {
            "allowed_tools": list(eff.manifest.allowed_tools), "workflows": list(eff.manifest.workflows),
            "ui_capabilities": eff.manifest.ui_capabilities.model_dump(),
            "tracks": [{"id": t.id, "name_zh": t.name_zh, "default_level": t.default_level} for t in eff.manifest.tracks],
            "competencies": [
                {"key": d.key or d.id, "name_zh": d.name_zh or d.name, "weight_pct": d.weight_pct, "target_level": d.target_level, "archived": bool(getattr(d, "archived", False))}
                for d in eff.competencies.domains
            ],
            "rubric_ids": [r.id for r in eff.rubrics],
            "mastery_rubric": eff.manifest.mastery_rubric.model_dump() if eff.manifest.mastery_rubric else None,
            "grill_tree_ids": [t.id for t in eff.grill_trees],
            "delivery_habit_ids": [h.id for h in (eff.delivery_habits.habits if eff.delivery_habits else [])],
            "asr_hotwords_count": len(eff.asr_hotwords), "asr_hotwords_sample": list(eff.asr_hotwords[:24]),
            "starter_question_count": len(eff.starter_bank.questions),
            "curriculum_templates": list(eff.curriculum_templates),
            "voice_mock_blueprint": eff.manifest.twin_coaching.voice_mock_blueprint.model_dump() if eff.manifest.twin_coaching else None,
            "interviewer_reply_max_chars": eff.manifest.twin_coaching.interviewer_reply_max_chars if eff.manifest.twin_coaching else None,
        },
    }


async def list_pack_overlays_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, limit: int = 20, **_kw: Any) -> list[dict[str, Any]]:
    snap = await serialize_workspace_pack_overlay(session, int(ctx.workspace_id))
    return [{"pack_id": snap["pack_id"], "file_path": snap["file_path"], "version": snap["version"], "has_overlay": snap["has_overlay"], "custom_relaxed_rubric": snap["custom_relaxed_rubric"], "modules": snap["modules"]}]


async def get_pack_overlay_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    try:
        return await serialize_workspace_pack_overlay(session, int(ctx.workspace_id), str(resource_id or ""))
    except AuthoringValidationError:
        return None


PACK_OVERLAY_RESOURCE_KIND = ResourceKind(
    kind="pack_overlay",
    description="工作区官方职业包声明式稀疏补丁（packs/<pack_id>/overlay.json，支持 L1/L2 定制、T2 人话 Diff 审批、模块级/全量重置与撤销）。",
    item_model=PackOverlayItemModel, list_handler=list_pack_overlays_res, get_handler=get_pack_overlay_res,
    ops={
        "patch": OpSpec(name="patch", args_model=PackOverlayPatchArgs, risk="T2", handler=patch_pack_overlay_op, undo=undo_pack_overlay_op, ui_navigate="/settings?tab=agent", description="对当前绑定官方职业包施加稀疏自定义补丁（T2 Diff 审批 + 热更新 + 撤销）。"),
        "reset": OpSpec(name="reset", args_model=PackOverlayResetArgs, risk="T2", handler=reset_pack_overlay_op, undo=undo_pack_overlay_op, ui_navigate="/settings?tab=agent", description="按模块或全量将当前职业包补丁恢复为官方默认（T2 审批 + 撤销）。"),
    },
)

__all__ = [
    "PACK_OVERLAY_RESOURCE_KIND", "PackOverlayItemModel", "PackOverlayPatchArgs", "PackOverlayResetArgs",
    "apply_workspace_pack_overlay_patch", "clear_pack_overlay_cache", "get_cached_workspace_pack_overlay",
    "hydrate_overlay_doc_into_cache", "overlay_doc_path", "prepare_pack_overlay_proposal",
    "reset_workspace_pack_overlay", "resolve_workspace_pack_overlay_contract", "serialize_workspace_pack_overlay",
    "set_cached_workspace_pack_overlay", "sync_and_diff_live_pack_overlay",
]
