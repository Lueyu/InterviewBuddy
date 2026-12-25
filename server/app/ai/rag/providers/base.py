"""Core protocols and math primitives for remote HTTP RAG embedding and Cross-Encoder reranking."""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Protocol

DEFAULT_EMBED_DIM = 512
_BGE_ZH_QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")


def _l2_normalize(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(float(v) * float(v) for v in vec))
    if norm <= 1e-12:
        return [0.0 for _ in vec]
    inv = 1.0 / norm
    return [round(float(v) * inv, 6) for v in vec]


def sigmoid_prob(logit: float) -> float:
    """Numerically stable Sigmoid mapping Cross-Encoder raw logit z -> (0, 1)."""
    z = float(logit)
    if not math.isfinite(z):
        return 0.0
    if z >= 0.0:
        ez = math.exp(-min(z, 60.0))
        return 1.0 / (1.0 + ez)
    ez = math.exp(max(z, -60.0))
    return ez / (1.0 + ez)


def cosine_similarity(vec_a: Sequence[float] | None, vec_b: Sequence[float] | None) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for a, b in zip(vec_a, vec_b):
        fa = float(a)
        fb = float(b)
        dot += fa * fb
        na += fa * fa
        nb += fb * fb
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / math.sqrt(na * nb)


class EmbeddingProvider(Protocol):
    model_id: str
    dim: int

    def embed_documents_sync(self, texts: Sequence[str]) -> list[list[float]]: ...
    def embed_query_sync(self, text: str) -> list[float]: ...
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...
    async def embed_query(self, text: str) -> list[float]: ...


class RerankProvider(Protocol):
    model_id: str

    def rerank_sync(self, query: str, documents: Sequence[str]) -> list[float]: ...
    async def rerank(self, query: str, documents: Sequence[str]) -> list[float]: ...
