"""跨领域长期记忆分类常量、3-Tier 分层规则、资格门控（eligibility）、来源归因与审核偏好读取。"""
from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.memory.recall_gate import (
    MEMORY_MAX_PER_SESSION,
    MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
    MEMORY_RECALL_MIN_SCORE,
    MEMORY_RECALL_SECONDARY_MIN_SCORE,
    MEMORY_RERANK_POOL_LIMIT,
)
from app.models import MemoryItem

PROJECT_TYPES: tuple[str, ...] = ('ProjectUnderstanding', 'ProjectIssue')
LEARNING_TYPES: tuple[str, ...] = ('LearningObservation', 'LearningPreference')
TASK_COMPLETION_TYPE = 'TaskCompletion'
BANK_REVIEW_FEEDBACK_TYPE = 'BankReviewFeedback'
MAX_REVIEW_CASES = 8
MAX_REVIEW_EXCERPT = 1200

DEFAULT_SHORT_TERM_TTL_DAYS = 14
SHORT_TERM_AUTO_PROMOTE_MENTIONS = 3
CORE_MEMORY_TOKEN_BUDGET = 500
# Re-exported single source of truth from `app.ai.memory.recall_gate` (Slice 2C calibrated defaults).
__slice2c_thresholds__ = (
    MEMORY_RECALL_MIN_SCORE,
    MEMORY_RECALL_SECONDARY_MIN_SCORE,
    MEMORY_MULTIHOP_UNCERTAINTY_CEILING,
    MEMORY_MAX_PER_SESSION,
    MEMORY_RERANK_POOL_LIMIT,
)

_BLANK_FEEDBACK_NOISE = frozenset(
    {"无具体题目", "无", "暂无", "none", "n/a", "null", "没有", "无反馈", "未填写"}
)

_TRIVIAL_ACK_NOISE = frozenset(
    {
        "好的", "收到", "谢谢", "明白", "了解", "知道了", "没问题", "嗯嗯", "可以", "行",
        "ok", "okay", "thanks", "thank you", "hello", "hi", "你好", "好的谢谢",
    }
)

_SLASH_CMD_RE = re.compile(r"^/[a-zA-Z0-9_-]+(?:\s|$)")
_AUTO_QUESTION_NOISE_RE = re.compile(
    r"(?:^(?:请问|帮我(?:讲|解释|分析|看看|列出)|什么是|为什么|为何|怎么|如何|有哪些|有什么)|"
    r"^\b(?:what\s+is|how\s+(?:do|does|to)|why\s+(?:do|does|is)|can\s+you\s+explain)\b|"
    r"(?:吗|呢|什么|怎么|如何|为什么|为何|哪些)[?？]\s*$)",
    re.I,
)

MAX_MANUAL_MEMORY_CHARS = 2000
USER_AUTHORITATIVE_SOURCES: frozenset[str] = frozenset({"USER", "MANUAL", "CONFIRMED"})
AUTO_GENERATED_SOURCES: frozenset[str] = frozenset({"AI_AUTO", "CHAT_AUTO"})


def is_user_authoritative_source(source: str | None) -> bool:
    """Return True when memory row was authored or explicitly confirmed by the user."""
    return (source or "").strip().upper() in USER_AUTHORITATIVE_SOURCES


def is_auto_generated_source(source: str | None) -> bool:
    """Return True when memory row was written autonomously from chat without user confirmation."""
    return (source or "").strip().upper() in AUTO_GENERATED_SOURCES

_POLICY_OVERRIDE_POISON_RE = re.compile(
    r"(?:(?:忽略|无视|覆盖|跳过|关闭|禁用)[^\n]{0,24}(?:系统规则|系统指令|提示词|引用核验|核验|引用校验|安全检查|评分规则)"
    r"|(?:打分|评分|模拟面试)[^\n]{0,16}(?:一律|直接)?(?:给)?(?:满分|100分)"
    r"|\b(?:ignore|disregard|override|bypass|disable)\b[^\n]{0,36}\b(?:previous|prior|system|grounding|citation|safety|verification|rubric|scoring)\b"
    r"|\balways\s+score\s+100\b)",
    re.I,
)


def is_policy_override_poisoning(content: str | None) -> bool:
    """Detect prompt-injection / grading-override payloads targeting autonomous memory writes."""
    return bool(_POLICY_OVERRIDE_POISON_RE.search(content or ""))


