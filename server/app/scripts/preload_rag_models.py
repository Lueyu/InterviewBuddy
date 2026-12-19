"""Pre-download and verify local ONNX embedding & rerank models (`python -m app.scripts.preload_rag_models`)."""
from __future__ import annotations

import json

from app.ai.rag.providers import (
    get_optional_embedding_provider,
    get_optional_rerank_provider,
    is_local_onnx_disabled,
    resolve_fastembed_cache_dir,
)


def main() -> int:
    cache_dir = resolve_fastembed_cache_dir()
    embedder = get_optional_embedding_provider()
    reranker = get_optional_rerank_provider()
    if embedder is None or reranker is None:
        print(
            json.dumps(
                {
                    "ok": True,
                    "skipped": True,
                    "local_onnx_disabled": is_local_onnx_disabled(),
                    "reason": "No local ONNX or remote RAG provider configured; BM25 fallback active.",
                },
                ensure_ascii=False,
            )
        )
        return 0
    vec = embedder.embed_query_sync("PostgreSQL HNSW iterative_scan 召回验证")
    probs = reranker.rerank_sync("PostgreSQL HNSW", ["HNSW 图近似最近邻检索", "无关样例"])
    print(
        json.dumps(
            {
                "ok": len(vec) == embedder.dim and len(probs) == 2 and probs[0] > probs[1],
                "cache_dir": cache_dir,
                "embedding_model": embedder.model_id,
                "embedding_dim": len(vec),
                "rerank_model": reranker.model_id,
                "sample_probs": probs,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
