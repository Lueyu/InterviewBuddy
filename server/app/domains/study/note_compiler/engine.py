"""Unified adaptive note compilation engine: single-pass, Map-Reduce, and watermark incremental merge."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.llm.adapter import AgentAdapter, extract_usage_total_tokens, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.domains.study.note_compiler.grounding import finalize_compiled_markdown
from app.domains.study.note_compiler.prompts import (
    NoteCompileMode,
    NoteCompileProfile,
    build_compile_system_prompt,
)
from app.domains.study.note_compiler.transcript import (
    chunk_entries_by_token_budget,
    estimate_transcript_tokens,
    format_entry_for_llm,
    slice_incremental_entries,
)
from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message
from app.platform.security.outbound import OutboundPolicyError

log = logging.getLogger(__name__)

# Calibrated threshold separating holistic single-pass compilation from chunked Map-Reduce.
SINGLE_PASS_TOKEN_BUDGET = 24_000
MAP_CHUNK_TOKEN_BUDGET = 10_000
MAP_MAX_CONCURRENCY = 3
MAX_COMPILE_MESSAGES = 500
OUTER_COMPILE_TIMEOUT_SECONDS = 210.0
REDUCE_MIN_BUDGET_SECONDS = 45.0

CompileStrategy = Literal["single_pass", "incremental", "map_reduce"]


class NoteCompileError(ValueError):
    """Explicit, non-silent compilation failure carrying a machine-readable reason code."""

    def __init__(self, code: str, message: str, *, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class ExistingNoteContext:
    """Previously saved note state used for watermark incremental merge or dedup."""

    title: str
    body: str
    covered_message_ids: tuple[int, ...] = ()
    sources: tuple[dict[str, Any], ...] = ()
    is_user_edited: bool = False
    session_all_message_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class CompiledNoteResult:
    title: str
    body: str
    sources: list[dict[str, Any]]
    model: str | None
    tokens_used: int
    strategy: CompileStrategy
    message_ids: list[int]
    covered_until_message_id: int | None
    chunk_count: int
    generation_mode: Literal["llm", "preserved_user_edits"] = "llm"


def _format_pinned_facts(pinned_facts: Sequence[Mapping[str, Any]] | None, language: Locale) -> str:
    if not pinned_facts:
        return ""
    lines: list[str] = []
    for fact in pinned_facts[:20]:
        stmt = str(fact.get("statement") or "").strip()
        if not stmt:
            continue
        cat = str(fact.get("category") or "").strip()
        lines.append(f"- [{cat}] {stmt}" if cat else f"- {stmt}")
    if not lines:
        return ""
    header = "Durable session constraints & decisions (Pinned Facts):" if language == "en" else "会话已钉住的关键约束与反转决定："
    return header + "\n" + "\n".join(lines)


def _join_entries(entries: Sequence[Mapping[str, Any]], language: Locale) -> str:
    return "\n\n".join(format_entry_for_llm(item, language=language) for item in entries)


async def _call_llm_markdown(
    *,
    system_prompt: str,
    user_payload: str,
    cfg: Mapping[str, Any],
    output_limit: int,
    timeout_seconds: float,
    billing_scope: BillingScope | None,
    session: Any,
    span_name: str,
    language: Locale,
) -> tuple[str, str | None, int]:
    run_cfg = {
        **cfg,
        "output_limit": output_limit,
        "thinking": "disabled",
        "thinking_mode": "disabled",
        "enable_thinking": False,
    }
    adapter = AgentAdapter()
    per_call_timeout = max(8.0, float(timeout_seconds))
    inner_total = max(5.0, per_call_timeout - 2.0)
    inner_step = max(5.0, min(inner_total, per_call_timeout - 8.0))
    try:
        res = await asyncio.wait_for(
            adapter.complete(
                prompt_messages(system_prompt, user_payload),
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
        if res.finish_reason == "length":
            raise NoteCompileError("LENGTH_LIMIT", localized_message("note.limit", language))
        err_msg = (res.error or {}).get("message") if isinstance(res.error, Mapping) else None
        raise NoteCompileError(
            "PROVIDER_ERROR",
            err_msg or localized_message("errors.the_model_returned_incomplete_content_try_again", language),
        )

    content = (res.content or "").strip()
    if not content:
        if res.finish_reason == "length":
            raise NoteCompileError("LENGTH_LIMIT", localized_message("note.limit", language))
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
    return content, (str(model_name) if model_name else None), tokens


async def _run_map_phase(
    chunks: Sequence[Sequence[Mapping[str, Any]]],
    *,
    profile: NoteCompileProfile,
    language: Locale,
    cfg: Mapping[str, Any],
    billing_scope: BillingScope | None,
    session: Any,
    deadline_monotonic: float,
) -> tuple[list[str], str | None, int]:
    """Run bounded parallel MAP extraction while reserving budget for REDUCE finalization."""
    map_system = build_compile_system_prompt(profile, "map", language)
    sem = asyncio.Semaphore(MAP_MAX_CONCURRENCY)
    total_chunks = len(chunks)

    async def _map_one(idx: int, chunk: Sequence[Mapping[str, Any]]) -> tuple[int, str, str | None, int]:
        async with sem:
            remaining = deadline_monotonic - time.monotonic() - REDUCE_MIN_BUDGET_SECONDS
            if remaining < 12.0:
                raise NoteCompileError(
                    "TIMEOUT",
                    localized_message("errors.the_model_timed_out_or_returned_an_incomplete_response", language),
                )
            header = (
                f"Segment {idx + 1}/{total_chunks} (chronological order):\n\n"
                if language == "en"
                else f"第 {idx + 1}/{total_chunks} 段（按时间先后顺序）：\n\n"
            )
            text, model_name, tokens = await _call_llm_markdown(
                system_prompt=map_system,
                user_payload=header + _join_entries(chunk, language),
                cfg=cfg,
                output_limit=2200,
                timeout_seconds=min(75.0, remaining),
                billing_scope=billing_scope,
                session=None,  # Never share a single AsyncSession across concurrent MAP coroutines.
                span_name=f"note_compile_map_{idx + 1}",
                language=language,
            )
            return idx, text, model_name, tokens

    tasks = [asyncio.create_task(_map_one(i, ch)) for i, ch in enumerate(chunks)]
    try:
        results = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    results.sort(key=lambda item: item[0])
    digests = [r[1] for r in results]
    model_used = next((r[2] for r in results if r[2]), None)
    tokens_sum = sum(r[3] for r in results)
    return digests, model_used, tokens_sum


def _compose_user_payload(
    *,
    mode: NoteCompileMode,
    profile: NoteCompileProfile,
    language: Locale,
    transcript_body: str,
    lesson_title: str | None = None,
    existing_note: ExistingNoteContext | None = None,
    existing_personal_notes_md: str = "",
    pinned_facts: Sequence[Mapping[str, Any]] | None = None,
    focus_message_id: int | None = None,
) -> str:
    sections: list[str] = []
    if lesson_title:
        sections.append(f"Lesson / Session Topic: {lesson_title}" if language == "en" else f"当前主题：{lesson_title}")

    facts_block = _format_pinned_facts(pinned_facts, language)
    if facts_block:
        sections.append(facts_block)

    if mode == "incremental" and existing_note is not None:
        header = (
            f"CURRENT NOTE (preserve user edits intact):\n# {existing_note.title}\n\n{existing_note.body}"
            if language == "en"
            else f"当前生效笔记（请完整保留用户手写内容与批注）：\n# {existing_note.title}\n\n{existing_note.body}"
        )
        sections.append(header)
    elif profile == "curriculum" and existing_personal_notes_md.strip():
        clipped = existing_personal_notes_md.strip()[-5000:]
        sections.append(
            f"Existing personal notes (dedup reference only):\n{clipped}"
            if language == "en"
            else f"已有个人笔记（仅供去重参考）：\n{clipped}"
        )

    if focus_message_id is not None:
        sections.append(
            "Focus primarily on the message marked [FOCUS]; treat surrounding turns as context."
            if language == "en"
            else "重点围绕标记 [FOCUS] 的那条消息提炼，其余对话仅作上下文与后续纠正参考。"
        )

    body_label = {
        ("incremental", "en"): "NEW CONVERSATION TURNS (since last note update):\n",
        ("incremental", "zh-CN"): "上次整理之后的新增对话回合：\n",
        ("reduce", "en"): "CHRONOLOGICAL SEGMENT DIGESTS:\n",
        ("reduce", "zh-CN"): "按时间排序的分段提炼摘要：\n",
    }.get((mode, language), "Conversation:\n" if language == "en" else "完整对话记录（按时间排序）：\n")
    sections.append(body_label + transcript_body)
    return "\n\n---\n\n".join(sections)


async def compile_session_note(
    snapshot: Sequence[Mapping[str, Any]],
    *,
    profile: NoteCompileProfile = "session",
    language: Locale = "zh-CN",
    cfg: Mapping[str, Any] | None,
    billing_scope: BillingScope | None = None,
    session: Any = None,
    fallback_title: str = "学习笔记",
    lesson_title: str | None = None,
    existing_note: ExistingNoteContext | None = None,
    existing_personal_notes_md: str = "",
    pinned_facts: Sequence[Mapping[str, Any]] | None = None,
    force_full: bool = False,
    focus_message_id: int | None = None,
    single_pass_token_budget: int = SINGLE_PASS_TOKEN_BUDGET,
    map_chunk_token_budget: int = MAP_CHUNK_TOKEN_BUDGET,
    timeout_seconds: float = OUTER_COMPILE_TIMEOUT_SECONDS,
    on_stage: Callable[[str], None] | None = None,
) -> CompiledNoteResult:
    """Compile an active-branch session snapshot into grounded Markdown via the adaptive SOTA pipeline."""
    if not snapshot:
        raise NoteCompileError(
            "EMPTY_SESSION",
            localized_message("errors.this_session_has_no_complete_messages_to_organize_yet", language),
            status_code=409,
        )
    if not isinstance(cfg, Mapping) or not cfg.get("provider") or not cfg.get("api_key"):
        raise NoteCompileError(
            "NO_MODEL",
            localized_message("errors.no_model_is_configured_for_this_study_tier_check", language),
            status_code=503,
        )

    def _emit(stage: str) -> None:
        if on_stage is not None:
            try:
                on_stage(stage)
            except Exception:
                pass

    _emit("preparing")
    entries = [dict(item) for item in snapshot[-MAX_COMPILE_MESSAGES:]]
    model_hint = str(cfg.get("model") or "") or None
    deadline = time.monotonic() + max(30.0, float(timeout_seconds))
    output_limit = 3200 if profile == "curriculum" else 6000
    total_tokens_used = 0
    model_used: str | None = model_hint
    chunk_count = 1

    # Decide between watermark incremental merge vs full compilation (single-pass or Map-Reduce).
    use_incremental = (
        profile in ("session", "voice")
        and existing_note is not None
        and bool(existing_note.body.strip())
        and bool(existing_note.covered_message_ids)
        and not force_full
        and focus_message_id is None
    )

    strategy: CompileStrategy = "single_pass"
    raw_markdown = ""

    if use_incremental and existing_note is not None:
        covered, new_turns, anchor = slice_incremental_entries(
            entries,
            existing_note.covered_message_ids,
            session_all_ids=existing_note.session_all_message_ids or None,
        )
        if covered and not new_turns and existing_note.is_user_edited:
            # No new messages since watermark and user manually edited the note: never wipe manual
            # edits via a non-force_full compile; return preserved content explicitly.
            _emit("verifying")
            msg_ids = [int(item["id"]) for item in entries if isinstance(item.get("id"), int)]
            return CompiledNoteResult(
                title=(existing_note.title or fallback_title or "学习笔记")[:160],
                body=existing_note.body,
                sources=[dict(s) for s in existing_note.sources],
                model=model_used,
                tokens_used=0,
                strategy="incremental",
                message_ids=msg_ids,
                covered_until_message_id=max(msg_ids) if msg_ids else None,
                chunk_count=0,
                generation_mode="preserved_user_edits",
            )
        if covered and new_turns:
            delta_entries = ([anchor] if anchor else []) + new_turns
            existing_tokens = int(DEFAULT_TOKEN_COUNTER.count_text(existing_note.body, model=model_hint).tokens)
            delta_tokens = estimate_transcript_tokens(delta_entries, language=language, model=model_hint)
            strategy = "incremental"
            if existing_tokens + delta_tokens > single_pass_token_budget and len(delta_entries) > 2:
                _emit("mapping")
                chunks = chunk_entries_by_token_budget(
                    delta_entries,
                    max_chunk_tokens=map_chunk_token_budget,
                    overlap_turns=1,
                    language=language,
                    model=model_hint,
                )
                chunk_count = len(chunks)
                digests, map_model, map_tokens = await _run_map_phase(
                    chunks,
                    profile=profile,
                    language=language,
                    cfg=cfg,
                    billing_scope=billing_scope,
                    session=session,
                    deadline_monotonic=deadline,
                )
                total_tokens_used += map_tokens
                model_used = map_model or model_used
                transcript_body = "\n\n".join(f"### Segment {i + 1}\n{d}" for i, d in enumerate(digests))
            else:
                transcript_body = _join_entries(delta_entries, language)

            _emit("merging")
            remaining = max(REDUCE_MIN_BUDGET_SECONDS, deadline - time.monotonic())
            raw_markdown, merge_model, merge_tokens = await _call_llm_markdown(
                system_prompt=build_compile_system_prompt(profile, "incremental", language),
                user_payload=_compose_user_payload(
                    mode="incremental",
                    profile=profile,
                    language=language,
                    transcript_body=transcript_body,
                    lesson_title=lesson_title,
                    existing_note=existing_note,
                    pinned_facts=pinned_facts,
                ),
                cfg=cfg,
                output_limit=output_limit,
                timeout_seconds=remaining,
                billing_scope=billing_scope,
                session=session,
                span_name="note_compile_incremental",
                language=language,
            )
            total_tokens_used += merge_tokens
            model_used = merge_model or model_used

    if not raw_markdown:
        # Full compilation path: threshold-gated single-pass vs chunked Map-Reduce.
        transcript_tokens = estimate_transcript_tokens(entries, language=language, model=model_hint)
        if transcript_tokens <= single_pass_token_budget or len(entries) <= 2:
            strategy = "single_pass"
            _emit("synthesizing")
            remaining = max(25.0, deadline - time.monotonic())
            raw_markdown, sp_model, sp_tokens = await _call_llm_markdown(
                system_prompt=build_compile_system_prompt(profile, "full", language),
                user_payload=_compose_user_payload(
                    mode="full",
                    profile=profile,
                    language=language,
                    transcript_body=_join_entries(entries, language),
                    lesson_title=lesson_title,
                    existing_personal_notes_md=existing_personal_notes_md,
                    pinned_facts=pinned_facts,
                    focus_message_id=focus_message_id,
                ),
                cfg=cfg,
                output_limit=output_limit,
                timeout_seconds=remaining,
                billing_scope=billing_scope,
                session=session,
                span_name="note_compile_single_pass",
                language=language,
            )
            total_tokens_used += sp_tokens
            model_used = sp_model or model_used
        else:
            strategy = "map_reduce"
            _emit("mapping")
            chunks = chunk_entries_by_token_budget(
                entries,
                max_chunk_tokens=map_chunk_token_budget,
                overlap_turns=1,
                language=language,
                model=model_hint,
            )
            chunk_count = len(chunks)
            digests, map_model, map_tokens = await _run_map_phase(
                chunks,
                profile=profile,
                language=language,
                cfg=cfg,
                billing_scope=billing_scope,
                session=session,
                deadline_monotonic=deadline,
            )
            total_tokens_used += map_tokens
            model_used = map_model or model_used

            _emit("reducing")
            remaining = max(REDUCE_MIN_BUDGET_SECONDS, deadline - time.monotonic())
            digest_payload = "\n\n".join(
                (f"### Segment {i + 1}\n{d}" if language == "en" else f"### 第 {i + 1} 段摘要\n{d}")
                for i, d in enumerate(digests)
            )
            raw_markdown, red_model, red_tokens = await _call_llm_markdown(
                system_prompt=build_compile_system_prompt(profile, "reduce", language),
                user_payload=_compose_user_payload(
                    mode="reduce",
                    profile=profile,
                    language=language,
                    transcript_body=digest_payload,
                    lesson_title=lesson_title,
                    existing_personal_notes_md=existing_personal_notes_md,
                    pinned_facts=pinned_facts,
                    focus_message_id=focus_message_id,
                ),
                cfg=cfg,
                output_limit=output_limit,
                timeout_seconds=remaining,
                billing_scope=billing_scope,
                session=session,
                span_name="note_compile_reduce",
                language=language,
            )
            total_tokens_used += red_tokens
            model_used = red_model or model_used

    _emit("verifying")
    try:
        finalized = finalize_compiled_markdown(
            raw_markdown,
            entries,
            language=language,
            fallback_title=(existing_note.title if existing_note and existing_note.title else fallback_title),
            require_grounding=(profile != "curriculum"),
            strip_title_heading=(profile != "curriculum"),
            prior_sources=(existing_note.sources if existing_note else None),
        )
    except ValueError as exc:
        reason = str(exc)
        if reason == "UNGROUNDED_CITATIONS":
            raise NoteCompileError(
                "UNGROUNDED_CITATIONS",
                localized_message("errors.the_citation_differs_from_the_original_message_try_organizing", language),
            ) from exc
        raise NoteCompileError(
            "EMPTY_OUTPUT",
            localized_message("errors.the_model_returned_incomplete_content_try_again", language),
        ) from exc

    msg_ids = [int(item["id"]) for item in entries if isinstance(item.get("id"), int)]
    return CompiledNoteResult(
        title=finalized.title,
        body=finalized.body,
        sources=finalized.sources,
        model=model_used,
        tokens_used=total_tokens_used,
        strategy=strategy,
        message_ids=msg_ids,
        covered_until_message_id=(max(msg_ids) if msg_ids else None),
        chunk_count=chunk_count,
    )
