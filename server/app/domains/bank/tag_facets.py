"""Canonical 9-pillar taxonomy ordering, multi-tag filtering, and interactive lesson lookup."""
from __future__ import annotations

from collections import Counter
from typing import Any, Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Question, StudyNote, StudyNoteVersion, StudySession

LEGACY_BANK_TOPICS: frozenset[str] = frozenset({
    "rag",
    "harness",
    "ctx",
    "infer",
    "eval",
    "sys",
    "algo",
    "biz",
})

PILLAR_ORDER: tuple[str, ...] = (
    "一、工程底子",
    "二、LLM与Agent原理",
    "三、Harness与框架选型",
    "四、评测",
    "五、线上工程化",
    "六、场景与取舍",
    "七、RAG与记忆系统",
    "八、LLM底层原理与推理",
    "九、算法与数据结构",
)
PILLAR_SET: frozenset[str] = frozenset(PILLAR_ORDER)
PILLAR_INDEX: dict[str, int] = {name: idx for idx, name in enumerate(PILLAR_ORDER)}

TOPIC_SKILL: dict[str, str] = {
    "rag": "rag",
    "harness": "agent",
    "ctx": "rag",
    "infer": "backend",
    "eval": "eval",
    "sys": "reliability",
    "algo": "backend",
    "biz": "tools",
    "一、工程底子": "backend",
    "二、LLM与Agent原理": "agent",
    "三、Harness与框架选型": "agent",
    "四、评测": "eval",
    "五、线上工程化": "reliability",
    "六、场景与取舍": "tools",
    "七、RAG与记忆系统": "rag",
    "八、LLM底层原理与推理": "backend",
    "九、算法与数据结构": "backend",
}

SYSTEM_NOISE_TAGS: frozenset[str] = frozenset({
    "ai_live",
    "open",
    "mcq",
    "coding",
    "code",
    "behavioral",
    "single_choice",
    "multi_choice",
    "fill_blank",
    "spot_bug",
})

SUBTAG_TO_LESSON: dict[str, str] = {
    "FastAPI流式与背压": "L01",
    "PostgreSQL建模与索引": "L02",
    "缓存与存储设计": "L02",
    "分布式队列与一致性": "L02",
    "异步并发与连接池": "L03",
    "限流熔断与幂等": "L03",
    "流式解析与状态机": "L04",
    "调度与限流算法": "L04",
    "数据结构与经典手撕": "L04",
    "AI检索与采样算法": "L04",
    "ReAct与编排范式": "L05",
    "任务规划与工作流": "L05",
    "工具调用与参数重试": "L06",
    "MCP与协议集成": "L06",
    "KV-Cache与推理加速": "L07",
    "Transformer与注意力原理": "L07",
    "量化与Serving部署": "L07",
    "上下文管理与压缩": "L08",
    "结构化输出与幻觉约束": "L09",
    "弱证据与引用验真": "L09",
    "自研Harness与框架选型": "L10",
    "项目深挖与取舍复盘": "L10",
    "业务场景系统设计": "L10",
    "面试表达与简历策略": "L10",
    "Agent循环与防死循环": "L11",
    "状态持久化与断点续跑": "L12",
    "多Agent协作与隔离": "L13",
    "评测集构造与标注": "L14",
    "自动化回归与防改坏": "L14",
    "线上指标与实验设计": "L14",
    "SFT微调与强化学习": "L14",
    "裁判模型与偏差校准": "L15",
    "可观测性与Trace落库": "L16",
    "成本核算与模型路由": "L16",
    "高可用与容灾降级": "L16",
    "提示注入与权限安全": "L17",
    "沙箱执行与工具白名单": "L17",
    "部署合规与多租户隔离": "L17",
    "端云协同与架构边界": "L17",
    "文档解析与分块策略": "L18",
    "混合检索与重排融合": "L18",
    "RAG延迟与增量索引": "L18",
    "GraphRAG与多跳推理": "L18",
    "长期记忆与冲突治理": "L18",
}


