"""伴学回合顶层执行入口（`_execute_reply`）与客户端断线重连 SSE 消息流（`message_stream`）。"""
from __future__ import annotations
from app.domains.study.chat.channels import expire_generations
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

from app.domains.study.chat.channels import (
    STREAM_HEARTBEAT_SECONDS,
    _StreamChannel,
    _release_channel,
    expired_reply_error,
    interrupt_content,
    lease_deadline,
)
from app.domains.study.chat.orchestrator import _keep_generation_lease
from app.domains.study.chat.otel_persistence import _persist_study_chat_otel_trace
from app.domains.study.chat.prompt_composer import _compose_request
from app.domains.study.chat.turn_loader import _load_turn, _resolve_turn_hybrid_routing

def _pkg():
    return sys.modules[__package__]


def _log_study_chat_degraded(stage: str, exc: BaseException) -> None:
    get_logger("interviewbuddy.study_chat").warning(
        "study_chat.degraded",
        stage=stage,
        reason_code=type(exc).__name__,
    )


async def _maybe_record_study_chat_diagnostic(turn: dict | None, trace: dict, *, status: str, message_id: int) -> None:
    """Record 4-layer redacted SystemDiagnostic when a study_chat turn fails, hits ReAct budget, or has tool errors."""
    if not isinstance(turn, dict):
        return
    try:
        react = trace.get("agent_react") if isinstance(trace.get("agent_react"), dict) else {}
        stop_reason = react.get("stop_reason")
        steps = [s for s in (react.get("steps") or []) if isinstance(s, dict)]
        tool_errors = [s for s in steps if s.get("status") == "error"]
        is_budget_stop = bool(stop_reason and stop_reason != "completed")
        if status != "failed" and not is_budget_stop and not tool_errors:
            return
        from app.ai.telemetry.diagnostics import record_diagnostic
        from app.models.system_diagnostic import SystemDiagnostic

        calls = [c for c in (trace.get("calls") or []) if isinstance(c, dict)]
        last_call = calls[-1] if calls else {}
        latency = trace.get("latency") if isinstance(trace.get("latency"), dict) else {}
        err_code = (
            trace.get("error_kind")
            or (f"REACT_{str(stop_reason).upper()}" if is_budget_stop else None)
            or (f"TOOL_{str(tool_errors[0].get('error_code') or 'ERROR').upper()}" if tool_errors else "STUDY_CHAT_FAILED")
        )
        row = turn.get("row")
        await record_diagnostic(
            category=SystemDiagnostic.CATEGORY_STUDY_CHAT,
            outcome=SystemDiagnostic.OUTCOME_FAILED if status == "failed" else SystemDiagnostic.OUTCOME_AI_REPAIRED_PASS,
            severity="critical" if status == "failed" else "warning",
            correlation_id=trace.get("correlation_id"),
            workspace_id=getattr(row, "workspace_id", None),
            source_task_id=f"study_msg:{message_id}",
            error_code=str(err_code)[:64],
            provider=last_call.get("provider"),
            model=last_call.get("reported_model") or last_call.get("requested_model"),
            duration_ms=int(round(float(latency.get("finalizing_ms") or 0))) or None,
            ttft_ms=int(round(float(latency.get("first_visible_body_ms") or 0))) or None,
            summary={
                "session_id": getattr(row, "id", None),
                "message_id": message_id,
                "action": turn.get("action"),
                "mode": (turn.get("coach") or {}).get("mode"),
                "stop_reason": stop_reason,
                "rounds_used": react.get("rounds_used"),
                "tool_calls_executed": react.get("tool_calls_executed"),
                "tool_error_count": len(tool_errors),
                "finish_reasons": [c.get("finish_reason") for c in calls if c.get("finish_reason")],
            },
            repro_payload={
                "input": {
                    "question": str(turn.get("question") or "")[:600],
                    "action": turn.get("action"),
                    "active_mode": getattr(row, "active_mode", None),
                },
                "llm_rounds": [
                    {
                        "model": c.get("reported_model") or c.get("requested_model"),
                        "elapsed_ms": c.get("elapsed_ms"),
                        "finish_reason": c.get("finish_reason"),
                        "retry_kind": c.get("retry_kind"),
                        "outcome": c.get("outcome"),
                        "error_kind": c.get("error_kind"),
                    }
                    for c in calls[:8]
                ],
                "validation": [
                    {
                        "passed": s.get("status") != "error",
                        "tool": s.get("tool"),
                        "error_code": s.get("error_code"),
                        "truncated": s.get("truncated"),
                        "elapsed_ms": s.get("elapsed_ms"),
                    }
                    for s in steps[:12]
                ],
                "context": {
                    "hybrid_router": trace.get("hybrid_router"),
                    "rag_diagnostics": trace.get("rag_diagnostics"),
                    "error_kind": trace.get("error_kind"),
                },
            },
        )
    except Exception as exc:
        _log_study_chat_degraded("record_diagnostic", exc)


