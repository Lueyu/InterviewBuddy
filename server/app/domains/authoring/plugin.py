"""Declarative Creation Mode CapabilityPlugin (`AUTHORING_PLUGIN`: `skill`, `pack`, `profile_doc`) + live workspace overlays."""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, PackContract, ResourceKind, SkillIndexEntry
from app.ai.harness.registry.skills import SkillIndexRegistry
from app.ai.harness.tools import hitl as hitl_tools
from app.ai.harness.tools.generic import resource_tools, skill_tool
from app.ai.packs.overlay import register_workspace_overlay_provider
from app.ai.packs.registry import PackRegistry
from app.ai.packs.schema import LoadedPack
from app.domains.authoring.pack_overlay_ops import (
    PACK_OVERLAY_RESOURCE_KIND, clear_pack_overlay_cache, evict_missing_workspace_overlays,
    get_cached_workspace_pack_overlay, hydrate_overlay_doc_into_cache,
    prepare_pack_overlay_proposal, resolve_workspace_pack_overlay_contract,
)
from app.domains.authoring.validators import (
    AuthoringValidationError,
    PackItemModel,
    PackWriteArgs,
    ProfileDocItemModel,
    ProfileDocWriteArgs,
    SkillItemModel,
    SkillWriteArgs,
    build_file_diff_preview,
    build_prep_result,
    check_doc_op_preconditions,
    chunk_text,
    unchunk_text,
    validate_pack_payload,
    validate_profile_doc_payload,
    validate_skill_markdown,
)
from app.models import AuthoredDocument
from app.platform.runtime.product_boundary import frozen
from app.platform.workspace.authored_store import (
    AuthoredDoc,
    AuthoredStore,
    DbDocumentStore,
    _validate_prefix,
    get_authored_store,
)

_WS_SKILL_OVERLAYS: dict[int, SkillIndexRegistry] = {}
_WS_SKILL_CONTENTS: dict[tuple[int, str], str] = {}
_WS_PACK_OVERLAYS: dict[int, PackRegistry] = {}
_WS_PACK_FILES: dict[tuple[int, str], dict[str, str]] = {}


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


def clear_authoring_overlays() -> None:
    _WS_SKILL_OVERLAYS.clear(); _WS_SKILL_CONTENTS.clear()
    _WS_PACK_OVERLAYS.clear(); _WS_PACK_FILES.clear(); clear_pack_overlay_cache()


def get_workspace_skill_registry(workspace_id: int) -> SkillIndexRegistry:
    ws_id = int(workspace_id)
    if ws_id not in _WS_SKILL_OVERLAYS:
        _WS_SKILL_OVERLAYS[ws_id] = SkillIndexRegistry()
    return _WS_SKILL_OVERLAYS[ws_id]


def get_workspace_pack_registry(workspace_id: int) -> PackRegistry:
    ws_id = int(workspace_id)
    if ws_id not in _WS_PACK_OVERLAYS:
        _WS_PACK_OVERLAYS[ws_id] = PackRegistry()
    return _WS_PACK_OVERLAYS[ws_id]


def _upsert_ws_skill_overlay(workspace_id: int, entry: SkillIndexEntry, content: str) -> None:
    ws_id = int(workspace_id)
    get_workspace_skill_registry(ws_id)._items[entry.name] = entry
    _WS_SKILL_CONTENTS[(ws_id, entry.name)] = content


def _remove_ws_skill_overlay(workspace_id: int, name: str) -> None:
    ws_id = int(workspace_id)
    if ws_id in _WS_SKILL_OVERLAYS:
        _WS_SKILL_OVERLAYS[ws_id]._items.pop(name, None)
    _WS_SKILL_CONTENTS.pop((ws_id, name), None)


def _upsert_ws_pack_overlay(workspace_id: int, loaded: LoadedPack, files_by_path: dict[str, str]) -> None:
    ws_id = int(workspace_id)
    get_workspace_pack_registry(ws_id).register(loaded, overwrite=True)
    _WS_PACK_FILES[(ws_id, loaded.manifest.id)] = dict(files_by_path)


