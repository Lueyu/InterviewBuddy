"""Study Chat 端口适配层：集中承载 ORM 会话/消息读写，隔离 `app.ai.*` 的 Zero-ORM 内核。"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, array

from app.ai.llm.billing import BillingScope
from app.ai.memory.long_term import consolidate_turn_memories
from app.models.study_chat import StudyMessage, StudySession


async def apply_prefix_pins_to_session(
    session: Any,
    *,
    session_id: int,
    pins: dict[str, Any],
) -> None:
    """Apply session-level byte-stable prefix pin JSONB updates on an open AsyncSession."""
    if not pins:
        return
    from sqlalchemy import text as sql_text

    await session.execute(sql_text("SET LOCAL lock_timeout = '80ms'"))
    pin_expr = func.coalesce(StudySession.context, literal({}, type_=JSONB))
    for key, val in pins.items():
        pin_expr = func.jsonb_set(pin_expr, array([str(key)]), literal(val, type_=JSONB), True)
    await session.execute(update(StudySession).where(StudySession.id == session_id).values(context=pin_expr))


class StudySessionMemoryStore:
    """`SessionMemoryStorePort` 的 Study ORM 适配器实现。"""

    def __init__(
        self,
        pkg: Any,
        *,
        notify_stream_fn: Callable[[Any], None] | None = None,
    ) -> None:
        self._pkg = pkg
        self._notify_stream_fn = notify_stream_fn

    async def persist_prefix_pins(self, *, session_id: int, pins: dict[str, Any]) -> None:
        if not pins:
            return
        async with self._pkg.SessionLocal() as pin_session:
            await apply_prefix_pins_to_session(pin_session, session_id=session_id, pins=pins)
            await pin_session.commit()

    async def load_session_context(self, *, session_id: int) -> dict[str, Any]:
        async with self._pkg.SessionLocal() as mem_session:
            ctx = await mem_session.scalar(select(StudySession.context).where(StudySession.id == session_id))
            return dict(ctx or {})

    async def save_epoch_checkpoint(self, *, session_id: int, merged_context: dict[str, Any]) -> None:
        from sqlalchemy import text as sql_text

        async with self._pkg.SessionLocal() as mem_session:
            await mem_session.execute(sql_text("SET LOCAL lock_timeout = '150ms'"))
            ctx_expr = func.coalesce(StudySession.context, literal({}, type_=JSONB))
            for key in ("context_checkpoints", "pinned_facts", "rolling_summary"):
                if key in merged_context:
                    ctx_expr = func.jsonb_set(
                        ctx_expr,
                        array([key]),
                        literal(merged_context[key], type_=JSONB),
                        True,
                    )
            await mem_session.execute(update(StudySession).where(StudySession.id == session_id).values(context=ctx_expr))
            await mem_session.commit()

    async def persist_memory_writes(
        self,
        *,
        message_id: int,
        memory_writes: list[dict[str, Any]],
        session_id: int,
        workspace_id: str,
        user_id: int | None,
    ) -> None:
        del session_id, workspace_id, user_id
        if not memory_writes:
            return
        async with self._pkg.SessionLocal() as mem_session:
            await mem_session.execute(
                update(StudyMessage)
                .where(StudyMessage.id == message_id)
                .values(
                    coach=func.jsonb_set(
                        func.coalesce(StudyMessage.coach, literal({}, type_=JSONB)),
                        array(["memory_events"]),
                        literal(memory_writes, type_=JSONB),
                        True,
                    )
                )
            )
            await mem_session.commit()
            if self._notify_stream_fn is not None:
                updated_row = await mem_session.scalar(select(StudyMessage).where(StudyMessage.id == message_id))
                if updated_row is not None:
                    self._notify_stream_fn(updated_row)

    async def run_long_term_consolidation(
        self,
        *,
        turn: dict[str, Any],
        message_id: int,
        assistant_text: str,
        llm_cfg: dict[str, Any],
    ) -> list[dict[str, Any]]:
        del message_id
        row = turn["row"]
        user_msg = turn["history"][0]
        coach = turn.get("coach") if isinstance(turn.get("coach"), dict) else {}
        existing_events = list(coach.get("memory_events") or [])
        effective_user_text = str(turn.get("_effective_user_text") or user_msg.content)
        scope = BillingScope(row.workspace_id, "memory:consolidate")
        async with self._pkg.SessionLocal() as mem_session:
            new_events = await consolidate_turn_memories(
                mem_session,
                workspace_id=row.workspace_id,
                session_id=row.id,
                user_message_id=user_msg.id,
                user_text=effective_user_text,
                assistant_text=assistant_text,
                existing_turn_events=existing_events,
                llm_adapter=self._pkg.AgentAdapter(),
                llm_config=llm_cfg,
                billing_scope=scope,
            )
            if new_events or mem_session.dirty:
                await mem_session.commit()
            return list(new_events or [])


async def resolve_fast_post_turn_cfg(pkg: Any, turn: dict[str, Any], coach: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve fast non-thinking LLM config for post-turn compaction & memory extraction."""
    is_owner_ws = bool(turn.get("is_owner_ws", True))
    cfg: dict[str, Any] | None = None
    try:
        from app.ai.llm.model_registry import resolve_effective_llm_config

        ws_id = getattr(turn["row"], "workspace_id", None)
        override_mid = coach.get("model_id") or (getattr(turn["row"], "context", None) or {}).get("active_model_id")
        resolved = await resolve_effective_llm_config(
            ws_id, slot="fast", override_model_id=override_mid, is_owner=is_owner_ws
        )
        if isinstance(resolved, dict) and resolved.get("api_key") and resolved.get("model"):
            cfg = {**resolved, "thinking": "disabled", "thinking_mode": "disabled", "enable_thinking": False}
    except Exception:
        cfg = None
    if cfg is None and is_owner_ws:
        try:
            base_cfg = await pkg.get_llm_config()
            if isinstance(base_cfg, dict) and base_cfg.get("api_key") and base_cfg.get("model"):
                cfg = {**base_cfg, "thinking": "disabled", "thinking_mode": "disabled", "enable_thinking": False}
        except Exception:
            cfg = None
    return cfg