async def _enqueue_study_chat_online_eval(turn: dict | None, trace: dict, *, content: str, message_id: int) -> None:
    """Enqueue 100% async Online Judge evaluation for completed study_chat turns (fail-open)."""
    if not isinstance(turn, dict):
        return
    try:
        from app.ai.rsi.online_judge import enqueue_rsi_eval_job

        row = turn.get("row")
        calls = [c for c in (trace.get("calls") or []) if isinstance(c, dict)]
        last_call = calls[-1] if calls else {}
        react = trace.get("agent_react") if isinstance(trace.get("agent_react"), dict) else {}
        sources = turn.get("sources") or []
        await enqueue_rsi_eval_job(
            target_kind="study_chat",
            target_id=f"msg:{message_id}",
            workspace_id=getattr(row, "workspace_id", None),
            payload_snapshot={
                "session_id": getattr(row, "id", None),
                "message_id": message_id,
                "action": turn.get("action"),
                "active_mode": getattr(row, "active_mode", None),
                "model": last_call.get("reported_model") or last_call.get("requested_model"),
                "question": str(turn.get("question") or "")[:1000],
                "reply": content[:3000],
                "source_count": len(sources),
                "source_labels": [str(s.get("label") or s.get("kind") or "")[:80] for s in sources[:8] if isinstance(s, dict)],
                "react": {
                    "stop_reason": react.get("stop_reason"),
                    "rounds_used": react.get("rounds_used"),
                    "tool_calls_executed": react.get("tool_calls_executed"),
                },
                "rag_diagnostics": trace.get("rag_diagnostics"),
            },
        )
    except Exception as exc:
        _log_study_chat_degraded("enqueue_online_eval", exc)

