"""OpenAI-compatible / SiliconFlow 远程向量与 Cross-Encoder 重排客户端（含分批与指数退避重试）。"""
from __future__ import annotations

import asyncio
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any

import httpx

from app.ai.rag.providers.base import (
    _BGE_ZH_QUERY_INSTRUCTION,
    _CJK_CHAR_RE,
    _l2_normalize,
    sigmoid_prob,
)
from app.platform.security.outbound import (
    ModelOutboundPolicy,
    OutboundPolicyError,
    model_client,
    validate_model_url,
)


def _validate_sync_url(url: str, label: str) -> None:
    """Enforce outbound SSRF policy synchronously (scheme, private/metadata IPs, and DNS when safe)."""
    try:
        ModelOutboundPolicy.deployment().endpoint(url)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(validate_model_url(url))
    except OutboundPolicyError as exc:
        raise RemoteRagUnavailableError(f"{label} endpoint blocked by outbound policy: {exc.detail}") from exc

_QWEN3_QUERY_INSTRUCTION = (
    "Instruct: Given a technical search query, retrieve relevant passages that answer the query\nQuery: "
)
_SILICONFLOW_DEFAULT_BASE_URL = "https://api.siliconflow.cn/v1"
_RETRYABLE_HTTP_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_DEFAULT_CIRCUIT_FAILURE_THRESHOLD = 3
_DEFAULT_CIRCUIT_RECOVERY_SECONDS = 30.0


class RemoteRagUnavailableError(RuntimeError):
    """Raised when a remote RAG provider is unconfigured, failing, or circuit-broken."""


