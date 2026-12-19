"""Async setting and workflow handlers for STUDY_PLUGIN."""
from __future__ import annotations

import os
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.model_registry import get_llm_registry, resolve_llm_config
from app.config import get_settings
from app.domains.config_control.benchmark_targets import inspect_benchmark_state
from app.domains.study.grill_engine import advance_grill_session_state
from app.domains.study.import_staging import hydrate_import_staging, update_import_staging
from app.domains.study.interview_workflow import WorkflowChange, change_workflow, normalize_workflow
from app.models import StudySession, Workspace


class InterviewerPressureValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["gentle", "normal", "realistic", "stress"] = "normal"
    allow_interrupt: bool = True


class EmptyWorkflowArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MockAdvanceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skip: bool = False
    converge: bool = False


class GrillStartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Literal["project", "interview_exp", "design", "answer"] = "project"
    intensity: Literal["deep", "devil"] = "devil"


class ImportAdvanceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question_number: int | None = Field(default=None, ge=1, le=30)
    mark_current_covered: bool = True
    open_commit_card: bool = False


def _ctx_ws(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _ctx_sid(ctx: Any) -> int | None:
    sid = getattr(ctx, "session_id", None)
    return int(sid) if sid is not None else None


async def _require_study_session(session: AsyncSession, ctx: Any) -> StudySession:
    sid = _ctx_sid(ctx)
    if sid is None:
        raise ValueError("当前操作需要绑定会话（session_id）。")
    row = await session.scalar(
        select(StudySession).where(StudySession.id == sid, StudySession.workspace_id == _ctx_ws(ctx))
    )
    if row is None:
        raise ValueError(f"会话 #{sid} 不存在或不属于当前工作区。")
    return row


async def _known_available_models(session: AsyncSession, ws_id: int) -> set[str]:
    known: set[str] = set()
    rt_settings = get_settings()
    default_prov = (
        os.environ.get("LLM_PROVIDER")
        or str(getattr(rt_settings, "llm_provider", "") or "")
    ).strip().lower()
    for scope_id in (ws_id, None):
        try:
            reg = await get_llm_registry(workspace_id=scope_id, session=session)
        except Exception:
            continue
        for prov in reg.get("providers") or ():
            for m in prov.get("models") or ():
                if m.get("enabled", True):
                    if m.get("id"):
                        known.add(str(m["id"]).strip())
                    if m.get("model"):
                        known.add(str(m["model"]).strip())
    for var_name in ("LLM_MODEL", "STUDY_STRONG_MODEL", "STUDY_FALLBACK_MODEL", "RSI_JUDGE_MODEL"):
        m_val = os.environ.get(var_name, "").strip()
        if not m_val:
            continue
        known.add(m_val)
        if default_prov and "::" not in m_val:
            known.add(f"{default_prov}::{m_val}")
    for attr_name in ("llm_model", "study_strong_model", "study_fallback_model"):
        s_val = str(getattr(rt_settings, attr_name, "") or "").strip()
        if not s_val:
            continue
        known.add(s_val)
        if default_prov and "::" not in s_val:
            known.add(f"{default_prov}::{s_val}")
    try:
        cfg = resolve_llm_config(rt_settings)
        if isinstance(cfg, dict) and cfg.get("model"):
            m_name = str(cfg["model"]).strip()
            known.add(m_name)
            if cfg.get("provider"):
                known.add(f"{cfg['provider']}::{m_name}")
    except Exception:
        pass
    return known


async def list_available_session_models(session: AsyncSession, ctx: Any) -> list[str]:
    known = await _known_available_models(session, _ctx_ws(ctx))
    canonical = sorted(m for m in known if "::" in m)
    return canonical or sorted(known)


async def get_session_model(session: AsyncSession, ctx: Any) -> str | None:
    sid = _ctx_sid(ctx)
    if sid is None:
        return None
    row = await session.scalar(select(StudySession).where(StudySession.id == sid, StudySession.workspace_id == _ctx_ws(ctx)))
    if row is None:
        return None
    val = (row.context or {}).get("active_model_id")
    return str(val).strip() if isinstance(val, str) and val.strip() else None


async def set_session_model(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    srow = await _require_study_session(session, ctx)
    prev = (srow.context or {}).get("active_model_id")
    if value is None or (isinstance(value, str) and not value.strip()):
        next_ctx = {**(srow.context or {})}
        next_ctx.pop("active_model_id", None)
        srow.context = next_ctx
        await session.flush()
        return {
            "ok": True,
            "before": prev,
            "after": None,
            "value": None,
            "summary": "已恢复会话默认模型",
            "client_effects": [{"type": "set_session_model", "value": "", "model_id": ""}],
        }
    clean = str(value).strip()
    known = await _known_available_models(session, _ctx_ws(ctx))
    if clean not in known:
        raise ValueError(f"模型 {clean!r} 不在当前可用模型列表中。")
    srow.context = {**(srow.context or {}), "active_model_id": clean}
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": clean,
        "value": clean,
        "summary": f"已切换当前会话模型为 {clean}",
        "client_effects": [{"type": "set_session_model", "value": clean, "model_id": clean}],
    }


async def get_session_write_mode(session: AsyncSession, ctx: Any) -> str:
    sid = _ctx_sid(ctx)
    if sid is None:
        return "normal"
    row = await session.scalar(select(StudySession).where(StudySession.id == sid, StudySession.workspace_id == _ctx_ws(ctx)))
    raw = ((row.context or {}).get("write_mode") if row is not None else None) or "normal"
    return "readonly" if raw == "readonly" else "normal"


async def set_session_write_mode(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    srow = await _require_study_session(session, ctx)
    prev = await get_session_write_mode(session, ctx)
    norm = "normal" if value is None else str(value).strip().lower()
    if norm not in ("normal", "readonly"):
        raise ValueError("session.write_mode 仅支持 'normal' 或 'readonly'。")
    srow.context = {**(srow.context or {}), "write_mode": norm}
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": norm,
        "value": norm,
        "summary": f"已将当前会话写入模式设为 {norm}",
        "client_effects": [{"type": "refresh_session"}],
    }


async def get_interviewer_pressure(session: AsyncSession, ctx: Any) -> dict[str, Any]:
    sid = _ctx_sid(ctx)
    default_val = {"mode": "normal", "allow_interrupt": True}
    if sid is None:
        return default_val
    row = await session.scalar(select(StudySession).where(StudySession.id == sid, StudySession.workspace_id == _ctx_ws(ctx)))
    saved = (row.context or {}).get("interviewer_pressure") if row is not None else None
    if not isinstance(saved, dict):
        return default_val
    mode = str(saved.get("mode") or "normal").strip().lower()
    if mode not in ("gentle", "normal", "realistic", "stress"):
        mode = "normal"
    return {"mode": mode, "allow_interrupt": bool(saved.get("allow_interrupt", True))}


async def set_interviewer_pressure(session: AsyncSession, ctx: Any, value: Any) -> dict[str, Any]:
    srow = await _require_study_session(session, ctx)
    prev = await get_interviewer_pressure(session, ctx)
    if value is None:
        new_val = {"mode": "normal", "allow_interrupt": True}
    elif isinstance(value, str):
        mode = value.strip().lower()
        if mode not in ("gentle", "normal", "realistic", "stress"):
            raise ValueError(f"不支持的压力模式：{value!r}")
        new_val = {"mode": mode, "allow_interrupt": prev["allow_interrupt"]}
    else:
        parsed = value if isinstance(value, InterviewerPressureValue) else InterviewerPressureValue.model_validate(value)
        new_val = {"mode": parsed.mode, "allow_interrupt": bool(parsed.allow_interrupt)}
    srow.context = {**(srow.context or {}), "interviewer_pressure": new_val}
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": new_val,
        "value": new_val,
        "summary": f"已调整面试官压力为 {new_val['mode']}（打断={'开启' if new_val['allow_interrupt'] else '关闭'}）",
        "client_effects": [
            {
                "type": "set_interviewer_pressure",
                "value": new_val,
                "mode": new_val["mode"],
                "interrupt_enabled": new_val["allow_interrupt"],
            }
        ],
    }


