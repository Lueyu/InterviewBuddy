"""Bank import session creation, upload, status polling, and background worker."""
from __future__ import annotations

import asyncio
import re
import sys
import time
from contextlib import suppress
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.untrusted_envelope import source_review
from app.ai.llm.billing import BillingScope
from app.ai.telemetry.tracing import add_span, emit_event, finish_trace, start_trace
from app.api.deps import get_workspace
from app.api.v1.bank_browse import _skill_map
from app.api.v1.bank_import_extract import _extract_questions, _fill_answers, _import_review, _unique_trace_code
from app.db import SessionLocal, get_session
from app.domains.bank.practice import visible_question_workspace_clause
from app.models import ImportItem, ImportSession, Question, Trace, Workspace
from app.platform.documents.text_extract import MAX_FILE_BYTES, MAX_TEXT_CHARS, extract_many_async
from app.platform.i18n.core import message as localized_message
from app.platform.runtime.input_contracts import DraftEdit, InputModel, ItemKey, PositiveId

router = APIRouter()


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.bank")
    return getattr(parent, name, default) if parent is not None else default


class StartImportReq(InputModel):
    pasted_text: str | None = Field(default=None, max_length=MAX_TEXT_CHARS)
    file_names: list[Annotated[str, Field(min_length=1, max_length=255)]] | None = Field(default=None, max_length=12)


class ApproveItemReq(InputModel):
    item_ids: list[PositiveId] | None = Field(default=None, max_length=200)  # None=全部通过
    edits: dict[ItemKey, DraftEdit] | None = Field(default=None, max_length=200)


# 后台导入任务注册表: 防止 asyncio.Task 被 GC, 结束后移除
_BG_IMPORT_TASKS: set[asyncio.Task] = set()

IMPORT_STEPS = ["解析文档", "提取实体", "技能映射", "去重", "生成草稿"]


async def shutdown_import_tasks(grace_seconds: float = 5.0) -> None:
    """Drain short in-flight interview import tasks cleanly, then cancel and wait."""
    tasks = _parent_attr("_BG_IMPORT_TASKS", _BG_IMPORT_TASKS)
    pending = [t for t in list(tasks) if not t.done()]
    if not pending:
        return
    if grace_seconds > 0:
        await asyncio.wait(pending, timeout=grace_seconds)
    for t in pending:
        if not t.done():
            t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


async def _start_import_session(
    session: AsyncSession,
    ws: Workspace,
    *,
    paste_text: str | None,
    filename: str | None,
    meta: dict,
    raw_items: list[tuple[str, bytes]],
) -> dict:
    """建 ImportSession(status=UPLOADED) → 提交 → 后台跑流水线 → 立即返回。"""
    imp = ImportSession(
        short_code=f"IM-{uuid4().hex[:24]}",
        workspace_id=ws.id,
        filename=filename,
        paste_text=(paste_text or "") or None,
        status="UPLOADED",
        meta={**meta, "progress": {"step": 0, "total": 5, "note": "已接收，排队解析中"}},
    )
    session.add(imp)
    await session.commit()

    process_fn = _parent_attr("_process_import", _process_import)
    task = asyncio.create_task(
        process_fn(
            imp.id,
            ws.id,
            raw_items=raw_items,
            paste_text=paste_text or "",
            filename=filename,
        )
    )
    tasks = _parent_attr("_BG_IMPORT_TASKS", _BG_IMPORT_TASKS)
    tasks.add(task)
    task.add_done_callback(tasks.discard)

    return {
        "id": imp.id,
        "short_code": imp.short_code,
        "status": imp.status,
        "meta": imp.meta,
        "items": [],
    }


