"""Zero-ORM Memory Recall Gate, Clean Lexical Shortlist & Session Diversity (Slice 2C + S3).

Parameter provenance:
- Slice 2C (`DEV_40` + zero-overlap `DEV_MULTIHOP_80`, 120 queries): decoupled two-stage gate
  (`MEMORY_RECALL_MIN_SCORE = 0.16`, `MEMORY_RECALL_SECONDARY_MIN_SCORE = 0.10`, above the
  `0.80 * sqrt(0.01) * 1.12 = 0.0896` orthogonal-distractor noise ceiling) and base soft session
  cap (`MEMORY_MAX_PER_SESSION = 2`).
- S3 Polish (RAG alignment + zero-overlap `DEV_MULTIHOP_80` shortlist & diversity sweep):
  - Aligns Stage-1 shortlist to `RRF(dense_rank, clean_lex_rank, k=20)` (`Top-40`, matching
    RAG `RRF_K = 20`, single Cross-Encoder batch, and pgvector HNSW pool limit).
  - Upgrades session cap to score-aware diversity (`MEMORY_DIVERSITY_MIN_RATIO = 0.35`, zero
    regression on `DEV_MULTIHOP_80`) so low-scoring cross-session noise (`< 0.35x` of deferred
    same-session evidence) cannot evict high-confidence temporal/single-session evidence.

Pure Python (zero SQLAlchemy / ORM imports) so both `ai/memory/long_term/*` and Zero-ORM
`ai/harness/context/auto_recall.py` share a single source of truth.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar

T = TypeVar("T")

# Calibrated on isolated 120-query DEV (DEV_40 + zero-overlap DEV_MULTIHOP_80).
MEMORY_RECALL_MIN_SCORE = 0.16
MEMORY_RECALL_SECONDARY_MIN_SCORE = 0.10
MEMORY_MULTIHOP_UNCERTAINTY_CEILING = 0.20
MEMORY_MAX_PER_SESSION = 2
MEMORY_RERANK_POOL_LIMIT = 40
MEMORY_SHORTLIST_RRF_K = 20.0
MEMORY_DIVERSITY_MIN_RATIO = 0.35

_EN_SHORTLIST_STOPWORDS: frozenset[str] = frozenset(
    {
        "in", "on", "at", "to", "of", "is", "it", "be", "as", "by", "or", "an", "if",
        "so", "no", "up", "do", "we", "me", "my", "he", "us", "am", "go",
        "the", "and", "for", "are", "but", "not", "you", "all", "can", "had",
        "her", "was", "one", "our", "out", "has", "his", "how", "man", "did",
        "get", "may", "now", "old", "see", "two", "way", "who", "any", "day",
        "what", "when", "with", "that", "this", "from", "have", "they", "were",
        "been", "will", "more", "some", "them", "than", "then", "into", "just",
        "about", "which", "their", "there", "would", "could", "should", "does",
    }
)
_ASCII_WORD_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")
_CJK_SEG_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def _extract_cjk_ngrams(text: str, *, limit: int = 12) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for seg in _CJK_SEG_RE.findall(text):
        for n in (2, 3):
            if len(seg) < n:
                continue
            for i in range(0, len(seg) - n + 1):
                gram = seg[i : i + n]
                if gram not in seen:
                    seen.add(gram)
                    out.append(gram)
                    if len(out) >= limit:
                        return out
    return out


def extract_clean_shortlist_tokens(query: str, *, q_tokens: Sequence[str] | None = None) -> tuple[list[str], list[str]]:
    """Return `(ascii_words, cjk_tokens)` with English stopword & substring noise stripped (pure Python, zero RAG/ORM)."""
    q_low = (query or "").casefold()
    ascii_words = [
        w
        for w in dict.fromkeys(_ASCII_WORD_RE.findall(q_low))
        if len(w) >= 2 and w not in _EN_SHORTLIST_STOPWORDS
    ][:12]
    if q_tokens is not None:
        cjk_tokens = [t for t in dict.fromkeys(q_tokens) if t and not t.isascii() and len(t) >= 2][:12]
    else:
        cjk_tokens = _extract_cjk_ngrams(query or "", limit=12)
    return ascii_words, cjk_tokens


def clean_lexical_coverage(
    query: str,
    content: str,
    *,
    q_tokens: Sequence[str] | None = None,
    precomputed: tuple[list[str], list[str]] | None = None,
) -> float:
    """Bounded `[0, 1]` lexical coverage using ASCII word-boundary matching + CJK substring matching."""
    ascii_words, cjk_tokens = (
        precomputed if precomputed is not None else extract_clean_shortlist_tokens(query, q_tokens=q_tokens)
    )
    total_toks = len(ascii_words) + len(cjk_tokens)
    if total_toks == 0:
        return 0.0
    c_low = str(content or "").casefold()
    hits = 0
    if ascii_words:
        c_words = set(_ASCII_WORD_RE.findall(c_low))
        hits += sum(1 for w in ascii_words if w in c_words)
    if cjk_tokens:
        hits += sum(1 for tok in cjk_tokens if tok in c_low)
    return min(1.0, hits / max(1, min(total_toks, 6)))


def rrf_shortlist_indices(
    cos_scores: Sequence[float],
    lex_scores: Sequence[float],
    *,
    top_n: int = MEMORY_RERANK_POOL_LIMIT,
    k: float = MEMORY_SHORTLIST_RRF_K,
    lex_weight: float = 0.45,
) -> list[int]:
    """Select top-N candidate indices via Reciprocal Rank Fusion of dense cosine and clean lexical ranks."""
    n = len(cos_scores)
    if n <= top_n:
        return list(range(n))
    dense_order = sorted(range(n), key=lambda i: cos_scores[i], reverse=True)
    lex_order = sorted(range(n), key=lambda i: (lex_scores[i], cos_scores[i]), reverse=True)
    d_rank = {idx: r for r, idx in enumerate(dense_order, start=1)}
    l_rank = {idx: r for r, idx in enumerate(lex_order, start=1)}
    fused = [
        (
            (1.0 / (k + d_rank[idx])) + (lex_weight / (k + l_rank[idx]) if lex_scores[idx] > 0.0 else 0.0),
            cos_scores[idx],
            idx,
        )
        for idx in range(n)
    ]
    fused.sort(reverse=True)
    return [idx for _, _, idx in fused[:top_n]]


def memory_session_group_key(item: Any) -> str:
    """Extract an optional session/source grouping key for soft per-session diversity."""
    if isinstance(item, Mapping):
        sid = item.get("session_id")
        if sid:
            return str(sid).strip()
        meta = item.get("meta")
        if isinstance(meta, Mapping) and meta.get("session_id"):
            return str(meta["session_id"]).strip()
        sref = item.get("source_ref")
        return str(sref).strip() if sref else ""
    meta = getattr(item, "meta", None)
    if isinstance(meta, Mapping) and meta.get("session_id"):
        return str(meta["session_id"]).strip()
    sref = getattr(item, "source_ref", None)
    return str(sref).strip() if sref else ""


def select_recalled_memories(
    ranked: Sequence[tuple[T, float]],
    *,
    primary_cutoff: float = MEMORY_RECALL_MIN_SCORE,
    secondary_cutoff: float = MEMORY_RECALL_SECONDARY_MIN_SCORE,
    max_items: int = 8,
    max_per_session: int | None = MEMORY_MAX_PER_SESSION,
    diversity_min_ratio: float = MEMORY_DIVERSITY_MIN_RATIO,
    session_key_fn: Callable[[T], str] | None = memory_session_group_key,
    bypass_item_fn: Callable[[T], bool] | None = None,
) -> tuple[list[tuple[T, float]], list[tuple[T, float, str]]]:
    """Apply Two-Stage Decoupled Gate + score-aware soft per-session diversity cap.

    1. Query-level OOD Gate: checks the highest-scoring non-bypass item against `primary_cutoff`.
       If no non-bypass item reaches `primary_cutoff`, all non-bypass items are rejected (OOD safe).
    2. Item-level Secondary Retention: once the query clears `primary_cutoff`, remaining items down
       to `secondary_cutoff` (<= `primary_cutoff`) are retained to rescue multi-session/multi-hop clues.
    3. Score-Aware Soft Session Diversity: caps items sharing the same session/source key at
       `max_per_session` during the primary pass, while admitting a deferred high-scoring same-session
       item ahead of any weaker cross-session candidate whose score falls below
       `deferred_best * diversity_min_ratio`, then backfilling remaining slots from overflow.
    """
    if not ranked or max_items <= 0:
        return [], []

    eff_sec = min(float(primary_cutoff), float(secondary_cutoff))
    top_non_bypass: float | None = None
    for item, score in ranked:
        if bypass_item_fn is not None and bypass_item_fn(item):
            continue
        top_non_bypass = float(score)
        break
    query_passed = top_non_bypass is not None and top_non_bypass >= float(primary_cutoff)

    passing: list[tuple[T, float]] = []
    filtered: list[tuple[T, float, str]] = []
    first_non_bypass_seen = False

    for item, raw_score in ranked:
        score = float(raw_score)
        is_bypass = bypass_item_fn is not None and bypass_item_fn(item)
        if is_bypass:
            passing.append((item, score))
            continue
        if not query_passed:
            filtered.append((item, score, f"below_primary_threshold:{primary_cutoff}"))
            continue
        if not first_non_bypass_seen:
            first_non_bypass_seen = True
            passing.append((item, score))
            continue
        if score < eff_sec:
            filtered.append((item, score, f"below_secondary_threshold:{eff_sec}"))
            continue
        passing.append((item, score))

    if not max_per_session or max_per_session <= 0 or session_key_fn is None:
        return passing[:max_items], filtered

    kept: list[tuple[T, float]] = []
    overflow: list[tuple[T, float]] = []
    sess_counts: dict[str, int] = {}
    raw_ratio = float(diversity_min_ratio)
    min_ratio = max(0.0, min(1.0, raw_ratio)) if math.isfinite(raw_ratio) else 0.0
    for item, score in passing:
        skey = session_key_fn(item)
        if skey and sess_counts.get(skey, 0) >= max_per_session:
            overflow.append((item, score))
            continue
        while (
            overflow
            and len(kept) < max_items
            and min_ratio > 0.0
            and overflow[0][1] > 0.0
            and score < overflow[0][1] * min_ratio
        ):
            ov_item, ov_score = overflow.pop(0)
            kept.append((ov_item, ov_score))
            ov_key = session_key_fn(ov_item)
            if ov_key:
                sess_counts[ov_key] = sess_counts.get(ov_key, 0) + 1
        if len(kept) >= max_items:
            break
        kept.append((item, score))
        if skey:
            sess_counts[skey] = sess_counts.get(skey, 0) + 1
        if len(kept) >= max_items:
            break

    if len(kept) < max_items and overflow:
        for pair in overflow:
            if len(kept) >= max_items:
                break
            kept.append(pair)

    return kept, filtered


__all__ = [
    "MEMORY_DIVERSITY_MIN_RATIO",
    "MEMORY_MAX_PER_SESSION",
    "MEMORY_MULTIHOP_UNCERTAINTY_CEILING",
    "MEMORY_RECALL_MIN_SCORE",
    "MEMORY_RECALL_SECONDARY_MIN_SCORE",
    "MEMORY_RERANK_POOL_LIMIT",
    "MEMORY_SHORTLIST_RRF_K",
    "clean_lexical_coverage",
    "extract_clean_shortlist_tokens",
    "memory_session_group_key",
    "rrf_shortlist_indices",
    "select_recalled_memories",
]
