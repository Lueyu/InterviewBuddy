"""Per-workspace 300 MB storage quota accounting, structured exceedance guidance, and session archiving."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    CareerAsset,
    KnowledgeDocument,
    MemoryItem,
    Project,
    ProjectAnalysis,
    ProjectFinding,
    ProjectResumeDraft,
    ProjectScan,
    SearchChunk,
    StudyMessage,
    StudySession,
)
from app.models.podcast import PodcastEpisode, PodcastSource
from app.platform.runtime.profile import get_profile_defaults

STORAGE_QUOTA_CATEGORIES: tuple[str, ...] = (
    "knowledge_documents",
    "search_chunks",
    "study_messages",
    "memories",
    "podcasts",
    "projects",
)
_UNSET: Any = object()


def _guidance_items() -> list[dict[str, str]]:
    # Prefer a targeted deletion path. Bulk session archiving requires explicit confirmation in Settings.
    return [{"action": "delete_large_documents", "title": "删除不再需要的资料或播客",
             "description": "在资料库中检查并删除不再需要的内容。",
             "ui_navigate": "/library"}]



@dataclass(frozen=True)
class StorageQuotaReport:
    workspace_id: int
    quota_bytes: int | None
    used_bytes: int
    remaining_bytes: int | None
    usage_pct: float
    exceeded: bool
    breakdown: dict[str, int]
    guidance: tuple[dict[str, str], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "measurement": "postgres_content_bytes",
            "excludes": ["object_store_audio", "indexes", "database_overhead"],
            "workspace_id": self.workspace_id,
            "quota_bytes": self.quota_bytes,
            "used_bytes": self.used_bytes,
            "remaining_bytes": self.remaining_bytes,
            "usage_pct": self.usage_pct,
            "exceeded": self.exceeded,
            "breakdown": dict(self.breakdown),
            "guidance": list(self.guidance),
        }


@dataclass(frozen=True)
class ArchiveSessionsResult:
    archived_sessions_count: int
    deleted_messages_count: int
    freed_bytes: int
    preserved_memories_count: int
    preserved_summaries_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "archived_sessions_count": self.archived_sessions_count,
            "deleted_messages_count": self.deleted_messages_count,
            "freed_bytes": self.freed_bytes,
            "preserved_memories_count": self.preserved_memories_count,
            "preserved_summaries_count": self.preserved_summaries_count,
        }


class StorageQuotaExceededError(RuntimeError):
    """Raised before persisting objects that exceed the workspace's storage quota."""

    code = "STORAGE_QUOTA_EXCEEDED"
    status_code = 413

    def __init__(self, report: StorageQuotaReport, *, incoming_bytes: int = 0) -> None:
        self.report = report
        self.incoming_bytes = max(0, int(incoming_bytes))
        quota_mb = (report.quota_bytes or 0) / (1024 * 1024)
        used_mb = report.used_bytes / (1024 * 1024)
        self.message = (
            f"工作区存储已达到上限（当前已用 {used_mb:.1f} MB / 配额 {quota_mb:.0f} MB），"
            "请删除大文件、转为本地资料集合或归档旧会话原始消息后重试。"
        )
        super().__init__(self.message)

    def to_detail(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "used_bytes": self.report.used_bytes,
            "quota_bytes": self.report.quota_bytes,
            "incoming_bytes": self.incoming_bytes,
            "breakdown": dict(self.report.breakdown),
            "guidance": list(self.report.guidance),
        }


async def _scalar_int(session: AsyncSession, stmt: Any) -> int:
    val = await session.scalar(stmt)
    return int(val or 0)