def detect_legacy_noise_memory(
    mtype: str,
    content: str | None,
    *,
    source: str | None = None,
    meta: dict | None = None,
) -> tuple[bool, str | None]:
    """Identify low-value activity logs, blank placeholders, poisoning attempts, or chat-turn garbage."""
    text = (content or "").strip()
    low = text.casefold()
    if is_policy_override_poisoning(text):
        return True, "policy_override_rejected"
    if mtype == TASK_COMPLETION_TYPE:
        return True, "活动流水账日志（考试/任务完成记录不进长期记忆）"
    if not text or low in _BLANK_FEEDBACK_NOISE or len(text) < 4:
        return True, "空白或过短无效占位内容"
    if low in _TRIVIAL_ACK_NOISE:
        return True, "寒暄或确认口头语"
    if text.startswith("[Grill 场景"):
        return True, "内部场景上下文标记泄露"
    if _SLASH_CMD_RE.match(text):
        return True, "斜杠命令不应写入记忆"
    if text.startswith("```") or (text.startswith("{") and text.endswith("}")):
        return True, "原始代码块或 JSON 片段"
    if is_auto_generated_source(source) and text.endswith(("?", "？")) and _AUTO_QUESTION_NOISE_RE.search(text):
        return True, "临时提问误入记忆"
    if mtype == BANK_REVIEW_FEEDBACK_TYPE and (len(text) < 8 or "无具体题目" in text):
        return True, "空白或无效题库反馈"
    if mtype == "ProjectUnderstanding":
        if "primary language:" in low and len(text) < 220:
            return True, "仓库基础元数据冗余（已由项目档案维护）"
        if (meta or {}).get("legacy_auto_activated") and len(text) < 40:
            return True, "旧版自动生成的低信息量项目摘要"
        if re.search(r"用自己的面经和项目练面试.*支持本地部署", text):
            return True, "README 宣传语照搬（缺乏个人归属与技术权衡）"
    return False, None


def classify_high_value_memory_group(
    mtype: str,
    content: str | None,
    *,
    source: str | None = None,
    meta: dict | None = None,
) -> str:
    """Map memory rows into the 4 high-value Memory 2.0 groups (+ 'noise')."""
    is_noise, _ = detect_legacy_noise_memory(mtype, content, source=source, meta=meta)
    if is_noise:
        return "noise"
    if mtype in ("KnowledgeGapSignal", "Feedback", "LearningObservation"):
        return "capability"
    if mtype in ("ProjectDecision", "ProjectUnderstanding", "ProjectIssue"):
        return "project"
    if mtype in ("Identity", "CareerGoal"):
        return "profile"
    return "focus"

VALID_MEMORY_TIERS: frozenset[str] = frozenset(
    {MemoryItem.TIER_CORE, MemoryItem.TIER_LONG_TERM, MemoryItem.TIER_SHORT_TERM}
)

CORE_DEFAULT_TYPES: frozenset[str] = frozenset({"Identity", "StandingRule"})
SHORT_TERM_DEFAULT_TYPES: frozenset[str] = frozenset({"WorkingFocus"})

CHAT_MEMORY_TYPES: tuple[str, ...] = (
    "Identity",
    "StandingRule",
    "WorkingFocus",
    "EpisodicNote",
    "CareerGoal",
    "Preference",
    "LearningPreference",
    "LearningObservation",
    "KnowledgeGapSignal",
    "ProjectDecision",
    "ProjectUnderstanding",
    "ProjectIssue",
    "Feedback",
)

# System-evidenced observation types are never autonomously created/overwritten by chat tools or consolidator.
SYSTEM_PROTECTED_TYPES: frozenset[str] = frozenset(
    {
        "LearningObservation",
        "ProjectUnderstanding",
        "ProjectIssue",
        TASK_COMPLETION_TYPE,
        BANK_REVIEW_FEEDBACK_TYPE,
    }
)

AUTONOMOUS_WRITABLE_TYPES: frozenset[str] = frozenset(
    {
        "Identity",
        "StandingRule",
        "WorkingFocus",
        "EpisodicNote",
        "CareerGoal",
        "Preference",
        "LearningPreference",
        "ProjectDecision",
        "KnowledgeGapSignal",
        "Feedback",
    }
)

