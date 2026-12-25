"""RAG Embedding 与 Rerank 提供方进程级单例注册表及测试上下文覆盖器。"""
from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from app.ai.rag.providers.base import (
    DEFAULT_EMBED_DIM,
    EmbeddingProvider,
    RerankProvider,
)
from app.ai.rag.providers.remote_http import (
    _SILICONFLOW_DEFAULT_BASE_URL,
    HttpRerankProvider,
    OpenAICompatibleEmbeddingProvider,
    RemoteRagUnavailableError,
)

_DEFAULT_EMBEDDER: EmbeddingProvider | None = None
_DEFAULT_RERANKER: RerankProvider | None = None
_LOCAL_RAG_OVERRIDE: dict[str, Any] | None = None
_PROVIDER_LOCK = threading.Lock()

_EMBEDDER_OVERRIDE: ContextVar[EmbeddingProvider | None] = ContextVar("rag_embedder_override", default=None)
_RERANKER_OVERRIDE: ContextVar[RerankProvider | None] = ContextVar("rag_reranker_override", default=None)


def set_local_rag_override(config: dict[str, Any] | None) -> None:
    """Install or clear local self-hosted RAG provider override loaded from encrypted AppSetting."""
    global _LOCAL_RAG_OVERRIDE, _DEFAULT_EMBEDDER, _DEFAULT_RERANKER
    with _PROVIDER_LOCK:
        _LOCAL_RAG_OVERRIDE = dict(config) if isinstance(config, dict) else None
        _DEFAULT_EMBEDDER = None
        _DEFAULT_RERANKER = None
    from app.ai.rag.context_cache import invalidate_rag_caches

    invalidate_rag_caches()


def get_local_rag_override() -> dict[str, Any] | None:
    """Return a shallow copy of the active local RAG provider override, if any."""
    with _PROVIDER_LOCK:
        return dict(_LOCAL_RAG_OVERRIDE) if _LOCAL_RAG_OVERRIDE is not None else None


def reset_default_rag_providers(*, clear_override: bool = False) -> None:
    """Reset cached singleton RAG providers (used in tests and config reloads)."""
    global _DEFAULT_EMBEDDER, _DEFAULT_RERANKER, _LOCAL_RAG_OVERRIDE
    with _PROVIDER_LOCK:
        _DEFAULT_EMBEDDER = None
        _DEFAULT_RERANKER = None
        if clear_override:
            _LOCAL_RAG_OVERRIDE = None
    from app.ai.rag.context_cache import invalidate_rag_caches

    invalidate_rag_caches()


def _build_override_embedder(cfg: dict[str, Any]) -> EmbeddingProvider:
    mode = str(cfg.get("mode") or "remote").strip().lower()
    if mode == "lexical_only":
        raise RemoteRagUnavailableError("Local RAG is configured in lexical-only basic search mode.")
    base_url = str(cfg.get("base_url") or _SILICONFLOW_DEFAULT_BASE_URL).strip().rstrip("/")
    api_key = str(cfg.get("api_key") or "").strip()
    if not base_url:
        raise RemoteRagUnavailableError("Local RAG base_url is missing.")
    if "siliconflow" in base_url.lower() and not api_key:
        raise RemoteRagUnavailableError("SiliconFlow API key is required.")
    default_model = "Qwen/Qwen3-Embedding-4B" if "siliconflow" in base_url.lower() else "BAAI/bge-m3"
    model_id = str(cfg.get("embedding_model") or default_model).strip() or default_model
    dim = int(cfg.get("embedding_dim") or 512)
    return OpenAICompatibleEmbeddingProvider(
        base_url=base_url,
        api_key=api_key,
        model_id=model_id,
        dim=dim,
        batch_size=int(os.environ.get("RAG_EMBEDDING_BATCH_SIZE", "24")),
        query_timeout=float(os.environ.get("RAG_EMBEDDING_QUERY_TIMEOUT_SECONDS", "3.5")),
    )


