"""伴学自由对话与严肃工作流双轨编排子包（Study Chat）。"""
import asyncio

from app.ai.llm.adapter import AgentAdapter, get_llm_config
from app.config import get_settings
from app.db import SessionLocal
from app.domains.study.chat import capacity
from app.domains.study.chat.channels import (
    GENERATION_HEARTBEAT_SECONDS,
    GENERATION_LEASE_SECONDS,
    PROJECT_EVIDENCE_TIMEOUT_SECONDS,
    STREAM_HEARTBEAT_SECONDS,
    STREAM_LIVE_POLL_SECONDS,
    STREAM_LIVE_PUSH_SECONDS,
    STREAM_POLL_SECONDS,
    _messages_tokens,
    _publish_delta,
    _publish_live,
    _release_channel,
    _StreamChannel,
    branch_history,
    execution_slots,
    expire_generations,
    expired_reply_error,
    fit_messages,
    interrupt_content,
    lease_deadline,
    publish,
    recover_interrupted,
    render_conversation,
    shutdown_active_generations,
    teaching_action,
)
from app.domains.study.chat.generation_lifecycle import _generate, _keep_generation_lease, generate_reply
from app.domains.study.chat.ports import _compose_request, _persist_study_chat_otel_trace
from app.domains.study.chat.service import (
    _execute_reply,
    expire_message_if_stale,
    message_stream,
    notify_stream,
    stream_snapshot,
)
from app.domains.study.chat.turn_loader import (
    _gather_sources,
    _load_turn,
    _readonly_gather_session,
    _resolve_turn_hybrid_routing,
)
from app.domains.study.chat.turn_memory import resolve_mock_signal_llm
from app.domains.study.chat.turn_model_config import attempt_deadline, resolve_turn_llm_config

_STREAMS: dict[int, _StreamChannel] = {}
_EXECUTION_SLOTS: asyncio.Semaphore | None = None
_WAITING_GENERATIONS = 0
_ACTIVE_GENERATIONS: set[asyncio.Task] = set()

__all__ = [
    "AgentAdapter",
    "GENERATION_HEARTBEAT_SECONDS",
    "GENERATION_LEASE_SECONDS",
    "PROJECT_EVIDENCE_TIMEOUT_SECONDS",
    "STREAM_HEARTBEAT_SECONDS",
    "STREAM_LIVE_POLL_SECONDS",
    "STREAM_LIVE_PUSH_SECONDS",
    "STREAM_POLL_SECONDS",
    "SessionLocal",
    "_ACTIVE_GENERATIONS",
    "_EXECUTION_SLOTS",
    "_STREAMS",
    "_WAITING_GENERATIONS",
    "_compose_request",
    "_execute_reply",
    "_gather_sources",
    "_generate",
    "_keep_generation_lease",
    "_load_turn",
    "_messages_tokens",
    "_persist_study_chat_otel_trace",
    "_publish_delta",
    "_publish_live",
    "_readonly_gather_session",
    "_release_channel",
    "_resolve_turn_hybrid_routing",
    "attempt_deadline",
    "resolve_mock_signal_llm",
    "resolve_turn_llm_config",
    "branch_history",
    "capacity",
    "execution_slots",
    "expire_generations",
    "expire_message_if_stale",
    "expired_reply_error",
    "fit_messages",
    "generate_reply",
    "get_llm_config",
    "get_settings",
    "interrupt_content",
    "lease_deadline",
    "message_stream",
    "notify_stream",
    "publish",
    "recover_interrupted",
    "render_conversation",
    "shutdown_active_generations",
    "stream_snapshot",
    "teaching_action",
]
