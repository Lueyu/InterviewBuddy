"""Durable AgentCheckpoint ORM model for crash/HITL resume and Time-Travel Forking (G2)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, desc, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AgentCheckpoint(Base):
    """Immutable, parent-linked execution checkpoint persisted in PostgreSQL."""

    __tablename__ = "agent_checkpoints"
    __table_args__ = (
        Index("ix_agent_checkpoints_ws_id", "workspace_id", desc("id")),
        Index("ix_agent_checkpoints_ws_thread_step", "workspace_id", "thread_key", desc("step_no"), desc("id")),
        Index(
            "ix_agent_checkpoints_ws_msg_attempt",
            "workspace_id",
            "message_id",
            "attempt",
            desc("step_no"),
            desc("id"),
            postgresql_where=text("message_id IS NOT NULL"),
        ),
        Index(
            "ix_agent_checkpoints_ws_session",
            "workspace_id",
            "session_id",
            desc("id"),
            postgresql_where=text("session_id IS NOT NULL"),
        ),
        Index(
            "ix_agent_checkpoints_parent",
            "parent_checkpoint_id",
            postgresql_where=text("parent_checkpoint_id IS NOT NULL"),
        ),
    )

    STATUS_ACTIVE = "ACTIVE"
    STATUS_WAITING_APPROVAL = "WAITING_APPROVAL"
    STATUS_COMPLETED = "COMPLETED"
    STATUS_INTERRUPTED = "INTERRUPTED"
    STATUS_FORKED = "FORKED"

    id: Mapped[int] = mapped_column(primary_key=True)
    checkpoint_id: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    session_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thread_key: Mapped[str] = mapped_column(String(96), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    step_no: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    node_kind: Mapped[str] = mapped_column(String(32), default="react_round", server_default="react_round", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default=STATUS_ACTIVE, server_default=STATUS_ACTIVE, nullable=False)
    state_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
    )
    state_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    pending_approval_ids: Mapped[list[int]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'::jsonb"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
