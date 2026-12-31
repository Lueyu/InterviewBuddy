"""3 层审计题库兜底补齐、同步 AI 出卷入口与混合题型抽卷器。"""
from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import Text, cast, func, or_, select

from app.ai.llm.adapter import prompt_messages
from app.ai.llm.billing import BillingScope
from app.ai.packs import industry_key_for_pack, pack_allows_capability, resolve_pack_id_for_workspace
from app.domains.assessment.exams.note_mastery import (
    build_note_phase_prompt_directive,
    load_note_exam_generation_context,
)
from app.domains.assessment.exams.schemas import (
    CODE_IDE_ONLY_FORMATS,
    InterviewExamConfig,
    LiveExamPaperSchema,
    QuestionFormat,
    answer_format,
    build_live_exam_system_prompt,
    canonical_format,
    localized,
)
from app.domains.assessment.exams.validator import (
    _build_question_from_live_item,
    resolve_live_skill_for_pack,
    resolve_pack_skill_aliases,
)
from app.domains.assessment.versions import question_snapshot
from app.domains.bank.experienced_pack import owned_question_clause
from app.domains.bank.practice import bank_list_question_clause, is_private_library_question
from app.domains.learning.exposure import exposed_families
from app.models import Exam, ExamQuestion, ImportSession, Question, Skill, Workspace
from app.platform.i18n.generation import with_output_language


def _pkg():
    return sys.modules[__package__]


def _skill_match_clause(pack_id: str | None, skill_key: str, *, workspace_id: int | None = None):
    """Build SQL filter matching a pack domain key, its legacy AI seed aliases, or canonical pack domain names."""
    candidate_keys, candidate_names = resolve_pack_skill_aliases(pack_id, skill_key, workspace_id=workspace_id)
    preds = [func.lower(Skill.key).in_(candidate_keys)]
    if candidate_names:
        preds.append(func.lower(Skill.name).in_(candidate_names))
    return Question.skill.has(or_(*preds))

