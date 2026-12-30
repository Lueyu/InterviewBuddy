"""Learning/Twin resource ops: Dreaming reports & gated trigger, noise cleanup, fact correction, habit dismiss."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.tools.generic.search_links import parse_positive_int
from app.ai.memory.long_term import SYSTEM_PROTECTED_TYPES
from app.ai.memory.long_term.dreaming import check_dream_eligibility
from app.ai.memory.long_term.taxonomy import (
    detect_legacy_noise_memory,
    is_auto_generated_source,
    is_user_authoritative_source,
)
from app.domains.learning.dream_report import (
    get_dreaming_status_payload,
    run_dream_for_workspace,
)
from app.ai.memory.long_term.consolidator import lock_project_memories
from app.models import MemoryItem, Workspace

_DREAM_SKIP_MESSAGES: dict[str, tuple[str, str]] = {
    "DEMO_READ_ONLY": ("演示工作区仅支持只读浏览，无法运行夜间记忆整理（Dreaming）。", "/library/memory"),
    "DREAMING_DISABLED": (
        "自动夜间记忆整理（Dreaming）当前处于冻结/关闭状态，仅支持读取历史报告；"
        "如需手动触发且已满足 BYOK 或本地部署条件，请显式确认 force=true。",
        "/library/memory",
    ),
    "BYOK_REQUIRED": (
        "当前云端模式运行夜间记忆整理（Dreaming）需要先配置个人模型 Key（BYOK），或改用本地部署。",
        "/settings?tab=models",
    ),
    "SPEND_FUSE_TRIPPED": ("平台支出熔断已触发，已暂停运行夜间记忆整理（Dreaming）。", "/settings?tab=models"),
    "ALREADY_RAN_TODAY": ("今日已完成夜间记忆整理（Dreaming），无需重复执行。", "/library/memory"),
    "NOT_IDLE_ENOUGH": ("当前工作区最近仍有活跃操作，未满足夜间整理空闲条件。", "/library/memory"),
}


class DreamReportItemModel(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: str = "empty"
    report: dict[str, Any] | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class RunDreamArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


def _validate_noise_id(val: Any) -> int:
    parsed = parse_positive_int(val)
    if parsed is None:
        raise ValueError("memory id must be a positive integer")
    return parsed


PositiveNoiseId = Annotated[int, BeforeValidator(_validate_noise_id)]


class CleanupNoiseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[PositiveNoiseId] | None = Field(default=None, max_length=200)
    include_auto: bool = False


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _dream_denied_payload(reason_code: str | None) -> dict[str, Any]:
    code = str(reason_code or "DREAMING_INELIGIBLE")
    msg, nav = _DREAM_SKIP_MESSAGES.get(
        code,
        (f"当前暂不满足夜间记忆整理（Dreaming）运行条件：{code}。", "/library/memory"),
    )
    return {
        "ok": False,
        "status": "error",
        "error_code": code,
        "message": msg,
        "ui_navigate": nav,
        "url": nav,
    }


async def _scan_noise_candidates(
    session: AsyncSession,
    workspace_id: int,
    *,
    ids: list[int] | None = None,
    include_auto: bool = False,
    for_update: bool = False,
) -> list[tuple[MemoryItem, str, bool]]:
    target_ids: set[int] | None = None
    if ids is not None:
        parsed_ids = {p for i in ids if (p := parse_positive_int(i)) is not None}
        if not parsed_ids:
            return []
        target_ids = parsed_ids
    stmt = (
        select(MemoryItem)
        .where(
            MemoryItem.workspace_id == workspace_id,
            MemoryItem.status.notin_((MemoryItem.STATUS_DISMISSED, MemoryItem.STATUS_SUPERSEDED)),
        )
        .order_by(MemoryItem.id.desc())
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    rows = (await session.scalars(stmt)).all()
    matches: list[tuple[MemoryItem, str, bool]] = []
    for row in rows:
        if target_ids is not None and int(row.id) not in target_ids:
            continue
        raw_meta = row.meta if isinstance(row.meta, dict) else {}
        is_noise, noise_reason = detect_legacy_noise_memory(
            row.mtype, row.content, source=row.source, meta=raw_meta
        )
        norm_source = (row.source or "").strip().upper()
        is_user_confirmed = is_user_authoritative_source(norm_source) or bool(raw_meta.get("user_confirmed"))
        is_system = (row.mtype in SYSTEM_PROTECTED_TYPES) or (norm_source == "SYSTEM")
        if is_noise:
            matches.append((row, noise_reason or "低价值或无效噪音记忆", True))
        elif include_auto and not is_user_confirmed and not is_system and norm_source == "AI_AUTO":
            matches.append((row, "自动写入记忆（未经手动确认）", False))
    return matches


async def list_dream_reports_res(
    session: AsyncSession,
    ctx: Any,
    filters: dict[str, Any] | None = None,
    **_kw: Any,
) -> list[dict[str, Any]]:
    _ = filters
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        return []
    payload = await get_dreaming_status_payload(session, ws)
    return [{**payload, "url": "/library/memory"}]


async def get_dream_report_res(
    session: AsyncSession,
    ctx: Any,
    resource_id: Any,
) -> dict[str, Any] | None:
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        return None
    payload = await get_dreaming_status_payload(session, ws)
    rid = str(resource_id or "latest").strip()
    if rid and rid.lower() != "latest":
        report = payload.get("report")
        if not isinstance(report, dict) or str(report.get("run_id") or "") != rid:
            return None
    return {**payload, "url": "/library/memory"}


async def preview_noise_memories_res(
    session: AsyncSession,
    ctx: Any,
    *,
    include_auto: bool = False,
) -> list[dict[str, Any]]:
    matches = await _scan_noise_candidates(session, _ws_id(ctx), include_auto=include_auto, for_update=False)
    return [
        {
            "id": int(row.id),
            "mtype": row.mtype,
            "tier": row.tier,
            "source": row.source,
            "content": (row.content or "")[:240],
            "is_legacy_noise": is_noise,
            "is_auto_generated": is_auto_generated_source(row.source),
            "reason": reason,
        }
        for row, reason, is_noise in matches[:100]
    ]


async def run_dream_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    """Trigger Memory Dreaming strictly fail-closed on Demo, disabled/frozen, BYOK, and spend_fuse gates."""
    args = params if isinstance(params, RunDreamArgs) else RunDreamArgs.model_validate(params or {})
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        return {"ok": False, "status": "error", "error_code": "WORKSPACE_NOT_FOUND", "message": "工作区不存在。"}
    eligible, reason_code, _meta = await check_dream_eligibility(session, ws, force=args.force)
    if not eligible:
        return _dream_denied_payload(reason_code)
    result = await run_dream_for_workspace(
        session,
        ws,
        force=args.force,
        is_owner=bool(getattr(ctx, "is_owner", False)),
        account_id=getattr(ctx, "account_id", None),
    )
    if result.get("status") != "completed":
        return _dream_denied_payload(result.get("reason_code"))
    return {
        **result,
        "ok": True,
        "url": "/library/memory",
        "summary": str(result.get("dream_summary") or "已完成夜间记忆整理（Dreaming）。"),
        "client_effects": [{"type": "refresh_context"}],
    }


async def cleanup_noise_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    """Soft-archive legacy noise (and optionally unconfirmed AI_AUTO) memories with undo support."""
    args = params if isinstance(params, CleanupNoiseArgs) else CleanupNoiseArgs.model_validate(params or {})
    ws_id = _ws_id(ctx)
    await lock_project_memories(session, ws_id)
    matches = await _scan_noise_candidates(
        session, ws_id, ids=args.ids, include_auto=args.include_auto, for_update=True
    )
    if not matches:
        return {
            "ok": False,
            "status": "error",
            "error_code": "NO_NOISE_MEMORIES",
            "message": "当前没有匹配的噪声记忆需要归档（已自动保护用户手动与系统实证记忆）。",
        }
    now = datetime.now(timezone.utc)
    before_items: list[dict[str, Any]] = []
    archived_ids: list[int] = []
    for row, _reason, _is_noise in matches:
        prev_status = row.status
        prev_freshness = row.freshness
        row.status = MemoryItem.STATUS_DISMISSED
        row.freshness = "OUTDATED"
        row.revision = int(row.revision or 1) + 1
        row.updated_at = now
        before_items.append(
            {
                "memory_id": int(row.id),
                "prev_status": prev_status,
                "prev_freshness": prev_freshness,
                "applied_revision": int(row.revision),
            }
        )
        archived_ids.append(int(row.id))
    await session.flush()
    return {
        "ok": True,
        "archived_count": len(archived_ids),
        "archived_ids": archived_ids,
        "undo_supported": True,
        "target_ref": f"memory:cleanup_noise:{ws_id}",
        "before": {"items": before_items},
        "after": {"archived_count": len(archived_ids), "archived_ids": archived_ids},
        "summary": f"已归档 {len(archived_ids)} 条噪声记忆（支持撤销，未触碰用户手动及系统实证记忆）。",
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_cleanup_noise_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    items = before.get("items") or []
    if not items:
        return {"ok": True, "client_effects": [{"type": "refresh_context"}]}
    await lock_project_memories(session, ws_id)
    now = datetime.now(timezone.utc)
    restored = 0
    for snap in items:
        mid = parse_positive_int(snap.get("memory_id"))
        if mid is None:
            continue
        row = await session.scalar(
            select(MemoryItem)
            .where(MemoryItem.id == mid, MemoryItem.workspace_id == ws_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None or int(row.revision or 0) != int(snap.get("applied_revision") or -1):
            continue
        row.status = str(snap.get("prev_status") or MemoryItem.STATUS_ACTIVE)
        row.freshness = str(snap.get("prev_freshness") or "CURRENT")
        row.revision = int(row.revision or 1) + 1
        row.updated_at = now
        restored += 1
    await session.flush()
    return {"ok": True, "restored_count": restored, "client_effects": [{"type": "refresh_context"}]}


async def prepare_memory_proposal(
    session: AsyncSession,
    ctx: Any,
    op_name: str,
    dumped_params: dict[str, Any],
) -> dict[str, Any] | None:
    """Enforce fail-closed pre-proposal gates for `run_dream` and preview diffs for `cleanup_noise`."""
    ws_id = _ws_id(ctx)
    if op_name == "run_dream":
        ws = await session.get(Workspace, ws_id)
        if ws is None:
            return {"ok": False, "status": "error", "error_code": "WORKSPACE_NOT_FOUND", "message": "工作区不存在。"}
        eligible, reason_code, meta = await check_dream_eligibility(
            session, ws, force=bool(dumped_params.get("force", False))
        )
        if not eligible:
            return _dream_denied_payload(reason_code)
        return {
            "title": "确认运行夜间记忆整理（Dreaming）",
            "summary": f"将执行记忆去重与草稿归纳，Token 预算上限 {int(meta.get('nightly_token_budget') or 0):,}。",
            "diff_fields": [
                {"label": "运行模式", "before": "未启动", "after": "强制手动触发" if dumped_params.get("force") else "常规触发"},
                {"label": "预算上限", "before": "—", "after": f"{int(meta.get('nightly_token_budget') or 0):,} tokens"},
            ],
        }
    if op_name == "cleanup_noise":
        matches = await _scan_noise_candidates(
            session,
            ws_id,
            ids=dumped_params.get("ids"),
            include_auto=bool(dumped_params.get("include_auto", False)),
            for_update=False,
        )
        if not matches:
            return {
                "ok": False,
                "status": "error",
                "error_code": "NO_NOISE_MEMORIES",
                "message": "当前没有匹配的噪声记忆需要归档，未创建审批卡片。",
            }
        sample = "；".join((r.content or "")[:40] for r, _rsn, _n in matches[:3])
        return {
            "title": f"确认归档 {len(matches)} 条噪声记忆",
            "summary": "已严格排除用户手动与系统实证记忆，归档后支持一键撤销。",
            "diff_fields": [
                {"label": "待归档数量", "before": f"{len(matches)} 条活跃/待处理", "after": "软归档（可撤销）"},
                {"label": "示例条目", "before": sample, "after": "DISMISSED / OUTDATED"},
            ],
        }
    return None


__all__ = [
    "CleanupNoiseArgs",
    "DreamReportItemModel",
    "RunDreamArgs",
    "cleanup_noise_op",
    "get_dream_report_res",
    "list_dream_reports_res",
    "prepare_memory_proposal",
    "preview_noise_memories_res",
    "run_dream_op",
    "undo_cleanup_noise_op",
]