def normalize_selected_tags(tag: str | None, tags: Sequence[str] | None) -> list[str]:
    raw: list[str] = []
    if tag and tag.strip():
        raw.append(tag.strip())
    if tags:
        for item in tags:
            cleaned = (item or "").strip()
            if cleaned:
                raw.append(cleaned)
    return list(dict.fromkeys(raw))


def build_tag_filter_clauses(selected_tags: Sequence[str], *, dialect_name: str) -> list[Any]:
    """Build SQL filter clauses requiring every selected tag (pillar matches topic OR tags)."""
    clauses: list[Any] = []
    for tag_name in selected_tags:
        if dialect_name == "postgresql":
            tag_match = Question.tags.contains([tag_name])
        else:
            escaped = (
                tag_name.replace("\\", "\\\\")
                .replace('"', '\\"')
                .replace("%", "\\%")
                .replace("_", "\\_")
            )
            tag_match = func.coalesce(Question.tags, "[]").like(f'%"{escaped}"%', escape="\\")
        if tag_name in PILLAR_SET:
            clauses.append(or_(Question.topic == tag_name, tag_match))
        else:
            clauses.append(tag_match)
    return clauses


async def compute_tag_facets(session: AsyncSession, whereclause: Any) -> list[dict[str, Any]]:
    """Aggregate pillar and secondary tag counts over matching canonical questions."""
    rows = (await session.execute(select(Question.topic, Question.tags).where(whereclause))).all()
    counts: Counter[str] = Counter()
    for topic, raw_tags in rows:
        seen_in_row: set[str] = set()
        if topic and topic in PILLAR_SET:
            seen_in_row.add(topic)
        if isinstance(raw_tags, list):
            for entry in raw_tags:
                if not isinstance(entry, str):
                    continue
                clean = entry.strip()
                if not clean or clean in SYSTEM_NOISE_TAGS:
                    continue
                seen_in_row.add(clean)
        for tag_name in seen_in_row:
            counts[tag_name] += 1

    pillars = [
        {"name": name, "count": counts[name], "kind": "pillar"}
        for name in PILLAR_ORDER
        if counts.get(name, 0) > 0
    ]
    subs = [
        {"name": name, "count": cnt, "kind": "sub"}
        for name, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if name not in PILLAR_SET
    ][:60]
    return [*pillars, *subs]


def resolve_lesson_code(question: Question) -> str | None:
    meta = question.generation_meta or {}
    explicit = meta.get("lesson_code")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    for tag_name in question.tags or []:
        if isinstance(tag_name, str) and tag_name in SUBTAG_TO_LESSON:
            return SUBTAG_TO_LESSON[tag_name]
    return None


async def lookup_related_lesson(
    session: AsyncSession,
    workspace_id: int,
    question: Question,
) -> dict[str, Any] | None:
    """Resolve matching interactive HTML curriculum lesson for a question if installed."""
    code = resolve_lesson_code(question)
    if not code:
        return None
    ext_key = f"bank-tutor-{code}"
    row = (
        await session.execute(
            select(
                StudyNote.id,
                StudyNote.title,
                StudySession.id,
                StudyNoteVersion.content_format,
            )
            .outerjoin(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
            .outerjoin(
                StudySession,
                (StudySession.id == StudyNote.last_study_session_id)
                & (StudySession.workspace_id == workspace_id)
                & StudySession.hidden_at.is_(None),
            )
            .where(
                StudyNote.workspace_id == workspace_id,
                StudyNote.external_key == ext_key,
            )
            .limit(1)
        )
    ).one_or_none()
    if row is None:
        return None
    note_id, title, study_session_id, content_format = row
    return {
        "lesson_code": code,
        "note_id": note_id,
        "title": title,
        "study_session_id": study_session_id,
        "content_format": content_format or "html_explorable",
    }


__all__ = [
    "LEGACY_BANK_TOPICS",
    "PILLAR_INDEX",
    "PILLAR_ORDER",
    "PILLAR_SET",
    "SUBTAG_TO_LESSON",
    "SYSTEM_NOISE_TAGS",
    "TOPIC_SKILL",
    "build_tag_filter_clauses",
    "compute_tag_facets",
    "lookup_related_lesson",
    "normalize_selected_tags",
    "resolve_lesson_code",
]