async def _execute_reply(message_id: int, attempt: int, *, submitted_at=None, accepted_at=None):
    worker_started_at = time.monotonic()
    submitted_at = worker_started_at if submitted_at is None else submitted_at

    def since_submit(now):
        return round((now - submitted_at) * 1000, 2)

    settings = _pkg().get_settings()
    timeout = max(1, min(settings.study_timeout_seconds, MAX_STUDY_TIMEOUT_SECONDS))
    deadline = time.monotonic() + timeout
    timing = {"origin": "message_request" if accepted_at is not None else "worker_start",
              "worker_start_ms": since_submit(worker_started_at)}
    if accepted_at is not None:
        timing["accepted_ms"] = since_submit(accepted_at)
    trace = {"stage": "starting", "calls": [], "error_kind": None, "latency": timing}
    coach = {"trace": trace}
    channel = None
    turn_holder: dict[str, dict | None] = {"turn": None}

    async def save(stage, **values):
        trace["stage"] = stage
        if values.get("status") in {"completed", "failed", "interrupted"}:
            generation_event(trace, "cancelled" if values["status"] == "interrupted" else values["status"], attempt)
            timing["finalizing_ms"] = since_submit(time.monotonic())
            if (values.get("content") or "").strip() and "first_visible_body_ms" not in timing:
                timing["first_visible_body_ms"] = timing["finalizing_ms"]
                timing["body_release_stage"] = "terminal"
            if values.get("status") in {"completed", "failed"}:
                try:
                    from app.ai.rsi.context import current_rsi_attribution

                    cur_rsi = current_rsi_attribution()
                    trace["rsi"] = {
                        "release_sha": cur_rsi.release_sha,
                        "experiment_id": cur_rsi.experiment_id,
                        "variant": cur_rsi.variant,
                    }
                except Exception as exc:
                    _log_study_chat_degraded("rsi_attribution", exc)
                await _persist_study_chat_otel_trace(turn_holder["turn"], trace, status=values["status"])
                await _maybe_record_study_chat_diagnostic(turn_holder["turn"], trace, status=values["status"], message_id=message_id)
                if values.get("status") == "completed":
                    await _enqueue_study_chat_online_eval(turn_holder["turn"], trace, content=str(values.get("content") or ""), message_id=message_id)
        if not await _pkg().publish(message_id, attempt, coach=coach, **values):
            raise InterruptedError

    async def fail(kind, message, error_detail=None):
        trace["error_kind"] = kind
        if error_detail is not None:
            coach["error_detail"] = error_detail
        await save("failed", status="failed", error=message, expires_at=None)

    heartbeat = asyncio.create_task(_keep_generation_lease(message_id, attempt, deadline + _pkg().GENERATION_LEASE_SECONDS))
    try:
        from app.ai.rsi.context import bind_rsi_attribution
        from app.ai.rsi.overrides import ensure_tier1_overrides_fresh
        from app.models.workspace import Workspace

        async with _pkg().SessionLocal() as session:
            turn = await _load_turn(session, message_id, attempt, coach, trace)
            if turn is None:
                return
            turn_holder["turn"] = turn
            is_owner_ws = False
            try:
                from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner

                await ensure_tier1_overrides_fresh(session)
                ws_id = getattr(turn["row"], "workspace_id", None)
                if ws_id is not None:
                    is_owner_ws = await resolve_workspace_is_owner(session, ws_id, settings)
            except Exception as exc:
                _log_study_chat_degraded("tier1_override_refresh", exc)
            turn["is_owner_ws"] = is_owner_ws
            generation_event(trace, "running", attempt)
            await save("starting")
            channel = _pkg()._STREAMS.setdefault(message_id, _StreamChannel())
            if channel.worker_attempt is None or attempt >= channel.worker_attempt:
                channel.worker_attempt = attempt
            turn["submitted_at"] = submitted_at
            language = saved_language(coach.get("response_language"))
            with bind_rsi_attribution(is_developer_or_owner=is_owner_ws):
                with using_language(language):
                    await _resolve_turn_hybrid_routing(turn, trace, settings)
                    await _pkg()._gather_sources(session, turn, timeout, save)
                    if not coach.get("workflow") and len(turn["history"]) > 1:
                        raw_turns = [
                            {"id": m.id, "speaker": m.role, "text": m.content}
                            for m in reversed(turn["history"])
                        ]
                        if len(raw_turns) >= 12:
                            try:
                                if is_owner_ws:
                                    summary_cfg = await _pkg().get_llm_config()
                                else:
                                    ws_eff = await _pkg().AgentAdapter()._effective_for_workspace(turn["row"].workspace_id)
                                    summary_cfg = ws_eff if isinstance(ws_eff, dict) and ws_eff.get("api_key") else None
                            except Exception as exc:
                                _log_study_chat_degraded("memory_summary_config", exc)
                                summary_cfg = None
                            scope_billing = BillingScope(
                                turn["row"].workspace_id,
                                f"study_chat:summary:{turn['row'].id}:{message_id}",
                            )
                        else:
                            summary_cfg = None
                            scope_billing = None
                        c2_facts, c2_summary, c2_meta = await compact_session_memory_epoch(
                            raw_turns,
                            context=turn["row"].context or {},
                            adapter=_pkg().AgentAdapter() if summary_cfg else None,
                            llm_config=summary_cfg,
                            billing_scope=scope_billing,
                        )
                        ctx_mut = dict(turn["row"].context or {})
                        if c2_facts:
                            ctx_mut["pinned_facts"] = c2_facts
                        if c2_summary is not None:
                            ctx_mut["rolling_summary"] = c2_summary
                        turn["row"].context = ctx_mut
                        trace["context_memory"] = c2_meta
                        if c2_meta.get("facts_updated") or c2_meta.get("epoch_compacted"):
                            turn["c2_context_updates"] = (c2_facts, c2_summary)
                    _compose_request(turn, trace, language)
                if (
                    turn.get("project_conditional_state") is not None
                    or turn.get("c2_context_updates") is not None
                    or turn.get("grill_state") is not None
                    or bool(turn.get("retired_habit_notices"))
                ):
                    try:
                        from sqlalchemy import text as sql_text
                        from app.domains.learning.delivery_habits import ack_retired_habit_notices

                        async with _pkg().SessionLocal() as proj_session:
                            await proj_session.execute(sql_text("SET LOCAL lock_timeout = '150ms'"))
                            if (turn.get("project_conditional_state") is not None or turn.get("c2_context_updates") is not None or turn.get("grill_state") is not None):
                                ctx_expr = func.coalesce(StudySession.context, literal({}, type_=JSONB))
                                if turn.get("project_conditional_state") is not None:
                                    ctx_expr = func.jsonb_set(ctx_expr, array(["project_subagent_state"]), literal(turn["project_conditional_state"], type_=JSONB), True)
                                if turn.get("grill_state") is not None:
                                    ctx_expr = func.jsonb_set(ctx_expr, array(["grill_state"]), literal(turn["grill_state"], type_=JSONB), True)
                                c2_upd = turn.get("c2_context_updates")
                                if c2_upd is not None:
                                    c2_facts, c2_summary = c2_upd
                                    if c2_facts:
                                        ctx_expr = func.jsonb_set(ctx_expr, array(["pinned_facts"]), literal(c2_facts, type_=JSONB), True)
                                    if c2_summary is not None:
                                        ctx_expr = func.jsonb_set(ctx_expr, array(["rolling_summary"]), literal(c2_summary, type_=JSONB), True)
                                await proj_session.execute(update(StudySession).where(StudySession.id == turn["row"].id).values(context=ctx_expr))
                            if turn.get("retired_habit_notices"):
                                await ack_retired_habit_notices(
                                    proj_session, turn["row"].workspace_id, [int(n["memory_id"]) for n in turn["retired_habit_notices"] if n.get("memory_id")],
                                )
                            await proj_session.commit()
                    except Exception as proj_exc:
                        logging.getLogger(__name__).warning(
                            "session context metadata persistence skipped (%s: %s)",
                            type(proj_exc).__name__,
                            str(proj_exc)[:240],
                        )
                timing["context_ready_ms"] = since_submit(time.monotonic())
                timing["routing_started_ms"] = timing["context_ready_ms"]
                await save("routing", sources=turn["sources"])
                # Keep attribution bound across _generate & terminal save
                turn["_rsi_bound_attr"] = True
                from app.ai.rsi.context import current_rsi_attribution as _cur_rsi

                _snap_attr = _cur_rsi()
        with bind_rsi_attribution(
            release_sha=_snap_attr.release_sha,
            experiment_id=_snap_attr.experiment_id,
            variant=_snap_attr.variant,
            is_developer_or_owner=is_owner_ws,
        ):
            with using_language(language):
                await _pkg()._generate(turn, settings, deadline, trace, save, fail, language)
        if trace.get("stage") == "completed" and not coach.get("workflow"):
            from app.domains.study.chat.post_turn import run_post_turn_memory_consolidation

            await run_post_turn_memory_consolidation(
                pkg=_pkg(),
                message_id=message_id,
                turn=turn,
                coach=coach,
                notify_stream_fn=notify_stream,
            )
        else:
            from app.domains.study.chat.post_turn import persist_session_prefix_pins

            await persist_session_prefix_pins(_pkg(), turn)
    except InterruptedError:
        return
    except asyncio.CancelledError:
        trace["error_kind"] = "cancelled"
        with suppress(Exception):
            async with asyncio.timeout(2):
                await save("interrupted", status="interrupted", error=localized_message("study.error.interrupted", coach.get("response_language", "zh-CN")), expires_at=None)
        raise
    except OutboundPolicyError as exc:
        trace.update(error_kind="outbound_policy", policy_code=exc.code)
        if trace["calls"]:
            trace["calls"][-1].update(outcome="denied", error=exc.code)
        err_lang = saved_language(coach.get("response_language"))
        err_obj = build_error_object(
            getattr(exc, "reason_code", exc.code),
            lang=err_lang,
            request_id=current_correlation_id(),
        )
        await fail("outbound_policy", err_obj["message"], error_detail=err_obj)
    except BudgetPolicyError as exc:
        trace.update(error_kind="budget_policy", policy_code=exc.code, policy_phase=exc.phase, retry_after=exc.retry_after)
        if trace["calls"]:
            trace["calls"][-1].update(outcome="denied" if exc.phase == "admission" else "unknown", error=exc.code)
        err_lang = saved_language(coach.get("response_language"))
        err_obj = build_error_object(
            exc.code,
            lang=err_lang,
            context=getattr(exc, "error_context", {"phase": exc.phase}),
            retry_after=exc.retry_after,
            request_id=current_correlation_id(),
            status=exc.status_code,
        )
        await fail("budget_policy", err_obj["message"], error_detail=err_obj)
    except Exception as exc:
        logging.getLogger(__name__).warning("study generation %s failed during %s (%s)", message_id, trace["stage"], type(exc).__name__)
        trace["error_kind"] = "timeout" if isinstance(exc, TimeoutError) else "tool" if trace["stage"] == "retrieving" else "generation"
        if trace["stage"] == "routing" and "routing_started_ms" in timing:
            timing.setdefault("routing_finished_ms", since_submit(time.monotonic()))
        err_lang = saved_language(coach.get("response_language"))
        err_code = "LLM_TIMEOUT" if isinstance(exc, TimeoutError) else "INTERNAL_ERROR"
        err_obj = build_error_object(
            err_code,
            lang=err_lang,
            request_id=current_correlation_id(),
        )
        coach["error_detail"] = err_obj
        try:
            await save("failed", status="failed", error=err_obj["message"], expires_at=None)
        except InterruptedError:
            pass
    finally:
        heartbeat.cancel()
        if channel and channel.worker_attempt == attempt:
            channel.worker_attempt = None
            if channel.latest and channel.latest["attempt"] == attempt and channel.latest["status"] == "generating":
                channel.latest = None
                for listener in channel.listeners:
                    listener.set()
            _release_channel(message_id, channel)
        await asyncio.gather(heartbeat, return_exceptions=True)
        get_logger("interviewbuddy.study_chat").info(
            "study.reply.finished",
            message_id=message_id,
            attempt=attempt,
            stage=trace.get("stage"),
        )


