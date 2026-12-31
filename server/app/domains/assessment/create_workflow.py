"""Domain-layer `exam.create` workflow action with slice scoping and honest `selection_scope` metadata."""
from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import (
    pack_allows_capability,
    resolve_pack_default_practical_format,
    resolve_pack_id_for_workspace,
)
from app.ai.telemetry.tracing import add_span, emit_event, finish_trace, start_trace
from app.domains.assessment.exams.note_mastery import _clean_lesson_title
from app.domains.assessment.exams.schemas import CODE_IDE_ONLY_FORMATS, CODE_TAGS, answer_format
from app.domains.assessment.exams.validator import resolve_pack_skill_aliases
from app.domains.assessment.versions import question_snapshot
from app.domains.bank.practice import visible_question_workspace_clause
from app.domains.bank.selection import select_questions_for_exam
from app.domains.project.assessment_freeze import freeze_assessment
from app.models import Exam, ExamQuestion, JobStandard, JobStandardTarget, Question, StudyNote, Workspace

_EXAM_TITLES: dict[str, str] = {
    Exam.KIND_DIAGNOSIS: "独立诊断",
    Exam.KIND_FOCUSED: "专项考试",
    Exam.KIND_BANK: "面经考试",
    Exam.KIND_PROJECT: "项目面试",
}


class ExamCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["diagnosis", "focused", "bank", "project"] = Exam.KIND_DIAGNOSIS
    question_count: int = Field(default=3, ge=1, le=20)
    duration_minutes: int = Field(default=30, ge=1, le=240)
    skill_key: str | None = Field(default=None, max_length=64)
    topic: str | None = Field(
        default=None,
        max_length=120,
        description="可选：按学习主题/关键词（如 TurnFuse、KV Cache）严格筛选题目；未命中时不静默改用通用题。",
    )
    tags: list[str] | None = Field(
        default=None,
        max_length=12,
        description="可选：按题库标签筛选（需同时命中全部标签）。",
    )
    note_id: int | None = Field(
        default=None,
        gt=0,
        description="可选：绑定当前工作区 StudyNote ID，按讲义课节/主题词严格选题并写入 source_note_id。",
    )
    question_ids: list[int] | None = Field(
        default=None,
        max_length=20,
        description="可选：指定当前工作区可见且可用于正式考核的题目 ID 列表（严禁跨工作区）。",
    )

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned: list[str] = []
        for item in value:
            text = str(item or "").strip()
            if not text:
                continue
            if len(text) > 64:
                raise ValueError("单个标签长度不能超过 64 个字符。")
            if text not in cleaned:
                cleaned.append(text)
        return cleaned or None

    @field_validator("question_ids")
    @classmethod
    def _validate_question_ids(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        deduped: list[int] = []
        for qid in value:
            if qid <= 0:
                raise ValueError("question_ids 仅允许正整数题目 ID。")
            if qid not in deduped:
                deduped.append(qid)
        return deduped or None


def _build_selection_scope(
    *,
    scoped: bool,
    matched_scope: bool,
    applied_filters: dict[str, Any],
    requested_count: int,
    matched_count: int,
    selected_count: int,
    scope_summary: str,
) -> dict[str, Any]:
    return {
        "scoped": scoped,
        "matched_scope": matched_scope,
        "generic_fallback_used": False,
        "applied_filters": applied_filters,
        "requested_count": requested_count,
        "matched_count": matched_count,
        "selected_count": selected_count,
        "shortfall": max(0, requested_count - selected_count),
        "scope_summary": scope_summary,
    }


def _scope_err(
    code: str,
    message: str,
    *,
    selection_scope: dict[str, Any],
    suggestions: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "error",
        "error_code": code,
        "message": message,
        "selection_scope": selection_scope,
        "suggestions": list(suggestions),
    }


def _format_filter_desc(applied_filters: dict[str, Any]) -> str:
    return " / ".join(f"{k}={v}" for k, v in applied_filters.items())


async def _select_explicit_questions(
    session: AsyncSession,
    ws: Workspace,
    args: ExamCreateArgs,
    *,
    requested_qids: list[int],
    explicit_skill_key: str | None,
    applied_filters: dict[str, Any],
) -> tuple[list[Question], str, dict[str, Any] | None]:
    allow_code_ide = pack_allows_capability(ws, "code_ide")
    allowed_qtypes = (
        ("mcq", "open", "case_proposal")
        if resolve_pack_default_practical_format(ws) == "case_proposal"
        else ("mcq", "open")
    )
    rows = (
        await session.scalars(
            select(Question).where(
                Question.id.in_(requested_qids),
                visible_question_workspace_clause(ws.id),
            )
        )
    ).all()
    by_id = {q.id: q for q in rows}
    if set(by_id) != set(requested_qids):
        err = _scope_err(
            "QUESTION_NOT_FOUND",
            "所选题目不存在或不属于当前工作区，未创建考试。",
            selection_scope=_build_selection_scope(
                scoped=True,
                matched_scope=False,
                applied_filters=applied_filters,
                requested_count=args.question_count,
                matched_count=len(by_id),
                selected_count=0,
                scope_summary="存在无权访问或不存在的 question_id，已拒绝建卷。",
            ),
            suggestions=("先调用 query_resources(kind='question', filters=...) 获取当前工作区可见题目 ID",),
        )
        return [], "", err

    alias_keys: set[str] = set()
    alias_names: set[str] = set()
    if explicit_skill_key:
        from app.domains.authoring.plugin import _hydrate_workspace_overlays

        await _hydrate_workspace_overlays(session, ws.id)
        alias_keys.add(explicit_skill_key.casefold())
        k_list, n_list = resolve_pack_skill_aliases(resolve_pack_id_for_workspace(ws), explicit_skill_key, workspace_id=ws.id)
        alias_keys.update(k.casefold() for k in k_list)
        alias_names.update(n.casefold() for n in n_list)

    selected: list[Question] = []
    seen_canonical: set[int] = set()
    for qid in requested_qids:
        q = by_id[qid]
        norm_tags = {tag.strip().casefold() for tag in (q.tags or []) if isinstance(tag, str)}
        bad_code = not allow_code_ide and (
            q.qtype in CODE_IDE_ONLY_FORMATS or answer_format(q) in CODE_IDE_ONLY_FORMATS or bool(norm_tags & CODE_TAGS)
        )
        bad_skill = bool(
            explicit_skill_key
            and (
                not q.skill
                or (q.skill.key.casefold() not in alias_keys and q.skill.name.casefold() not in alias_names)
            )
        )
        if (
            q.qtype not in allowed_qtypes
            or (q.generation_meta or {}).get("assessment_use") == "PRACTICE_ONLY"
            or (q.rubric or {}).get("review_required")
            or bad_code
            or bad_skill
        ):
            err = _scope_err(
                "QUESTION_NOT_ELIGIBLE",
                "所选题目不符合当前正式考核条件（如仅限练习、待审核、题型不匹配或能力域不一致），未创建考试。",
                selection_scope=_build_selection_scope(
                    scoped=True,
                    matched_scope=False,
                    applied_filters=applied_filters,
                    requested_count=args.question_count,
                    matched_count=0,
                    selected_count=0,
                    scope_summary="指定 question_ids 含不可用于正式考核的题目，已拒绝建卷。",
                ),
                suggestions=("改选非 PRACTICE_ONLY 且已完成审核的正式题目",),
            )
            return [], "", err
        canon = q.canonical_question_id or q.id
        if canon not in seen_canonical:
            seen_canonical.add(canon)
            selected.append(q)

    selected = selected[: args.question_count]
    return selected, f"按指定题目 ID 组卷，共选 {len(selected)} 题（未混入无关题目）。", None


async def create_exam_wf(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, ExamCreateArgs) else ExamCreateArgs.model_validate(params or {})
    ws = await session.get(Workspace, int(ctx.workspace_id))
    if ws is None:
        raise ValueError("工作区不存在。")

    explicit_skill_key = (args.skill_key or "").strip() or None
    clean_topic = " ".join((args.topic or "").split())[:120] or None
    clean_tags = args.tags
    requested_qids = args.question_ids
    has_slice_filter = bool(clean_topic or clean_tags or args.note_id or requested_qids)
    scoped = bool(explicit_skill_key or has_slice_filter)

    applied_filters: dict[str, Any] = {}
    if explicit_skill_key:
        applied_filters["skill_key"] = explicit_skill_key
    if clean_topic:
        applied_filters["topic"] = clean_topic
    if clean_tags:
        applied_filters["tags"] = list(clean_tags)
    if args.note_id is not None:
        applied_filters["note_id"] = args.note_id
    if requested_qids:
        applied_filters["question_ids"] = list(requested_qids)

    note: StudyNote | None = None
    lesson_code: str | None = None
    effective_topic = clean_topic
    derived_skill_key = explicit_skill_key
    if args.note_id is not None:
        note = await session.scalar(
            select(StudyNote).where(StudyNote.id == args.note_id, StudyNote.workspace_id == ws.id)
        )
        if note is None:
            return _scope_err(
                "NOTE_NOT_FOUND",
                "未找到关联的学习讲义或不属于当前工作区，未创建考试。",
                selection_scope=_build_selection_scope(
                    scoped=True,
                    matched_scope=False,
                    applied_filters=applied_filters,
                    requested_count=args.question_count,
                    matched_count=0,
                    selected_count=0,
                    scope_summary="指定 note_id 不存在或无权访问，已拒绝建卷。",
                ),
                suggestions=("先调用 query_resources(kind='study_note') 获取当前工作区有效讲义 ID",),
            )
        ext_key = (note.external_key or "").strip()
        if ext_key.startswith("bank-tutor-"):
            lesson_code = ext_key.removeprefix("bank-tutor-").strip() or None
            if lesson_code:
                applied_filters["lesson_code"] = lesson_code
        if not effective_topic:
            effective_topic = _clean_lesson_title(note.title) or None
            if effective_topic:
                applied_filters["topic"] = effective_topic
        if not derived_skill_key and (note.domain_id or "").strip():
            derived_skill_key = str(note.domain_id).strip()[:64]

    base_title = _EXAM_TITLES.get(args.kind, "独立诊断")
    title_suffix = _clean_lesson_title(note.title) if note is not None else clean_topic
    title = f"{base_title} · {title_suffix}"[:200] if title_suffix else base_title

    t0 = time.perf_counter()
    if requested_qids:
        questions, reason, err = await _select_explicit_questions(
            session,
            ws,
            args,
            requested_qids=requested_qids,
            explicit_skill_key=explicit_skill_key,
            applied_filters=applied_filters,
        )
        if err is not None:
            return err
    else:
        probe_exam = Exam(
            workspace_id=ws.id,
            title=title,
            kind=args.kind,
            status=Exam.STATUS_CREATED,
            duration_minutes=args.duration_minutes,
        )
        skill_filter_applied = bool(derived_skill_key)
        questions, reason = await select_questions_for_exam(
            session,
            ws.id,
            probe_exam,
            args.question_count,
            skill_key=derived_skill_key,
            topic=effective_topic,
            tags=clean_tags,
            lesson_code=lesson_code,
        )
        if not questions and args.note_id is not None and not explicit_skill_key and derived_skill_key:
            # Retry once without inferred note.domain_id while keeping strict topic/tags/lesson_code scoping.
            questions, reason = await select_questions_for_exam(
                session,
                ws.id,
                probe_exam,
                args.question_count,
                skill_key=None,
                topic=effective_topic,
                tags=clean_tags,
                lesson_code=lesson_code,
            )
            skill_filter_applied = False
        if skill_filter_applied and derived_skill_key and "skill_key" not in applied_filters:
            applied_filters["skill_key"] = derived_skill_key

    if not questions:
        if has_slice_filter:
            scope_desc = _format_filter_desc(applied_filters)
            return _scope_err(
                "NO_SCOPED_QUESTIONS",
                f"当前题库中未找到匹配 {scope_desc} 的可用正式题目，未静默改用通用题组卷。",
                selection_scope=_build_selection_scope(
                    scoped=True,
                    matched_scope=False,
                    applied_filters=applied_filters,
                    requested_count=args.question_count,
                    matched_count=0,
                    selected_count=0,
                    scope_summary=f"未匹配到符合 {scope_desc} 的正式题库题目；未创建通用考试。",
                ),
                suggestions=(
                    "前往 /exam 选择「AI 实时出卷」并绑定当前主题/讲义生成专属试卷",
                    "若针对已完成学习任务或到期复测，请改用 exam.start_retest",
                    "也可先调 query_resources(kind='question', filters=...) 核实可用题目后再传 question_ids",
                ),
            )
        raise ValueError("当前能力域暂无可用于正式出卷的题目，请先补充题库或更换能力域。")

    shortfall = max(0, args.question_count - len(questions))
    if not scoped:
        scope_summary = f"未指定主题/标签/讲义/题目/能力域筛选条件，已按工作区自适应策略抽取 {len(questions)} 题（非特定课程切片后测）。"
    else:
        scope_desc = _format_filter_desc(applied_filters)
        if shortfall > 0:
            scope_summary = f"已按 {scope_desc} 严格筛选到 {len(questions)} 题（请求 {args.question_count} 题，不足部分未用无关通用题填充）。"
        else:
            scope_summary = f"已按 {scope_desc} 严格筛选到 {len(questions)} 题。"

    selection_scope = _build_selection_scope(
        scoped=scoped,
        matched_scope=scoped,
        applied_filters=applied_filters,
        requested_count=args.question_count,
        matched_count=len(questions),
        selected_count=len(questions),
        scope_summary=scope_summary,
    )

    exam = Exam(
        workspace_id=ws.id,
        title=title,
        kind=args.kind,
        status=Exam.STATUS_CREATED,
        duration_minutes=args.duration_minutes,
        started_at=None,
        source_note_id=note.id if note is not None else None,
    )
    session.add(exam)
    await session.flush()

    trace = await start_trace(session, ws.id, "exam_creation", f"创建考试: {title}", short_code=f"TR-E{exam.id}")
    exam.project_assessment = await freeze_assessment(session, ws.id, questions, None)
    standard = await session.scalar(
        select(JobStandard)
        .where(JobStandard.role == (ws.target_role or "AI Agent 应用开发工程师"), JobStandard.is_seed.is_(True))
        .order_by(JobStandard.id.desc())
        .limit(1)
    )
    if standard:
        targets = (
            await session.scalars(
                select(JobStandardTarget)
                .where(JobStandardTarget.standard_id == standard.id)
                .order_by(JobStandardTarget.skill_id, JobStandardTarget.id)
            )
        ).all()
        standard_snapshot: dict[str, Any] = {
            "id": standard.id,
            "role": standard.role,
            "level": standard.level,
            "version": str(standard.version),
            "status": "CONFIGURED" if targets else "INCOMPLETE",
            "is_seed": standard.is_seed,
            "calibration_status": "SEED_ASSUMPTION",
            "scope_note": "冻结的岗位目标是种子假设，尚未人工校准。",
            "targets": [
                {"skill_id": t.skill_id, "skill_key": t.skill.key, "skill_name": t.skill.name, "target_level": t.target_level, "weight_pct": t.weight_pct}
                for t in targets
            ],
        }
    else:
        standard_snapshot = {
            "id": None,
            "role": ws.target_role or "AI Agent 应用开发工程师",
            "level": None,
            "version": None,
            "status": "NOT_CONFIGURED",
            "calibration_status": "UNCALIBRATED",
            "targets": [],
            "scope_note": "未配置岗位目标标准；仅记录独立作答表现。",
        }
    snapshots = [question_snapshot(q, standard_snapshot) for q in questions]
    add_span(
        session,
        trace,
        "select_questions",
        int((time.perf_counter() - t0) * 1000),
        detail={"count": len(questions), "reason": reason, "selection_scope": selection_scope},
    )
    await finish_trace(session, trace, "SUCCESS", int((time.perf_counter() - t0) * 1000))
    exam.selection_reason = f"{scope_summary} {reason}".strip()
    for idx, (q, snap) in enumerate(zip(questions, snapshots, strict=True), start=1):
        session.add(ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=idx, creation_snapshot=snap))
    await emit_event(session, ws.id, "exam.created", {"exam_id": exam.id, "kind": exam.kind}, "exam", exam.id)
    await session.flush()
    return {
        "ok": True,
        "exam_id": exam.id,
        "title": exam.title,
        "kind": exam.kind,
        "status": exam.status,
        "duration_minutes": exam.duration_minutes,
        "question_count": len(questions),
        "navigate_url": f"/exam/{exam.id}",
        "selection_scope": selection_scope,
        "client_effects": [{"type": "refresh_context"}],
    }


__all__ = ["ExamCreateArgs", "create_exam_wf"]