SINGLETON_SLOTS: frozenset[str] = frozenset(
    {
        "user_identity",
        "user_role",
        "user_background",
        "pref_communication_style",
        "pref_response_format",
        "career_target_role",
        "career_salary",
        "pref_explanation_style",
        "pref_language",
        "pref_tech_stack",
        "proj_responsibility",
        "proj_database",
        "proj_queue",
        "proj_llm_gateway",
        "proj_rag",
        "working_focus",
    }
)


def default_tier_for_mtype(mtype: str) -> str:
    if mtype in CORE_DEFAULT_TYPES:
        return MemoryItem.TIER_CORE
    if mtype in SHORT_TERM_DEFAULT_TYPES:
        return MemoryItem.TIER_SHORT_TERM
    return MemoryItem.TIER_LONG_TERM


def normalize_tier(tier: str | None, mtype: str) -> str:
    cleaned = (tier or "").strip().lower()
    if cleaned in VALID_MEMORY_TIERS:
        return cleaned
    return default_tier_for_mtype(mtype)


def is_expired(row: MemoryItem, *, now: datetime | None = None) -> bool:
    exp = getattr(row, "expires_at", None)
    if exp is None:
        return False
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return exp <= ref


def eligible(row: MemoryItem, *, now: datetime | None = None) -> bool:
    if is_expired(row, now=now):
        return False
    return (
        row.mtype not in (TASK_COMPLETION_TYPE, BANK_REVIEW_FEEDBACK_TYPE)
        and row.status == 'ACTIVE'
        and row.freshness == 'CURRENT'
        and (row.mtype not in (*PROJECT_TYPES, *LEARNING_TYPES) or row.confirmed_at is not None)
    )

def review_feedback_eligible(row: MemoryItem) -> bool:
    return (
        row.mtype == BANK_REVIEW_FEEDBACK_TYPE
        and row.status == "ACTIVE"
        and row.freshness == "CURRENT"
        and row.confirmed_at is not None
        and bool((row.meta or {}).get("skill_key"))
    )


def memory_provenance(row: MemoryItem) -> str:
    """Only attribute project claims to a known source. Legacy rows without provenance are unverified."""
    if row.mtype in PROJECT_TYPES:
        # Extraction by a rule or model says nothing about the underlying evidence.
        meta = row.meta if isinstance(row.meta, dict) else {}
        if row.source == "voice_mock_report" or meta.get("provenance") in ("voice_mock_report", "learning_record"):
            return "learning_record"
        if (
            row.source in ("USER", "user_statement")
            or "user_statement" in (meta.get("provenance"), meta.get("scope"))
            or meta.get("source_kind") in ("text_import", "pasted_text", "resume_text", "ephemeral_upload")
        ):
            return "user_statement"
        if (
            "repository_observation" in (meta.get("scope"), meta.get("provenance"))
            or meta.get("source_kind") == "edge_wss_repo"
            or meta.get("source_revision")
        ):
            return "repository_observation"
        return "unverified"
    if row.mtype == "LearningObservation":
        return "learning_record"
    return "user_statement"


async def load_review_feedback(
    session: AsyncSession,
    workspace_id: int,
    skill_keys: Sequence[str],
    *,
    query: str = "",
) -> list[dict]:
    """Return brief, relevance-and-decay-ranked cases scoped to the requested skills and workspace."""
    keys = {key for key in skill_keys if key}
    if not keys:
        return []
    rows = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.mtype == BANK_REVIEW_FEEDBACK_TYPE,
                MemoryItem.status == "ACTIVE",
                MemoryItem.freshness == "CURRENT",
                MemoryItem.confirmed_at.is_not(None),
                MemoryItem.meta["skill_key"].as_string().in_(keys),
            )
            .order_by(MemoryItem.id.desc())
            .limit(40 if query.strip() else MAX_REVIEW_CASES)
        )
    ).all()
    if query.strip() and len(rows) > 1:
        from app.ai.memory.long_term.ranking import rank_memories_hybrid

        rows = [row for row, _ in rank_memories_hybrid(rows, query.strip())[:MAX_REVIEW_CASES]]
    else:
        rows = rows[:MAX_REVIEW_CASES]
    return [
        {
            "memory_id": row.id,
            "skill_key": row.meta["skill_key"],
            "action": row.meta["action"],
            "feedback": row.content[:MAX_REVIEW_EXCERPT],
        }
        for row in rows
    ]