async def get_workspace_storage_quota(
    session: AsyncSession,
    workspace_id: int,
    *,
    quota_bytes_override: int | None = _UNSET,
) -> StorageQuotaReport:
    """Measure per-workspace structured data usage across the 6 canonical storage categories."""
    quota_bytes = (
        get_profile_defaults().storage_quota_bytes
        if quota_bytes_override is _UNSET
        else quota_bytes_override
    )

    kb_bytes = await _scalar_int(
        session,
        select(
            func.coalesce(
                func.sum(
                    func.greatest(
                        func.octet_length(func.coalesce(KnowledgeDocument.parsed_markdown, "")),
                        KnowledgeDocument.file_size_bytes,
                    )
                    + func.octet_length(func.coalesce(KnowledgeDocument.title, ""))
                ),
                0,
            )
        ).where(KnowledgeDocument.workspace_id == workspace_id),
    )

    chunk_bytes = await _scalar_int(
        session,
        select(
            func.coalesce(
                func.sum(
                    func.octet_length(func.coalesce(SearchChunk.chunk_text, ""))
                    + func.octet_length(func.coalesce(SearchChunk.contextual_header, ""))
                    + func.octet_length(func.coalesce(SearchChunk.segmented_tokens, ""))
                    + func.coalesce(func.octet_length(func.cast(SearchChunk.embedding_json, KnowledgeDocument.parsed_markdown.type)), 0)
                    + 1024
                ),
                0,
            )
        ).where(SearchChunk.workspace_id == workspace_id),
    )

    msg_bytes = await _scalar_int(
        session,
        select(
            func.coalesce(
                func.sum(
                    func.octet_length(func.coalesce(StudyMessage.content, ""))
                    + func.coalesce(func.octet_length(func.cast(StudyMessage.coach, KnowledgeDocument.parsed_markdown.type)), 0)
                    + func.coalesce(func.octet_length(func.cast(StudyMessage.sources, KnowledgeDocument.parsed_markdown.type)), 0)
                ),
                0,
            )
        )
        .select_from(StudyMessage)
        .join(StudySession, StudyMessage.session_id == StudySession.id)
        .where(StudySession.workspace_id == workspace_id),
    )

    mem_bytes = await _scalar_int(
        session,
        select(
            func.coalesce(
                func.sum(
                    func.octet_length(func.coalesce(MemoryItem.content, ""))
                    + func.coalesce(func.octet_length(func.cast(MemoryItem.embedding_json, KnowledgeDocument.parsed_markdown.type)), 0)
                    + func.coalesce(func.octet_length(func.cast(MemoryItem.meta, KnowledgeDocument.parsed_markdown.type)), 0)
                ),
                0,
            )
        ).where(MemoryItem.workspace_id == workspace_id),
    )

    pod_src_bytes = await _scalar_int(
        session,
        select(
            func.coalesce(
                func.sum(
                    func.octet_length(func.coalesce(PodcastSource.answer, ""))
                    + func.octet_length(func.coalesce(PodcastSource.title, ""))
                ),
                0,
            )
        ).where(PodcastSource.workspace_id == workspace_id),
    )
    pod_ep_bytes = await _scalar_int(
        session,
        select(
            func.coalesce(
                func.sum(
                    func.octet_length(func.coalesce(PodcastEpisode.script, ""))
                    + func.octet_length(func.coalesce(PodcastEpisode.title, ""))
                ),
                0,
            )
        ).where(PodcastEpisode.workspace_id == workspace_id),
    )

    proj_bytes = (
        await _scalar_int(
            session,
            select(
                func.coalesce(
                    func.sum(
                        func.octet_length(func.coalesce(Project.name, ""))
                        + func.coalesce(func.octet_length(func.cast(Project.meta, KnowledgeDocument.parsed_markdown.type)), 0)
                    ),
                    0,
                )
            ).where(Project.workspace_id == workspace_id),
        )
        + await _scalar_int(
            session,
            select(
                func.coalesce(
                    func.sum(
                        func.octet_length(func.coalesce(ProjectFinding.title, ""))
                        + func.octet_length(func.coalesce(ProjectFinding.detail, ""))
                    ),
                    0,
                )
            ).where(ProjectFinding.workspace_id == workspace_id),
        )
        + await _scalar_int(
            session,
            select(
                func.coalesce(
                    func.sum(func.coalesce(func.octet_length(func.cast(ProjectScan.stats, KnowledgeDocument.parsed_markdown.type)), 0)),
                    0,
                )
            ).where(ProjectScan.workspace_id == workspace_id),
        )
        + await _scalar_int(
            session,
            select(
                func.coalesce(
                    func.sum(
                        func.coalesce(func.octet_length(func.cast(ProjectAnalysis.report, KnowledgeDocument.parsed_markdown.type)), 0)
                        + func.coalesce(func.octet_length(func.cast(ProjectAnalysis.snapshot, KnowledgeDocument.parsed_markdown.type)), 0)
                    ),
                    0,
                )
            ).where(ProjectAnalysis.workspace_id == workspace_id),
        )
        + await _scalar_int(
            session,
            select(
                func.coalesce(
                    func.sum(
                        func.octet_length(func.coalesce(ProjectResumeDraft.content, ""))
                        + func.octet_length(func.coalesce(ProjectResumeDraft.contribution, ""))
                    ),
                    0,
                )
            ).where(ProjectResumeDraft.workspace_id == workspace_id),
        )
        + await _scalar_int(
            session,
            select(
                func.coalesce(
                    func.sum(
                        func.octet_length(func.coalesce(CareerAsset.name, ""))
                        + func.coalesce(func.octet_length(func.cast(CareerAsset.meta, KnowledgeDocument.parsed_markdown.type)), 0)
                    ),
                    0,
                )
            ).where(CareerAsset.workspace_id == workspace_id),
        )
    )

    # Include optional ProjectCard table when Track W3-B is present
    try:
        from sqlalchemy import text as _sa_text

        has_cards = await session.scalar(
            _sa_text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'project_cards' AND column_name = 'card_json'"
            )
        )
        if has_cards:
            card_bytes = await session.scalar(
                _sa_text(
                    "SELECT COALESCE(SUM(octet_length(card_json::text)), 0) "
                    "FROM project_cards WHERE workspace_id = :ws_id"
                ),
                {"ws_id": workspace_id},
            )
            proj_bytes += int(card_bytes or 0)
    except SQLAlchemyError:
        raise  # Do not admit writes based on a partial/unknown quota report.

    breakdown = {
        "knowledge_documents": kb_bytes,
        "search_chunks": chunk_bytes,
        "study_messages": msg_bytes,
        "memories": mem_bytes,
        "podcasts": pod_src_bytes + pod_ep_bytes,
        "projects": proj_bytes,
    }
    used_bytes = sum(breakdown.values())
    remaining = max(0, quota_bytes - used_bytes) if quota_bytes is not None else None
    usage_pct = round((used_bytes / quota_bytes) * 100.0, 2) if quota_bytes and quota_bytes > 0 else 0.0
    exceeded = quota_bytes is not None and used_bytes > quota_bytes

    return StorageQuotaReport(
        workspace_id=workspace_id,
        quota_bytes=quota_bytes,
        used_bytes=used_bytes,
        remaining_bytes=remaining,
        usage_pct=usage_pct,
        exceeded=exceeded,
        breakdown=breakdown,
        guidance=tuple(_guidance_items()),
    )