def stream_snapshot(row):
    coach = row.coach or {}
    trace = coach.get("trace") or {}
    snap = {
        "id": row.id,
        "status": row.status,
        "content": row.content or "",
        "model": row.model,
        "attempt": row.attempt,
        "error": row.error,
        "stage": trace.get("stage") if row.status == "generating" else row.status,
        "reasoning": None,
    }
    if coach.get("error_detail"):
        snap["error_detail"] = coach["error_detail"]
    if coach.get("memory_events"):
        snap["memory_events"] = coach["memory_events"]
    return snap


def notify_stream(row):
    _pkg()._publish_live(row.id, stream_snapshot(row))


async def expire_message_if_stale(message_id):
    """Mirror expire_generations for a single message; returns True when it flipped."""
    async with _pkg().SessionLocal() as session:
        result = await expire_generations(session, message_id=message_id)
        await session.commit()
        return bool(result.rowcount)


async def message_stream(message_id):
    """Coalesce live snapshots and periodically reconcile with the durable reply."""
    channel = _pkg()._STREAMS.setdefault(message_id, _StreamChannel())
    ready = asyncio.Event()
    channel.listeners.add(ready)
    previous = None
    last_heartbeat = time.monotonic()
    next_poll = last_heartbeat
    durable = None
    try:
        while True:
            ready.clear()
            now = time.monotonic()
            latest = channel.latest
            if durable is None or now >= next_poll or (latest and latest["attempt"] > durable["attempt"]):
                async with _pkg().SessionLocal() as session:
                    row, expired = (await session.execute(select(StudyMessage, StudyMessage.expires_at <= func.now())
                        .where(StudyMessage.id == message_id))).one_or_none() or (None, False)
                if row is None:
                    return
                if row.status == "generating" and expired:
                    await expire_message_if_stale(message_id)
                    continue
                durable = stream_snapshot(row)
                latest = channel.latest
                next_poll = time.monotonic() + _pkg().STREAM_POLL_SECONDS

            snapshot = durable
            if latest and latest["attempt"] == durable["attempt"] and durable["status"] == "generating":
                snapshot = latest
            if snapshot != previous:
                yield "data: " + json.dumps(snapshot, ensure_ascii=False) + "\n\n"
                previous = snapshot
            if snapshot["status"] != "generating":
                return
            now = time.monotonic()
            if now - last_heartbeat >= STREAM_HEARTBEAT_SECONDS:
                yield ": keep-alive\n\n"
                last_heartbeat = now
            if not ready.is_set():
                try:
                    await asyncio.wait_for(ready.wait(), timeout=max(0, next_poll - time.monotonic()))
                except TimeoutError:
                    pass
    finally:
        channel.listeners.discard(ready)
        _release_channel(message_id, channel)