async def fill_missing_live_questions_from_bank(
    session,
    workspace_id: int,
    config: InterviewExamConfig,
    remaining_mix: Mapping[QuestionFormat, int],
    *,
    exclude_titles_norm: set[str] | None = None,
) -> tuple[list[Question], dict[str, int]]:
    """Seamless 3-tier audited-bank backfill for remaining live exam slots.

    Tier L1: same topic/skill + exact missing format
    Tier L2: any topic/skill + exact missing format
    Tier L3: any topic/skill + any scorable audited format (closest difficulty first)
    Respects exposed_families & prior exam deduplication in formal `test` mode.
    """
    needed: dict[QuestionFormat, int] = {k: int(v) for k, v in remaining_mix.items() if int(v) > 0}
    total_needed = sum(needed.values())
    levels = {"L1": 0, "L2": 0, "L3": 0}
    if total_needed <= 0:
        return [], levels

    base_source = (
        bank_list_question_clause(workspace_id)
        & Question.skill_id.is_not(None)
    )
    if config.mode == "test":
        base_source = base_source & (
            Question.generation_meta["assessment_use"].as_string().is_distinct_from("PRACTICE_ONLY")
        )

    excluded_ids: set[int] = set()
    if config.mode == "test":
        excluded_ids = set(await exposed_families(session, workspace_id))
        prior = await session.scalars(
            select(
                func.coalesce(
                    ExamQuestion.creation_snapshot["canonical_question_id"].as_integer(),
                    Question.canonical_question_id,
                    Question.id,
                )
            )
            .select_from(ExamQuestion)
            .join(Question, ExamQuestion.question_id == Question.id)
            .join(Exam, Exam.id == ExamQuestion.exam_id)
            .where(Exam.workspace_id == workspace_id)
        )
        excluded_ids.update(prior)

    ws_row = await session.get(Workspace, workspace_id)
    if ws_row is not None:
        from app.domains.authoring.plugin import _hydrate_workspace_overlays

        await _hydrate_workspace_overlays(session, ws_row.id)
    active_pack_id = resolve_pack_id_for_workspace(ws_row) if ws_row is not None else None
    allow_code_ide = True if ws_row is None else pack_allows_capability(ws_row, "code_ide")

    used_titles = set(exclude_titles_norm or set())
    used_families: set[int] = set()
    chosen: list[Question] = []
    target_diff = config.difficulty or 3
    topic = " ".join((config.topic or "").split())[:120]
    skill_key = " ".join((config.skill_key or "").split())[:64].lower()

    async def _scan_tier(query, *, match_exact_format: bool, tier_key: str) -> None:
        nonlocal total_needed
        if total_needed <= 0:
            return
        rows = list((await session.scalars(query.order_by(Question.id))).all())
        rows.sort(key=lambda r: (abs((r.difficulty or 3) - target_diff), r.id))
        for q in rows:
            if total_needed <= 0:
                break
            fmt = canonical_format(answer_format(q))
            if not allow_code_ide and fmt in CODE_IDE_ONLY_FORMATS:
                continue
            if fmt in ("code", "case_proposal") and not q.rubric:
                continue
            if match_exact_format and needed.get(fmt, 0) <= 0:
                continue
            family = q.canonical_question_id or q.id
            norm_t = (q.title or "").strip().casefold()
            if (
                family in used_families
                or family in excluded_ids
                or q.id in excluded_ids
                or q.is_study_chat_review
                or (norm_t and norm_t in used_titles)
            ):
                continue
            try:
                question_snapshot(q, private_library_practice=is_private_library_question(q, workspace_id))
            except HTTPException as exc:
                if exc.status_code != 409:
                    raise
                continue
            chosen.append(q)
            used_families.add(family)
            if norm_t:
                used_titles.add(norm_t)
            if match_exact_format:
                needed[fmt] = needed[fmt] - 1
            else:
                # Decrement any remaining format slot
                for slot_fmt, rem_qty in list(needed.items()):
                    if rem_qty > 0:
                        needed[slot_fmt] = rem_qty - 1
                        break
            total_needed -= 1
            levels[tier_key] += 1

    # L1: same topic/skill + exact missing format
    if (skill_key or topic) and total_needed > 0:
        missing_fmts = [f for f, qty in needed.items() if qty > 0]
        l1_filter = (
            _skill_match_clause(active_pack_id, skill_key, workspace_id=workspace_id)
            if skill_key
            else or_(
                Question.title.icontains(topic, autoescape=True),
                Question.topic.icontains(topic, autoescape=True),
                cast(Question.keywords, Text).icontains(topic, autoescape=True),
                cast(Question.tags, Text).icontains(topic, autoescape=True),
                Question.skill.has(Skill.key == topic.lower()),
                Question.skill.has(Skill.name.icontains(topic, autoescape=True)),
            )
        )
        l1_query = select(Question).where(
            base_source,
            Question.qtype.in_(_stored_qtypes_for_formats(missing_fmts)),
            l1_filter,
        )
        await _scan_tier(l1_query, match_exact_format=True, tier_key="L1")

    # L2: any topic + exact missing format
    if total_needed > 0:
        missing_fmts = [f for f, qty in needed.items() if qty > 0]
        if missing_fmts:
            l2_query = select(Question).where(
                base_source,
                Question.qtype.in_(_stored_qtypes_for_formats(missing_fmts)),
            )
            await _scan_tier(l2_query, match_exact_format=True, tier_key="L2")

    # L3: any topic + any scorable audited format
    if total_needed > 0:
        l3_query = select(Question).where(base_source)
        await _scan_tier(l3_query, match_exact_format=False, tier_key="L3")

    return chosen, levels


async def resolve_live_exam_llm_config(workspace_id: int) -> dict[str, Any]:
    """Use workspace-aware BYOK/shared LLM config unless tests monkeypatched _pkg().llm_adapter._effective."""
    from app.ai.llm.adapter import _DEFAULT_ADAPTER_EFFECTIVE

    effective_fn = getattr(_pkg().llm_adapter._effective, "__func__", _pkg().llm_adapter._effective)
    if effective_fn is _DEFAULT_ADAPTER_EFFECTIVE:
        return await _pkg().llm_adapter._effective_for_workspace(workspace_id)
    return await _pkg().llm_adapter._effective()


