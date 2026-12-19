"""Immersive In-Chat Interview Import, Session-Bound Guided Staging & On-Demand Bank Commit (Sub-project A).

Replaces the fragmented MaterialCard -> /library/notes jump with an end-to-end in-chat loop:
1. Dual-track parsing:
   - PDF / DOCX / MD / TXT / Office docs use `KNOWLEDGE_POLICY` (`structured_markdown=True`)
     in bounded subprocesses (ADR 0010 H4).
   - Images route through native Vision LLM extraction when the configured model supports Vision
     (bounded inline base64 + deterministic 1200-token/image billing reserve); when Vision is
     unavailable, bounded document parsing returns a structured OCR-unavailable hint.
2. Fast extract -> persisted `ImportSession(REVIEW)` + `ImportItem(DRAFT)` bound to
   `StudySession.context["interview_import"]` (skipping slow upfront 8-way answer pre-generation).
3. Interactive 1-by-1 guided teaching with live progress (`pending` -> `teaching` -> `covered`)
   and per-question selection/inline editing.
4. On-demand in-chat commit directly to formal `Question(USER_PRIVATE)` via existing
   `_approve_locked_import`, followed by non-blocking background answer/rubric enrichment
   grounded in the session's actual teaching transcript.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
import datetime as dt
import inspect
import logging
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.untrusted_envelope import source_review
from app.ai.llm.adapter import get_workspace_llm_config, model_supports_vision
from app.ai.llm.billing import BillingScope
from app.ai.llm.model_registry import get_llm_registry, resolve_effective_llm_config
from app.domains.bank.import_helpers import normalized_title
from app.domains.study.import_commit import commit_import_staging
from app.domains.study.import_extract import (
    MAX_CHAT_IMPORT_FILES,
    MAX_CHAT_IMPORT_QUESTIONS,
    extract_questions_from_text,
    extract_questions_via_vision as _extract_questions_via_vision,
)
from app.domains.study.import_staging_helpers import (
    add_import_candidate,
    apply_staging_item_updates,
    build_source_label,
    build_staged_items,
    build_staging_payload,
    decode_plain_text_fast as _decode_plain_text_fast,
    merge_interview_notes,
    partition_import_raw_items,
    resolve_primary_mode,
)
from app.models import ImportItem, ImportSession, Question, StudySession, Workspace
from app.platform.documents.policy import KNOWLEDGE_POLICY, PERSONAL_POLICY
from app.platform.documents.text_extract import extract_many_async
from app.platform.workspace.visibility import visible_question_workspace_clause

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_CHAT_IMPORT_FILES",
    "MAX_CHAT_IMPORT_QUESTIONS",
    "commit_import_staging",
    "hydrate_import_staging",
    "parse_and_stage_chat_materials",
    "update_import_staging",
]


def _is_callable_cfg(cfg: dict[str, Any] | None) -> bool:
    return bool(isinstance(cfg, dict) and cfg.get("api_key") and cfg.get("model"))


async def _resolve_import_llm_cfg(
    session: AsyncSession,
    ws: Workspace,
    study_session: StudySession,
    *,
    model_id: str | None = None,
    is_owner: bool = True,
    prefer_vision: bool = False,
) -> dict[str, Any] | None:
    override = (model_id or "").strip() or str((study_session.context or {}).get("active_model_id") or "").strip() or None
    resolved_fast: dict[str, Any] | None = None
    resolved_primary: dict[str, Any] | None = None
    try:
        # Prefer session-selected model or workspace fast slot (respects BYOK & user model picker)
        resolved_fast = await resolve_effective_llm_config(
            ws.id,
            slot="fast",
            override_model_id=override,
            is_owner=is_owner,
            session=session,
        )
        if _is_callable_cfg(resolved_fast) and (not prefer_vision or model_supports_vision(resolved_fast)):
            return resolved_fast

        resolved_primary = await resolve_effective_llm_config(
            ws.id,
            slot="primary",
            override_model_id=override,
            is_owner=is_owner,
            session=session,
        )
        if _is_callable_cfg(resolved_primary) and (not prefer_vision or model_supports_vision(resolved_primary)):
            return resolved_primary

        if prefer_vision:
            from app.platform.runtime.local_byok import get_request_local_byok

            local_bundle = get_request_local_byok()
            if local_bundle is not None:
                for lm in local_bundle.models:
                    lm_id = str(lm.get("model_id") or "").strip()
                    if not lm_id:
                        continue
                    lm_cfg = await resolve_effective_llm_config(ws.id, slot="primary", override_model_id=lm_id, is_owner=is_owner, session=session)
                    if _is_callable_cfg(lm_cfg) and model_supports_vision(lm_cfg):
                        return lm_cfg
            if override is not None:
                for slot_name in ("primary", "fast"):
                    slot_cfg = await resolve_effective_llm_config(
                        ws.id,
                        slot=slot_name,  # type: ignore[arg-type]
                        override_model_id=None,
                        is_owner=is_owner,
                        session=session,
                    )
                    if _is_callable_cfg(slot_cfg) and model_supports_vision(slot_cfg):
                        return slot_cfg
            for reg_ws_id in (ws.id, None):
                try:
                    reg = await get_llm_registry(workspace_id=reg_ws_id, session=session)
                except Exception:
                    reg = None
                if not isinstance(reg, dict):
                    continue
                for prov in reg.get("providers") or ():
                    if not isinstance(prov, dict) or not prov.get("api_key"):
                        continue
                    for m in prov.get("models") or ():
                        if not isinstance(m, dict) or not m.get("enabled"):
                            continue
                        caps = m.get("capabilities") if isinstance(m.get("capabilities"), dict) else {}
                        if not model_supports_vision({"model": m.get("model"), "vision": caps.get("vision")}):
                            continue
                        cand_id = str(m.get("id") or m.get("model") or "").strip()
                        if not cand_id:
                            continue
                        cand_cfg = await resolve_effective_llm_config(
                            ws.id,
                            slot="primary",
                            override_model_id=cand_id,
                            is_owner=is_owner,
                            session=session,
                        )
                        if _is_callable_cfg(cand_cfg) and model_supports_vision(cand_cfg):
                            return cand_cfg
    except Exception:
        pass
    try:
        env_cfg = await get_workspace_llm_config(ws.id, is_owner=is_owner, session=session)
        if prefer_vision and _is_callable_cfg(env_cfg) and model_supports_vision(env_cfg):
            return env_cfg
        if _is_callable_cfg(resolved_fast):
            return resolved_fast
        if _is_callable_cfg(resolved_primary):
            return resolved_primary
        return env_cfg
    except Exception:
        if _is_callable_cfg(resolved_fast):
            return resolved_fast
        if _is_callable_cfg(resolved_primary):
            return resolved_primary
        return None


async def parse_and_stage_chat_materials(
    session: AsyncSession,
    ws: Workspace,
    study_session: StudySession,
    *,
    raw_items: list[tuple[str, bytes]],
    pasted_text: str = "",
    company: str | None = None,
    level: str | None = None,
    llm_cfg: dict[str, Any] | None = None,
    model_id: str | None = None,
    is_owner: bool = True,
    on_stage: Callable[[str], Awaitable[None]] | None = None,
    allow_image_context: bool = False,
) -> dict[str, Any]:
    """Parse uploaded images/docs + pasted text fast, persist ImportSession/ImportItems, and bind to StudySession."""

    if len(raw_items) > MAX_CHAT_IMPORT_FILES:
        raise HTTPException(400, f"单次最多上传 {MAX_CHAT_IMPORT_FILES} 个附件")

    clean_paste = (pasted_text or "").strip()
    if not raw_items and not clean_paste:
        raise HTTPException(400, "请上传图片/文档或粘贴面经文本")

    image_items, fast_text_items, doc_items = partition_import_raw_items(raw_items)

    cfg = llm_cfg
    if cfg is None:
        cfg = await _resolve_import_llm_cfg(
            session,
            ws,
            study_session,
            model_id=model_id,
            is_owner=is_owner,
            prefer_vision=bool(image_items),
        )

    billing = BillingScope(ws.id, f"chat_import:{study_session.id}")
    candidates: list[dict[str, Any]] = []
    interview_notes: list[str] = []
    by_norm: dict[str, dict[str, Any]] = {}
    text_parts: list[tuple[str, str]] = [("粘贴文本", clean_paste)] if clean_paste else []
    attachments_meta: list[dict[str, Any]] = []
    parse_modes: set[str] = set()

    # 1. Images: route through Vision LLM when supported; fallback parser returns structured OCR hint otherwise
    if image_items:
        if model_supports_vision(cfg):
            vis_kwargs: dict[str, Any] = {"cfg": cfg or {}, "billing_scope": billing, "return_notes": True}
            if on_stage is not None and "on_progress" in inspect.signature(_extract_questions_via_vision).parameters:
                vis_kwargs["on_progress"] = on_stage
            vis_res = await _extract_questions_via_vision(image_items, **vis_kwargs)
            if isinstance(vis_res, tuple) and len(vis_res) == 3:
                vis_cands, vis_meta, vis_notes = vis_res
            else:
                vis_cands, vis_meta = vis_res
                vis_notes = []
            parse_modes.add("vision")
            attachments_meta.extend(vis_meta)
            for vc in vis_cands or []:
                add_import_candidate(
                    vc,
                    (vc.get("source_files") or [image_items[0][0]])[0],
                    by_norm=by_norm,
                    candidates=candidates,
                )
            merge_interview_notes(interview_notes, vis_notes)
            if not candidates and len(image_items) == len(raw_items) and not clean_paste:
                errors = [str(m["error"]) for m in vis_meta if m.get("error")]
                if errors:
                    raise HTTPException(422, "；".join(errors)[:800])
                if not interview_notes or len(vis_meta) != len(image_items):
                    raise HTTPException(422, "视觉模型未能读出有效的图片内容，请更换清晰图片或粘贴文字。")
                if not allow_image_context:
                    raise HTTPException(422, "图片中没有识别到面试题。请附上你希望了解的问题后重新发送。")
                # Visual facts belong only to this message. Do not create an empty
                # import or replace an existing interview checklist.
                label = build_source_label(vis_meta, company, level)
                return {
                    "parse_mode": "vision",
                    "source_label": label,
                    "attachments": vis_meta,
                    "image_context": {
                        "kind": "image", "label": label, "untrusted": True,
                        "content_preview": "\n".join(interview_notes)[:3600],
                    },
                }
        else:
            ocr_batch = await extract_many_async(image_items, policy=PERSONAL_POLICY)
            parse_modes.add("ocr_fallback")
            for f in ocr_batch.files:
                attachments_meta.append(
                    {
                        "name": f.name,
                        "kind": "image",
                        "mode": "ocr_fallback",
                        "chars": f.chars,
                        "error": f.error or None,
                    }
                )
            for f in ocr_batch.ok_files:
                text_parts.append((f.name, f.text))

    # 2a. Fast in-process path for plain text (.txt / .md <= 2MB) — avoids Windows subprocess startup
    for fname, data in fast_text_items:
        decoded = _decode_plain_text_fast(data).strip()
        parse_modes.add("doc_rich")
        attachments_meta.append(
            {
                "name": fname,
                "kind": "document",
                "mode": "text_fast",
                "chars": len(decoded),
                "error": None if decoded else "文件内容为空",
            }
        )
        if decoded:
            text_parts.append((fname, decoded))

    # 2b. Rich Documents (PDF / DOCX / Office / >2MB text): reuse KNOWLEDGE_POLICY
    if doc_items:
        doc_batch = await extract_many_async(doc_items, policy=KNOWLEDGE_POLICY)
        parse_modes.add("doc_rich")
        for f in doc_batch.files:
            attachments_meta.append(
                {
                    "name": f.name,
                    "kind": "document",
                    "mode": "doc_rich",
                    "chars": f.chars,
                    "error": f.error or None,
                }
            )
        for f in doc_batch.ok_files:
            text_parts.append((f.name, f.text))

    if clean_paste and not parse_modes:
        parse_modes.add("text")

    # 3. Extract questions from parsed document/OCR/pasted text (fast: no upfront answer pre-generation!)
    if text_parts and on_stage is not None:
        await on_stage("extracting_questions")
    for src_name, txt in text_parts:
        if not (txt or "").strip():
            continue
        extracted_q, extracted_notes = await extract_questions_from_text(
            txt, cfg=cfg, billing_scope=billing, return_notes=True
        )
        for qc in extracted_q:
            add_import_candidate(qc, src_name, by_norm=by_norm, candidates=candidates)
        merge_interview_notes(interview_notes, extracted_notes)

    candidates = candidates[:MAX_CHAT_IMPORT_QUESTIONS]
    if not candidates:
        err_bits = [f"{a['name']}: {a['error']}" for a in attachments_meta if a.get("error")]
        detail = "；".join(err_bits) if err_bits else "未能从上传内容中识别到面试题，请确认图片清晰或补充文字说明。"
        raise HTTPException(422, detail)

    # 4. Deduplicate against existing visible formal questions
    existing_rows = (
        await session.execute(
            select(Question.id, Question.title).where(
                visible_question_workspace_clause(ws.id),
                Question.generation_meta["assessment_use"].as_string().is_distinct_from("PRACTICE_ONLY"),
            )
        )
    ).all()
    existing_by_norm = {normalized_title(t): qid for qid, t in existing_rows}

    review_info = source_review(text_parts) if text_parts else {"flagged": False, "matches": [], "truncated": False}
    primary_mode = resolve_primary_mode(parse_modes)
    source_label = build_source_label(attachments_meta, company, level)

    # 5. Persist ImportSession(REVIEW) + ImportItem(DRAFT)
    imp = ImportSession(
        short_code=f"IM-CHAT-{uuid4().hex[:16]}",
        workspace_id=ws.id,
        filename=source_label[:255],
        paste_text=clean_paste[:60000] or None,
        status="REVIEW",
        meta={
            "source": "chat_immersive",
            "study_session_id": study_session.id,
            "parse_mode": primary_mode,
            "files": attachments_meta,
            "company": company or None,
            "level": level or None,
            "source_review": review_info,
            "interview_notes": interview_notes[:12],
            "progress": {"step": 5, "total": 5, "note": f"聊天内快速抽题完成（{len(candidates)} 题）"},
        },
    )
    session.add(imp)
    await session.flush()

    item_rows: list[ImportItem] = []
    for c in candidates:
        dup_id = existing_by_norm.get(normalized_title(c["title"]))
        item_rows.append(
            ImportItem(
                session_id=imp.id,
                title=c["title"],
                extract_confidence=c["confidence"],
                suggested_skill_key=c["skill_key"],
                draft_answer=c.get("draft_answer") or "",
                draft_rubric=c.get("rubric"),
                generation_meta={
                    "source_files": c["source_files"],
                    "extraction_method": c["extraction_method"],
                    "study_session_id": study_session.id,
                },
                is_duplicate_of=dup_id,
                status="DRAFT",
            )
        )
    session.add_all(item_rows)
    await session.flush()

    staged_items = build_staged_items(item_rows)
    staging = build_staging_payload(
        import_id=imp.id,
        short_code=imp.short_code,
        source_label=source_label,
        primary_mode=primary_mode,
        attachments_meta=attachments_meta,
        interview_notes=interview_notes,
        review_info=review_info,
        staged_items=staged_items,
    )
    study_session.context = {**(study_session.context or {}), "interview_import": staging}
    return staging


async def hydrate_import_staging(
    session: AsyncSession,
    workspace_id: int,
    study_session: StudySession,
) -> dict[str, Any] | None:
    raw = (study_session.context or {}).get("interview_import")
    if not isinstance(raw, dict) or not raw.get("import_id"):
        return None
    import_id = int(raw["import_id"])
    imp = await session.scalar(
        select(ImportSession).where(ImportSession.id == import_id, ImportSession.workspace_id == workspace_id)
    )
    if imp is None:
        return None
    db_items = {
        it.id: it
        for it in (
            await session.scalars(select(ImportItem).where(ImportItem.session_id == import_id))
        ).all()
    }
    q_ids = [it.question_id for it in db_items.values() if it.question_id]
    short_codes: dict[int, str] = {}
    if q_ids:
        for qid, sc in (
            await session.execute(select(Question.id, Question.short_code).where(Question.id.in_(q_ids)))
        ).all():
            short_codes[qid] = sc

    merged_items: list[dict[str, Any]] = []
    for entry in raw.get("items") or []:
        iid = entry.get("item_id")
        db_it = db_items.get(iid)
        if db_it is None:
            continue
        saved_qid = db_it.question_id or entry.get("saved_question_id")
        merged_items.append(
            {
                **entry,
                "title": db_it.title,
                "suggested_skill_key": db_it.suggested_skill_key,
                "is_duplicate_of": db_it.is_duplicate_of,
                "db_status": db_it.status,
                "saved_question_id": saved_qid,
                "saved_short_code": short_codes.get(saved_qid) if saved_qid else entry.get("saved_short_code"),
            }
        )
    return {**raw, "import_status": imp.status, "items": merged_items}


async def update_import_staging(
    session: AsyncSession,
    workspace_id: int,
    study_session: StudySession,
    *,
    active_index: int | None = None,
    mark_covered_index: int | None = None,
    toggle_item_id: int | None = None,
    selected_to_save: bool | None = None,
    select_all_new: bool | None = None,
    skip_duplicates: bool | None = None,
    show_commit_card: bool | None = None,
    edits: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw = (study_session.context or {}).get("interview_import")
    if not isinstance(raw, dict) or not raw.get("import_id"):
        raise HTTPException(404, "当前会话没有进行中的面经清单")

    staging = {**raw, "items": [dict(x) for x in (raw.get("items") or [])]}
    items = staging["items"]
    if not items:
        raise HTTPException(404, "面经清单为空")

    apply_staging_item_updates(
        staging,
        items,
        active_index=active_index,
        mark_covered_index=mark_covered_index,
        toggle_item_id=toggle_item_id,
        selected_to_save=selected_to_save,
        select_all_new=select_all_new,
        skip_duplicates=skip_duplicates,
        show_commit_card=show_commit_card,
    )

    if edits:
        import_id = int(staging["import_id"])
        db_items = {
            it.id: it
            for it in (
                await session.scalars(
                    select(ImportItem).where(ImportItem.session_id == import_id, ImportItem.id.in_(list(edits.keys())))
                )
            ).all()
        }
        for iid, patch in edits.items():
            db_it = db_items.get(iid)
            if db_it is None or db_it.status != "DRAFT":
                continue
            new_title = str(patch.get("title") or "").strip()
            new_skill = str(patch.get("suggested_skill_key") or "").strip()
            if new_title and len(new_title) >= 4:
                db_it.title = new_title[:500]
            if new_skill:
                db_it.suggested_skill_key = new_skill[:32]
            for entry in items:
                if entry["item_id"] == iid:
                    entry["title"] = db_it.title
                    entry["suggested_skill_key"] = db_it.suggested_skill_key

    study_session.context = {**(study_session.context or {}), "interview_import": staging}
    study_session.updated_at = dt.datetime.now(dt.timezone.utc)
    await session.flush()
    hydrated = await hydrate_import_staging(session, workspace_id, study_session)
    return hydrated or staging
