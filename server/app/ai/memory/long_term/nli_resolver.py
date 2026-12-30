"""PostgreSQL pgvector HNSW semantic recall + LLM NLI memory conflict evolution (Wave 6 · C8)."""
from __future__ import annotations

import logging
import re
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT, source_json
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.ai.llm.structured_output import run_structured_completion
from app.ai.memory.long_term.ranking import _memory_vec512_type, ensure_memory_embeddings
from app.ai.memory.long_term.taxonomy import (
    BANK_REVIEW_FEEDBACK_TYPE,
    LEARNING_TYPES,
    PROJECT_TYPES,
    TASK_COMPLETION_TYPE,
    eligible,
)
from app.ai.rag.providers import cosine_similarity, get_embedding_provider
from app.models import MemoryItem
from app.platform.security.outbound import OutboundPolicyError

MEMORY_NLI_VERSION = "c8-nli-v1"

MEMORY_NLI_SYSTEM = (
    "你是 InterviewBuddy 的长期记忆语义演化判定引擎（memory_nli_v1）。\n"
    "给定一条新提取的候选记忆 `candidate` 和若干语义相近的现行 `ACTIVE` 记忆 `existing_active_memories`，"
    "请基于自然语言推理（NLI）判断逻辑关系，输出严格三选一决策：\n"
    "1. `NOOP`（语义蕴含/重复）：候选记忆已被某条现行记忆完整覆盖（含同义改写/复述，无实质更新），"
    "`target_memory_id` 设为该现行记忆 `memory_id`。\n"
    "2. `SUPERSEDE`（语义矛盾/更新替代）：候选记忆与某条现行记忆指向同一生活/求职/项目/偏好/背景属性，"
    "但给出相反、替换、更新、收缩或纠正后的新状态（无论措辞或标签是否一致），"
    "`target_memory_id` 设为被替代条目的精确 `memory_id`（必须存在于列表中）。\n"
    "3. `ADD`（新增独立事实）：候选记忆补充了互不矛盾且不重复的新维度事实，`target_memory_id` 设为 `null`。\n"
    "只返回严格符合 JSON Schema 的 JSON 对象："
    "`{\"decision\": \"ADD\"|\"SUPERSEDE\"|\"NOOP\", \"target_memory_id\": int|null, \"rationale\": str, \"confidence\": float}`。"
    "严禁编造不在列表中的 `target_memory_id`。\n\n"
    + SOURCE_AUTHORITY_CONTRACT
)

_NORM_RE = re.compile(r"[\s\W_]+")
_NON_USER_MUTABLE_TYPES = frozenset(
    {*PROJECT_TYPES, *LEARNING_TYPES, TASK_COMPLETION_TYPE, BANK_REVIEW_FEEDBACK_TYPE}
)