def _build_override_reranker(cfg: dict[str, Any]) -> RerankProvider:
    mode = str(cfg.get("mode") or "remote").strip().lower()
    if mode == "lexical_only":
        raise RemoteRagUnavailableError("Local RAG is configured in lexical-only basic search mode.")
    rerank_model = str(cfg.get("rerank_model") or "").strip()
    if not rerank_model:
        raise RemoteRagUnavailableError("Local RAG rerank model is unset.")
    base_url = str(cfg.get("base_url") or _SILICONFLOW_DEFAULT_BASE_URL).strip().rstrip("/")
    api_key = str(cfg.get("api_key") or "").strip()
    if not base_url:
        raise RemoteRagUnavailableError("Local RAG base_url is missing.")
    if "siliconflow" in base_url.lower() and not api_key:
        raise RemoteRagUnavailableError("SiliconFlow API key is required for reranking.")
    return HttpRerankProvider(
        base_url=base_url,
        api_key=api_key,
        model_id=rerank_model,
        batch_size=int(os.environ.get("RAG_RERANK_BATCH_SIZE", "64")),
        timeout=float(os.environ.get("RAG_RERANK_TIMEOUT_SECONDS", "2.5")),
        wall_budget=float(os.environ.get("RAG_RERANK_WALL_BUDGET_SECONDS", "3.0")),
    )


def get_embedding_provider() -> EmbeddingProvider:
    override = _EMBEDDER_OVERRIDE.get()
    if override is not None:
        return override
    global _DEFAULT_EMBEDDER
    if _DEFAULT_EMBEDDER is None:
        with _PROVIDER_LOCK:
            if _DEFAULT_EMBEDDER is None:
                if _LOCAL_RAG_OVERRIDE is not None:
                    _DEFAULT_EMBEDDER = _build_override_embedder(_LOCAL_RAG_OVERRIDE)
                    return _DEFAULT_EMBEDDER
                kind = os.environ.get("RAG_EMBEDDING_PROVIDER", "").strip().lower()
                sf_key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
                embed_key = os.environ.get("RAG_EMBEDDING_API_KEY", "").strip()
                api_key = embed_key or sf_key
                base_url = os.environ.get("RAG_EMBEDDING_BASE_URL", "").strip()
                if not kind:
                    if api_key:
                        kind = "siliconflow" if not base_url or "siliconflow" in base_url.lower() else "http"
                    elif base_url:
                        kind = "http"
                    else:
                        raise RemoteRagUnavailableError(
                            "Remote RAG embedding provider is not configured; "
                            "set SILICONFLOW_API_KEY / RAG_EMBEDDING_BASE_URL or rely on PostgreSQL BM25 fallback."
                        )
                if kind in {"http", "siliconflow"}:
                    resolved_url = base_url or (_SILICONFLOW_DEFAULT_BASE_URL if (kind == "siliconflow" or sf_key) else "")
                    if not resolved_url:
                        raise RuntimeError("RAG_EMBEDDING_BASE_URL is required when RAG_EMBEDDING_PROVIDER=http")
                    if "siliconflow" in resolved_url.lower() and not api_key:
                        raise RemoteRagUnavailableError(
                            "SILICONFLOW_API_KEY or RAG_EMBEDDING_API_KEY is required for SiliconFlow embeddings."
                        )
                    default_model = (
                        "Qwen/Qwen3-Embedding-4B"
                        if "siliconflow" in resolved_url.lower() or kind == "siliconflow"
                        else "BAAI/bge-m3"
                    )
                    _DEFAULT_EMBEDDER = OpenAICompatibleEmbeddingProvider(
                        base_url=resolved_url,
                        api_key=api_key,
                        model_id=os.environ.get("RAG_EMBEDDING_MODEL", default_model).strip() or default_model,
                        dim=int(os.environ.get("RAG_EMBEDDING_DIM", str(DEFAULT_EMBED_DIM))),
                        batch_size=int(os.environ.get("RAG_EMBEDDING_BATCH_SIZE", "24")),
                        query_timeout=float(os.environ.get("RAG_EMBEDDING_QUERY_TIMEOUT_SECONDS", "3.5")),
                    )
                else:
                    raise RemoteRagUnavailableError(
                        f"Unsupported RAG_EMBEDDING_PROVIDER={kind!r}; local ONNX has been retired. "
                        "Use 'siliconflow' or 'http'."
                    )
    return _DEFAULT_EMBEDDER


