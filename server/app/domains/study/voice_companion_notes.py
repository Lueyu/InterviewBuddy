"""Voice Companion post-session study note synthesis (de-spokenized, interview-grounded, zero SRS/memory side effects)."""
from __future__ import annotations

import asyncio
import json
import re
from contextvars import Context
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner
from app.domains.study.note_store import create_note, own_note, utcnow
from app.models.study_chat import StudyMessage, StudySession
from app.models.study_notes import StudyNote, StudyNoteVersion
from app.platform.i18n.core import Locale
from app.platform.security.outbound import OutboundPolicyError

_WS_PUNCT_RE = re.compile(r"[\s，。！？、；：“”‘’\"'（）()【】\[\]`*_~—\-·,.!?;:/\\]+")
_MAX_SNAPSHOT_CHARS = 120_000
_MAX_SAVED_RECEIPTS = 16

VOICE_NOTE_SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("concept", "核心概念精炼", "Core Concepts"),
    ("project_interview", "结合我的项目 · 面试表达要点", "Project-Grounded Interview Angles"),
    ("blindspot", "本次暴露的盲区与追问风险", "Blindspots & Follow-Up Risks"),
    ("open_question", "待查证 / 下次继续展开", "Open Questions"),
)

VOICE_NOTE_SYSTEM_ZH = """你是资深 AI 工程架构面试导师。请将下面这段「手机床头语音伴学」的多轮对话整理成一份清晰、克制、可直接用于次日复习与面试准备的结构化学习笔记。

严格纪律：
1. **去口语化**：洗掉语音识别带来的口头禅（“嗯”“呃”“那个”“就是说”）、重复停顿与轻微错别字，还原为精准、干练的书面技术表达，同时绝不曲解原意。
2. **仅依据真实对话内容**：所有结论、项目架构细节、取舍与指标必须真实出自本场对话记录；严禁编造对话中未出现的数据、代码细节或个人主导权。
3. **尊重打断进度**：如果某条助手回复带有 `heard_up_to` 字段，表示学员在听到该句时打断了后续播报，优先提炼学员实际听过并展开讨论的核心要点。
4. **分类聚焦求职面试**：
   - `concept`：洗净口语后的核心原理、机制与边界条件；
   - `project_interview`：深度结合学员真实项目的面试表达骨架、架构权衡与可复述亮点；
   - `blindspot`：本场对话中暴露出的理解模糊点、容易被面试官追问打穿的风险；
   - `open_question`：对话未展开完或需次日翻代码/文档查证的问题。
5. **可追溯引用**：每条要点至少附带 1 条 `citations`，其 `message_id` 必须来自对话记录，且 `quote` 尽量摘录对应消息中的真实关键短句。

输出严格 JSON：
{
  "title": "<简洁明确的笔记标题，10-40字>",
  "points": [
    {
      "kind": "concept | project_interview | blindspot | open_question",
      "text": "<精炼清晰的单条书面要点，可含简明要点句>",
      "citations": [{"message_id": 123, "quote": "<原消息关键句>"}]
    }
  ]
}"""

VOICE_NOTE_SYSTEM_EN = """You are a senior AI engineering interview mentor. Distill this mobile bedside voice learning conversation into a clean, concise, interview-ready study note.

Rules:
1. **De-spokenize cleanly**: Remove ASR filler words, hesitations, and repetition while preserving exact technical meaning.
2. **Strict grounding**: Only include concepts, project architectures, trade-offs, and metrics actually discussed in the transcript; never fabricate metrics, ownership, or code details.
3. **Respect interruptions**: When an assistant message includes `heard_up_to`, prioritize the portion the learner actually heard and discussed.
4. **Categories**: `concept` (distilled principles & boundaries), `project_interview` (project-grounded interview framing & trade-offs), `blindspot` (gaps & follow-up risks surfaced), `open_question` (items to verify later).
5. **Traceable citations**: Attach at least one valid `message_id` from the transcript per point.

Return strict JSON matching:
{"title": "<concise title>", "points": [{"kind": "concept|project_interview|blindspot|open_question", "text": "<clean written point>", "citations": [{"message_id": 123, "quote": "<excerpt>"}]}]}"""


