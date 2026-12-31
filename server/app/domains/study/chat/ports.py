"""Study Chat 端口适配层：集中承载 ORM 会话/消息读写，隔离 `app.ai.*` 的 Zero-ORM 内核。"""
from __future__ import annotations

import sys
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB, array

from app.ai.llm.billing import BillingScope
from app.ai.memory.long_term import consolidate_turn_memories
from app.domains.study.chat.auto_recall_port import SqlAlchemyAutoRecallStore
from app.models.study_chat import StudyMessage, StudySession
from app.platform.i18n.core import Locale


def _pkg() -> Any:
    return sys.modules[__package__]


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
            backfilled = int((getattr(mem_session, "info", None) or {}).pop("memory_embeddings_backfilled", 0))
            if new_events or mem_session.dirty or backfilled > 0:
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


def build_study_context_hooks(
    *,
    render_conversation_fn: Callable[..., str] | None = None,
    workspace_id: int | None = None,
) -> Any:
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
    from app.domains.study.voice.companion import (
        append_voice_companion_prefix_parts,
        append_voice_companion_turn_directives,
    )

    def _append_prefix_parts(prefix_parts: list[str], turn: dict[str, Any], context: dict[str, Any], language: str) -> None:
        append_twin_prefix_parts(prefix_parts, turn, context, language)
        append_voice_companion_prefix_parts(prefix_parts, turn, context, language)

    def _append_turn_directives(turn_directives: dict[str, Any], turn: dict[str, Any], context: dict[str, Any]) -> None:
        append_twin_turn_directives(turn_directives, turn, context)
        append_voice_companion_turn_directives(turn_directives, turn, context)
        upd = turn.get("recent_authored_updates")
        if isinstance(upd, dict):
            lines: list[str] = [
                "[Mid-session Authored Updates (effective immediately without mutating frozen session prefix)]"
            ]
            if upd.get("agent_md_updated"):
                body = str(upd.get("agent_md") or "").strip()
                lines.append(
                    f"Updated workspace agent.md (supersedes earlier pinned instructions):\n{body or '(cleared)'}"
                )
            new_skills = upd.get("new_skills")
            if isinstance(new_skills, list) and new_skills:
                sk_str = "; ".join(f"{s['command']} ({s['description']})" for s in new_skills if isinstance(s, dict))
                lines.append(f"Newly approved workspace skills (callable via `load_skill`): {sk_str}")
            if upd.get("pack_overlay_updated") and upd.get("pack_overlay_notice"):
                lines.append(str(upd["pack_overlay_notice"]).strip())
            turn_directives["recent_authored_updates"] = "\n".join(lines)

    def _build_multi_skill_directive_ws(
        skill_ids: Any,
        skill_params_map: Any = None,
        legacy_params: Any = None,
        locale: str = "zh-CN",
        *,
        pack_id: str | None = None,
    ) -> str:
        return build_multi_skill_directive(
            skill_ids,
            skill_params_map,
            legacy_params,
            locale,
            pack_id=pack_id,
            workspace_id=workspace_id,
        )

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
        append_twin_prefix_parts_fn=_append_prefix_parts,
        append_twin_turn_directives_fn=_append_turn_directives,
        apply_device_status_context_fn=apply_device_status_context,
        build_multi_skill_directive_fn=_build_multi_skill_directive_ws,
        build_grill_turn_directive_fn=build_grill_turn_directive,
        tutoring_intent_fn=tutoring_intent,
        policy_version=POLICY_VERSION,
        stream_capabilities=STREAM_CAPABILITIES,
    )


def _compact_skill_index_prompt(
    language: Locale, *, pack_id: str | None = None, workspace_id: int | None = None,
) -> str:
    """Return compact Study skill index (command + short description only, never full bodies)."""
    from app.ai.harness.context import compact_skill_index_prompt
    from app.domains.authoring.plugin import overlay_workspace_skills
    from app.domains.study.builtin_skills import SKILL_SPECS, get_skill_spec

    return compact_skill_index_prompt(
        language,
        pack_id=pack_id,
        workspace_id=workspace_id,
        overlay_skills_fn=overlay_workspace_skills,
        builtin_skill_lookup_fn=get_skill_spec,
        fallback_specs=SKILL_SPECS,
    )


