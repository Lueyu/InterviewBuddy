"""Declarative Tier-A CapabilityPlugin for Link Ingest (`INGEST_PLUGIN`: `jd`, `profile_experience`, `ingest`)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, WorkflowSpec
from app.domains.ingest.workflow import (
    IngestPollArgs,
    IngestSelectReposArgs,
    IngestStartArgs,
    ingest_poll_wf,
    ingest_select_repos_wf,
    ingest_start_wf,
)
from app.models import JdSource, MemoryItem
from app.platform.security.chat_secret_guard import scrub_chat_secrets


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _scrub(val: str | None) -> str:
    return scrub_chat_secrets(val or "").scrubbed_text


class JdItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    company: str | None = None
    role: str | None = None
    source_type: str = "paste"
    status: str = "RAW"


class JdCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=255)
    raw_text: str = Field(min_length=10, max_length=40_000)
    company: str | None = Field(default=None, max_length=160)
    role: str | None = Field(default=None, max_length=160)
    level: str | None = Field(default=None, max_length=16)
    source_type: Literal["paste", "file", "url"] = "paste"
    source_url: str | None = Field(default=None, max_length=2048)


class JdDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jd_id: int = Field(gt=0)


class ProfileExperienceItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    organization: str | None = None
    role: str | None = None
    period: str | None = None
    summary: str = ""
    provenance: str = "user_statement"


class ProfileExperienceCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=200)
    summary: str = Field(min_length=8, max_length=6000)
    organization: str | None = Field(default=None, max_length=160)
    role: str | None = Field(default=None, max_length=160)
    period: str | None = Field(default=None, max_length=80)
    highlights: list[str] = Field(default_factory=list, max_length=10)
    source_url: str | None = Field(default=None, max_length=2048)


class ProfileExperienceDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    experience_id: int = Field(gt=0)


def _serialize_jd(row: JdSource) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "company": row.company,
        "role": row.role,
        "level": row.level,
        "source_type": row.source_type,
        "status": row.status,
        "raw_text": row.raw_text,
        "parsed": row.parsed,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _serialize_experience(row: MemoryItem) -> dict[str, Any]:
    meta = dict(row.meta or {})
    return {
        "id": row.id,
        "title": str(meta.get("title") or row.content[:60]),
        "organization": meta.get("organization"),
        "role": meta.get("role"),
        "period": meta.get("period"),
        "highlights": list(meta.get("highlights") or []),
        "summary": row.content,
        "source_url": meta.get("source_url") or row.source_ref,
        "provenance": str(meta.get("provenance") or "user_statement"),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def list_jds_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    f = filters or {}
    rows = (
        await session.scalars(
            select(JdSource).where(JdSource.workspace_id == _ws_id(ctx)).order_by(JdSource.id.desc()).limit(40)
        )
    ).all()
    q = str(f.get("query") or "").strip().lower()
    if q:
        rows = [r for r in rows if q in (r.title or "").lower() or q in (r.company or "").lower() or q in (r.raw_text or "").lower()]
    return [_serialize_jd(r) for r in rows]


async def get_jd_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    try:
        jid = int(resource_id)
    except (TypeError, ValueError):
        return None
    row = await session.scalar(select(JdSource).where(JdSource.id == jid, JdSource.workspace_id == _ws_id(ctx)).limit(1))
    return _serialize_jd(row) if row is not None else None


async def create_jd_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, JdCreateArgs) else JdCreateArgs.model_validate(params)
    row = JdSource(
        workspace_id=_ws_id(ctx),
        title=_scrub(args.title.strip())[:255],
        company=_scrub(args.company.strip())[:160] if args.company else None,
        role=_scrub(args.role.strip())[:160] if args.role else None,
        level=args.level.strip()[:16] if args.level else None,
        source_type=args.source_type,
        raw_text=_scrub(args.raw_text.strip()),
        parsed={"url": args.source_url} if args.source_url else None,
        status="RAW",
    )
    session.add(row)
    await session.flush()
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync_after_commit

    schedule_workspace_asset_sync_after_commit(session, _ws_id(ctx))
    return {
        "ok": True,
        "jd_id": row.id,
        "summary": f"已保存岗位 JD：{row.title}",
        "target_ref": f"jd:{row.id}",
        "before": {"jd_id": row.id},
        "after": _serialize_jd(row),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_create_jd(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    jid = before.get("jd_id")
    if jid:
        row = await session.scalar(select(JdSource).where(JdSource.id == int(jid), JdSource.workspace_id == _ws_id(ctx)))
        if row is not None:
            await session.delete(row)
            await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def delete_jd_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, JdDeleteArgs) else JdDeleteArgs.model_validate(params)
    row = await session.scalar(
        select(JdSource).where(JdSource.id == args.jd_id, JdSource.workspace_id == _ws_id(ctx)).with_for_update()
    )
    if row is None:
        raise ValueError(f"JD #{args.jd_id} 不存在。")
    snapshot = _serialize_jd(row)
    await session.delete(row)
    await session.flush()
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync_after_commit

    schedule_workspace_asset_sync_after_commit(session, _ws_id(ctx))
    return {
        "ok": True,
        "summary": f"已删除岗位 JD：{snapshot['title']}",
        "target_ref": f"jd:{args.jd_id}",
        "before": {"jd": snapshot},
        "after": {"deleted": True, "jd_id": args.jd_id},
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_delete_jd(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    snap = before.get("jd")
    if isinstance(snap, dict):
        row = JdSource(
            workspace_id=_ws_id(ctx),
            title=str(snap.get("title") or "JD")[:255],
            company=snap.get("company"),
            role=snap.get("role"),
            level=snap.get("level"),
            source_type=str(snap.get("source_type") or "paste"),
            raw_text=str(snap.get("raw_text") or ""),
            parsed=snap.get("parsed"),
            status=str(snap.get("status") or "RAW"),
        )
        session.add(row)
        await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def list_profile_experiences_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    f = filters or {}
    rows = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == _ws_id(ctx),
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                func.coalesce(MemoryItem.meta["resource_kind"].as_string(), "") == "profile_experience",
            )
            .order_by(MemoryItem.id.desc())
            .limit(40)
        )
    ).all()
    q = str(f.get("query") or "").strip().lower()
    if q:
        rows = [r for r in rows if q in (r.content or "").lower() or q in str((r.meta or {}).get("title") or "").lower()]
    return [_serialize_experience(r) for r in rows]


async def get_profile_experience_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    try:
        eid = int(resource_id)
    except (TypeError, ValueError):
        return None
    row = await session.scalar(
        select(MemoryItem)
        .where(
            MemoryItem.id == eid,
            MemoryItem.workspace_id == _ws_id(ctx),
            MemoryItem.status == MemoryItem.STATUS_ACTIVE,
            func.coalesce(MemoryItem.meta["resource_kind"].as_string(), "") == "profile_experience",
        )
        .limit(1)
    )
    return _serialize_experience(row) if row is not None else None


async def create_profile_experience_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, ProfileExperienceCreateArgs) else ProfileExperienceCreateArgs.model_validate(params)
    clean_highlights = [_scrub(h.strip())[:240] for h in args.highlights if h.strip()]
    clean_summary = _scrub(args.summary.strip())
    clean_title = _scrub(args.title.strip())[:200]
    row = MemoryItem(
        workspace_id=_ws_id(ctx),
        mtype="EpisodicNote",
        content=clean_summary,
        tier=MemoryItem.TIER_LONG_TERM,
        source="USER",
        source_ref=(args.source_url or "ingest")[:255],
        status=MemoryItem.STATUS_ACTIVE,
        confirmed_at=datetime.now(timezone.utc),
        meta={
            "resource_kind": "profile_experience",
            "title": clean_title,
            "organization": _scrub(args.organization.strip())[:160] if args.organization else None,
            "role": _scrub(args.role.strip())[:160] if args.role else None,
            "period": _scrub(args.period.strip())[:80] if args.period else None,
            "highlights": clean_highlights,
            "source_url": args.source_url,
            "provenance": "user_statement",
        },
    )
    session.add(row)
    await session.flush()
    return {
        "ok": True,
        "experience_id": row.id,
        "summary": f"已保存个人经历：{clean_title}",
        "target_ref": f"profile_experience:{row.id}",
        "before": {"experience_id": row.id},
        "after": _serialize_experience(row),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_create_profile_experience(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    eid = before.get("experience_id")
    if eid:
        row = await session.scalar(
            select(MemoryItem).where(MemoryItem.id == int(eid), MemoryItem.workspace_id == _ws_id(ctx))
        )
        if row is not None:
            row.status = MemoryItem.STATUS_DISMISSED
            await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def delete_profile_experience_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, ProfileExperienceDeleteArgs) else ProfileExperienceDeleteArgs.model_validate(params)
    row = await session.scalar(
        select(MemoryItem)
        .where(
            MemoryItem.id == args.experience_id,
            MemoryItem.workspace_id == _ws_id(ctx),
            MemoryItem.status == MemoryItem.STATUS_ACTIVE,
            func.coalesce(MemoryItem.meta["resource_kind"].as_string(), "") == "profile_experience",
        )
        .with_for_update()
    )
    if row is None:
        raise ValueError(f"个人经历 #{args.experience_id} 不存在。")
    prev_status = row.status
    title = str((row.meta or {}).get("title") or row.id)
    row.status = MemoryItem.STATUS_DISMISSED
    await session.flush()
    return {
        "ok": True,
        "summary": f"已删除个人经历：{title}",
        "target_ref": f"profile_experience:{row.id}",
        "before": {"experience_id": row.id, "prev_status": prev_status},
        "after": {"deleted": True, "experience_id": row.id},
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_delete_profile_experience(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    eid = before.get("experience_id")
    if eid:
        row = await session.scalar(select(MemoryItem).where(MemoryItem.id == int(eid), MemoryItem.workspace_id == _ws_id(ctx)))
        if row is not None:
            row.status = str(before.get("prev_status") or MemoryItem.STATUS_ACTIVE)
            await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


INGEST_PLUGIN = CapabilityPlugin(
    id="ingest",
    description="One-paste link ingest router (`ingest` workflow) and extracted `jd` / `profile_experience` resources.",
    resources=(
        ResourceKind(
            kind="jd",
            description="目标岗位 JD（职位描述）资源，支持列表查询、详情读取、创建（T1 可撤销）与删除（T2 审批）。",
            item_model=JdItemModel,
            list_handler=list_jds_res,
            get_handler=get_jd_res,
            ops={
                "create": OpSpec(
                    name="create",
                    args_model=JdCreateArgs,
                    risk="T1",
                    handler=create_jd_op,
                    undo=undo_create_jd,
                    description="创建或导入一条目标岗位 JD（T1 可撤销）。",
                ),
                "delete": OpSpec(
                    name="delete",
                    args_model=JdDeleteArgs,
                    risk="T2",
                    handler=delete_jd_op,
                    undo=undo_delete_jd,
                    description="删除一条目标岗位 JD（T2 需确认）。",
                ),
            },
        ),
        ResourceKind(
            kind="profile_experience",
            description="个人经历档案（非代码来源或职业经历，provenance=user_statement），支持查询、创建（T1 可撤销）与删除（T2 审批）。",
            item_model=ProfileExperienceItemModel,
            list_handler=list_profile_experiences_res,
            get_handler=get_profile_experience_res,
            ops={
                "create": OpSpec(
                    name="create",
                    args_model=ProfileExperienceCreateArgs,
                    risk="T1",
                    handler=create_profile_experience_op,
                    undo=undo_create_profile_experience,
                    description="保存一条个人项目或工作经历（T1 可撤销）。",
                ),
                "delete": OpSpec(
                    name="delete",
                    args_model=ProfileExperienceDeleteArgs,
                    risk="T2",
                    handler=delete_profile_experience_op,
                    undo=undo_delete_profile_experience,
                    description="删除一条个人经历（T2 需确认）。",
                ),
            },
        ),
    ),
    workflows=(
        WorkflowSpec(
            name="ingest",
            description="链接一键导入工作流（粘贴即走）：自动分类代码仓库/主页/文件/PR/归档/静态网页/登录墙站点，路由至本地设备、云端或插件/截图引导。",
            actions={
                "start": OpSpec(
                    name="start",
                    args_model=IngestStartArgs,
                    risk="T1",
                    handler=ingest_start_wf,
                    description="启动链接一键导入并返回 IngestProgressCard 状态卡。",
                ),
                "select_repos": OpSpec(
                    name="select_repos",
                    args_model=IngestSelectReposArgs,
                    risk="T1",
                    handler=ingest_select_repos_wf,
                    description="从个人主页 Top 3 仓库列表中选择并批量导入仓库。",
                ),
                "poll": OpSpec(
                    name="poll",
                    args_model=IngestPollArgs,
                    risk="T0",
                    handler=ingest_poll_wf,
                    description="查询 source.import_url 设备任务实时进度及设备码授权提示。",
                ),
            },
        ),
    ),
)

__all__ = [
    "INGEST_PLUGIN",
    "JdCreateArgs",
    "JdDeleteArgs",
    "JdItemModel",
    "ProfileExperienceCreateArgs",
    "ProfileExperienceDeleteArgs",
    "ProfileExperienceItemModel",
]