def _remove_ws_pack_overlay(workspace_id: int, pack_id: str) -> None:
    ws_id = int(workspace_id)
    if ws_id in _WS_PACK_OVERLAYS:
        _WS_PACK_OVERLAYS[ws_id]._packs.pop(pack_id, None)
    _WS_PACK_FILES.pop((ws_id, pack_id), None)


async def _batch_load_authored_docs(
    session: AsyncSession | None, store: AuthoredStore, workspace_id: int, *, prefixes: tuple[str, ...] = ("",),
) -> list[AuthoredDoc]:
    """Fetch matching authored documents in 1 DB query (eliminates list_paths + N*get N+1)."""
    if session is not None and isinstance(store, DbDocumentStore):
        stmt = select(AuthoredDocument).where(AuthoredDocument.workspace_id == int(workspace_id))
        clean_prefixes = [_validate_prefix(p) for p in prefixes if p]
        if clean_prefixes:
            stmt = stmt.where(or_(*(AuthoredDocument.path.startswith(p, autoescape=True) for p in clean_prefixes)))
        rows = (await session.scalars(stmt.order_by(AuthoredDocument.path.asc()))).all()
        return [AuthoredDoc(r.path, r.content, r.version, r.content_sha256, r.updated_at) for r in rows]
    docs: list[AuthoredDoc] = []
    for pfx in prefixes:
        for path in await store.list_paths(workspace_id, prefix=pfx):
            if (doc := await store.get(workspace_id, path)) is not None:
                docs.append(doc)
    return docs


async def _hydrate_workspace_overlays(session: AsyncSession | None, workspace_id: int) -> None:
    try:
        store = get_authored_store(session)
    except ValueError:
        return
    if isinstance(store, DbDocumentStore) and not isinstance(session, AsyncSession): return
    ws_id = int(workspace_id)
    skill_reg, pack_reg = get_workspace_skill_registry(ws_id), get_workspace_pack_registry(ws_id)
    grouped: dict[str, dict[str, str]] = {}; seen_ov: set[str] = set()
    for doc in await _batch_load_authored_docs(session, store, ws_id, prefixes=("skills/", "packs/")):
        if doc.path.startswith("skills/"):
            stem = PurePosixPath(doc.path).stem
            if not doc.path.endswith(".md") or (skill_reg.get(stem) is not None and (ws_id, stem) in _WS_SKILL_CONTENTS):
                continue
            try:
                _norm, _s_name, entry = validate_skill_markdown(doc.content, expected_name=stem, file_path=doc.path, plugin_id=f"authored:ws-{ws_id}")
                _upsert_ws_skill_overlay(ws_id, entry, doc.content)
            except Exception:
                continue
        elif doc.path.startswith("packs/"):
            parts = doc.path.split("/")
            if len(parts) == 3 and parts[2] == "overlay.json":
                seen_ov.add(parts[1]); hydrate_overlay_doc_into_cache(ws_id, doc)
            elif len(parts) >= 3:
                grouped.setdefault(parts[1], {})[doc.path] = doc.content
    evict_missing_workspace_overlays(ws_id, seen_ov)
    for pid, files_map in grouped.items():
        if pack_reg.get_loaded(pid) is not None:
            continue
        try:
            _pid, stored, _raw, loaded = validate_pack_payload(pack_id=pid, files={k.split(f"packs/{pid}/", 1)[1]: v for k, v in files_map.items()}, is_update=True)
            _upsert_ws_pack_overlay(ws_id, loaded, stored)
        except Exception:
            continue


