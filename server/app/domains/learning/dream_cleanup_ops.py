"""Learning/Twin resource ops: Dreaming reports & gated trigger, noise cleanup, fact correction, habit dismiss."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
from app.ai.memory.long_term import SYSTEM_PROTECTED_TYPES
from app.ai.memory.long_term.dreaming import check_dream_eligibility
from app.ai.memory.long_term.taxonomy import (
    detect_legacy_noise_memory,
    is_auto_generated_source,
    is_user_authoritative_source,
)
from app.domains.learning.delivery_habits import dismiss_habit_observation
from app.domains.learning.dream_report import (
    get_dreaming_status_payload,
    run_dream_for_workspace,
)
from app.domains.learning.memory import invalidate_memory_dependents
from app.domains.project.memory import lock_project_memories
from app.models import MemoryItem, Workspace
from app.platform.workspace.authored_store import (
    AuthoredSecretRejectedError,
    ensure_no_authored_secrets,
)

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


class CleanupNoiseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[int] | None = Field(default=None, max_length=200)
    include_auto: bool = False


class CorrectFactArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: int = Field(gt=0)
    corrected_content: str = Field(min_length=1, max_length=2000)


class DismissHabitArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: int = Field(gt=0)


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _principal_from_ctx(ctx: Any, ws: Workspace) -> PolicyPrincipal:
    raw_tier = str(getattr(ctx, "account_tier", "standard") or "standard")
    return PolicyPrincipal(
        is_owner=bool(getattr(ctx, "is_owner", False)),
        is_demo=bool(getattr(ctx, "is_demo", False) or getattr(ws, "is_demo", False) or ws.slug == "demo"),
        channel=str(getattr(ctx, "channel", "web") or "web"),
        account_id=getattr(ctx, "account_id", None),
        workspace_id=ws.id,
        auth_method=str(getattr(ctx, "auth_method", "pat") or "pat"),
        account_tier="developer" if raw_tier == "developer" else "standard",
    )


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
    target_ids = {int(i) for i in (ids or []) if isinstance(i, int) and not isinstance(i, bool) and i > 0}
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
        if target_ids and int(row.id) not in target_ids:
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
        mid = int(snap.get("memory_id") or 0)
        if not mid:
            continue
        row = await session.scalar(
            select(MemoryItem).where(MemoryItem.id == mid, MemoryItem.workspace_id == ws_id).with_for_update()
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


async def correct_fact_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    """Correct a twin fact memory with user provenance trail and undo support."""
    args = params if isinstance(params, CorrectFactArgs) else CorrectFactArgs.model_validate(params)
    try:
        ensure_no_authored_secrets(args.corrected_content)
    except (AuthoredSecretRejectedError, ValueError) as exc:
        return {"ok": False, "status": "error", "error_code": "SECRET_REJECTED", "message": str(exc)}
    ws_id = _ws_id(ctx)
    old_mem = await session.scalar(
        select(MemoryItem).where(MemoryItem.id == args.memory_id, MemoryItem.workspace_id == ws_id).with_for_update()
    )
    if old_mem is None:
        return {
            "ok": False,
            "status": "error",
            "error_code": "MEMORY_NOT_FOUND",
            "message": f"未找到记忆 #{args.memory_id} 或不属于当前工作区。",
        }
    now = datetime.now(timezone.utc)
    clean_content = args.corrected_content.strip()
    new_mem = MemoryItem(
        workspace_id=ws_id,
        mtype=old_mem.mtype,
        content=clean_content,
        tier=old_mem.tier,
        slot_key=None,
        source="user_statement",
        source_ref=f"correction:{old_mem.id}",
        status=MemoryItem.STATUS_ACTIVE,
        supersedes_id=old_mem.id,
        meta={**(old_mem.meta or {}), "provenance": "user_statement", "corrected": True},
        confirmed_at=now,
        freshness="CURRENT",
    )
    session.add(new_mem)
    await session.flush()
    prev_status = old_mem.status
    old_mem.status = MemoryItem.STATUS_SUPERSEDED
    old_mem.superseded_by = new_mem.id
    old_mem.updated_at = now
    await invalidate_memory_dependents(session, ws_id, old_mem.id, reason="user_fact_correction")
    return {
        "ok": True,
        "old_memory_id": int(old_mem.id),
        "new_memory_id": int(new_mem.id),
        "content": new_mem.content,
        "provenance": "user_statement",
        "target_ref": f"memory:{old_mem.id}",
        "before": {"old_memory_id": int(old_mem.id), "new_memory_id": int(new_mem.id), "prev_status": prev_status},
        "after": {"old_memory_id": int(old_mem.id), "new_memory_id": int(new_mem.id), "content": new_mem.content},
        "summary": f"已纠偏记忆 #{old_mem.id} -> #{new_mem.id}。",
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_correct_fact_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    old_id = int(before.get("old_memory_id") or 0)
    new_id = int(before.get("new_memory_id") or 0)
    now = datetime.now(timezone.utc)
    if new_id:
        new_row = await session.scalar(select(MemoryItem).where(MemoryItem.id == new_id, MemoryItem.workspace_id == ws_id))
        if new_row is not None:
            new_row.status = MemoryItem.STATUS_DISMISSED
            new_row.updated_at = now
    if old_id:
        old_row = await session.scalar(select(MemoryItem).where(MemoryItem.id == old_id, MemoryItem.workspace_id == ws_id))
        if old_row is not None:
            old_row.status = str(before.get("prev_status") or MemoryItem.STATUS_ACTIVE)
            old_row.superseded_by = None
            old_row.updated_at = now
    await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def dismiss_habit_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    """Dismiss a delivery habit observation via domain service with undo support."""
    args = params if isinstance(params, DismissHabitArgs) else DismissHabitArgs.model_validate(params)
    ws_id = _ws_id(ctx)
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        return {"ok": False, "status": "error", "error_code": "WORKSPACE_NOT_FOUND", "message": "工作区不存在。"}
    existing = await session.scalar(
        select(MemoryItem).where(MemoryItem.id == args.memory_id, MemoryItem.workspace_id == ws_id)
    )
    if existing is None or (existing.meta or {}).get("category") != "delivery_habit":
        return {
            "ok": False,
            "status": "error",
            "error_code": "HABIT_NOT_FOUND",
            "message": f"未找到表达习惯观察 #{args.memory_id}。",
        }
    before_snap = {
        "memory_id": int(existing.id),
        "prev_status": existing.status,
        "prev_meta": dict(existing.meta or {}),
    }
    try:
        out = await dismiss_habit_observation(
            session,
            ws_id,
            args.memory_id,
            principal=_principal_from_ctx(ctx, ws),
            runtime=RuntimeCapabilities(),
            pack_id=str(getattr(ws, "pack_id", "") or "ai-engineering"),
            record_audit=False,
        )
    except PermissionError as exc:
        return {"ok": False, "status": "error", "error_code": "POLICY_DENIED", "message": str(exc)}
    return {
        "ok": True,
        **out,
        "target_ref": f"memory:{args.memory_id}",
        "before": before_snap,
        "after": out,
        "summary": f"已忽略表达习惯提醒 #{args.memory_id}。",
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_dismiss_habit_op(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    mid = int(before.get("memory_id") or 0)
    if mid:
        row = await session.scalar(select(MemoryItem).where(MemoryItem.id == mid, MemoryItem.workspace_id == ws_id))
        if row is not None and isinstance(before.get("prev_meta"), dict):
            row.status = str(before.get("prev_status") or MemoryItem.STATUS_ACTIVE)
            row.meta = dict(before["prev_meta"])
            row.updated_at = datetime.now(timezone.utc)
            await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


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
    "CorrectFactArgs",
    "DismissHabitArgs",
    "DreamReportItemModel",
    "RunDreamArgs",
    "cleanup_noise_op",
    "correct_fact_op",
    "dismiss_habit_op",
    "get_dream_report_res",
    "list_dream_reports_res",
    "prepare_memory_proposal",
    "preview_noise_memories_res",
    "run_dream_op",
    "undo_cleanup_noise_op",
    "undo_correct_fact_op",
    "undo_dismiss_habit_op",
]
