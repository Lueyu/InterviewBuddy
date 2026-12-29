"""Question bank browsing, detail, answer generation, editing, and merge endpoints."""
from __future__ import annotations

import sys
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.ai.llm.billing import BillingScope
from app.api.deps import get_workspace
from app.api.v1.bank_import_extract import _guess_skill
from app.db import get_session
from app.domains.bank.answer_gen import generate_answer
from app.domains.bank.experienced_pack import is_owned_question, list_installed_pack, owned_question_clause
from app.domains.bank.practice import (
    allow_shared_public_bank_clause,
    bank_list_question_clause,
    is_shared_public_bank_allowed,
    private_library_question_clause,
    study_review_question_clause,
    visible_question_workspace_clause,
)
from app.domains.bank.tag_facets import (
    build_tag_filter_clauses,
    compute_tag_facets,
    lookup_related_lesson,
    normalize_selected_tags,
)
from app.domains.bank.wrong_book import list_wrong_book
from app.domains.study.answer_guides import current_reference, example_for
from app.domains.study.answer_guides import for_question as teaching_guide_for
from app.models import ImportSession, Question, Skill, StudyInterviewQuestion, StudySession, Workspace
from app.platform.i18n.core import message as localized_message

router = APIRouter()


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.bank")
    return getattr(parent, name, default) if parent is not None else default


# 旧题库 topic → 新能力域 key 映射(与 seed 一致)
# 新能力域 key → 旧题库主题(仅用于列表展示 chip)
SKILL_TOPIC = {
    "agent": "harness",
    "tools": "harness",
    "memory": "ctx",
    "rag": "rag",
    "eval": "eval",
    "backend": "infer",
    "reliability": "sys",
    "deploy": "eval",
}

TOPIC_SKILL = {
    "rag": "rag",
    "harness": "agent",
    "ctx": "rag",
    "infer": "backend",
    "eval": "eval",
    "sys": "reliability",
    "algo": "backend",
    "biz": "tools",
    "一、工程底子": "backend",
    "二、LLM与Agent原理": "agent",
    "三、Harness与框架选型": "agent",
    "四、评测": "eval",
    "五、线上工程化": "reliability",
    "六、场景与取舍": "tools",
    "七、RAG与记忆系统": "rag",
    "八、LLM底层原理与推理": "backend",
    "九、算法与数据结构": "backend",
}


async def _skill_map(session: AsyncSession) -> dict[str, Skill]:
    skills = (await session.execute(select(Skill))).scalars().all()
    return {s.key: s for s in skills}


def _with_visible_study_session(query, workspace_id: int):
    return (
        query.add_columns(StudySession.id)
        .outerjoin(
            StudyInterviewQuestion,
            (StudyInterviewQuestion.question_id == Question.id) & study_review_question_clause(workspace_id),
        )
        .outerjoin(
            StudySession,
            (StudySession.id == StudyInterviewQuestion.session_id)
            & (StudySession.workspace_id == workspace_id)
            & StudySession.hidden_at.is_(None),
        )
    )


