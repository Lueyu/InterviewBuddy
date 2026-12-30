"""Declarative Tier-A CapabilityPlugin registration for the Study domain (`STUDY_PLUGIN`)."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace as dc_replace
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, Literal

from pydantic import Field
from sqlalchemy import select

from app.ai.harness.contracts import (
    CapabilityPlugin,
    OpSpec,
    ResourceKind,
    SettingSpec,
    VisualKindSpec,
    WorkflowSpec,
)
from app.ai.harness.policy.mode_guard import (
    apply_guarded_session_write_mode,
    session_write_mode_risk,
)
from app.domains.study import voice_mock_workflow as _vmw
from app.domains.study import voice_session as _voice_session
from app.domains.study.case_workflow import CASE_WORKFLOW_SPEC
from app.domains.study.coach_contract import (
    COACH_RETAKE_VISUAL_SPEC,
    JD_BATTLEGROUND_VISUAL_SPEC,
    SESSION_COACH_FEEDBACK_SETTING,
)
from app.domains.study.curriculum.author_workflow import CURRICULUM_AUTHOR_WORKFLOW_SPEC
from app.domains.study.curriculum.mastery_gate import STUDY_MASTERY_WORKFLOW_SPEC
from app.ai.harness.tools.generic import resource_tools as _resource_tools
from app.domains.study.knowledge_doc_ops import (
    KnowledgeDocIdArgs,
    delete_knowledge_doc_op,
    prepare_knowledge_doc_proposal,
    retry_knowledge_doc_op,
)
from app.domains.study.voice_mock_ops import (
    undo_voice_mock_retest_batch_wf,
    voice_mock_report_wf,
    voice_mock_retest_batch_wf,
)
from app.domains.study.knowledge_doc_resource import (
    KnowledgeDocItemModel,
    get_knowledge_doc_res,
    list_knowledge_docs_res,
)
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
    _TOOL_REGISTRY,
    BLOCK_TYPE_ALIASES,
    TOOL_NAME_BY_TYPE,
    validate_visual_tool_call,
)
from app.domains.study.daily_plan_resource import (
    DAILY_PLAN_RESOURCE_KIND,
    PLAN_TASK_EXTRA_OPS,
)
from app.domains.study.srs_resource import SRS_CARD_RESOURCE_KIND
from app.domains.study.voice_mock_workflow import VOICE_MOCK_WORKFLOW_SPEC
from app.models import Workspace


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


def _wf_action(fn: Any, action: str):
    async def _handler(s: Any, c: Any, p: Any) -> dict[str, Any]:
        return await fn(action, s, c, p)

    return _handler


PLATFORM_VOICE_DAILY_MOCK_HARD_LIMIT = 2
DEFAULT_VOICE_DAILY_MOCK_LIMIT = PLATFORM_VOICE_DAILY_MOCK_HARD_LIMIT
VoiceDailyMockLimitValue = Annotated[int, Field(ge=1, le=50)]


def get_voice_personal_daily_mock_limit(ws_prefs: Mapping[str, Any] | None) -> int | None:
    """Read optional workspace personal daily reminder/self-cap (1..50), or None if unset."""
    prefs = ws_prefs if isinstance(ws_prefs, Mapping) else {}
    voice_cfg = prefs.get("voice") if isinstance(prefs.get("voice"), Mapping) else {}
    raw = voice_cfg.get("personal_daily_mock_limit")
    if raw is None:
        raw = voice_cfg.get("daily_mock_limit")
    if isinstance(raw, int) and not isinstance(raw, bool) and 1 <= raw <= 50:
        return raw
    return None


def compute_effective_voice_daily_limit(
    *,
    platform_hard_limit: int | None,
    personal_limit: int | None,
) -> tuple[int | None, bool, str]:
    """Combine immutable platform hard cap with optional personal self-cap; preference never widens platform cap."""
    if platform_hard_limit is not None:
        if personal_limit is not None:
            effective = min(platform_hard_limit, personal_limit)
            clamped = personal_limit > platform_hard_limit
            source = "personal_limit" if personal_limit < platform_hard_limit else "platform_hard_limit"
            return effective, clamped, source
        return platform_hard_limit, False, "platform_hard_limit"
    if personal_limit is not None:
        return personal_limit, False, "personal_limit"
    return None, False, "unlimited"


async def resolve_voice_daily_mock_policy(
    session: Any,
    workspace_id: int,
    *,
    ws: Workspace | None = None,
    has_byok: bool | None = None,
    used_today: int | None = None,
) -> dict[str, Any]:
    """Compute authoritative separated platform hard cap, personal preference, and effective daily voice mock limit."""
    target_ws = ws if ws is not None else await session.get(Workspace, int(workspace_id))
    personal_limit = get_voice_personal_daily_mock_limit(target_ws.preferences if target_ws is not None else None)
    profile_defaults = _vmw.get_profile_defaults()
    byok_active = (
        bool(has_byok)
        if has_byok is not None
        else (await _vmw._workspace_has_byok(session, target_ws) if target_ws is not None else False)
    )
    platform_enforced = profile_defaults.daily_spend_fuse_cny is not None and not byok_active
    platform_hard_limit = PLATFORM_VOICE_DAILY_MOCK_HARD_LIMIT if platform_enforced else None
    effective_limit, clamped, limit_source = compute_effective_voice_daily_limit(
        platform_hard_limit=platform_hard_limit,
        personal_limit=personal_limit,
    )
    used = (
        int(used_today)
        if used_today is not None
        else (await _vmw._count_today_voice_mocks(session, int(workspace_id)) if target_ws is not None else 0)
    )
    remaining = max(0, effective_limit - used) if effective_limit is not None else None
    return {
        "platform_hard_limit": platform_hard_limit,
        "personal_limit": personal_limit,
        "effective_limit": effective_limit,
        "used_today": used,
        "remaining_today": remaining,
        "clamped_by_platform": clamped,
        "byok_active": byok_active,
        "limit_source": limit_source,
        "platform_quota_default": PLATFORM_VOICE_DAILY_MOCK_HARD_LIMIT,
        "byok_unlimited": True,
        "self_hosted_unlimited": True,
        "topology": profile_defaults.topology,
    }


def _attach_voice_quota_fields(payload: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    return {
        **payload,
        "platform_hard_limit": policy["platform_hard_limit"],
        "personal_limit": policy["personal_limit"],
        "effective_limit": policy["effective_limit"],
        "used_today": policy["used_today"],
        "clamped_by_platform": policy["clamped_by_platform"],
        "limit_source": policy["limit_source"],
        "quota": policy,
    }


def _with_clamped_voice_ctx(ctx: Any, effective_limit: int | None, platform_hard_limit: int | None) -> Any:
    cur_settings = dict(getattr(ctx, "settings_values", None) or {})
    cur_settings["voice.platform_hard_limit"] = platform_hard_limit
    if effective_limit is not None:
        cur_settings["voice.daily_mock_limit"] = effective_limit
    else:
        cur_settings.pop("voice.daily_mock_limit", None)
    if hasattr(ctx, "__dataclass_fields__"):
        return dc_replace(ctx, settings_values=cur_settings)
    base = {k: getattr(ctx, k) for k in dir(ctx) if not k.startswith("_") and not callable(getattr(ctx, k))}
    base["settings_values"] = cur_settings
    return SimpleNamespace(**base)


async def run_guarded_voice_mock_action(action: str, session: Any, ctx: Any, params: Any = None) -> dict[str, Any]:
    """Enforce serialized last-slot quota, session reuse, and separated platform/personal limits across Chat & REST."""
    if action not in ("start", "status"):
        return await _vmw.run_voice_mock_action(action, session, ctx, params)
    ws_id = int(ctx.workspace_id)
    if action == "status":
        res = await _vmw.run_voice_mock_action("status", session, ctx, params)
        policy = await resolve_voice_daily_mock_policy(session, ws_id)
        return _attach_voice_quota_fields(res, policy)

    if getattr(ctx, "is_demo", False):
        raise ValueError("演示工作区仅支持只读浏览。")
    # Exclusive workspace row lock serializes concurrent last-slot start requests.
    ws = await session.scalar(select(Workspace).where(Workspace.id == ws_id).with_for_update())
    if ws is None:
        raise ValueError("Workspace not found")
    existing = await session.scalar(_voice_session.current_query(ws_id).with_for_update())
    if existing is not None:
        res = await _vmw.run_voice_mock_action("status", session, ctx, {"session_id": existing.id})
        policy = await resolve_voice_daily_mock_policy(session, ws_id, ws=ws)
        return _attach_voice_quota_fields(res, policy)

    policy = await resolve_voice_daily_mock_policy(session, ws_id, ws=ws)
    eff = policy["effective_limit"]
    if eff is not None and policy["used_today"] >= eff:
        reason_label = (
            f"平台每日硬上限（{policy['platform_hard_limit']} 次/天）"
            if policy["limit_source"] == "platform_hard_limit"
            else f"个人每日自限提醒（{policy['personal_limit']} 次/天）"
        )
        return _attach_voice_quota_fields(
            {
                "ok": False,
                "error_code": "DAILY_MOCK_LIMIT_REACHED",
                "ui_navigate": "/settings?tab=models",
                "message": f"今日语音模拟面试已达生效上限（{eff} 次/天，受限于{reason_label}）。可明天再试或检查个人模型配置。",
                "daily_limit": eff,
            },
            policy,
        )
    safe_ctx = _with_clamped_voice_ctx(ctx, eff, policy["platform_hard_limit"])
    res = await _vmw.run_voice_mock_action("start", session, safe_ctx, params)
    updated_policy = await resolve_voice_daily_mock_policy(session, ws_id, ws=ws)
    return _attach_voice_quota_fields(res, updated_policy)


async def _guarded_set_session_write_mode(session: Any, ctx: Any, value: Any) -> dict[str, Any]:
    return await apply_guarded_session_write_mode(session, ctx, value)


async def get_voice_daily_mock_limit(session: Any, ctx: Any) -> int:
    ws = await session.get(Workspace, int(ctx.workspace_id))
    personal = get_voice_personal_daily_mock_limit(ws.preferences if ws is not None else None)
    return personal if personal is not None else DEFAULT_VOICE_DAILY_MOCK_LIMIT


async def set_voice_daily_mock_limit(session: Any, ctx: Any, value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        raise ValueError("voice.daily_mock_limit 必须为 1..50 的整数。")
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("voice.daily_mock_limit 必须为 1..50 的整数。") from exc
    if not (1 <= limit <= 50):
        raise ValueError("voice.daily_mock_limit 须在 1 到 50 之间。")
    ws = await session.get(Workspace, int(ctx.workspace_id))
    if ws is None:
        raise ValueError("工作区不存在。")
    prev = await get_voice_daily_mock_limit(session, ctx)
    prefs = dict(ws.preferences or {}) if isinstance(ws.preferences, dict) else {}
    voice_cfg = dict(prefs.get("voice") or {}) if isinstance(prefs.get("voice"), dict) else {}
    voice_cfg["personal_daily_mock_limit"] = limit
    voice_cfg["daily_mock_limit"] = limit
    prefs["voice"] = voice_cfg
    ws.preferences = prefs
    await session.flush()
    policy = await resolve_voice_daily_mock_policy(session, ws.id, ws=ws)
    eff_desc = f"{policy['effective_limit']} 场/天" if policy["effective_limit"] is not None else "不限"
    clamp_note = (
        f"（当前受平台硬上限 {policy['platform_hard_limit']} 场/天限制，实际生效上限为 {eff_desc}；个人偏好不会放大平台额度）"
        if policy["clamped_by_platform"]
        else f"（当前生效上限为 {eff_desc}；BYOK 与 self_hosted 无平台硬上限）"
    )
    return {
        "ok": True,
        "before": prev,
        "after": limit,
        "value": limit,
        "platform_hard_limit": policy["platform_hard_limit"],
        "personal_limit": policy["personal_limit"],
        "effective_limit": policy["effective_limit"],
        "clamped_by_platform": policy["clamped_by_platform"],
        "byok_active": policy["byok_active"],
        "limit_source": policy["limit_source"],
        "policy": policy,
        "summary": f"已保存每日语音模拟面试个人自限提醒为 {limit} 场{clamp_note}。",
        "client_effects": [{"type": "refresh_context"}],
    }


_resource_tools.register_resource_proposal_preparer("knowledge_doc", prepare_knowledge_doc_proposal)


def _build_guarded_voice_mock_workflow_spec() -> WorkflowSpec:
    actions = dict(VOICE_MOCK_WORKFLOW_SPEC.actions)
    for act_name in ("start", "status"):
        if act_name in actions:
            orig = actions[act_name]
            def _make_h(a_name: str):
                async def _h(s: Any, c: Any, p: Any) -> dict[str, Any]:
                    return await run_guarded_voice_mock_action(a_name, s, c, p)
                return _h
            actions[act_name] = dc_replace(orig, handler=_make_h(act_name))
    vm_args = _vmw.VoiceMockActionArgs
    actions["report"] = OpSpec(name="report", args_model=vm_args, risk="T0", readonly=True, handler=voice_mock_report_wf, ui_navigate="/twin", description="读取指定或最近一次语音模拟面试完整复盘报告与链接。")
    actions["retest_batch"] = OpSpec(name="retest_batch", args_model=vm_args, risk="T1", handler=voice_mock_retest_batch_wf, undo=undo_voice_mock_retest_batch_wf, ui_navigate="/twin", description="基于真实 LLM 语音模拟失分生成巩固练习任务（练习态/未评分严格 fail-closed）。")
    return dc_replace(VOICE_MOCK_WORKFLOW_SPEC, actions=actions)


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
            description="当前会话写入/只读模式锁（别名：只讨论不写库、别写库、write mode），收紧为 readonly 即时生效并禁止写入；从 readonly 放宽为 normal 须经可信 Web 交互确认（绑定会话、原状态与版本）。",
            risk=session_write_mode_risk,
            getter=get_session_write_mode,
            setter=_guarded_set_session_write_mode,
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
                "每日语音模拟面试个人自限提醒（整数 1..50）；"
                "平台硬上限（默认 2）与个人偏好严格分离，生效上限取 min(平台硬上限, 个人偏好) 且不会放大平台额度；"
                "BYOK 用户与 self_hosted 部署模式无平台硬上限。"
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
            description="已保存的学习与复测任务。创建/删除需审批，更新/完成/顺延改期可直接执行，支持撤销。",
            query_scope="仅含已保存任务，不含推荐课程、冲刺日程与到期 SRS 卡。问“今天学什么/排期”请改查 daily_plan。",
            item_model=PlanTaskItemModel,
            list_handler=list_plan_tasks,
            get_handler=get_plan_task,
            ops={
                "create": OpSpec(name="create", args_model=PlanTaskCreateArgs, risk="T2", handler=create_plan_task_op, undo=undo_create_plan_task, description="新增学习或复测任务（T2 审批确认后写入）。"),
                "update": OpSpec(name="update", args_model=PlanTaskUpdateArgs, risk="T1", handler=update_plan_task_op, undo=undo_update_plan_task, description="修改学习任务标题、时长、截止日期或状态。"),
                "complete": OpSpec(name="complete", args_model=PlanTaskCompleteArgs, risk="T1", handler=complete_plan_task_op, undo=undo_complete_plan_task, description="将学习任务标记为已完成。"),
                **PLAN_TASK_EXTRA_OPS,
            },
        ),
        SRS_CARD_RESOURCE_KIND,
        DAILY_PLAN_RESOURCE_KIND,
        ResourceKind(
            kind="competency",
            description="工作区能力域对标目标与实测掌握度快照（只读）。",
            item_model=CompetencyItemModel,
            list_handler=list_competency_res,
            get_handler=get_competency_res,
            ops={},
            readonly=True,
        ),
        ResourceKind(
            kind="knowledge_doc",
            description="工作区知识库文档探索与治理（大纲、#p0 精读、?grep=检索、?diagnostics=1 诊断、retry 重试索引、delete 审批删除）。",
            item_model=KnowledgeDocItemModel,
            list_handler=list_knowledge_docs_res,
            get_handler=get_knowledge_doc_res,
            ops={
                "retry": OpSpec(name="retry", args_model=KnowledgeDocIdArgs, risk="T1", handler=retry_knowledge_doc_op, ui_navigate="/library/materials", description="重跑已有解析文本的上传文档切片与索引。"),
                "delete": OpSpec(name="delete", args_model=KnowledgeDocIdArgs, risk="T2", handler=delete_knowledge_doc_op, ui_navigate="/library/materials", description="永久删除指定上传文档及其索引（T2 审批确认，不可撤销）。"),
            },
        ),
    ),
    workflows=(
        WorkflowSpec(
            name="mock",
            description="多阶段结构化模拟面试工作流（start / advance / pause / resume / end）。",
            actions={
                "start": OpSpec(name="start", args_model=EmptyWorkflowArgs, risk="T1", handler=_wf_action(mock_wf_action, "start")),
                "advance": OpSpec(name="advance", args_model=MockAdvanceArgs, risk="T1", handler=_wf_action(mock_wf_action, "advance")),
                "pause": OpSpec(name="pause", args_model=EmptyWorkflowArgs, risk="T1", handler=_wf_action(mock_wf_action, "pause")),
                "resume": OpSpec(name="resume", args_model=EmptyWorkflowArgs, risk="T1", handler=_wf_action(mock_wf_action, "resume")),
                "end": OpSpec(name="end", args_model=EmptyWorkflowArgs, risk="T1", handler=_wf_action(mock_wf_action, "end")),
            },
        ),
        WorkflowSpec(
            name="grill",
            description="Grill 2.0 多层极限追问状态机（start / next_stage / exit）。",
            actions={
                "start": OpSpec(name="start", args_model=GrillStartArgs, risk="T1", handler=_wf_action(grill_wf_action, "start")),
                "next_stage": OpSpec(name="next_stage", args_model=EmptyWorkflowArgs, risk="T1", handler=_wf_action(grill_wf_action, "next_stage")),
                "exit": OpSpec(name="exit", args_model=EmptyWorkflowArgs, risk="T1", handler=_wf_action(grill_wf_action, "exit")),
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
        CURRICULUM_AUTHOR_WORKFLOW_SPEC,
        STUDY_MASTERY_WORKFLOW_SPEC,
        _build_guarded_voice_mock_workflow_spec(),
    ),
    skills_dir=Path(__file__).resolve().parent / "skill_directives",
    visuals=(*_build_visual_specs(), COACH_RETAKE_VISUAL_SPEC, JD_BATTLEGROUND_VISUAL_SPEC),
)

assert len(TOOL_NAME_BY_TYPE) == 11