__all__ = [
    "StudySessionMemoryStore",
    "StudyTraceSinkPort",
    "apply_prefix_pins_to_session",
    "build_study_context_hooks",
    "resolve_fast_post_turn_cfg",
]


def build_study_context_hooks(*, render_conversation_fn: Callable[..., str] | None = None) -> Any:
    """Build `ContextDomainHooks` wiring Study-domain prompt policies into `ai/harness/context`."""
    from app.ai.harness.context.assembler import ContextDomainHooks
    from app.domains.authoring.plugin import overlay_workspace_skills, resolve_workspace_authored_pack_contract
    from app.domains.study.authorized_folder import live_session_context
    from app.domains.study.blocks import TEXT_ONLY, block_prompt, wants_teaching_diagram
    from app.domains.study.builtin_skills import SKILL_SPECS, build_multi_skill_directive, get_skill_spec
    from app.domains.study.chat.channels import render_conversation
    from app.domains.study.coach_contract import (
        append_twin_prefix_parts,
        append_twin_turn_directives,
        apply_device_status_context,
    )
    from app.domains.study.grill_engine import build_grill_turn_directive
    from app.domains.study.interview_workflow import ROLE_INSTRUCTIONS, normalize_workflow
    from app.domains.study.routing_policy import POLICY_VERSION, STREAM_CAPABILITIES, tutoring_intent
    from app.domains.study.teaching_strategy import teaching_prompt

    return ContextDomainHooks(
        live_session_context_fn=live_session_context,
        render_conversation_fn=render_conversation_fn or render_conversation,
        resolve_authored_pack_fn=resolve_workspace_authored_pack_contract,
        overlay_workspace_skills_fn=overlay_workspace_skills,
        builtin_skill_lookup_fn=get_skill_spec,
        fallback_skill_specs=SKILL_SPECS,
        text_only_pattern=TEXT_ONLY,
        wants_teaching_diagram_fn=wants_teaching_diagram,
        block_prompt_fn=block_prompt,
        teaching_prompt_fn=teaching_prompt,
        role_instructions=ROLE_INSTRUCTIONS,
        normalize_workflow_fn=normalize_workflow,
        append_twin_prefix_parts_fn=append_twin_prefix_parts,
        append_twin_turn_directives_fn=append_twin_turn_directives,
        apply_device_status_context_fn=apply_device_status_context,
        build_multi_skill_directive_fn=build_multi_skill_directive,
        build_grill_turn_directive_fn=build_grill_turn_directive,
        tutoring_intent_fn=tutoring_intent,
        policy_version=POLICY_VERSION,
        stream_capabilities=STREAM_CAPABILITIES,
    )


class StudyTraceSinkPort:
    """Implements `TraceSinkPort` via `_pkg().SessionLocal` with bounded lock timeout."""

    def __init__(self, pkg: Any) -> None:
        self._pkg = pkg

    @asynccontextmanager
    async def open_session(self):
        from sqlalchemy import text as sql_text

        session_factory = getattr(self._pkg, "SessionLocal", None)
        if session_factory is None:
            from app.db import SessionLocal as session_factory
        async with session_factory() as otel_session:
            await otel_session.execute(sql_text("SET LOCAL lock_timeout = '1s'"))
            yield otel_session

    async def link_decision_trace(
        self,
        session: Any,
        *,
        decision_record_id: int,
        workspace_id: Any,
        trace_id: Any,
    ) -> None:
        from app.models import DecisionRecord

        await session.execute(
            update(DecisionRecord)
            .where(DecisionRecord.id == decision_record_id, DecisionRecord.workspace_id == workspace_id)
            .values(trace_id=trace_id)
        )
