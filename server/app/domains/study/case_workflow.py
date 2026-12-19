"""Deterministic 4-stage Management Consulting Case & Strategy BA workflow (`run_workflow("case", ...)`)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.models import StudySession

CASE_STAGES: tuple[str, ...] = ("clarify", "issue_tree", "quant_exhibit", "synthesis")

CASE_STAGE_META: dict[str, dict[str, str]] = {
    "clarify": {
        "label_zh": "1. 问题澄清 (Clarify)",
        "label_en": "1. Clarify",
        "goal_zh": "锁定商业目标口径（利润率/绝对利润/份额）、时间窗口、地域客群与关键约束。",
        "default_visual": "table",
        "exhibit_title": "案例边界与关键口径澄清清单",
        "exhibit_prompt": "使用 render_visual(kind='table') 整理已确认的目标指标、约束条件与待核实口径。",
    },
    "issue_tree": {
        "label_zh": "2. 假设树拆解 (Issue Tree)",
        "label_en": "2. Issue Tree",
        "goal_zh": "构建 MECE 树或 North Star 公式树，明确首轮核心假设与排查优先级。",
        "default_visual": "mindmap",
        "exhibit_title": "MECE 问题树 / 北极星拆解结构",
        "exhibit_prompt": "使用 render_visual(kind='mindmap') 展示互斥穷举的一级/二级分支及优先假设路径。",
    },
    "quant_exhibit": {
        "label_zh": "3. 定量与 Exhibit 推演 (Quant & Exhibit)",
        "label_en": "3. Quant & Exhibit",
        "goal_zh": "读取图表异常拐点、先列算式再代入心算、校验单位与盈亏平衡敏感性。",
        "default_visual": "chart",
        "exhibit_title": "商业量化与 Exhibit 数据对比",
        "exhibit_prompt": "使用 render_visual(kind='chart' 或 'table', data_origin='teaching') 呈现渠道毛利、Sizing 漏斗或单元经济对比。",
    },
    "synthesis": {
        "label_zh": "4. 金字塔收口 (Synthesis)",
        "label_en": "4. Synthesis",
        "goal_zh": "30-45 秒结论先行汇报：拍板建议 → 2-3 条量化论据 → 核心风险与下一步试点。",
        "default_visual": "table",
        "exhibit_title": "高管汇报金字塔与风险缓解矩阵",
        "exhibit_prompt": "使用 render_visual(kind='table') 总结核心建议、预期量化收益、风险缓释与 90 天行动项。",
    },
}


class CaseStartArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    topic: str = Field(default="盈利能力诊断", min_length=1, max_length=200)
    track: Literal["consulting_upgrade", "tech_strategy_ba"] = "consulting_upgrade"
    case_prompt: str = Field(default="", max_length=2000)


class CaseAdvanceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    note: str = Field(default="", max_length=1000)
    target_stage: Literal["clarify", "issue_tree", "quant_exhibit", "synthesis"] | None = None
    exhibit_kind: Literal["table", "chart", "mindmap"] | None = None


class CaseStallTeachArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    stuck_on: str = Field(default="", max_length=500)
    concept: str = Field(default="", max_length=200)
    preferred_visual: Literal["table", "chart", "mindmap"] | None = None


class CaseRetestArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    scenario_twist: str = Field(default="", max_length=500)
    passed: bool | None = None
    notes: str = Field(default="", max_length=500)


class CaseEndArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    summary: str = Field(default="", max_length=1000)


def _ctx_ws(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _ctx_sid(ctx: Any) -> int | None:
    sid = getattr(ctx, "session_id", None)
    return int(sid) if sid is not None else None


async def _require_session(session: AsyncSession, ctx: Any) -> StudySession:
    sid = _ctx_sid(ctx)
    if sid is None:
        raise ValueError("Case 工作流需要绑定当前会话（session_id）。")
    row = await session.scalar(
        select(StudySession).where(StudySession.id == sid, StudySession.workspace_id == _ctx_ws(ctx))
    )
    if row is None:
        raise ValueError(f"会话 #{sid} 不存在或不属于当前工作区。")
    return row


def _build_visual_hint(
    stage: str,
    topic: str,
    track: str,
    *,
    kind_override: str | None = None,
) -> dict[str, Any]:
    meta = CASE_STAGE_META.get(stage, CASE_STAGE_META["clarify"])
    kind = kind_override or meta["default_visual"]
    return {
        "tool": "render_visual",
        "kind": kind,
        "stage": stage,
        "track": track,
        "title": f"{topic} · {meta['exhibit_title']}",
        "guidance": meta["exhibit_prompt"],
        "data_origin": "teaching",
    }


def _next_actions_for_state(state: dict[str, Any]) -> list[str]:
    if not state.get("active"):
        return ["start"]
    if state.get("retest_pending"):
        return ["retest", "stall_teach", "advance", "end"]
    if state.get("current_stage") == "synthesis":
        return ["end", "stall_teach", "retest"]
    return ["advance", "stall_teach", "retest", "end"]


async def run_case_workflow(
    action: str,
    session: AsyncSession,
    ctx: Any,
    params: Any = None,
) -> dict[str, Any]:
    """Execute deterministic state transitions for `StudySession.context['case_workflow']`."""
    srow = await _require_session(session, ctx)
    ctx_data = dict(srow.context or {})
    cur = dict(ctx_data.get("case_workflow") or {}) if isinstance(ctx_data.get("case_workflow"), dict) else {}
    rev = int(cur.get("revision") or 0)

    if action == "start":
        args = params if isinstance(params, CaseStartArgs) else CaseStartArgs.model_validate(params or {})
        stage = CASE_STAGES[0]
        hint = _build_visual_hint(stage, args.topic, args.track)
        nxt: dict[str, Any] = {
            "active": True,
            "workflow": "case",
            "status": "running",
            "track": args.track,
            "topic": args.topic,
            "case_prompt": args.case_prompt,
            "stages": list(CASE_STAGES),
            "current_stage_index": 0,
            "current_stage": stage,
            "completed_stages": [],
            "stall_count": 0,
            "retest_pending": False,
            "retest_count": 0,
            "exhibit_history": [hint],
            "notes": [],
            "revision": rev + 1,
        }
        srow.active_mode = "interview"
        srow.context = {**ctx_data, "case_workflow": nxt}
        await session.flush()
        return {
            "ok": True,
            "workflow": "case",
            "action": "start",
            "state": nxt,
            "stage_meta": CASE_STAGE_META[stage],
            "visual_exhibit_hint": hint,
            "next_allowed_actions": _next_actions_for_state(nxt),
            "client_effects": [{"type": "refresh_session"}],
        }

    if not cur or not cur.get("active"):
        raise ValueError("当前会话尚无进行中的 Case 工作流，请先调用 action='start'。")

    topic = str(cur.get("topic") or "商业案例")
    track = str(cur.get("track") or "consulting_upgrade")
    cur_idx = max(0, min(len(CASE_STAGES) - 1, int(cur.get("current_stage_index") or 0)))
    cur_stage = CASE_STAGES[cur_idx]
    completed = list(cur.get("completed_stages") or [])
    notes = list(cur.get("notes") or [])
    exhibits = list(cur.get("exhibit_history") or [])

    if action == "advance":
        args = params if isinstance(params, CaseAdvanceArgs) else CaseAdvanceArgs.model_validate(params or {})
        if cur_stage not in completed:
            completed.append(cur_stage)
        if args.note:
            notes.append({"stage": cur_stage, "note": args.note})

        if args.target_stage is not None:
            nxt_idx = CASE_STAGES.index(args.target_stage)
        else:
            nxt_idx = cur_idx + 1

        if nxt_idx >= len(CASE_STAGES):
            nxt = {
                **cur,
                "active": False,
                "status": "completed",
                "current_stage_index": len(CASE_STAGES) - 1,
                "current_stage": CASE_STAGES[-1],
                "completed_stages": completed,
                "retest_pending": False,
                "notes": notes,
                "revision": rev + 1,
            }
            srow.active_mode = "free"
            srow.context = {**ctx_data, "case_workflow": nxt}
            await session.flush()
            return {
                "ok": True,
                "workflow": "case",
                "action": "advance",
                "state": nxt,
                "stage_meta": CASE_STAGE_META[CASE_STAGES[-1]],
                "visual_exhibit_hint": None,
                "next_allowed_actions": ["start"],
                "client_effects": [{"type": "refresh_session"}],
            }

        nxt_stage = CASE_STAGES[nxt_idx]
        hint = _build_visual_hint(nxt_stage, topic, track, kind_override=args.exhibit_kind)
        exhibits.append(hint)
        nxt = {
            **cur,
            "current_stage_index": nxt_idx,
            "current_stage": nxt_stage,
            "completed_stages": completed,
            "retest_pending": False,
            "notes": notes,
            "exhibit_history": exhibits[-12:],
            "revision": rev + 1,
        }
        srow.context = {**ctx_data, "case_workflow": nxt}
        await session.flush()
        return {
            "ok": True,
            "workflow": "case",
            "action": "advance",
            "state": nxt,
            "stage_meta": CASE_STAGE_META[nxt_stage],
            "visual_exhibit_hint": hint,
            "next_allowed_actions": _next_actions_for_state(nxt),
            "client_effects": [{"type": "refresh_session"}],
        }

    if action == "stall_teach":
        args = params if isinstance(params, CaseStallTeachArgs) else CaseStallTeachArgs.model_validate(params or {})
        fallback_visual = "mindmap" if cur_stage in ("clarify", "issue_tree") else "table"
        hint = _build_visual_hint(
            cur_stage,
            topic,
            track,
            kind_override=args.preferred_visual or fallback_visual,
        )
        exhibits.append(hint)
        if args.stuck_on:
            notes.append({"stage": cur_stage, "stall": args.stuck_on})
        nxt = {
            **cur,
            "stall_count": int(cur.get("stall_count") or 0) + 1,
            "retest_pending": True,
            "last_stall_concept": args.concept or args.stuck_on or cur_stage,
            "notes": notes,
            "exhibit_history": exhibits[-12:],
            "revision": rev + 1,
        }
        srow.context = {**ctx_data, "case_workflow": nxt}
        await session.flush()
        return {
            "ok": True,
            "workflow": "case",
            "action": "stall_teach",
            "state": nxt,
            "stage_meta": CASE_STAGE_META[cur_stage],
            "visual_exhibit_hint": hint,
            "teach_guidance": (
                f"用户卡在「{args.stuck_on or cur_stage}」：请先调用 render_visual(kind='{hint['kind']}') "
                "讲透结构或算式骨架（禁止直接代算全题），随后在末尾抛出 1 个换变量的场景复测问题。"
            ),
            "next_allowed_actions": _next_actions_for_state(nxt),
            "client_effects": [{"type": "refresh_session"}],
        }

    if action == "retest":
        args = params if isinstance(params, CaseRetestArgs) else CaseRetestArgs.model_validate(params or {})
        twist = args.scenario_twist or f"围绕「{topic}」改变渠道补贴或价格弹性约束，要求重算优先决策。"
        passed = bool(args.passed)
        if args.notes or args.scenario_twist:
            notes.append({"stage": cur_stage, "retest_twist": twist, "passed": passed, "notes": args.notes})
        hint = _build_visual_hint(cur_stage, topic, track, kind_override="table")
        nxt = {
            **cur,
            "retest_count": int(cur.get("retest_count") or 0) + 1,
            "retest_pending": not passed,
            "last_retest_twist": twist,
            "notes": notes,
            "revision": rev + 1,
        }
        srow.context = {**ctx_data, "case_workflow": nxt}
        await session.flush()
        return {
            "ok": True,
            "workflow": "case",
            "action": "retest",
            "state": nxt,
            "stage_meta": CASE_STAGE_META[cur_stage],
            "visual_exhibit_hint": hint,
            "next_allowed_actions": _next_actions_for_state(nxt),
            "client_effects": [{"type": "refresh_session"}],
        }

    if action == "end":
        args = params if isinstance(params, CaseEndArgs) else CaseEndArgs.model_validate(params or {})
        if cur_stage not in completed:
            completed.append(cur_stage)
        if args.summary:
            notes.append({"stage": cur_stage, "final_summary": args.summary})
        nxt = {
            **cur,
            "active": False,
            "status": "completed",
            "completed_stages": completed,
            "retest_pending": False,
            "final_summary": args.summary,
            "notes": notes,
            "revision": rev + 1,
        }
        srow.active_mode = "free"
        srow.context = {**ctx_data, "case_workflow": nxt}
        await session.flush()
        return {
            "ok": True,
            "workflow": "case",
            "action": "end",
            "state": nxt,
            "stage_meta": CASE_STAGE_META[cur_stage],
            "visual_exhibit_hint": None,
            "next_allowed_actions": ["start"],
            "client_effects": [{"type": "refresh_session"}],
        }

    raise ValueError(f"未知 Case 工作流动作：{action!r}")


async def _case_start(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await run_case_workflow("start", session, ctx, params)


async def _case_advance(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await run_case_workflow("advance", session, ctx, params)


async def _case_stall_teach(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await run_case_workflow("stall_teach", session, ctx, params)


async def _case_retest(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await run_case_workflow("retest", session, ctx, params)


async def _case_end(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    return await run_case_workflow("end", session, ctx, params)


CASE_WORKFLOW_SPEC = WorkflowSpec(
    name="case",
    description="管理咨询 Case 四阶段状态机（clarify → issue_tree → quant_exhibit → synthesis），支持卡壳图表教学与换景复测。",
    required_pack_capability="case_exhibit",
    actions={
        "start": OpSpec(
            name="start",
            args_model=CaseStartArgs,
            risk="T1",
            handler=_case_start,
            description="启动咨询 Case 或大厂战略分析 4 阶段状态机。",
        ),
        "advance": OpSpec(
            name="advance",
            args_model=CaseAdvanceArgs,
            risk="T1",
            handler=_case_advance,
            description="推进 Case 状态机至下一阶段（clarify/issue_tree/quant_exhibit/synthesis）。",
        ),
        "stall_teach": OpSpec(
            name="stall_teach",
            args_model=CaseStallTeachArgs,
            risk="T1",
            handler=_case_stall_teach,
            description="记录卡壳并触发可视化骨架教学提示。",
        ),
        "retest": OpSpec(
            name="retest",
            args_model=CaseRetestArgs,
            risk="T1",
            handler=_case_retest,
            description="登记换变量场景复测题目或通过结果。",
        ),
        "end": OpSpec(
            name="end",
            args_model=CaseEndArgs,
            risk="T1",
            handler=_case_end,
            description="结束当前 Case 训练并落盘总结状态。",
        ),
    },
)

__all__ = [
    "CASE_STAGES",
    "CASE_STAGE_META",
    "CASE_WORKFLOW_SPEC",
    "CaseAdvanceArgs",
    "CaseEndArgs",
    "CaseRetestArgs",
    "CaseStallTeachArgs",
    "CaseStartArgs",
    "run_case_workflow",
]
