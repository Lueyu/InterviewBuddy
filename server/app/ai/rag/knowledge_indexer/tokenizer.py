"""知识库 BM25 分词、停用词过滤、查询词提取与后台任务状态常量。"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import timedelta
from functools import lru_cache
import logging
import math
import re
from typing import Any
from uuid import uuid4

import jieba

log = logging.getLogger(__name__)

# Chunker & Index version identifier (used in 4D rag_lineage & chunk metadata)
CHUNKER_VERSION = "tiktoken_v3_900_220_40"

_LOCATOR_RE = re.compile(r"<!--\s*cp:loc=([^\n>]+?)\s*-->")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_LATIN_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./+=-]{1,63}|\d+(?:\.\d+)?(?:ms|s|mb|gb|kb|%)?", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？])\s*|(?<=[.!?\n])\s+")

_STOP_TERMS = frozenset(
    {
        "的",
        "了",
        "在",
        "是",
        "我",
        "有",
        "和",
        "就",
        "不",
        "人",
        "都",
        "一",
        "一个",
        "上",
        "也",
        "很",
        "到",
        "说",
        "要",
        "去",
        "你",
        "会",
        "着",
        "没有",
        "看",
        "好",
        "自己",
        "这",
        "那",
        "与",
        "及",
        "或",
        "把",
        "被",
        "让",
        "给",
        "但",
        "而",
        "如果",
        "什么",
        "怎么",
        "如何",
        "为什么",
        "哪些",
        "请问",
        "帮我",
        "一下",
        "这个",
        "那个",
        "可以",
        "进行",
        "通过",
        "使用",
        "the",
        "and",
        "for",
        "with",
        "this",
        "that",
        "from",
        "into",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "what",
        "when",
        "where",
        "which",
        "how",
        "why",
    }
)

_ACTIVE_BG_TASKS: set[asyncio.Task[Any]] = set()
_WORKER_ID = f"kb-worker-{uuid4().hex[:8]}"
_LEASE_DURATION = timedelta(seconds=90)


_CJK_CHAR_COUNT_RE = re.compile(r"[\u4e00-\u9fff]")
_TIKTOKEN_ENC: Any | None = None
_TIKTOKEN_PROBED = False


def _get_tiktoken_encoding() -> Any | None:
    """Lazily load `cl100k_base` once; fall back safely when offline without cached BPE ranks."""
    global _TIKTOKEN_ENC, _TIKTOKEN_PROBED
    if _TIKTOKEN_PROBED:
        return _TIKTOKEN_ENC
    _TIKTOKEN_PROBED = True
    try:
        import tiktoken

        _TIKTOKEN_ENC = tiktoken.get_encoding("cl100k_base")
    except Exception:
        _TIKTOKEN_ENC = None
    return _TIKTOKEN_ENC


@lru_cache(maxsize=4096)
def count_tokens(text_input: str) -> int:
    """Estimate exact LLM/embedding tokens via `tiktoken(cl100k_base)` with deterministic offline fallback."""
    src = text_input or ""
    if not src:
        return 0
    enc = _get_tiktoken_encoding()
    if enc is not None:
        try:
            return len(enc.encode(src, disallowed_special=()))
        except Exception:
            pass
    cjk_chars = len(_CJK_CHAR_COUNT_RE.findall(src))
    non_cjk_chars = max(0, len(src) - cjk_chars)
    return max(1, int(math.ceil(cjk_chars * 1.45 + non_cjk_chars / 3.8)))


def scope_key_for_workspace(workspace_id: int | None) -> str:
    return f"ws:{workspace_id}" if workspace_id is not None else "public"


def _sanitize_tsvector_token(tok: str) -> str:
    clean = re.sub(r"[\s'\\:\x00|&!()*<>]+", "", tok.casefold()).strip()
    return clean[:96]


def tokenize_for_bm25(text_input: str) -> tuple[int, dict[str, int], str]:
    """Segment Chinese + technical identifiers into `(doc_len, token_freq, segmented_tokens)`."""
    src = (text_input or "").strip()
    if not src:
        return 0, {}, ""

    counts: Counter[str] = Counter()

    # 1. Exact technical identifiers & compound sub-parts (`iterative_scan` -> `iterative_scan`, `iterative`, `scan`)
    for m in _LATIN_IDENT_RE.finditer(src):
        raw_ident = _sanitize_tsvector_token(m.group(0))
        if len(raw_ident) >= 2 and raw_ident not in _STOP_TERMS:
            counts[raw_ident] += 1
            if any(sep in raw_ident for sep in ("_", "-", "=", "/", ".")):
                for part in re.split(r"[_\-=/\.]+", raw_ident):
                    p_clean = _sanitize_tsvector_token(part)
                    if len(p_clean) >= 2 and p_clean not in _STOP_TERMS and p_clean != raw_ident:
                        counts[p_clean] += 1

    # 2. Jieba search-mode Chinese word segmentation + CJK character bigrams for OOV technical terms
    for tok in jieba.cut_for_search(src):
        t = _sanitize_tsvector_token(tok)
        if not t or t in _STOP_TERMS:
            continue
        if len(t) == 1 and not ("\u4e00" <= t <= "\u9fff"):
            continue
        if re.fullmatch(r"[a-z0-9_./+=-]+", t):
            # Already handled with higher fidelity in step 1
            continue
        if len(t) >= 2:
            counts[t] += 1

    for run_m in _CJK_RUN_RE.finditer(src):
        run = run_m.group(0)
        limit = min(len(run) - 1, 24)
        for idx in range(limit):
            bg = run[idx : idx + 2]
            if bg not in _STOP_TERMS and bg not in counts:
                counts[bg] += 1

    # Bound dictionary size for pathological inputs while preserving highest-TF terms
    if len(counts) > 512:
        counts = Counter(dict(counts.most_common(512)))

    token_freq = {k: int(v) for k, v in counts.items() if v > 0}
    doc_len = sum(token_freq.values())
    # Repeat up to 3x in segmented_tokens for TSVECTOR compatibility; exact TF lives in `token_freq`
    seg_parts: list[str] = []
    for term, tf in sorted(token_freq.items()):
        seg_parts.extend([term] * min(tf, 3))
    return doc_len, token_freq, " ".join(seg_parts)


def extract_query_terms(query: str) -> list[str]:
    """Extract deduplicated informative query terms preserving specificity order."""
    _, tf, _ = tokenize_for_bm25(query)
    if not tf:
        return []
    # Prefer compound technical identifiers and multi-char terms first
    return sorted(
        tf.keys(),
        key=lambda t: (
            1 if ("_" in t or "-" in t or "=" in t) else 0,
            min(len(t), 8),
            tf[t],
        ),
        reverse=True,
    )[:24]