class VoiceCompanionNoteError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class VoiceNoteCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: int
    quote: str = Field(default="", max_length=2000)


class VoiceCompanionNotePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["concept", "project_interview", "blindspot", "open_question"]
    text: str = Field(min_length=1, max_length=4000)
    citations: list[VoiceNoteCitation] = Field(default_factory=list, max_length=6)


class VoiceCompanionNoteOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=160)
    points: list[VoiceCompanionNotePoint] = Field(min_length=1, max_length=24)


def _norm(text: str) -> str:
    return _WS_PUNCT_RE.sub("", (text or "").lower())


def build_voice_transcript_snapshot(messages: list[StudyMessage]) -> list[dict[str, Any]]:
    """Build transcript snapshot including both completed turns and non-empty interrupted voice turns."""
    heard_by_msg_id: dict[int, str] = {}
    for msg in messages:
        vc = (msg.coach or {}).get("voice_context") if isinstance(msg.coach, dict) else None
        if isinstance(vc, dict) and vc.get("interrupted_message_id") and vc.get("spoken_up_to"):
            try:
                heard_by_msg_id[int(vc["interrupted_message_id"])] = str(vc["spoken_up_to"]).strip()[:400]
            except (TypeError, ValueError):
                pass

    snapshot: list[dict[str, Any]] = []
    for msg in messages:
        if msg.status not in ("completed", "interrupted"):
            continue
        text = (msg.content or "").strip()
        if not text:
            continue
        entry: dict[str, Any] = {
            "id": msg.id,
            "session_id": msg.session_id,
            "role": msg.role,
            "status": msg.status,
            "text": text,
            "materials": msg.sources or [],
        }
        if msg.id in heard_by_msg_id:
            entry["heard_up_to"] = heard_by_msg_id[msg.id]
        snapshot.append(entry)
    return snapshot


def render_voice_companion_note(
    output: VoiceCompanionNoteOutput,
    snapshot: list[dict[str, Any]],
    *,
    language: Locale = "zh-CN",
) -> tuple[str, list[dict[str, Any]]]:
    """Render structured LLM points into Markdown body and verified source citations."""
    by_id = {int(item["id"]): item for item in snapshot}
    norm_texts = {mid: _norm(str(item.get("text") or "")) for mid, item in by_id.items()}
    grouped: dict[str, list[str]] = {key: [] for key, _, _ in VOICE_NOTE_SECTIONS}
    sources: list[dict[str, Any]] = []
    seen_sources: set[tuple[int, str]] = set()

    for pt in output.points:
        refs: list[str] = []
        for cite in pt.citations:
            msg = by_id.get(int(cite.message_id))
            if msg is None:
                continue
            ref_tag = f"[#{msg['id']}]"
            if ref_tag not in refs:
                refs.append(ref_tag)
            raw_quote = (cite.quote or "").strip()
            norm_q = _norm(raw_quote)
            if raw_quote and norm_q and norm_q in norm_texts.get(int(msg["id"]), ""):
                dedup_key = (int(msg["id"]), norm_q[:120])
                if dedup_key not in seen_sources:
                    seen_sources.add(dedup_key)
                    sources.append(
                        {
                            "session_id": msg["session_id"],
                            "message_id": msg["id"],
                            "role": msg["role"],
                            "quote": raw_quote,
                            "materials": msg.get("materials") or [],
                        }
                    )
        suffix = f" {' '.join(refs)}" if refs else ""
        grouped[pt.kind].append(f"- {pt.text.strip()}{suffix}")

    blocks: list[str] = []
    for key, label_zh, label_en in VOICE_NOTE_SECTIONS:
        items = grouped.get(key) or []
        if not items:
            continue
        heading = label_en if language == "en" else label_zh
        blocks.append(f"## {heading}\n" + "\n".join(items))
    return "\n\n".join(blocks), sources