async def enforce_storage_quota(
    session: AsyncSession,
    workspace_id: int,
    *,
    incoming_bytes: int = 0,
    quota_bytes_override: int | None = _UNSET,
) -> StorageQuotaReport:
    """Enforce workspace storage quota before saving new large objects."""
    report = await get_workspace_storage_quota(
        session, workspace_id, quota_bytes_override=quota_bytes_override
    )
    if report.quota_bytes is not None and (report.used_bytes + max(0, int(incoming_bytes))) > report.quota_bytes:
        raise StorageQuotaExceededError(report, incoming_bytes=incoming_bytes)
    return report


async def archive_excess_sessions(
    session: AsyncSession,
    workspace_id: int,
    *,
    keep_recent_sessions: int = 5,
    keep_recent_messages_per_session: int = 0,
) -> ArchiveSessionsResult:
    """Archive older visible chats without moving them to the top of the history."""
    # Rank before filtering out busy/empty sessions. A skipped row must never
    # displace one of the recent sessions the user was promised would survive.
    older = (
        select(StudySession.id, StudySession.updated_at)
        .where(StudySession.workspace_id == workspace_id, StudySession.hidden_at.is_(None))
        .order_by(StudySession.updated_at.desc(), StudySession.id.desc())
        .offset(max(0, keep_recent_sessions))
        .subquery()
    )
    message_count = (
        select(func.count(StudyMessage.id))
        .where(StudyMessage.session_id == StudySession.id)
        .scalar_subquery()
    )
    target_sessions = await session.execute(
        select(StudySession, message_count)
        .join(older, StudySession.id == older.c.id)
        .where(
            StudySession.updated_at == older.c.updated_at,
            StudySession.hidden_at.is_(None),
        )
        .order_by(StudySession.id)
        .with_for_update(of=StudySession, skip_locked=True)
        .execution_options(populate_existing=True)
    )
    preserved_memories = await _scalar_int(
        session,
        select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == workspace_id),
    )

    keep_n = max(0, keep_recent_messages_per_session)
    archived_sessions_count = 0
    deleted_messages_count = 0
    freed_bytes = 0
    now_iso = datetime.now(timezone.utc).isoformat()

    for sess, expected in target_sessions:
        if expected <= keep_n:
            continue
        # Only transfer the bounded excerpt and size, not the entire message or tool payloads.
        msgs = (await session.execute(
            select(
                StudyMessage.id, StudyMessage.role, StudyMessage.status,
                func.left(StudyMessage.content, 140).label("snippet"),
                func.octet_length(StudyMessage.content).label("nbytes"),
            )
            .where(StudyMessage.session_id == sess.id)
            .order_by(StudyMessage.id.asc())
            .with_for_update(skip_locked=True)
        )).all()
        # Reply finalization may hold a message lock before it updates the
        # session. Do not wait in the opposite order or archive a partial turn.
        if len(msgs) != expected or any(m.status == "generating" for m in msgs):
            continue
        to_delete = msgs[:-keep_n] if keep_n > 0 else msgs
        if not to_delete:
            continue

        ctx = dict(sess.context or {}) if isinstance(sess.context, dict) else {}
        if not ctx.get("archived_summary"):
            snippets = [f"[{m.role}] {m.snippet.strip()}" for m in to_delete[:6] if m.snippet.strip()]
            ctx["archived_summary"] = (
                f"{sess.title} · 已归档 {len(to_delete)} 条原始消息。"
                + (" " + " | ".join(snippets) if snippets else "")
            )[:1200]
        ctx["messages_archived_at"] = now_iso
        ctx["archived_message_count"] = int(ctx.get("archived_message_count") or 0) + len(to_delete)
        # StudySession.updated_at has an automatic on-update timestamp. Advancing it
        # here would cause a second archive to delete a previously protected chat.
        await session.execute(
            update(StudySession).where(StudySession.id == sess.id)
            .values(context=ctx, updated_at=StudySession.updated_at)
        )
        await session.execute(
            delete(StudyMessage).where(StudyMessage.session_id == sess.id, StudyMessage.id <= to_delete[-1].id)
        )
        freed_bytes += sum(m.nbytes for m in to_delete)
        archived_sessions_count += 1
        deleted_messages_count += len(to_delete)

    preserved_summaries = await _scalar_int(
        session,
        select(func.count(StudySession.id)).where(
            StudySession.workspace_id == workspace_id,
            StudySession.context["archived_summary"].as_string() != "",
        ),
    )
    return ArchiveSessionsResult(
        archived_sessions_count=archived_sessions_count,
        deleted_messages_count=deleted_messages_count,
        freed_bytes=freed_bytes,
        preserved_memories_count=preserved_memories,
        preserved_summaries_count=preserved_summaries,
    )


__all__ = [
    "ArchiveSessionsResult",
    "STORAGE_QUOTA_CATEGORIES",
    "StorageQuotaExceededError",
    "StorageQuotaReport",
    "archive_excess_sessions",
    "enforce_storage_quota",
    "get_workspace_storage_quota",
]