def get_rerank_provider() -> RerankProvider:
    override = _RERANKER_OVERRIDE.get()
    if override is not None:
        return override
    global _DEFAULT_RERANKER
    if _DEFAULT_RERANKER is None:
        with _PROVIDER_LOCK:
            if _DEFAULT_RERANKER is None:
                if _LOCAL_RAG_OVERRIDE is not None:
                    _DEFAULT_RERANKER = _build_override_reranker(_LOCAL_RAG_OVERRIDE)
                    return _DEFAULT_RERANKER
                kind = os.environ.get("RAG_RERANK_PROVIDER", "").strip().lower()
                sf_key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
                api_key = (
                    os.environ.get("RAG_RERANK_API_KEY", "").strip()
                    or os.environ.get("RAG_EMBEDDING_API_KEY", "").strip()
                    or sf_key
                )
                base_url = (
                    os.environ.get("RAG_RERANK_BASE_URL", "").strip()
                    or os.environ.get("RAG_EMBEDDING_BASE_URL", "").strip()
                )
                if not kind:
                    if api_key:
                        kind = "siliconflow" if not base_url or "siliconflow" in base_url.lower() else "http"
                    elif base_url:
                        kind = "http"
                    else:
                        raise RemoteRagUnavailableError(
                            "Remote RAG rerank provider is not configured; "
                            "set SILICONFLOW_API_KEY / RAG_RERANK_BASE_URL or rely on BM25/RRF fallback."
                        )
                if kind in {"http", "siliconflow"}:
                    resolved_url = base_url or (_SILICONFLOW_DEFAULT_BASE_URL if (kind == "siliconflow" or sf_key) else "")
                    if not resolved_url:
                        raise RuntimeError("RAG_RERANK_BASE_URL is required when RAG_RERANK_PROVIDER=http")
                    if "siliconflow" in resolved_url.lower() and not api_key:
                        raise RemoteRagUnavailableError(
                            "SILICONFLOW_API_KEY or RAG_RERANK_API_KEY is required for SiliconFlow reranking."
                        )
                    _DEFAULT_RERANKER = HttpRerankProvider(
                        base_url=resolved_url,
                        api_key=api_key,
                        model_id=os.environ.get("RAG_RERANK_MODEL", "Qwen/Qwen3-Reranker-4B").strip()
                        or "Qwen/Qwen3-Reranker-4B",
                        batch_size=int(os.environ.get("RAG_RERANK_BATCH_SIZE", "64")),
                        timeout=float(os.environ.get("RAG_RERANK_TIMEOUT_SECONDS", "2.5")),
                        wall_budget=float(os.environ.get("RAG_RERANK_WALL_BUDGET_SECONDS", "3.0")),
                    )
                else:
                    raise RemoteRagUnavailableError(
                        f"Unsupported RAG_RERANK_PROVIDER={kind!r}; local ONNX has been retired. "
                        "Use 'siliconflow' or 'http'."
                    )
    return _DEFAULT_RERANKER


def get_optional_embedding_provider() -> EmbeddingProvider | None:
    """Return active embedding provider or None when disabled/unconfigured (allows PG BM25 fallback)."""
    try:
        return get_embedding_provider()
    except Exception:
        return None


def get_optional_rerank_provider() -> RerankProvider | None:
    """Return active rerank provider or None when disabled/unconfigured (allows BM25/RRF fallback)."""
    try:
        return get_rerank_provider()
    except Exception:
        return None


@contextmanager
def using_rag_providers(
    *,
    embedder: EmbeddingProvider | None = None,
    reranker: RerankProvider | None = None,
) -> Iterator[None]:
    tok_e = _EMBEDDER_OVERRIDE.set(embedder) if embedder is not None else None
    tok_r = _RERANKER_OVERRIDE.set(reranker) if reranker is not None else None
    try:
        yield
    finally:
        if tok_e is not None:
            _EMBEDDER_OVERRIDE.reset(tok_e)
        if tok_r is not None:
            _RERANKER_OVERRIDE.reset(tok_r)