async def _resolve_voice_note_llm_config(db: AsyncSession, workspace_id: int, preferred_model_id: str | None) -> dict[str, Any]:
    is_owner = await resolve_workspace_is_owner(db, workspace_id)
    cfg = await resolve_effective_llm_config(
        workspace_id,
        override_model_id=preferred_model_id,
        is_owner=is_owner,
        session=db,
    )
    if not isinstance(cfg, dict) or not cfg.get("provider") or not cfg.get("api_key"):
        raise VoiceCompanionNoteError(
            "LLM_UNCONFIGURED",
            "尚未配置可用的大语言模型 Key，无法生成语音学习笔记。",
            status_code=503,
        )
    return {**cfg, "thinking": "disabled", "thinking_mode": "disabled", "enable_thinking": False, "output_limit": 6000}


async def _hydrate_receipt_payload(
    db: AsyncSession,
    receipt: dict[str, Any],
    *,
    session_id: int,
    session_status: str,
) -> dict[str, Any]:
    """Hydrate a compact idempotency receipt from persisted StudyNoteVersion rows."""
    legacy = receipt.get("payload")
    if isinstance(legacy, dict) and legacy.get("version_id") is not None:
        return dict(legacy)
    version_id = receipt.get("version_id")
    note_id = receipt.get("note_id")
    if not isinstance(version_id, int) or not isinstance(note_id, int):
        raise VoiceCompanionNoteError(
            "RECEIPT_INVALID",
            "历史笔记回执不完整，请更换请求编号重试。",
            status_code=409,
        )
    version = await db.scalar(
        select(StudyNoteVersion)
        .where(StudyNoteVersion.id == version_id, StudyNoteVersion.note_id == note_id)
        .execution_options(populate_existing=True)
    )
    if version is None:
        raise VoiceCompanionNoteError(
            "NOTE_VERSION_NOT_FOUND",
            "历史笔记版本不存在，请更换请求编号重试。",
            status_code=404,
        )
    return {
        "ok": True,
        "session_id": session_id,
        "session_status": str(receipt.get("session_status") or session_status),
        "note_id": version.note_id,
        "version_id": version.id,
        "title": version.title,
        "body": version.body,
        "sources": list(version.sources or []),
        "model": version.model or receipt.get("model"),
        "conflict": bool(version.conflict if version.conflict is not None else receipt.get("conflict", False)),
        "message_count": int(receipt.get("message_count") or len(version.coverage or [])),
        "generation_mode": "llm",
        "side_effects": {"srs_cards_created": 0, "memories_created": 0},
    }


