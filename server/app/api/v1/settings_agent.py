"""Settings Agent Instructions (`agent.md`) and Workspace Authored Skills (`skills/*.md`) endpoints."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy.engine import PolicyEngine, PolicyTarget
from app.api.deps import get_session, get_workspace, get_workspace_principal, require_auth
from app.domains.authoring.plugin import (
    _batch_load_authored_docs,
    _remove_ws_skill_overlay,
    _upsert_ws_skill_overlay,
)
from app.domains.authoring.validators import (
    SAFE_ID_RE,
    AuthoringValidationError,
    chunk_text,
    validate_skill_markdown,
)
from app.domains.config_control.audit import record_config_audit, undo_config_audit
from app.domains.config_control.web_search_policy import (
    apply_web_search_enabled_setting,
    get_web_search_enabled_setting,
    serialize_web_search_policy,
)
from app.domains.learning.agent_md_sections import (
    MAX_AGENT_MD_COMBINED_CHARS,
    build_default_agent_md,
    parse_agent_md_sections,
    update_agent_md_raw,
)
from app.models import ConfigAuditLog, Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.runtime.spend_fuse import get_spend_fuse_status
from app.platform.workspace.authored_store import (
    AuthoredSecretRejectedError,
    AuthoredVersionConflictError,
    get_authored_store,
)

router = APIRouter(tags=["settings"])


def _to_policy_principal(ws: Workspace, auth: AuthenticatedPrincipal | None) -> PolicyPrincipal:
    raw_tier = str(getattr(auth, "account_tier", "standard") or "standard")
    tier: Literal["standard", "developer"] = "developer" if raw_tier == "developer" else "standard"
    return PolicyPrincipal(
        is_owner=bool(getattr(auth, "is_owner", False)),
        is_demo=bool(ws.is_demo or ws.slug == "demo"),
        channel="web",
        account_id=getattr(auth, "account_id", None),
        workspace_id=ws.id,
        auth_method=str(getattr(auth, "auth_method", "pat") or "pat"),
        account_tier=tier,
    )


class RawAgentMdBody(BaseModel):
    content: str = Field(..., min_length=1, max_length=20_000)
    expected_version: int | None = Field(default=None, ge=0)
    summary: str = Field(default="通过设置页更新 agent.md", max_length=160)


class AgentMdUndoBody(BaseModel):
    audit_id: int = Field(..., ge=1)


class AuthoredSkillUpsertBody(BaseModel):
    content: str = Field(..., min_length=1, max_length=200_000)
    expected_version: int | None = Field(default=None, ge=0)


class WebSearchPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


async def _serialize_agent_md_snapshot(session: AsyncSession, ws: Workspace) -> dict[str, Any]:
    store = get_authored_store(session)
    doc = await store.get(ws.id, "agent.md")
    default_tpl = await build_default_agent_md(session, ws.id)
    raw = doc.content if doc is not None else ""
    parsed = parse_agent_md_sections(raw)
    return {
        "path": "agent.md",
        "exists": doc is not None,
        "content": raw,
        "version": doc.version if doc is not None else 0,
        "char_count": len(raw),
        "max_chars": MAX_AGENT_MD_COMBINED_CHARS,
        "explain_style": parsed["explain_style"],
        "exam_rubric": parsed["exam_rubric"],
        "default_template": default_tpl,
        "readonly": bool(ws.is_demo or ws.slug == "demo"),
        "updated_at": doc.updated_at.isoformat() if (doc is not None and doc.updated_at) else None,
    }


@router.get("/settings/agent-md")
async def get_settings_agent_md(
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    return await _serialize_agent_md_snapshot(session, ws)


@router.put("/settings/agent-md")
async def put_settings_agent_md(
    body: RawAgentMdBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    auth_principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    try:
        res = await update_agent_md_raw(
            session,
            ws.id,
            content=body.content,
            expected_version=body.expected_version,
            principal=_to_policy_principal(ws, auth_principal),
            runtime=RuntimeCapabilities(),
            summary=body.summary,
        )
    except AuthoredVersionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, AuthoredSecretRejectedError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    await session.commit()
    return {**res, "exists": True, "readonly": False}


@router.post("/settings/agent-md/undo")
async def undo_settings_agent_md(
    body: AgentMdUndoBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    auth_principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    principal = _to_policy_principal(ws, auth_principal)
    decision = PolicyEngine().decide(
        principal,
        RuntimeCapabilities(),
        None,
        PolicyTarget(name="twin.agent_md.undo", risk="T1", undo_supported=False, target_kind="resource_op"),
    )
    if decision.kind != "allow":
        raise HTTPException(status_code=403, detail=decision.message)

    audit_row = await session.scalar(
        select(ConfigAuditLog).where(
            ConfigAuditLog.id == body.audit_id,
            ConfigAuditLog.workspace_id == ws.id,
        )
    )
    if audit_row is None:
        raise HTTPException(status_code=404, detail="未找到可撤销的 agent.md 修改记录。")
    if audit_row.target_ref not in ("authored:agent.md", "profile_doc:agent.md"):
        raise HTTPException(status_code=400, detail="该审计记录不属于 agent.md，禁止通过此接口撤销。")

    undo_res = await undo_config_audit(
        session,
        ws,
        body.audit_id,
        is_owner=principal.is_owner,
        account_id=principal.account_id,
    )
    await session.commit()
    snap = await _serialize_agent_md_snapshot(session, ws)
    return {**snap, "undo": undo_res}


@router.get("/settings/authored-skills")
async def list_settings_authored_skills(
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
) -> dict[str, Any]:
    store = get_authored_store(session)
    docs = await _batch_load_authored_docs(session, store, ws.id, prefixes=("skills/",))
    items: list[dict[str, Any]] = []
    for doc in docs:
        if not doc.path.endswith(".md"):
            continue
        try:
            _norm, skill_name, entry = validate_skill_markdown(
                doc.content, file_path=doc.path, plugin_id=f"authored:ws-{ws.id}",
            )
        except AuthoringValidationError:
            continue
        _upsert_ws_skill_overlay(ws.id, entry, doc.content)
        items.append(
            {
                "name": skill_name,
                "file_path": doc.path,
                "title": entry.title,
                "description": entry.description,
                "command": entry.command or f"/{skill_name}",
                "tags": list(entry.tags),
                "version": doc.version,
                "content": doc.content,
                "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
            }
        )
    return {
        "items": items,
        "readonly": bool(ws.is_demo or ws.slug == "demo"),
    }


@router.put("/settings/authored-skills/{skill_name}")
async def upsert_settings_authored_skill(
    skill_name: str,
    body: AuthoredSkillUpsertBody,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    auth_principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    principal = _to_policy_principal(ws, auth_principal)
    decision = PolicyEngine().decide(
        principal,
        RuntimeCapabilities(),
        None,
        PolicyTarget(name="settings.authored_skill.update", risk="T1", undo_supported=True, target_kind="resource_op"),
    )
    if decision.kind != "allow":
        raise HTTPException(status_code=403, detail=decision.message)

    clean = skill_name.strip().lstrip("/").lower()
    try:
        norm_path, validated_name, entry = validate_skill_markdown(
            body.content, expected_name=clean, file_path=f"skills/{clean}.md", plugin_id=f"authored:ws-{ws.id}",
        )
    except AuthoringValidationError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc

    store = get_authored_store(session)
    existing = await store.get(ws.id, norm_path)
    try:
        saved = await store.put(ws.id, norm_path, body.content, expected_version=body.expected_version)
    except AuthoredVersionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _upsert_ws_skill_overlay(ws.id, entry, saved.content)

    before_snap: dict[str, Any] = {
        "_undo_kind": "resource_op",
        "_resource_kind": "skill",
        "_undo_op": "update" if existing is not None else "create",
        "op": "update" if existing is not None else "create",
        "file_path": norm_path,
        "skill_name": validated_name,
        "existed": existing is not None,
        **(chunk_text(existing.content) if existing is not None else {}),
    }
    audit = await record_config_audit(
        session,
        workspace_id=ws.id,
        domain="authoring",
        action="settings.authored_skill.update",
        summary=f"更新工作区自定义技能 {norm_path}",
        risk_tier="T1",
        target_ref=f"skill:{norm_path}",
        before=before_snap,
        after={"file_path": norm_path, "skill_name": validated_name, "version": saved.version},
        undo_supported=True,
        actor_account_id=principal.account_id,
    )
    await session.commit()
    return {
        "name": validated_name,
        "file_path": norm_path,
        "title": entry.title,
        "description": entry.description,
        "command": entry.command or f"/{validated_name}",
        "tags": list(entry.tags),
        "version": saved.version,
        "content": saved.content,
        "audit_id": audit.id,
        "updated_at": saved.updated_at.isoformat() if saved.updated_at else None,
    }


@router.delete("/settings/authored-skills/{skill_name}")
async def delete_settings_authored_skill(
    skill_name: str,
    session: AsyncSession = Depends(get_session),
    ws: Workspace = Depends(get_workspace),
    auth_principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
) -> dict[str, Any]:
    principal = _to_policy_principal(ws, auth_principal)
    decision = PolicyEngine().decide(
        principal,
        RuntimeCapabilities(),
        None,
        PolicyTarget(name="settings.authored_skill.delete", risk="T1", undo_supported=True, target_kind="resource_op"),
    )
    if decision.kind != "allow":
        raise HTTPException(status_code=403, detail=decision.message)

    clean = skill_name.strip().lstrip("/").lower()
    if not SAFE_ID_RE.fullmatch(clean):
        raise HTTPException(status_code=400, detail=f"技能标识格式非法：{skill_name!r}")
    norm_path = f"skills/{clean}.md"
    store = get_authored_store(session)
    existing = await store.get(ws.id, norm_path)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"未找到自定义技能 {norm_path}")
    await store.delete(ws.id, norm_path)
    _remove_ws_skill_overlay(ws.id, clean)

    before_snap: dict[str, Any] = {
        "_undo_kind": "resource_op",
        "_resource_kind": "skill",
        "_undo_op": "update",
        "op": "delete",
        "file_path": norm_path,
        "skill_name": clean,
        "existed": True,
        **chunk_text(existing.content),
    }
    audit = await record_config_audit(
        session,
        workspace_id=ws.id,
        domain="authoring",
        action="settings.authored_skill.delete",
        summary=f"删除工作区自定义技能 {norm_path}",
        risk_tier="T1",
        target_ref=f"skill:{norm_path}",
        before=before_snap,
        after={"file_path": norm_path, "deleted": True},
        undo_supported=True,
        actor_account_id=principal.account_id,
    )
    await session.commit()
    return {"ok": True, "deleted": norm_path, "name": clean, "audit_id": audit.id}


@router.get("/settings/web-search")
async def get_settings_web_search(
    response: Response,
    ws: Workspace = Depends(get_workspace),
    _principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    fuse_status = await get_spend_fuse_status(session)
    return serialize_web_search_policy(ws, spend_fuse_tripped=fuse_status.tripped)


@router.patch("/settings/web-search")
async def patch_settings_web_search(
    response: Response,
    body: WebSearchPolicyUpdate,
    ws: Workspace = Depends(get_workspace),
    principal: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    fuse_status = await get_spend_fuse_status(session)
    before = get_web_search_enabled_setting(ws)
    try:
        updated = apply_web_search_enabled_setting(ws, body.enabled, spend_fuse_tripped=fuse_status.tripped)
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": str(exc)},
        ) from exc
    await record_config_audit(
        session,
        workspace_id=ws.id,
        domain="config_control",
        action="settings.web_search.update",
        summary="开启联网搜索" if body.enabled else "关闭联网搜索",
        risk_tier="T1",
        target_ref="setting:web_search.enabled",
        before={"enabled": before},
        after={"enabled": bool(updated["enabled"])},
        undo_supported=False,
        actor_account_id=principal.account_id,
    )
    await session.commit()
    return updated


__all__ = [
    "AgentMdUndoBody",
    "AuthoredSkillUpsertBody",
    "RawAgentMdBody",
    "WebSearchPolicyUpdate",
    "delete_settings_authored_skill",
    "get_settings_agent_md",
    "get_settings_web_search",
    "list_settings_authored_skills",
    "patch_settings_web_search",
    "put_settings_agent_md",
    "router",
    "undo_settings_agent_md",
    "upsert_settings_authored_skill",
]
