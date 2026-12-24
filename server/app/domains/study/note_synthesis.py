"""Direct Markdown study-note synthesis and quote normalization helpers."""
from __future__ import annotations

import asyncio
import re

from fastapi import HTTPException
from sqlalchemy import select

from app.ai.llm.adapter import AgentAdapter, extract_usage_total_tokens, prompt_messages
from app.ai.llm.billing import BillingScope
from app.domains.study.note_store import own_note
from app.models.study_chat import StudyMessage
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message

_MD_NOISE_RE = re.compile(r"[`*_~#>]+")
_PUNCT_SPACE_RE = re.compile(r"[,.:;!?()\[\]{}\"'，。：；！？（）【】“”‘’、]+")
_OUTER_MD_FENCE_RE = re.compile(r"^```(?:markdown|md)?\s*\n([\s\S]*?)\n```\s*$", re.IGNORECASE)


def extract_blocks_text(blocks: object) -> str:
    """Flatten readable text from structured teaching blocks so notes never miss card content."""
    if not isinstance(blocks, list):
        return ""
    parts: list[str] = []

    def _walk(val: object) -> None:
        if isinstance(val, str):
            s = val.strip()
            if s and len(s) >= 2:
                parts.append(s)
        elif isinstance(val, list):
            for item in val[:30]:
                _walk(item)
        elif isinstance(val, dict):
            for k, v in val.items():
                if k in {"id", "type", "kind", "basis", "sources", "anchor_metadata", "generation_mode"}:
                    continue
                _walk(v)

    _walk(blocks)
    return "\n".join(parts)


def normalize_for_match(text: str) -> str:
    cleaned = _MD_NOISE_RE.sub("", text or "")
    cleaned = _PUNCT_SPACE_RE.sub(" ", cleaned).lower()
    return " ".join(cleaned.split())