async def resolve_workspace_authored_skill(
    session: AsyncSession | None, workspace_id: int, name: str, pack_id: str | None = None,
) -> tuple[SkillIndexEntry, str] | None:
    ws_id = int(workspace_id)
    await _hydrate_workspace_overlays(session, ws_id)
    clean = (name or "").strip().lstrip("/").lower()
    if not clean:
        return None
    skill_reg = _WS_SKILL_OVERLAYS.get(ws_id)
    if skill_reg is not None:
        entry = skill_reg.get(clean) or next((c for c in skill_reg.all() if c.name.lower() == clean or (c.command or "").lstrip("/").lower() == clean), None)
        if entry is not None and (ws_id, entry.name) in _WS_SKILL_CONTENTS:
            return entry, _WS_SKILL_CONTENTS[(ws_id, entry.name)]
    if pack_id and ws_id in _WS_PACK_OVERLAYS:
        p_entry = _WS_PACK_OVERLAYS[ws_id].resolve_skill(clean, pack_id=pack_id)
        if p_entry is not None:
            content = _WS_PACK_FILES.get((ws_id, pack_id), {}).get(f"packs/{pack_id}/skills/{p_entry.name}.md")
            if content is not None:
                return p_entry, content
    return None


async def list_workspace_authored_skills(session: AsyncSession | None, workspace_id: int, pack_id: str | None = None) -> tuple[SkillIndexEntry, ...]:
    await _hydrate_workspace_overlays(session, int(workspace_id))
    return list_workspace_authored_skill_entries_sync(int(workspace_id), pack_id=pack_id)


def list_workspace_authored_skill_entries_sync(workspace_id: int, pack_id: str | None = None) -> tuple[SkillIndexEntry, ...]:
    ws_id, merged = int(workspace_id), {}
    if pack_id and ws_id in _WS_PACK_OVERLAYS:
        for entry in _WS_PACK_OVERLAYS[ws_id].list_skills_for_pack(pack_id):
            merged[entry.name] = entry
    if ws_id in _WS_SKILL_OVERLAYS:
        for entry in _WS_SKILL_OVERLAYS[ws_id].all():
            merged[entry.name] = entry
    return tuple(merged.values())


def overlay_workspace_skills(reg_skills: list[SkillIndexEntry], workspace_id: int | None, pack_id: str | None = None) -> list[SkillIndexEntry]:
    if workspace_id is None:
        return reg_skills
    ws_entries = list_workspace_authored_skill_entries_sync(int(workspace_id), pack_id=pack_id)
    if not ws_entries:
        return reg_skills
    by_name = {sk.name: sk for sk in reg_skills}
    for ws_sk in ws_entries:
        by_name[ws_sk.name] = ws_sk
    return list(by_name.values())


def resolve_workspace_authored_pack_contract(workspace_id: int, pack_id: str | None) -> PackContract | None:
    if not pack_id:
        return None
    if (overlay_contract := resolve_workspace_pack_overlay_contract(int(workspace_id), pack_id)) is not None:
        return overlay_contract
    pack_reg = _WS_PACK_OVERLAYS.get(int(workspace_id))
    return pack_reg.get(pack_id) if pack_reg is not None else None


async def _load_existing_pack_files(store: AuthoredStore, ws_id: int, pack_id: str, session: AsyncSession | None = None) -> dict[str, str]:
    docs = await _batch_load_authored_docs(session or getattr(store, "session", None), store, ws_id, prefixes=(f"packs/{pack_id}/",))
    return {doc.path: doc.content for doc in docs}