class MemoryNliVerdict(BaseModel):
    """Structured NLI verdict deciding ADD vs SUPERSEDE vs NOOP."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["ADD", "SUPERSEDE", "NOOP"]
    target_memory_id: int | None = None
    rationale: str = Field(default="", max_length=200)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0, allow_inf_nan=False)

    @field_validator("rationale", mode="before")
    @classmethod
    def _clean_rationale(cls, value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "").strip())[:200]


def normalize_memory_text(text_val: str) -> str:
    return _NORM_RE.sub("", (text_val or "").casefold())


def _verdict_dict(
    decision: str,
    target_memory_id: int | None,
    rationale: str,
    confidence: float,
    cosine_sim: float,
    mode: str,
) -> dict[str, Any]:
    return {
        "decision": decision,
        "target_memory_id": target_memory_id,
        "rationale": rationale[:200],
        "confidence": round(float(confidence), 4),
        "cosine_similarity": round(float(cosine_sim), 4),
        "mode": mode,
        "nli_version": MEMORY_NLI_VERSION,
    }


async def persist_memory_vector_512(
    session: AsyncSession, memory_id: int, vector: Sequence[float]
) -> bool:
    """Write a 512-d vector literal into `memory_items.embedding_512` when available."""
    if len(vector) != 512:
        return False
    vec_type = await _memory_vec512_type(session)
    if not vec_type:
        return False
    vec_lit = "[" + ",".join(f"{float(v):.6f}" for v in vector) + "]"
    await session.execute(
        text(f"UPDATE memory_items SET embedding_512 = CAST(:v AS {vec_type}) WHERE id = :mid"),
        {"v": vec_lit, "mid": memory_id},
    )
    return True


async def find_similar_active_memories_pgvector(
    session: AsyncSession,
    *,
    workspace_id: int,
    content: str,
    mtype: str | None = None,
    limit: int = 5,
    candidate_embedding: Sequence[float] | None = None,
    exclude_ids: Collection[int] = (),
) -> list[tuple[MemoryItem, float]]:
    """Recall top-K semantically similar eligible `ACTIVE` memories via 512-d pgvector HNSW."""
    clean_content = (content or "").strip()
    if not clean_content or limit <= 0 or not isinstance(session, AsyncSession):
        return []

    stmt = select(MemoryItem).where(
        MemoryItem.workspace_id == workspace_id,
        MemoryItem.status == MemoryItem.STATUS_ACTIVE,
        MemoryItem.freshness == "CURRENT",
    )
    if mtype:
        stmt = stmt.where(MemoryItem.mtype == mtype)
    else:
        stmt = stmt.where(MemoryItem.mtype.not_in(tuple(_NON_USER_MUTABLE_TYPES)))

    now = datetime.now(timezone.utc)
    excluded = {int(mid) for mid in exclude_ids if isinstance(mid, int) and not isinstance(mid, bool)}
    raw_active = list((await session.scalars(stmt.order_by(MemoryItem.id.desc()))).all())
    active_rows = [r for r in raw_active if eligible(r, now=now) and r.id not in excluded]
    if not active_rows:
        return []

    await ensure_memory_embeddings(session, active_rows)
    try:
        embedder = get_embedding_provider()
        q_vec = (
            list(candidate_embedding)
            if candidate_embedding is not None and len(candidate_embedding) == embedder.dim
            else (await embedder.embed_documents([clean_content]))[0]
        )
    except Exception:
        from app.ai.rag.knowledge_indexer import extract_query_terms

        q_terms = set(extract_query_terms(clean_content))
        lex_scored = []
        for row in active_rows:
            r_terms = set(extract_query_terms(str(row.content or "")))
            overlap = (len(q_terms & r_terms) / len(q_terms | r_terms)) if (q_terms and r_terms) else 0.0
            lex_scored.append((row, round(overlap, 6)))
        lex_scored.sort(key=lambda pair: (pair[1], pair[0].id or 0), reverse=True)
        if isinstance(getattr(session, "info", None), dict):
            session.info["last_memory_neighbor_trace"] = {
                "backend": "lexical_fallback",
                "vec_type": None,
                "fallback_used": True,
                "rows_returned": min(limit, len(lex_scored)),
            }
        return lex_scored[:limit]

    row_by_id = {r.id: r for r in active_rows if r.id is not None}
    active_ids = list(row_by_id.keys())
    vec_type = await _memory_vec512_type(session) if (embedder.dim == 512 and active_ids) else None
    pgvector_attempted_error: str | None = None
    if vec_type:
        vec_lit = "[" + ",".join(f"{float(v):.6f}" for v in q_vec) + "]"
        try:
            async with session.begin_nested():
                try:
                    async with session.begin_nested():
                        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
                except Exception:
                    pass
                rows = (
                    await session.execute(
                        text(
                            f"SELECT id, 1.0 - (embedding_512 <=> CAST(:qvec AS {vec_type})) AS sim "
                            "FROM memory_items "
                            "WHERE workspace_id = :ws AND id = ANY(:ids) "
                            "AND embedding_512 IS NOT NULL AND embedding_model = :embed_model "
                            f"ORDER BY embedding_512 <=> CAST(:qvec AS {vec_type}) "
                            "LIMIT :lim"
                        ),
                        {
                            "ws": workspace_id,
                            "ids": active_ids,
                            "embed_model": embedder.model_id,
                            "qvec": vec_lit,
                            "lim": int(limit),
                        },
                    )
                ).all()
            if rows:
                results = [
                    (row_by_id[int(mid)], round(max(0.0, min(1.0, float(sim))), 6))
                    for mid, sim in rows
                    if int(mid) in row_by_id
                ]
                results.sort(key=lambda pair: (pair[1], pair[0].id or 0), reverse=True)
                returned_ids = {r.id for r, _ in results}
                unmigrated = [
                    r
                    for r in active_rows
                    if r.id not in returned_ids and r.embedding_model != embedder.model_id
                ]
                if unmigrated:
                    norm_cand = normalize_memory_text(clean_content)
                    exact_unmigrated = [r for r in unmigrated if normalize_memory_text(r.content) == norm_cand]
                    other_unmigrated = [r for r in unmigrated if r not in exact_unmigrated]
                    for u in exact_unmigrated:
                        if u.id not in returned_ids:
                            results.append((u, 0.0))
                            returned_ids.add(u.id)
                    if len(results) < limit:
                        for u in other_unmigrated[: max(0, limit - len(results))]:
                            results.append((u, 0.0))
                if isinstance(getattr(session, "info", None), dict):
                    session.info["last_memory_neighbor_trace"] = {
                        "backend": "pgvector_hnsw",
                        "vec_type": vec_type,
                        "embedding_model": embedder.model_id,
                        "fallback_used": False,
                        "rows_returned": len(results[: max(limit, len(results))]),
                    }
                return results[: max(limit, len(exact_unmigrated) + limit)] if unmigrated else results[:limit]
            pgvector_attempted_error = "empty_pgvector_rows"
        except Exception as exc:
            pgvector_attempted_error = type(exc).__name__
            logging.getLogger(__name__).warning(
                "pgvector memory neighbor recall fell back to cosine (%s)", type(exc).__name__
            )

    same_model_count = 0
    scored: list[tuple[MemoryItem, float]] = []
    for row in active_rows:
        if (
            row.embedding_model == embedder.model_id
            and isinstance(row.embedding_json, list)
            and len(row.embedding_json) == len(q_vec)
        ):
            same_model_count += 1
            sim_val = round(max(0.0, min(1.0, float(cosine_similarity(q_vec, row.embedding_json)))), 6)
        else:
            sim_val = 0.0
        scored.append((row, sim_val))

    if same_model_count == 0:
        from app.ai.rag.knowledge_indexer import extract_query_terms

        q_terms = set(extract_query_terms(clean_content))
        lex_scored = []
        for row in active_rows:
            r_terms = set(extract_query_terms(str(row.content or "")))
            overlap = (len(q_terms & r_terms) / len(q_terms | r_terms)) if (q_terms and r_terms) else 0.0
            lex_scored.append((row, round(overlap, 6)))
        lex_scored.sort(key=lambda pair: (pair[1], pair[0].id or 0), reverse=True)
        if isinstance(getattr(session, "info", None), dict):
            session.info["last_memory_neighbor_trace"] = {
                "backend": "lexical_fallback_model_mismatch",
                "vec_type": vec_type,
                "embedding_model": embedder.model_id,
                "fallback_used": True,
                "fallback_reason": pgvector_attempted_error or "embedding_model_mismatch",
                "rows_returned": min(limit, len(lex_scored)),
            }
        from app.platform.runtime.runtime_probes import record_memory_event

        record_memory_event("nli_lexical_fallback")
        return lex_scored[:limit]

    scored.sort(key=lambda pair: (pair[1], pair[0].id or 0), reverse=True)
    if isinstance(getattr(session, "info", None), dict):
        session.info["last_memory_neighbor_trace"] = {
            "backend": "python_cosine",
            "vec_type": vec_type,
            "embedding_model": embedder.model_id,
            "fallback_used": bool(pgvector_attempted_error),
            "fallback_reason": pgvector_attempted_error,
            "rows_returned": len(scored[:limit]),
        }
    return scored[:limit]


def _extract_topic(meta: Mapping[str, Any] | None) -> str:
    if not isinstance(meta, Mapping):
        return ""
    return str(meta.get("semantic_topic") or meta.get("slot") or "").strip().casefold()


def _offline_resolve(
    candidate: Mapping[str, Any],
    shortlist: Sequence[tuple[MemoryItem, float]],
    *,
    allow_supersede: bool = True,
) -> dict[str, Any]:
    """Pure embedding similarity + topic safety check when offline (`adapter is None`), zero regex."""
    top_item, top_sim = shortlist[0]
    cand_topic = _extract_topic(candidate)
    is_correction = bool(candidate.get("is_correction"))

    if top_sim >= 0.92:
        return _verdict_dict("NOOP", top_item.id, "high_embedding_similarity_duplicate", min(0.99, top_sim), top_sim, "offline_embedding")

    if not allow_supersede:
        from app.platform.runtime.runtime_probes import record_memory_event

        record_memory_event("nli_degraded_no_supersede")
        return _verdict_dict("ADD", None, "nli_unavailable_no_auto_supersede", 0.5, top_sim, "degraded_nli_no_supersede")

    same_topic_match = (
        next(((it, s) for it, s in shortlist if _extract_topic(it.meta) == cand_topic), None)
        if cand_topic
        else None
    )
    if same_topic_match is not None and (same_topic_match[1] >= 0.72 or is_correction):
        match_item, match_sim = same_topic_match
        return _verdict_dict("SUPERSEDE", match_item.id, "same_semantic_topic_update", max(0.75, match_sim), match_sim, "offline_embedding")

    if top_sim >= 0.72 and is_correction:
        return _verdict_dict("SUPERSEDE", top_item.id, "correction_over_similar_active_memory", top_sim, top_sim, "offline_embedding")

    return _verdict_dict("ADD", None, "distinct_candidate_fact", 0.85, top_sim, "offline_embedding")


async def resolve_memory_conflict_nli(
    candidate: Mapping[str, Any],
    neighbors: Sequence[tuple[MemoryItem, float]],
    *,
    adapter: AgentAdapter | None = None,
    llm_config: Mapping[str, Any] | None = None,
    billing_scope: BillingScope | None = None,
    sim_threshold: float = 0.55,
    timeout: float = 15.0,
    allow_offline_supersede: bool = True,
) -> dict[str, Any]:
    """Resolve `ADD | SUPERSEDE | NOOP` for a candidate against pgvector active neighbors."""
    content = str(candidate.get("content") or "").strip()
    norm_new = normalize_memory_text(content)
    if not norm_new:
        return _verdict_dict("NOOP", None, "empty_candidate", 1.0, 0.0, "exact_empty")

    ordered = sorted(neighbors, key=lambda pair: (float(pair[1]), pair[0].id or 0), reverse=True)
    for item, sim in ordered:
        if normalize_memory_text(item.content) == norm_new:
            return _verdict_dict("NOOP", item.id, "exact_normalized_duplicate", 1.0, max(float(sim), 1.0), "exact_match")

    is_correction = bool(candidate.get("is_correction"))
    cand_topic = _extract_topic(candidate)
    shortlist: list[tuple[MemoryItem, float]] = []
    seen_ids: set[int | None] = set()
    for item, sim in ordered:
        if float(sim) >= sim_threshold or (cand_topic and _extract_topic(item.meta) == cand_topic):
            shortlist.append((item, float(sim)))
            seen_ids.add(item.id)
    if is_correction:
        for item, sim in ordered[:3]:
            if item.id not in seen_ids:
                shortlist.append((item, float(sim)))
                seen_ids.add(item.id)
    shortlist = shortlist[:5]

    if not shortlist:
        top_s = float(ordered[0][1]) if ordered else 0.0
        return _verdict_dict("ADD", None, "no_similar_active_memory", 0.95, top_s, "below_threshold")

    if adapter is not None and llm_config is not None and str(llm_config.get("model") or "").strip():
        nli_payload = {
            "candidate": {
                "memory_type": str(candidate.get("mtype") or candidate.get("memory_type") or ""),
                "content": content,
                "semantic_topic": cand_topic,
                "is_correction": is_correction,
                "evidence_quote": str(candidate.get("evidence_quote") or "")[:160],
            },
            "existing_active_memories": [
                {
                    "memory_id": item.id,
                    "memory_type": item.mtype,
                    "content": item.content[:300],
                    "semantic_topic": _extract_topic(item.meta),
                    "cosine_similarity": round(float(sim), 4),
                }
                for item, sim in shortlist
            ],
        }
        nli_cfg: dict[str, Any] = {
            **dict(llm_config),
            "thinking": "disabled",
            "output_limit": min(int(llm_config.get("output_limit") or 400), 400),
        }
        try:
            res = await run_structured_completion(
                adapter,
                prompt_messages(MEMORY_NLI_SYSTEM, source_json(nli_payload)),
                MemoryNliVerdict,
                cfg=nli_cfg,
                repair_shots=1,
                billing_scope=billing_scope,
                prompt_bundle="memory.nli_v1",
                span_name="memory.nli_resolve",
                reasoning_effort="none",
                timeout=timeout,
            )
            if res.ok and res.parsed is not None:
                v = res.parsed
                valid_ids = {item.id for item, _ in shortlist if item.id is not None}
                sim_by_id = {item.id: float(sim) for item, sim in shortlist if item.id is not None}
                if v.decision in ("SUPERSEDE", "NOOP"):
                    if v.target_memory_id not in valid_ids:
                        return _verdict_dict("ADD", None, "invalid_target_id_guarded", v.confidence, shortlist[0][1], f"llm_{res.mode}_guarded")
                    return _verdict_dict(v.decision, v.target_memory_id, v.rationale, v.confidence, sim_by_id[v.target_memory_id], f"llm_{res.mode}")
                return _verdict_dict("ADD", None, v.rationale, v.confidence, shortlist[0][1], f"llm_{res.mode}")
        except (BudgetPolicyError, OutboundPolicyError):
            raise
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "LLM NLI conflict resolution fell back to embedding mode (%s)", type(exc).__name__
            )

    return _offline_resolve(candidate, shortlist, allow_supersede=allow_offline_supersede)