def _compose_request(turn: dict[str, Any], trace: dict[str, Any], language: Locale) -> None:
    """Assemble byte-stable session system prefix + dynamic per-turn `request_data['turn_directives']`."""
    from app.ai.harness.context import compose_context_request

    render_fn = getattr(_pkg(), "render_conversation", None)
    row = turn.get("row")
    ws_id = getattr(row, "workspace_id", None) if row is not None else turn.get("workspace_id")
    compose_context_request(
        turn,
        trace,
        language,
        hooks=build_study_context_hooks(render_conversation_fn=render_fn, workspace_id=ws_id),
    )
    if turn.get("is_voice_companion") and turn.get("action") != "diagram":
        td = (turn.get("request_data") or {}).get("turn_directives")
        if isinstance(td, dict):
            td.pop("proactive_diagram", None)
        turn["proactive_diagram"] = False
        trace["diagram_intent"] = None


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


async def _persist_study_chat_otel_trace(turn: dict | None, trace: dict, *, status: str) -> None:
    """Persist Study Chat OpenTelemetry span tree and trajectory via `StudyTraceSinkPort`."""
    from app.ai.harness.loop import persist_study_chat_trajectory_safe
    from app.ai.rag.context_cache import enrich_rag_lineage_for_trace
    from app.ai.telemetry import persist_chat_otel_trace

    await persist_chat_otel_trace(
        turn,
        trace,
        status=status,
        trace_sink=StudyTraceSinkPort(_pkg()),
        enrich_rag_lineage_fn=enrich_rag_lineage_for_trace,
        persist_trajectory_fn=persist_study_chat_trajectory_safe,
    )


def assemble_study_blocks_and_prose(**kwargs: Any) -> Any:
    """Inject Study card validation and provenance sanitization into visual block assembly."""
    from app.ai.harness.tools import assemble_study_blocks_and_prose as core_assemble
    from app.domains.study.coach_contract import validate_coach_retake_card
    from app.domains.study.source_verification import sanitize_block_code_provenance

    kwargs.setdefault("validate_retake_card_fn", validate_coach_retake_card)
    kwargs.setdefault("sanitize_block_provenance_fn", sanitize_block_code_provenance)
    return core_assemble(**kwargs)


