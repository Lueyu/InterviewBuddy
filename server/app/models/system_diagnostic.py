"""Append-only developer diagnostics table decoupled from user task/error deletion.

Stores 4-layer reproducible snapshots (input/messages, per-round raw LLM outputs,
per-item validation/normalization diffs, and user disposal actions) for owner-only
telemetry analysis and external Coding Agent export.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class SystemDiagnostic(Base):
    __tablename__ = "system_diagnostics"
    __table_args__ = (
        Index("ix_sys_diag_created", "created_at"),
        Index("ix_sys_diag_cat_created", "category", "created_at"),
        Index("ix_sys_diag_outcome_created", "outcome", "created_at"),
        Index("ix_sys_diag_model_created", "model", "created_at"),
        Index("ix_sys_diag_source_task", "source_task_id"),
        Index("ix_sys_diag_release_created", "release_sha", "created_at"),
        Index("ix_sys_diag_exp_variant", "experiment_id", "variant", "created_at"),
        Index("ix_sys_diag_is_eval_created", "is_eval", "created_at"),
        Index("ix_sys_diag_eval_cat_err_created", "is_eval", "category", "error_code", "created_at"),
    )

    CATEGORY_EXAM_GENERATION = "exam_generation"
    CATEGORY_EXAM_SCORING = "exam_scoring"
    CATEGORY_PROJECT_ANALYSIS = "project_analysis"
    CATEGORY_PODCAST = "podcast"
    CATEGORY_API_ERROR = "api_error"
    CATEGORY_CLIENT_ERROR = "client_error"
    CATEGORY_BILLING_OVERRUN = "billing_overrun"
    CATEGORY_STUDY_CHAT = "study_chat"
    CATEGORY_RAG_MISS = "rag_miss"
    CATEGORY_ROUTING_LOW_CONF = "routing_low_conf"
    CATEGORY_ONLINE_EVAL = "online_eval"

    OUTCOME_AI_FIRST_PASS = "ai_first_pass"
    OUTCOME_AI_REPAIRED_PASS = "ai_repaired_pass"
    OUTCOME_BANK_FALLBACK_PASS = "bank_fallback_pass"
    OUTCOME_FAILED = "failed"
    OUTCOME_OVERRUN = "overrun"
    OUTCOME_SUPERSEDED = "superseded"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    category: Mapped[str] = mapped_column(String(32), index=True)
    outcome: Mapped[str] = mapped_column(String(32), index=True)
    severity: Mapped[str] = mapped_column(String(16), default="info")
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    workspace_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    source_task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    base_url_host: Mapped[str | None] = mapped_column(String(160), nullable=True)
    prompt_bundle_version: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    prompt_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    release_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    experiment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    variant: Mapped[str | None] = mapped_column(String(16), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    user_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    user_action_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)
    repro_payload: Mapped[dict] = mapped_column(JSONB, default=dict)
