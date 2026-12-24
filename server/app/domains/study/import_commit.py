"""Direct in-chat commit & background chat-grounded answer/rubric enrichment (Sub-project A)."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from types import SimpleNamespace
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.billing import BillingScope
from app.db import SessionLocal
from app.domains.bank.answer_gen import generate_answer
from app.domains.bank.import_helpers import _approve_locked_import, _skill_map, workspace_lock
from app.models import ImportItem, ImportSession, Question, StudyMessage, StudySession, Workspace

logger = logging.getLogger(__name__)

_BG_ENRICH_TASKS: set[asyncio.Task] = set()


async def _backfill_committed_answers_from_chat(
    workspace_id: int,
    study_session_id: int,
    question_ids: list[int],
) -> None:
    """Non-blocking background enrichment: fill formal answer_html & rubric grounded in chat teaching."""
    if not question_ids:
        return
    try:
        async with SessionLocal() as bg:
            msgs = (
                await bg.scalars(
                    select(StudyMessage)
                    .where(StudyMessage.session_id == study_session_id, StudyMessage.status == "completed")
                    .order_by(StudyMessage.id.desc())
                    .limit(24)
                )
            ).all()
            chat_transcript = "\n\n".join(
                f"[{m.role}] {(m.content or '')[:800]}" for m in reversed(msgs) if (m.content or "").strip()
            )[:6000]
            sm = await _skill_map(bg)
            qs = (
                await bg.scalars(
                    select(Question).where(Question.workspace_id == workspace_id, Question.id.in_(question_ids))
                )
            ).all()
            for q in qs:
                if q.answer_html and q.rubric and isinstance(q.rubric, dict) and q.rubric.get("key_points"):
                    continue
                skill = next((s for s in sm.values() if s.id == q.skill_id), None)
                skill_key = skill.key if skill else "agent"
                skill_name = skill.name if skill else "AI Agent 工程"
                hint_note = (
                    f"结合刚刚在聊天中的精讲要点整理标准答案与评分细则：\n{chat_transcript[:1500]}"
                    if chat_transcript
                    else None
                )
                try:
                    ans_html, rubric = await generate_answer(
                        q.title,
                        skill_key=skill_key,
                        skill_name=skill_name,
                        billing_scope=BillingScope(workspace_id, f"chat_import_fill:{q.id}"),
                        review_hints=[{"feedback": hint_note}] if hint_note else None,
                    )
                    if ans_html:
                        q.answer_html = ans_html
                    if rubric:
                        q.rubric = rubric
                    await bg.commit()
                except Exception as exc:
                    logger.debug("background answer fill skipped for Q#%s (%s)", q.id, type(exc).__name__)
                    await bg.rollback()
    except Exception as exc:
        logger.debug("background chat import enrichment skipped (%s)", type(exc).__name__)


async def commit_import_staging(
    session: AsyncSession,
    ws: Workspace,
    study_session: StudySession,
    *,
    item_ids: list[int],
    edits: dict[int, dict[str, Any]] | None = None,
    spawn_background_enrich: bool = True,
) -> dict[str, Any]:
    """Commit user-selected questions directly from chat into formal `Question(USER_PRIVATE)` rows."""
    from app.domains.study.import_staging import hydrate_import_staging, update_import_staging

    raw = (study_session.context or {}).get("interview_import")
    if not isinstance(raw, dict) or not raw.get("import_id"):
        raise HTTPException(404, "当前会话没有待入库的面经清单")
    if not item_ids:
        raise HTTPException(422, "请至少勾选 1 道需要入库的题目")

    import_id = int(raw["import_id"])
    await workspace_lock(session, ws.id)
    imp = await session.scalar(
        select(ImportSession)
        .where(ImportSession.id == import_id, ImportSession.workspace_id == ws.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if imp is None:
        raise HTTPException(404, "导入批次不存在")

    if edits:
        await update_import_staging(session, ws.id, study_session, edits=edits)

    async def _fast_placeholder_answer(title: str, *_args, **_kwargs):
        return (
            f"<p><strong>精讲待补齐</strong>：来自聊天面经导入（{title[:120]}），后台正在结合本次讲解生成标准答案与评分细则。</p>",
            {"key_points": [{"point": "核心机制与边界条件", "weight": 0.5}, {"point": "工程权衡与实践细节", "weight": 0.5}], "source": "chat_import_pending_enrich"},
            "chat_import_pending_enrich",
        )

    approve_req = SimpleNamespace(item_ids=list(dict.fromkeys(item_ids)), edits=None)
    result = await _approve_locked_import(
        session,
        ws,
        imp,
        approve_req,
        commit=False,
        require_review_content=False,
        generate_answer_fn=_fast_placeholder_answer,
    )

    selected_set = set(item_ids)
    selected_rows = (
        await session.scalars(
            select(ImportItem)
            .where(ImportItem.session_id == import_id, ImportItem.id.in_(selected_set))
            .execution_options(populate_existing=True)
        )
    ).all()
    committed_qids = [
        int(it.question_id)
        for it in selected_rows
        if it.status == "APPROVED" and it.question_id is not None
    ]
    merged_count = sum(1 for it in selected_rows if it.status == "MERGED")
    committed_details = [
        {
            "item_id": int(it.id),
            "question_id": int(it.question_id) if it.question_id is not None else None,
            "merged_into": int(it.merged_into) if it.merged_into is not None else None,
            "status": str(it.status),
            "title": str(it.title),
        }
        for it in selected_rows
    ]
    updated_items = []
    for entry in (study_session.context or {}).get("interview_import", {}).get("items", []):
        copy_e = dict(entry)
        if copy_e["item_id"] in selected_set:
            copy_e["selected_to_save"] = True
        updated_items.append(copy_e)

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    skipped_count = max(0, len(updated_items) - len(selected_set))
    committed_summary = {
        "committed_count": len(committed_qids),
        "merged_count": merged_count,
        "skipped_count": skipped_count,
        "question_ids": committed_qids,
        "short_codes": list(result.get("created") or []),
        "committed_at": now_iso,
        "background_enriching": bool(committed_qids and spawn_background_enrich),
    }
    next_staging = {
        **(study_session.context or {}).get("interview_import", {}),
        "items": updated_items,
        "show_commit_card": True,
        "committed_at": now_iso,
        "committed_summary": committed_summary,
    }
    study_session.context = {**(study_session.context or {}), "interview_import": next_staging}
    study_session.updated_at = dt.datetime.now(dt.timezone.utc)
    await session.flush()

    hydrated = await hydrate_import_staging(session, ws.id, study_session)
    await session.commit()
    if committed_qids:
        from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync

        schedule_workspace_asset_sync(ws.id)

    if spawn_background_enrich and committed_qids:
        task = asyncio.create_task(
            _backfill_committed_answers_from_chat(ws.id, study_session.id, committed_qids)
        )
        _BG_ENRICH_TASKS.add(task)
        task.add_done_callback(_BG_ENRICH_TASKS.discard)

    return {
        "staging": hydrated or next_staging,
        "committed": committed_details,
        "short_codes": list(result.get("created") or []),
        "committed_summary": committed_summary,
    }
