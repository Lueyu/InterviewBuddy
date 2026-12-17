"""ORM-free streaming attempt runner, live snapshot publisher, and truncation salvager."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from app.ai.llm.adapter import LLMCallResult
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.stream import DsmlStreamFilter, strip_dsml_markup
from app.config import MAX_STUDY_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from app.ai.harness.contracts import TurnRuntimePorts

_COMPLETE_STUDY_FENCE_RE = re.compile(r"(?:^|\r?\n)[ \t]*```study-blocks[ \t]*\r?\n[\s\S]*?\r?\n[ \t]*```[ \t]*")
_OPEN_STUDY_FENCE_RE = re.compile(r"(?:^|\r?\n)[ \t]*```study-blocks[ \t]*(?:\r?\n|$)")
_SENTENCE_BOUNDARIES = "。！？.!?\n"
DEFAULT_LIVE_PUSH_SECONDS = 0.03


def _visible_stream_text(raw_body: str) -> str:
    """Strip DSML markup and hide/strip study-blocks fences from live SSE/draft text."""
    if not raw_body:
        return ""
    text = strip_dsml_markup(raw_body)[0] if "DSML" in raw_body else raw_body
    for _ in range(4):
        match = _COMPLETE_STUDY_FENCE_RE.search(text)
        if not match:
            break
        before = text[: match.start()].rstrip()
        after = text[match.end() :].lstrip(" \t\r\n")
        text = f"{before}\n\n{after}".rstrip() if (before and after) else (before or after.strip())
    fence = _OPEN_STUDY_FENCE_RE.search(text)
    if fence is not None:
        text = text[: fence.start()].rstrip()
    last_nl = text.rfind("\n")
    tail = text[(last_nl + 1 if last_nl >= 0 else 0) :].lstrip(" \t")
    if tail.startswith("`") and "```study-blocks".startswith(tail):
        text = text[: last_nl if last_nl >= 0 else 0].rstrip()
    return text


def salvage_truncated_stream_result(
    result: LLMCallResult | None,
    fragments: list[str],
    *,
    artifact: str | None = None,
    language: str = "zh-CN",
) -> LLMCallResult | None:
    """Preserve substantial streamed prose at a complete sentence boundary when finish_reason=length."""
    if result is None or result.ok or artifact:
        return result
    meta = dict(result.meta or {})
    if str(meta.get("stream_error") or "").lower() != "output_truncated":
        return result
    streamed = "".join(fragments).strip()
    est_tokens = sum(1.0 if ord(ch) > 127 else 0.35 for ch in streamed)
    if len(streamed) < 200 or est_tokens < 60:
        return result
    if streamed[-1] not in _SENTENCE_BOUNDARIES:
        last_end = max(streamed.rfind(ch) for ch in _SENTENCE_BOUNDARIES)
        if last_end < 0:
            return result
        trimmed = streamed[: last_end + 1].rstrip()
        if len(trimmed) < 160:
            return result
        streamed = trimmed
    is_en = str(language or "zh-CN").lower().startswith("en")
    note = (
        '\n\n---\n> *This reply reached the model\'s single-turn output limit and wrapped up at a complete sentence. Reply "Continue" to expand further.*'
        if is_en
        else "\n\n---\n> *本轮回答已触达模型单次输出上限并自动收尾，直接回复「继续」即可接着展开。*"
    )
    meta["salvaged_truncation"] = True
    return LLMCallResult(
        ok=True, content=streamed + note, finish_reason="length", usage=result.usage, meta=meta,
    )


async def run_stream_attempt(
    adapter: Any, cfg: dict[str, Any], model: str, messages: list[dict[str, Any]],
    allowance: int, call: dict[str, Any], remaining: float, first_content_timeout: float, *,
    turn: dict[str, Any], artifact: str | None, message_id: int, attempt: int,
    trace: dict[str, Any], save: Any, ports: TurnRuntimePorts,
    tools: list[dict[str, Any]] | None = None, tool_choice: Any = None,
    outer_deadline: float | None = None, live_prefix: str = "",
    live_push_interval_seconds: float = DEFAULT_LIVE_PUSH_SECONDS,
    timeline: Any = None, timeline_round: int = 0,
) -> tuple[LLMCallResult, list[str]]:
    """Stream one model invocation via `TurnRuntimePorts`, coalescing DB drafts and monitoring lease."""
    fragments: list[str] = []
    reasoning_parts: list[str] = []
    attempt_meta: dict[str, Any] = {}
    dsml_filter = DsmlStreamFilter()
    started = time.monotonic()
    if outer_deadline is not None and outer_deadline <= started:
        return LLMCallResult(ok=False, error={"kind": "timeout"}, meta=attempt_meta), []
    last_activity_at = started
    last_db_check = started
    outer_remaining = max(1.0, outer_deadline - started) if outer_deadline is not None else float(remaining) + 120.0
    extended_cap = max(1.0, min(outer_remaining, float(remaining) + 120.0, float(MAX_STUDY_TIMEOUT_SECONDS)))
    hard_deadline = started + extended_cap
    idle_grace = min(30.0, max(0.05, float(remaining)))
    last_publish = last_push = float("-inf")
    dirty_draft: list[str | None] = [None]
    flush_signal = asyncio.Event()
    flush_stopped = False
    flusher_interrupted = False
    operation: asyncio.Task | None = None

    def _merged_visible() -> str:
        vis = "" if artifact else _visible_stream_text("".join(fragments))
        if not artifact and live_prefix:
            if vis and live_prefix[:80] not in vis:
                return f"{live_prefix}\n\n{vis}"
            return vis or live_prefix
        return vis

    def live_snapshot() -> dict[str, Any]:
        snap: dict[str, Any] = {
            "id": message_id, "status": "generating", "content": _merged_visible(),
            "model": model, "attempt": attempt, "error": None, "stage": "generating",
            "reasoning": (timeline.accumulated_reasoning() if timeline is not None else None) or ("".join(reasoning_parts) or None),
        }
        if timeline is not None:
            tl_snap = timeline.snapshot()
            if tl_snap:
                snap["process_timeline"] = tl_snap
            compat_tools = timeline.tool_steps_compat()
            if compat_tools:
                snap["tool_steps"] = compat_tools
        return snap

    def push_live(now: float) -> None:
        nonlocal last_push
        if now - last_push >= live_push_interval_seconds:
            ports.publish_live_snapshot(message_id, live_snapshot())
            last_push = now

    async def _draft_flusher() -> None:
        nonlocal last_publish, flusher_interrupted
        while not flush_stopped:
            await flush_signal.wait()
            flush_signal.clear()
            if flush_stopped:
                break
            wait_for = ports.stream_poll_interval() - (time.monotonic() - last_publish)
            if wait_for > 0:
                try:
                    await asyncio.sleep(wait_for)
                except asyncio.CancelledError:
                    break
                if flush_stopped:
                    break
            snapshot = dirty_draft[0]
            if snapshot is None:
                continue
            dirty_draft[0] = None
            try:
                await save("generating", content=snapshot)
                last_publish = time.monotonic()
            except InterruptedError:
                flusher_interrupted = True
                if operation is not None and not operation.done():
                    operation.cancel()
                return
            except Exception:
                logging.getLogger(__name__).warning("study draft flush skipped for message %s", message_id)

    async def partial(text: str) -> None:
        nonlocal last_publish, last_push, last_activity_at
        last_activity_at = time.monotonic()
        cleaned_chunk = dsml_filter.feed(text)
        if not cleaned_chunk:
            return
        fragments.append(cleaned_chunk)
        if artifact:
            return
        now = time.monotonic()
        visible = _merged_visible()
        if "first_visible_body_ms" not in call and visible.strip():
            call["first_visible_body_ms"] = round((now - started) * 1000, 2)
            timing = trace["latency"]
            timing.setdefault("first_visible_body_ms", round((now - turn["submitted_at"]) * 1000, 2))
            timing.setdefault("body_release_stage", "stream")
            ports.publish_live_snapshot(message_id, live_snapshot())
            last_push = now
            await save("generating", content=visible)
            last_publish = time.monotonic()
        else:
            push_live(now)
            if "first_visible_body_ms" in call:
                dirty_draft[0] = visible
                flush_signal.set()

    async def thinking(text: str) -> None:
        nonlocal last_activity_at
        last_activity_at = time.monotonic()
        reasoning_parts.append(text)
        if timeline is not None:
            timeline.append_thought_delta(timeline_round, text)
        push_live(last_activity_at)

    call["provider_start_ms"] = round((started - turn["submitted_at"]) * 1000, 2)
    trace["latency"].setdefault("provider_start_ms", call["provider_start_ms"])
    row = turn.get("row")
    ws_id, sess_id = getattr(row, "workspace_id", None), getattr(row, "id", None)
    flusher_task = asyncio.create_task(_draft_flusher())
    operation = asyncio.create_task(adapter.complete(
        messages, cfg={**cfg, "output_limit": allowance, "report_usage": True},
        tools=tools, tool_choice=tool_choice, stream=True, on_content=partial, on_reasoning=thinking,
        timeout=remaining, total_timeout=extended_cap, first_content_timeout=first_content_timeout,
        billing_scope=BillingScope(ws_id, f"study_message:{message_id}:attempt:{attempt}"),
        meta_sink=attempt_meta, prompt_cache_key=f"cp:study:{ws_id}:{sess_id}",
    ))
    timed_out = False
    try:
        while not operation.done():
            now = time.monotonic()
            if now >= hard_deadline or ((now - started) >= float(remaining) and (now - last_activity_at) >= idle_grace):
                raise TimeoutError
            wait_slice = min(1.0, max(0.01, hard_deadline - now))
            if (now - started) < float(remaining):
                wait_slice = min(wait_slice, max(0.01, float(remaining) - (now - started)))
            else:
                wait_slice = min(wait_slice, max(0.01, idle_grace - (now - last_activity_at)))
            done, _ = await asyncio.wait({operation}, timeout=wait_slice)
            if not done:
                now = time.monotonic()
                if now >= hard_deadline or ((now - started) >= float(remaining) and (now - last_activity_at) >= idle_grace):
                    raise TimeoutError
                if (now - last_db_check) >= 1.0:
                    last_db_check = now
                    if not await ports.is_turn_lease_active(message_id=message_id, attempt=attempt):
                        raise InterruptedError
        if flusher_interrupted:
            raise InterruptedError
        result = operation.result()
    except asyncio.CancelledError:
        if flusher_interrupted:
            raise InterruptedError from None
        raise
    except BudgetPolicyError as exc:
        exc_meta = getattr(exc, "request_meta", None) or attempt_meta
        call.update(
            error=exc.code, billing_phase=exc.phase,
            billing_call_id=exc.billing_call_id or exc_meta.get("billing_call_id"),
            usage=getattr(exc, "usage", None), cost=None, cost_basis="unknown",
            outcome="denied" if exc.phase == "admission" else "unknown",
        )
        raise
    except TimeoutError:
        result, timed_out = None, True
    finally:
        ended = time.monotonic()
        call["elapsed_ms"] = int((ended - started) * 1000)
        call["provider_end_ms"] = round((ended - turn["submitted_at"]) * 1000, 2)
        if not operation.done():
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
        if timeline is not None:
            timeline.finish_thought(timeline_round)
        flush_stopped = True
        flush_signal.set()
        flusher_task.cancel()
        await asyncio.gather(flusher_task, return_exceptions=True)
    if flusher_interrupted:
        raise InterruptedError
    tail_chunk = dsml_filter.flush()
    if tail_chunk:
        fragments.append(tail_chunk)
    if dsml_filter.stripped:
        attempt_meta["dsml_stripped"] = True
        if result is not None and isinstance(getattr(result, "meta", None), dict):
            result.meta.setdefault("dsml_stripped", True)
    if timed_out or result is None:
        result = LLMCallResult(ok=False, error={"kind": "timeout"}, meta=attempt_meta)
    else:
        row_ctx = getattr(row, "context", None)
        turn_lang = turn.get("language") or (row_ctx.get("language") if isinstance(row_ctx, dict) else None) or "zh-CN"
        result = salvage_truncated_stream_result(result, fragments, artifact=artifact, language=str(turn_lang))
    return result, fragments


def record_call_telemetry(trace_dict: dict[str, Any], target_call: dict[str, Any], res: LLMCallResult) -> None:
    """Populate token, cache, latency, and finish metrics on `target_call` and trace aggregate."""
    res_meta = res.meta or {}
    target_call.update(
        cost=res_meta.get("cost_cny"), cost_basis=res_meta.get("cost_basis", "unknown"),
        billing_call_id=res_meta.get("billing_call_id"), usage=res.usage,
        reported_model=res_meta.get("reported_model"), first_reasoning_ms=res_meta.get("first_reasoning_ms"),
        first_token_ms=res_meta.get("first_content_ms"),
        first_nonwhitespace_content_ms=res_meta.get("first_nonwhitespace_content_ms"),
        cached_tokens=res_meta.get("cached_tokens", 0),
        cache_creation_tokens=res_meta.get("cache_creation_tokens", 0),
        cache_hit_rate=res_meta.get("cache_hit_rate"), cache_savings_cny=res_meta.get("cache_savings_cny"),
        cache_control_applied=bool(res_meta.get("cache_control_applied")), finish_reason=res.finish_reason,
        error_kind=(res.error or {}).get("kind") if isinstance(res.error, dict) else None,
    )
    calls_list = trace_dict.get("calls") or []
    prompt_sum = sum(int(((c.get("usage") or {}).get("prompt_tokens")) or 0) for c in calls_list)
    cached_sum = sum(int(c.get("cached_tokens") or 0) for c in calls_list)
    savings_sum = round(sum(float(c.get("cache_savings_cny") or 0.0) for c in calls_list), 9)
    trace_dict["prefix_cache"] = {
        "prompt_tokens": prompt_sum, "cached_tokens": cached_sum,
        "cache_hit_rate": round(cached_sum / prompt_sum, 4) if prompt_sum > 0 else None,
        "cache_savings_cny": savings_sum,
    }


__all__ = [
    "DEFAULT_LIVE_PUSH_SECONDS", "_COMPLETE_STUDY_FENCE_RE", "_OPEN_STUDY_FENCE_RE",
    "_visible_stream_text", "record_call_telemetry", "run_stream_attempt", "salvage_truncated_stream_result",
]