async def generate_ai_live_paper(
    session,
    workspace_id: int,
    config: InterviewExamConfig,
    count: int,
    *,
    persist: bool = True,
) -> tuple[list[Question], None]:
    """Generate a live multi-format exam via B8 structured decoding and fail closed on any schema/rubric flaw."""
    cfg = await resolve_live_exam_llm_config(workspace_id)
    if cfg.get("source") == "none" or not all(cfg.get(k) for k in ("provider", "base_url", "model", "api_key")):
        raise HTTPException(
            503,
            {
                "code": "AI_LIVE_LLM_UNCONFIGURED",
                "message": localized(
                    "AI 实时出卷需要先配置可用大模型连接；你可以前往设置配置 LLM，或一键切换为「已审核题库」组卷。",
                    "AI Live Exam requires a configured LLM. Configure your model in Settings or switch to the audited question bank.",
                ),
            },
        )

    from app.domains.bank.taxonomy import ensure_workspace_skills, get_industry_meta, seniority_label

    mix = config.target_mix(count)
    total = sum(mix.values())
    ws = await session.get(Workspace, workspace_id)
    if ws is not None:
        from app.domains.authoring.plugin import _hydrate_workspace_overlays

        await _hydrate_workspace_overlays(session, ws.id)
    ws_skills = await ensure_workspace_skills(session, ws) if ws is not None else []
    active_pack_id = resolve_pack_id_for_workspace(ws) if ws is not None else None
    clean_skill_key = " ".join((config.skill_key or "").split())[:64]
    clean_topic = " ".join((config.topic or "").split())[:120]
    skill = resolve_live_skill_for_pack(
        ws_skills,
        pack_id=active_pack_id,
        skill_key=clean_skill_key,
        topic=clean_topic,
        workspace_id=workspace_id,
    )

    ind_meta = get_industry_meta(industry_key_for_pack(active_pack_id) if active_pack_id else None)
    role_name = ((ws.target_role or "").strip() if ws else "") or ind_meta["role_suggestions"][0]["zh"]
    lvl_name = seniority_label(ws.target_level if ws else None)
    requested_focus = (
        " ".join(skill.name.split())[:120] if (skill and (clean_skill_key or clean_topic))
        else (clean_topic or clean_skill_key or None)
    )
    focus_list = [requested_focus] if requested_focus else ([r.name for r in ws_skills] if ws_skills else None)
    user_payload = {
        "industry": ind_meta["zh_name"],
        "target_role": role_name,
        "seniority": lvl_name,
        "topic": clean_topic or requested_focus or (skill.name if skill else role_name),
        **({"focus_domain": requested_focus} if requested_focus else {}),
        **({"skill_key": clean_skill_key} if clean_skill_key else {}),
        "mode": config.mode,
        "difficulty": config.difficulty or 3,
        "total_questions": total,
        "question_mix": mix,
    }
    note_ctx = await load_note_exam_generation_context(
        session, workspace_id, config.source_note_id, exam_phase=config.exam_phase,
    )
    sys_prompt = build_live_exam_system_prompt(
        mix,
        industry_label=ind_meta["zh_name"],
        target_role=role_name,
        target_level=lvl_name,
        focus_domains=focus_list,
        focus_topic=requested_focus,
    )
    if note_ctx:
        if note_ctx.get("lesson_excerpt"):
            user_payload["lesson_anchor"] = {"note_id": note_ctx["note_id"], "title": note_ctx["note_title"], "excerpt": note_ctx["lesson_excerpt"]}
        if note_ctx.get("exam_phase"):
            user_payload["exam_phase"] = note_ctx["exam_phase"]
        if note_ctx.get("avoid_titles"):
            user_payload["avoid_duplicate_titles"] = note_ctx["avoid_titles"]
        sys_prompt = f"{sys_prompt}\n\n{build_note_phase_prompt_directive(note_ctx)}"
    messages = prompt_messages(
        with_output_language(sys_prompt),
        json.dumps(user_payload, ensure_ascii=False),
    )
    result = await _pkg().llm_adapter.complete_structured(
        messages,
        LiveExamPaperSchema,
        cfg=cfg,
        repair_shots=1,
        timeout=180.0,
        billing_scope=BillingScope(workspace_id, f"ai_live_exam:{uuid4().hex[:10]}"),
    )
    if not result.ok or result.parsed is None:
        raise HTTPException(
            502,
            {
                "code": "AI_LIVE_GENERATION_INVALID",
                "message": localized(
                    "AI 实时出卷未通过严格 Schema 校验，未放行开考。请重试或改用已审核题库。",
                    "AI Live Exam generation failed strict schema validation and was blocked. Retry or switch to the audited bank.",
                ),
            },
        )

    items = result.parsed.questions
    actual_counts: dict[str, int] = {}
    for item in items:
        actual_counts[item.format] = actual_counts.get(item.format, 0) + 1
    if len(items) != total or actual_counts != mix:
        raise HTTPException(
            502,
            {
                "code": "AI_LIVE_GENERATION_INVALID",
                "message": localized(
                    f"AI 生成的题型配比与要求不符（期望 {mix}，实际 {actual_counts}），已拦截。请重试。",
                    f"AI generated mix {actual_counts} does not match requested {mix}. Retry or switch to the bank.",
                ),
            },
        )

    # Validate & compile every single question snapshot BEFORE persisting.
    built: list[Question] = []
    try:
        for item in items:
            q = _build_question_from_live_item(
                item,
                workspace_id=workspace_id,
                skill=skill,
                config=config,
                model_name=cfg.get("model"),
            )
            # Dry-run rubric & snapshot verification (id placeholder 0 until flush).
            q.id = 0
            question_snapshot(q)
            q.id = None  # type: ignore[assignment]
            built.append(q)
    except (ValueError, HTTPException) as exc:
        detail_msg = exc.detail if isinstance(exc, HTTPException) else str(exc)
        raise HTTPException(
            502,
            {
                "code": "AI_LIVE_GENERATION_INVALID",
                "message": localized(
                    f"AI 实时出卷题目未通过 Rubric 与答案合法性校验：{detail_msg}",
                    f"AI Live Exam failed rubric/answer validation: {detail_msg}",
                ),
            },
        ) from None

    if persist:
        for q in built:
            session.add(q)
        await session.flush()
    return built, None


