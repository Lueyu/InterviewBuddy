"""Domain orchestration, settings helpers, DreamingHooks, and live Dream Report hydration."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.long_term.dream_induction import synthesize_dream_drafts_default
from app.ai.memory.long_term.dreaming import (
    DREAM_BATCH_TOOL_NAME,
    DEFAULT_NIGHTLY_TOKEN_BUDGET,
    DREAM_REPORT_EVENT_KIND,
    DreamingHooks,
    MAX_NIGHTLY_TOKEN_BUDGET,
    MIN_NIGHTLY_TOKEN_BUDGET,
    induce_agent_md_default,
    run_workspace_dream,
    workspace_dreaming_config,
    workspace_has_byok,
)
from app.models import ConfigAuditLog, Event, MemoryItem, Skill, ToolInvocation, Workspace
from app.models.rsi import MessageFeedback
from app.platform.runtime.profile import get_profile_defaults


def _resolve_ws_id(ctx: Any) -> int:
    raw = getattr(ctx, "workspace_id", None)
    if raw is None:
        raw = getattr(ctx, "id", None)
    if raw is None:
        raise ValueError("无法识别工作区上下文。")
    return int(raw)


async def get_dreaming_enabled(session: AsyncSession, ctx: Any) -> bool:
    """Automatic generation stays off, including historical preferences."""
    return False


async def set_dreaming_enabled(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    """SettingSpec setter for `dreaming.enabled` enforcing BYOK on cloud profile."""
    if not isinstance(value, bool):
        raise ValueError("dreaming.enabled 仅支持布尔值 true 或 false。")
    ws = await session.scalar(select(Workspace).where(Workspace.id == _resolve_ws_id(ctx)).with_for_update())
    if ws is None:
        raise ValueError("工作区不存在。")
    prev = await get_dreaming_enabled(session, ctx)
    if value:
        raise ValueError("FEATURE_FROZEN: 自动 Dreaming 已冻结，历史报告仍可读取。")
    prefs = dict(ws.preferences or {})
    dream_pref = dict(prefs.get("dreaming") or {})
    dream_pref["enabled"] = bool(value)
    prefs["dreaming"] = dream_pref
    ws.preferences = prefs
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": bool(value),
        "value": bool(value),
        "summary": f"夜间记忆整理（Dreaming）已{'开启' if value else '关闭'}",
        "client_effects": [{"type": "refresh_context"}],
    }


async def get_dreaming_nightly_token_budget(session: AsyncSession, ctx: Any) -> int:
    """SettingSpec getter for `dreaming.nightly_token_budget` (default 1,000,000)."""
    ws = await session.get(Workspace, _resolve_ws_id(ctx))
    if ws is None:
        return DEFAULT_NIGHTLY_TOKEN_BUDGET
    return int(workspace_dreaming_config(ws)["nightly_token_budget"])


async def set_dreaming_nightly_token_budget(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    """SettingSpec setter for `dreaming.nightly_token_budget` (10,000 .. 5,000,000)."""
    if isinstance(value, bool):
        raise ValueError("dreaming.nightly_token_budget 必须为整数。")
    try:
        budget = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("dreaming.nightly_token_budget 必须为整数。") from exc
    if not (MIN_NIGHTLY_TOKEN_BUDGET <= budget <= MAX_NIGHTLY_TOKEN_BUDGET):
        raise ValueError(
            f"dreaming.nightly_token_budget 须在 {MIN_NIGHTLY_TOKEN_BUDGET:,} 到 {MAX_NIGHTLY_TOKEN_BUDGET:,} 之间。"
        )
    ws = await session.scalar(select(Workspace).where(Workspace.id == _resolve_ws_id(ctx)).with_for_update())
    if ws is None:
        raise ValueError("工作区不存在。")
    prev = await get_dreaming_nightly_token_budget(session, ctx)
    prefs = dict(ws.preferences or {})
    dream_pref = dict(prefs.get("dreaming") or {})
    dream_pref["nightly_token_budget"] = budget
    prefs["dreaming"] = dream_pref
    ws.preferences = prefs
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": budget,
        "value": budget,
        "summary": f"Dreaming 每晚 Token 预算上限已设为 {budget:,}",
        "client_effects": [{"type": "refresh_context"}],
    }


async def _domain_induce_agent_md(
    session: AsyncSession,
    workspace: Workspace,
    *,
    comprehension_signals: Sequence[str] = (),
    **kwargs: Any,
) -> dict[str, Any]:
    """Collect domain friction signals (messages + negative feedback) and induce `agent.md` safely."""
    signals = list(comprehension_signals)
    if not signals:
        fb_rows = (
            await session.scalars(
                select(MessageFeedback.note)
                .where(MessageFeedback.workspace_id == workspace.id, MessageFeedback.rating == "down")
                .order_by(MessageFeedback.id.desc())
                .limit(10)
            )
        ).all()
        for comment in fb_rows:
            if isinstance(comment, str) and comment.strip():
                signals.append(comment.strip()[:120])
    return await induce_agent_md_default(session, workspace, comprehension_signals=signals, **kwargs)


async def _domain_maintain_delivery_habits(
    session: AsyncSession,
    workspace: Workspace,
    **_kwargs: Any,
) -> dict[str, Any]:
    """Maintain `delivery_habit` opportunity-streak promotions when autonomous updates are allowed."""
    cfg = workspace_dreaming_config(workspace)
    if cfg["approval_mode"] != "auto":
        return {"updated_count": 0, "retired": [], "pinned": []}
    rows = (
        await session.scalars(
            select(MemoryItem).where(
                MemoryItem.workspace_id == workspace.id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.freshness == "CURRENT",
            )
        )
    ).all()
    updated_count = 0
    retired: list[str] = []
    pinned: list[str] = []
    now = datetime.now(timezone.utc)
    for row in rows:
        meta = dict(row.meta or {})
        if meta.get("category") != "delivery_habit":
            continue
        status = str(meta.get("status") or "ObservedOnce")
        occ = int(meta.get("occurrence_count") or 1)
        clean_streak = int(meta.get("opportunity_streak_clean") or 0)
        habit_id = str(meta.get("habit_id") or row.slot_key or row.id)
        if status == "ObservedOnce" and occ >= 2:
            meta["status"] = "PinnedActive"
            pinned.append(habit_id)
            row.meta = meta
            row.updated_at = now
            row.revision += 1
            updated_count += 1
        elif status == "PinnedActive" and clean_streak >= 3:
            meta["status"] = "MasteredRetired"
            meta["greeting_retired_notice"] = True
            meta["retired_pending_notice"] = True
            retired.append(habit_id)
            row.meta = meta
            row.updated_at = now
            row.revision += 1
            updated_count += 1
    if updated_count:
        await session.flush()
    return {"updated_count": updated_count, "retired": retired, "pinned": pinned}


async def _domain_generate_drafts(
    session: AsyncSession,
    workspace: Workspace,
    *,
    weak_spots: Sequence[Mapping[str, Any]] = (),
    date_shanghai: str = "",
    llm_adapter: Any = None,
    llm_config: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Build domain-enriched retest question drafts and morning podcast script draft via structured LLM."""
    skill_ids = sorted({int(s["skill_id"]) for s in weak_spots if s.get("skill_id") is not None})
    skill_names: dict[int, str] = {}
    if skill_ids:
        for sk in (await session.scalars(select(Skill).where(Skill.id.in_(skill_ids)))).all():
            skill_names[sk.id] = sk.name

    return await synthesize_dream_drafts_default(
        session,
        workspace,
        weak_spots=weak_spots,
        date_shanghai=date_shanghai,
        skill_names=skill_names,
        llm_adapter=llm_adapter,
        llm_config=llm_config,
        **kwargs,
    )


