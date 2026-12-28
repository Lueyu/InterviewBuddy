"""Stdio entrypoint and default bindings for InterviewBuddy's 5-tool MCP evidence server (W2-B)."""
from __future__ import annotations

import asyncio
import hashlib
import stat
from typing import Any, Literal

from pydantic import Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.mcp.gateway import register_mcp_domain_validators
from app.ai.harness.mcp.server import (
    McpEvidenceToolBinding,
    register_mcp_evidence_handlers,
    run_stdio_server,
)
from app.ai.harness.tools.registry import AgentToolContext, StrictToolArgs
from app.ai.memory.long_term import get_user_memory
from app.ai.rag import search_bank_paginated
from app.domains.project.sources import is_safe_source_path, redact_source
from app.domains.study.project_evidence import (
    MAX_FILE_BYTES,
    Search,
    _allowed_path,
    _checkout,
    _linked,
    _open_directory,
    _read_file,
    _snapshot_files,
    _source_lines,
    collect_project_evidence,
)
from app.models import Project, ProjectAnalysis
from app.models.study_notes import StudyNote, StudyNoteVersion


class SearchBankArgs(StrictToolArgs):
    query: str = Field(min_length=1, max_length=400, description="Keywords or topic to search in library.")
    source_kinds: list[Literal["library_question", "library_interview_set", "library_note", "knowledge_doc"]] | None = None
    limit: int = Field(default=6, ge=1, le=15)
    offset: int = Field(default=0, ge=0, le=200)


class ReadNoteArgs(StrictToolArgs):
    note_id: int = Field(gt=0)
    offset_chars: int = Field(default=0, ge=0, le=200_000)
    max_chars: int = Field(default=4000, ge=200, le=12_000)


class SearchCodeArgs(StrictToolArgs):
    query: str = Field(min_length=1, max_length=300)
    project_id: int | None = Field(default=None, gt=0)
    max_results: int = Field(default=6, ge=1, le=12)


class ReadFileLinesArgs(StrictToolArgs):
    path: str = Field(min_length=1, max_length=300)
    start_line: int = Field(default=1, ge=1, le=50_000)
    end_line: int = Field(default=80, ge=1, le=50_150)
    project_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _check_line_window(self) -> ReadFileLinesArgs:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        if self.end_line - self.start_line > 150:
            raise ValueError("Line window exceeds 150 lines")
        norm = self.path.replace("\\", "/").lstrip("/")
        if not is_safe_source_path(norm) or not _allowed_path(norm):
            raise ValueError(f"Unsafe or disallowed source path: {self.path!r}")
        return self


class GetUserMemoryArgs(StrictToolArgs):
    query: str = Field(default="", max_length=300)
    mtypes: list[str] | None = Field(default=None)
    limit: int = Field(default=6, ge=1, le=15)


async def _exec_search_bank(session: AsyncSession, ctx: AgentToolContext, args: SearchBankArgs) -> dict[str, Any]:
    res = await search_bank_paginated(
        session, ctx.workspace_id, query=args.query, source_kinds=args.source_kinds, limit=args.limit, offset=args.offset
    )
    return {"ok": True, "status": "ok", **res}


async def _exec_read_note(session: AsyncSession, ctx: AgentToolContext, args: ReadNoteArgs) -> dict[str, Any]:
    row = (
        await session.execute(
            select(
                StudyNote.id,
                StudyNote.title,
                StudyNote.updated_at,
                func.coalesce(StudyNoteVersion.plain_text, StudyNoteVersion.body),
            )
            .join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
            .where(StudyNote.id == args.note_id, StudyNote.workspace_id == ctx.workspace_id)
        )
    ).one_or_none()
    if row is None:
        return {"ok": False, "status": "error", "error_code": "note_not_found"}
    n_id, n_title, n_updated, body = row
    full_text = body or ""
    sliced = full_text[args.offset_chars : args.offset_chars + args.max_chars]
    return {
        "ok": True,
        "status": "ok",
        "source_id": f"note:{n_id}",
        "note_id": n_id,
        "title": n_title,
        "offset_chars": args.offset_chars,
        "total_chars": len(full_text),
        "truncated": (args.offset_chars + len(sliced)) < len(full_text),
        "updated_at": n_updated.isoformat() if n_updated else None,
        "content": sliced,
    }


async def _resolve_owned_project(
    session: AsyncSession, ctx: AgentToolContext, requested_project_id: int | None
) -> Project | None:
    target_pid = requested_project_id or ctx.project_id
    if target_pid is not None:
        return await session.scalar(
            select(Project).where(Project.id == target_pid, Project.workspace_id == ctx.workspace_id, Project.archived_at.is_(None))
        )
    rows = (
        await session.scalars(
            select(Project).where(Project.workspace_id == ctx.workspace_id, Project.archived_at.is_(None)).order_by(Project.id.desc()).limit(2)
        )
    ).all()
    return rows[0] if len(rows) == 1 else None


async def _exec_search_code(session: AsyncSession, ctx: AgentToolContext, args: SearchCodeArgs) -> dict[str, Any]:
    proj = await _resolve_owned_project(session, ctx, args.project_id)
    if proj is None:
        return {"ok": False, "status": "error", "error_code": "project_not_bound"}
    excerpts = await collect_project_evidence(session, ctx.workspace_id, list(ctx.skill_ids), proj.id, args.query)
    code_items = [
        e for e in excerpts if str(e.get("kind") or "").startswith("project_") and e.get("kind") not in ("project_gap", "project_profile")
    ][: args.max_results]
    return {"ok": True, "status": "ok", "project_id": proj.id, "project_name": proj.name, "returned": len(code_items), "items": code_items}


