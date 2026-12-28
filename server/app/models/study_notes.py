from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, SmallInteger, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class StudyNote(Base):
    __tablename__ = "study_notes"
    __table_args__ = (
        Index(
            "uq_study_notes_workspace_external_key",
            "workspace_id",
            "external_key",
            unique=True,
            sqlite_where=text("external_key IS NOT NULL"),
            postgresql_where=text("external_key IS NOT NULL"),
        ),
        Index("ix_study_notes_workspace_kind_order", "workspace_id", "kind", "order_no", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    origin_session_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_sessions.id", ondelete="CASCADE"), unique=True, nullable=True
    )
    title: Mapped[str] = mapped_column(String(160))
    current_version_id: Mapped[int | None] = mapped_column()
    kind: Mapped[str] = mapped_column(String(24), default="session_note", server_default="session_note")
    external_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    domain_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    topic_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    order_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_repo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    mastery_status: Mapped[str] = mapped_column(String(20), default="UNSTARTED", server_default="UNSTARTED")
    last_study_session_id: Mapped[int | None] = mapped_column(
        ForeignKey("study_sessions.id", ondelete="SET NULL"), nullable=True
    )
    personal_notes_md: Mapped[str] = mapped_column(Text, default="", server_default="")
    personal_notes_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StudyNoteVersion(Base):
    __tablename__ = "study_note_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    note_id: Mapped[int] = mapped_column(ForeignKey("study_notes.id", ondelete="CASCADE"), index=True)
    base_version_id: Mapped[int | None] = mapped_column()
    source_version_id: Mapped[int | None] = mapped_column()
    title: Mapped[str] = mapped_column(String(160))
    body: Mapped[str] = mapped_column(Text)
    content_format: Mapped[str] = mapped_column(String(24), default="markdown", server_default="markdown")
    plain_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    toc_json: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    author: Mapped[str] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(180))
    sources: Mapped[list] = mapped_column(JSONB)
    session_ids: Mapped[list] = mapped_column(JSONB)
    coverage: Mapped[list] = mapped_column(JSONB)
    conflict: Mapped[bool] = mapped_column(Boolean, default=False)
    cards_generated: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    @property
    def semantic_body(self) -> str:
        """Pure semantic text safe for LLM prompts, RAG, search, and mastery evaluation."""
        if (self.content_format or "markdown") == "html_explorable":
            return (self.plain_text or "").strip()
        return self.body or ""


class StudyNoteJob(Base):
    __tablename__ = "study_note_jobs"
    __table_args__ = (UniqueConstraint("session_id", "request_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    session_id: Mapped[int] = mapped_column(ForeignKey("study_sessions.id", ondelete="CASCADE"), index=True)
    note_id: Mapped[int] = mapped_column(ForeignKey("study_notes.id", ondelete="CASCADE"))
    request_id: Mapped[str] = mapped_column(String(100))
    request_aliases: Mapped[list] = mapped_column(JSONB, default=list)
    base_version_id: Mapped[int | None] = mapped_column()
    version_id: Mapped[int | None] = mapped_column()
    snapshot: Mapped[list] = mapped_column(JSONB)
    conflict: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="QUEUED", index=True)
    generation: Mapped[int] = mapped_column(default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(250))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StudyCard(Base):
    __tablename__ = "study_cards"
    __table_args__ = (
        Index(
            "uq_study_cards_workspace_note_external_key",
            "workspace_id",
            "note_id",
            "external_card_key",
            unique=True,
            sqlite_where=text("external_card_key IS NOT NULL"),
            postgresql_where=text("external_card_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    note_id: Mapped[int] = mapped_column(ForeignKey("study_notes.id", ondelete="CASCADE"))
    version_id: Mapped[int] = mapped_column(ForeignKey("study_note_versions.id", ondelete="CASCADE"))
    external_card_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    topic_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    card_kind: Mapped[str] = mapped_column(String(32), default="concept", server_default="concept")
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    knowledge_point: Mapped[str] = mapped_column(String(180))
    status: Mapped[str] = mapped_column(String(16), default="CANDIDATE")
    stage: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    interval_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    lapses: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    streak: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    requires_dimensions: Mapped[list] = mapped_column(JSONB, default=list)
    weak_tags: Mapped[list] = mapped_column(JSONB, default=list)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StudyCardEvent(Base):
    __tablename__ = "study_card_events"
    __table_args__ = (UniqueConstraint("card_id", "request_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    card_id: Mapped[int] = mapped_column(ForeignKey("study_cards.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    rating: Mapped[str | None] = mapped_column(String(12))
    request_id: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
