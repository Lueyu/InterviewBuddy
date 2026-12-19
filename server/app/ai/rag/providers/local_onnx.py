"""Pluggable Neural Embedding & Cross-Encoder Rerank Providers for Hybrid RAG v2 & A6 Memory.

Default local CPU stack (100% permissive MIT/Apache-2.0):
- Dense Bi-Encoder: `BAAI/bge-small-zh-v1.5` (512-d L2-normalized ONNX via `fastembed`)
- Cross-Encoder Reranker: `BAAI/bge-reranker-base` (joint query-passage cross-attention ONNX via `fastembed`, Sigmoid-calibrated)

Cloud / private GPU server upgrade path (zero code change, env-configured):
- `OpenAICompatibleEmbeddingProvider` (`/v1/embeddings`, e.g. `BAAI/bge-m3` or `text-embedding-3-small`, 512d MRL or 1024d shadow column)
- `HttpRerankProvider` (`/v1/rerank`, e.g. `BAAI/bge-reranker-v2-m3`)
"""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
import math
import os
from pathlib import Path
import re
import threading
from typing import Any, Protocol


os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

DEFAULT_LOCAL_EMBED_MODEL = "BAAI/bge-small-zh-v1.5"
DEFAULT_LOCAL_EMBED_DIM = 512
DEFAULT_LOCAL_RERANK_MODEL = "BAAI/bge-reranker-base"
_BGE_ZH_QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")


def resolve_fastembed_cache_dir() -> str:
    """Resolve a stable, temp-override-immune directory for ONNX weights."""
    explicit = (
        os.environ.get("INTERVIEWBUDDY_FASTEMBED_CACHE")
        or os.environ.get("CAREERPILOT_FASTEMBED_CACHE")
        or os.environ.get("FASTEMBED_CACHE_PATH")
        or ""
    ).strip()
    if explicit:
        return explicit

    home = Path.home()
    candidates = [
        home / ".cache" / "fastembed",
        home / "AppData" / "Local" / "Temp" / "fastembed_cache",
        Path("/opt/interviewbuddy/models/fastembed"),
        Path("/opt/careerpilot/models/fastembed"),
    ]
    for cand in candidates:
        try:
            if cand.is_dir() and any(cand.glob("models--*")):
                return str(cand)
        except OSError:
            continue

    target = home / ".cache" / "fastembed"
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return str(target)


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


_DEFAULT_ONNX_THREADS = max(2, min(4, (os.cpu_count() or 4) // 2))


_FALSY_ENV_VALUES = frozenset({"0", "false", "no", "off"})


def _is_truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def is_local_onnx_disabled() -> bool:
    """Return True unless local ONNX (`fastembed`) is explicitly opted in via `RAG_DISABLE_LOCAL_ONNX=0`."""
    raw = os.environ.get("RAG_DISABLE_LOCAL_ONNX")
    if raw is None or not raw.strip():
        return True
    return raw.strip().lower() not in _FALSY_ENV_VALUES


def _assert_local_onnx_allowed() -> None:
    if is_local_onnx_disabled():
        raise RuntimeError(
            "Local ONNX RAG models are disabled (RAG_DISABLE_LOCAL_ONNX=1); "
            "configure SILICONFLOW_API_KEY / remote HTTP RAG providers or set RAG_DISABLE_LOCAL_ONNX=0."
        )


class FastEmbedOnnxProvider:
    """Thread-safe local ONNX Bi-Encoder (`BAAI/bge-small-zh-v1.5`, 512-d)."""

    def __init__(
        self,
        model_name: str = DEFAULT_LOCAL_EMBED_MODEL,
        dim: int = DEFAULT_LOCAL_EMBED_DIM,
        threads: int = _DEFAULT_ONNX_THREADS,
    ):
        self.model_id = model_name
        self.dim = dim
        self._threads = threads
        self._lock = threading.Lock()
        self._model: Any = None

    def _ensure_model(self) -> Any:
        _assert_local_onnx_allowed()
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from fastembed import TextEmbedding

                    cdir = resolve_fastembed_cache_dir()
                    try:
                        self._model = TextEmbedding(
                            model_name=self.model_id,
                            cache_dir=cdir,
                            threads=self._threads,
                            local_files_only=True,
                        )
                    except Exception:
                        self._model = TextEmbedding(
                            model_name=self.model_id,
                            cache_dir=cdir,
                            threads=self._threads,
                        )
        return self._model

    def embed_documents_sync(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        cleaned = [(t or "").strip()[:4000] or " " for t in texts]
        model = self._ensure_model()
        raw_vecs = list(model.embed(cleaned, batch_size=32))
        return [_l2_normalize(v.tolist() if hasattr(v, "tolist") else list(v)) for v in raw_vecs]

    def embed_query_sync(self, text: str) -> list[float]:
        q = (text or "").strip()[:1000]
        if not q:
            return [0.0] * self.dim
        if (
            "bge-" in self.model_id.lower()
            and "zh" in self.model_id.lower()
            and _CJK_CHAR_RE.search(q)
            and not q.startswith(_BGE_ZH_QUERY_INSTRUCTION)
        ):
            q = _BGE_ZH_QUERY_INSTRUCTION + q
        model = self._ensure_model()
        raw = next(iter(model.embed([q], batch_size=1)))
        return _l2_normalize(raw.tolist() if hasattr(raw, "tolist") else list(raw))

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return await asyncio.to_thread(self.embed_documents_sync, list(texts))

    async def embed_query(self, text: str) -> list[float]:
        return await asyncio.to_thread(self.embed_query_sync, text)


class FastEmbedOnnxReranker:
    """Thread-safe local ONNX Cross-Encoder (`BAAI/bge-reranker-base`, Sigmoid-calibrated)."""

    def __init__(self, model_name: str = DEFAULT_LOCAL_RERANK_MODEL, threads: int = _DEFAULT_ONNX_THREADS):
        self.model_id = model_name
        self._threads = threads
        self._lock = threading.Lock()
        self._model: Any = None

    def _ensure_model(self) -> Any:
        _assert_local_onnx_allowed()
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from fastembed.rerank.cross_encoder import TextCrossEncoder

                    cdir = resolve_fastembed_cache_dir()
                    try:
                        self._model = TextCrossEncoder(
                            model_name=self.model_id,
                            cache_dir=cdir,
                            threads=self._threads,
                            local_files_only=True,
                        )
                    except Exception:
                        self._model = TextCrossEncoder(
                            model_name=self.model_id,
                            cache_dir=cdir,
                            threads=self._threads,
                        )
        return self._model

    def rerank_sync(self, query: str, documents: Sequence[str]) -> list[float]:
        q = (query or "").strip()[:280]
        if not q or not documents:
            return [0.0 for _ in documents]
        # Child chunks target ~310 chars; bounding at 340 chars + batch_size=4 avoids quadratic padding spikes
        indexed_docs = sorted(
            enumerate((d or "").strip()[:390] or " " for d in documents),
            key=lambda pair: len(pair[1]),
        )
        model = self._ensure_model()
        logits = list(model.rerank(q, [d for _, d in indexed_docs], batch_size=4))
        out = [0.0] * len(documents)
        for (orig_idx, _), z in zip(indexed_docs, logits):
            out[orig_idx] = round(sigmoid_prob(float(z)), 6)
        return out

    async def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        if not documents:
            return []
        return await asyncio.to_thread(self.rerank_sync, query, list(documents))
