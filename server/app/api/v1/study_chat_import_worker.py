"""Background worker and intent detection for immersive in-chat interview material imports."""
import asyncio
import re
import time
from contextlib import suppress
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select

from app.api.v1.study_chat_helpers import _parent_attr
from app.db import SessionLocal
from app.domains.study.chat import generate_reply
from app.models import Workspace
from app.models.study_chat import StudyMessage, StudySession
from app.platform.i18n.core import message as localized_message

_GRILL_INTENT_RE = re.compile(r"(?<![A-Za-z])grill(?![A-Za-z])|拷打|压力追问|追问式", re.I)


def _detect_import_grill_intent(
    row: StudySession,
    active_skills: list[str],
    instruction: str,
    prior_user_texts: list[str],
) -> bool:
    if "grill" in active_skills:
        return True
    if getattr(row, "active_mode", None) == "interview":
        return True
    if _GRILL_INTENT_RE.search(instruction or ""):
        return True
    if _GRILL_INTENT_RE.search(row.title or ""):
        return True
    return any(_GRILL_INTENT_RE.search(t or "") for t in prior_user_texts[:4])


async def _process_chat_import_and_reply(
    *,
    ws_id: int,
    is_owner_ws: bool,
    session_id: int,
    user_msg_id: int,
    reply_id: int,
    attempt: int,
    raw_items: list[tuple[str, bytes]],
    pasted_text: str,
    instruction: str,
    company: str | None,
    level: str | None,
    model_id: str | None,
    grill_intent: bool,
    submitted_at: float,
    accepted_at: float,
    correlation_id: str | None,
    trace_id: str | None,
    import_mode: str = "auto",
    active_skills: list[str] | None = None,
) -> None:
    """Background pipeline: native multimodal direct chat (default) or interview question staging."""
    from app.domains.study import chat as chat_worker
    from app.domains.study import import_staging as staging_mod
    from app.domains.study.chat.multimodal_intake import (
        VisionModelRequiredError,
        prepare_direct_multimodal_turn,
        should_use_interview_extract,
    )
    from app.platform.errors import build_error_object

    session_factory = _parent_attr("SessionLocal", SessionLocal)
    gen_reply_fn = _parent_attr("generate_reply", generate_reply)

    async def _publish_stage(stage: str) -> None:
        try:
            async with session_factory() as stage_db:
                rmsg = await stage_db.scalar(select(StudyMessage).where(StudyMessage.id == reply_id))
                if rmsg is None or rmsg.status != "generating":
                    return
                coach = dict(rmsg.coach or {})
                tr = dict(coach.get("trace") or {})
                tr["stage"] = stage
                coach["trace"] = tr
            await chat_worker.publish(reply_id, attempt, coach=coach)
        except Exception:
            pass

    async def _fail_import(error_kind: str, full_err_text: str, *, status_code: int) -> None:
        short_err = full_err_text if len(full_err_text) <= 120 else (full_err_text[:119].rstrip() + "…")
        try:
            async with session_factory() as err_db:
                umsg = await err_db.scalar(select(StudyMessage).where(StudyMessage.id == user_msg_id))
                if umsg is not None and isinstance(umsg.coach, dict) and umsg.coach.get("import_pending"):
                    pending = umsg.coach.get("attachments") or []
                    umsg.coach = {
                        **umsg.coach,
                        "import_pending": False,
                        "attachments": [{**a, "mode": "failed"} for a in pending if isinstance(a, dict)],
                    }
                rmsg = await err_db.scalar(select(StudyMessage).where(StudyMessage.id == reply_id))
                coach = dict((rmsg.coach if rmsg else None) or {})
                lang = str(coach.get("response_language") or "zh-CN")
                tr = dict(coach.get("trace") or {})
                tr["stage"] = "failed"
                tr["error_kind"] = error_kind
                coach["trace"] = tr
                err_obj = build_error_object(
                    "HTTP_ERROR",
                    lang="en" if lang == "en" else "zh-CN",
                    message_override=full_err_text[:1200],
                    status=status_code,
                )
                err_obj["retryable"] = False
                if error_kind == "vision_model_required" or re.search(r"视觉|vision|模型", full_err_text, re.I):
                    err_obj["action"] = {
                        "type": "open_model_settings",
                        "label": "Configure Vision Model" if lang == "en" else "前往模型设置",
                    }
                err_obj["hint"] = (
                    "Original attachments stay available in this browser tab so you can switch to a vision-capable model and retry."
                    if error_kind == "vision_model_required" and lang == "en"
                    else "原附件仍保留在当前页面中，切换至支持视觉的模型后可直接点击重试，无需重新选择文件。"
                    if error_kind == "vision_model_required"
                    else "Uploaded files stay in memory only and are not stored on disk. Please re-attach the images/files or paste text to try again."
                    if lang == "en"
                    else "上传附件仅在内存中解析、未落盘；请重新选择图片或改用文字粘贴后发送。"
                )
                coach["error_detail"] = err_obj
                await err_db.commit()
            await chat_worker.publish(
                reply_id,
                attempt,
                status="failed",
                error=short_err,
                expires_at=None,
                coach=coach,
            )
        except Exception:
            with suppress(Exception):
                await chat_worker.publish(
                    reply_id,
                    attempt,
                    status="failed",
                    error=short_err[:120] or "附件解析失败，请重新选择图片或粘贴文本。",
                    expires_at=None,
                )

    lease_heartbeat = asyncio.create_task(
        chat_worker._keep_generation_lease(reply_id, attempt, time.monotonic() + 300.0)
    )
    try:
        try:
            parse_started_at = time.monotonic()
            await _publish_stage("parsing_attachments")
            async with session_factory() as bg_db:
                ws = await bg_db.scalar(select(Workspace).where(Workspace.id == ws_id))
                row = await bg_db.scalar(
                    select(StudySession).where(StudySession.id == session_id, StudySession.workspace_id == ws_id)
                )
                if ws is None or row is None:
                    return
                use_interview_extract = should_use_interview_extract(
                    import_mode=import_mode,
                    grill_intent=grill_intent,
                    active_skills=active_skills or [],
                    instruction=instruction,
                    pasted_text=pasted_text,
                )
                if use_interview_extract:
                    staging = await staging_mod.parse_and_stage_chat_materials(
                        bg_db,
                        ws,
                        row,
                        raw_items=raw_items,
                        pasted_text=pasted_text,
                        company=company,
                        level=level,
                        model_id=model_id,
                        is_owner=is_owner_ws,
                        on_stage=_publish_stage,
                        allow_image_context=bool(instruction.strip()) and not grill_intent,
                    )
                    import_parse_ms = round((time.monotonic() - parse_started_at) * 1000, 2)
                    image_context = staging.get("image_context")
                    direct_contexts = [image_context] if image_context else []
                    is_direct_only = bool(image_context)
                else:
                    staging = await prepare_direct_multimodal_turn(
                        bg_db,
                        ws,
                        row,
                        reply_id=reply_id,
                        attempt=attempt,
                        raw_items=raw_items,
                        pasted_text=pasted_text,
                        company=company,
                        level=level,
                        model_id=model_id,
                        is_owner=is_owner_ws,
                    )
                    import_parse_ms = round((time.monotonic() - parse_started_at) * 1000, 2)
                    image_context = None
                    direct_contexts = list(staging.get("context_attachments") or [])
                    is_direct_only = True

                q_count = len(staging.get("items") or [])
                notes = staging.get("interview_notes") or []
                notes_hint = f"（另已归类 {len(notes)} 条面试备注/元信息）" if notes else ""
                if (instruction or "").strip():
                    final_user_text = instruction.strip()
                elif not use_interview_extract:
                    final_user_text = (
                        f"我上传了图片（{staging['source_label']}），请直接查看图片内容并结合重点帮我分析。"
                        if staging.get("has_images")
                        else f"我上传了资料（{staging['source_label']}），请帮我阅读并梳理核心要点。"
                    )
                elif grill_intent:
                    final_user_text = (
                        f"我上传了面经资料（{staging['source_label']}，共识别 {q_count} 道可练面试题{notes_hint}）。"
                        "请先列出 1..N 题干清单与提取摘要，并确认我将如何开始 Grill 深度追问（如从第 1 题开问或指定题号）。"
                    )
                else:
                    final_user_text = (
                        f"我上传了面经资料（{staging['source_label']}，共识别 {q_count} 题{notes_hint}）。"
                        "请先列出 1..N 题干清单与面经要点摘要，再询问我希望如何继续（如逐题精讲第 1 题、/grill 深度追问、模拟面试或挑选入库）。"
                    )

                if row.title in {localized_message("session.new", "zh-CN"), localized_message("session.new", "en")}:
                    prefix = (
                        "图片问答"
                        if (image_context or staging.get("has_images"))
                        else "附件问答"
                        if is_direct_only
                        else ("面经拷打" if grill_intent else "面经精讲")
                    )
                    row.title = f"{prefix} · {staging['source_label']}"[:80]
                ctx = dict(row.context or {})
                ctx["topic"] = ctx.get("topic") or staging["source_label"]
                if not is_direct_only:
                    ctx["interview_import"] = {**staging, "just_imported": True}
                if model_id:
                    ctx["active_model_id"] = model_id
                row.context = ctx
                row.updated_at = datetime.now(timezone.utc)

                umsg = await bg_db.scalar(select(StudyMessage).where(StudyMessage.id == user_msg_id))
                if umsg is not None:
                    umsg.content = final_user_text[:8000]
                    umsg.coach = {
                        **(umsg.coach or {}),
                        "attachments": staging.get("attachments") or [],
                        **({"import_id": staging["import_id"]} if (not is_direct_only and staging.get("import_id")) else {}),
                        "import_parse_ms": import_parse_ms,
                        "import_pending": False,
                    }
                rmsg = await bg_db.scalar(select(StudyMessage).where(StudyMessage.id == reply_id))
                if rmsg is not None:
                    rcoach = dict(rmsg.coach or {})
                    rtrace = dict(rcoach.get("trace") or {})
                    rtrace["import_parse_ms"] = import_parse_ms
                    rtrace["document_parse"] = {
                        "import_parse_ms": import_parse_ms,
                        "duration_ms": import_parse_ms,
                        "latency_ms": import_parse_ms,
                        "parse_mode": staging.get("parse_mode"),
                        "attachments": len(staging.get("attachments") or []),
                        "questions_extracted": q_count,
                        "vision_tiles": int(staging.get("vision_tiles") or 0),
                        "parser_engine": staging.get("parse_mode") or "import",
                        "status": "OK",
                    }
                    if direct_contexts:
                        rcoach["context_attachments"] = direct_contexts
                    rcoach["import_parse_ms"] = import_parse_ms
                    rcoach["trace"] = rtrace
                    rmsg.coach = rcoach
                await bg_db.commit()
        finally:
            lease_heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await lease_heartbeat

        post_parse_at = time.monotonic()
        await _publish_stage("starting")
        await gen_reply_fn(
            reply_id,
            attempt,
            submitted_at=post_parse_at,
            accepted_at=post_parse_at,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
    except VisionModelRequiredError as exc:
        err_text = str(exc.detail or "当前模型不支持图片视觉理解，请切换视觉模型后重试。")
        await _fail_import("vision_model_required", err_text, status_code=exc.status_code)
    except HTTPException as exc:
        err_text = str(exc.detail or "附件解析失败，请检查文件格式或补充文字。")
        await _fail_import("import_parse_failed", err_text, status_code=exc.status_code)
    except Exception as exc:
        err_text = f"解析上传资料时遇到异常（{type(exc).__name__}），请重新上传或直接粘贴文本。"
        await _fail_import("import_parse_error", err_text, status_code=500)
