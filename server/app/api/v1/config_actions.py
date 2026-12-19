"""REST endpoints for workspace configuration actions (audit/undo, LLM runtime, workspace GitHub PAT & repos, skill targets)."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import require_pack_capability
from app.api.deps import get_workspace, get_workspace_principal
from app.db import get_session
from app.domains.config_control.receipts import setting_receipt
from app.domains.config_control import (
    delete_workspace_github_pat,
    get_github_connection_status,
    get_llm_runtime_config,
    list_config_audits,
    list_github_repos_for_user,
    record_config_audit,
    save_workspace_github_pat,
    undo_config_audit,
    update_llm_runtime_config,
    update_skill_targets_and_focus,
)
from app.models import Workspace
from app.platform.auth.local_credentials import AuthenticatedPrincipal

Db = Annotated[AsyncSession, Depends(get_session)]
Owner = Annotated[Workspace, Depends(get_workspace)]

router = APIRouter(tags=["config-actions"])


def _resolve_principal(ws: Workspace, principal: AuthenticatedPrincipal | None) -> tuple[bool, int | None]:
    p = principal if isinstance(principal, AuthenticatedPrincipal) else getattr(ws, "_auth_principal", None)
    if isinstance(p, AuthenticatedPrincipal):
        return bool(p.is_owner), p.account_id
    return False, ws.owner_account_id


class LlmRuntimeUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thinking_mode: Literal["auto", "enabled", "disabled"] | None = None
    output_budget_preset: Literal["concise", "standard", "detailed"] | None = None
    max_output_tokens: int | None = Field(default=None, ge=512, le=16000)


class WorkspaceGithubPatBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    token: str = Field(min_length=10, max_length=400)


class SkillTargetPatchItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    skill: str = Field(min_length=1, max_length=120)
    target_level: float | None = Field(default=None, ge=1.0, le=5.0)
    weight_pct: int | None = Field(default=None, ge=1, le=90)
    focus_notes: str | None = Field(default=None, max_length=1000)


class SkillTargetsPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updates: list[SkillTargetPatchItem] = Field(min_length=1, max_length=8)


@router.get("/config-actions/audit")
async def get_config_audit_list(
    session: Db,
    ws: Owner,
    domain: str | None = Query(default=None, max_length=48),
    limit: int = Query(default=25, ge=1, le=100),
):
    return {"items": await list_config_audits(session, ws.id, domain=domain, limit=limit)}


@router.post("/config-actions/audit/{audit_id}/undo")
async def post_undo_config_audit(
    audit_id: int,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    is_owner, account_id = _resolve_principal(ws, principal)
    return await undo_config_audit(session, ws, audit_id, is_owner=is_owner, account_id=account_id)


@router.get("/settings/llm-runtime")
async def get_workspace_llm_runtime(ws: Owner):
    return get_llm_runtime_config(ws)


@router.put("/settings/llm-runtime")
async def put_workspace_llm_runtime(
    body: LlmRuntimeUpdateBody,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    _is_owner, account_id = _resolve_principal(ws, principal)
    await session.refresh(ws, attribute_names=["preferences"], with_for_update=True)
    try:
        before, after = await update_llm_runtime_config(
            session,
            ws,
            thinking_mode=body.thinking_mode,
            output_budget_preset=body.output_budget_preset,
            max_output_tokens=body.max_output_tokens,
            scope="workspace",
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    audit = await record_config_audit(
        session,
        workspace_id=ws.id,
        actor_account_id=account_id,
        domain="models",
        action="set_llm_runtime",
        risk_tier="T1",
        target_ref="workspace",
        summary=" ".join(filter(None, [
            setting_receipt(f"llm_runtime.{key}", after[key])
            for key in ("thinking_mode", "output_budget_preset", "max_output_tokens")
            if getattr(body, key) is not None
        ])) or "模型偏好未更改。",
        before=before,
        after=after,
        undo_supported=True,
    )
    await session.commit()
    return {**after, "audit_id": audit.id}


@router.get("/settings/workspace-github")
async def get_workspace_github_status(
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    require_pack_capability(ws, "repo_scan")
    is_owner, account_id = _resolve_principal(ws, principal)
    return await get_github_connection_status(
        session,
        workspace_id=ws.id,
        account_id=account_id,
        is_owner=is_owner,
    )


@router.put("/settings/workspace-github")
async def put_workspace_github_pat(
    body: WorkspaceGithubPatBody,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    require_pack_capability(ws, "repo_scan")
    _is_owner, account_id = _resolve_principal(ws, principal)
    try:
        result = await save_workspace_github_pat(session, ws.id, body.token)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    await record_config_audit(
        session,
        workspace_id=ws.id,
        actor_account_id=account_id,
        domain="projects",
        action="save_workspace_github_pat",
        risk_tier="T2",
        summary=f"配置工作区 GitHub 访问令牌（{result['token_hint']}）",
        undo_supported=False,
    )
    await session.commit()
    return result


@router.delete("/settings/workspace-github")
async def del_workspace_github_pat(
    session: Db,
    ws: Owner,
    include_oauth: bool = Query(default=False),
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    require_pack_capability(ws, "repo_scan")
    _is_owner, account_id = _resolve_principal(ws, principal)
    res = await delete_workspace_github_pat(
        session,
        ws.id,
        account_id=account_id,
        include_oauth=include_oauth,
    )
    await session.commit()
    return res


@router.get("/projects/github-repos")
async def get_github_repos(
    session: Db,
    ws: Owner,
    q: str = Query(default="", max_length=120),
    limit: int = Query(default=25, ge=1, le=50),
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    require_pack_capability(ws, "repo_scan")
    is_owner, account_id = _resolve_principal(ws, principal)
    return await list_github_repos_for_user(
        session,
        workspace_id=ws.id,
        account_id=account_id,
        is_owner=is_owner,
        query=q,
        limit=limit,
    )


@router.patch("/benchmark/skills/targets")
async def patch_benchmark_skill_targets(
    body: SkillTargetsPatchBody,
    session: Db,
    ws: Owner,
    principal: AuthenticatedPrincipal | None = Depends(get_workspace_principal),
):
    _is_owner, account_id = _resolve_principal(ws, principal)
    try:
        before, after = await update_skill_targets_and_focus(
            session,
            ws,
            [item.model_dump(mode="json") for item in body.updates],
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    audit = await record_config_audit(
        session,
        workspace_id=ws.id,
        actor_account_id=account_id,
        domain="benchmark",
        action="update_benchmark_targets",
        risk_tier="T2",
        summary=f"调整 {len(body.updates)} 个能力域的目标线/权重/考察侧重点",
        before={"skills": before},
        after={"skills": after},
        undo_supported=True,
    )
    await session.commit()
    return {"skills": after, "audit_id": audit.id}
