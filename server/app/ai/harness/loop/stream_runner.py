"""ORM-free streaming attempt runner governed by a single outer TurnFuse."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING, Any

from app.ai.harness.loop.turn_fuse import DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS, TurnFuse
from app.ai.harness.loop.visual_parts import hold_back_partial_visual_anchor, stitch_visual_prose_segments
from app.ai.llm.adapter import LLMCallResult
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.stream import DsmlStreamFilter, strip_dsml_markup
from app.config import MAX_STUDY_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from app.ai.harness.contracts import TurnRuntimePorts

_COMPLETE_STUDY_FENCE_RE = re.compile(r"(?:^|\r?\n)[ \t]*```study-blocks[ \t]*\r?\n[\s\S]*?\r?\n[ \t]*```[ \t]*")
_OPEN_STUDY_FENCE_RE = re.compile(r"(?:^|\r?\n)[ \t]*```study-blocks[ \t]*(?:\r?\n|$)")
DEFAULT_LIVE_PUSH_SECONDS = 0.03
_LEASE_CHECK_INTERVAL_SECONDS = 3.0


def _visible_stream_text(raw_body: str) -> str:
    """Strip DSML markup and hide/strip study-blocks fences from live SSE/draft text."""
    if not raw_body:
        return ""
    text = strip_dsml_markup(raw_body)[0] if "DSML" in raw_body else raw_body
    if "```study-blocks" in text:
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
    return hold_back_partial_visual_anchor(text)


def _append_length_continuation_note(result: LLMCallResult, *, artifact: str | None, language: str) -> LLMCallResult:
    """Keep the full real streamed prose intact on finish_reason='length' with a subtle continuation note."""
    if not result.ok or artifact or result.finish_reason != "length" or result.tool_calls:
        return result
    content = (result.content or "").rstrip()
    if not content:
        return result
    # Close an unclosed fenced code block before appending the continuation note.
    if content.count("```") % 2 == 1:
        content = f"{content}\n```"
    is_en = str(language or "zh-CN").lower().startswith("en")
    note = (
        '\n\n---\n> *Reached the model single-response output limit. Reply "Continue" to expand further.*'
        if is_en
        else "\n\n---\n> *已达模型单次输出上限，回复「继续」即可接着展开。*"
    )
    meta = {**dict(result.meta or {}), "output_limit_reached": True}
    return LLMCallResult(
        ok=True,
        content=content + note,
        finish_reason="length",
        usage=result.usage,
        meta=meta,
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
    fuse: TurnFuse | None = None,
) -> tuple[LLMCallResult, list[str]]:
    """Stream one model invocation bounded strictly by the single outer TurnFuse."""
    fragments: list[str] = []
    reasoning_parts: list[str] = []
    attempt_meta: dict[str, Any] = {}
    dsml_filter = DsmlStreamFilter()
    started = time.monotonic()

    if fuse is None:
        eff_deadline = (
            float(outer_deadline)
            if outer_deadline is not None
            else started + max(0.0, float(remaining))
        )
        eff_idle = (
            float(first_content_timeout)
            if first_content_timeout and first_content_timeout > 0
            else DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS
        )
        fuse = TurnFuse(wall_deadline=eff_deadline, stream_idle_timeout=eff_idle)

    wall_remaining = fuse.remaining_wall_seconds(now=started)
    if wall_remaining <= 0.0:
        return LLMCallResult(ok=False, error={"kind": "timeout"}, meta=attempt_meta), []

    total_cap = min(wall_remaining, float(MAX_STUDY_TIMEOUT_SECONDS))
    idle_timeout = fuse.effective_stream_idle_timeout(now=started)
    last_activity_at = started
    last_db_check = started
    last_publish = last_push = float("-inf")
    dirty_draft: list[str | None] = [None]
    flush_signal = asyncio.Event()
    flush_stopped = False
    flusher_interrupted = False
    operation: asyncio.Task | None = None
    raw_accum = ""

    def _stitch_live(round_vis: str) -> str:
        if artifact:
            return ""
        if live_prefix:
            return stitch_visual_prose_segments([live_prefix], round_vis) if round_vis else live_prefix
        return round_vis

    def _merged_visible() -> str:
        return "" if artifact else _stitch_live(_visible_stream_text(raw_accum))

    use_delta_stream = timeline is not None and callable(getattr(ports, "publish_live_delta", None))
    round_emitted_text = [""]
    thought_closed = False
    announced_tool_prep: str | None = None
    live_stage = ["generating"]

    def _emit_round_text_delta(round_vis: str | None = None) -> None:
        if timeline is None or artifact:
            return
        if round_vis is None:
            round_vis = _visible_stream_text(raw_accum)
        prev_txt = round_emitted_text[0]
        if round_vis == prev_txt:
            return
        if round_vis.startswith(prev_txt):
            timeline.append_text_delta(timeline_round, round_vis[len(prev_txt):])
        else:
            timeline.replace_text(timeline_round, round_vis)
        round_emitted_text[0] = round_vis

    def live_snapshot() -> dict[str, Any]:
        snap: dict[str, Any] = {
            "id": message_id, "status": "generating", "content": _merged_visible(),
            "model": model, "attempt": attempt, "error": None, "stage": live_stage[0],
            "reasoning": (timeline.accumulated_reasoning() if timeline is not None else None) or ("".join(reasoning_parts) or None),
        }
        if timeline is not None:
            parts_snap = timeline.parts_snapshot()
            if parts_snap:
                snap["parts"] = parts_snap
                snap["parts_meta"] = timeline.summary_meta()
            tl_snap = timeline.snapshot()
            if tl_snap:
                snap["process_timeline"] = tl_snap
            compat_tools = timeline.tool_steps_compat()
            if compat_tools:
                snap["tool_steps"] = compat_tools
        return snap

    def push_live(now: float) -> None:
        nonlocal last_push
        if use_delta_stream:
            return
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
        nonlocal last_publish, last_push, last_activity_at, thought_closed, raw_accum
        last_activity_at = time.monotonic()
        cleaned_chunk = dsml_filter.feed(text)
        if not cleaned_chunk:
            return
        fragments.append(cleaned_chunk)
        raw_accum += cleaned_chunk
        if artifact:
            return
        now = time.monotonic()
        round_vis = _visible_stream_text(raw_accum)
        visible = _stitch_live(round_vis)
        if timeline is not None and not thought_closed and round_vis.strip():
            timeline.finish_thought(timeline_round)
            thought_closed = True
        live_stage[0] = "generating"
        if timeline is not None:
            timeline.live_stage = "generating"
        _emit_round_text_delta(round_vis)
        if "first_visible_body_ms" not in call and visible.strip():
            call["first_visible_body_ms"] = round((now - started) * 1000, 2)
            timing = trace["latency"]
            timing.setdefault("first_visible_body_ms", round((now - turn["submitted_at"]) * 1000, 2))
            timing.setdefault("body_release_stage", "stream")
            if not use_delta_stream:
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

    def mark_activity() -> None:
        nonlocal last_activity_at
        last_activity_at = time.monotonic()

    def on_tool_call_delta(_idx: int, tool_name: str, _tool_bytes: int) -> None:
        nonlocal thought_closed, announced_tool_prep
        mark_activity()
        if timeline is not None and not thought_closed:
            timeline.finish_thought(timeline_round)
            thought_closed = True
        clean_name = str(tool_name or "").strip()[:64]
        stage_val = f"preparing_tool:{clean_name}" if clean_name else "preparing_tool"
        if stage_val == announced_tool_prep or (announced_tool_prep and not clean_name):
            return
        announced_tool_prep = stage_val
        live_stage[0] = stage_val
        if timeline is not None:
            timeline.live_stage = stage_val
        if use_delta_stream and timeline is not None:
            meta_snap = timeline.summary_meta()
            ports.publish_live_delta(
                message_id, attempt,
                {"type": "meta", "stage": stage_val, "model": model, "parts_meta": meta_snap},
                latest_state=lambda: {
                    "id": message_id, "status": "generating", "content": timeline.accumulated_text(),
                    "model": model, "attempt": attempt, "error": None, "stage": timeline.live_stage,
                    "parts": timeline.parts_snapshot(), "parts_meta": timeline.summary_meta(),
                },
            )
        else:
            push_live(time.monotonic())

    call["provider_start_ms"] = round((started - turn["submitted_at"]) * 1000, 2)
    trace["latency"].setdefault("provider_start_ms", call["provider_start_ms"])
    row = turn.get("row")
    ws_id, sess_id = getattr(row, "workspace_id", None), getattr(row, "id", None)
    row_ctx = getattr(row, "context", None) if row is not None else turn.get("session_context")
    intra_prev_fp = turn.get("_last_call_four_zone_fp")
    sess_prev_fp = row_ctx.get("last_four_zone_fp") if isinstance(row_ctx, dict) else None
    same_turn_fz = isinstance(intra_prev_fp, dict)
    try:
        from app.ai.harness.context.zone_fingerprint import compute_four_zone_telemetry

        fz = compute_four_zone_telemetry(
            messages,
            tools,
            prev_fp=intra_prev_fp if same_turn_fz else sess_prev_fp,
            same_turn=same_turn_fz,
            context_shrink=(call.get("retry_kind") == "context_shrink"),
            provider=cfg.get("provider"),
            model=model,
        )
        call["four_zone"] = fz.to_span_dict()
        call["prefix_break_zone"] = fz.prefix_break_zone
        call["expected_cacheable_tokens"] = fz.expected_cacheable_tokens
        fz_ctx_payload: dict[str, Any] | None = {
            "prefix_break_zone": fz.prefix_break_zone,
            "expected_cacheable_tokens": fz.expected_cacheable_tokens,
        }
    except Exception:
        fz = None
        fz_ctx_payload = None
    flusher_task = asyncio.create_task(_draft_flusher())
    # Give ChatCompletionStream's native SSE idle watchdog slight precedence (+0.25s) while still catching silent hangs.
    outer_idle_timeout = idle_timeout + 0.25
    stream_cfg = {
        **cfg,
        "output_limit": allowance,
        "report_usage": True,
        "allow_length_finish": not bool(artifact),
        "stream_idle_timeout": idle_timeout,
        "_on_stream_activity": mark_activity,
        "_on_tool_call_delta": on_tool_call_delta,
        **({"_four_zone_ctx": fz_ctx_payload} if fz_ctx_payload else {}),
    }
    operation = asyncio.create_task(adapter.complete(
        messages, cfg=stream_cfg,
        tools=tools, tool_choice=tool_choice, stream=True, on_content=partial, on_reasoning=thinking,
        timeout=idle_timeout, total_timeout=total_cap, first_content_timeout=idle_timeout,
        billing_scope=BillingScope(ws_id, f"study_message:{message_id}:attempt:{attempt}"),
        meta_sink=attempt_meta, prompt_cache_key=f"cp:study:{ws_id}:{sess_id}",
    ))
    timed_out = False
    try:
        while not operation.done():
            now = time.monotonic()
            rem = fuse.remaining_wall_seconds(now=now)
            idle_rem = outer_idle_timeout - (now - last_activity_at)
            if rem <= 0.0:
                attempt_meta.setdefault("stream_error", "wall_time_exhausted")
                raise TimeoutError
            if idle_rem <= 0.0:
                attempt_meta.setdefault("stream_error", "stream_idle_timeout")
                raise TimeoutError
            wait_slice = min(1.0, max(0.01, rem), max(0.01, idle_rem))
            done, _ = await asyncio.wait({operation}, timeout=wait_slice)
            if not done:
                now = time.monotonic()
                if fuse.remaining_wall_seconds(now=now) <= 0.0:
                    attempt_meta.setdefault("stream_error", "wall_time_exhausted")
                    raise TimeoutError
                if (now - last_activity_at) >= outer_idle_timeout:
                    attempt_meta.setdefault("stream_error", "stream_idle_timeout")
                    raise TimeoutError
                if (now - last_db_check) >= _LEASE_CHECK_INTERVAL_SECONDS:
                    last_db_check = now
                    if fuse.cancel_check is not None:
                        if await fuse.is_cancelled():
                            raise InterruptedError
                    elif not await ports.is_turn_lease_active(message_id=message_id, attempt=attempt):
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
        tail_chunk = dsml_filter.flush()
        if tail_chunk:
            fragments.append(tail_chunk)
            raw_accum += tail_chunk
            _emit_round_text_delta()
        if timeline is not None:
            timeline.finish_thought(timeline_round)
            if round_emitted_text[0]:
                timeline.finish_text(timeline_round)
        flush_stopped = True
        flush_signal.set()
        flusher_task.cancel()
        await asyncio.gather(flusher_task, return_exceptions=True)
    if flusher_interrupted:
        raise InterruptedError
    if dsml_filter.stripped:
        attempt_meta["dsml_stripped"] = True
        if result is not None and isinstance(getattr(result, "meta", None), dict):
            result.meta.setdefault("dsml_stripped", True)
    if timed_out or result is None:
        result = LLMCallResult(ok=False, error={"kind": "timeout"}, meta=attempt_meta)
    else:
        prompt_processed = bool(result.ok) or int(((result.usage or {}).get("prompt_tokens") or 0)) > 0
        if fz is not None and prompt_processed:
            turn["_last_call_four_zone_fp"] = fz.to_intra_turn_fp()
            if not same_turn_fz:
                turn["last_four_zone_fp_to_save"] = fz.to_session_fp()
                trace["four_zone"] = fz.to_span_dict()
        coach_dict = turn.get("coach") if isinstance(turn.get("coach"), dict) else {}
        row_ctx = getattr(row, "context", None)
        turn_lang = (
            coach_dict.get("response_language")
            or turn.get("language")
            or (row_ctx.get("language") if isinstance(row_ctx, dict) else None)
            or "zh-CN"
        )
        result = _append_length_continuation_note(result, artifact=artifact, language=str(turn_lang))
    return result, fragments


def record_call_telemetry(trace_dict: dict[str, Any], target_call: dict[str, Any], res: LLMCallResult) -> None:
    """Populate token, cache, 4-zone, reasoning, latency, and finish metrics on `target_call` and trace aggregate."""
    res_meta = res.meta or {}
    refined_pbz = res_meta.get("prefix_break_zone") or target_call.get("prefix_break_zone")
    exp_cacheable = res_meta.get("expected_cacheable_tokens")
    if exp_cacheable is None:
        exp_cacheable = target_call.get("expected_cacheable_tokens")
    target_call.update(
        cost=res_meta.get("cost_cny"), cost_basis=res_meta.get("cost_basis", "unknown"),
        billing_call_id=res_meta.get("billing_call_id"), usage=res.usage,
        reported_model=res_meta.get("reported_model"), first_reasoning_ms=res_meta.get("first_reasoning_ms"),
        first_token_ms=res_meta.get("first_content_ms"),
        first_nonwhitespace_content_ms=res_meta.get("first_nonwhitespace_content_ms"),
        reasoning_tokens=res_meta.get("reasoning_tokens"),
        cached_tokens=res_meta.get("cached_tokens", 0),
        cache_creation_tokens=res_meta.get("cache_creation_tokens", 0),
        cache_hit_rate=res_meta.get("cache_hit_rate"), cache_savings_cny=res_meta.get("cache_savings_cny"),
        cache_control_applied=bool(res_meta.get("cache_control_applied")), finish_reason=res.finish_reason,
        prompt_bundle_version=res_meta.get("prompt_bundle_version"),
        prompt_sha256=res_meta.get("prompt_sha256"),
        tool_schema_sha256=res_meta.get("tool_schema_sha256"),
        prefix_break_zone=refined_pbz,
        expected_cacheable_tokens=exp_cacheable,
        error_kind=(res.error or {}).get("kind") if isinstance(res.error, dict) else None,
    )
    if isinstance(target_call.get("four_zone"), dict) and refined_pbz:
        target_call["four_zone"] = {**target_call["four_zone"], "prefix_break_zone": refined_pbz}
    if isinstance(trace_dict.get("four_zone"), dict) and refined_pbz and len(trace_dict.get("calls") or ()) == 1:
        trace_dict["four_zone"] = {**trace_dict["four_zone"], "prefix_break_zone": refined_pbz}
    calls_list = trace_dict.get("calls") or []
    prompt_sum = sum(int(((c.get("usage") or {}).get("prompt_tokens")) or 0) for c in calls_list)
    cached_sum = sum(int(c.get("cached_tokens") or 0) for c in calls_list)
    exp_sum = sum(int(c.get("expected_cacheable_tokens") or 0) for c in calls_list if (c.get("expected_cacheable_tokens") or 0) > 0)
    warm_cached_sum = sum(
        min(int(c.get("cached_tokens") or 0), int(c.get("expected_cacheable_tokens") or 0))
        for c in calls_list
        if (c.get("expected_cacheable_tokens") or 0) > 0
    )
    savings_sum = round(sum(float(c.get("cache_savings_cny") or 0.0) for c in calls_list), 9)
    trace_dict["prefix_cache"] = {
        "prompt_tokens": prompt_sum, "cached_tokens": cached_sum,
        "expected_cacheable_tokens": exp_sum,
        "cache_hit_rate": round(cached_sum / prompt_sum, 4) if prompt_sum > 0 else None,
        "effective_cache_hit_rate": round(min(1.0, warm_cached_sum / exp_sum), 4) if exp_sum > 0 else None,
        "cache_savings_cny": savings_sum,
    }


__all__ = [
    "DEFAULT_LIVE_PUSH_SECONDS",
    "_COMPLETE_STUDY_FENCE_RE",
    "_OPEN_STUDY_FENCE_RE",
    "_visible_stream_text",
    "record_call_telemetry",
    "run_stream_attempt",
]