async def prepare_skill_proposal(session: AsyncSession, ctx: Any, op_name: str, params: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    try:
        args = SkillWriteArgs.model_validate(params)
        norm_path, skill_name, _entry = validate_skill_markdown(args.content, expected_name=args.name, file_path=args.file_path, plugin_id=f"authored:ws-{ws_id}")
    except AuthoringValidationError as exc:
        return exc.to_error_dict()
    existing = await get_authored_store(session).get(ws_id, norm_path)
    if err := check_doc_op_preconditions(existing, op_name=op_name, kind="skill", path_label=norm_path, id_hint={"name": skill_name, "file_path": norm_path}, expected_version=args.expected_version):
        return err
    return build_prep_result(
        kind="skill", op_name=op_name, title_id=skill_name,
        summary=f"{'创建' if op_name == 'create' else '更新'}声明式技能 {norm_path}",
        file_path=norm_path, before_content=existing.content if existing else None,
        after_content=args.content, before_version=existing.version if existing else None,
    )


async def prepare_pack_proposal(session: AsyncSession, ctx: Any, op_name: str, params: dict[str, Any]) -> dict[str, Any]:
    ws_id, store = _ws_id(ctx), get_authored_store(session)
    try:
        args = PackWriteArgs.model_validate(params)
        target_id = (args.pack_id or "").strip() or (args.manifest or {}).get("id")
        if not target_id and args.file_path and "/" in args.file_path:
            parts = args.file_path.strip().split("/")
            if len(parts) >= 2 and parts[0] == "packs":
                target_id = parts[1]
        existing_files = await _load_existing_pack_files(store, ws_id, str(target_id), session=session) if target_id else {}
        pack_id, stored_by_path, pack_json_text, _loaded = validate_pack_payload(
            pack_id=args.pack_id, file_path=args.file_path, content=args.content, manifest=args.manifest,
            files=args.files, existing_files=existing_files or None, is_update=(op_name == "update"),
        )
    except AuthoringValidationError as exc:
        return exc.to_error_dict()
    manifest_path = f"packs/{pack_id}/pack.json"
    existing_manifest = await store.get(ws_id, manifest_path)
    if err := check_doc_op_preconditions(existing_manifest, op_name=op_name, kind="pack", path_label=pack_id, id_hint={"pack_id": pack_id}, expected_version=args.expected_version):
        return err
    return build_prep_result(
        kind="pack", op_name=op_name, title_id=pack_id,
        summary=f"{'创建' if op_name == 'create' else '更新'}声明式行业 Pack {pack_id}（{len(stored_by_path)} 个文件）",
        file_path=manifest_path, before_content=existing_manifest.content if existing_manifest else None,
        after_content=pack_json_text, before_version=existing_manifest.version if existing_manifest else None,
    )


async def prepare_profile_doc_proposal(session: AsyncSession, ctx: Any, op_name: str, params: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    try:
        args = ProfileDocWriteArgs.model_validate(params)
        norm_path, content = validate_profile_doc_payload(file_path=args.file_path, content=args.content)
    except AuthoringValidationError as exc:
        return exc.to_error_dict()
    existing = await get_authored_store(session).get(ws_id, norm_path)
    if err := check_doc_op_preconditions(existing, op_name=op_name, kind="profile_doc", path_label=norm_path, id_hint={"file_path": norm_path}, expected_version=args.expected_version):
        return err
    return build_prep_result(
        kind="profile_doc", op_name=op_name, title_id=norm_path,
        summary=f"{'创建' if op_name == 'create' else '更新'}作者层配置文档 {norm_path}",
        file_path=norm_path, before_content=existing.content if existing else None,
        after_content=content, before_version=existing.version if existing else None,
    )


async def _write_skill_op(session: AsyncSession, ctx: Any, params: Any, *, op_name: str) -> dict[str, Any]:
    ws_id, store = _ws_id(ctx), get_authored_store(session)
    args = params if isinstance(params, SkillWriteArgs) else SkillWriteArgs.model_validate(params)
    norm_path, skill_name, entry = validate_skill_markdown(args.content, expected_name=args.name, file_path=args.file_path, plugin_id=f"authored:ws-{ws_id}")
    existing = await store.get(ws_id, norm_path)
    if (op_name == "create" and existing is not None) or (op_name == "update" and existing is None):
        raise ValueError(f"Skill {norm_path!r} state mismatch for op={op_name}")
    doc = await store.put(ws_id, norm_path, args.content, expected_version=args.expected_version)
    _upsert_ws_skill_overlay(ws_id, entry, doc.content)
    diff_fields, file_diff = build_file_diff_preview(file_path=norm_path, resource_kind="skill", op=op_name, before_content=existing.content if existing else None, after_content=doc.content, before_version=existing.version if existing else None)
    before_snap: dict[str, Any] = {"op": op_name, "file_path": norm_path, "skill_name": skill_name, "existed": existing is not None, **(chunk_text(existing.content) if existing else {})}
    return {"ok": True, "name": skill_name, "file_path": norm_path, "version": doc.version, "file_diff": file_diff, "diff_fields": diff_fields, "summary": f"已{'创建' if op_name == 'create' else '更新'}技能 {norm_path} (v{doc.version})", "target_ref": f"skill:{norm_path}", "before": before_snap, "after": {"file_path": norm_path, "skill_name": skill_name, "version": doc.version, "content_sha256": doc.content_sha256}, "client_effects": [{"type": "refresh_context"}]}


async def create_skill_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await _write_skill_op(session, ctx, params, op_name="create")


async def update_skill_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await _write_skill_op(session, ctx, params, op_name="update")


async def undo_skill_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id, store = _ws_id(ctx), get_authored_store(session)
    norm_path = str(before.get("file_path") or "").strip()
    skill_name = str(before.get("skill_name") or PurePosixPath(norm_path).stem).strip()
    if not before.get("existed"):
        if norm_path:
            await store.delete(ws_id, norm_path)
        if skill_name:
            _remove_ws_skill_overlay(ws_id, skill_name)
    elif norm_path and (prev_content := unchunk_text(before)) is not None:
        _n, _s, entry = validate_skill_markdown(prev_content, expected_name=skill_name, file_path=norm_path, plugin_id=f"authored:ws-{ws_id}")
        doc = await store.put(ws_id, norm_path, prev_content)
        _upsert_ws_skill_overlay(ws_id, entry, doc.content)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def _write_pack_op(session: AsyncSession, ctx: Any, params: Any, *, op_name: str) -> dict[str, Any]:
    ws_id, store = _ws_id(ctx), get_authored_store(session)
    args = params if isinstance(params, PackWriteArgs) else PackWriteArgs.model_validate(params)
    target_id = (args.pack_id or "").strip() or (args.manifest or {}).get("id")
    existing_files = await _load_existing_pack_files(store, ws_id, str(target_id)) if target_id else {}
    pack_id, stored_by_path, pack_json_text, loaded = validate_pack_payload(pack_id=args.pack_id, file_path=args.file_path, content=args.content, manifest=args.manifest, files=args.files, existing_files=existing_files or None, is_update=(op_name == "update"))
    if not existing_files and op_name == "update":
        existing_files = await _load_existing_pack_files(store, ws_id, pack_id)
    manifest_path = f"packs/{pack_id}/pack.json"
    existing_manifest = await store.get(ws_id, manifest_path)
    if (op_name == "create" and existing_manifest is not None) or (op_name == "update" and existing_manifest is None):
        raise ValueError(f"Pack {pack_id!r} state mismatch for op={op_name}")
    written_version = 1
    for path, body in sorted(stored_by_path.items()):
        doc = await store.put(ws_id, path, body)
        if path == manifest_path:
            written_version = doc.version
    _upsert_ws_pack_overlay(ws_id, loaded, stored_by_path)
    diff_fields, file_diff = build_file_diff_preview(file_path=manifest_path, resource_kind="pack", op=op_name, before_content=existing_manifest.content if existing_manifest else None, after_content=pack_json_text, before_version=existing_manifest.version if existing_manifest else None)
    before_snap = {"op": op_name, "pack_id": pack_id, "existed": bool(existing_files), "created_paths": [p for p in stored_by_path if p not in existing_files], "before_files": {p: chunk_text(txt) for p, txt in existing_files.items()}}
    return {"ok": True, "pack_id": pack_id, "file_path": manifest_path, "version": written_version, "file_diff": file_diff, "diff_fields": diff_fields, "summary": f"已{'创建' if op_name == 'create' else '更新'}行业 Pack {pack_id} (v{written_version})", "target_ref": f"pack:{pack_id}", "before": before_snap, "after": {"pack_id": pack_id, "file_path": manifest_path, "version": written_version, "files": sorted(stored_by_path.keys())}, "client_effects": [{"type": "refresh_context"}]}


async def create_pack_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    frozen("custom_pack")


async def update_pack_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    frozen("custom_pack")


async def undo_pack_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id, store = _ws_id(ctx), get_authored_store(session)
    pack_id = str(before.get("pack_id") or "").strip()
    for created_p in before.get("created_paths") or []:
        await store.delete(ws_id, str(created_p))
    if not before.get("existed"):
        if pack_id:
            for leftover in await store.list_paths(ws_id, prefix=f"packs/{pack_id}/"):
                await store.delete(ws_id, leftover)
            _remove_ws_pack_overlay(ws_id, pack_id)
    else:
        restored_rel: dict[str, str] = {}
        for p, chunk_obj in (before.get("before_files") or {}).items():
            if isinstance(chunk_obj, dict) and (txt := unchunk_text(chunk_obj)) is not None:
                await store.put(ws_id, str(p), txt)
                restored_rel[str(p).split(f"packs/{pack_id}/", 1)[1]] = txt
        if pack_id and restored_rel:
            _pid, stored, _raw, loaded = validate_pack_payload(pack_id=pack_id, files=restored_rel, is_update=True)
            _upsert_ws_pack_overlay(ws_id, loaded, stored)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def _write_profile_doc_op(session: AsyncSession, ctx: Any, params: Any, *, op_name: str) -> dict[str, Any]:
    ws_id, store = _ws_id(ctx), get_authored_store(session)
    args = params if isinstance(params, ProfileDocWriteArgs) else ProfileDocWriteArgs.model_validate(params)
    norm_path, content = validate_profile_doc_payload(file_path=args.file_path, content=args.content)
    if norm_path.startswith("packs/"):
        frozen("custom_pack")
    existing = await store.get(ws_id, norm_path)
    if (op_name == "create" and existing is not None) or (op_name == "update" and existing is None):
        raise ValueError(f"Profile document {norm_path!r} state mismatch for op={op_name}")
    doc = await store.put(ws_id, norm_path, content, expected_version=args.expected_version)
    diff_fields, file_diff = build_file_diff_preview(file_path=norm_path, resource_kind="profile_doc", op=op_name, before_content=existing.content if existing else None, after_content=doc.content, before_version=existing.version if existing else None)
    before_snap: dict[str, Any] = {"op": op_name, "file_path": norm_path, "existed": existing is not None, **(chunk_text(existing.content) if existing else {})}
    return {"ok": True, "file_path": norm_path, "version": doc.version, "file_diff": file_diff, "diff_fields": diff_fields, "summary": f"已{'创建' if op_name == 'create' else '更新'}作者层文档 {norm_path} (v{doc.version})", "target_ref": f"profile_doc:{norm_path}", "before": before_snap, "after": {"file_path": norm_path, "version": doc.version, "content_sha256": doc.content_sha256}, "client_effects": [{"type": "refresh_context"}]}


async def create_profile_doc_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await _write_profile_doc_op(session, ctx, params, op_name="create")


async def update_profile_doc_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await _write_profile_doc_op(session, ctx, params, op_name="update")


async def undo_profile_doc_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id, store = _ws_id(ctx), get_authored_store(session)
    norm_path = str(before.get("file_path") or "").strip()
    if not before.get("existed"):
        if norm_path:
            await store.delete(ws_id, norm_path)
    elif norm_path and (prev_content := unchunk_text(before)) is not None:
        await store.put(ws_id, norm_path, prev_content)
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def list_authored_skills_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, limit: int = 20, **_kw: Any) -> list[dict[str, Any]]:
    ws_id, store, q = _ws_id(ctx), get_authored_store(session), str((filters or {}).get("query") or "").strip().lower()
    out: list[dict[str, Any]] = []
    for doc in await _batch_load_authored_docs(session, store, ws_id, prefixes=("skills/",)):
        if not doc.path.endswith(".md"):
            continue
        try:
            _n, s_name, entry = validate_skill_markdown(doc.content, file_path=doc.path, plugin_id=f"authored:ws-{ws_id}")
        except AuthoringValidationError:
            continue
        if q and q not in s_name.lower() and q not in entry.description.lower() and q not in entry.title.lower():
            continue
        out.append({"name": s_name, "file_path": doc.path, "title": entry.title, "description": entry.description, "command": entry.command, "tags": list(entry.tags), "version": doc.version, "source": "authored"})
        if len(out) >= limit:
            break
    return out


async def get_authored_skill_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    ws_id, raw = _ws_id(ctx), str(resource_id or "").strip().lstrip("/")
    rel = raw if raw.startswith("skills/") else f"skills/{raw}.md"
    if not raw or (doc := await get_authored_store(session).get(ws_id, rel)) is None:
        return None
    _n, s_name, entry = validate_skill_markdown(doc.content, file_path=rel, plugin_id=f"authored:ws-{ws_id}")
    return {"name": s_name, "file_path": rel, "title": entry.title, "description": entry.description, "command": entry.command, "tags": list(entry.tags), "version": doc.version, "content": doc.content, "source": "authored"}


async def list_authored_packs_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, limit: int = 20, **_kw: Any) -> list[dict[str, Any]]:
    ws_id, store, q = _ws_id(ctx), get_authored_store(session), str((filters or {}).get("query") or "").strip().lower()
    docs = await _batch_load_authored_docs(session, store, ws_id, prefixes=("packs/",))
    by_pack: dict[str, dict[str, AuthoredDoc]] = {}
    for doc in docs:
        parts = doc.path.split("/")
        if len(parts) >= 3:
            by_pack.setdefault(parts[1], {})[doc.path] = doc
    out: list[dict[str, Any]] = []
    for pack_id, pack_docs in by_pack.items():
        manifest_path = f"packs/{pack_id}/pack.json"
        if (doc := pack_docs.get(manifest_path)) is None:
            continue
        try:
            files_map = {k.split(f"packs/{pack_id}/", 1)[1]: d.content for k, d in pack_docs.items()}
            pid, _s, _r, loaded = validate_pack_payload(pack_id=pack_id, files=files_map, is_update=True)
        except AuthoringValidationError:
            continue
        m = loaded.manifest
        if q and q not in pid.lower() and q not in m.name_zh.lower() and q not in m.name_en.lower():
            continue
        out.append({"id": pid, "file_path": manifest_path, "name_zh": m.name_zh, "name_en": m.name_en, "industry_key": m.industry_key, "pack_skills": list(m.pack_skills), "allowed_tools": list(m.allowed_tools), "version": doc.version, "source": "authored"})
        if len(out) >= limit:
            break
    return out


