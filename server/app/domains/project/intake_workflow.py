"""Project intake reverse-interview workflow (WorkflowSpec) and 15-minute cold-start orchestrator."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import OpSpec, PolicyPrincipal, RuntimeCapabilities, WorkflowSpec
from app.ai.llm.adapter.types import prompt_messages
from app.ai.llm.workspace_resolver import (
    build_generation_provenance,
    extract_usage_total_tokens,
    resolve_workspace_llm_adapter,
)
from app.domains.learning.agent_md_sections import update_agent_md_dual_track
from app.domains.learning.knowledge_links import link_entities
from app.domains.learning.plugin_helpers import get_memory_edit_approval
from app.domains.learning.profile_card import build_profile_card
from app.domains.project.narratives import (
    CORE_DIMENSIONS,
    DimensionLiteral,
    collect_project_evidence_bundle,
    generate_followup_bank_30,
)
from app.models import JdSource, MemoryItem, Project, ProjectCard

_DEGRADED_DIMENSION_PROMPTS: dict[str, str] = {
    "scale_metrics": "请补充核心业务指标口径：上线前后峰值吞吐、P95/P99 延迟或成本变化及测试样本规模是多少？",
    "ownership": "这个项目里哪些关键模块和架构决策由你独立主导拍板并亲自编码落地？协作边界在哪？",
    "tradeoffs": "核心技术选型当初舍弃了哪些备选方案，为此承担了什么显式工程代价？",
    "failures_incident": "线上发生过最典型的一次故障、超时或内存吃紧是什么？如何发现并止血降级的？",
    "limitations": "客观来看，当前这套系统还存在哪些架构短板、性能瓶颈或尚未覆盖的边界条件？",
    "architecture": "请概括该系统的核心调用链路和最复杂的数据状态流转机制。",
}


class _ReverseQuestionDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dimension: DimensionLiteral
    question: str = Field(min_length=10, max_length=320)
    priority: Literal["high", "medium"]
    target_hole: str = Field(min_length=4, max_length=200)


class _ReverseQuestionsEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    questions: list[_ReverseQuestionDraft] = Field(min_length=1, max_length=5)


class _JdQuickMockDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=10, max_length=320)
    evidence_anchors: list[str] = Field(default_factory=list, max_length=4)


class _JdQuickMockEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    questions: list[_JdQuickMockDraft] = Field(min_length=1, max_length=3)


class IntakeAnswerItem(BaseModel):
    dimension: str = Field(default="architecture", max_length=64)
    question: str = Field(default="", max_length=400)
    answer: str = Field(..., min_length=1, max_length=2000)


class IntakeStartArgs(BaseModel):
    project_id: int | None = None


class IntakeAnswerArgs(BaseModel):
    project_id: int | None = None
    answers: list[IntakeAnswerItem] = Field(default_factory=list, max_length=12)
    explain_style_preference: str | None = Field(default=None, max_length=240)


class IntakeColdStartArgs(BaseModel):
    project_id: int | None = None
    answers: list[IntakeAnswerItem] = Field(default_factory=list, max_length=12)
    explain_style_preference: str | None = Field(default=None, max_length=240)


class IntakeStatusArgs(BaseModel):
    project_id: int | None = None


def _ws_id_from_ctx(ctx: Any) -> int:
    return int(ctx["workspace_id"]) if isinstance(ctx, dict) else int(ctx.workspace_id)


def _ctx_llm_overrides(ctx: Any, llm_adapter: Any, llm_config: Mapping[str, Any] | None) -> tuple[Any, Mapping[str, Any] | None]:
    adp = llm_adapter or (ctx.get("llm_adapter") if isinstance(ctx, Mapping) else getattr(ctx, "llm_adapter", None))
    raw_cfg = llm_config or (ctx.get("llm_config") if isinstance(ctx, Mapping) else getattr(ctx, "llm_config", None))
    return adp, (raw_cfg if isinstance(raw_cfg, Mapping) else None)


def _principal_from_ctx(ctx: Any) -> PolicyPrincipal:
    ws_id = _ws_id_from_ctx(ctx)
    raw_ch = str(getattr(ctx, "channel", "web") or "web")
    channel = raw_ch if raw_ch in ("web", "cli", "mcp", "device") else "web"
    return PolicyPrincipal(
        is_owner=bool(getattr(ctx, "is_owner", True)),
        is_demo=bool(getattr(ctx, "is_demo", False)),
        channel=channel,  # type: ignore[arg-type]
        account_id=getattr(ctx, "account_id", None),
        workspace_id=ws_id,
    )


async def _resolve_project(session: AsyncSession, workspace_id: int, project_id: int | None) -> Project:
    stmt = select(Project).where(Project.workspace_id == workspace_id, Project.archived_at.is_(None))
    if project_id is not None:
        stmt = stmt.where(Project.id == project_id)
    proj = await session.scalar(stmt.order_by(Project.id.desc()).limit(1))
    if proj is None:
        raise ValueError("请先在经历与项目库中导入项目，或选择仍可用的项目。")
    return proj


def _extract_jd_requirements(jd: JdSource | None) -> list[str]:
    if jd is None:
        return []
    parsed_jd = jd.parsed if isinstance(jd.parsed, dict) else {}
    reqs: list[str] = []
    for item in (parsed_jd.get("requirements") or parsed_jd.get("must_have") or ())[:6]:
        txt = str(item.get("text") or item.get("title") or "").strip() if isinstance(item, Mapping) else str(item or "").strip()
        if txt:
            reqs.append(txt[:180])
    if not reqs and jd.raw_text:
        reqs = [ln.strip("- *•\t ")[:180] for ln in str(jd.raw_text).splitlines()[:6] if ln.strip("- *•\t ")]
    return reqs


def _build_degraded_reverse_questions(bundle: dict[str, Any], limit: int = 5) -> list[dict[str, str]]:
    by_dim, proj = bundle["by_dim"], bundle["project"]
    ordered_dims = sorted(CORE_DIMENSIONS, key=lambda d: len(by_dim.get(d) or []))
    return [
        {
            "dimension": dim,
            "question": f"[{proj.name}] {_DEGRADED_DIMENSION_PROMPTS.get(dim, f'请补充 {proj.name} 在 {dim} 维度的真实事实。')}",
            "priority": "high" if not by_dim.get(dim) else "medium",
        }
        for dim in ordered_dims[:limit]
    ]


async def _generate_llm_reverse_questions(
    session: AsyncSession, resolved_llm: Any, bundle: dict[str, Any], jd: JdSource | None, *, limit: int = 5,
) -> tuple[list[dict[str, str]] | None, int]:
    proj, by_dim = bundle["project"], bundle["by_dim"]
    gaps = [d for d in CORE_DIMENSIONS if not by_dim.get(d)]
    context_payload = {
        "project_name": proj.name,
        "missing_dimensions": gaps,
        "target_jd": {"title": jd.title if jd else "", "company": (jd.company or "") if jd else "", "requirements": _extract_jd_requirements(jd)},
        "existing_evidence": {dim: [it["text"][:220] for it in (by_dim.get(dim) or [])[:5]] for dim in CORE_DIMENSIONS},
    }
    sys_prompt = (
        "你是技术架构反向访谈教练。你的任务是扫描候选人当前项目证据包（existing_evidence）与在投岗位 JD 要求（target_jd），"
        f"精准定位证据缺口、模糊指标、未交代的取舍或个人边界，向候选人提出不超过 {limit} 个（1~{limit} 个）高杠杆反向访谈问题。\n"
        "铁律：1. 必须紧扣该项目具体模块、协议、存储决策与缺失维度（优先追问 missing_dimensions），严禁提问空泛通用模板句；"
        "2. 若 target_jd 有要求则与项目模块交叉追问真实边界；3. missing_dimensions 对应 priority=high，其余 medium；4. 只输出符合 Schema 的 JSON。"
    )
    res = await resolved_llm.adapter.complete_structured(
        prompt_messages(sys_prompt, json.dumps(context_payload, ensure_ascii=False, indent=2)),
        _ReverseQuestionsEnvelope, repair_shots=1, max_tokens=2560, span_name="project:intake_reverse_questions", session=session,
    )
    if not res.ok or res.parsed is None:
        return None, 0
    tokens = extract_usage_total_tokens(getattr(res, "usage", None))
    out = [{"dimension": q.dimension, "question": q.question.strip(), "priority": q.priority, "target_hole": q.target_hole.strip()} for q in res.parsed.questions[:limit]]
    return out, tokens


async def _intake_start_with_bank(
    session: AsyncSession, ctx: Any, params: IntakeStartArgs, *, llm_adapter: Any = None, llm_config: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    ws_id = _ws_id_from_ctx(ctx)
    adp, cfg = _ctx_llm_overrides(ctx, llm_adapter, llm_config)
    proj = await _resolve_project(session, ws_id, params.project_id if params.project_id is not None else getattr(ctx, "project_id", None))
    bundle = await collect_project_evidence_bundle(session, ws_id, proj.id)
    jd = await session.scalar(select(JdSource).where(JdSource.workspace_id == ws_id, JdSource.status == "active").order_by(JdSource.id.desc()).limit(1))
    bank = await generate_followup_bank_30(session, ws_id, proj.id, llm_adapter=adp, llm_config=cfg)
    by_dim = bundle["by_dim"]
    covered = sum(1 for d in CORE_DIMENSIONS if by_dim.get(d))
    gaps = [d for d in CORE_DIMENSIONS if not by_dim.get(d)]

    resolved_llm = await resolve_workspace_llm_adapter(session, ws_id, llm_adapter=adp, llm_config=cfg)
    questions, rev_tokens, degraded_reason = None, 0, resolved_llm.degraded_reason
    if resolved_llm.active and resolved_llm.adapter is not None:
        questions, rev_tokens = await _generate_llm_reverse_questions(session, resolved_llm, bundle, jd, limit=5)
        if questions is None:
            degraded_reason = "LLM_UPSTREAM_UNAVAILABLE"
        elif not rev_tokens:
            questions, degraded_reason = None, "LLM_USAGE_UNAVAILABLE"

    if questions is not None:
        prov = build_generation_provenance(active=True, tokens_used=rev_tokens + int(bank.get("tokens_used") or 0), model_id=resolved_llm.model_id)
    else:
        questions = _build_degraded_reverse_questions(bundle, limit=5)
        prov = build_generation_provenance(active=False, model_id=resolved_llm.model_id, degraded_reason=degraded_reason)
        prov["tokens_used"] = int(bank.get("tokens_used") or 0)

    payload = {
        "project_id": proj.id, "project_name": proj.name, "covered_dimensions": covered, "total_dimensions": len(CORE_DIMENSIONS),
        "coverage_score": round(covered / len(CORE_DIMENSIONS), 4), "answerability_rate": bank["answerability_rate"],
        "target_rate": 0.90, "questions": questions[:5], "gaps": gaps, **prov,
    }
    return payload, bank


async def intake_start_handler(
    session: AsyncSession, ctx: Any, params: IntakeStartArgs, *, llm_adapter: Any = None, llm_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload, _ = await _intake_start_with_bank(session, ctx, params, llm_adapter=llm_adapter, llm_config=llm_config)
    return payload


async def _intake_answer_with_bank(
    session: AsyncSession, ctx: Any, params: IntakeAnswerArgs, *, llm_adapter: Any = None, llm_config: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    ws_id = _ws_id_from_ctx(ctx)
    adp, cfg = _ctx_llm_overrides(ctx, llm_adapter, llm_config)
    proj = await _resolve_project(session, ws_id, params.project_id if params.project_id is not None else getattr(ctx, "project_id", None))
    approval_mode = await get_memory_edit_approval(session, ctx)
    target_status = MemoryItem.STATUS_ACTIVE if approval_mode == "auto" else MemoryItem.STATUS_CANDIDATE
    now = datetime.now(timezone.utc)
    latest_card = await session.scalar(
        select(ProjectCard).where(ProjectCard.workspace_id == ws_id, ProjectCard.project_id == proj.id).order_by(ProjectCard.updated_at.desc(), ProjectCard.id.desc()).limit(1)
    )

    saved_ids: list[int] = []
    for item in params.answers:
        dim, text = (item.dimension.strip() or "architecture"), item.answer.strip()
        if not text:
            continue
        mtype = "ProjectIssue" if dim in ("limitations", "failures_incident") else "ProjectDecision"
        digest = hashlib.sha256(f"{proj.id}:{dim}:{approval_mode}".encode("utf-8")).hexdigest()[:12]
        slot_key = f"intake:{proj.id}:{dim[:20]}:{digest}"[:64]
        existing = await session.scalar(select(MemoryItem).where(MemoryItem.workspace_id == ws_id, MemoryItem.slot_key == slot_key, MemoryItem.status == target_status))
        meta = {"project_id": proj.id, "dimension": dim, "question": item.question, "provenance": "user_statement", "intake_workflow": True}
        if existing is None:
            row = MemoryItem(
                workspace_id=ws_id, mtype=mtype, content=f"[{proj.name}/{dim}] {text}", tier=MemoryItem.TIER_LONG_TERM,
                slot_key=slot_key, source="user_statement", source_ref=f"project:{proj.id}#intake:{dim}",
                status=target_status, meta=meta, confirmed_at=now if target_status == MemoryItem.STATUS_ACTIVE else None, freshness="CURRENT",
            )
            session.add(row)
        else:
            existing.content = f"[{proj.name}/{dim}] {text}"
            existing.meta = {**(existing.meta or {}), **meta}
            existing.updated_at = now
            existing.revision = int(existing.revision or 1) + 1
            row = existing
        await session.flush()
        saved_ids.append(row.id)
        await link_entities(session, ws_id, "memory", row.id, "project", proj.id, "evidences", provenance="project_intake", confidence=0.95, meta={"dimension": dim})
        if latest_card is not None:
            await link_entities(session, ws_id, "memory", row.id, "project_card", latest_card.id, "evidences", provenance="project_intake", confidence=0.95, meta={"dimension": dim})

    agent_md_out: dict[str, Any] | None = None
    if params.explain_style_preference and params.explain_style_preference.strip():
        agent_md_out = await update_agent_md_dual_track(
            session, ws_id, explain_items=[f"讲解风格：{params.explain_style_preference.strip()}"], mode="merge",
            principal=_principal_from_ctx(ctx), runtime=RuntimeCapabilities(), summary="项目反向访谈记录用户讲解风格偏好",
        )

    bank = await generate_followup_bank_30(session, ws_id, proj.id, llm_adapter=adp, llm_config=cfg)
    if latest_card is not None and approval_mode == "auto" and bank["answerability_rate"] is not None:
        latest_card.answerability_score = bank["answerability_rate"]
        latest_card.updated_at = now
    await session.flush()

    payload = {
        "project_id": proj.id, "approval_mode": approval_mode, "memory_status": target_status, "saved_memory_ids": saved_ids,
        "answerability_rate": bank["answerability_rate"], "passed": bank["passed"], "requires_confirmation": approval_mode != "auto",
        "agent_md_updated": agent_md_out is not None, "generation_mode": bank["generation_mode"], "degraded": bank["degraded"],
        "degraded_reason": bank["degraded_reason"], "tokens_used": bank["tokens_used"], "model_id": bank["model_id"],
    }
    return payload, bank


async def intake_answer_handler(
    session: AsyncSession, ctx: Any, params: IntakeAnswerArgs, *, llm_adapter: Any = None, llm_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload, _ = await _intake_answer_with_bank(session, ctx, params, llm_adapter=llm_adapter, llm_config=llm_config)
    return payload


async def run_cold_start_flow(
    session: AsyncSession,
    workspace_id: int,
    *,
    project_id: int | None = None,
    intake_answers: list[dict[str, Any]] | None = None,
    explain_style_preference: str | None = None,
    llm_adapter: Any = None,
    llm_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run 15-minute cold start: 1 project -> <=5 reverse Qs -> 8-Q quick mock handoff -> ProfileCard."""
    ctx = SimpleNamespace(
        workspace_id=workspace_id, project_id=project_id, is_owner=True, is_demo=False,
        channel="web", account_id=None, llm_adapter=llm_adapter, llm_config=llm_config,
    )
    start_res, bank = await _intake_start_with_bank(
        session, ctx, IntakeStartArgs(project_id=project_id), llm_adapter=llm_adapter, llm_config=llm_config
    )
    resolved_pid = start_res["project_id"]

    answer_res: dict[str, Any] | None = None
    if intake_answers:
        parsed_answers = [IntakeAnswerItem.model_validate(a) for a in intake_answers[:5]]
        answer_res, bank = await _intake_answer_with_bank(
            session, ctx, IntakeAnswerArgs(project_id=resolved_pid, answers=parsed_answers, explain_style_preference=explain_style_preference),
            llm_adapter=llm_adapter, llm_config=llm_config,
        )

    jd = await session.scalar(select(JdSource).where(JdSource.workspace_id == workspace_id, JdSource.status == "active").order_by(JdSource.id.desc()).limit(1))
    quick_mock_questions = list(bank["questions"][:6])
    extra_jd_tokens = 0
    used_offline_jd = False
    resolved_llm = await resolve_workspace_llm_adapter(session, workspace_id, llm_adapter=llm_adapter, llm_config=llm_config)

    if jd is not None:
        jd_reqs = _extract_jd_requirements(jd)
        jd_ref = f"JdSource:{jd.id}"
        bundle = await collect_project_evidence_bundle(session, workspace_id, resolved_pid)
        allowed_refs = set(bundle["evidence_refs"]) | {jd_ref}
        generated_jd_qs: list[dict[str, Any]] = []
        if resolved_llm.active and resolved_llm.adapter is not None and jd_reqs:
            sys_prompt = (
                "你是技术终面官。请将候选人项目真实架构证据与目标 JD 要求交叉比对，生成 2 道针对性的岗位校准实战追问题"
                "（严禁套用“结合你的岗位目标…”固定句式）。evidence_anchors 仅允许引用 allowed_evidence_refs 中的真实字符串。只输出符合 Schema 的 JSON。"
            )
            u_payload = {
                "project_name": bundle["project"].name, "jd_title": jd.title, "jd_requirements": jd_reqs[:4],
                "allowed_evidence_refs": sorted(allowed_refs)[:20],
                "project_facts": [it["text"][:200] for dim in ("architecture", "tradeoffs", "scale_metrics", "limitations") for it in (bundle["by_dim"].get(dim) or [])[:2]],
            }
            jd_res = await resolved_llm.adapter.complete_structured(
                prompt_messages(sys_prompt, json.dumps(u_payload, ensure_ascii=False, indent=2)),
                _JdQuickMockEnvelope, repair_shots=1, max_tokens=2048, span_name="project:cold_start_jd_mock", session=session,
            )
            extra_jd_tokens = extract_usage_total_tokens(getattr(jd_res, "usage", None))
            if jd_res.ok and jd_res.parsed is not None and extra_jd_tokens:
                for idx, item in enumerate(jd_res.parsed.questions[:2], start=len(quick_mock_questions) + 1):
                    anchors = [r for r in dict.fromkeys(item.evidence_anchors) if r in allowed_refs] or [jd_ref]
                    generated_jd_qs.append({"index": idx, "dimension": "jd_calibration", "question": item.question.strip(), "answerable": True, "evidence_anchors": anchors})
        if not generated_jd_qs:
            used_offline_jd = bool(jd_reqs)
            for idx, req_txt in enumerate(jd_reqs[:2], start=len(quick_mock_questions) + 1):
                generated_jd_qs.append({
                    "index": idx, "dimension": "jd_calibration",
                    "question": f"[离线降级] 针对岗位要求「{req_txt[:80]}」，你的项目现有实现覆盖到了哪一层边界？",
                    "answerable": True, "evidence_anchors": [jd_ref],
                })
        quick_mock_questions.extend(generated_jd_qs[:2])

    while len(quick_mock_questions) < 8 and len(bank["questions"]) > len(quick_mock_questions):
        quick_mock_questions.append(bank["questions"][len(quick_mock_questions)])

    card = await build_profile_card(session, workspace_id)
    total_tokens = int(start_res.get("tokens_used") or 0) + int((answer_res or {}).get("tokens_used") or 0) + extra_jd_tokens
    fully_generated = (
        not used_offline_jd and start_res.get("generation_mode") == "llm" and bank.get("generation_mode") == "llm"
    )
    prov = build_generation_provenance(
        active=fully_generated, tokens_used=total_tokens, model_id=resolved_llm.model_id,
        degraded_reason=start_res.get("degraded_reason") or bank.get("degraded_reason") or "LLM_INCOMPLETE",
    )
    if not fully_generated and total_tokens:
        prov["tokens_used"] = total_tokens
    return {
        "project_id": resolved_pid, "reverse_questions": start_res["questions"][:5], "intake_result": answer_res,
        "answerability_rate": bank["answerability_rate"], "quick_mock_questions": quick_mock_questions[:8],
        "profile_card": card.to_dict(), **prov,
    }


