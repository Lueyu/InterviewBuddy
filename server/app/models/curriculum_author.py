"""Persistent A2A Curriculum Authoring Task Envelope (`curriculum_author_tasks`)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CurriculumAuthorTask(Base):
    """Unified A2A task state machine for built-in, local CLI, MCP pull, task-pack, and cloud-concept authoring."""

    __tablename__ = "curriculum_author_tasks"
    __table_args__ = (
        Index("ix_curriculum_author_tasks_ws_status_created", "workspace_id", "status", "created_at"),
        Index("ix_curriculum_author_tasks_ws_key", "workspace_id", "external_key"),
    )

    STATUS_QUEUED = "QUEUED"
    STATUS_CLAIMED = "CLAIMED"
    STATUS_RUNNING = "RUNNING"
    STATUS_VALIDATING = "VALIDATING"
    STATUS_COMPLETED = "COMPLETED"
    STATUS_FAILED = "FAILED"
    STATUS_CANCELLED = "CANCELLED"

    TERMINAL_STATUSES = frozenset({STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED})

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    note_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_notes.id", ondelete="SET NULL"), nullable=True
    )
    session_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_sessions.id", ondelete="SET NULL"), nullable=True
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )

    mode: Mapped[str] = mapped_column(String(24), nullable=False, default="create")
    content_format: Mapped[str] = mapped_column(
        String(24), nullable=False, default="markdown", server_default="markdown"
    )
    runner_type: Mapped[str] = mapped_column(String(24), nullable=False, default="builtin")
    runner_id: Mapped[str] = mapped_column(String(64), nullable=False, default="builtin")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=STATUS_QUEUED, index=True)

    external_key: Mapped[str] = mapped_column(String(120), nullable=False)
    topic: Mapped[str] = mapped_column(String(240), nullable=False)
    domain_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    topic_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    order_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_repo: Mapped[str | None] = mapped_column(String(200), nullable=True)

    focus_paths_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    user_instructions: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    personalization_snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    progress_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    validation_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    stale_memory_proposals_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    claimed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


__all__ = ["CurriculumAuthorTask"]