async def get_authored_pack_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    ws_id, clean = _ws_id(ctx), str(resource_id or "").strip()
    if not clean:
        return None
    pid = clean.split("/")[1] if clean.startswith("packs/") and "/" in clean else clean
    store = get_authored_store(session)
    if (manifest_doc := await store.get(ws_id, f"packs/{pid}/pack.json")) is None:
        return None
    files_map = await _load_existing_pack_files(store, ws_id, pid, session=session)
    _pid, stored, _r, loaded = validate_pack_payload(pack_id=pid, files={k.split(f"packs/{pid}/", 1)[1]: v for k, v in files_map.items()}, is_update=True)
    m = loaded.manifest
    return {"id": pid, "file_path": f"packs/{pid}/pack.json", "name_zh": m.name_zh, "name_en": m.name_en, "industry_key": m.industry_key, "pack_skills": list(m.pack_skills), "allowed_tools": list(m.allowed_tools), "version": manifest_doc.version, "files": sorted(stored.keys()), "content": manifest_doc.content, "source": "authored"}


async def list_profile_docs_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, limit: int = 20, **_kw: Any) -> list[dict[str, Any]]:
    ws_id, store, prefix = _ws_id(ctx), get_authored_store(session), str((filters or {}).get("prefix") or "").strip()
    out: list[dict[str, Any]] = []
    for doc in await _batch_load_authored_docs(session, store, ws_id, prefixes=(prefix,)):
        if not prefix and (doc.path.startswith("skills/") or doc.path.startswith("packs/")):
            continue
        out.append({"file_path": doc.path, "version": doc.version, "content_sha256": doc.content_sha256, "content": doc.content})
        if len(out) >= limit:
            break
    return out


