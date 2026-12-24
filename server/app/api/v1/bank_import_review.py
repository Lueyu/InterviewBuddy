"""Import review, approval, rejection, answer regeneration, and interview-set endpoints."""
from __future__ import annotations

import sys
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.billing import BillingScope
from app.api.deps import get_workspace
from app.api.v1.bank_browse import SKILL_TOPIC, _skill_map
from app.api.v1.bank_import_extract import _item_view, _owned_import
from app.api.v1.bank_imports import ApproveItemReq
from app.db import get_session
from app.domains.bank import review_actions
from app.domains.bank.answer_gen import generate_answer
from app.domains.bank.practice import visible_question_workspace_clause
from app.domains.bank.rewrite import rewrite_interview_questions
from app.domains.project.context import PROFILE_LABELS, project_profile
from app.models import Exam, ImportItem, Project, Question, Workspace
from app.platform.i18n.core import message as localized_message

router = APIRouter()


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.bank")
    return getattr(parent, name, default) if parent is not None else default


class InterviewSetRequest(BaseModel):
    project_id: int
    item_ids: list[int] = Field(min_length=1, max_length=20)
    title: str = Field(min_length=1, max_length=120)
    request_id: str = Field(min_length=1, max_length=60)
    edits: dict[int, str] = Field(default_factory=dict, max_length=20)


class InterviewPaperRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=60)
    duration_minutes: int = Field(default=30, ge=1, le=240)