async def intake_cold_start_handler(session: AsyncSession, ctx: Any, params: IntakeColdStartArgs) -> dict[str, Any]:
    ws_id = _ws_id_from_ctx(ctx)
    adp, cfg = _ctx_llm_overrides(ctx, None, None)
    return await run_cold_start_flow(
        session, ws_id, project_id=params.project_id if params.project_id is not None else getattr(ctx, "project_id", None),
        intake_answers=[a.model_dump() for a in params.answers], explain_style_preference=params.explain_style_preference,
        llm_adapter=adp, llm_config=cfg,
    )


async def intake_status_handler(session: AsyncSession, ctx: Any, params: IntakeStatusArgs) -> dict[str, Any]:
    return await intake_start_handler(session, ctx, IntakeStartArgs(project_id=params.project_id))


PROJECT_INTAKE_WORKFLOW_SPEC = WorkflowSpec(
    name="project_intake",
    description="项目反向访谈与 15 分钟冷启动建档工作流：补齐项目六维证据、构建 30 问可答率并生成初版数字分身档案。",
    actions={
        "start": OpSpec(name="start", args_model=IntakeStartArgs, risk="T0", handler=intake_start_handler, readonly=True, description="评估项目六维覆盖度并生成最多 5 个高价值反向访谈问题。"),
        "answer": OpSpec(name="answer", args_model=IntakeAnswerArgs, risk="T2", handler=intake_answer_handler, description="记录用户补充的项目事实（遵循 memory.edit_approval 门禁）并建立 KnowledgeLink 证据边。"),
        "cold_start": OpSpec(name="cold_start", args_model=IntakeColdStartArgs, risk="T1", handler=intake_cold_start_handler, description="执行 15 分钟冷启动建档流程并返回 8 题快测与初版 ProfileCard。"),
        "status": OpSpec(name="status", args_model=IntakeStatusArgs, risk="T0", handler=intake_status_handler, readonly=True, description="查看当前项目维度覆盖度与 30 问可答率状态。"),
    },
)

__all__ = [
    "IntakeAnswerArgs", "IntakeAnswerItem", "IntakeColdStartArgs", "IntakeStartArgs", "IntakeStatusArgs",
    "PROJECT_INTAKE_WORKFLOW_SPEC", "intake_answer_handler", "intake_cold_start_handler",
    "intake_start_handler", "intake_status_handler", "run_cold_start_flow",
]