@router.get("/bank")
async def list_bank(
    status: str = "all",
    company: str | None = None,
    topic: str | None = None,
    tag: str | None = None,
    skill: str | None = None,
    q: str | None = None,
    companies: Annotated[list[str] | None, Query()] = None,
    topics: Annotated[list[str] | None, Query()] = None,
    tags: Annotated[list[str] | None, Query()] = None,
    sources: Annotated[list[str] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 60,
    offset: Annotated[int, Query(ge=0)] = 0,
    scope: str | None = None,
    wrong_status: str = "unresolved",
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """List public and workspace questions, workspace-only with scope=mine, or wrong book with scope=wrong."""
    if scope == "wrong":
        return await list_wrong_book(
            session,
            ws.id,
            wrong_status=wrong_status,
            skill_key=skill,
            topic=topic,
            topics=topics,
            q=q,
            limit=limit,
            offset=offset,
        )
    base = select(Question).where(bank_list_question_clause(ws.id, mine=scope == "mine"))
    company_filter = (
        Question.company.in_(companies)
        if companies
        else Question.company.icontains(company, autoescape=True)
        if company
        else True
    )
    topic_filter = Question.topic.in_(topics or [topic]) if topics or topic else True
    source = Question.bank_source
    source_filter = source.in_(sources) if sources else True
    if skill:
        sm = await _parent_attr("_skill_map", _skill_map)(session)
        sk = sm.get(skill)
        if sk:
            base = base.where(Question.skill_id == sk.id)
    if q:
        base = base.where(Question.title.icontains(q.strip(), autoescape=True))
    selected_tags = normalize_selected_tags(tag, tags)
    dialect_name = session.bind.dialect.name if session.bind is not None else "postgresql"
    tag_clauses = build_tag_filter_clauses(selected_tags, dialect_name=dialect_name)
    filtered = base.where(company_filter, topic_filter, source_filter, *tag_clauses)
    total = (await session.execute(select(func.count()).select_from(filtered.subquery()))).scalar() or 0
    rows = (
        await session.execute(
            _parent_attr("_with_visible_study_session", _with_visible_study_session)(filtered, ws.id)
            .order_by(Question.id)
            .offset(offset)
            .limit(limit)
        )
    ).all()

    # 公司聚合(左侧过滤栏)
    companies = (
        await session.execute(
            select(Question.company, func.count(Question.id))
            .where(base.where(topic_filter, source_filter, *tag_clauses).whereclause)
            .group_by(Question.company)
            .order_by(func.count(Question.id).desc(), Question.company)
        )
    ).all()
    topics = (
        await session.execute(
            select(Question.topic, func.count(Question.id))
            .where(base.where(company_filter, source_filter).whereclause)
            .group_by(Question.topic)
            .order_by(Question.topic)
        )
    ).all()
    tag_facets = await compute_tag_facets(
        session,
        base.where(company_filter, topic_filter, source_filter).whereclause,
    )
    source_counts = (
        await session.execute(
            select(source, func.count(Question.id))
            .where(base.where(company_filter, topic_filter, *tag_clauses).whereclause)
            .group_by(source)
            .order_by(source)
        )
    ).all()

    return {
        "total": total,
        "items": [
            {
                "id": r.id,
                "short_code": r.short_code,
                "title": r.title,
                "qtype": r.qtype,
                "topic": r.topic,
                "skill": r.skill.name if r.skill else None,
                "skill_key": r.skill.key if r.skill else None,
                "difficulty": r.difficulty,
                "company": r.company,
                "source_type": r.bank_source,
                "review_only": r.is_study_chat_review,
                "study_session_id": study_session_id,
                "tags": r.bank_tags,
                "occurred_on": r.occurred_on.isoformat() if r.occurred_on else None,
            }
            for r, study_session_id in rows
        ],
        "facets": {
            "companies": [{"name": c, "count": n} for c, n in companies if c],
            "topics": [{"name": t, "count": n} for t, n in topics if t],
            **({"tags": tag_facets} if tag_facets else {}),
            "sources": [{"name": source, "count": count} for source, count in source_counts],
        },
    }


@router.get("/bank/interview-sets")
async def list_interview_sets(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    imports = (
        await session.scalars(
            select(ImportSession)
            .where(
                ImportSession.workspace_id == ws.id,
                ImportSession.meta["interview_sets"].as_string().is_not(None),
            )
            .order_by(ImportSession.id.desc())
        )
    ).all()
    return {
        "items": [
            entry
            for imported in imports
            for entry in reversed((imported.meta or {}).get("interview_sets", []))
        ]
    }


@router.get("/bank/experienced")
async def list_experienced_bank(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    if not await is_shared_public_bank_allowed(session, ws.id):
        return {"domains": []}
    return await list_installed_pack(session)


@router.get("/bank/{short_code}")
async def bank_detail(
    short_code: str,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    result = (
        await session.execute(
            _parent_attr("_with_visible_study_session", _with_visible_study_session)(select(Question), ws.id)
            .options(joinedload(Question.skill), selectinload(Question.variants))
            .where(
                Question.short_code == short_code,
                visible_question_workspace_clause(ws.id),
                (
                    Question.generation_meta["assessment_use"].as_string().is_distinct_from("PRACTICE_ONLY")
                    | (owned_question_clause() & allow_shared_public_bank_clause(ws.id))
                    | study_review_question_clause(ws.id)
                    | private_library_question_clause(ws.id)
                ),
            )
        )
    ).one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="question not found")
    question, study_session_id = result
    from app.domains.learning.exposure import record_reference_exposure

    teaching_guide = teaching_guide_for(question)
    beginner_example = example_for(question)
    related_lesson = await lookup_related_lesson(session, ws.id, question)
    if question.answer_html or question.rubric or teaching_guide or beginner_example:
        await record_reference_exposure(session, ws, question, source="bank_detail")
        await session.commit()
    return {
        "id": question.id,
        "short_code": question.short_code,
        "title": question.title,
        "qtype": question.qtype,
        "topic": question.topic,
        "skill": question.skill.name if question.skill else None,
        "difficulty": question.difficulty,
        "options": question.options,
        "answer_html": current_reference(question),
        "beginner_example": beginner_example,
        "teaching_guide": teaching_guide,
        "related_lesson": related_lesson,
        "rubric": question.rubric,
        "company": question.company,
        "role": question.role,
        "level": question.level,
        "occurred_on": question.occurred_on.isoformat() if question.occurred_on else None,
        "source_type": question.bank_source,
        "review_only": question.is_study_chat_review,
        "study_session_id": study_session_id,
        "tags": question.bank_tags,
        "keywords": question.keywords or [],
        "generation_meta": question.generation_meta,
        "variants": [
            v.short_code
            for v in question.variants
            if v.workspace_id in (None, ws.id)
            and (v.generation_meta or {}).get("assessment_use") != "PRACTICE_ONLY"
        ],
    }


@router.post("/bank/questions/{short_code}/answer")
async def generate_question_answer(
    short_code: str,
    force: bool = False,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """为题库中「没有答案」的题目补写详细解答并落库(已有答案默认不覆盖)。"""
    question = (
        await session.execute(
            select(Question)
            .options(joinedload(Question.skill))
            .where(
                Question.short_code == short_code,
                visible_question_workspace_clause(ws.id),
            )
        )
    ).scalar_one_or_none()
    if question is None:
        raise HTTPException(status_code=404, detail="question not found")

    if force and is_owned_question(question):
        raise HTTPException(403, localized_message("errors.the_default_question_bank_is_read_only"))
    if question.generation_meta and force:
        raise HTTPException(409, localized_message("errors.this_question_comes_from_a_project_workshop_create_a"))
    if (question.answer_html or "").strip() and not force:
        from app.domains.learning.exposure import record_reference_exposure

        await record_reference_exposure(session, ws, question, source="bank_answer")
        await session.commit()
        return {
            "short_code": question.short_code,
            "answer_html": question.answer_html,
            "rubric": question.rubric,
            "generated": False,
        }

    if question.workspace_id is None:
        raise HTTPException(403, localized_message("errors.create_a_personal_version_in_the_workshop_to_edit"))

    skill_key = question.skill.key if question.skill else _parent_attr("_guess_skill", _guess_skill)(question.title)
    skill_name = question.skill.name if question.skill else skill_key
    answer_html, rubric, source = await _parent_attr("generate_answer", generate_answer)(
        question.title,
        skill_key,
        skill_name,
        question.qtype,
        billing_scope=BillingScope(ws.id, f"question:{question.id}:answer"),
    )
    question.answer_html = answer_html
    if not question.rubric or force:
        question.rubric = {**rubric, "source": source}
    from app.domains.learning.exposure import record_reference_exposure

    await record_reference_exposure(session, ws, question, source="bank_answer_generated")
    await session.commit()
    return {
        "short_code": question.short_code,
        "answer_html": answer_html,
        "rubric": question.rubric,
        "generated": True,
        "source": source,
    }


# ---------------- 题目编辑 / 合并重复 ----------------
class QuestionUpdate(BaseModel):
    title: str | None = None
    topic: str | None = None
    skill_key: str | None = None
    difficulty: int | None = None
    company: str | None = None
    role: str | None = None
    level: str | None = None
    tags: list[str] | None = None


async def _own_question(session: AsyncSession, ws: Workspace, short_code: str) -> Question:
    q = (
        await session.execute(select(Question).where(Question.short_code == short_code))
    ).scalar_one_or_none()
    if q is None:
        raise HTTPException(status_code=404, detail=f"题目 '{short_code}' 不存在")
    if q.workspace_id is None:
        raise HTTPException(403, localized_message("errors.create_a_personal_copy_before_editing_a_shared_question"))
    if q.workspace_id is not None and q.workspace_id != ws.id:
        raise HTTPException(
            status_code=403,
            detail=localized_message("errors.you_cannot_access_private_questions_in_another_workspace"),
        )
    if (q.generation_meta or {}).get("interview_set_id"):
        raise HTTPException(
            status_code=409,
            detail=localized_message("errors.edit_an_interview_set_question_with_its_original_post"),
        )
    if q.is_study_chat_review:
        raise HTTPException(
            status_code=409,
            detail=localized_message("errors.regenerate_this_review_question_in_the_study_conversation_where"),
        )
    return q


@router.patch("/bank/questions/{short_code}")
async def update_question(
    short_code: str,
    body: QuestionUpdate,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    q = await _parent_attr("_own_question", _own_question)(session, ws, short_code)
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status_code=422, detail=localized_message("errors.no_fields_to_update"))
    from copy import deepcopy
    from datetime import datetime, timezone

    from app.domains.assessment.versions import digest

    before = {
        k: deepcopy(getattr(q, k))
        for k in ("title", "qtype", "topic", "skill_id", "difficulty", "role", "level", "options", "rubric", "answer_html")
    }
    if "skill_key" in data:
        sm = await _parent_attr("_skill_map", _skill_map)(session)
        key = data.pop("skill_key")
        if key and key not in sm:
            raise HTTPException(status_code=404, detail=f"能力域 '{key}' 不存在")
        q.skill_id = sm[key].id if key else None
    if "difficulty" in data and data["difficulty"] is not None:
        data["difficulty"] = max(1, min(5, int(data["difficulty"])))
    for field, value in data.items():
        setattr(q, field, value)
    changed = [k for k in ("title", "topic", "skill_id", "difficulty", "role", "level") if before[k] != getattr(q, k)]
    if changed:
        previous = {
            **before,
            "version": digest(before),
            "superseded_at": datetime.now(timezone.utc).isoformat(),
            "changed_fields": changed,
        }
        meta = q.generation_meta or {}
        q.generation_meta = {**meta, "question_versions": [*meta.get("question_versions", []), previous]}
        q.rubric = {
            **(q.rubric or {}),
            "review_required": True,
            "review_reason": "题意、层级或能力映射已变更，需要重新生成或复核评分标准",
        }
    await session.commit()
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync

    schedule_workspace_asset_sync(ws.id)
    return {
        "id": q.id,
        "short_code": q.short_code,
        "title": q.title,
        "topic": q.topic,
        "skill_id": q.skill_id,
        "difficulty": q.difficulty,
        "company": q.company,
        "role": q.role,
        "level": q.level,
        "tags": q.tags,
        "rubric_review_required": bool((q.rubric or {}).get("review_required")),
    }


class MergeReq(BaseModel):
    target_short_code: str


@router.post("/bank/questions/{short_code}/merge")
async def merge_question(
    short_code: str,
    body: MergeReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """把 q 合并进 target: q 成为 target 的变体(canonical_question_id=target.id)。"""
    own_q = _parent_attr("_own_question", _own_question)
    q = await own_q(session, ws, short_code)
    if q.canonical_question_id is not None:
        raise HTTPException(
            status_code=409,
            detail=localized_message("errors.this_question_is_already_a_variant_of_another_question"),
        )
    target = await own_q(session, ws, body.target_short_code)
    if target.id == q.id:
        raise HTTPException(status_code=422, detail=localized_message("errors.a_question_cannot_be_merged_into_itself"))
    if target.canonical_question_id == q.id:
        raise HTTPException(
            status_code=422,
            detail=localized_message("errors.the_target_is_a_variant_of_this_question_reverse"),
        )
    q.canonical_question_id = target.id
    await session.commit()
    return {"merged": q.short_code, "into": target.short_code, "canonical_question_id": target.id}
