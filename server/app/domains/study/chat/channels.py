"""伴学对话内存 SSE 通道、全局并发槽、租约过期回收、消息分词裁剪与对话分支树。"""
from __future__ import annotations
import sys
import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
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
from app.ai.harness.context import fit_context_messages, messages_tokens, render_conversation_json
from app.ai.llm.adapter import AgentAdapter, LLMCallResult, get_llm_config, is_context_length_result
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

GENERATION_LEASE_SECONDS = 120
GENERATION_HEARTBEAT_SECONDS = 30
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
# 同进程活流期间中断/终态已通过内存通道即时唤醒，拉宽 DB 兜底轮询以减少 2C2G ECS 抖动。
STREAM_LIVE_POLL_SECONDS = 5.0
STREAM_HEARTBEAT_SECONDS = 15.0
# 生成任务把 reasoning/content 增量推给同一事件循环里的 SSE 订阅者,
# 只有订阅者存在时才推送; 数据库仍是持久化与断线恢复的唯一真相。
STREAM_LIVE_PUSH_SECONDS = 0.03
_STREAM_BLOCK_FENCE = re.compile(r"(?:^|\n)```study-blocks\s*(?:\n|$)")

STREAM_MAX_EVENT_BUFFER = 512

@dataclass
class _StreamChannel:
    listeners: set[asyncio.Event] = field(default_factory=set)
    worker_attempt: int | None = None
    _latest: dict | None = field(default=None, init=False, repr=False)
    _latest_meta: tuple[int, int, str, int] | None = field(default=None, init=False, repr=False)
    _latest_factory: Callable[[], dict] | None = field(default=None, init=False, repr=False)
    seq: int = 0
    events: list[dict] = field(default_factory=list)
    events_attempt: int | None = None

    @property
    def latest_attempt(self) -> int | None:
        return self._latest_meta[1] if self._latest_meta is not None else None

    @property
    def latest(self) -> dict | None:
        if self._latest is None and self._latest_factory is not None and self._latest_meta is not None:
            msg_id, att, _st, seq = self._latest_meta
            built = self._latest_factory()
            if isinstance(built, dict):
                self._latest = {**built, "id": msg_id, "attempt": att, "seq": seq}
                self._latest_meta = (msg_id, att, str(built.get("status") or "generating"), seq)
        return self._latest

    @latest.setter
    def latest(self, value: dict | None) -> None:
        self._latest = value
        self._latest_factory = None
        if isinstance(value, dict):
            self._latest_meta = (
                int(value.get("id") or 0),
                int(value.get("attempt") or 0),
                str(value.get("status") or "generating"),
                int(value.get("seq") or 0),
            )
        else:
            self._latest_meta = None

    def set_lazy_latest(self, msg_id: int, attempt: int, seq: int, factory: Callable[[], dict]) -> None:
        self._latest = None
        self._latest_factory = factory
        self._latest_meta = (msg_id, attempt, "generating", seq)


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


def _append_channel_event(channel: _StreamChannel, attempt: int, event: dict) -> dict:
    if channel.events_attempt != attempt:
        channel.events.clear()
        channel.events_attempt = attempt
    channel.seq += 1
    stamped = {**event, "seq": channel.seq}
    channel.events.append(stamped)
    if len(channel.events) > STREAM_MAX_EVENT_BUFFER:
        del channel.events[: len(channel.events) - STREAM_MAX_EVENT_BUFFER]
    return stamped


def _publish_live(message_id, snapshot):
    channel = _pkg()._STREAMS.get(message_id)
    if not channel:
        return
    prev_meta = channel._latest_meta
    attempt = snapshot["attempt"]
    if prev_meta and (attempt < prev_meta[1] or (
        attempt == prev_meta[1] and prev_meta[2] != "generating"
    )):
        return
    if channel.worker_attempt is not None and attempt < channel.worker_attempt:
        return
    ev_type = "done" if snapshot.get("status") != "generating" else "snapshot"
    stamped = _append_channel_event(channel, attempt, {**snapshot, "type": ev_type})
    channel.latest = stamped
    for listener in channel.listeners:
        listener.set()


def _publish_delta(message_id, attempt, event, *, latest_state=None):
    channel = _pkg()._STREAMS.get(message_id)
    if not channel:
        return
    prev_meta = channel._latest_meta
    if prev_meta and (attempt < prev_meta[1] or (
        attempt == prev_meta[1] and prev_meta[2] != "generating"
    )):
        return
    if channel.worker_attempt is not None and attempt < channel.worker_attempt:
        return
    stamped = _append_channel_event(channel, attempt, {**event, "id": message_id, "attempt": attempt})
    if callable(latest_state):
        channel.set_lazy_latest(message_id, attempt, stamped["seq"], latest_state)
    elif isinstance(latest_state, dict):
        channel.latest = {**latest_state, "id": message_id, "attempt": attempt, "seq": stamped["seq"]}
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
    return render_conversation_json(context, messages, sources)


def _messages_tokens(
    messages: list[dict],
    *,
    tools=None,
    provider: str | None = None,
    model: str | None = None,
) -> int:
    return messages_tokens(messages, tools=tools, provider=provider, model=model)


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
    return fit_context_messages(
        data,
        question,
        instruction,
        capacity,
        tools=tools,
        language=language,
        provider=provider,
        model=model,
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
    raw_coach = values.get("coach") if isinstance(values.get("coach"), dict) else None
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
        live_payload = {**row._mapping, "stage": stage or row.status, "reasoning": None}
        if isinstance(raw_coach, dict):
            if raw_coach.get("parts"):
                live_payload["parts"] = raw_coach["parts"]
            elif stage in {"queued", "escalating", "repairing"}:
                live_payload["parts"] = []
            if "blocks" in raw_coach:
                live_payload["blocks"] = list(raw_coach.get("blocks") or [])
            elif terminal or stage in {"queued", "escalating", "repairing"}:
                live_payload["blocks"] = []
            if raw_coach.get("parts_meta"):
                live_payload["parts_meta"] = raw_coach["parts_meta"]
            if raw_coach.get("process_timeline"):
                live_payload["process_timeline"] = raw_coach["process_timeline"]
            if raw_coach.get("process_meta"):
                live_payload["process_meta"] = raw_coach["process_meta"]
        elif stage in {"queued", "escalating", "repairing"}:
            live_payload["parts"] = []
            live_payload["blocks"] = []
        _publish_live(message_id, live_payload)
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


def _coalesce_delta_events(events: list[dict]) -> list[dict]:
    """Merge adjacent `part_delta` events for the same `part_id` queued during a busy loop tick."""
    out: list[dict] = []
    for ev in events:
        if (
            out
            and ev.get("type") == "part_delta"
            and out[-1].get("type") == "part_delta"
            and ev.get("part_id") == out[-1].get("part_id")
            and ev.get("attempt") == out[-1].get("attempt")
        ):
            merged = dict(out[-1])
            merged["delta"] = str(merged.get("delta") or "") + str(ev.get("delta") or "")
            merged["seq"] = ev["seq"]
            if "elapsed_ms" in ev:
                merged["elapsed_ms"] = ev["elapsed_ms"]
            if ev.get("title"):
                merged["title"] = ev["title"]
            out[-1] = merged
        else:
            out.append(ev)
    return out