class _CircuitBreaker:
    """Thread-safe consecutive-failure circuit breaker for remote RAG HTTP endpoints."""

    def __init__(self, *, failure_threshold: int = _DEFAULT_CIRCUIT_FAILURE_THRESHOLD, recovery_seconds: float = _DEFAULT_CIRCUIT_RECOVERY_SECONDS):
        self._threshold = max(1, int(failure_threshold))
        self._recovery = max(0.1, float(recovery_seconds))
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_until = 0.0

    def ensure_closed(self, label: str) -> None:
        now = time.monotonic()
        with self._lock:
            if self._opened_until > now:
                raise RemoteRagUnavailableError(f"Remote RAG {label} circuit breaker is open; degrading to BM25.")

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_until = 0.0

    def record_failure(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._failures += 1
            if self._failures >= self._threshold:
                self._opened_until = now + self._recovery

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._opened_until > time.monotonic()


class OpenAICompatibleEmbeddingProvider:
    """Async/sync OpenAI-compatible `/v1/embeddings` provider (SiliconFlow, Bailian, OpenAI, vLLM)."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model_id: str,
        dim: int = 512,
        batch_size: int = 24,
        timeout: float = 20.0,
        query_timeout: float = 3.5,
        failure_threshold: int = _DEFAULT_CIRCUIT_FAILURE_THRESHOLD,
        recovery_seconds: float = _DEFAULT_CIRCUIT_RECOVERY_SECONDS,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_id = model_id
        self.dim = dim
        self.batch_size = max(1, min(64, int(batch_size)))
        self.timeout = timeout
        self.query_timeout = max(0.5, float(query_timeout))
        self._send_dimensions = dim in (512, 1024)
        self._breaker = _CircuitBreaker(failure_threshold=failure_threshold, recovery_seconds=recovery_seconds)
        self._query_cache_lock = threading.Lock()
        self._query_cache: OrderedDict[str, tuple[float, list[float]]] = OrderedDict()
        self._query_cache_ttl = 120.0
        self._query_cache_max = 256

    def _get_cached_query_vec(self, formatted_query: str) -> list[float] | None:
        now = time.monotonic()
        with self._query_cache_lock:
            entry = self._query_cache.get(formatted_query)
            if entry is None:
                return None
            exp, vec = entry
            if exp <= now:
                self._query_cache.pop(formatted_query, None)
                return None
            self._query_cache.move_to_end(formatted_query)
            return list(vec)

    def _put_cached_query_vec(self, formatted_query: str, vec: list[float]) -> None:
        now = time.monotonic()
        with self._query_cache_lock:
            self._query_cache[formatted_query] = (now + self._query_cache_ttl, list(vec))
            self._query_cache.move_to_end(formatted_query)
            while len(self._query_cache) > self._query_cache_max:
                self._query_cache.popitem(last=False)

    def _ensure_ready(self) -> None:
        if not self.api_key and "siliconflow" in self.base_url.lower():
            raise RemoteRagUnavailableError("SiliconFlow API key is missing; degrading to BM25.")
        self._breaker.ensure_closed("embedding")

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _format_query_input(self, text: str) -> str:
        q = (text or "").strip()[:1500]
        if not q:
            return ""
        low = self.model_id.lower()
        if "qwen3-embedding" in low and not q.startswith("Instruct:"):
            return _QWEN3_QUERY_INSTRUCTION + q
        if "bge-" in low and "zh" in low and _CJK_CHAR_RE.search(q) and not q.startswith(_BGE_ZH_QUERY_INSTRUCTION):
            return _BGE_ZH_QUERY_INSTRUCTION + q
        return q

    def _build_payload(self, batch: list[str], *, include_dim: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model_id,
            "input": [(t or "").strip()[:6000] or " " for t in batch],
            "encoding_format": "float",
        }
        if include_dim and self.dim in (512, 1024):
            payload["dimensions"] = self.dim
        return payload

    def _parse_batch(self, body: dict[str, Any]) -> list[list[float]]:
        ordered = sorted(body.get("data") or [], key=lambda item: item.get("index", 0))
        return [_l2_normalize(item["embedding"][: self.dim]) for item in ordered]

    def _post_batch_sync(self, client: httpx.Client, batch: list[str]) -> list[list[float]]:
        self._ensure_ready()
        url = f"{self.base_url}/embeddings"
        for attempt in range(3):
            include_dim = self._send_dimensions
            payload = self._build_payload(batch, include_dim=include_dim)
            try:
                resp = client.post(url, headers=self._headers(), json=payload)
                if resp.status_code == 400 and include_dim:
                    self._send_dimensions = False
                    resp = client.post(
                        url,
                        headers=self._headers(),
                        json=self._build_payload(batch, include_dim=False),
                    )
                if resp.status_code in _RETRYABLE_HTTP_STATUS and attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                resp.raise_for_status()
                parsed = self._parse_batch(resp.json())
                self._breaker.record_success()
                return parsed
            except httpx.HTTPStatusError:
                self._breaker.record_failure()
                raise
            except (httpx.TransportError, ValueError):
                if attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                self._breaker.record_failure()
                raise
        self._breaker.record_failure()
        raise RemoteRagUnavailableError("Embedding retry exhaustion")

    async def _post_batch_async(self, client: httpx.AsyncClient, batch: list[str]) -> list[list[float]]:
        self._ensure_ready()
        url = f"{self.base_url}/embeddings"
        for attempt in range(3):
            include_dim = self._send_dimensions
            payload = self._build_payload(batch, include_dim=include_dim)
            try:
                resp = await client.post(url, headers=self._headers(), json=payload)
                if resp.status_code == 400 and include_dim:
                    self._send_dimensions = False
                    resp = await client.post(
                        url,
                        headers=self._headers(),
                        json=self._build_payload(batch, include_dim=False),
                    )
                if resp.status_code in _RETRYABLE_HTTP_STATUS and attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))
                    continue
                resp.raise_for_status()
                parsed = self._parse_batch(resp.json())
                self._breaker.record_success()
                return parsed
            except httpx.HTTPStatusError:
                self._breaker.record_failure()
                raise
            except (httpx.TransportError, ValueError):
                if attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))
                    continue
                self._breaker.record_failure()
                raise
        self._breaker.record_failure()
        raise RemoteRagUnavailableError("Embedding retry exhaustion")

    def embed_documents_sync(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        url = f"{self.base_url}/embeddings"
        _validate_sync_url(url, "Embedding")
        items = list(texts)
        out: list[list[float]] = []
        with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False) as client:
            for start in range(0, len(items), self.batch_size):
                out.extend(self._post_batch_sync(client, items[start : start + self.batch_size]))
        return out

    def embed_query_sync(self, text: str) -> list[float]:
        q = self._format_query_input(text)
        if not q:
            return [0.0] * self.dim
        cached = self._get_cached_query_vec(q)
        if cached is not None:
            return cached
        res = self.embed_documents_sync([q])
        vec = res[0] if res else [0.0] * self.dim
        if res and res[0]:
            self._put_cached_query_vec(q, vec)
        return vec

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        url = f"{self.base_url}/embeddings"
        try:
            await validate_model_url(url)
        except OutboundPolicyError as exc:
            raise RemoteRagUnavailableError(f"Embedding endpoint blocked by outbound policy: {exc.detail}") from exc
        items = list(texts)
        out: list[list[float]] = []
        async with model_client(url, timeout=self.timeout) as client:
            for start in range(0, len(items), self.batch_size):
                out.extend(await self._post_batch_async(client, items[start : start + self.batch_size]))
        return out

    async def embed_query(self, text: str) -> list[float]:
        q = self._format_query_input(text)
        if not q:
            return [0.0] * self.dim
        cached = self._get_cached_query_vec(q)
        if cached is not None:
            return cached
        url = f"{self.base_url}/embeddings"
        try:
            await validate_model_url(url)
        except OutboundPolicyError as exc:
            raise RemoteRagUnavailableError(f"Embedding endpoint blocked by outbound policy: {exc.detail}") from exc
        async with model_client(url, timeout=self.query_timeout) as client:
            res = await self._post_batch_async(client, [q])
        vec = res[0] if res else [0.0] * self.dim
        if res and res[0]:
            self._put_cached_query_vec(q, vec)
        return vec


class HttpRerankProvider:
    """Cohere / SiliconFlow / vLLM / Jina compatible `/v1/rerank` Cross-Encoder client."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model_id: str,
        batch_size: int = 64,
        timeout: float = 2.5,
        wall_budget: float = 3.0,
        max_retries: int = 1,
        failure_threshold: int = _DEFAULT_CIRCUIT_FAILURE_THRESHOLD,
        recovery_seconds: float = _DEFAULT_CIRCUIT_RECOVERY_SECONDS,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_id = model_id
        self.batch_size = max(1, min(128, int(batch_size)))
        self.timeout = max(0.3, float(timeout))
        self.wall_budget = max(self.timeout, float(wall_budget))
        self.max_retries = max(0, min(3, int(max_retries)))
        self._breaker = _CircuitBreaker(failure_threshold=failure_threshold, recovery_seconds=recovery_seconds)

    def _ensure_ready(self) -> None:
        if not self.api_key and "siliconflow" in self.base_url.lower():
            raise RemoteRagUnavailableError("SiliconFlow API key is missing; degrading to BM25.")
        self._breaker.ensure_closed("rerank")

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    @staticmethod
    def _extract_scores(body: dict[str, Any], count: int) -> list[float]:
        scores = [0.0] * count
        items = body.get("results") or body.get("data") or (body.get("output") or {}).get("results") or []
        for item in items:
            idx = int(item.get("index", -1))
            raw = float(item.get("relevance_score", item.get("score", 0.0)))
            if 0 <= idx < count:
                scores[idx] = round(raw if 0.0 <= raw <= 1.0 else sigmoid_prob(raw), 6)
        return scores

    def _rerank_batch_sync(self, client: httpx.Client, q: str, batch: list[str]) -> list[float]:
        self._ensure_ready()
        url = f"{self.base_url}/rerank"
        payload = {"model": self.model_id, "query": q, "documents": batch}
        total_attempts = 1 + self.max_retries
        for attempt in range(total_attempts):
            try:
                resp = client.post(url, headers=self._headers(), json=payload)
                if resp.status_code in _RETRYABLE_HTTP_STATUS and attempt + 1 < total_attempts:
                    time.sleep(0.25 * (attempt + 1))
                    continue
                resp.raise_for_status()
                scores = self._extract_scores(resp.json(), len(batch))
                self._breaker.record_success()
                return scores
            except httpx.HTTPStatusError:
                self._breaker.record_failure()
                raise
            except (httpx.TransportError, ValueError):
                if attempt + 1 < total_attempts:
                    time.sleep(0.25 * (attempt + 1))
                    continue
                self._breaker.record_failure()
                raise
        self._breaker.record_failure()
        raise RemoteRagUnavailableError("Rerank retry exhaustion")

    async def _rerank_batch_async(self, client: httpx.AsyncClient, q: str, batch: list[str]) -> list[float]:
        self._ensure_ready()
        url = f"{self.base_url}/rerank"
        payload = {"model": self.model_id, "query": q, "documents": batch}
        total_attempts = 1 + self.max_retries
        for attempt in range(total_attempts):
            try:
                resp = await client.post(url, headers=self._headers(), json=payload)
                if resp.status_code in _RETRYABLE_HTTP_STATUS and attempt + 1 < total_attempts:
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                resp.raise_for_status()
                scores = self._extract_scores(resp.json(), len(batch))
                self._breaker.record_success()
                return scores
            except httpx.HTTPStatusError:
                self._breaker.record_failure()
                raise
            except (httpx.TransportError, ValueError):
                if attempt + 1 < total_attempts:
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                self._breaker.record_failure()
                raise
        self._breaker.record_failure()
        raise RemoteRagUnavailableError("Rerank retry exhaustion")

    def rerank_sync(self, query: str, documents: Sequence[str]) -> list[float]:
        q = (query or "").strip()[:1000]
        if not q or not documents:
            return [0.0 for _ in documents]
        url = f"{self.base_url}/rerank"
        _validate_sync_url(url, "Rerank")
        cleaned = [(d or "").strip()[:3000] or " " for d in documents]
        out: list[float] = []
        with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False) as client:
            for start in range(0, len(cleaned), self.batch_size):
                out.extend(self._rerank_batch_sync(client, q, cleaned[start : start + self.batch_size]))
        return out

    async def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        q = (query or "").strip()[:1000]
        if not q or not documents:
            return [0.0 for _ in documents]
        url = f"{self.base_url}/rerank"
        try:
            await validate_model_url(url)
        except OutboundPolicyError as exc:
            raise RemoteRagUnavailableError(f"Rerank endpoint blocked by outbound policy: {exc.detail}") from exc
        cleaned = [(d or "").strip()[:3000] or " " for d in documents]

        async def _run() -> list[float]:
            out: list[float] = []
            async with model_client(url, timeout=self.timeout) as client:
                for start in range(0, len(cleaned), self.batch_size):
                    out.extend(await self._rerank_batch_async(client, q, cleaned[start : start + self.batch_size]))
            return out

        try:
            return await asyncio.wait_for(_run(), timeout=self.wall_budget)
        except TimeoutError as exc:
            self._breaker.record_failure()
            raise RemoteRagUnavailableError(f"Rerank exceeded wall budget ({self.wall_budget:.1f}s)") from exc
