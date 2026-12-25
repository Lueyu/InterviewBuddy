"""可插拔远程 HTTP（SiliconFlow / OpenAI 兼容）向量与 Cross-Encoder 重排底座。"""
from app.ai.rag.providers import base, registry, remote_http
from app.ai.rag.providers.base import (
    DEFAULT_EMBED_DIM,
    EmbeddingProvider,
    RerankProvider,
    cosine_similarity,
    sigmoid_prob,
)
from app.ai.rag.providers.registry import (
    get_embedding_provider,
    get_local_rag_override,
    get_optional_embedding_provider,
    get_optional_rerank_provider,
    get_rerank_provider,
    reset_default_rag_providers,
    set_local_rag_override,
    using_rag_providers,
)
from app.ai.rag.providers.remote_http import (
    HttpRerankProvider,
    OpenAICompatibleEmbeddingProvider,
    RemoteRagUnavailableError,
)

__all__ = [
    "DEFAULT_EMBED_DIM",
    "EmbeddingProvider",
    "HttpRerankProvider",
    "OpenAICompatibleEmbeddingProvider",
    "RemoteRagUnavailableError",
    "RerankProvider",
    "base",
    "cosine_similarity",
    "get_embedding_provider",
    "get_local_rag_override",
    "get_optional_embedding_provider",
    "get_optional_rerank_provider",
    "get_rerank_provider",
    "registry",
    "remote_http",
    "reset_default_rag_providers",
    "set_local_rag_override",
    "sigmoid_prob",
    "using_rag_providers",
]
