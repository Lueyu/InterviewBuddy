"""Project API Pydantic schemas, repository URL helpers, view serializers, and upsert helpers."""
from __future__ import annotations

import sys
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.project.context import project_kind, project_profile
from app.domains.project.static_analyzer import coverage_for_scan
from app.models.project import Project, ProjectScan
from app.models.workspace import Workspace


def _parent_attr(name: str, default: Any) -> Any:
    """Resolve an attribute on ``app.api.v1.projects`` at call time so monkeypatches propagate."""
    mod = sys.modules.get("app.api.v1.projects")
    return getattr(mod, name, default) if mod is not None else default


class ProjectProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    background: str = Field(default="", max_length=5000)
    role: str = Field(default="", max_length=5000)
    responsibilities: str = Field(default="", max_length=5000)
    stack: str = Field(default="", max_length=5000)
    decisions: str = Field(default="", max_length=5000)
    challenges: str = Field(default="", max_length=5000)
    outcomes: str = Field(default="", max_length=5000)
    boundaries: str = Field(default="", max_length=5000)


class ProjectProfileIn(BaseModel):
    profile: ProjectProfile


class ProjectIn(BaseModel):
    name: str = Field(default="", max_length=120)
    repo_url: str | None = None  # https://github.com/owner/repo 或 https://gitcode.com/owner/repo
    owner: str | None = None
    repo: str | None = None
    branch: str | None = None
    description: str | None = None
    kind: Literal["github", "gitcode", "manual"] = "github"
    profile: ProjectProfile = Field(default_factory=ProjectProfile)

    @field_validator("name")
    @classmethod
    def nonblank_name(cls, value: str) -> str:
        value = value.strip()
        return value


class ProjectScanUrlIn(BaseModel):
    url: str = Field(min_length=4, max_length=2048)
    role_hint: str | None = Field(default=None, max_length=160)
    name: str | None = Field(default=None, max_length=120)
    acknowledge_source_transfer: bool = False


class ProjectImportTextIn(BaseModel):
    text: str = Field(min_length=20, max_length=60000)
    source_platform: str = Field(default="pasted_text", max_length=40)
    role_hint: str | None = Field(default=None, max_length=160)
    name: str | None = Field(default=None, max_length=120)
    source_url: str | None = Field(default=None, max_length=2048)
    split_multiple: bool = True
    allow_external_model: bool = Field(default=False, strict=True)


class ProjectResyncIn(BaseModel):
    acknowledge_source_transfer: bool = False


# 仓库宿主注册表: prefixes 用于从 URL 识别 provider, home 用于补全默认仓库地址。
_PROVIDERS = {
    "github": {
        "label": "GitHub",
        "home": "https://github.com",
        "prefixes": ("https://github.com/", "http://github.com/", "git@github.com:"),
    },
    "gitcode": {
        "label": "GitCode",
        "home": "https://gitcode.com",
        "prefixes": ("https://gitcode.com/", "http://gitcode.com/", "git@gitcode.com:"),
    },
}


def _detect_provider(url: str) -> str | None:
    for name, cfg in _PROVIDERS.items():
        if any(url.startswith(prefix) for prefix in cfg["prefixes"]):
            return name
    return None


def _parse_repo_url(p_in: ProjectIn) -> tuple[str, str, str]:
    """返回 (provider, owner, repo)。有 repo_url 时按 URL 识别宿主(优先于 kind)。"""
    if p_in.owner and p_in.repo:
        provider = p_in.kind if p_in.kind in _PROVIDERS else "github"
        return provider, p_in.owner.strip(), p_in.repo.strip()
    url = (p_in.repo_url or "").strip().rstrip("/").removesuffix(".git")
    provider = _detect_provider(url)
    if provider is None:
        raise HTTPException(
            status_code=422,
            detail=f"无法从 '{p_in.repo_url}' 解析 owner/repo; 请给 GitHub/GitCode 仓库链接或 owner+repo",
        )
    for prefix in _PROVIDERS[provider]["prefixes"]:
        if url.startswith(prefix):
            url = url[len(prefix):]
            break
    parts = [x for x in url.split("/") if x]
    if len(parts) != 2:
        raise HTTPException(
            status_code=422,
            detail=f"无法从 '{p_in.repo_url}' 解析 owner/repo; 请给 GitHub/GitCode 仓库链接或 owner+repo",
        )
    return provider, parts[0], parts[1]


async def _get_project(session: AsyncSession, ws: Workspace, project_id: int) -> Project:
    p = (
        await session.execute(
            select(Project).where(
                Project.id == project_id,
                Project.workspace_id == ws.id,
                Project.archived_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if not p:
        raise HTTPException(status_code=404, detail="项目不存在或已归档。")
    return p


def _project_view(p: Project) -> dict:
    kind_fn = _parent_attr("project_kind", project_kind)
    profile_fn = _parent_attr("project_profile", project_profile)
    meta = p.meta or {}
    return {
        "id": p.id,
        "name": p.name,
        "kind": kind_fn(p),
        "profile": profile_fn(p),
        "repo_url": p.repo_url,
        "owner": p.owner,
        "repo": p.repo,
        "branch": p.branch,
        "description": meta.get("description"),
        "status": p.status,
        "last_commit_sha": p.last_commit_sha,
        "last_scanned_at": p.last_scanned_at.isoformat() if p.last_scanned_at else None,
        "latest_scan": None,
        "findings": None,
        "meta": meta,
    }


def _scan_view(s: ProjectScan | None) -> dict | None:
    if not s:
        return None
    coverage_fn = _parent_attr("coverage_for_scan", coverage_for_scan)
    return {
        "id": s.id,
        "status": s.status,
        "commit_sha": s.commit_sha,
        "stats": {key: value for key, value in (s.stats or {}).items() if key != "matrix"}
        | {"coverage": coverage_fn(s.stats)},
        "error": s.error,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


async def _upsert_scanned_project_and_memories(
    session: AsyncSession,
    ws: Workspace,
    dossier: dict,
    *,
    project_id: int | None = None,
    repo_url: str = "",
    owner: str = "",
    repo: str = "",
    kind: str = "ephemeral_upload",
    name_override: str | None = None,
) -> tuple[Project, list[dict]]:
    from app.domains.project.import_persistence import upsert_scanned_project_and_memories

    get_project_fn = _parent_attr("_get_project", _get_project)
    if project_id is not None:
        await get_project_fn(session, ws, project_id)
    return await upsert_scanned_project_and_memories(
        session,
        ws,
        dossier,
        project_id=project_id,
        repo_url=repo_url,
        owner=owner,
        repo=repo,
        kind=kind,
        name_override=name_override,
    )


__all__ = [
    "ProjectImportTextIn",
    "ProjectIn",
    "ProjectProfile",
    "ProjectProfileIn",
    "ProjectResyncIn",
    "ProjectScanUrlIn",
    "_PROVIDERS",
    "_detect_provider",
    "_get_project",
    "_parent_attr",
    "_parse_repo_url",
    "_project_view",
    "_scan_view",
    "_upsert_scanned_project_and_memories",
]