async def synthesize_session_note_draft(
    db,
    workspace_id: int,
    session_id: int,
    *,
    focus_message_id: int | None = None,
    note_id: int | None = None,
    language: Locale = "zh-CN",
    own_session_fn,
    resolve_llm_config_fn,
    generation_error_cls,
) -> dict:
    """Synthesize a concise, grounded Markdown study note draft directly from chat turns."""
    chat = await own_session_fn(db, workspace_id, session_id)
    lesson_title: str | None = None
    existing_notes_md = ""
    if note_id is not None:
        note = await own_note(db, workspace_id, note_id)
        lesson_title = note.title
        existing_notes_md = (note.personal_notes_md or "").strip()

    rows = (
        await db.scalars(
            select(StudyMessage)
            .where(StudyMessage.session_id == chat.id, StudyMessage.status == "completed")
            .order_by(StudyMessage.id.asc())
        )
    ).all()
    if not rows:
        raise HTTPException(409, localized_message("errors.this_session_has_no_complete_messages_to_organize_yet"))

    selected = rows
    if focus_message_id is not None:
        idx = next((i for i, m in enumerate(rows) if m.id == focus_message_id), None)
        if idx is None:
            raise HTTPException(404, localized_message("errors.the_saved_study_message_could_not_be_found_in"))
        start = max(0, idx - 2)
        end = min(len(rows), idx + 2)
        selected = rows[start:end]

    transcript_parts: list[str] = []
    char_budget = 28000
    used_chars = 0
    for msg in reversed(selected):
        body_text = (msg.content or "").strip()
        blocks_text = extract_blocks_text((msg.coach or {}).get("blocks"))
        combined = f"{body_text}\n{blocks_text}".strip() if blocks_text else body_text
        if not combined:
            continue
        speaker = "Learner" if msg.role == "user" else "Tutor"
        focus_tag = " [FOCUS]" if focus_message_id and msg.id == focus_message_id else ""
        entry = f"### {speaker}{focus_tag}\n{combined[:6000]}"
        if used_chars + len(entry) > char_budget and transcript_parts:
            break
        transcript_parts.append(entry)
        used_chars += len(entry)
    transcript_parts.reverse()
    if not transcript_parts:
        raise HTTPException(409, localized_message("errors.this_session_has_no_complete_messages_to_organize_yet"))

    billing_scope = BillingScope(workspace_id, f"study_note_synth:{session_id}")
    cfg = await resolve_llm_config_fn(billing_scope, session=db)
    if not cfg.get("provider") or not cfg.get("api_key"):
        raise generation_error_cls(localized_message("errors.no_model_is_configured_for_this_study_tier_check"))
    cfg = {**cfg, "output_limit": 2400, "thinking": "disabled"}

    if language == "en":
        system_prompt = (
            "You are a concise engineering study-note editor. Distill the conversation below into clean Markdown notes "
            "the learner can paste directly into their personal lesson notes.\n"
            "Strict grounding rules:\n"
            "1. Only include concepts, trade-offs, examples, code details, misconceptions/corrections, and open questions "
            "that actually appeared in the conversation. Never invent facts, benchmarks, or personal project metrics.\n"
            "2. Put any unverified assumption or unresolved question under `### To Verify`.\n"
            "3. Do not certify mastery and do not attribute assistant explanations to the learner.\n"
            "4. Output clean Markdown directly (using `###` headings and crisp bullets). No preamble, no outer code fence.\n"
            "5. If existing personal notes are provided, avoid repeating points already captured unless the chat updates them."
        )
    else:
        system_prompt = (
            "你是一位克制、严谨的技术学习笔记整理助手。请把下面的精讲对话提炼为可直接写入「个人笔记」的简洁 Markdown 草稿。\n"
            "防幻觉硬约束：\n"
            "1. 只提炼本段对话中真实讨论过的核心结论、架构取舍、代码/踩坑例子、误区纠正与待确认疑问；对话未提及的内容严禁脑补，严禁替用户编造项目数据或经历。\n"
            "2. 对话里尚未证实的猜测或待排查点，单独归入 `### 待核实`。\n"
            "3. 不要替用户宣称「已掌握」，不要把助手的话说成用户自己的经历。\n"
            "4. 直接输出干净 Markdown（使用 `###` 小标题与精炼要点列表），不要加“好的，以下是笔记”等客套话，不要套外层 ```markdown 代码块。\n"
            "5. 若提供了「已有个人笔记」，避免重复照抄已有内容，只补充新增要点或明确纠正。"
        )

    user_sections = []
    if lesson_title:
        user_sections.append(f"当前课程：{lesson_title}" if language != "en" else f"Lesson: {lesson_title}")
    if existing_notes_md:
        clipped_existing = existing_notes_md[-4000:]
        user_sections.append(
            f"已有个人笔记（仅供去重参考）：\n{clipped_existing}"
            if language != "en"
            else f"Existing personal notes (dedup reference only):\n{clipped_existing}"
        )
    if focus_message_id is not None:
        user_sections.append(
            "重点围绕标记 [FOCUS] 的那条回复提炼笔记，其余对话仅作上下文。"
            if language != "en"
            else "Focus primarily on the message marked [FOCUS]; treat surrounding turns as context."
        )
    user_sections.append(
        "对话记录：\n" + "\n\n".join(transcript_parts)
        if language != "en"
        else "Conversation:\n" + "\n\n".join(transcript_parts)
    )
    user_payload = "\n\n---\n\n".join(user_sections)

    adapter = AgentAdapter()
    try:
        res = await asyncio.wait_for(
            adapter.complete(
                prompt_messages(system_prompt, user_payload),
                cfg=cfg,
                timeout=60.0,
                stream=True,
                total_timeout=75.0,
                billing_scope=billing_scope,
                session=db,
                span_name="study_note_synthesize",
            ),
            timeout=80.0,
        )
    except TimeoutError as exc:
        raise generation_error_cls(localized_message("errors.the_model_timed_out_or_returned_an_incomplete_response")) from exc

    if not res.ok:
        if res.finish_reason == "length":
            raise generation_error_cls(localized_message("note.limit"))
        err_msg = (res.error or {}).get("message") if isinstance(res.error, dict) else None
        raise generation_error_cls(err_msg or localized_message("errors.the_model_returned_incomplete_content_try_again"))

    md = (res.content or "").strip()
    fence_match = _OUTER_MD_FENCE_RE.match(md)
    if fence_match:
        md = fence_match.group(1).strip()
    if not md:
        if res.finish_reason == "length":
            raise generation_error_cls(localized_message("note.limit"))
        raise generation_error_cls(localized_message("errors.the_model_returned_incomplete_content_try_again"))

    model_name = (res.meta or {}).get("reported_model") or (res.meta or {}).get("requested_model") or cfg.get("model")
    tokens_used = extract_usage_total_tokens(res.usage)
    return {
        "markdown": md,
        "model": model_name,
        "message_count": len(selected),
        "focus_message_id": focus_message_id,
        "generation_mode": "llm",
        "tokens_used": int(tokens_used or 0),
    }