def _sync_read_checkout_lines(workspace_id: int, project_id: int, norm_path: str) -> tuple[list[str] | None, str | None, str | None]:
    root = _checkout(workspace_id, project_id)
    if root is None:
        return None, None, None
    try:
        cur = root
        parts = [p for p in norm_path.split("/") if p]
        if not parts:
            return None, None, None
        for idx, part in enumerate(parts):
            cur = cur / part
            info = cur.lstat()
            if _linked(info):
                return None, None, "linked_or_unsafe_path"
            if idx < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
                return None, None, None
            if idx == len(parts) - 1:
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES or info.st_nlink != 1:
                    return None, None, "oversized_or_linked_file"
                with _open_directory(cur.parent) as dir_fd:
                    raw_bytes = _read_file(cur, dir_fd, info, MAX_FILE_BYTES)
                if raw_bytes is None:
                    return None, None, "unreadable_file"
                decoded = raw_bytes.decode("utf-8")
                safe_lines = _source_lines(decoded, set())
                if not safe_lines and decoded.strip():
                    return None, None, "sensitive_or_binary_file_blocked"
                return safe_lines, f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}", None
    except (OSError, UnicodeError, ValueError):
        return None, None, None
    return None, None, None


async def _exec_read_file_lines(session: AsyncSession, ctx: AgentToolContext, args: ReadFileLinesArgs) -> dict[str, Any]:
    proj = await _resolve_owned_project(session, ctx, args.project_id)
    if proj is None:
        return {"ok": False, "status": "error", "error_code": "project_not_bound"}
    norm_path = args.path.replace("\\", "/").lstrip("/")
    if not is_safe_source_path(norm_path) or not _allowed_path(norm_path):
        return {"ok": False, "status": "error", "error_code": "unsafe_path_blocked"}
    all_lines, revision, co_err = await asyncio.to_thread(_sync_read_checkout_lines, ctx.workspace_id, proj.id, norm_path)
    if co_err:
        return {"ok": False, "status": "error", "error_code": co_err, "path": norm_path}
    if all_lines is None:
        q = select(ProjectAnalysis).where(
            ProjectAnalysis.workspace_id == ctx.workspace_id,
            ProjectAnalysis.project_id == proj.id,
            or_((ProjectAnalysis.status == "SUCCESS") & (ProjectAnalysis.pipeline_version == "legacy"), ProjectAnalysis.report_status.in_(("VALID", "PARTIAL"))),
        ).order_by((ProjectAnalysis.generation == proj.generation).desc(), ProjectAnalysis.id.desc()).limit(1)
        analysis = await session.scalar(q)
        if analysis is not None:
            files, _ = await asyncio.to_thread(_snapshot_files, analysis, proj, Search.from_question(norm_path))
            if norm_path in files:
                revision, all_lines = files[norm_path]
    if all_lines is None:
        return {"ok": False, "status": "error", "error_code": "file_not_found", "path": norm_path}
    total_lines = len(all_lines)
    if args.start_line > max(1, total_lines):
        return {"ok": False, "status": "error", "error_code": "line_out_of_range", "total_lines": total_lines}
    end_clamped = min(args.end_line, total_lines)
    numbered = [f"{ln}: {all_lines[ln - 1]}" for ln in range(args.start_line, end_clamped + 1)]
    return {"ok": True, "status": "ok", "path": norm_path, "revision": revision, "start_line": args.start_line, "end_line": end_clamped, "total_lines": total_lines, "content": "\n".join(numbered)}


async def _exec_get_user_memory(session: AsyncSession, ctx: AgentToolContext, args: GetUserMemoryArgs) -> dict[str, Any]:
    res = await get_user_memory(session, ctx.workspace_id, query=args.query, mtypes=args.mtypes, project_id=ctx.project_id, limit=args.limit)
    return {"ok": True, "status": "ok", **res}


def register_default_mcp_evidence_tools() -> None:
    register_mcp_domain_validators(
        path_validator=lambda norm: is_safe_source_path(norm) and _allowed_path(norm),
        source_redactor=redact_source,
    )
    register_mcp_evidence_handlers(
        {
            "search_bank": McpEvidenceToolBinding(
                "search_bank",
                "Search workspace question bank, interview sets, and study notes. For multi-entity comparisons or cross-document compound questions, decompose into 2-3 concise queries and call search_bank in parallel.",
                SearchBankArgs,
                _exec_search_bank,
            ),
            "read_note": McpEvidenceToolBinding("read_note", "Read Markdown content of a workspace StudyNote.", ReadNoteArgs, _exec_read_note),
            "search_code": McpEvidenceToolBinding("search_code", "Search workspace project repository or snapshot for code evidence.", SearchCodeArgs, _exec_search_code),
            "read_file_lines": McpEvidenceToolBinding("read_file_lines", "Read bounded 1-based line window of a project source file.", ReadFileLinesArgs, _exec_read_file_lines),
            "get_user_memory": McpEvidenceToolBinding("get_user_memory", "Retrieve confirmed ACTIVE user memories.", GetUserMemoryArgs, _exec_get_user_memory),
        }
    )


def main() -> None:
    import app.ai.harness.tools  # noqa: F401
    register_default_mcp_evidence_tools()
    asyncio.run(run_stdio_server())


if __name__ == "__main__":
    main()
