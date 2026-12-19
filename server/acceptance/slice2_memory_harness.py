"""Slice-2 Shared Live API Harness: Budget Fuse, SQLite Embedding/Rerank Cache, Concurrency & Cross-Family Judge."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
# Resolve shared secrets & budget ledger cleanly even when running inside a `.worktrees/<name>` checkout.
_MAIN_ROOT = REPO_ROOT.parents[1] if REPO_ROOT.parent.name == ".worktrees" else REPO_ROOT

SECRETS_PATH = Path(os.environ.get("SLICE2_ENV_FILE") or str(_MAIN_ROOT / "personal" / "rsi-secrets.local.env"))
SERVER_ENV_PATH = Path(os.environ.get("SLICE2_SERVER_ENV_FILE") or str(_MAIN_ROOT / "server" / ".env"))
CACHE_DIR = Path(os.environ.get("SLICE2_BENCH_CACHE_DIR") or str(_MAIN_ROOT / ".tmp" / "public-benchmarks-cache"))
BUDGET_LEDGER_PATH = Path(
    os.environ.get("SLICE2_BUDGET_LEDGER")
    or str(_MAIN_ROOT / ".agent-runs" / "weekend-20261219" / "budget_ledger.jsonl")
)

BUDGET_WARN_CNY = 1200.0
BUDGET_HARD_FUSE_CNY = 1500.0
SILICONFLOW_BASE_URL = "https://api.siliconflow.cn/v1"
QWEN3_EMBED_MODEL = "Qwen/Qwen3-Embedding-4B"
QWEN3_RERANK_MODEL = "Qwen/Qwen3-Reranker-4B"
QWEN3_QUERY_INSTRUCTION = (
    "Instruct: Given a technical search query, retrieve relevant passages that answer the query\nQuery: "
)

# Published CNY per 1M tokens unit rates
PRICING_CNY_PER_M: dict[str, dict[str, float]] = {
    "deepseek-v4.1-flash": {"input": 1.0, "cached_input": 0.1, "output": 4.0},
    "deepseek-v4-flash": {"input": 1.0, "cached_input": 0.1, "output": 4.0},
    "deepseek-v4-pro": {"input": 2.0, "cached_input": 0.2, "output": 8.0},
    "qwen4-max": {"input": 2.5, "cached_input": 1.0, "output": 10.0},
    "qwen/qwen3-embedding-4b": {"input": 0.14, "cached_input": 0.14, "output": 0.0},
    "qwen/qwen3-reranker-4b": {"input": 0.14, "cached_input": 0.14, "output": 0.0},
}


class BudgetFuseTrippedError(RuntimeError):
    """Raised when cumulative weekend BYOK spend reaches the ¥1,500 hard fuse."""


def load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def model_family(model_name: str) -> str:
    low = (model_name or "").strip().lower()
    for fam in ("deepseek", "qwen", "claude", "gpt", "gemini", "glm", "kimi"):
        if fam in low:
            return fam
    return low.split("-")[0] if low else "unknown"


def assert_heterogeneous_judge(candidate_model: str, judge_model: str) -> None:
    cf = model_family(candidate_model)
    jf = model_family(judge_model)
    if cf == jf:
        raise ValueError(
            f"Self-judging forbidden: candidate={candidate_model} ({cf}) and judge={judge_model} ({jf}) share family!"
        )


def calc_cost_cny(model: str, prompt_tok: int, cached_tok: int, comp_tok: int) -> float:
    low = model.lower()
    rates = {"input": 1.5, "cached_input": 0.2, "output": 6.0}
    for k, v in PRICING_CNY_PER_M.items():
        if k in low:
            rates = v
            break
    cached = max(0, min(int(cached_tok), int(prompt_tok)))
    uncached = max(0, int(prompt_tok) - cached)
    return (uncached * rates["input"] + cached * rates["cached_input"] + max(0, int(comp_tok)) * rates["output"]) / 1e6


def l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class BudgetLedger:
    """Thread-safe JSONL BYOK spend ledger enforcing ¥1,200 warn and ¥1,500 hard stop."""

    def __init__(self, path: Path = BUDGET_LEDGER_PATH) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.total_cny = self._load_existing_total()
        self.warned = self.total_cny >= BUDGET_WARN_CNY

    def _load_existing_total(self) -> float:
        if not self.path.exists():
            return 0.0
        total = 0.0
        for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                total += float(json.loads(line).get("cost_cny") or 0.0)
            except Exception:
                continue
        return total

    def check_fuse(self) -> None:
        with self._lock:
            if self.total_cny >= BUDGET_HARD_FUSE_CNY:
                raise BudgetFuseTrippedError(
                    f"BYOK hard fuse tripped: ¥{self.total_cny:.4f} >= ¥{BUDGET_HARD_FUSE_CNY:.2f}"
                )

    def record(
        self,
        *,
        campaign: str,
        stage: str,
        provider: str,
        model: str,
        prompt_tokens: int,
        cached_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: float = 0.0,
        meta: dict[str, Any] | None = None,
    ) -> float:
        cost = calc_cost_cny(model, prompt_tokens, cached_tokens, completion_tokens)
        row = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "campaign": campaign,
            "stage": stage,
            "provider": provider,
            "model": model,
            "prompt_tokens": int(prompt_tokens),
            "cached_tokens": int(cached_tokens),
            "completion_tokens": int(completion_tokens),
            "cost_cny": round(cost, 6),
            "latency_ms": round(float(latency_ms), 2),
        }
        if meta:
            row["meta"] = meta
        with self._lock:
            self.total_cny += cost
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            if not self.warned and self.total_cny >= BUDGET_WARN_CNY:
                self.warned = True
                print(f"[BUDGET WARNING] Cumulative BYOK spend reached ¥{self.total_cny:.2f} (warn=¥{BUDGET_WARN_CNY:.0f})")
            if self.total_cny >= BUDGET_HARD_FUSE_CNY:
                raise BudgetFuseTrippedError(
                    f"BYOK hard fuse tripped: ¥{self.total_cny:.4f} >= ¥{BUDGET_HARD_FUSE_CNY:.2f}"
                )
        return cost


class SignalCacheDB:
    """Persistent SQLite cache for Qwen3-Embedding-4B vectors & Qwen3-Reranker-4B scores."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (CACHE_DIR / "qwen3_mem_cache.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS embeddings (k TEXT PRIMARY KEY, dim INTEGER, vec TEXT)"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS reranks (k TEXT PRIMARY KEY, score REAL)"
        )
        self._conn.commit()

    def get_embeddings(self, keys: list[str]) -> dict[str, list[float]]:
        if not keys:
            return {}
        out: dict[str, list[float]] = {}
        with self._lock:
            for start in range(0, len(keys), 400):
                batch = keys[start : start + 400]
                placeholders = ",".join("?" for _ in batch)
                cur = self._conn.execute(f"SELECT k, vec FROM embeddings WHERE k IN ({placeholders})", batch)
                for k, vec_s in cur.fetchall():
                    out[k] = json.loads(vec_s)
        return out

    def put_embeddings(self, items: dict[str, list[float]]) -> None:
        if not items:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO embeddings (k, dim, vec) VALUES (?, ?, ?)",
                [(k, len(v), json.dumps(v, separators=(",", ":"))) for k, v in items.items()],
            )
            self._conn.commit()

    def get_reranks(self, keys: list[str]) -> dict[str, float]:
        if not keys:
            return {}
        out: dict[str, float] = {}
        with self._lock:
            for start in range(0, len(keys), 400):
                batch = keys[start : start + 400]
                placeholders = ",".join("?" for _ in batch)
                cur = self._conn.execute(f"SELECT k, score FROM reranks WHERE k IN ({placeholders})", batch)
                for k, score in cur.fetchall():
                    out[k] = float(score)
        return out

    def put_reranks(self, items: dict[str, float]) -> None:
        if not items:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO reranks (k, score) VALUES (?, ?)",
                [(k, float(v)) for k, v in items.items()],
            )
            self._conn.commit()


