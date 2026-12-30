"""Async handlers & helpers for LEARNING_PLUGIN (benchmark settings, cadence, memory CRUD + undo)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import industry_key_for_pack, pack_id_for_industry, require_pack_switch_allowed
from app.ai.memory.long_term.consolidator import apply_autonomous_memory_write, rollback_memory_item
from app.ai.memory.long_term.taxonomy import (
    AUTONOMOUS_WRITABLE_TYPES,
    SYSTEM_PROTECTED_TYPES,
    normalize_tier,
)
from app.domains.bank.taxonomy import normalize_industry_key, sync_workspace_skills_from_profile
from app.domains.config_control.benchmark_targets import inspect_benchmark_state, update_skill_targets_and_focus
from app.domains.learning.daily_plan import AGENT_INTERVIEW_SPRINT, DEFAULT_CAPACITY, PREFERENCE_KEY, next_workday
from app.domains.learning.memory import LEARNING_TYPES, invalidate_memory_dependents
from app.domains.learning.personal_daily_plan import DEFAULT_DEADLINE
from app.models import Exam, JdSource, MemoryItem, StudySession, Workspace
from app.platform.runtime.product_boundary import require_new_pack

_LOCAL_TZ = timezone(timedelta(hours=8))


class MemoryItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    mtype: str
    tier: str
    content: str
    status: str


class MemoryCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=2, max_length=2000)
    mtype: Literal[
        "CareerGoal",
        "EpisodicNote",
        "Feedback",
        "Identity",
        "KnowledgeGapSignal",
        "LearningPreference",
        "Preference",
        "ProjectDecision",
        "StandingRule",
        "WorkingFocus",
    ] = Field(
        default="EpisodicNote",
        description="Canonical writable memory category (defaults to 'EpisodicNote'; use 'CareerGoal' for job goals, 'Preference' for habits/schedule, 'ProjectDecision' for engineering decisions).",
    )
    tier: Literal["auto", "core", "long_term", "short_term"] = "auto"
    slot_key: str | None = Field(default=None, max_length=64)
    ttl_days: int | None = Field(default=None, ge=1, le=90)
    reason: str = Field(default="", max_length=200)


class MemoryUpdateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    memory_id: int = Field(gt=0)
    content: str | None = Field(default=None, min_length=2, max_length=2000)
    tier: Literal["core", "long_term", "short_term"] | None = None
    ttl_days: int | None = Field(default=None, ge=1, le=90)
    reason: str = Field(default="", max_length=200)


class MemoryDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    memory_id: int | None = Field(default=None, gt=0)
    query: str | None = Field(default=None, min_length=1, max_length=200)
    reason: str = Field(default="", max_length=200)


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


async def _require_ws(session: AsyncSession, ctx: Any) -> Workspace:
    ws = await session.scalar(select(Workspace).where(Workspace.id == _ws_id(ctx)).with_for_update())
    if ws is None:
        raise ValueError("工作区不存在。")
    return ws


async def get_memory_edit_approval(session: AsyncSession, ctx: Any) -> str:
    ws = await session.get(Workspace, _ws_id(ctx))
    mem_prefs = ((ws.preferences or {}).get("memory") if ws is not None and isinstance(ws.preferences, dict) else None) or {}
    val = str(mem_prefs.get("edit_approval") or "required").strip().lower()
    return "auto" if val == "auto" else "required"


async def set_memory_edit_approval(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = await get_memory_edit_approval(session, ctx)
    norm = "required" if value is None else str(value).strip().lower()
    if norm not in ("required", "auto"):
        raise ValueError("memory.edit_approval 仅支持 'required' 或 'auto'。")
    prefs = dict(ws.preferences or {})
    mem = dict(prefs.get("memory") or {})
    mem["edit_approval"] = norm
    prefs["memory"] = mem
    ws.preferences = prefs
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": norm,
        "value": norm,
        "summary": f"记忆写入审批模式已设为 {norm}",
        "client_effects": [{"type": "refresh_context"}],
    }


async def get_target_role(session: AsyncSession, ctx: Any) -> str:
    ws = await session.get(Workspace, _ws_id(ctx))
    return ws.target_role if ws else ""


async def set_target_role(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = ws.target_role
    clean = str(value or "").strip()[:160]
    if not clean:
        raise ValueError("target_role 不能为空。")
    ws.target_role = clean
    await session.flush()
    return {"ok": True, "before": prev, "after": clean, "value": clean, "summary": f"目标岗位已更新为 {clean}", "client_effects": [{"type": "refresh_context"}]}


async def get_target_level(session: AsyncSession, ctx: Any) -> str:
    ws = await session.get(Workspace, _ws_id(ctx))
    return ws.target_level if ws else ""


async def set_target_level(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = ws.target_level
    clean = str(value or "").strip()[:16]
    if not clean:
        raise ValueError("target_level 不能为空。")
    ws.target_level = clean
    await session.flush()
    return {"ok": True, "before": prev, "after": clean, "value": clean, "summary": f"目标职级已更新为 {clean}", "client_effects": [{"type": "refresh_context"}]}


async def get_industry_key(session: AsyncSession, ctx: Any) -> str | None:
    ws = await session.get(Workspace, _ws_id(ctx))
    return getattr(ws, "industry_key", None) if ws else None


async def set_industry_key(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = getattr(ws, "industry_key", "general")
    new_val = "general" if value is None or (isinstance(value, str) and not value.strip()) else normalize_industry_key(str(value))
    target_pack = pack_id_for_industry(new_val)
    require_new_pack(target_pack)
    session_count = int(
        await session.scalar(select(func.count(StudySession.id)).where(StudySession.workspace_id == ws.id)) or 0
    )
    exam_count = int(
        await session.scalar(select(func.count(Exam.id)).where(Exam.workspace_id == ws.id)) or 0
    )
    require_pack_switch_allowed(ws, target_pack, session_count=session_count, exam_count=exam_count)
    canonical_industry = industry_key_for_pack(target_pack)
    ws.pack_id = target_pack
    ws.industry_key = canonical_industry
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": canonical_industry,
        "value": canonical_industry,
        "summary": f"目标行业已更新为 {canonical_industry}",
        "client_effects": [{"type": "refresh_context"}],
    }


async def get_focus_domains(session: AsyncSession, ctx: Any) -> list[str]:
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        return []
    prefs = ws.preferences or {}
    bp = prefs.get("benchmark_profile") if isinstance(prefs.get("benchmark_profile"), dict) else {}
    onb = prefs.get("onboarding") if isinstance(prefs.get("onboarding"), dict) else {}
    raw = bp.get("focus_domains") if isinstance(bp.get("focus_domains"), list) else onb.get("focus_domains")
    return [str(x) for x in (raw or []) if str(x).strip()]


async def set_focus_domains(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = await get_focus_domains(session, ctx)
    items = [] if value is None else [str(x).strip()[:80] for x in (value if isinstance(value, list) else [value]) if str(x).strip()][:8]
    prefs = dict(ws.preferences or {})
    bp = dict(prefs.get("benchmark_profile") or {})
    onb = dict(prefs.get("onboarding") or {})
    bp["focus_domains"] = items
    onb["focus_domains"] = items
    prefs["benchmark_profile"] = bp
    prefs["onboarding"] = onb
    ws.preferences = prefs
    if items:
        await sync_workspace_skills_from_profile(session, ws, focus_domains=items)
    await session.flush()
    return {"ok": True, "before": prev, "after": items, "value": items, "summary": f"已更新聚焦方向：{', '.join(items) or '默认'}", "client_effects": [{"type": "refresh_context"}]}


async def get_target_jd(session: AsyncSession, ctx: Any) -> str | None:
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        return None
    prefs = ws.preferences or {}
    onb = prefs.get("onboarding") if isinstance(prefs.get("onboarding"), dict) else {}
    val = onb.get("target_jd") or prefs.get("target_jd")
    return str(val) if isinstance(val, str) and val.strip() else None


async def set_target_jd(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = await get_target_jd(session, ctx)
    prefs = dict(ws.preferences or {})
    onb = dict(prefs.get("onboarding") or {})
    clean = str(value).strip()[:20000] if isinstance(value, str) and value.strip() else None
    if clean is None:
        onb.pop("target_jd", None)
        prefs.pop("target_jd", None)
    else:
        onb["target_jd"] = clean
        prefs["target_jd"] = clean
        jd_row = JdSource(
            workspace_id=ws.id,
            title=(ws.target_role or "目标岗位 JD")[:255],
            role=ws.target_role,
            level=ws.target_level,
            source_type="paste",
            raw_text=clean,
            status="RAW",
        )
        session.add(jd_row)
    prefs["onboarding"] = onb
    ws.preferences = prefs
    await session.flush()
    return {"ok": True, "before": prev, "after": clean, "value": clean, "summary": "已更新目标岗位 JD", "client_effects": [{"type": "refresh_context"}]}


async def get_skill_targets(session: AsyncSession, ctx: Any) -> list[dict[str, Any]]:
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        return []
    bm = await inspect_benchmark_state(session, ws)
    return [
        {"key": s["key"], "weight_pct": s["weight_pct"], "target_level": s["target_level"], "focus_notes": s["focus_notes"]}
        for s in bm["skills"]
    ]


async def set_skill_targets(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    if value is None:
        return {"ok": True, "before": [], "after": [], "value": [], "summary": "未变更能力域目标", "client_effects": []}
    if isinstance(value, dict):
        raw_updates = list(value.get("updates")) if isinstance(value.get("updates"), list) else [value]
    elif isinstance(value, list):
        raw_updates = list(value)
    else:
        raise ValueError("benchmark.skill_targets 须为更新列表或对象。")
    current = {item["key"].lower(): item for item in await get_skill_targets(session, ctx)}
    updates: list[dict[str, Any]] = []
    for item in raw_updates:
        if not isinstance(item, dict):
            continue
        patched = dict(item)
        ident = str(patched.get("skill") or patched.get("key") or patched.get("name") or "").strip().lower()
        cur = current.get(ident)
        if cur is not None and patched.get("weight_pct") == cur.get("weight_pct"):
            patched.pop("weight_pct", None)
        updates.append(patched)
    before, after = await update_skill_targets_and_focus(session, ws, updates)
    return {
        "ok": True,
        "before": before,
        "after": after,
        "value": after,
        "summary": f"已更新 {len(updates)} 项能力域标准（实测分不变）",
        "client_effects": [{"type": "refresh_context"}],
    }


async def get_study_plan_cadence(session: AsyncSession, ctx: Any) -> dict[str, Any]:
    ws = await session.get(Workspace, _ws_id(ctx))
    today = datetime.now(_LOCAL_TZ).date()
    saved = ((ws.preferences or {}).get(PREFERENCE_KEY) if ws is not None and isinstance(ws.preferences, dict) else None) or {}
    return {
        "daily_minutes": int(saved.get("daily_minutes", DEFAULT_CAPACITY)),
        "weekend_minutes": saved.get("weekend_minutes"),
        "deadline": str(saved.get("deadline") or max(today, DEFAULT_DEADLINE).isoformat()),
        "schedule_profile": saved.get("schedule_profile") or "standard",
    }


async def set_study_plan_cadence(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    ws = await _require_ws(session, ctx)
    prev = await get_study_plan_cadence(session, ctx)
    today = datetime.now(_LOCAL_TZ).date()
    prefs = dict(ws.preferences or {})
    state = dict(prefs.get(PREFERENCE_KEY) or {"start_date": today.isoformat(), "deadline": max(today, DEFAULT_DEADLINE).isoformat(), "daily_minutes": DEFAULT_CAPACITY})
    patch = {"daily_minutes": DEFAULT_CAPACITY} if value is None else ({"daily_minutes": int(value)} if isinstance(value, int) and not isinstance(value, bool) else dict(value))
    if "daily_minutes" in patch and patch["daily_minutes"] is not None:
        dm = int(patch["daily_minutes"])
        if dm < 35 or dm > 480:
            raise ValueError("daily_minutes 须在 35 到 480 分钟之间。")
        state["daily_minutes"] = dm
    if "weekend_minutes" in patch:
        wm = patch["weekend_minutes"]
        state["weekend_minutes"] = int(wm) if wm is not None else None
    if patch.get("deadline"):
        raw_deadline = str(patch["deadline"]).strip()
        try:
            parsed_deadline = date.fromisoformat(raw_deadline)
        except ValueError as exc:
            raise ValueError(f"deadline 须为 YYYY-MM-DD 格式日期：{raw_deadline!r}") from exc
        state["deadline"] = parsed_deadline.isoformat()
    if patch.get("schedule_profile") == AGENT_INTERVIEW_SPRINT:
        state["schedule_profile"] = AGENT_INTERVIEW_SPRINT
        state.setdefault("sprint_start_date", next_workday(today).isoformat())
    elif "schedule_profile" in patch and patch["schedule_profile"] != AGENT_INTERVIEW_SPRINT:
        state.pop("schedule_profile", None)
    prefs[PREFERENCE_KEY] = state
    ws.preferences = prefs
    await session.flush()
    after = await get_study_plan_cadence(session, ctx)
    deadline_part = f"，目标日期 {after['deadline']}" if after.get("deadline") else ""
    return {
        "ok": True,
        "before": prev,
        "after": after,
        "value": after,
        "summary": f"已调整学习计划节奏（每日 {after['daily_minutes']} 分钟{deadline_part}）",
        "client_effects": [{"type": "refresh_context"}],
    }


def _serialize_mem(m: MemoryItem) -> dict[str, Any]:
    return {
        "id": m.id,
        "mtype": m.mtype,
        "tier": m.tier,
        "content": m.content,
        "slot_key": m.slot_key,
        "status": m.status,
        "source": m.source,
        "created_at": m.created_at.isoformat() if m.created_at else None,
    }


async def list_memories_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    f = filters or {}
    view = str(f.get("view") or "").strip().lower()
    if view == "dream_report":
        from app.domains.learning.dream_cleanup_ops import list_dream_reports_res

        return await list_dream_reports_res(session, ctx, filters=f)
    if view == "noise_preview":
        from app.domains.learning.dream_cleanup_ops import preview_noise_memories_res

        return await preview_noise_memories_res(session, ctx, include_auto=bool(f.get("include_auto", False)))
    stmt = select(MemoryItem).where(MemoryItem.workspace_id == _ws_id(ctx), MemoryItem.status == MemoryItem.STATUS_ACTIVE)
    if f.get("tier"):
        stmt = stmt.where(MemoryItem.tier == str(f["tier"]))
    if f.get("mtype"):
        stmt = stmt.where(MemoryItem.mtype == str(f["mtype"]))
    rows = (await session.scalars(stmt.order_by(MemoryItem.id.desc()).limit(100))).all()
    q = str(f.get("query") or "").strip().lower()
    if q:
        rows = [r for r in rows if q in r.content.lower() or q in r.mtype.lower()]
    return [_serialize_mem(r) for r in rows]


async def get_memory_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    try:
        mid = int(resource_id)
    except (TypeError, ValueError):
        return None
    row = await session.scalar(select(MemoryItem).where(MemoryItem.id == mid, MemoryItem.workspace_id == _ws_id(ctx)))
    return _serialize_mem(row) if row is not None else None


async def create_memory_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, MemoryCreateArgs) else MemoryCreateArgs.model_validate(params)
    if args.mtype in SYSTEM_PROTECTED_TYPES or args.mtype not in AUTONOMOUS_WRITABLE_TYPES:
        raise ValueError(f"受保护或不支持的记忆类型：{args.mtype}")
    tier_arg = None if args.tier == "auto" else args.tier
    res = await apply_autonomous_memory_write(
        session,
        _ws_id(ctx),
        mtype=args.mtype,
        content=args.content,
        tier=tier_arg,
        slot_key=args.slot_key,
        ttl_days=args.ttl_days,
        source="USER",
        source_ref="plugin:memory.create",
        confidence=1.0,
        reason=args.reason,
        embed=False,
    )
    item = res.get("item")
    if item is None:
        raise ValueError(f"创建记忆失败：{res.get('reason', 'invalid')}")
    ev = res.get("event") or {}
    return {
        "ok": True,
        "summary": f"已保存记忆（{item.mtype}）",
        "target_ref": f"memory:{item.id}",
        "before": {"op": "create", "created_id": item.id, "superseded_id": ev.get("superseded_id")},
        "after": _serialize_mem(item),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_create_memory(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    cid = before.get("created_id")
    if cid:
        await rollback_memory_item(session, _ws_id(ctx), int(cid))
        await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def update_memory_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, MemoryUpdateArgs) else MemoryUpdateArgs.model_validate(params)
    ws_id = _ws_id(ctx)
    row = await session.scalar(
        select(MemoryItem).where(MemoryItem.id == args.memory_id, MemoryItem.workspace_id == ws_id).with_for_update()
    )
    if row is None or row.status != MemoryItem.STATUS_ACTIVE:
        raise ValueError(f"记忆 #{args.memory_id} 不存在或非活跃状态。")
    if row.mtype in SYSTEM_PROTECTED_TYPES or row.mtype not in AUTONOMOUS_WRITABLE_TYPES:
        raise ValueError(f"系统实证记忆（{row.mtype}）受保护，禁止修改。")
    prev_snapshot = {"old_id": row.id, "content": row.content, "tier": row.tier}
    target_tier = normalize_tier(args.tier or row.tier, row.mtype)
    new_content = args.content.strip() if args.content is not None else row.content
    if new_content != row.content.strip():
        res = await apply_autonomous_memory_write(
            session, ws_id, mtype=row.mtype, content=new_content, tier=target_tier,
            slot_key=row.slot_key, ttl_days=args.ttl_days, source="USER",
            source_ref=f"memory:{row.id}", confidence=1.0, reason=args.reason or "更新记忆",
            supersedes_id=row.id, embed=False,
        )
        new_item = res.get("item")
        if new_item is None:
            raise ValueError("更新记忆失败。")
        return {
            "ok": True,
            "summary": f"已更新记忆 #{row.id} -> #{new_item.id}",
            "target_ref": f"memory:{new_item.id}",
            "before": {**prev_snapshot, "new_id": new_item.id},
            "after": _serialize_mem(new_item),
            "client_effects": [{"type": "refresh_context"}],
        }
    row.tier = target_tier
    row.updated_at = datetime.now(timezone.utc)
    await session.flush()
    return {
        "ok": True,
        "summary": f"已更新记忆 #{row.id} 层级为 {target_tier}",
        "target_ref": f"memory:{row.id}",
        "before": {**prev_snapshot, "new_id": None},
        "after": _serialize_mem(row),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_update_memory(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    ws_id = _ws_id(ctx)
    new_id = before.get("new_id")
    old_id = before.get("old_id")
    if new_id:
        await rollback_memory_item(session, ws_id, int(new_id))
    elif old_id:
        row = await session.scalar(select(MemoryItem).where(MemoryItem.id == int(old_id), MemoryItem.workspace_id == ws_id))
        if row is not None and before.get("tier"):
            row.tier = str(before["tier"])
    await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def delete_memory_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, MemoryDeleteArgs) else MemoryDeleteArgs.model_validate(params)
    ws_id = _ws_id(ctx)
    row: MemoryItem | None = None
    if args.memory_id is not None:
        row = await session.scalar(select(MemoryItem).where(MemoryItem.id == args.memory_id, MemoryItem.workspace_id == ws_id).with_for_update())
    elif args.query:
        q = args.query.strip().lower()
        rows = (await session.scalars(
            select(MemoryItem).where(MemoryItem.workspace_id == ws_id, MemoryItem.status == MemoryItem.STATUS_ACTIVE).order_by(MemoryItem.id.desc())
        )).all()
        row = next((r for r in rows if q in r.content.lower()), None)
    if row is None:
        raise ValueError("未找到匹配的活跃记忆。")
    if row.mtype in SYSTEM_PROTECTED_TYPES or row.mtype not in AUTONOMOUS_WRITABLE_TYPES:
        raise ValueError(f"系统实证记忆（{row.mtype}）受保护，禁止删除。")
    prev = {"memory_id": row.id, "prev_status": row.status, "prev_freshness": row.freshness}
    row.status = MemoryItem.STATUS_DISMISSED
    row.revision = int(row.revision or 1) + 1
    row.updated_at = datetime.now(timezone.utc)
    if row.mtype in LEARNING_TYPES:
        await invalidate_memory_dependents(session, ws_id, row.id, "用户删除学习记忆")
    await session.flush()
    return {
        "ok": True,
        "summary": f"已遗忘记忆 #{row.id}",
        "target_ref": f"memory:{row.id}",
        "before": prev,
        "after": _serialize_mem(row),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_delete_memory(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    mid = before.get("memory_id")
    if mid:
        row = await session.scalar(select(MemoryItem).where(MemoryItem.id == int(mid), MemoryItem.workspace_id == _ws_id(ctx)))
        if row is not None:
            row.status = str(before.get("prev_status") or MemoryItem.STATUS_ACTIVE)
            row.freshness = str(before.get("prev_freshness") or "CURRENT")
            row.updated_at = datetime.now(timezone.utc)
            await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}