async def get_profile_doc_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    raw = str(resource_id or "").strip()
    doc = await get_authored_store(session).get(_ws_id(ctx), raw) if raw else None
    return {"file_path": doc.path, "version": doc.version, "content_sha256": doc.content_sha256, "content": doc.content} if doc is not None else None


def register_authoring_runtime_hooks() -> None:
    resource_tools.register_resource_proposal_preparer("skill", prepare_skill_proposal)
    resource_tools.register_resource_proposal_preparer("pack", prepare_pack_proposal)
    resource_tools.register_resource_proposal_preparer("pack_overlay", prepare_pack_overlay_proposal)
    resource_tools.register_resource_proposal_preparer("profile_doc", prepare_profile_doc_proposal)
    resource_tools.register_workspace_pack_resolver(resolve_workspace_authored_pack_contract)
    register_workspace_overlay_provider(get_cached_workspace_pack_overlay)
    skill_tool.register_workspace_skill_overlay(resolve_workspace_authored_skill, list_workspace_authored_skills)
    hitl_tools.register_workspace_pack_resolver(resolve_workspace_authored_pack_contract)


register_authoring_runtime_hooks()

AUTHORING_PLUGIN = CapabilityPlugin(
    id="authoring",
    description="Declarative Creation Mode for workspace-scoped skills, packs, and profile documents (T2 + diff preview + undo).",
    resources=(
        ResourceKind(
            kind="skill", description="工作区声明式自定义技能（skills/*.md，YAML Frontmatter + Markdown 指令，T2 审批热加载 + 撤销）。",
            item_model=SkillItemModel, list_handler=list_authored_skills_res, get_handler=get_authored_skill_res,
            ops={
                "create": OpSpec(name="create", args_model=SkillWriteArgs, risk="T2", handler=create_skill_op, undo=undo_skill_op, ui_navigate="/plugins", description="创建工作区专属声明式技能（T2 审批后热加载）。"),
                "update": OpSpec(name="update", args_model=SkillWriteArgs, risk="T2", handler=update_skill_op, undo=undo_skill_op, ui_navigate="/plugins", description="更新工作区专属声明式技能（T2 审批与前后 Diff 预览）。"),
            },
        ),
        ResourceKind(
            kind="pack", description="工作区声明式行业能力包（packs/<id>/pack.json + 技能与考纲，T2 审批热加载 + 撤销）。",
            item_model=PackItemModel, list_handler=list_authored_packs_res, get_handler=get_authored_pack_res,
            ops={
                "create": OpSpec(name="create", args_model=PackWriteArgs, risk="T2", handler=create_pack_op, undo=undo_pack_op, ui_navigate="/plugins", description="创建工作区专属声明式 Pack（T2 审批后热加载）。"),
                "update": OpSpec(name="update", args_model=PackWriteArgs, risk="T2", handler=update_pack_op, undo=undo_pack_op, ui_navigate="/plugins", description="更新工作区专属声明式 Pack（T2 审批与前后 Diff 预览）。"),
            },
        ),
        ResourceKind(
            kind="profile_doc", description="工作区作者层声明式配置文档（agent.md、settings.yaml 等，T2 审批 + Diff 预览 + 撤销）。",
            item_model=ProfileDocItemModel, list_handler=list_profile_docs_res, get_handler=get_profile_doc_res,
            ops={
                "create": OpSpec(name="create", args_model=ProfileDocWriteArgs, risk="T2", handler=create_profile_doc_op, undo=undo_profile_doc_op, ui_navigate="/twin", description="创建工作区作者层声明式文档（T2 审批）。"),
                "update": OpSpec(name="update", args_model=ProfileDocWriteArgs, risk="T2", handler=update_profile_doc_op, undo=undo_profile_doc_op, ui_navigate="/twin", description="更新工作区作者层声明式文档（T2 审批与 Diff 预览）。"),
            },
        ),
        PACK_OVERLAY_RESOURCE_KIND,
    ),
)

__all__ = [
    "AUTHORING_PLUGIN", "PackItemModel", "PackWriteArgs", "ProfileDocItemModel", "ProfileDocWriteArgs",
    "SkillItemModel", "SkillWriteArgs", "clear_authoring_overlays", "get_workspace_pack_registry",
    "get_workspace_skill_registry", "list_workspace_authored_skill_entries_sync", "list_workspace_authored_skills",
    "overlay_workspace_skills", "register_authoring_runtime_hooks", "resolve_workspace_authored_pack_contract",
    "resolve_workspace_authored_skill",
]
