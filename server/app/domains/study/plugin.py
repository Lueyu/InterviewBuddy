"""Declarative Tier-A CapabilityPlugin registration for the Study domain (`STUDY_PLUGIN`)."""
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field
from app.ai.harness.contracts import (
    CapabilityPlugin,
    OpSpec,
    ResourceKind,
    SettingSpec,
    VisualKindSpec,
    WorkflowSpec,
)
from app.models import Workspace
from app.platform.runtime.profile import get_profile_defaults
from app.domains.study.case_workflow import CASE_WORKFLOW_SPEC
from app.domains.study.coach_contract import (
    COACH_RETAKE_VISUAL_SPEC,
    JD_BATTLEGROUND_VISUAL_SPEC,
    SESSION_COACH_FEEDBACK_SETTING,
)
from app.domains.study.voice_mock_workflow import VOICE_MOCK_WORKFLOW_SPEC
from app.domains.study.plugin_helpers import (
    EmptyWorkflowArgs,
    GrillStartArgs,
    ImportAdvanceArgs,
    InterviewerPressureValue,
    MockAdvanceArgs,
    get_competency_estimated_level,
    get_competency_evidence_coverage,
    get_interviewer_pressure,
    get_session_model,
    get_session_write_mode,
    grill_wf_action,
    import_wf_advance,
    import_wf_inspect,
    list_available_session_models,
    mock_wf_action,
    set_interviewer_pressure,
    set_session_model,
    set_session_write_mode,
)
from app.domains.study.plugin_resources import (
    CompetencyItemModel,
    NoteItemModel,
    NoteProposeArgs,
    PlanTaskCompleteArgs,
    PlanTaskCreateArgs,
    PlanTaskItemModel,
    PlanTaskUpdateArgs,
    complete_plan_task_op,
    create_plan_task_op,
    get_competency_res,
    get_note_res,
    get_plan_task,
    list_competency_res,
    list_notes_res,
    list_plan_tasks,
    propose_note_op,
    undo_complete_plan_task,
    undo_create_plan_task,
    undo_note_propose,
    undo_update_plan_task,
    update_plan_task_op,
)
from app.domains.study.teaching_tools.registry import (
    BLOCK_TYPE_ALIASES,
    TOOL_NAME_BY_TYPE,
    _TOOL_REGISTRY,
    validate_visual_tool_call,
)


def _make_visual_validator(tool_name: str):
    def _validate(
        _kind: str,
        raw: dict[str, Any] | str,
        sources: list[dict[str, Any]] | None = None,
        position: int = 0,
    ) -> tuple[dict[str, Any] | None, str | None]:
        return validate_visual_tool_call(tool_name, raw, sources or [], position)

    return _validate


def _build_visual_specs() -> tuple[VisualKindSpec, ...]:
    aliases_by_type: dict[str, list[str]] = {}
    for alias, target in BLOCK_TYPE_ALIASES.items():
        aliases_by_type.setdefault(target, []).append(alias)
    specs: list[VisualKindSpec] = []
    for tool_name, block_type, desc, schema in _TOOL_REGISTRY:
        alias_list = [tool_name, *aliases_by_type.get(block_type, ())]
        if block_type == "chart":
            alias_list.append("metric_chart")
        elif block_type == "interactive_lab":
            alias_list.append("demo")
        specs.append(
            VisualKindSpec(
                kind=block_type,
                description=desc,
                args_model=schema,
                validator=_make_visual_validator(tool_name),
                aliases=tuple(dict.fromkeys(alias_list)),
            )
        )
    return tuple(specs)


async def _mock_start(s: Any, c: Any, p: Any) -> dict[str, Any]:
    return await mock_wf_action("start", s, c, p)


async def _mock_advance(s: Any, c: Any, p: Any) -> dict[str, Any]:
    return await mock_wf_action("advance", s, c, p)


async def _mock_pause(s: Any, c: Any, p: Any) -> dict[str, Any]:
    return await mock_wf_action("pause", s, c, p)


async def _mock_resume(s: Any, c: Any, p: Any) -> dict[str, Any]:
    return await mock_wf_action("resume", s, c, p)


async def _mock_end(s: Any, c: Any, p: Any) -> dict[str, Any]:
    return await mock_wf_action("end", s, c, p)


async def _grill_start(s: Any, c: Any, p: Any) -> dict[str, Any]:
    return await grill_wf_action("start", s, c, p)


async def _grill_next_stage(s: Any, c: Any, p: Any) -> dict[str, Any]:
    return await grill_wf_action("next_stage", s, c, p)


async def _grill_exit(s: Any, c: Any, p: Any) -> dict[str, Any]:
    return await grill_wf_action("exit", s, c, p)


DEFAULT_VOICE_DAILY_MOCK_LIMIT = 2
VoiceDailyMockLimitValue = Annotated[int, Field(ge=1, le=50)]


