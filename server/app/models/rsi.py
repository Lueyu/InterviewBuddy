"""RSI (Recursive Self-Improvement) platform ORM models."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MessageFeedback(Base):
    """Explicit user thumbs-up/down feedback on assistant replies, decoupled from StudyMessage."""

    __tablename__ = "message_feedback"
    __table_args__ = (
        CheckConstraint("rating IN ('up', 'down')", name="ck_message_feedback_rating"),
        CheckConstraint(
            "reason_tag IS NULL OR reason_tag IN ("
            "'inaccurate', 'off_topic', 'too_slow', 'bad_format', 'context_lost', 'ux_friction', "
            "'clear_explanation', 'accurate_review', 'great_visual', 'practical_script')",
            name="ck_message_feedback_reason_tag",
        ),
        Index("ix_message_feedback_ws_created", "workspace_id", "created_at"),
        Index("ix_message_feedback_ws_session", "workspace_id", "session_id"),
        Index("ix_message_feedback_rating_created", "rating", "created_at"),
        Index("ix_message_feedback_exp_variant", "experiment_id", "variant", "created_at"),
        Index("ix_message_feedback_is_eval_created", "is_eval", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    session_id: Mapped[int] = mapped_column(ForeignKey("study_sessions.id", ondelete="CASCADE"))
    message_id: Mapped[int] = mapped_column(ForeignKey("study_messages.id", ondelete="CASCADE"), unique=True)
    rating: Mapped[str] = mapped_column(String(8))
    reason_tag: Mapped[str | None] = mapped_column(String(32), nullable=True)
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    release_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    experiment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    variant: Mapped[str | None] = mapped_column(String(16), nullable=True)
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class WorkerMetricRollup(Base):
    """Cross-process LLM metric rollup persisted by standalone background workers for Prometheus /metrics (G11)."""

    __tablename__ = "worker_metric_rollups"
    __table_args__ = (
        Index("ix_worker_metric_rollups_updated", "updated_at"),
    )

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    metric_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    provider: Mapped[str] = mapped_column(String(48), default="unknown")
    model: Mapped[str] = mapped_column(String(120), default="unknown")
    kind: Mapped[str] = mapped_column(String(48), default="llm")
    status: Mapped[str] = mapped_column(String(16), default="ok")
    error_kind: Mapped[str | None] = mapped_column(String(48), nullable=True)
    call_count: Mapped[int] = mapped_column(BigInteger, default=0)
    duration_ms_sum: Mapped[int] = mapped_column(BigInteger, default=0)
    ttft_ms_sum: Mapped[int] = mapped_column(BigInteger, default=0)
    ttft_count: Mapped[int] = mapped_column(BigInteger, default=0)
    prompt_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    completion_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cached_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cache_savings_cny: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RsiEvalJob(Base):
    """Transactional async Outbox queue for 100% Online Sampling Judge evaluation (M2)."""

    __tablename__ = "rsi_eval_jobs"
    __table_args__ = (
        UniqueConstraint("target_kind", "target_id", name="uq_rsi_eval_job_target"),
        CheckConstraint(
            "target_kind IN ('study_chat', 'exam_generation', 'exam_scoring', 'voice_report')",
            name="ck_rsi_eval_job_target_kind",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED', 'SKIPPED_FUSE', 'SKIPPED_NO_KEY')",
            name="ck_rsi_eval_job_status",
        ),
        Index("ix_rsi_eval_jobs_status_created", "status", "created_at"),
        Index("ix_rsi_eval_jobs_lease", "status", "lease_until"),
        Index("ix_rsi_eval_jobs_is_eval_created", "is_eval", "created_at"),
    )

    STATUS_QUEUED = "QUEUED"
    STATUS_RUNNING = "RUNNING"
    STATUS_COMPLETED = "COMPLETED"
    STATUS_FAILED = "FAILED"
    STATUS_SKIPPED_FUSE = "SKIPPED_FUSE"
    STATUS_SKIPPED_NO_KEY = "SKIPPED_NO_KEY"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_kind: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(64))
    workspace_id: Mapped[int | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True
    )
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    release_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    experiment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    variant: Mapped[str | None] = mapped_column(String(16), nullable=True)
    payload_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(24), default=STATUS_QUEUED)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RsiOnlineEval(Base):
    """Structured Online Judge evaluation result for one Agent interaction/exam/scoring run (M2)."""

    __tablename__ = "rsi_online_evals"
    __table_args__ = (
        CheckConstraint(
            "target_kind IN ('study_chat', 'exam_generation', 'exam_scoring', 'voice_report')",
            name="ck_rsi_online_eval_target_kind",
        ),
        Index("ix_rsi_online_evals_kind_created", "target_kind", "created_at"),
        Index("ix_rsi_online_evals_release_created", "release_sha", "created_at"),
        Index("ix_rsi_online_evals_exp_variant", "experiment_id", "variant", "created_at"),
        Index("ix_rsi_online_evals_score", "overall_score", "created_at"),
        Index("ix_rsi_online_evals_is_eval_created", "is_eval", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("rsi_eval_jobs.id", ondelete="CASCADE"), unique=True
    )
    target_kind: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(64))
    workspace_id: Mapped[int | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True
    )
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    release_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    experiment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    variant: Mapped[str | None] = mapped_column(String(16), nullable=True)
    judge_provider: Mapped[str | None] = mapped_column(String(48), nullable=True)
    judge_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    same_family_judge: Mapped[bool] = mapped_column(Boolean, default=False)
    rubric_version: Mapped[str] = mapped_column(String(32))
    overall_score: Mapped[float] = mapped_column(Float)
    dimension_scores: Mapped[dict] = mapped_column(JSONB, default=dict)
    failure_tags: Mapped[list] = mapped_column(JSONB, default=list)
    rationale: Mapped[str] = mapped_column(Text, default="")
    cost_cny: Mapped[float] = mapped_column(Float, default=0.0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RsiExperiment(Base):
    """Low-intrusion RSI experiment control plane for Tier 1 config canary & Tier 2 release soak (M3)."""

    __tablename__ = "rsi_experiments"
    __table_args__ = (
        CheckConstraint("tier IN ('tier1_config', 'tier2_release')", name="ck_rsi_exp_tier"),
        CheckConstraint(
            "target_domain IN ('prompt', 'react', 'rag', 'routing', 'workflow', 'scoring', 'voice', 'edge', 'bugfix', 'feedback')",
            name="ck_rsi_exp_domain",
        ),
        CheckConstraint(
            "status IN ('DRAFT', 'DEV_ONLY', 'CANARY_10', 'CANARY_30', 'FULL_100', 'SOAK', 'COMPLETED', 'ROLLED_BACK')",
            name="ck_rsi_exp_status",
        ),
        CheckConstraint("traffic_pct >= 0 AND traffic_pct <= 100", name="ck_rsi_exp_traffic"),
        Index("ix_rsi_experiments_status_tier", "status", "tier"),
        Index("ix_rsi_experiments_domain_status", "target_domain", "status"),
    )

    TIER_1 = "tier1_config"
    TIER_2 = "tier2_release"

    STATUS_DRAFT = "DRAFT"
    STATUS_DEV_ONLY = "DEV_ONLY"
    STATUS_CANARY_10 = "CANARY_10"
    STATUS_CANARY_30 = "CANARY_30"
    STATUS_FULL_100 = "FULL_100"
    STATUS_SOAK = "SOAK"
    STATUS_COMPLETED = "COMPLETED"
    STATUS_ROLLED_BACK = "ROLLED_BACK"

    ACTIVE_TIER1_STATUSES = (STATUS_DEV_ONLY, STATUS_CANARY_10, STATUS_CANARY_30, STATUS_FULL_100)
    ACTIVE_WATCHDOG_STATUSES = (STATUS_DEV_ONLY, STATUS_CANARY_10, STATUS_CANARY_30, STATUS_SOAK)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(96), unique=True)
    tier: Mapped[str] = mapped_column(String(24))
    target_domain: Mapped[str] = mapped_column(String(48))
    hypothesis: Mapped[str] = mapped_column(Text)
    ledger_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default=STATUS_DRAFT)
    traffic_pct: Mapped[int] = mapped_column(Integer, default=0)
    override_payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    release_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    baseline_release_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    prev_backup_dir: Mapped[str | None] = mapped_column(String(320), nullable=True)
    guardrails: Mapped[dict] = mapped_column(JSONB, default=dict)
    soak_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rollback_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RsiExperimentEvent(Base):
    """Append-only audit trail for every experiment promotion, completion, or Watchdog rollback."""

    __tablename__ = "rsi_experiment_events"
    __table_args__ = (
        Index("ix_rsi_experiment_events_exp_created", "experiment_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("rsi_experiments.id", ondelete="CASCADE"))
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(32))
    from_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_status: Mapped[str] = mapped_column(String(24))
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
