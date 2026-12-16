"""伴学对话内存 SSE 通道、全局并发槽、租约过期回收、消息分词裁剪与对话分支树。"""
from __future__ import annotations
import sys
import asyncio
import json
import logging
import re
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import MAX_STUDY_TIMEOUT_SECONDS, get_settings
from app.db import SessionLocal
from app.platform.i18n.generation import generation_message, saved_language
from app.platform.i18n.core import Locale, using_language
from app.platform.i18n.core import message as localized_message
from app.models.jd import JdSource
from app.models.study_chat import StudyMessage, StudySession
from app.ai.telemetry.http_middleware import bind_correlation_context, current_correlation_id, current_trace_id, get_logger
from app.platform.errors import build_error_object, classify_llm_error
from app.ai.memory.short_term import compact_react_messages_for_retry, compact_session_memory_epoch, extract_pinned_facts_from_turns, fit_c2_messages, load_pinned_facts, load_rolling_summary
from app.ai.llm.adapter import AgentAdapter, LLMCallResult, get_llm_config, is_context_length_result
from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.platform.security.outbound import OutboundPolicyError
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.domains.study.chat.capacity import generation_event, interrupted_coach
from app.domains.study.routing_policy import (
    POLICY_VERSION,
    STREAM_CAPABILITIES,
    transient_failure,
    tutoring_intent,
    tutoring_profiles,
)


def _pkg():
    return sys.modules[__package__]

# 避免项目代码扫描吃掉整轮生成时限。
PROJECT_EVIDENCE_TIMEOUT_SECONDS = 120

GENERATION_LEASE_SECONDS = 30
GENERATION_HEARTBEAT_SECONDS = 10
STUDY_MESSAGE_ERROR_MAX_LEN = 120


def _truncate_message_error(value):
    if not isinstance(value, str):
        return value
    cleaned = value.strip()
    if len(cleaned) <= STUDY_MESSAGE_ERROR_MAX_LEN:
        return cleaned
    return cleaned[: STUDY_MESSAGE_ERROR_MAX_LEN - 1].rstrip() + "…"

# SSE 流式推送: 数据库快照轮询间隔与心跳帧周期(秒)。
STREAM_POLL_SECONDS = 0.5
STREAM_HEARTBEAT_SECONDS = 15.0
# 生成任务把 reasoning/content 增量推给同一事件循环里的 SSE 订阅者,
# 只有订阅者存在时才推送; 数据库仍是持久化与断线恢复的唯一真相。
STREAM_LIVE_PUSH_SECONDS = 0.03
_STREAM_BLOCK_FENCE = re.compile(r"(?:^|\n)```study-blocks\s*(?:\n|$)")

@dataclass
class _StreamChannel:
    listeners: set[asyncio.Event] = field(default_factory=set)
    worker_attempt: int | None = None
    latest: dict | None = None


async def shutdown_active_generations(grace_seconds: float = 5.0) -> None:
    """Drain short in-flight study_chat generations cleanly on shutdown, then interrupt stragglers."""
    pending = [t for t in list(_pkg()._ACTIVE_GENERATIONS) if not t.done()]
    if not pending:
        return
    if grace_seconds > 0:
        await asyncio.wait(pending, timeout=grace_seconds)
    for t in pending:
        if not t.done():
            t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


def execution_slots():
    if _pkg()._EXECUTION_SLOTS is None:
        _pkg()._EXECUTION_SLOTS = asyncio.Semaphore(_pkg().get_settings().study_generation_global_limit)
    return _pkg()._EXECUTION_SLOTS


def _release_channel(message_id, channel):
    if channel.worker_attempt is None and not channel.listeners:
        _pkg()._STREAMS.pop(message_id, None)


def _publish_live(message_id, snapshot):
    channel = _pkg()._STREAMS.get(message_id)
    if not channel:
        return
    previous = channel.latest
    attempt = snapshot["attempt"]
    if previous and (attempt < previous["attempt"] or (
        attempt == previous["attempt"] and previous["status"] != "generating"
    )):
        return
    if channel.worker_attempt is not None and attempt < channel.worker_attempt:
        return
    channel.latest = snapshot
    for listener in channel.listeners:
        listener.set()


def interrupt_content(row):
    """Keep the latest same-attempt draft when interrupting on the generating worker."""
    channel = _pkg()._STREAMS.get(row.id)
    latest = channel.latest if channel else None
    if (latest and latest["attempt"] == row.attempt and latest["stage"] == "generating"
            and latest["model"] == row.model and latest["content"].startswith(row.content)):
        return latest["content"]
    return row.content


def lease_deadline(at: datetime | None = None):
    """Persisted leases must use the same database clock as the generation worker."""
    return (at or datetime.now(timezone.utc)) + timedelta(seconds=_pkg().GENERATION_LEASE_SECONDS)


def expired_reply_error():
    # Recovery can expire several turns with different saved languages at once.
    return case((StudyMessage.coach["response_language"].as_string() == "en",
                 localized_message("study.error.expired", "en")),
                else_=localized_message("study.error.expired", "zh-CN"))


async def expire_generations(session, session_id=None, *, message_id=None):
    query = update(StudyMessage).where(
        StudyMessage.status == "generating", StudyMessage.expires_at <= func.now())
    if session_id is not None:
        query = query.where(StudyMessage.session_id == session_id)
    if message_id is not None:
        query = query.where(StudyMessage.id == message_id)
    return await session.execute(query.values(
        status="interrupted", error=expired_reply_error(), expires_at=None, coach=interrupted_coach("expired")))