def build_dreaming_hooks() -> DreamingHooks:
    """Create the default domain `DreamingHooks` bundle without importing `domains` from `ai`."""
    return DreamingHooks(
        induce_agent_md=_domain_induce_agent_md,
        maintain_delivery_habits=_domain_maintain_delivery_habits,
        generate_retest_and_podcast_drafts=_domain_generate_drafts,
    )


async def run_dream_for_workspace(
    session: AsyncSession,
    workspace: Workspace,
    *,
    force: bool = False,
    now: datetime | None = None,
    hooks: DreamingHooks | None = None,
    is_owner: bool = True,
    account_id: int | None = None,
    llm_adapter: Any = None,
    llm_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run Dreaming with domain hooks and hydrate any persisted `ToolInvocation`."""
    return await run_workspace_dream(
        session,
        workspace,
        force=force,
        now=now,
        hooks=hooks or build_dreaming_hooks(),
        llm_adapter=llm_adapter,
        llm_config=llm_config,
        is_owner=is_owner,
        account_id=account_id,
    )


async def get_latest_dream_report(session: AsyncSession, workspace: Workspace) -> dict[str, Any] | None:
    """Load the latest Dream Report for `workspace` and hydrate live `ToolInvocation` / audit undo status."""
    ev = await session.scalar(
        select(Event)
        .where(Event.workspace_id == workspace.id, Event.kind == DREAM_REPORT_EVENT_KIND)
        .order_by(Event.id.desc())
        .limit(1)
    )
    report: dict[str, Any] | None = None
    if ev is not None and isinstance(ev.payload, Mapping):
        report = dict(ev.payload)
    elif isinstance(workspace.preferences, Mapping):
        raw = (workspace.preferences.get("dreaming") or {}).get("latest_report")
        if isinstance(raw, Mapping):
            report = dict(raw)
    if report is None:
        return None

    # Older versions used unrelated personal memories as project references.
    # Do not redisplay those generated claims. Keep the original event and audit trail intact.
    if not report.get("draft_status") and any(
        not isinstance(draft, Mapping)
        or str(draft.get("evidence_ref") or "").startswith("Memory:")
        or draft.get("evidence_ref") in (None, "", "dreaming_default")
        for draft in report.get("pregenerated_retest_drafts") or ()
    ):
        report.update(draft_status="invalid_reference", pregenerated_retest_drafts=[],
                      pregenerated_podcast_script=None, dream_summary="旧版草稿缺少可核实的项目或测评依据。")

    # Legacy reports could attribute an earlier NLI call to rejected or offline drafts.
    if report.get("draft_status") != "grounded" and report.get("generation_mode") == "llm":
        reason = {
            "no_evidence": "NO_DRAFT_EVIDENCE", "invalid_reference": "INVALID_DRAFT_REFERENCE",
            "usage_unavailable": "LLM_USAGE_UNAVAILABLE",
        }.get(report.get("draft_status"), "LLM_UPSTREAM_UNAVAILABLE")
        report.update(generation_mode="degraded_no_llm", degraded=True, degraded_reason=reason)

    tid = report.get("tool_invocation_id")
    report["tool_proposal"] = None
    if type(tid) is int and tid > 0:
        inv = await session.scalar(
            select(ToolInvocation).where(ToolInvocation.id == tid, ToolInvocation.workspace_id == workspace.id)
        )
        if (inv is not None and inv.tool_name == DREAM_BATCH_TOOL_NAME
                and isinstance(inv.arguments_json, Mapping)
                and inv.arguments_json.get("run_id") == report.get("run_id")):
            from app.ai.harness.tools.hitl import serialize_invocation

            proposal = serialize_invocation(inv)
            report["tool_proposal"] = proposal
            batch_id = proposal.get("audit_id")
            if type(batch_id) is int:
                batch = await session.scalar(select(ConfigAuditLog).where(
                    ConfigAuditLog.id == batch_id, ConfigAuditLog.workspace_id == workspace.id,
                ))
                proposal["undone"] = bool(batch and batch.undone_at is not None)
                proposal["undo_supported"] = bool(batch and batch.undo_supported and not proposal["undone"])

    audit_id = report.get("agent_md_audit_id")
    if isinstance(audit_id, int) and audit_id > 0:
        audit_row = await session.scalar(
            select(ConfigAuditLog).where(ConfigAuditLog.id == audit_id, ConfigAuditLog.workspace_id == workspace.id)
        )
        if audit_row is not None:
            report["agent_md_undone"] = audit_row.undone_at is not None
    return report


async def get_dreaming_status_payload(session: AsyncSession, workspace: Workspace) -> dict[str, Any]:
    """Build API payload for `GET /api/v1/memory/dream-reports/latest`."""
    cfg = workspace_dreaming_config(workspace)
    has_byok = await workspace_has_byok(session, workspace)
    report = await get_latest_dream_report(session, workspace)
    config_block = {
        "enabled": cfg["enabled"],
        "nightly_token_budget": cfg["nightly_token_budget"],
        "requires_byok": cfg["requires_byok"],
        "has_byok": has_byok,
        "approval_mode": cfg["approval_mode"],
        "last_run_date": cfg["last_run_date"],
    }
    if report is None:
        return {"status": "empty", "report": None, "config": config_block}
    return {**report, "report": report, "config": config_block}


__all__ = [
    "build_dreaming_hooks",
    "get_dreaming_enabled",
    "get_dreaming_nightly_token_budget",
    "get_dreaming_status_payload",
    "get_latest_dream_report",
    "run_dream_for_workspace",
    "set_dreaming_enabled",
    "set_dreaming_nightly_token_budget",
]
