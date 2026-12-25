"""Deterministic offline RAG provider fakes for structural/DB unit tests (zero ONNX, zero synonym tables)."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from app.ai.rag.providers.base import DEFAULT_EMBED_DIM, _l2_normalize, sigmoid_prob

_ASCII_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_NEGATION_MARKERS = ("不建议", "不要", "禁止", "不能", "而非", "not recommended")
_AFFIRMATIVE_MARKERS = ("强烈建议", "建议优先", "优先采用", "strongly recommend")


def _extract_features(text: str) -> list[tuple[str, float]]:
    low = (text or "").lower()
    feats: list[tuple[str, float]] = []
    for tok in _ASCII_TOKEN_RE.findall(low):
        feats.append((f"w:{tok}", 2.0))
    for run in _CJK_RUN_RE.findall(low):
        if len(run) == 1:
            feats.append((f"c1:{run}", 0.5))
        else:
            for i in range(len(run)):
                feats.append((f"c1:{run[i]}", 0.35))
            for i in range(len(run) - 1):
                feats.append((f"c2:{run[i : i + 2]}", 1.8))
    return feats


class DeterministicHashEmbeddingProvider:
    """Pure feature-hashing 512d L2-normalized embedder for deterministic PG/HNSW pipeline tests."""

    def __init__(self, *, model_id: str = "test-hash-embed-512", dim: int = DEFAULT_EMBED_DIM):
        self.model_id = model_id
        self.dim = dim
        self.base_url = "https://rag-fake.invalid/v1"

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for feat, weight in _extract_features(text):
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=4).digest()
            raw = int.from_bytes(digest, "little")
            idx = raw % self.dim
            sign = 1.0 if (raw & 1) == 0 else -1.0
            vec[idx] += sign * weight
        return _l2_normalize(vec)

    def embed_documents_sync(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]

    def embed_query_sync(self, text: str) -> list[float]:
        return self._embed_one(text)

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self.embed_documents_sync(texts)

    async def embed_query(self, text: str) -> list[float]:
        return self.embed_query_sync(text)


class DeterministicOverlapRerankProvider:
    """Pure lexical-overlap + polarity-alignment reranker for deterministic RAG v2 gate tests."""

    def __init__(self, *, model_id: str = "test-overlap-rerank"):
        self.model_id = model_id
        self.base_url = "https://rag-fake.invalid/v1"

    def rerank_sync(self, query: str, documents: Sequence[str]) -> list[float]:
        q_feats = {f: w for f, w in _extract_features(query)}
        q_total = sum(q_feats.values())
        if q_total <= 0.0:
            return [0.0 for _ in documents]
        q_low = (query or "").lower()
        q_neg = any(m in q_low for m in _NEGATION_MARKERS)
        scores: list[float] = []
        for doc in documents:
            d_feats = {f for f, _ in _extract_features(doc)}
            matched = sum(w for f, w in q_feats.items() if f in d_feats)
            overlap = matched / q_total
            d_low = (doc or "").lower()
            d_neg = any(m in d_low for m in _NEGATION_MARKERS)
            d_aff = any(m in d_low for m in _AFFIRMATIVE_MARKERS)
            polarity_bonus = 0.0
            if q_neg and overlap > 0.05:
                if d_neg:
                    polarity_bonus = 0.8
                elif d_aff:
                    polarity_bonus = -1.6
            logit = -3.8 + overlap * 10.5 + polarity_bonus
            scores.append(round(sigmoid_prob(logit), 6))
        return scores

    async def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        return self.rerank_sync(query, documents)