async def recover_interrupted():
    async with _pkg().SessionLocal() as session:
        await expire_generations(session)
        await session.commit()


def render_conversation(context, messages, sources):
    return json.dumps({
        "topic": context["topic"], "target_role": context.get("target_role"),
        "materials": sources, "turns": [
            {"id": row.id, "speaker": row.role, "text": row.content[:8000]} for row in messages
        ],
    }, ensure_ascii=False)


def _messages_tokens(
    messages: list[dict],
    *,
    tools=None,
    provider: str | None = None,
    model: str | None = None,
) -> int:
    return DEFAULT_TOKEN_COUNTER.count_messages(messages, tools=tools, provider=provider, model=model).tokens


def fit_messages(
    data,
    question,
    instruction,
    capacity,
    *,
    tools=None,
    language: Locale = "zh-CN",
    provider: str | None = None,
    model: str | None = None,
    shrink_ratio: float | None = None,
    target_prompt_limit: int | None = None,
) -> list[dict]:
    """Keep Pinned Facts intact, compact older history via Rolling Summary, and fit C3 prefix cache layout."""
    tail = f"{generation_message('study_chat.current_turn', language)}\n{question}"
    material = dict(data)
    stable_session_memory = material.pop("session_memory", None)
    system_content = instruction
    if stable_session_memory:
        from app.ai.harness.context.untrusted_envelope import source_json

        normalized_mem = (
            sorted(
                stable_session_memory,
                key=lambda item: (str(item.get("id", "")) if isinstance(item, dict) else str(item)),
            )
            if isinstance(stable_session_memory, list)
            else stable_session_memory
        )
        stable_block = (
            "[Verified Global Core Memory — Honor Standing Communication Rules & User Identity; "
            "Career/Role/Schedule Background Is Optional Context Only and MUST Yield Whenever "
            "the User's Current Query Is in Another Domain or Explicitly Overrides It]\n"
            f"<session_memory>\n{source_json(normalized_mem, sort_keys=True)}\n</session_memory>"
        )
        if "\n\n" in system_content:
            head, sep, tail_lang = system_content.rpartition("\n\n")
            system_content = f"{head}\n{stable_block}{sep}{tail_lang}"
        else:
            system_content = f"{system_content}\n{stable_block}"
    inst_tokens = DEFAULT_TOKEN_COUNTER.count_text(system_content, provider=provider, model=model).tokens
    tools_tokens = _messages_tokens([], tools=tools, provider=provider, model=model) if tools else 0
    return fit_c2_messages(
        material,
        question,
        system_content,
        capacity,
        tools=tools,
        language=language,
        provider=provider,
        model=model,
        token_counter=_messages_tokens,
        inst_tokens=inst_tokens,
        tools_tokens=tools_tokens,
        tail=tail,
        shrink_ratio=shrink_ratio,
        target_prompt_limit=target_prompt_limit,
    )


def teaching_action(action, question):
    from app.ai.harness.routing import teaching_action_shared

    return teaching_action_shared(action, question)


async def publish(message_id, attempt, **values):
    stage = (values.get("coach") or {}).get("trace", {}).get("stage")
    terminal = values.get("status") in {"completed", "failed", "interrupted"}
    notify = terminal or "model" in values or stage in {
        "repairing", "escalating", "extracting_questions",
    } or (isinstance(stage, str) and stage.startswith("parsing_"))
    if "error" in values and isinstance(values["error"], str):
        values["error"] = _truncate_message_error(values["error"])
    if terminal and "coach" in values:
        values["coach"] = func.jsonb_set(
            literal(values["coach"], type_=JSONB),
            array(["trace", "terminal_write_at"]),
            func.to_jsonb(func.statement_timestamp()),
        )
    statement = update(StudyMessage).where(
        StudyMessage.id == message_id, StudyMessage.attempt == attempt,
        StudyMessage.status == "generating", StudyMessage.expires_at > func.now(),
    ).values(**values)
    if notify:
        statement = statement.returning(StudyMessage.id, StudyMessage.status, StudyMessage.content,
                                        StudyMessage.model, StudyMessage.attempt, StudyMessage.error)
    async with _pkg().SessionLocal() as session:
        result = await session.execute(statement)
        row = result.one_or_none() if notify else None
        saved = row is not None if notify else bool(result.rowcount)
        await session.commit()
    if row is not None:
        _publish_live(message_id, {**row._mapping, "stage": stage or row.status, "reasoning": None})
    return saved


async def branch_history(session, reply):
    """Follow saved edges in a single SQL query (zero N+1 SELECTs). Legacy rows walk linear ancestry."""
    rows = (
        await session.scalars(
            select(StudyMessage)
            .where(
                StudyMessage.session_id == reply.session_id,
                StudyMessage.project_id.is_not_distinct_from(reply.project_id),
                StudyMessage.status == "completed",
                StudyMessage.id < reply.id,
            )
            .order_by(StudyMessage.id.desc())
            .limit(160)
        )
    ).all()
    if not rows:
        return []
    by_id = {m.id: m for m in rows}
    ordered_desc = list(rows)
    previous = reply
    history: list[StudyMessage] = []
    for _ in range(80):
        meta = previous.coach or {}
        if "parent_message_id" in meta:
            parent_id = meta["parent_message_id"]
            if not parent_id:
                break
            nxt = by_id.get(parent_id)
            if nxt is None or nxt.id >= previous.id:
                break
        else:
            nxt = next((m for m in ordered_desc if m.id < previous.id), None)
            if nxt is None:
                break
        history.append(nxt)
        previous = nxt
    return history
