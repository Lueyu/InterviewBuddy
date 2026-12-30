"""工业级 agent 观测: 每次 LLM 调用一行指标(工程/质量/成本维度)。

- AgentMetric: AgentAdapter 每次 complete 尽力而为记录(全局聚合, workspace 可空,
  供 /api/v1/ops/* 汇总; 不阻断主流程, 失败静默)。
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AgentMetric(Base):
    __tablename__ = "agent_metrics"
    __table_args__ = (
        Index("ix_agent_metrics_created_at", "created_at"),
        Index("ix_agent_metrics_model_created", "model", "created_at"),
        Index("ix_agent_metrics_correlation_id", "correlation_id"),
        Index("ix_agent_metrics_prompt_bundle", "prompt_bundle_version", "created_at"),
        Index("ix_agent_metrics_release_created", "release_sha", "created_at"),
        Index("ix_agent_metrics_exp_variant", "experiment_id", "variant", "created_at"),
        Index("ix_agent_metrics_is_eval_created", "is_eval", "created_at"),
        Index(
            "ix_agent_metrics_prefix_break_created",
            "prefix_break_zone",
            "created_at",
            postgresql_where=text("prefix_break_zone IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # 调用来源: llm:<model> / study_chat.generate / exam.score / ... (span_name)
    kind: Mapped[str] = mapped_column(String(48), default="llm")
    provider: Mapped[str | None] = mapped_column(String(48), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    transport: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 仅流式为首次正文或工具输出，非流式保存响应头耗时
    first_reasoning_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_creation_tokens: Mapped[int] = mapped_column(Integer, default=0)
    expected_cacheable_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prefix_break_zone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cache_hit_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    cache_savings_cny: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_cny: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_basis: Mapped[str] = mapped_column(String(32), default="unknown")
    billing_call_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    error_kind: Mapped[str | None] = mapped_column(String(48), nullable=True)
    finish_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    stream: Mapped[bool] = mapped_column(Boolean, default=False)
    correlation_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prompt_bundle_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    prompt_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tool_schema_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    release_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    experiment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    variant: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # 全局观测: 不强制归属某工作空间(个人版=personal, 公开版跨账号聚合)
    workspace_id: Mapped[int | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True
    )
    is_eval: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
