"""记忆中心（3-Tier 自主分级记忆库）。

记忆分层 (tier):
- core: 全局常驻核心档案（身份、长期协作规则），固定注入 system prompt 前缀（KV-Cache 稳定、永不缩容裁切）
- long_term: 长期语义库（项目决策、经验、长期目标与薄弱项），pgvector + Rerank 按需召回
- short_term: 跨会话短期工作记忆（带 TTL 自动过期，高频复现自动晋升为 long_term）

记忆类型: Identity | StandingRule | WorkingFocus | EpisodicNote | CareerGoal | Preference |
         LearningPreference | LearningObservation | KnowledgeGapSignal | ProjectDecision |
         ProjectUnderstanding | ProjectIssue | Feedback | TaskCompletion | BankReviewFeedback。
状态: CANDIDATE | ACTIVE | SUPERSEDED | DISMISSED | EXPIRED。
来源: AI_AUTO | CHAT_AUTO | DIALOG_IMPORT | SYSTEM | USER。
"""
from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, desc, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class MemoryItem(Base):
    __tablename__ = "memory_items"
    __table_args__ = (
        Index("ix_memory_items_ws_status_updated", "workspace_id", "status", desc("updated_at"), desc("id")),
    )

    STATUS_CANDIDATE = "CANDIDATE"      # 导入对话/项目分析提取的候选, 待确认
    STATUS_ACTIVE = "ACTIVE"
    STATUS_SUPERSEDED = "SUPERSEDED"
    STATUS_DISMISSED = "DISMISSED"
    STATUS_EXPIRED = "EXPIRED"

    TIER_CORE = "core"
    TIER_LONG_TERM = "long_term"
    TIER_SHORT_TERM = "short_term"

    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    mtype: Mapped[str] = mapped_column(String(32))   # Identity / StandingRule / WorkingFocus / CareerGoal / ...
    content: Mapped[str] = mapped_column(Text)
    tier: Mapped[str] = mapped_column(String(24), default=TIER_LONG_TERM, server_default=TIER_LONG_TERM, nullable=False)
    slot_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    importance: Mapped[float] = mapped_column(Float, default=0.8, server_default="0.8", nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    mention_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    source: Mapped[str] = mapped_column(String(24), default="SYSTEM")
    source_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)  # 来源对话/事件
    extract_confidence: Mapped[float | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=STATUS_ACTIVE)
    supersedes_id: Mapped[int | None] = mapped_column(
        ForeignKey("memory_items.id", ondelete="SET NULL"), nullable=True
    )
    superseded_by: Mapped[int | None] = mapped_column(ForeignKey("memory_items.id"), nullable=True)
    meta: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    freshness: Mapped[str] = mapped_column(String(24), default='CURRENT')
    embedding_model: Mapped[str] = mapped_column(String(96), default='', server_default='', nullable=False)
    embedding_json: Mapped[list[float] | None] = mapped_column(JSONB, nullable=True)