async def _process_import(
    import_id: int,
    workspace_id: int,
    *,
    raw_items: list[tuple[str, bytes]],
    paste_text: str,
    filename: str | None,
) -> None:
    """后台导入流水线(独立 DB 会话): 解析→提取→技能映射→去重→生成草稿。

    每完成一个阶段就把 meta.progress.step 落库并 commit, 前端轮询看到的是真实进度。
    """
    session_factory = _parent_attr("SessionLocal", SessionLocal)
    clock = _parent_attr("time", time)
    session = session_factory()
    trace: Trace | None = None
    t0 = clock.perf_counter()
    try:
        # 存在性守卫：workspace 不存在时 scalar_one() 抛 NoResultFound；结果不需要
        (
            await session.execute(select(Workspace).where(Workspace.id == workspace_id))
        ).scalar_one()
        unique_code = _parent_attr("_unique_trace_code", _unique_trace_code)
        trace = await start_trace(
            session,
            workspace_id,
            "bank_import",
            "导入面经: 上传与解析",
            short_code=await unique_code(session, f"TR-IMPORT-{import_id}"),
        )

        async def advance(step: int, note: str) -> None:
            imp = (await session.execute(select(ImportSession).where(ImportSession.id == import_id))).scalar_one()
            imp.status = "PARSING"
            imp.meta = {**(imp.meta or {}), "progress": {"step": step, "total": 5, "note": note}}
            await session.commit()

        # 阶段 0: 解析文档(文件 OCR/Office 解析是最慢的一步; to_thread 避免阻塞事件循环)
        paste_text = paste_text.strip()
        text_parts = [("粘贴文本", paste_text)] if paste_text else []
        if raw_items:
            t_stage = clock.perf_counter()
            extracted = await _parent_attr("extract_many_async", extract_many_async)(raw_items)
            parse_ms = int((clock.perf_counter() - t_stage) * 1000)
            file_meta = [x.as_meta() for x in extracted.files]
            ok_names = [f.name for f in extracted.ok_files]
            text_parts.extend((f.name, f.text) for f in extracted.ok_files)
        else:
            file_meta, ok_names = [], []
        source_separator = "\n\n"
        retained_parts = []
        remaining_chars = MAX_TEXT_CHARS
        for name, text in text_parts:
            if remaining_chars <= 0:
                break
            retained_parts.append((name, text[:remaining_chars]))
            remaining_chars -= len(text[:remaining_chars]) + len(source_separator)
        text_parts = retained_parts
        source_text = source_separator.join(text for _, text in text_parts)
        imported = await session.get(ImportSession, import_id)
        imported.meta = {
            **(imported.meta or {}),
            "files": file_meta,
            "extracted_source_text": source_text,
            "source_review": source_review(text_parts),
        }
        await advance(1, f"已解析 {len(file_meta) or '文本'} · {len(source_text)} 字符")
        if not source_text.strip():
            detail = "没有可解析的内容"
            if file_meta:
                detail = "; ".join(f"{m['name']}: {m['error']}" for m in file_meta if m["error"]) or detail
            raise RuntimeError(detail)
        add_span(
            session,
            trace,
            "parse",
            parse_ms if raw_items else 5,
            detail={"chars": len(source_text), "files": len(file_meta)},
        )

        # 阶段 1: 提取题目(规则/LLM)
        t_stage = clock.perf_counter()
        candidates = []
        by_title = {}
        remaining_chars = MAX_TEXT_CHARS
        extract_fn = _parent_attr("_extract_questions", _extract_questions)
        for name, text in text_parts:
            if remaining_chars <= 0:
                break
            text = text[:remaining_chars]
            remaining_chars -= len(text) + len(source_separator)
            if not text.strip():
                continue
            for candidate in await extract_fn(text, billing_scope=BillingScope(workspace_id, f"import:{import_id}")):
                key = re.sub(r"\W+", "", candidate["title"]).casefold()
                if key in by_title:
                    names = by_title[key]["source_files"]
                    if name not in names:
                        names.append(name)
                else:
                    candidate["source_files"] = [name]
                    by_title[key] = candidate
                    candidates.append(candidate)
        candidates = candidates[:20]
        if not candidates:
            raise RuntimeError("已读取文字，但没有识别到面试题；请检查截图是否清楚，或粘贴原题。")
        extract_ms = int((clock.perf_counter() - t_stage) * 1000)
        await advance(2, f"提取到 {len(candidates)} 道候选题")
        add_span(session, trace, "extract", extract_ms, detail={"candidates": len(candidates)})

        # 阶段 2: 技能映射(映射在提取阶段已打标, 此处加载技能表并核对)
        sm = await _parent_attr("_skill_map", _skill_map)(session)
        all_questions = (
            await session.execute(
                select(Question.id, Question.title).where(
                    visible_question_workspace_clause(workspace_id),
                    Question.generation_meta["assessment_use"].as_string().is_distinct_from("PRACTICE_ONLY"),
                )
            )
        ).all()
        title_map = {t.strip().lower(): qid for qid, t in all_questions}
        unknown_skills = {c["skill_key"] for c in candidates if c["skill_key"] not in sm}
        await advance(3, f"映射到 {len(sm)} 个能力域" + (f"，{len(unknown_skills)} 个未知域回退" if unknown_skills else ""))
        add_span(session, trace, "map", 15, detail={"skills": len(sm), "fallback": len(unknown_skills)})

        # 阶段 3: 去重(与现有题库按标题比对)
        dup_map: dict[int, int | None] = {}
        n_dup = 0
        for i, c in enumerate(candidates):
            dup_id = title_map.get(c["title"].strip().lower())
            dup_map[i] = dup_id
            if dup_id:
                n_dup += 1
        await advance(4, f"发现 {n_dup} 道重复题" if n_dup else "无重复题")
        add_span(session, trace, "dedup", 20, detail={"duplicates": n_dup})

        # 阶段 4: 为缺答案的题生成详细讲解(LLM 优先, 未配置则规则模板), 再写导入项
        # 重复题直接复用原题答案, 不浪费 LLM 调用(审核时合并)
        need_answer = [
            c for i, c in enumerate(candidates)
            if not (c.get("draft_answer") or "").strip() and not dup_map[i]
        ]
        t_stage = clock.perf_counter()
        filled = await _parent_attr("_fill_answers", _fill_answers)(session, need_answer, sm, workspace_id=workspace_id)
        answer_ms = int((clock.perf_counter() - t_stage) * 1000)
        add_span(session, trace, "answer", answer_ms, detail={"generated": filled})

        n_new = 0
        for i, c in enumerate(candidates):
            item = ImportItem(
                session_id=import_id,
                title=c["title"],
                extract_confidence=c["confidence"],
                suggested_skill_key=c["skill_key"],
                draft_answer=c.get("draft_answer", ""),
                draft_rubric=c.get("rubric"),
                generation_meta={"source_files": c["source_files"], "extraction_method": c["extraction_method"]},
                is_duplicate_of=dup_map[i],
                status="DRAFT",
            )
            session.add(item)
            if not dup_map[i]:
                n_new += 1
        add_span(session, trace, "draft", 30, detail={"drafts": n_new})

        imp = (await session.execute(select(ImportSession).where(ImportSession.id == import_id))).scalar_one()
        imp.status = "REVIEW"
        imp.meta = {
            **(imp.meta or {}),
            "source": "uploads" if ok_names else "pasted",
            "chars": len(source_text),
            "files": file_meta,
            "progress": {"step": 5, "total": 5, "note": f"提取 {len(candidates)} 道题 · 待审核"},
        }
        if filename and ok_names:
            imp.filename = ", ".join(ok_names)[:255]
        await finish_trace(session, trace, "SUCCESS", int((clock.perf_counter() - t0) * 1000), 0.08)
        await emit_event(session, workspace_id, "import.review_ready", {"import_id": import_id}, "import", import_id)
        await session.commit()
    except asyncio.CancelledError:
        trace_id = trace.id if trace is not None else None
        with suppress(Exception):
            async with asyncio.timeout(1):
                await session.rollback()
        try:
            async with asyncio.timeout(2):
                async with _parent_attr("SessionLocal", SessionLocal)() as cancel_session:
                    imp = await cancel_session.scalar(
                        select(ImportSession).where(ImportSession.id == import_id)
                    )
                    if imp is not None and imp.status not in ("REVIEW", "COMPLETED", "FAILED"):
                        imp.status = "FAILED"
                        err_msg = "后台导入任务因服务停机中断，请重新发起导入"
                        imp.meta = {
                            **(imp.meta or {}),
                            "error": err_msg,
                            "progress": {"step": 0, "total": 5, "note": "已中断"},
                        }
                        if trace_id is not None:
                            reloaded_trace = await cancel_session.get(Trace, trace_id)
                            if reloaded_trace is not None:
                                await finish_trace(
                                    cancel_session,
                                    reloaded_trace,
                                    "FAILED",
                                    int((clock.perf_counter() - t0) * 1000),
                                    0.0,
                                    fail_reason="shutdown_interrupted",
                                )
                        await emit_event(
                            cancel_session,
                            workspace_id,
                            "import.failed",
                            {"import_id": import_id, "error": err_msg},
                            "import",
                            import_id,
                        )
                        await cancel_session.commit()
        except Exception:  # noqa: BLE001
            pass
        raise
    except Exception as e:  # noqa: BLE001 — 后台任务必须自己兜底, 状态可见
        await session.rollback()
        try:
            imp = (
                await session.execute(select(ImportSession).where(ImportSession.id == import_id))
            ).scalar_one()
            imp.status = "FAILED"
            imp.meta = {**(imp.meta or {}), "error": str(e)[:500], "progress": {"step": 0, "total": 5, "note": "解析失败"}}
            if trace is not None:
                await finish_trace(session, trace, "FAILED", int((clock.perf_counter() - t0) * 1000), 0.0, fail_reason=str(e)[:300])
            await emit_event(session, workspace_id, "import.failed", {"import_id": import_id, "error": str(e)[:300]}, "import", import_id)
            await session.commit()
        except Exception:  # noqa: BLE001 — 兜底失败只能记日志
            await session.rollback()
    finally:
        await session.close()