class SiliconFlowSignalClient:
    """Async batched SiliconFlow Qwen3-Embedding-4B + Qwen3-Reranker-4B client with cache + 429 backoff."""

    def __init__(
        self,
        api_key: str,
        *,
        ledger: BudgetLedger,
        cache: SignalCacheDB,
        concurrency: int = 8,
        embed_batch_size: int = 24,
        rerank_batch_size: int = 32,
        stage: str = "slice2_signals",
    ) -> None:
        self.api_key = api_key
        self.ledger = ledger
        self.cache = cache
        self.sem = asyncio.Semaphore(concurrency)
        self.embed_batch_size = embed_batch_size
        self.rerank_batch_size = rerank_batch_size
        self.stage = stage
        self.embed_api_calls = 0
        self.rerank_api_calls = 0

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    async def embed_texts(
        self,
        client: httpx.AsyncClient,
        texts: list[str],
        *,
        is_query: bool = False,
        dim: int = 512,
    ) -> list[list[float]]:
        formatted = [
            (QWEN3_QUERY_INSTRUCTION + (t or "").strip()[:1500]) if is_query else ((t or "").strip()[:4000] or " ")
            for t in texts
        ]
        keys = [sha256_text(f"{QWEN3_EMBED_MODEL}|{dim}|{txt}") for txt in formatted]
        cached = self.cache.get_embeddings(list(set(keys)))

        missing_map: dict[str, str] = {}
        for k, txt in zip(keys, formatted):
            if k not in cached and k not in missing_map:
                missing_map[k] = txt

        if missing_map:
            missing_items = list(missing_map.items())
            batches = [
                missing_items[i : i + self.embed_batch_size]
                for i in range(0, len(missing_items), self.embed_batch_size)
            ]

            async def _fetch_batch(batch: list[tuple[str, str]]) -> dict[str, list[float]]:
                self.ledger.check_fuse()
                payload = {
                    "model": QWEN3_EMBED_MODEL,
                    "input": [txt for _, txt in batch],
                    "dimensions": dim,
                    "encoding_format": "float",
                }
                async with self.sem:
                    for attempt in range(5):
                        t0 = time.perf_counter()
                        try:
                            resp = await client.post(
                                f"{SILICONFLOW_BASE_URL}/embeddings",
                                headers=self._headers(),
                                json=payload,
                                timeout=45.0,
                            )
                            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 4:
                                await asyncio.sleep(min(12.0, 0.8 * (2**attempt)))
                                continue
                            resp.raise_for_status()
                            body = resp.json()
                            self.embed_api_calls += 1
                            usage = body.get("usage") or {}
                            ptok = int(usage.get("prompt_tokens") or usage.get("total_tokens") or sum(len(x) // 3 for _, x in batch))
                            self.ledger.record(
                                campaign="campaign2_slice2",
                                stage=self.stage,
                                provider="siliconflow",
                                model=QWEN3_EMBED_MODEL,
                                prompt_tokens=ptok,
                                latency_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                            ordered = sorted(body.get("data") or [], key=lambda d: int(d.get("index", 0)))
                            return {
                                k: l2_normalize(list(item["embedding"][:dim]))
                                for (k, _), item in zip(batch, ordered)
                            }
                        except httpx.HTTPError:
                            if attempt < 4:
                                await asyncio.sleep(min(12.0, 0.8 * (2**attempt)))
                                continue
                            raise
                return {}

            results = await asyncio.gather(*(_fetch_batch(b) for b in batches))
            new_vecs: dict[str, list[float]] = {}
            for r in results:
                new_vecs.update(r)
            self.cache.put_embeddings(new_vecs)
            cached.update(new_vecs)

        return [cached[k] for k in keys]

    async def rerank_docs(
        self,
        client: httpx.AsyncClient,
        query: str,
        docs: list[str],
    ) -> list[float]:
        clean_q = (query or "").strip()[:1000]
        if not clean_q or not docs:
            return [0.0] * len(docs)
        cleaned_docs = [(d or "").strip()[:2800] or " " for d in docs]
        keys = [sha256_text(f"{QWEN3_RERANK_MODEL}|{clean_q}|{d}") for d in cleaned_docs]
        cached = self.cache.get_reranks(list(set(keys)))

        missing_indices: list[int] = []
        missing_keys: list[str] = []
        missing_docs: list[str] = []
        seen_k: set[str] = set()
        for idx, (k, d) in enumerate(zip(keys, cleaned_docs)):
            if k not in cached and k not in seen_k:
                seen_k.add(k)
                missing_indices.append(idx)
                missing_keys.append(k)
                missing_docs.append(d)

        if missing_docs:
            new_scores: dict[str, float] = {}
            for start in range(0, len(missing_docs), self.rerank_batch_size):
                b_keys = missing_keys[start : start + self.rerank_batch_size]
                b_docs = missing_docs[start : start + self.rerank_batch_size]
                self.ledger.check_fuse()
                payload = {"model": QWEN3_RERANK_MODEL, "query": clean_q, "documents": b_docs}
                async with self.sem:
                    for attempt in range(5):
                        t0 = time.perf_counter()
                        try:
                            resp = await client.post(
                                f"{SILICONFLOW_BASE_URL}/rerank",
                                headers=self._headers(),
                                json=payload,
                                timeout=35.0,
                            )
                            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 4:
                                await asyncio.sleep(min(12.0, 0.8 * (2**attempt)))
                                continue
                            resp.raise_for_status()
                            body = resp.json()
                            self.rerank_api_calls += 1
                            approx_tok = max(1, (len(clean_q) * len(b_docs) + sum(len(d) for d in b_docs)) // 3)
                            self.ledger.record(
                                campaign="campaign2_slice2",
                                stage=self.stage,
                                provider="siliconflow",
                                model=QWEN3_RERANK_MODEL,
                                prompt_tokens=approx_tok,
                                latency_ms=(time.perf_counter() - t0) * 1000.0,
                            )
                            items = body.get("results") or body.get("data") or []
                            batch_vals = [0.0] * len(b_docs)
                            for it in items:
                                i = int(it.get("index", -1))
                                if 0 <= i < len(b_docs):
                                    raw = float(it.get("relevance_score", it.get("score", 0.0)))
                                    batch_vals[i] = round(raw if 0.0 <= raw <= 1.0 else (1.0 / (1.0 + math.exp(-raw))), 6)
                            for k, val in zip(b_keys, batch_vals):
                                new_scores[k] = val
                            break
                        except httpx.HTTPError:
                            if attempt < 4:
                                await asyncio.sleep(min(12.0, 0.8 * (2**attempt)))
                                continue
                            raise
            self.cache.put_reranks(new_scores)
            cached.update(new_scores)

        return [cached.get(k, 0.0) for k in keys]


@dataclass
class LlmCallReceipt:
    ok: bool
    content: str
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    latency_ms: float
    cost_cny: float
    error: str | None = None


async def call_gateway_llm(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    ledger: BudgetLedger,
    stage: str,
    sem: asyncio.Semaphore,
    max_tokens: int = 400,
    temperature: float = 0.0,
    json_mode: bool = False,
) -> LlmCallReceipt:
    """Real non-streaming gateway LLM completion with thinking disabled, 429 backoff, and ledger recording."""
    ledger.check_fuse()
    url = base_url.rstrip("/") + "/chat/completions"
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    low = model.lower()
    if "deepseek" in low:
        body["thinking"] = {"type": "disabled"}
    elif "qwen" in low:
        body["enable_thinking"] = False

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    last_err = "unknown"
    async with sem:
        for attempt in range(5):
            t0 = time.perf_counter()
            try:
                resp = await client.post(url, headers=headers, json=body, timeout=75.0)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 4:
                    last_err = f"HTTP {resp.status_code}: {resp.text[:180]}"
                    await asyncio.sleep(min(15.0, 1.0 * (2**attempt)))
                    continue
                if resp.status_code != 200:
                    return LlmCallReceipt(
                        False, "", 0, 0, 0, (time.perf_counter() - t0) * 1000.0, 0.0, f"HTTP {resp.status_code}: {resp.text[:220]}"
                    )
                data = resp.json()
                latency_ms = (time.perf_counter() - t0) * 1000.0
                msg = (data.get("choices") or [{}])[0].get("message") or {}
                txt = str(msg.get("content") or "").strip()
                usage = data.get("usage") or {}
                ptok = int(usage.get("prompt_tokens") or 0)
                ctok = int(usage.get("completion_tokens") or 0)
                cached_tok = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                cost = ledger.record(
                    campaign="campaign2_slice2",
                    stage=stage,
                    provider="gateway",
                    model=model,
                    prompt_tokens=ptok,
                    cached_tokens=cached_tok,
                    completion_tokens=ctok,
                    latency_ms=latency_ms,
                )
                return LlmCallReceipt(True, txt, ptok, cached_tok, ctok, latency_ms, cost)
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt < 4:
                    await asyncio.sleep(min(15.0, 1.0 * (2**attempt)))
                    continue
                return LlmCallReceipt(False, "", 0, 0, 0, (time.perf_counter() - t0) * 1000.0, 0.0, last_err)
    return LlmCallReceipt(False, "", 0, 0, 0, 0.0, 0.0, last_err)


def parse_json_object(raw: str) -> dict[str, Any] | None:
    s = (raw or "").strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1] if "\n" in s else s[3:]
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        start = s.find("{")
        end = s.rfind("}")
        if 0 <= start < end:
            try:
                obj = json.loads(s[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


class JsonlCheckpointer:
    """Per-item JSONL resumable checkpoint store keyed by deterministic item key."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.rows: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if isinstance(rec, dict) and rec.get("key"):
                        self.rows[str(rec["key"])] = rec
                except Exception:
                    continue

    def get(self, key: str) -> dict[str, Any] | None:
        return self.rows.get(key)

    def put(self, key: str, payload: dict[str, Any]) -> None:
        rec = {"key": key, **payload}
        with self._lock:
            self.rows[key] = rec
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
