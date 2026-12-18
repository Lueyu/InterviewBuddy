"""Pre-RAG Gated Conversational Query Rewriter (Anaphora & Ellipsis Resolution).

Design:
- 0ms zero-overhead passthrough on Turn 1 (`not prior_turns`) or self-contained technical queries.
- Triggers ONLY when `prior_turns` is non-empty AND query contains anaphora/demonstrative/ellipsis cues.
- Uses `AgentAdapter.complete_structured` (`timeout=1.8s`, `max_tokens=96`) when an active LLM provider
  is configured, with deterministic technical entity carry-over from immediate prior turns when offline.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import re
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.ai.rag.knowledge_indexer import extract_query_terms

_ANAPHORA_CUE_RE = re.compile(
    r"(?:"
    r"它(?:的|们)?|这(?:个|种|道|题|块|套|篇|项|条)|那(?:个|种|道|题|块|套|篇|项|条|把|要是|如果)|"
    r"上面|刚才|前面|前者|后者|第[一二三四五12345](?:个|种|条|步|参数|方案)|最后一个|"
    r"调大|调小|改成|换成|内存开销呢|延迟呢|复杂度呢|优缺点呢|怎么配(?:置)?呢|"
    r"\b(?:it|its|this\s+one|that\s+one|those|these|the\s+former|the\s+latter|the\s+second|the\s+first)\b"
    r")",
    re.IGNORECASE,
)

_TECH_ENTITY_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9_./+=-]{2,48}|"
    r"(?:PostgreSQL|pgvector|HNSW|IVFFlat|Redis|Kafka|Raft|Paxos|Outbox|MVCC|WAL|"
    r"Kubernetes|Docker|vLLM|FlashAttention|Transformer|Cross-Encoder|BM25|RRF|"
    r"事务|索引|分片|共识|复制|死锁|隔离级别|缓存|连接池|流式|重排|切块)",
    re.IGNORECASE,
)

_GENERIC_FOLLOWUP_TERMS = frozenset(
    {
        "内存",
        "开销",
        "参数",
        "调大",
        "调小",
        "配置",
        "原理",
        "复杂度",
        "性能",
        "延迟",
        "优缺点",
        "区别",
        "计算",
        "估算",
        "memory",
        "overhead",
        "parameter",
        "latency",
        "cost",
    }
)


class _StructuredRewriteOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    standalone_query: str = Field(min_length=2, max_length=240)


@dataclass(frozen=True, slots=True)
class QueryRewriteResult:
    original_query: str
    rewritten_query: str
    triggered: bool
    method: str  # "passthrough" | "llm_structured" | "entity_carryover"
    latency_ms: float


def needs_query_rewrite(query: str, prior_turns: Sequence[Mapping[str, Any]] | None) -> bool:
    q = (query or "").strip()
    if not q or not prior_turns:
        return False
    if _ANAPHORA_CUE_RE.search(q):
        return True
    if len(q) <= 20:
        terms = extract_query_terms(q)
        specific = [t for t in terms if t not in _GENERIC_FOLLOWUP_TERMS and len(t) >= 3]
        if not specific:
            return True
    return False


def _extract_prior_anchors(prior_turns: Sequence[Mapping[str, Any]], *, max_anchors: int = 5) -> list[str]:
    anchors: list[str] = []
    seen: set[str] = set()
    recent = list(prior_turns[-4:])
    user_first = [t for t in reversed(recent) if str(t.get("role")) == "user"] + [
        t for t in reversed(recent) if str(t.get("role")) != "user"
    ]
    for turn in user_first:
        content = str(turn.get("content") or turn.get("text") or "").strip()
        if not content:
            continue
        for m in _TECH_ENTITY_RE.finditer(content):
            ent = m.group(0).strip()
            low = ent.casefold()
            if len(ent) >= 2 and low not in seen:
                seen.add(low)
                anchors.append(ent)
                if len(anchors) >= max_anchors:
                    return anchors
        for term in extract_query_terms(content):
            if len(term) >= 3 and term not in _GENERIC_FOLLOWUP_TERMS and term not in seen:
                seen.add(term)
                anchors.append(term)
                if len(anchors) >= max_anchors:
                    return anchors
    return anchors


def _deterministic_carryover(query: str, prior_turns: Sequence[Mapping[str, Any]]) -> str:
    anchors = _extract_prior_anchors(prior_turns)
    if not anchors:
        return query
    q_low = query.casefold()
    missing = [a for a in anchors if a.casefold() not in q_low][:4]
    if not missing:
        return query
    cleaned_q = re.sub(r"^(?:那(?:么|把|要是|如果)?|请问|还有)\s*", "", query.strip())
    cleaned_q = re.sub(r"它(?:的|们)?", f" {missing[0]} ", cleaned_q, count=1)
    prefix = " ".join(missing)
    return re.sub(r"\s+", " ", f"{prefix} {cleaned_q}").strip()[:240]


async def rewrite_conversational_query(
    query: str,
    *,
    prior_turns: Sequence[Mapping[str, Any]] | None = None,
    allow_llm: bool = True,
    workspace_id: int | None = None,
    is_owner: bool | None = None,
    billing_scope: Any = None,
    session: Any = None,
) -> QueryRewriteResult:
    t0 = time.perf_counter()
    clean_q = (query or "").strip()
    if not needs_query_rewrite(clean_q, prior_turns):
        return QueryRewriteResult(
            original_query=clean_q,
            rewritten_query=clean_q,
            triggered=False,
            method="passthrough",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )

    turns_list = list(prior_turns or [])
    if allow_llm:
        try:
            from app.ai.llm.adapter import (
                AgentAdapter,
                get_llm_config,
                get_workspace_llm_config,
                prompt_messages,
            )
            from app.ai.llm.billing import BillingScope
            from app.ai.llm.workspace_resolver import resolve_workspace_owner_context
            from app.config import get_settings

            db_session = session if hasattr(session, "execute") else None
            eff_ws_id = workspace_id if workspace_id is not None else getattr(billing_scope, "workspace_id", None)
            eff_scope = billing_scope
            if eff_ws_id is not None:
                eff_account_id: int | None = None
                if is_owner is None:
                    eff_is_owner, eff_account_id = await resolve_workspace_owner_context(
                        db_session,
                        eff_ws_id,
                        default_slug=getattr(get_settings(), "default_workspace_slug", "personal"),
                    )
                else:
                    eff_is_owner = bool(is_owner)
                cfg = await get_workspace_llm_config(eff_ws_id, is_owner=eff_is_owner, session=db_session)
                if eff_scope is None:
                    eff_scope = BillingScope(eff_ws_id, "rag:query_rewrite", account_id=eff_account_id)
            else:
                cfg = await get_llm_config()
            if cfg.get("provider") and cfg.get("api_key") and cfg.get("base_url"):
                history_txt = "\n".join(
                    f"{t.get('role', 'user')}: {str(t.get('content') or t.get('text') or '')[:300]}"
                    for t in turns_list[-4:]
                )
                sys_prompt = (
                    "将含指代或省略的多轮追问改写为单条独立完整的检索查询（保留全部专有技术标识符与否定词，不回答问题）。"
                )
                user_prompt = f"近期对话：\n{history_txt}\n\n当前追问：{clean_q}"
                rewrite_cfg = {**cfg, "output_limit": 96}
                rewrite_cfg.setdefault("thinking", "disabled")
                out = await asyncio.wait_for(
                    AgentAdapter().complete_structured(
                        prompt_messages(sys_prompt, user_prompt),
                        _StructuredRewriteOut,
                        cfg=rewrite_cfg,
                        repair_shots=0,
                        timeout=1.8,
                        total_timeout=2.0,
                        billing_scope=eff_scope,
                        session=db_session,
                    ),
                    timeout=2.1,
                )
                if out.ok and out.parsed is not None and out.parsed.standalone_query.strip():
                    return QueryRewriteResult(
                        original_query=clean_q,
                        rewritten_query=out.parsed.standalone_query.strip(),
                        triggered=True,
                        method="llm_structured",
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                    )
        except Exception:
            pass

    rewritten = _deterministic_carryover(clean_q, turns_list)
    return QueryRewriteResult(
        original_query=clean_q,
        rewritten_query=rewritten,
        triggered=rewritten != clean_q,
        method="entity_carryover",
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
    )