@router.post("/bank/imports")
async def start_import(
    req: StartImportReq,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """粘贴文本导入: 立即建导入会话并返回, 流水线后台执行, 前端轮询真实进度。"""
    source_text = (req.pasted_text or "").strip() or "\n".join(req.file_names or [])
    if not source_text:
        raise HTTPException(status_code=400, detail="empty import: pasted_text or file_names required")
    return await _parent_attr("_start_import_session", _start_import_session)(
        session,
        ws,
        paste_text=source_text,
        filename=(req.file_names or [None])[0],
        meta={"source": "pasted" if req.pasted_text else "files", "chars": len(source_text), "files": [], "pasted_text": source_text},
        raw_items=[],
    )


@router.post("/bank/imports/upload")
async def start_import_upload(
    files: list[UploadFile] = File(default_factory=list),
    pasted_text: str = Form(default=""),
    company: str = Form(default=""),
    level: str = Form(default=""),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """拖拽/选择文件上传(PDF / DOCX / Markdown / TXT / JPG / PNG) + 可选粘贴文本。

    立即建导入会话并返回(耗时解析在后台执行), 前端轮询 /bank/imports/{id} 获取真实进度。
    每个文件独立解析: 成功的进入流水线, 失败的把原因回给前端展示, 不影响其他文件。
    """
    raw_items: list[tuple[str, bytes]] = []
    if len(files) > 12 or len(pasted_text) > MAX_TEXT_CHARS:
        raise HTTPException(413, localized_message("errors.upload_up_to_12_files_and_paste_up_to"))
    for f in files:
        if not f or not f.filename:
            continue
        raw_items.append((f.filename, await f.read(MAX_FILE_BYTES + 1)))

    if not raw_items and not (pasted_text or "").strip():
        raise HTTPException(status_code=400, detail=localized_message("errors.select_a_file_or_paste_text_to_parse"))

    basic_meta = [
        {"name": name, "suffix": name.rsplit(".", 1)[-1].lower() if "." in name else "", "size": len(raw), "ok": True, "chars": 0}
        for name, raw in raw_items
    ]
    return await _parent_attr("_start_import_session", _start_import_session)(
        session,
        ws,
        paste_text=(pasted_text or "").strip() or None,
        filename=", ".join(name for name, _ in raw_items)[:255] or None,
        meta={
            "source": "uploads" if raw_items else "pasted",
            "files": basic_meta,
            "company": company or None,
            "level": level or None,
            "pasted_text": (pasted_text or "").strip() or None,
        },
        raw_items=raw_items,
    )


@router.get("/bank/imports/pending")
async def pending_imports(
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """待审核导入(REVIEW 状态会话)。注意: 必须先于 /bank/imports/{import_id} 注册。"""
    sessions = (
        await session.execute(
            select(ImportSession)
            .where(ImportSession.workspace_id == ws.id, ImportSession.status == "REVIEW")
            .order_by(ImportSession.id.desc())
        )
    ).scalars().all()
    import_review = _parent_attr("_import_review", _import_review)
    result = []
    for s in sessions:
        result.append(await import_review(session, ws, s.id))
    return {"imports": result}


@router.get("/bank/imports/{import_id}")
async def import_status(
    import_id: int,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """导入会话状态/进度轮询: status=UPLOADED|PARSING|REVIEW|FAILED; REVIEW 时返回完整 items。"""
    return await _parent_attr("_import_review", _import_review)(session, ws, import_id)