def _stored_qtypes_for_formats(formats: list[QuestionFormat]) -> set[str]:
    stored: set[str] = set()
    for fmt in formats:
        if fmt == "single_choice":
            stored.update({"mcq", "single_choice"})
        elif fmt == "code":
            stored.update({"open", "code"})
        elif fmt == "case_proposal":
            stored.update({"open", "case_proposal"})
        else:
            stored.add(fmt)
    return stored


async def select_interview_paper(
    session,
    workspace_id,
    config: InterviewExamConfig,
    count: int,
    *,
    persist: bool = True,
    focus_skill_key: str | None = None,
):
    if focus_skill_key and (config.source != "bank" or config.mode != "test"):
        raise ValueError("Focused retests require an assessment-ready bank source")
    if config.source == "ai_live":
        return await generate_ai_live_paper(session, workspace_id, config, count, persist=persist)

    project_name = None
    if config.source == "interview_set":
        imports = await session.scalars(
            select(ImportSession).where(
                ImportSession.workspace_id == workspace_id,
                ImportSession.meta["interview_sets"].contains([{"id": config.interview_set_id}]),
            )
        )
        entry = next(
            (
                row
                for imported in imports
                for row in imported.meta.get("interview_sets", [])
                if row["id"] == config.interview_set_id
            ),
            None,
        )
        if entry is None:
            raise HTTPException(404, localized("找不到所选面经套题。", "The selected interview set is unavailable."))
        project_name = entry.get("project_name")
        source = (
            (Question.workspace_id == workspace_id)
            & (Question.generation_meta["interview_set_id"].as_string() == config.interview_set_id)
            & Question.id.in_([row["id"] for row in entry["questions"]])
        )
    elif config.source == "catalog":
        from app.domains.bank.practice import allow_shared_public_bank_clause

        source = owned_question_clause() & allow_shared_public_bank_clause(workspace_id)
    elif config.source == "library":
        source = bank_list_question_clause(workspace_id, mine=True)
    else:
        from app.models.question import SOURCE_PUBLIC

        public_curated_exam_clause = (
            Question.workspace_id.is_(None)
            & Question.canonical_question_id.is_(None)
            & Question.is_demo.is_(False)
            & (Question.source_type == SOURCE_PUBLIC)
        )
        source = (
            (bank_list_question_clause(workspace_id) | public_curated_exam_clause)
            & (Question.generation_meta["assessment_use"].as_string().is_distinct_from("PRACTICE_ONLY"))
            & Question.skill_id.is_not(None)
        )

        if focus_skill_key:
            source = (
                source & Question.skill.has(Skill.key == focus_skill_key)
                & Question.is_demo.is_(False)
                & ((Question.workspace_id == workspace_id) | public_curated_exam_clause)
            )

    ws_row = await session.get(Workspace, workspace_id)
    if ws_row is not None:
        from app.domains.authoring.plugin import _hydrate_workspace_overlays

        await _hydrate_workspace_overlays(session, ws_row.id)
    active_pack_id = resolve_pack_id_for_workspace(ws_row) if ws_row is not None else None
    allow_code_ide = True if ws_row is None else pack_allows_capability(ws_row, "code_ide")
    allowed_formats = config.normalized_types()
    if not allow_code_ide:
        allowed_formats = [f for f in allowed_formats if f not in CODE_IDE_ONLY_FORMATS]
    stored_types = _stored_qtypes_for_formats(allowed_formats)
    query = select(Question).where(source, Question.qtype.in_(stored_types))
    if config.difficulty is not None:
        query = query.where(Question.difficulty == config.difficulty)
    topic = " ".join((config.topic or "").split())[:120]
    skill_key = " ".join((config.skill_key or "").split())[:64].lower()
    if skill_key:
        query = query.where(_skill_match_clause(active_pack_id, skill_key, workspace_id=workspace_id))
    elif topic:
        query = query.where(
            or_(
                Question.title.icontains(topic, autoescape=True),
                Question.topic.icontains(topic, autoescape=True),
                cast(Question.keywords, Text).icontains(topic, autoescape=True),
                cast(Question.tags, Text).icontains(topic, autoescape=True),
                Question.skill.has(Skill.key == topic.lower()),
                Question.skill.has(Skill.name.icontains(topic, autoescape=True)),
            )
        )

    excluded = set()
    if config.mode == "test":
        excluded = await exposed_families(session, workspace_id)
        prior = await session.scalars(
            select(
                func.coalesce(
                    ExamQuestion.creation_snapshot["canonical_question_id"].as_integer(),
                    Question.canonical_question_id,
                    Question.id,
                )
            )
            .select_from(ExamQuestion)
            .join(Question, ExamQuestion.question_id == Question.id)
            .join(Exam, Exam.id == ExamQuestion.exam_id)
            .where(Exam.workspace_id == workspace_id)
        )
        excluded.update(prior)

    mix_budget = {canonical_format(k): v for k, v in config.question_mix.items() if v > 0} if config.question_mix else None
    target_total = sum(mix_budget.values()) if mix_budget else count
    chosen: list[Question] = []
    families: set[int] = set()
    by_format_count: dict[str, int] = {}

    for question in await session.scalars(query.order_by(Question.id)):
        fmt = canonical_format(answer_format(question))
        if not allow_code_ide and fmt in CODE_IDE_ONLY_FORMATS:
            continue
        if fmt not in allowed_formats or (fmt in ("code", "case_proposal") and not question.rubric):
            continue
        if mix_budget is not None and by_format_count.get(fmt, 0) >= mix_budget.get(fmt, 0):
            continue
        family = question.canonical_question_id or question.id
        if family in families or family in excluded or question.id in excluded or question.is_study_chat_review:
            continue
        try:
            question_snapshot(question, private_library_practice=is_private_library_question(question, workspace_id))
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            continue
        chosen.append(question)
        families.add(family)
        by_format_count[fmt] = by_format_count.get(fmt, 0) + 1
        if len(chosen) == target_total:
            return chosen, project_name

    raise HTTPException(
        409,
        localized(
            f"符合条件且具备评分标准的题目有 {len(chosen)} 道，本次需要 {target_total} 道。请换一套题或调整组卷条件。",
            f"{len(chosen)} scorable questions match these settings. This paper needs {target_total}. Choose a different deck or adjust the settings.",
        ),
    )