class StudyTurnRuntimePorts:
    """Implements `TurnRuntimePorts` via `domains.study.chat` package hooks (`_pkg()`)."""

    def __init__(self, pkg: Any) -> None:
        self._pkg = pkg

    def create_llm_adapter(self) -> Any:
        return self._pkg.AgentAdapter()

    async def resolve_llm_config(self, turn: dict[str, Any], deadline: float) -> dict[str, Any]:
        return await self._pkg.resolve_turn_llm_config(self._pkg, turn, deadline)

    async def resolve_runtime_prefs(self, settings: Any, turn: dict[str, Any] | None = None) -> dict[str, Any]:
        from app.domains.study.chat.turn_model_config import resolve_turn_runtime_prefs

        return await resolve_turn_runtime_prefs(self._pkg, turn or {}, settings)

    async def is_turn_lease_active(self, *, message_id: int, attempt: int) -> bool:
        session_factory = getattr(self._pkg, "SessionLocal", None)
        if session_factory is None:
            from app.db import SessionLocal as session_factory
        async with session_factory() as checking:
            active = await checking.scalar(
                select(StudyMessage.id).where(
                    StudyMessage.id == message_id,
                    StudyMessage.status == "generating",
                    StudyMessage.attempt == attempt,
                    StudyMessage.expires_at > func.now(),
                )
            )
        return bool(active)

    def publish_live_snapshot(self, message_id: int, snapshot: dict[str, Any]) -> None:
        self._pkg._publish_live(message_id, snapshot)

    def publish_live_delta(
        self,
        message_id: int,
        attempt: int,
        event: dict[str, Any],
        *,
        latest_state: dict[str, Any] | Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        fn = getattr(self._pkg, "_publish_delta", None)
        if callable(fn):
            fn(message_id, attempt, event, latest_state=latest_state)
        elif callable(latest_state):
            resolved = latest_state()
            if isinstance(resolved, dict):
                self._pkg._publish_live(message_id, resolved)
        elif isinstance(latest_state, dict):
            self._pkg._publish_live(message_id, latest_state)

    def has_active_stream(self, message_id: int) -> bool:
        streams = getattr(self._pkg, "_STREAMS", None)
        return isinstance(streams, dict) and message_id in streams

    def latest_live_snapshot(self, message_id: int) -> dict[str, Any] | None:
        streams = getattr(self._pkg, "_STREAMS", None)
        channel = streams.get(message_id) if isinstance(streams, dict) else None
        latest = getattr(channel, "latest", None) if channel is not None else None
        return dict(latest) if isinstance(latest, dict) else None

    def stream_poll_interval(self) -> float:
        return float(getattr(self._pkg, "STREAM_POLL_SECONDS", 0.5))

    def build_tool_session_factory(self) -> Any:
        return getattr(self._pkg, "SessionLocal", None)

    def make_cancel_check(self, *, message_id: int, attempt: int) -> Any:
        from app.ai.harness.loop import make_db_turn_cancel_check

        return make_db_turn_cancel_check(
            getattr(self._pkg, "SessionLocal", None),
            message_id=message_id,
            attempt=attempt,
        )

    def get_checkpoint_store(self) -> Any:
        sf = getattr(self._pkg, "SessionLocal", None)
        if sf is None:
            return None
        from app.domains.study.chat.checkpoint_store import PgCheckpointStore

        return PgCheckpointStore(sf)


def build_study_turn_hooks(
    *,
    tutoring_profiles_fn: Callable[..., Any] | None = None,
    fit_messages_fn: Callable[..., Any] | None = None,
    messages_tokens_fn: Callable[..., int] | None = None,
    resolve_turn_tool_gating_fn: Callable[..., Any] | None = None,
    run_stream_attempt_fn: Callable[..., Any] | None = None,
    execute_react_turn_fn: Callable[..., Any] | None = None,
) -> Any:
    """Build `TurnDomainHooks` wiring Study-domain policies into `ai/harness/loop.run_turn`."""
    from app.ai.harness.context import resolve_turn_tool_gating
    from app.ai.harness.loop import TurnDomainHooks
    from app.domains.study.blocks import TEXT_ONLY, extract_blocks, teaching_diagram_fallback
    from app.domains.study.chat.channels import STREAM_LIVE_PUSH_SECONDS, _messages_tokens, fit_messages
    from app.domains.study.chat.turn_model_config import attempt_deadline
    from app.domains.study.coach_contract import record_persisted_auto_retake_card, validate_coach_retake_card
    from app.domains.study.routing_policy import transient_failure, tutoring_profiles
    from app.domains.study.source_verification import sanitize_block_code_provenance
    from app.domains.study.teaching_tools import MAX_VISUAL_BLOCKS

    return TurnDomainHooks(
        tutoring_profiles_fn=tutoring_profiles_fn or tutoring_profiles,
        transient_failure_fn=transient_failure,
        text_only_pattern=TEXT_ONLY,
        extract_blocks_fn=extract_blocks,
        teaching_diagram_fallback_fn=teaching_diagram_fallback,
        max_visual_blocks=MAX_VISUAL_BLOCKS,
        validate_retake_card_fn=validate_coach_retake_card,
        sanitize_block_provenance_fn=sanitize_block_code_provenance,
        record_auto_retake_fn=record_persisted_auto_retake_card,
        fit_messages_fn=fit_messages_fn or fit_messages,
        messages_tokens_fn=messages_tokens_fn or _messages_tokens,
        attempt_deadline_fn=attempt_deadline,
        resolve_turn_tool_gating_fn=resolve_turn_tool_gating_fn or resolve_turn_tool_gating,
        run_stream_attempt_fn=run_stream_attempt_fn,
        execute_react_turn_fn=execute_react_turn_fn,
        live_push_interval_seconds=STREAM_LIVE_PUSH_SECONDS,
    )


__all__ = [
    "SqlAlchemyAutoRecallStore",
    "StudySessionMemoryStore",
    "StudyTraceSinkPort",
    "StudyTurnRuntimePorts",
    "_compact_skill_index_prompt",
    "_compose_request",
    "_persist_study_chat_otel_trace",
    "apply_prefix_pins_to_session",
    "assemble_study_blocks_and_prose",
    "build_study_context_hooks",
    "build_study_turn_hooks",
    "resolve_fast_post_turn_cfg",
]
