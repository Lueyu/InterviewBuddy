"""Unified SOTA session note compiler package (single-pass, Map-Reduce, and watermark incremental merge)."""
from __future__ import annotations

from app.domains.study.note_compiler.engine import (
    MAP_CHUNK_TOKEN_BUDGET,
    MAP_MAX_CONCURRENCY,
    MAX_COMPILE_MESSAGES,
    OUTER_COMPILE_TIMEOUT_SECONDS,
    REDUCE_MIN_BUDGET_SECONDS,
    SINGLE_PASS_TOKEN_BUDGET,
    CompiledNoteResult,
    ExistingNoteContext,
    NoteCompileError,
    compile_session_note,
)
from app.domains.study.note_compiler.grounding import (
    CompiledMarkdownResult,
    extract_title_and_body,
    finalize_compiled_markdown,
    strip_outer_markdown_fence,
)
from app.domains.study.note_compiler.llm_runner import (
    MAX_LENGTH_CONTINUATIONS,
    PROFILE_OUTPUT_FUSES,
    resolve_compile_output_limit,
    stitch_markdown_continuation,
)
from app.domains.study.note_compiler.prompts import (
    COMPILER_PROMPT_VERSION,
    NoteCompileMode,
    NoteCompileProfile,
    build_compile_system_prompt,
)
from app.domains.study.note_compiler.transcript import (
    build_snapshot_entries,
    chunk_entries_by_token_budget,
    count_entry_tokens,
    estimate_transcript_tokens,
    extract_blocks_text,
    format_entry_for_llm,
    normalize_for_match,
    select_active_branch_messages,
    slice_incremental_entries,
)

__all__ = [
    "COMPILER_PROMPT_VERSION",
    "CompiledMarkdownResult",
    "CompiledNoteResult",
    "ExistingNoteContext",
    "MAP_CHUNK_TOKEN_BUDGET",
    "MAP_MAX_CONCURRENCY",
    "MAX_COMPILE_MESSAGES",
    "MAX_LENGTH_CONTINUATIONS",
    "NoteCompileError",
    "NoteCompileMode",
    "NoteCompileProfile",
    "OUTER_COMPILE_TIMEOUT_SECONDS",
    "PROFILE_OUTPUT_FUSES",
    "REDUCE_MIN_BUDGET_SECONDS",
    "SINGLE_PASS_TOKEN_BUDGET",
    "build_compile_system_prompt",
    "build_snapshot_entries",
    "chunk_entries_by_token_budget",
    "compile_session_note",
    "count_entry_tokens",
    "estimate_transcript_tokens",
    "extract_blocks_text",
    "extract_title_and_body",
    "finalize_compiled_markdown",
    "format_entry_for_llm",
    "normalize_for_match",
    "resolve_compile_output_limit",
    "select_active_branch_messages",
    "slice_incremental_entries",
    "stitch_markdown_continuation",
    "strip_outer_markdown_fence",
]
