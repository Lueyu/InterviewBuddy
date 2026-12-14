"""Unit tests for remote HTTP / SiliconFlow RAG providers, default ONNX disable, circuit breaker & BM25/router fallback."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from app.ai.harness import routing as routing_pkg
from app.ai.harness.routing import router as router_mod
from app.ai.rag import knowledge_v2
from app.ai.rag.providers import remote_http as remote_http_mod
from app.ai.rag.providers import (
    FastEmbedOnnxProvider,
    FastEmbedOnnxReranker,
    HttpRerankProvider,
    OpenAICompatibleEmbeddingProvider,
    RemoteRagUnavailableError,
    get_embedding_provider,
    get_optional_embedding_provider,
    get_optional_rerank_provider,
    get_rerank_provider,
    is_local_onnx_disabled,
    reset_default_rag_providers,
)


@pytest.fixture(autouse=True)
def _clean_rag_env(monkeypatch: pytest.MonkeyPatch):
    for key in (
        "RAG_DISABLE_LOCAL_ONNX",
        "RAG_EMBEDDING_PROVIDER",
        "RAG_EMBEDDING_BASE_URL",
        "RAG_EMBEDDING_API_KEY",
        "RAG_EMBEDDING_MODEL",
        "RAG_EMBEDDING_DIM",
        "RAG_EMBEDDING_BATCH_SIZE",
        "RAG_RERANK_PROVIDER",
        "RAG_RERANK_BASE_URL",
        "RAG_RERANK_API_KEY",
        "RAG_RERANK_MODEL",
        "RAG_RERANK_BATCH_SIZE",
        "SILICONFLOW_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    reset_default_rag_providers()
    yield
    reset_default_rag_providers()


def test_local_onnx_is_disabled_by_default_and_explicitly_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_local_onnx_disabled() is True
    with pytest.raises(RuntimeError, match="RAG_DISABLE_LOCAL_ONNX=1"):
        get_embedding_provider()
    with pytest.raises(RuntimeError, match="RAG_DISABLE_LOCAL_ONNX=1"):
        get_rerank_provider()
    assert get_optional_embedding_provider() is None
    assert get_optional_rerank_provider() is None

    # Explicit local opt-in re-enables FastEmbed providers without touching remote HTTP
    monkeypatch.setenv("RAG_DISABLE_LOCAL_ONNX", "0")
    reset_default_rag_providers()
    assert is_local_onnx_disabled() is False
    assert isinstance(get_embedding_provider(), FastEmbedOnnxProvider)
    assert isinstance(get_rerank_provider(), FastEmbedOnnxReranker)


def test_disable_local_onnx_guard_blocks_local_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_DISABLE_LOCAL_ONNX", "1")
    with pytest.raises(RuntimeError, match="RAG_DISABLE_LOCAL_ONNX=1"):
        get_embedding_provider()
    with pytest.raises(RuntimeError, match="RAG_DISABLE_LOCAL_ONNX=1"):
        get_rerank_provider()
    with pytest.raises(RuntimeError, match="RAG_DISABLE_LOCAL_ONNX=1"):
        FastEmbedOnnxProvider().embed_query_sync("test")
    with pytest.raises(RuntimeError, match="RAG_DISABLE_LOCAL_ONNX=1"):
        FastEmbedOnnxReranker().rerank_sync("test", ["doc"])


def test_siliconflow_preset_resolves_remote_embed_and_rerank_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-test-sf")

    emb = get_embedding_provider()
    rr = get_rerank_provider()
    assert isinstance(emb, OpenAICompatibleEmbeddingProvider)
    assert emb.base_url == "https://api.siliconflow.cn/v1"
    assert emb.model_id == "Qwen/Qwen3-Embedding-0.6B"
    assert emb.dim == 512
    assert emb.batch_size == 24

    assert isinstance(rr, HttpRerankProvider)
    assert rr.base_url == "https://api.siliconflow.cn/v1"
    assert rr.model_id == "BAAI/bge-reranker-v2-m3"


def test_siliconflow_missing_key_fails_closed_for_graceful_degradation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_EMBEDDING_PROVIDER", "siliconflow")
    monkeypatch.setenv("RAG_RERANK_PROVIDER", "siliconflow")
    with pytest.raises(RemoteRagUnavailableError):
        get_embedding_provider()
    with pytest.raises(RemoteRagUnavailableError):
        get_rerank_provider()
    assert get_optional_embedding_provider() is None
    assert get_optional_rerank_provider() is None


@pytest.mark.asyncio
async def test_openai_compatible_embedding_batches_and_formats_qwen3_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_batches: list[dict] = []

    async def fake_post(self: httpx.AsyncClient, url: str, *, headers: dict, json: dict) -> httpx.Response:
        seen_batches.append(json)
        n = len(json["input"])
        data = [{"index": i, "embedding": [1.0] + [0.0] * 511} for i in range(n)]
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    async def _allow_url(_url: str) -> None:
        return None

    monkeypatch.setattr(remote_http_mod, "validate_model_url", _allow_url)
    monkeypatch.setattr(remote_http_mod, "model_client", lambda _u, **kw: httpx.AsyncClient(**kw))
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    provider = OpenAICompatibleEmbeddingProvider(
        base_url="https://api.siliconflow.cn/v1",
        api_key="sk-test",
        model_id="Qwen/Qwen3-Embedding-0.6B",
        dim=512,
        batch_size=24,
    )
    docs = [f"chunk-{i}" for i in range(55)]
    vecs = await provider.embed_documents(docs)
    assert len(vecs) == 55
    assert [len(b["input"]) for b in seen_batches] == [24, 24, 7]
    assert seen_batches[0]["dimensions"] == 512

    seen_batches.clear()
    qvec = await provider.embed_query("为什么低基数过滤不建议用 HNSW")
    assert len(qvec) == 512
    assert seen_batches[0]["input"][0].startswith("Instruct: ")


def test_openai_compatible_embedding_falls_back_when_dimensions_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict] = []

    def fake_post(self: httpx.Client, url: str, *, headers: dict, json: dict) -> httpx.Response:
        calls.append(json)
        req = httpx.Request("POST", url)
        if "dimensions" in json:
            return httpx.Response(400, json={"error": "dimensions not supported"}, request=req)
        data = [{"index": 0, "embedding": [0.5] * 1024}]
        return httpx.Response(200, json={"data": data}, request=req)

    async def _allow_url(_url: str) -> None:
        return None

    monkeypatch.setattr(remote_http_mod, "validate_model_url", _allow_url)
    monkeypatch.setattr(httpx.Client, "post", fake_post)
    provider = OpenAICompatibleEmbeddingProvider(
        base_url="https://api.siliconflow.cn/v1",
        api_key="sk-test",
        model_id="BAAI/bge-m3",
        dim=512,
    )
    vecs = provider.embed_documents_sync(["hello world"])
    assert len(calls) == 2
    assert "dimensions" in calls[0]
    assert "dimensions" not in calls[1]
    assert len(vecs[0]) == 512


@pytest.mark.asyncio
async def test_http_rerank_batches_and_retries_429(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0
    batch_sizes: list[int] = []

    async def fake_sleep(_delay: float) -> None:
        return None

    async def fake_post(self: httpx.AsyncClient, url: str, *, headers: dict, json: dict) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        req = httpx.Request("POST", url)
        if attempts == 1:
            return httpx.Response(429, json={"error": "rate limit"}, request=req)
        n = len(json["documents"])
        batch_sizes.append(n)
        results = [{"index": i, "relevance_score": round(0.9 - i * 0.001, 4)} for i in range(n)]
        return httpx.Response(200, json={"results": results}, request=req)

    async def _allow_url(_url: str) -> None:
        return None

    monkeypatch.setattr(remote_http_mod, "validate_model_url", _allow_url)
    monkeypatch.setattr(remote_http_mod, "model_client", lambda _u, **kw: httpx.AsyncClient(**kw))
    monkeypatch.setattr("asyncio.sleep", fake_sleep)
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    rr = HttpRerankProvider(
        base_url="https://api.siliconflow.cn/v1",
        api_key="sk-test",
        model_id="BAAI/bge-reranker-v2-m3",
        batch_size=64,
    )
    scores = await rr.rerank("HNSW 过滤", [f"doc-{i}" for i in range(70)])
    assert len(scores) == 70
    assert batch_sizes == [64, 6]
    assert scores[0] == pytest.approx(0.9)


@pytest.mark.asyncio
async def test_remote_providers_open_circuit_breaker_on_repeated_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def fake_sleep(_delay: float) -> None:
        return None

    async def failing_post(self: httpx.AsyncClient, url: str, *, headers: dict, json: dict) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("simulated timeout")

    async def _allow_url(_url: str) -> None:
        return None

    monkeypatch.setattr(remote_http_mod, "validate_model_url", _allow_url)
    monkeypatch.setattr(remote_http_mod, "model_client", lambda _u, **kw: httpx.AsyncClient(**kw))
    monkeypatch.setattr("asyncio.sleep", fake_sleep)
    monkeypatch.setattr(httpx.AsyncClient, "post", failing_post)

    emb = OpenAICompatibleEmbeddingProvider(
        base_url="https://api.siliconflow.cn/v1",
        api_key="sk-test",
        model_id="Qwen/Qwen3-Embedding-0.6B",
        failure_threshold=2,
        recovery_seconds=60.0,
    )
    with pytest.raises(httpx.ReadTimeout):
        await emb.embed_query("first timeout")
    with pytest.raises(httpx.ReadTimeout):
        await emb.embed_query("second timeout")
    calls_before_open = calls
    assert emb._breaker.is_open is True

    # Circuit breaker fails fast without touching the network again
    with pytest.raises(RemoteRagUnavailableError, match="circuit breaker"):
        await emb.embed_query("third call fails fast")
    assert calls == calls_before_open


@pytest.mark.asyncio
async def test_retrieve_knowledge_v2_degrades_gracefully_to_pg_bm25(monkeypatch: pytest.MonkeyPatch) -> None:
    """When no remote key is set (or remote fails), retrieval returns PG Okapi BM25 results without error."""
    fake_chunk = SimpleNamespace(
        id=101,
        document_id=None,
        parent_chunk_id=None,
        source_kind="knowledge_doc",
        source_id="doc-1",
        chunk_index=0,
        locator_label="第 1 页",
        title="Outbox Pattern",
        chunk_text="事务性 Outbox 结合唯一约束可确保崩溃重放幂等性。",
        meta={"doc_title": "Outbox Pattern", "file_name": "outbox.md", "file_suffix": ".md"},
    )

    async def fake_stats(*_a, **_kw):
        return 10, 42.0, {"outbox": 2.1, "幂等": 1.8}

    async def fake_bm25(*_a, **_kw):
        return [{"row": fake_chunk, "bm25_score": 4.25}]

    monkeypatch.setattr(knowledge_v2, "_load_bm25_stats_and_idf", fake_stats)
    monkeypatch.setattr(knowledge_v2, "_stage1a_okapi_bm25", fake_bm25)

    # Case 1: Default RAG_DISABLE_LOCAL_ONNX=True and no SILICONFLOW_API_KEY
    out = await knowledge_v2.retrieve_knowledge_v2(
        SimpleNamespace(),
        workspace_id=1,
        query="Outbox 幂等重放",
        mode="hybrid_rrf_rerank",
        include_debug=True,
    )
    assert len(out["results"]) == 1
    assert "Outbox" in out["results"][0]["title"]
    assert out["degraded"] is True
    assert out["rerank_unavailable"] is True
    assert out["results"][0]["_debug"]["ce_eff_prob"] is None
    assert out["results"][0]["_debug"]["rerank_unavailable"] is True
    assert out["results"][0]["_debug"]["ce_score_source"] == "rerank_unavailable"
    assert out["diagnostics"]["degraded"] is True
    assert out["diagnostics"]["rerank_unavailable"] is True
    assert out["diagnostics"]["rerank_status"] == "rerank_unavailable"
    assert out["diagnostics"]["embedding_model"] == "bm25_degraded"
    assert out["diagnostics"]["rerank_model"] == "bm25_degraded"

    # Case 2: Remote SiliconFlow provider configured, but fails/circuit-breaks -> still returns BM25 cleanly
    class _BrokenEmbedder:
        model_id = "Qwen/Qwen3-Embedding-0.6B"
        dim = 512

        async def embed_query(self, _text: str):
            raise RemoteRagUnavailableError("circuit breaker open")

    class _BrokenReranker:
        model_id = "BAAI/bge-reranker-v2-m3"

        async def rerank(self, _q: str, _docs):
            raise httpx.ReadTimeout("rerank timeout")

    monkeypatch.setattr(knowledge_v2, "get_embedding_provider", lambda: _BrokenEmbedder())
    monkeypatch.setattr(knowledge_v2, "get_rerank_provider", lambda: _BrokenReranker())

    out_broken = await knowledge_v2.retrieve_knowledge_v2(
        SimpleNamespace(),
        workspace_id=1,
        query="Outbox 幂等重放",
        mode="hybrid_rrf_rerank",
        include_debug=True,
    )
    assert len(out_broken["results"]) == 1
    assert out_broken["diagnostics"]["degraded"] is True
    assert out_broken["diagnostics"]["rerank_unavailable"] is True
    assert out_broken["results"][0]["_debug"]["ce_eff_prob"] is None

    # Case 3: Weak noisy match under degraded fallback MUST be refused by calibrated degraded thresholds
    async def fake_weak_bm25(*_a, **_kw):
        return [{"row": fake_chunk, "bm25_score": 0.9}]

    monkeypatch.setattr(knowledge_v2, "_stage1a_okapi_bm25", fake_weak_bm25)
    out_weak = await knowledge_v2.retrieve_knowledge_v2(
        SimpleNamespace(),
        workspace_id=1,
        query="无关量子引力菜谱",
        mode="hybrid_rrf_rerank",
        include_debug=True,
    )
    assert out_weak["results"] == []
    assert out_weak["degraded"] is True
    assert out_weak["rerank_unavailable"] is True
    assert out_weak["diagnostics"]["rerank_status"] == "rerank_unavailable"

    # Case 4: Single-chunk workspace (IDF collapses at N=1) still admits literal multi-term match
    async def fake_tiny_stats(*_a, **_kw):
        return 1, 20.0, {"outbox": 0.2877, "幂等": 0.2877}

    async def fake_tiny_bm25(*_a, **_kw):
        return [{"row": fake_chunk, "bm25_score": 0.68}]

    monkeypatch.setattr(knowledge_v2, "_load_bm25_stats_and_idf", fake_tiny_stats)
    monkeypatch.setattr(knowledge_v2, "_stage1a_okapi_bm25", fake_tiny_bm25)
    out_tiny = await knowledge_v2.retrieve_knowledge_v2(
        SimpleNamespace(),
        workspace_id=1,
        query="Outbox 幂等重放",
        mode="hybrid_rrf_rerank",
        include_debug=True,
    )
    assert len(out_tiny["results"]) == 1
    assert out_tiny["rerank_unavailable"] is True
    assert out_tiny["diagnostics"]["thresholds_used"]["effective_DEGRADED_BM25_ANSWERABLE_SCORE"] < 1.0


@pytest.mark.asyncio
async def test_router_defaults_to_tier1_and_flash_llm_without_local_onnx(monkeypatch: pytest.MonkeyPatch) -> None:
    router_mod.clear_route_decision_cache()

    # Tier-1 deterministic rule still resolves at 0ms with no embedding provider
    t1 = await router_mod.route_hybrid_intent("粘贴一份阿里P6岗位JD帮我对标", selected_role="coach")
    assert t1.tier_used == "deterministic_rule"
    assert t1.role == "resume"

    # Colloquial intent with Flash loader escalates directly to Flash LLM without calling local ONNX
    class _FakeFlashAdapter:
        async def complete_structured(self, *_a, **_kw):
            parsed = router_mod.FlashIntentClassification(
                role="resume",
                action="project",
                panel_intent=None,
                confidence=0.90,
                is_ambiguous=False,
                rationale="Project framing request routed by Flash LLM.",
            )
            return SimpleNamespace(ok=True, parsed=parsed)

    monkeypatch.setattr(routing_pkg, "AgentAdapter", _FakeFlashAdapter)

    async def _flash_loader():
        return {"provider": "openai", "api_key": "sk-test", "base_url": "https://gateway.invalid/v1", "model": "deepseek-v4-flash"}

    t2 = await router_mod.route_hybrid_intent(
        "我写了一个异步任务调度引擎，想在二面讲出彩一点",
        flash_llm_config={
            "provider": "openai",
            "api_key": "sk-test",
            "base_url": "https://gateway.invalid/v1",
            "model": "deepseek-v4-flash",
        },
    )
    assert t2.tier_used == "flash_llm"
    assert t2.route_mode == "live_llm"
    assert (t2.role, t2.action) == ("resume", "project")

    # Without Flash LLM or embedding key, degrades cleanly to deterministic fallback (never claims ONNX
    # and never fabricates regex prototype scores even when a domain cue word appears)
    router_mod.clear_route_decision_cache()
    t_fallback = await router_mod.route_hybrid_intent("什么是分布式锁的 fencing token？")
    assert t_fallback.matched_rule_id == "default_concept_explain"
    assert t_fallback.tier_used == "rule_default_fallback"
    assert "onnx" not in t_fallback.route_mode.lower()

    router_mod.clear_route_decision_cache()
    t_no_fake_regex = await router_mod.route_hybrid_intent("我写了一个异步任务调度引擎，想在二面讲出彩一点")
    assert t_no_fake_regex.matched_rule_id == "default_concept_explain"
    assert t_no_fake_regex.tier_used == "rule_default_fallback"

    # Production lazy flash_config_loader stays at 0 extra LLM calls when no embedding provider is configured
    router_mod.clear_route_decision_cache()
    loader_calls = 0

    async def _counting_loader():
        nonlocal loader_calls
        loader_calls += 1
        return await _flash_loader()

    t_zero_extra = await router_mod.route_hybrid_intent(
        "Explain vector retrieval",
        flash_config_loader=_counting_loader,
    )
    assert t_zero_extra.matched_rule_id == "default_concept_explain"
    assert t_zero_extra.tier_used == "rule_default_fallback"
    assert loader_calls == 0

    # When remote SiliconFlow embedding is configured but fails, lazy flash_config_loader escalates to Flash LLM
    router_mod.clear_route_decision_cache()
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-sf-broken")
    reset_default_rag_providers()

    async def _broken_proto(_q: str):
        raise RemoteRagUnavailableError("simulated siliconflow timeout")

    monkeypatch.setattr(router_mod, "_score_semantic_prototypes_async", _broken_proto)
    t_remote_err_flash = await router_mod.route_hybrid_intent(
        "帮我看看这段经历怎么表述更有逻辑性",
        flash_config_loader=_flash_loader,
    )
    assert t_remote_err_flash.tier_used == "flash_llm"
    assert t_remote_err_flash.route_mode == "live_llm"


@pytest.mark.asyncio
async def test_remote_rag_enforces_outbound_ssrf_policy() -> None:
    emb = OpenAICompatibleEmbeddingProvider(
        base_url="http://169.254.169.254/v1",
        api_key="sk-test",
        model_id="Qwen/Qwen3-Embedding-0.6B",
    )
    with pytest.raises(RemoteRagUnavailableError, match="outbound policy"):
        await emb.embed_query("metadata probe")
    with pytest.raises(RemoteRagUnavailableError, match="outbound policy"):
        emb.embed_query_sync("metadata probe")

    rr = HttpRerankProvider(
        base_url="http://127.0.0.1:8080/v1",
        api_key="sk-test",
        model_id="BAAI/bge-reranker-v2-m3",
    )
    with pytest.raises(RemoteRagUnavailableError, match="outbound policy"):
        await rr.rerank("q", ["doc"])
    with pytest.raises(RemoteRagUnavailableError, match="outbound policy"):
        rr.rerank_sync("q", ["doc"])