@router.post("/bank/imports/{import_id}/interview-sets", status_code=201)
async def create_interview_set(
    import_id: int,
    req: InterviewSetRequest,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.domains.study.project_evidence import collect_project_evidence

    owned_import = _parent_attr("_owned_import", _owned_import)
    imported = await owned_import(session, ws, import_id)
    title = req.title.strip()
    item_ids = list(dict.fromkeys(req.item_ids))
    edits = {item_id: value.strip() for item_id, value in req.edits.items()}
    if any(item_id not in item_ids or not 6 <= len(text) <= 1000 for item_id, text in edits.items()):
        raise HTTPException(422, localized_message("errors.revisions_must_refer_to_a_selected_original_question_and"))
    if not title:
        raise HTTPException(422, localized_message("errors.enter_a_name_for_the_question_set"))
    if imported.status not in {"REVIEW", "APPROVED"} or (imported.meta or {}).get("generation_task_id"):
        raise HTTPException(409, localized_message("errors.the_imported_questions_are_not_ready_to_rewrite"))
    prior = next(
        (entry for entry in (imported.meta or {}).get("interview_sets", []) if entry["request_id"] == req.request_id),
        None,
    )
    if prior:
        if (prior["title"], prior["project_id"], prior["item_ids"], prior.get("edits", {})) != (
            title,
            req.project_id,
            item_ids,
            {str(key): value for key, value in edits.items()},
        ):
            raise HTTPException(409, localized_message("errors.this_generation_request_has_already_been_used_for_another"))
        return prior
    project = await session.scalar(
        select(Project).where(
            Project.workspace_id == ws.id,
            Project.id == req.project_id,
            Project.archived_at.is_(None),
        )
    )
    if project is None:
        raise HTTPException(404, localized_message("errors.no_available_project_found"))
    project_version = (project.generation, project.last_seen_sha, project.latest_valid_analysis_id, project.meta)
    by_id = {item.id: item for item in imported.items if item.status != ImportItem.STATUS_REJECTED}
    if any(item_id not in by_id for item_id in item_ids):
        raise HTTPException(422, localized_message("errors.the_selected_question_belongs_to_a_different_import_or"))
    skills = await _parent_attr("_skill_map", _skill_map)(session)
    prepared = []
    facts = {
        f"P{project.id}-{key}": {"label": PROFILE_LABELS[key], "provenance": "user_statement", "text": value[:600]}
        for key, value in project_profile(project).items()
        if value
    }
    personal_refs = list(facts)
    model_items = []
    for item_id in item_ids:
        item = by_id[item_id]
        skill = skills.get(item.suggested_skill_key) or skills.get("agent")
        if skill is None:
            raise HTTPException(409, localized_message("errors.no_question_skill_domains_are_configured_for_this_workspace"))
        original_title = edits.get(item_id, item.title)
        records = await collect_project_evidence(session, ws.id, [skill.id], project.id, original_title)
        evidence = next(
            (
                record
                for record in records
                if record["provenance"] == "repository_observation"
                and record.get("revision")
                and record.get("path")
            ),
            None,
        )
        refs = list(personal_refs)
        if evidence:
            ref = f"R{item.id}"
            facts[ref] = {**evidence, "text": evidence["text"][:350]}
            refs.append(ref)
        model_items.append({"item_id": item.id, "original_question": original_title[:500], "allowed_fact_refs": refs})
        prepared.append((item, skill, evidence, original_title))
    rewrites, fallback_reason = await _parent_attr("rewrite_interview_questions", rewrite_interview_questions)(
        project.name,
        model_items,
        facts,
        billing_scope=BillingScope(ws.id, f"project:{project.id}:interview_rewrite"),
    )
    imported = await owned_import(session, ws, import_id, lock=True)
    entries = (imported.meta or {}).get("interview_sets", [])
    prior = next((entry for entry in entries if entry["request_id"] == req.request_id), None)
    if prior:
        if (prior["title"], prior["project_id"], prior["item_ids"], prior.get("edits", {})) != (
            title,
            req.project_id,
            item_ids,
            {str(key): value for key, value in edits.items()},
        ):
            raise HTTPException(409, localized_message("errors.this_generation_request_has_already_been_used_for_another"))
        return prior
    current = (
        await session.execute(
            select(Project.generation, Project.last_seen_sha, Project.latest_valid_analysis_id, Project.meta).where(
                Project.id == project.id,
                Project.workspace_id == ws.id,
                Project.archived_at.is_(None),
            )
        )
    ).one_or_none()
    if current != project_version:
        raise HTTPException(409, localized_message("errors.the_project_evidence_has_changed_generate_again"))
    selected_items = (
        await session.scalars(
            select(ImportItem)
            .where(ImportItem.session_id == import_id, ImportItem.id.in_(item_ids))
            .order_by(ImportItem.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    if len(selected_items) != len(item_ids) or any(item.status == ImportItem.STATUS_REJECTED for item in selected_items):
        raise HTTPException(409, localized_message("errors.the_review_status_of_the_original_question_has_changed"))
    set_id = uuid4().hex
    questions = []
    skipped = []
    for index, (item, skill, evidence, original_title) in enumerate(prepared, 1):
        code = f"IS-{set_id[:23]}-{index}"
        rewrite = rewrites.get(item.id)
        responsibility_ref = f"P{project.id}-responsibilities"
        refs = rewrite["fact_refs"] if rewrite else ([responsibility_ref] if responsibility_ref in facts else [])
        if not rewrite and evidence:
            refs.append(f"R{item.id}")
        sources = [{"ref": ref, **facts[ref]} for ref in refs]
        provenance = {
            "source_item_id": item.id,
            "original_title": original_title,
            "extracted_title": item.title,
            "source_files": (item.generation_meta or {}).get("source_files", []),
            "evidence": {key: value for key, value in evidence.items() if key != "text"}
            if evidence and f"R{item.id}" in refs
            else None,
            "fact_refs": sources,
            "rewrite_method": "model" if rewrite else "conditional_rules",
            "rewrite_fallback_reason": None if rewrite else fallback_reason,
        }
        if rewrite:
            prompt = rewrite["question"]
        else:
            anchor = facts[responsibility_ref]["text"][:180] if responsibility_ref in refs else (evidence["label"] if evidence else "")
            context = f"参考资料「{anchor}」，" if anchor else ""
            prompt = (
                f"原面经题：{original_title}\n\n{context}假如「{project.name}」需要应对原问里的情形，"
                "你会如何设计和验证？请区分本人已做的工作、仓库中能查到的行为，以及你的假设。"
            )
            skipped.append({"source_item_id": item.id, "title": original_title, "reason": fallback_reason})
        points = [
            {"title": name, "keywords": words}
            for name, words in (
                ("定位可核查的实现并解释行为" if evidence else "区分假设与已有实现", [evidence["path"] if evidence else "假设", "实现"]),
                ("结合面经题解释取舍并区分缺口", ["取舍", "缺口"]),
                ("给出验证方法和预期结果", ["测试", "预期"]),
            )
        ]
        question = Question(
            short_code=code,
            workspace_id=ws.id,
            title=prompt,
            qtype="open",
            topic=SKILL_TOPIC.get(skill.key, "harness"),
            skill_id=skill.id,
            difficulty=3,
            source_type="GENERATED",
            is_demo=ws.is_demo,
            rubric={"points": points, "max_points": 5},
            generation_meta={"assessment_use": "PRACTICE_ONLY", "interview_set_id": set_id, **provenance},
        )
        session.add(question)
        await session.flush()
        questions.append({"id": question.id, "title": prompt, **provenance})
    entry = {
        "id": set_id,
        "title": title,
        "request_id": req.request_id,
        "import_id": import_id,
        "project_id": project.id,
        "project_name": project.name,
        "item_ids": item_ids,
        "questions": questions,
        "skipped": skipped,
        "edits": {str(key): value for key, value in edits.items()},
    }
    imported.meta = {**(imported.meta or {}), "interview_sets": [*entries, entry]}
    await session.commit()
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync

    schedule_workspace_asset_sync(ws.id)
    return entry


@router.post("/bank/imports/{import_id}/interview-sets/{set_id}/paper")
async def create_interview_paper(
    import_id: int,
    set_id: str,
    req: InterviewPaperRequest,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    from app.api.v1.exams import CreateExamReq, issue_exam

    imported = await _parent_attr("_owned_import", _owned_import)(session, ws, import_id)
    entry = next((item for item in (imported.meta or {}).get("interview_sets", []) if item["id"] == set_id), None)
    if entry is None:
        raise HTTPException(404, localized_message("errors.interview_question_set_not_found"))
    return await issue_exam(
        CreateExamReq(
            kind=Exam.KIND_BANK,
            question_ids=[question["id"] for question in entry["questions"]],
            duration_minutes=req.duration_minutes,
            idempotency_key=f"IS:{set_id}:{req.request_id}",
        ),
        ws,
        session,
        interview_set=entry,
    )


@router.post("/bank/imports/{import_id}/items/{item_id}/answer")
async def regenerate_item_answer(
    import_id: int,
    item_id: int,
    force: bool = True,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """为某条导入草稿(重新)生成详细解答。已有答案且 force=false 时直接返回。"""
    actions = _parent_attr("review_actions", review_actions)
    item_view = _parent_attr("_item_view", _item_view)
    imported, item = await actions.lock_review_item(session, ws, import_id, item_id)
    if actions.generated_import(imported, item):
        raise HTTPException(409, localized_message("errors.edit_or_create_a_batch_in_the_question_workshop"))
    if not force and (item.draft_answer or "").strip():
        return item_view(item)
    if item.status != ImportItem.STATUS_DRAFT:
        raise HTTPException(409, localized_message("errors.only_drafts_awaiting_review_can_be_edited"))
    actions.ensure_not_revising(item)

    sm = await _parent_attr("_skill_map", _skill_map)(session)
    skill_key = item.suggested_skill_key or "agent"
    skill = sm.get(skill_key)
    title, skill_name = item.title, skill.name if skill else skill_key
    revision = actions.review_view(item)["review_revision"]
    await session.commit()
    answer_html, rubric, source = await _parent_attr("generate_answer", generate_answer)(
        title,
        skill_key,
        skill_name,
        billing_scope=BillingScope(ws.id, "bank:answer"),
    )
    _, item = await actions.lock_review_item(session, ws, import_id, item_id)
    if item.status != ImportItem.STATUS_DRAFT or actions.review_view(item)["review_revision"] != revision:
        raise HTTPException(409, localized_message("errors.the_draft_has_changed_reopen_it_before_editing"))
    actions.ensure_not_revising(item)
    item.draft_answer = answer_html
    item.draft_rubric = {**rubric, "source": source}
    actions.bump_review_revision(item)
    await session.commit()
    return item_view(item)


@router.post("/bank/imports/{import_id}/approve")
async def approve_import(
    import_id: int,
    req: ApproveItemReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """审核学习材料入私有题库；不生成能力证据。"""
    from app.api.v1.question_generation import workspace_lock

    await workspace_lock(session, ws.id)
    imp = await _parent_attr("_owned_import", _owned_import)(session, ws, import_id, lock=True)
    res = await _parent_attr("_approve_locked_import", _approve_locked_import)(session, ws, imp, req)
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync

    schedule_workspace_asset_sync(ws.id)
    return res


@router.post("/bank/imports/{import_id}/items/{item_id}/review")
async def review_import_item(
    import_id: int,
    item_id: int,
    req: review_actions.ReviewRequest,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    return await _parent_attr("review_actions", review_actions).review_import_item(session, ws, import_id, item_id, req)


async def _approve_locked_import(session, ws, imp, req, *, commit=True, require_review_content=False, generated=False):
    from app.domains.bank.import_helpers import _approve_locked_import as _domain_approve

    return await _domain_approve(
        session,
        ws,
        imp,
        req,
        commit=commit,
        require_review_content=require_review_content,
        generated=generated,
        generate_answer_fn=_parent_attr("generate_answer", generate_answer),
    )


async def _find_import_duplicate(session, workspace_id, title, suggested_id):
    from app.api.v1.question_generation import normalized_title

    rows = (
        await session.execute(
            select(Question.id, Question.title)
            .where(
                visible_question_workspace_clause(workspace_id),
                Question.generation_meta["assessment_use"].as_string().is_distinct_from("PRACTICE_ONLY"),
            )
            .order_by(Question.id)
        )
    ).all()
    matches = [question_id for question_id, existing_title in rows if normalized_title(existing_title) == normalized_title(title)]
    return suggested_id if suggested_id in matches else next(iter(matches), None)


@router.post("/bank/imports/{import_id}/items/{item_id}/reject")
async def reject_import_item(
    import_id: int,
    item_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    actions = _parent_attr("review_actions", review_actions)
    imp, item = await actions.lock_review_item(session, ws, import_id, item_id)
    if item.status != ImportItem.STATUS_DRAFT:
        raise HTTPException(status_code=409, detail=f"仅待审核(DRAFT)的题可以驳回，当前状态 {item.status}")
    actions.ensure_not_revising(item)
    actions.bump_review_revision(item)
    remaining = await actions.reject_locked_item(session, imp, item)
    await session.commit()
    return {"item_id": item.id, "status": item.status, "session_status": imp.status, "remaining_draft": remaining}
