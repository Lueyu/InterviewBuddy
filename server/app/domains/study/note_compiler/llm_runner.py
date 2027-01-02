"""Bounded Markdown LLM execution & seamless length-limit continuation for note compilation."""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Mapping
from typing import Any

from app.ai.llm.adapter import extract_usage_total_tokens, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.config import get_settings
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message
from app.platform.security.outbound import OutboundPolicyError

MAX_LENGTH_CONTINUATIONS = 2
MIN_CONTINUATION_BUDGET_SECONDS = 10.0


class NoteCompileError(ValueError):
    """Explicit, non-silent compilation failure carrying a machine-readable reason code."""

    def __init__(self, code: str, message: str, *, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def resolve_compile_output_limit(cfg: Mapping[str, Any] | None, *, profile: str = "session") -> int:
    """Resolve per-call output limit from model capability or deployment ceiling without magic profile clamps."""
    del profile  # Retained for caller compatibility; outer TurnFuse/settings own output ceilings.
    raw_cfg_limit = cfg.get("output_limit") if isinstance(cfg, Mapping) else None
    if isinstance(raw_cfg_limit, int) and not isinstance(raw_cfg_limit, bool) and raw_cfg_limit > 0:
        return raw_cfg_limit
    global_cap = int(getattr(get_settings(), "private_llm_max_output_tokens", 12000) or 12000)
    return max(1, global_cap)


def _classify_truncation_error(res: Any, language: Locale) -> NoteCompileError | None:
    """Classify output truncation vs reasoning exhaustion without collapsing into PROVIDER_ERROR."""
    meta = res.meta if isinstance(getattr(res, "meta", None), Mapping) else {}
    err = res.error if isinstance(getattr(res, "error", None), Mapping) else {}
    err_kind = str(err.get("kind") or "").strip().lower()
    stream_err = str(meta.get("stream_error") or "").strip().lower()
    finish = str(getattr(res, "finish_reason", None) or meta.get("finish_reason") or "").strip().lower()
    raw_rc = meta.get("reasoning_chars")
    reasoning_chars = raw_rc if isinstance(raw_rc, int) and not isinstance(raw_rc, bool) else 0
    has_content = bool((getattr(res, "content", None) or "").strip())
    if finish == "length" or err_kind == "output_truncated" or stream_err == "output_truncated":
        if not has_content and reasoning_chars > 0:
            return NoteCompileError("REASONING_EXHAUSTED", localized_message("note.limit", language))
        return NoteCompileError("LENGTH_LIMIT", localized_message("note.limit", language))
    if not has_content and stream_err == "empty_content" and reasoning_chars > 0:
        return NoteCompileError("REASONING_EXHAUSTED", localized_message("note.limit", language))
    return None


_FENCE_LINE_RE = re.compile(r"^\s*(?:```|~~~)")
_ATX_HEADING_RE = re.compile(r"^#{1,6}\s")


def _in_unclosed_fence(text: str) -> bool:
    fence_lines = sum(1 for line in text.splitlines() if _FENCE_LINE_RE.match(line))
    return (fence_lines % 2) == 1


def stitch_markdown_continuation(existing: str, continuation: str) -> str:
    """Seamlessly stitch a continuation chunk onto truncated Markdown without duplicating boundaries."""
    base = existing or ""
    cont = continuation or ""
    if not cont.strip():
        return base
    if not base:
        return cont.strip()

    # Trim leading newlines from continuation only when checking overlap against a line-ended base,
    # keeping exact inline spacing when cut mid-sentence.
    probe = cont.lstrip("\r\n") if base.endswith("\n") else cont
    max_overlap = min(len(base), len(probe), 400)
    overlap = 0
    for k in range(max_overlap, 5, -1):
        if base.endswith(probe[:k]):
            overlap = k
            break

    tail = probe[overlap:] if overlap > 0 else cont
    if not tail:
        return base

    if base.endswith("\n") or tail.startswith("\n"):
        return base + tail

    stripped_tail = tail.lstrip(" ")
    if _in_unclosed_fence(base):
        if _FENCE_LINE_RE.match(stripped_tail):
            return base + "\n" + tail
        return base + tail

    last_line = base.rsplit("\n", 1)[-1]
    in_inline_code = (last_line.count("`") % 2) == 1
    if in_inline_code:
        return base + tail

    is_block_starter = bool(
        _ATX_HEADING_RE.match(stripped_tail)
        or _FENCE_LINE_RE.match(stripped_tail)
        or stripped_tail.startswith(("- ", "* ", "> "))
        or (stripped_tail.startswith("|") and not last_line.lstrip().startswith("|") and "|" not in last_line)
    )
    if is_block_starter:
        return base + "\n" + tail
    return base + tail


def _continuation_prompt(language: Locale) -> str:
    if language == "en":
        return (
            "Your previous Markdown note was cut off at the output token limit. "
            "Continue STRICTLY from the exact cut-off point without repeating already-written headings or bullets. "
            "Close any open code block, list, or table cleanly, keep remaining points concise and high-density, "
            "and preserve only valid `[#ID]` anchors from the original conversation."
        )
    return (
        "你上一段 Markdown 笔记因输出长度上限被截断。"
        "请**严格从被截断的精确位置无缝续写**，不要重复已经输出过的标题或要点；"
        "妥善闭合未结束的代码块/列表/表格，将剩余核心要点高密度收口，并只保留原对话中合法的 `[#消息ID]` 锚点。"
    )


async def _invoke_once(
    *,
    adapter: Any,
    messages: list[dict[str, Any]],
    run_cfg: dict[str, Any],
    timeout_seconds: float,
    billing_scope: BillingScope | None,
    session: Any,
    span_name: str,
    language: Locale,
) -> tuple[Any, str, str | None, int]:
    per_call_timeout = max(8.0, float(timeout_seconds))
    inner_total = max(5.0, per_call_timeout - 2.0)
    inner_step = max(5.0, min(inner_total, per_call_timeout - 8.0))
    try:
        res = await asyncio.wait_for(
            adapter.complete(
                messages,
                cfg=run_cfg,
                timeout=inner_step,
                stream=True,
                total_timeout=inner_total,
                billing_scope=billing_scope,
                session=session,
                span_name=span_name,
            ),
            timeout=per_call_timeout,
        )
    except (BudgetPolicyError, OutboundPolicyError):
        raise
    except TimeoutError as exc:
        raise NoteCompileError(
            "TIMEOUT",
            localized_message("errors.the_model_timed_out_or_returned_an_incomplete_response", language),
        ) from exc

    if not res.ok:
        trunc_err = _classify_truncation_error(res, language)
        if trunc_err is not None:
            raise trunc_err
        err_kind = res.error.get("kind") if isinstance(res.error, Mapping) else None
        if err_kind == "timeout":
            raise NoteCompileError(
                "TIMEOUT",
                localized_message("errors.the_model_timed_out_or_returned_an_incomplete_response", language),
            )
        err_msg = (res.error or {}).get("message") if isinstance(res.error, Mapping) else None
        raise NoteCompileError(
            "PROVIDER_ERROR",
            err_msg or localized_message("errors.the_model_returned_incomplete_content_try_again", language),
        )

    raw_content = res.content or ""
    if not raw_content.strip():
        trunc_err = _classify_truncation_error(res, language)
        if trunc_err is not None:
            raise trunc_err
        raise NoteCompileError(
            "EMPTY_OUTPUT",
            localized_message("errors.the_model_returned_incomplete_content_try_again", language),
        )
    model_name = (
        (res.meta or {}).get("reported_model")
        or (res.meta or {}).get("requested_model")
        or run_cfg.get("model")
    )
    tokens = int(extract_usage_total_tokens(res.usage) or 0)
    return res, raw_content, (str(model_name) if model_name else None), tokens


async def call_llm_markdown(
    *,
    adapter_cls: type[Any],
    system_prompt: str,
    user_payload: str,
    cfg: Mapping[str, Any],
    output_limit: int,
    timeout_seconds: float,
    billing_scope: BillingScope | None,
    session: Any,
    span_name: str,
    language: Locale,
    max_continuations: int = MAX_LENGTH_CONTINUATIONS,
) -> tuple[str, str | None, int]:
    """Call LLM for Markdown prose with `allow_length_finish=True` and bounded auto-continuation.

    Never silently returns half-truncated Markdown: if `finish_reason == "length"`, performs up to
    `max_continuations` bounded follow-up turns within the remaining wall-clock budget and raises
    explicit `NoteCompileError("LENGTH_LIMIT", ...)` only when still incomplete.
    """
    run_cfg = {
        **cfg,
        "output_limit": output_limit,
        "allow_length_finish": True,
        "thinking": "disabled",
        "thinking_mode": "disabled",
        "enable_thinking": False,
    }
    adapter = adapter_cls()
    deadline = time.monotonic() + max(8.0, float(timeout_seconds))
    initial_messages = prompt_messages(system_prompt, user_payload)
    res, accumulated, model_name, total_tokens = await _invoke_once(
        adapter=adapter,
        messages=initial_messages,
        run_cfg=run_cfg,
        timeout_seconds=timeout_seconds,
        billing_scope=billing_scope,
        session=session,
        span_name=span_name,
        language=language,
    )

    if res.finish_reason != "length":
        return accumulated.strip(), model_name, total_tokens

    # Bounded continuation when model/provider hits max_tokens mid-Markdown.
    cont_prompt = _continuation_prompt(language)
    for attempt in range(1, max(0, int(max_continuations)) + 1):
        remaining = deadline - time.monotonic()
        if remaining < MIN_CONTINUATION_BUDGET_SECONDS:
            break
        cont_messages = [
            *initial_messages,
            {"role": "assistant", "content": accumulated},
            {"role": "user", "content": cont_prompt},
        ]
        cont_res, cont_raw, cont_model, cont_tokens = await _invoke_once(
            adapter=adapter,
            messages=cont_messages,
            run_cfg=run_cfg,
            timeout_seconds=remaining,
            billing_scope=billing_scope,
            session=session,
            span_name=f"{span_name}_cont_{attempt}",
            language=language,
        )
        total_tokens += cont_tokens
        model_name = cont_model or model_name
        accumulated = stitch_markdown_continuation(accumulated, cont_raw)
        if cont_res.finish_reason != "length":
            return accumulated.strip(), model_name, total_tokens

    raise NoteCompileError("LENGTH_LIMIT", localized_message("note.limit", language))