async def get_competency_estimated_level(session: AsyncSession, ctx: Any) -> dict[str, Any]:
    ws = await session.get(Workspace, _ctx_ws(ctx))
    if ws is None:
        return {}
    bm = await inspect_benchmark_state(session, ws)
    return {s["key"]: s["measured_level"] for s in bm["skills"]}


async def get_competency_evidence_coverage(session: AsyncSession, ctx: Any) -> dict[str, Any]:
    ws = await session.get(Workspace, _ctx_ws(ctx))
    if ws is None:
        return {}
    bm = await inspect_benchmark_state(session, ws)
    return {s["key"]: s["evidence_coverage"] for s in bm["skills"]}


async def mock_wf_action(action: str, session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    srow = await _require_study_session(session, ctx)
    cur = normalize_workflow((srow.context or {}).get("interview_workflow"))
    rev = int((cur or {}).get("revision", 0))
    if action == "start":
        nxt = change_workflow(None, WorkflowChange(operation="start", expected_revision=0, workflow="mock"))
        srow.active_mode = "mock"
    elif action == "end":
        base = dict(cur or {"id": "mock", "steps": ["面试准备", "自我介绍", "技术问答", "系统设计", "行为问题", "复盘报告"], "skipped": []})
        base["status"] = "completed"
        base["current"] = len(base.get("steps") or [])
        base["revision"] = rev + 1
        nxt = base
        srow.active_mode = "free"
    elif action == "advance":
        parsed = params if isinstance(params, MockAdvanceArgs) else MockAdvanceArgs.model_validate(params or {})
        op = "skip" if parsed.skip else ("converge" if parsed.converge else "advance")
        nxt = change_workflow(cur, WorkflowChange(operation=op, expected_revision=rev), answer_ready=True, can_converge=True)
    else:
        nxt = change_workflow(cur, WorkflowChange(operation=action, expected_revision=rev))
    srow.context = {**(srow.context or {}), "interview_workflow": nxt}
    await session.flush()
    return {"ok": True, "workflow": "mock", "action": action, "state": nxt, "client_effects": [{"type": "refresh_session"}]}


async def grill_wf_action(action: str, session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    srow = await _require_study_session(session, ctx)
    cur = (srow.context or {}).get("grill_state")
    pack_id = getattr(ctx, "pack_id", None) or (srow.context or {}).get("pinned_pack_id")
    if action == "start":
        parsed = params if isinstance(params, GrillStartArgs) else GrillStartArgs.model_validate(params or {})
        nxt = advance_grill_session_state(
            cur if isinstance(cur, dict) else None,
            explicit_grill_invoked=True,
            skill_params={"target": parsed.target, "intensity": parsed.intensity},
            user_text="",
            session_context=srow.context or {},
            project_id=getattr(ctx, "project_id", None) or (srow.context or {}).get("project_id"),
            pack_id=str(pack_id) if pack_id else None,
        )
        srow.active_mode = "interview"
    elif action == "next_stage":
        nxt = advance_grill_session_state(
            cur if isinstance(cur, dict) else {"active": True, "target": "project", "current_stage_index": 0},
            explicit_grill_invoked=False,
            skill_params=None,
            user_text="next stage",
            session_context=srow.context or {},
            pack_id=str(pack_id) if pack_id else None,
        )
    else:
        nxt = advance_grill_session_state(
            cur if isinstance(cur, dict) else {"active": True, "target": "project", "current_stage_index": 0},
            explicit_grill_invoked=False,
            skill_params=None,
            user_text="exit grill",
            session_context=srow.context or {},
            pack_id=str(pack_id) if pack_id else None,
        )
        srow.active_mode = "free"
    srow.context = {**(srow.context or {}), "grill_state": nxt}
    await session.flush()
    return {"ok": True, "workflow": "grill", "action": action, "state": nxt, "client_effects": [{"type": "refresh_session"}]}


async def import_wf_inspect(session: AsyncSession, ctx: Any, _params: Any) -> dict[str, Any]:
    srow = await _require_study_session(session, ctx)
    staging = await hydrate_import_staging(session, _ctx_ws(ctx), srow)
    return {"ok": True, "has_import": bool(staging), "staging": staging}


async def import_wf_advance(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    srow = await _require_study_session(session, ctx)
    args = params if isinstance(params, ImportAdvanceArgs) else ImportAdvanceArgs.model_validate(params or {})
    raw = (srow.context or {}).get("interview_import")
    if not isinstance(raw, dict) or not (raw.get("items") or []):
        raise ValueError("当前会话没有进行中的面经清单。")
    items = raw["items"]
    n = len(items)
    cur_idx = int(raw.get("active_index", 0))
    next_idx: int | None = None
    open_commit = args.open_commit_card
    if args.question_number is not None and not (args.mark_current_covered and args.question_number - 1 == cur_idx):
        next_idx = max(0, min(n - 1, args.question_number - 1))
    elif not open_commit:
        if cur_idx + 1 < n:
            next_idx = cur_idx + 1
        else:
            open_commit = True
    updated = await update_import_staging(
        session,
        _ctx_ws(ctx),
        srow,
        active_index=next_idx,
        mark_covered_index=cur_idx if args.mark_current_covered else None,
        show_commit_card=True if open_commit else None,
    )
    return {"ok": True, "workflow": "import", "action": "advance", "staging": updated, "client_effects": [{"type": "refresh_session"}]}