async def finish_voice_companion_note(
    db: AsyncSession,
    workspace_id: int,
    session_id: int,
    *,
    request_id: str,
    note_id: int | None = None,
    end_session: bool = True,
    language: Locale = "zh-CN",
) -> dict[str, Any]:
    """Generate and persist a de-spokenized StudyNote for a voice companion session.

    Strict guarantees:
    - Releases DB locks before the external LLM call.
    - Idempotent by `(session_id, request_id)` without duplicate LLM calls.
    - Real LLM structured generation only (zero silent template fallback).
    - Strictly NO automatic writes to `StudyCard` (SRS) or `MemoryItem`.
    """
    # Phase 1: short lock to validate ownership, replay idempotency, and snapshot transcript.
    srow = await db.scalar(
        select(StudySession)
        .where(StudySession.id == session_id, StudySession.workspace_id == workspace_id)
        .with_for_update()
    )
    if srow is None:
        raise VoiceCompanionNoteError("SESSION_NOT_FOUND", "学习会话不存在或不属于当前工作区。", status_code=404)

    ctx = dict(srow.context or {})
    receipts = dict(ctx.get("voice_note_receipts") or {}) if isinstance(ctx.get("voice_note_receipts"), dict) else {}
    existing_receipt = receipts.get(request_id)
    if isinstance(existing_receipt, dict):
        saved_nid = existing_receipt.get("requested_note_id")
        if saved_nid != note_id:
            raise VoiceCompanionNoteError("REQUEST_ID_CONFLICT", "该请求编号已用于另一份笔记。", status_code=409)
        replayed_payload = await _hydrate_receipt_payload(db, existing_receipt, session_id=session_id, session_status=srow.status)
        await db.commit()
        return {**replayed_payload, "replayed": True}

    if note_id is not None:
        await own_note(db, workspace_id, note_id)

    messages = list(
        (
            await db.scalars(
                select(StudyMessage)
                .where(StudyMessage.session_id == session_id)
                .order_by(StudyMessage.id.asc())
            )
        ).all()
    )
    snapshot = build_voice_transcript_snapshot(messages)
    if not snapshot:
        raise VoiceCompanionNoteError(
            "EMPTY_SESSION",
            "当前语音会话还没有可整理的有效对话内容。",
            status_code=409,
        )
    if len(json.dumps(snapshot, ensure_ascii=False)) > _MAX_SNAPSHOT_CHARS:
        snapshot = snapshot[-40:]

    preferred_model_id = str(ctx.get("active_model_id") or "").strip() or None
    session_title = srow.title
    llm_cfg = await _resolve_voice_note_llm_config(db, workspace_id, preferred_model_id)
    # Release row locks and expire identity map before calling external LLM so Phase 3 reads fresh DB state.
    await db.commit()
    db.expire_all()

    # Phase 2: Real LLM structured note synthesis (no DB locks held).
    system_prompt = VOICE_NOTE_SYSTEM_EN if language == "en" else VOICE_NOTE_SYSTEM_ZH
    payload = {
        "session_title": session_title,
        "messages": [
            {
                "id": m["id"],
                "role": m["role"],
                "status": m["status"],
                "text": m["text"][:4000],
                **({"heard_up_to": m["heard_up_to"]} if m.get("heard_up_to") else {}),
            }
            for m in snapshot
        ],
    }
    adapter = AgentAdapter()
    try:
        structured = await asyncio.wait_for(
            adapter.complete_structured(
                prompt_messages(system_prompt, json.dumps(payload, ensure_ascii=False)),
                VoiceCompanionNoteOutput,
                cfg=llm_cfg,
                repair_shots=1,
                timeout=120,
                stream=True,
                total_timeout=150,
                billing_scope=BillingScope(workspace_id, f"voice_companion_note:{session_id}"),
            ),
            timeout=160,
        )
    except BudgetPolicyError as exc:
        raise VoiceCompanionNoteError("BUDGET_EXCEEDED", str(exc), status_code=402) from exc
    except OutboundPolicyError as exc:
        raise VoiceCompanionNoteError("OUTBOUND_BLOCKED", str(exc), status_code=403) from exc
    except (TimeoutError, ValidationError, ValueError) as exc:
        raise VoiceCompanionNoteError("NOTE_GENERATION_FAILED", f"语音学习笔记生成超时或格式异常：{type(exc).__name__}", status_code=502) from exc

    if not structured.ok or structured.parsed is None:
        raise VoiceCompanionNoteError(
            "NOTE_GENERATION_FAILED",
            "模型未能返回完整的结构化语音学习笔记，请重试。",
            status_code=502,
        )

    body, sources = render_voice_companion_note(structured.parsed, snapshot, language=language)
    if not body.strip():
        raise VoiceCompanionNoteError("NOTE_EMPTY", "生成的学习笔记正文为空，请重试。", status_code=502)
    title = structured.parsed.title.strip()[:160]
    model_used = str(llm_cfg.get("model") or "") or None

    # Phase 3: short atomic writeback with populate_existing=True so concurrent edits/receipts are never masked.
    db.expire_all()
    srow = await db.scalar(
        select(StudySession)
        .where(StudySession.id == session_id, StudySession.workspace_id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if srow is None:
        raise VoiceCompanionNoteError("SESSION_NOT_FOUND", "学习会话不存在。", status_code=404)

    ctx = dict(srow.context or {})
    receipts = dict(ctx.get("voice_note_receipts") or {}) if isinstance(ctx.get("voice_note_receipts"), dict) else {}
    phase3_receipt = receipts.get(request_id)
    if isinstance(phase3_receipt, dict):
        if phase3_receipt.get("requested_note_id") != note_id:
            await db.commit()
            raise VoiceCompanionNoteError("REQUEST_ID_CONFLICT", "该请求编号已用于另一份笔记。", status_code=409)
        replayed_payload = await _hydrate_receipt_payload(db, phase3_receipt, session_id=session_id, session_status=srow.status)
        await db.commit()
        return {**replayed_payload, "replayed": True}

    if note_id is not None:
        note = await db.scalar(
            select(StudyNote)
            .where(StudyNote.id == note_id, StudyNote.workspace_id == workspace_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if note is None:
            await db.commit()
            raise VoiceCompanionNoteError("NOTE_NOT_FOUND", "目标学习笔记不存在。", status_code=404)
    else:
        note = await db.scalar(
            select(StudyNote)
            .where(StudyNote.origin_session_id == session_id, StudyNote.workspace_id == workspace_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if note is None:
        note = await create_note(db, workspace_id, session_id, title)

    base = (
        await db.scalar(
            select(StudyNoteVersion)
            .where(StudyNoteVersion.id == note.current_version_id, StudyNoteVersion.note_id == note.id)
            .execution_options(populate_existing=True)
        )
        if note.current_version_id
        else None
    )
    conflict = bool(base and base.author == "USER")
    session_ids = sorted({session_id, *(base.session_ids if base else [])})
    version = StudyNoteVersion(
        note_id=note.id,
        base_version_id=note.current_version_id,
        author="MODEL",
        model=model_used,
        title=title,
        body=body,
        sources=sources,
        session_ids=session_ids,
        coverage=[int(m["id"]) for m in snapshot],
        conflict=conflict,
    )
    db.add(version)
    await db.flush()
    if not conflict:
        note.title = title
        note.current_version_id = version.id
        note.updated_at = utcnow()
    note.last_study_session_id = session_id

    if end_session and srow.status == "active":
        srow.status = "ended"

    response_payload = {
        "ok": True,
        "session_id": session_id,
        "session_status": srow.status,
        "note_id": note.id,
        "version_id": version.id,
        "title": title,
        "body": body,
        "sources": sources,
        "model": model_used,
        "conflict": conflict,
        "message_count": len(snapshot),
        "generation_mode": "llm",
        "side_effects": {"srs_cards_created": 0, "memories_created": 0},
        "replayed": False,
    }
    # Persist ONLY compact pointer metadata (never duplicate full Markdown bodies in StudySession.context)
    receipts[request_id] = {
        "requested_note_id": note_id,
        "note_id": note.id,
        "version_id": version.id,
        "session_status": srow.status,
        "model": model_used,
        "conflict": conflict,
        "message_count": len(snapshot),
    }
    if len(receipts) > _MAX_SAVED_RECEIPTS:
        for old_key in list(receipts.keys())[:-_MAX_SAVED_RECEIPTS]:
            receipts.pop(old_key, None)
    srow.context = {**ctx, "voice_note_receipts": receipts}
    saved_note_id = note.id
    await db.commit()

    if not conflict:
        try:
            from app.ai.rag.knowledge_indexer import schedule_study_note_index

            Context().run(schedule_study_note_index, workspace_id, saved_note_id)
        except Exception:
            pass
    return response_payload


__all__ = [
    "VOICE_NOTE_SECTIONS",
    "VoiceCompanionNoteError",
    "VoiceCompanionNoteOutput",
    "VoiceCompanionNotePoint",
    "VoiceNoteCitation",
    "build_voice_transcript_snapshot",
    "finish_voice_companion_note",
    "render_voice_companion_note",
]