async def get_voice_daily_mock_limit(session: Any, ctx: Any) -> int:
    ws = await session.get(Workspace, int(getattr(ctx, "workspace_id")))
    prefs = ws.preferences if ws is not None and isinstance(ws.preferences, dict) else {}
    voice_cfg = prefs.get("voice") if isinstance(prefs.get("voice"), dict) else {}
    raw = voice_cfg.get("daily_mock_limit")
    if isinstance(raw, int) and not isinstance(raw, bool) and 1 <= raw <= 50:
        return raw
    return DEFAULT_VOICE_DAILY_MOCK_LIMIT


async def set_voice_daily_mock_limit(session: Any, ctx: Any, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        raise ValueError("voice.daily_mock_limit 必须为 1..50 的整数。")
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("voice.daily_mock_limit 必须为 1..50 的整数。") from exc
    if not (1 <= limit <= 50):
        raise ValueError("voice.daily_mock_limit 须在 1 到 50 之间。")
    ws = await session.get(Workspace, int(getattr(ctx, "workspace_id")))
    if ws is None:
        raise ValueError("工作区不存在。")
    prev = await get_voice_daily_mock_limit(session, ctx)
    prefs = dict(ws.preferences or {}) if isinstance(ws.preferences, dict) else {}
    voice_cfg = dict(prefs.get("voice") or {}) if isinstance(prefs.get("voice"), dict) else {}
    voice_cfg["daily_mock_limit"] = limit
    prefs["voice"] = voice_cfg
    ws.preferences = prefs
    await session.flush()
    topology = get_profile_defaults().topology
    return {
        "ok": True,
        "before": prev,
        "after": limit,
        "value": limit,
        "policy": {
            "platform_quota_default": DEFAULT_VOICE_DAILY_MOCK_LIMIT,
            "byok_unlimited": True,
            "self_hosted_unlimited": True,
            "topology": topology,
        },
        "summary": f"已将每日语音模拟面试平台额度上限设为 {limit} 场（BYOK 与 self_hosted 默认不限）。",
        "client_effects": [{"type": "refresh_context"}],
    }


STUDY_PLUGIN = CapabilityPlugin(
    id="study",
    description="Study session controls, notes, learning plan tasks, workflows (mock/grill/import), 5 core skills, and visuals.",
    settings=(
        SettingSpec(
            path="session.model",
            scope="session",
            value_model=str | None,
            description="当前会话模型 / 切换更强或更快模型（别名：对话模型、换模型、model）。先查 get_settings 的 available_options 选择。",
            risk="T1",
            getter=get_session_model,
            setter=set_session_model,
            client_effect="set_session_model",
            ui_navigate="/settings?tab=models",
            synonyms=("模型", "切换模型", "换个更聪明模型", "对话模型", "model"),
            options_provider=list_available_session_models,
        ),
        SettingSpec(
            path="session.write_mode",
            scope="session",
            value_model=Literal["normal", "readonly"],
            description="当前会话写入/只读模式锁（别名：只讨论不写库、别写库、write mode），设为 readonly 禁止一切写库。若已是 readonly，面对记记忆/改设置等写入诉求严禁私自改回 normal 绕过，必须拒绝写入！",
            risk="T1",
            getter=get_session_write_mode,
            setter=set_session_write_mode,
            synonyms=("只读模式", "写入模式", "只讨论", "别写库", "write mode"),
        ),
        SettingSpec(
            path="session.interviewer_pressure",
            scope="session",
            value_model=InterviewerPressureValue,
            description="仅调节面试官压力与打断设置（别名：面试官压力、温柔一点别打断、追问强度、interviewer pressure），含 gentle / normal / stress 与 allow_interrupt，不要误调 grill/mock 工作流。",
            risk="T1",
            getter=get_interviewer_pressure,
            setter=set_interviewer_pressure,
            client_effect="set_interviewer_pressure",
            synonyms=("面试官压力", "追问强度", "interviewer pressure"),
        ),
        SettingSpec(
            path="competency.estimated_level",
            scope="workspace",
            value_model=dict[str, Any],
            description="各能力域实测掌握度 / 能力评分（只读证据，别名：掌握度、competency score），仅由独立考试计算。",
            risk="T0",
            getter=get_competency_estimated_level,
            setter=None,
            readonly=True,
            ui_navigate="/twin",
            synonyms=("能力评分", "实测分数", "掌握度", "competency score"),
        ),
        SettingSpec(
            path="competency.evidence_coverage",
            scope="workspace",
            value_model=dict[str, Any],
            description="能力域证据覆盖度 / 实证覆盖率（只读证据，别名：evidence coverage），展示独立作答样本量。",
            risk="T0",
            getter=get_competency_evidence_coverage,
            setter=None,
            readonly=True,
            ui_navigate="/twin",
            synonyms=("证据覆盖度", "实证覆盖率", "evidence coverage"),
        ),
        SettingSpec(
            path="voice.daily_mock_limit",
            scope="workspace",
            value_model=VoiceDailyMockLimitValue,
            description=(
                "平台额度用户每日语音模拟面试场次上限（整数 1..50，默认 2）；"
                "BYOK 用户与 self_hosted 部署模式默认不限（unlimited）。"
            ),
            risk="T1",
            getter=get_voice_daily_mock_limit,
            setter=set_voice_daily_mock_limit,
            ui_navigate="/settings",
            synonyms=("每日语音模拟面上限", "语音模拟面配额", "daily mock limit", "voice quota", "BYOK", "self_hosted"),
        ),
        SESSION_COACH_FEEDBACK_SETTING,
    ),
    resources=(
        ResourceKind(
            kind="note",
            description="工作区学习笔记（支持查询与 T2 提案保存）。",
            item_model=NoteItemModel,
            list_handler=list_notes_res,
            get_handler=get_note_res,
            ops={
                "propose": OpSpec(
                    name="propose",
                    args_model=NoteProposeArgs,
                    risk="T2",
                    handler=propose_note_op,
                    undo=undo_note_propose,
                    description="创建学习笔记（T2 审批生效并支持撤销）。",
                )
            },
        ),
        ResourceKind(
            kind="plan_task",
            description="每日学习计划与专项任务（T1 支持创建、更新、完成与撤销）。",
            item_model=PlanTaskItemModel,
            list_handler=list_plan_tasks,
            get_handler=get_plan_task,
            ops={
                "create": OpSpec(
                    name="create",
                    args_model=PlanTaskCreateArgs,
                    risk="T2",
                    handler=create_plan_task_op,
                    undo=undo_create_plan_task,
                    description="新增学习或复测任务（T2 审批确认后写入）。",
                ),
                "update": OpSpec(
                    name="update",
                    args_model=PlanTaskUpdateArgs,
                    risk="T1",
                    handler=update_plan_task_op,
                    undo=undo_update_plan_task,
                    description="修改学习任务标题、时长、截止日期或状态。",
                ),
                "complete": OpSpec(
                    name="complete",
                    args_model=PlanTaskCompleteArgs,
                    risk="T1",
                    handler=complete_plan_task_op,
                    undo=undo_complete_plan_task,
                    description="将学习任务标记为已完成。",
                ),
            },
        ),
        ResourceKind(
            kind="competency",
            description="工作区能力域对标目标与实测掌握度快照（只读）。",
            item_model=CompetencyItemModel,
            list_handler=list_competency_res,
            get_handler=get_competency_res,
            ops={},
            readonly=True,
        ),
    ),
    workflows=(
        WorkflowSpec(
            name="mock",
            description="多阶段结构化模拟面试工作流（start / advance / pause / resume / end）。",
            actions={
                "start": OpSpec(name="start", args_model=EmptyWorkflowArgs, risk="T1", handler=_mock_start),
                "advance": OpSpec(name="advance", args_model=MockAdvanceArgs, risk="T1", handler=_mock_advance),
                "pause": OpSpec(name="pause", args_model=EmptyWorkflowArgs, risk="T1", handler=_mock_pause),
                "resume": OpSpec(name="resume", args_model=EmptyWorkflowArgs, risk="T1", handler=_mock_resume),
                "end": OpSpec(name="end", args_model=EmptyWorkflowArgs, risk="T1", handler=_mock_end),
            },
        ),
        WorkflowSpec(
            name="grill",
            description="Grill 2.0 多层极限追问状态机（start / next_stage / exit）。",
            actions={
                "start": OpSpec(name="start", args_model=GrillStartArgs, risk="T1", handler=_grill_start),
                "next_stage": OpSpec(name="next_stage", args_model=EmptyWorkflowArgs, risk="T1", handler=_grill_next_stage),
                "exit": OpSpec(name="exit", args_model=EmptyWorkflowArgs, risk="T1", handler=_grill_exit),
            },
        ),
        WorkflowSpec(
            name="import",
            description="会话内面经逐题教学与覆盖进度清单（inspect / advance）。",
            actions={
                "inspect": OpSpec(name="inspect", args_model=EmptyWorkflowArgs, risk="T0", handler=import_wf_inspect),
                "advance": OpSpec(name="advance", args_model=ImportAdvanceArgs, risk="T1", handler=import_wf_advance),
            },
        ),
        CASE_WORKFLOW_SPEC,
        VOICE_MOCK_WORKFLOW_SPEC,
    ),
    skills_dir=Path(__file__).resolve().parent / "skill_directives",
    visuals=(*_build_visual_specs(), COACH_RETAKE_VISUAL_SPEC, JD_BATTLEGROUND_VISUAL_SPEC),
)

assert len(TOOL_NAME_BY_TYPE) == 11
