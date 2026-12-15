"""Wave 7 E6 Live Benchmark: Thousand-Chunk PG16 Load + Pure Read-Only Parallel Gather Live TTFT Paired A/B.

Provisions a fresh isolated PostgreSQL 16 + pgvector `*_test` database, seeds:
  - >= 1,500 real `search_chunks` child chunks + `knowledge_parent_chunks` + `search_term_df`
    + `search_workspace_stats` + 512d `embedding_512` HNSW vectors (160 multi-domain docs)
  - Realistic library entities (`Question`, `StudyNote`/`StudyNoteVersion`, `ImportSession`)
  - A `Project` with multi-file `ProjectAnalysis` source snapshot evidence
  - >= 30 (40) `MemoryItem` rows with real 512d `embedding_512` HNSW vectors

Runs paired A/B (`repeats=6`, alternating AB/BA, plus 1 excluded warmup query):
  - Baseline (`serial_gather_with_legacy_sync_check`):
      Sequential legacy full-workspace content scan/hash check + `retrieve_knowledge_v2`
      -> `collect_project_evidence`
      -> `query_workspace_memories_pgvector`
      -> real streaming `deepseek-v4-flash` (`thinking={"type": "disabled"}`) TTFT
  - Candidate (`wave4_wave5_parallel_readonly_gather`):
      Concurrent independent read-only sub-session `asyncio.gather` over:
        (a) pure read-only `retrieve_knowledge_v2` (zero read-path DB writes)
        (b) `collect_project_evidence`
        (c) `A10` PG HNSW `query_workspace_memories_pgvector`
      -> real streaming `deepseek-v4-flash` (`thinking={"type": "disabled"}`) TTFT

ZERO synthetic_transport, ZERO MockTransport, ZERO asyncio.sleep.

Usage from `server/`:
    python -m acceptance.e6_ttft_live_bench --output ../docs/benchmarks/e6-ttft-live-20261207.json
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
import httpx
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from acceptance.rag_benchmark_v2 import build_benchmark_corpus_and_splits  # noqa: E402
from app.ai import rag as hybrid_rag  # noqa: E402
from app.ai.llm.adapter.transport import build_transport_hooks, execute_transport_call  # noqa: E402
from app.ai.llm.adapter.types import normalize_messages  # noqa: E402
from app.ai.llm.dialect import resolve_dialect  # noqa: E402
from app.ai.memory.long_term.ranking import (  # noqa: E402
    ensure_memory_embeddings,
    query_workspace_memories_pgvector,
)
from app.ai.rag.knowledge_indexer import upsert_mirrored_markdown_sources_batch  # noqa: E402
from app.ai.rag.providers import get_embedding_provider, get_rerank_provider  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.domains.study.project_evidence import collect_project_evidence  # noqa: E402
from app.platform.documents.markdown import parse_knowledge_bytes_in_process  # noqa: E402
from app.platform.documents.policy import KNOWLEDGE_POLICY  # noqa: E402

DEFAULT_SECRETS_PATH = Path(r"D:\agent-interview\personal\rsi-secrets.local.env")

ALL_BENCH_MEMORY_TYPES: tuple[str, ...] = (
    "Identity",
    "StandingRule",
    "CareerGoal",
    "Preference",
    "LearningPreference",
    "ProjectDecision",
    "ProjectUnderstanding",
    "KnowledgeGapSignal",
    "LearningObservation",
    "WorkingFocus",
    "EpisodicNote",
)

WARMUP_QUERY = {
    "id": "W0_WARMUP",
    "query": "解释 pgvector HNSW 开启 hnsw.iterative_scan='relaxed_order' 与项目中 retrieve_knowledge_v2 的协同机制",
}

PAIRED_QUERIES: tuple[dict[str, str], ...] = (
    {
        "id": "Q1_PGVECTOR_HNSW",
        "query": "多租户知识库里为什么必须设置 hnsw.iterative_scan='relaxed_order'？结合项目里的 hybrid_search_hnsw 源码说明原理。",
    },
    {
        "id": "Q2_RAFT_PREVOTE",
        "query": "Raft 协议里 PreVote 和 ReadIndex 分别解决什么问题？项目中 consensus_guard.py 是如何检查任期膨胀的？",
    },
    {
        "id": "Q3_KAFKA_REBALANCE",
        "query": "为什么金融链路不能把 Kafka unclean.leader.election.enable 设为 true？结合项目 consumer_rebalance.py 解释 CooperativeStickyAssignor。",
    },
    {
        "id": "Q4_REDIS_STAMPEDE",
        "query": "Redis Cluster 热点 Key 过期瞬间如何用 Singleflight 避免数据库雪崩？结合项目 cache_guard.py 说明 Hash Tag 约束。",
    },
    {
        "id": "Q5_VLLM_PAGED_KV",
        "query": "vLLM PagedAttention 如何把 KV-Cache 碎片压到 4% 以内？结合项目 prefix_budget.py 分析 Prefix Caching 命中收益。",
    },
    {
        "id": "Q6_PG_XID_FREEZE",
        "query": "PostgreSQL MVCC 出现 autovacuum_freeze_max_age 冻结风暴怎么排查？结合项目 xid_monitor.py 说明告警阈值。",
    },
)

PROJECT_REVISION = "e6" + "a" * 38


def _load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _stats(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    n = len(ordered)
    if not n:
        return {"n": 0, "min": None, "p50": None, "mean": None, "p95": None, "max": None}
    p95_idx = min(n - 1, max(0, int((0.95 * n) - 1 + 0.9999)))
    return {
        "n": n,
        "min": round(ordered[0], 2),
        "p50": round(statistics.median(ordered), 2),
        "mean": round(statistics.fmean(ordered), 2),
        "p95": round(ordered[p95_idx], 2),
        "max": round(ordered[-1], 2),
    }


def _build_project_snapshot_files() -> list[dict[str, Any]]:
    raw_files: list[tuple[str, str]] = [
        (
            "server/retrieval/hybrid_search_hnsw.py",
            '''"""Multi-tenant pgvector HNSW retrieval with iterative_scan relaxed_order."""
from sqlalchemy import text

async def hybrid_search_hnsw(session, workspace_id: int, query_vec_literal: str, top_k: int = 20):
    async with session.begin_nested():
        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
        await session.execute(text("SET LOCAL hnsw.ef_search = 80"))
        rows = await session.execute(
            text(
                "SELECT id, parent_chunk_id, 1 - (embedding_512 <=> CAST(:qvec AS vector)) AS cosine_sim "
                "FROM search_chunks WHERE workspace_id = :ws AND embedding_512 IS NOT NULL "
                "ORDER BY embedding_512 <=> CAST(:qvec AS vector) LIMIT :lim"
            ),
            {"ws": workspace_id, "qvec": query_vec_literal, "lim": top_k},
        )
        return rows.all()
''',
        ),
        (
            "server/retrieval/test_hybrid_search_hnsw.py",
            '''"""Regression test verifying relaxed_order iterative_scan preserves tenant isolation."""
def test_hybrid_search_hnsw_tenant_isolation():
    query_sql = "SET LOCAL hnsw.iterative_scan = 'relaxed_order'"
    assert "relaxed_order" in query_sql
''',
        ),
        (
            "server/consensus/consensus_guard.py",
            '''"""Raft PreVote and ReadIndex production safety checks."""
from dataclasses import dataclass

@dataclass
class RaftPeerState:
    current_term: int
    commit_index: int
    apply_index: int
    prevote_enabled: bool = True

def check_prevote_quorum(peer: RaftPeerState, quorum_grants: int, cluster_size: int) -> bool:
    if not peer.prevote_enabled:
        raise ValueError("PreVote must be enabled to prevent disrupted leaders on partition heal")
    return quorum_grants > cluster_size // 2

def wait_read_index_linearizable(peer: RaftPeerState, read_index: int) -> bool:
    return peer.apply_index >= read_index
''',
        ),
        (
            "server/streaming/consumer_rebalance.py",
            '''"""Kafka CooperativeStickyAssignor and strict ISR durability configuration."""
KAFKA_FINANCE_CONFIG = {
    "acks": "all",
    "min.insync.replicas": 2,
    "unclean.leader.election.enable": False,
    "partition.assignment.strategy": "org.apache.kafka.clients.consumer.CooperativeStickyAssignor",
    "max.poll.interval.ms": 300000,
}

def validate_kafka_durability(cfg: dict) -> bool:
    if cfg.get("unclean.leader.election.enable") is True:
        raise RuntimeError("unclean.leader.election.enable must stay false on financial ledgers")
    return cfg.get("acks") == "all" and int(cfg.get("min.insync.replicas", 0)) >= 2
''',
        ),
        (
            "server/cache/cache_guard.py",
            '''"""Redis Cluster Hash Tag validation and in-process Singleflight stampede protection."""
import asyncio

class SingleflightGroup:
    def __init__(self) -> None:
        self._inflight: dict[str, asyncio.Future] = {}

    async def do(self, key: str, fn):
        if key in self._inflight:
            return await self._inflight[key]
        fut = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            res = await fn()
            fut.set_result(res)
            return res
        finally:
            self._inflight.pop(key, None)

def build_cluster_hashtag_key(tenant_id: int, suffix: str) -> str:
    return f"{{tenant_{tenant_id}}}:{suffix}"
''',
        ),
        (
            "server/inference/prefix_budget.py",
            '''"""vLLM PagedAttention KV block budgeting and Prefix Caching stability guard."""
KV_BLOCK_TOKENS = 16

def estimate_kv_cache_bytes_per_token(num_layers: int, num_kv_heads: int, head_dim: int, dtype_bytes: int = 2) -> int:
    return 2 * num_layers * num_kv_heads * head_dim * dtype_bytes

def verify_prefix_stability(prev_prefix_sha: str, curr_prefix_sha: str) -> bool:
    return prev_prefix_sha == curr_prefix_sha
''',
        ),
        (
            "server/storage/xid_monitor.py",
            '''"""PostgreSQL MVCC XID wraparound and autovacuum_freeze_max_age monitor."""
DEFAULT_FREEZE_MAX_AGE = 200_000_000
EMERGENCY_READONLY_MARGIN = 3_000_000

def evaluate_xid_age_risk(relfrozenxid_age: int, idle_in_tx_seconds: float) -> str:
    if relfrozenxid_age >= 2_147_483_647 - EMERGENCY_READONLY_MARGIN:
        return "CRITICAL_READONLY_IMMINENT"
    if relfrozenxid_age >= int(DEFAULT_FREEZE_MAX_AGE * 0.85) or idle_in_tx_seconds > 1800:
        return "WARN_FREEZE_STORM_OR_XMIN_PINNED"
    return "OK"
''',
        ),
        (
            "server/study/parallel_gather_caller.py",
            '''"""Caller wiring parallel read-only gather over RAG v2, project evidence, and memory HNSW."""
from server.retrieval.hybrid_search_hnsw import hybrid_search_hnsw
from server.consensus.consensus_guard import check_prevote_quorum
from server.streaming.consumer_rebalance import validate_kafka_durability
from server.cache.cache_guard import SingleflightGroup
from server.inference.prefix_budget import verify_prefix_stability
from server.storage.xid_monitor import evaluate_xid_age_risk

def describe_pipeline():
    return [
        hybrid_search_hnsw,
        check_prevote_quorum,
        validate_kafka_durability,
        SingleflightGroup,
        verify_prefix_stability,
        evaluate_xid_age_risk,
    ]
''',
        ),
        (
            "docs/architecture_runbook.md",
            """# Production Architecture Runbook
- Always run `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` inside read-only sub-sessions.
- Enable Raft PreVote and ReadIndex before scaling beyond 3 voting nodes.
- Lock Kafka `unclean.leader.election.enable=false` and transition with `CooperativeStickyAssignor`.
- Guard Redis hot keys with in-process `SingleflightGroup` and `{tenant_id}` Hash Tags.
- Keep system prompt prefix byte-identical within each Epoch to maximize vLLM Prefix Caching.
- Monitor `age(relfrozenxid)` against `autovacuum_freeze_max_age=200000000` and alert on long `idle in transaction`.
""",
        ),
    ]
    files = []
    for path, content in raw_files:
        files.append(
            {
                "path": path,
                "content": content,
                "source_revision": PROJECT_REVISION,
                "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                "truncated": False,
                "line_count": len(content.splitlines()),
            }
        )
    return files


def _build_memory_items_spec(project_id: int) -> list[dict[str, Any]]:
    """Build 40 realistic MemoryItem rows spanning core & long_term tiers across engineering domains."""
    specs: list[tuple[str, str, str, float]] = [
        ("Identity", "core", "候选人有 6 年分布式存储与后端高并发架构经验，熟悉 PostgreSQL 内核与微服务治理。", 1.0),
        ("StandingRule", "core", "技术讲解必须直接落到具体参数、锁粒度、复杂度或真实基准数值，不要空泛总结。", 1.0),
        ("CareerGoal", "core", "目标岗位为一线大厂 Senior AI Agent Infrastructure Engineer，重点准备 RAG 与推理底座。", 0.95),
        ("Preference", "core", "偏好先讲生产故障反例与边界条件，再展开源码调用链与参数配置。", 0.92),
        ("LearningPreference", "long_term", "复习 PostgreSQL 与 pgvector 时希望结合真实 SQL 执行计划和延迟分布。", 0.88),
        ("ProjectDecision", "long_term", "项目知识库检索采用 Small-to-Big 父子块 + Okapi BM25 + pgvector HNSW iterative_scan='relaxed_order'。", 0.94),
        ("ProjectDecision", "long_term", "伴学读路径已彻底剥离 sync_workspace_library_chunks 写入扫描，改为三路独立只读 AsyncSession 并行 gather。", 0.94),
        ("ProjectDecision", "long_term", "多轮伴学上下文采用 C9 6-turn Epoch 冻结摘要，保障上游 Prefix Caching 跨回合命中。", 0.91),
        ("ProjectDecision", "long_term", "开放题严格评分启用 PG16 assessment_judge_cache 确定性四元组缓存，实现重复评测 0 漂移。", 0.90),
        ("ProjectUnderstanding", "long_term", "hybrid_search_hnsw.py 在独立嵌套事务内设置 hnsw.ef_search=80 与 relaxed_order 防止多租户过滤召回塌缩。", 0.90),
        ("ProjectUnderstanding", "long_term", "consensus_guard.py 封装了 Raft PreVote 多数派预校验与 ReadIndex 线性一致读水位检查。", 0.86),
        ("ProjectUnderstanding", "long_term", "consumer_rebalance.py 强制校验 Kafka acks=all、min.insync.replicas>=2 与 unclean.leader.election.enable=false。", 0.86),
        ("ProjectUnderstanding", "long_term", "cache_guard.py 使用进程内 SingleflightGroup 合并热点回源并强制 Redis Cluster Hash Tag 格式。", 0.86),
        ("ProjectUnderstanding", "long_term", "prefix_budget.py 按 16-token PagedAttention KV Block 估算显存并校验前缀 SHA-256 字节稳定性。", 0.86),
        ("ProjectUnderstanding", "long_term", "xid_monitor.py 监控 PostgreSQL relfrozenxid 年龄与 idle in transaction 长事务防止回卷只读锁死。", 0.86),
        ("KnowledgeGapSignal", "long_term", "对 pgvector HNSW strict_order 与 relaxed_order 在高选择性过滤下的 CPU 开销差异还需加强量化表述。", 0.89),
        ("KnowledgeGapSignal", "long_term", "之前容易混淆 Raft PreVote 防止任期膨胀和 Leader Lease 时钟漂移风险，需要对比记忆。", 0.87),
        ("KnowledgeGapSignal", "long_term", "Kafka Eager 重平衡与 CooperativeStickyAssignor 双分配器滚动升级步骤曾答漏过渡阶段。", 0.87),
        ("KnowledgeGapSignal", "long_term", "Redis 热点 Key 击穿方案中曾忽略逻辑过期异步刷新与 Singleflight 组合的兜底边界。", 0.85),
        ("KnowledgeGapSignal", "long_term", "对 vLLM Swapping 与 Recomputation 抢占策略在 gpu_memory_utilization=0.90 时的尾延迟权衡不够熟。", 0.85),
        ("KnowledgeGapSignal", "long_term", "PostgreSQL autovacuum_vacuum_cost_delay 调低至 2ms 对磁盘 IOPS 的影响需要补充成本分析。", 0.84),
        ("LearningObservation", "long_term", "解释 MaxP 文档级 RRF(k=20) 相比 chunk 级 RRF 抑制长文档刷屏的机制非常清晰。", 0.82),
        ("LearningObservation", "long_term", "能够准确写出 Okapi BM25 的 k1=1.2 与 b=0.75 对词频饱和和文档长度归一化的作用。", 0.82),
        ("LearningObservation", "long_term", "在模拟面试中已能熟练区分 Bi-Encoder 双塔初召回与 Cross-Encoder 全交叉注意力精排的延迟权衡。", 0.81),
        ("LearningObservation", "long_term", "对 OpenTelemetry Span 串联 HTTP、DB 与 LLM 流式首字 TTFT 的可观测链路掌握扎实。", 0.80),
        ("WorkingFocus", "long_term", "本周重点冲刺 Wave 7 真实上游 Prefix Caching 基准（C10）与千级切片并行 TTFT 基准（E6）。", 0.90),
        ("WorkingFocus", "long_term", "正在梳理 PostgreSQL 16 MVCC 冻结风暴与 pgvector HNSW 联合压测案例用于系统设计面。", 0.84),
        ("WorkingFocus", "long_term", "准备系统设计面试中的高可用 Kafka 金融账务消费架构与零丢数演练题。", 0.83),
        ("EpisodicNote", "long_term", "上次压测发现 2,000+ 切片下未加索引的全表指纹同步会拖慢聊天首字，必须与检索热路径彻底解耦。", 0.86),
        ("EpisodicNote", "long_term", "在本地 ONNX BGE 推理实测中，冷启动加载权重约耗时数秒，预热后单次 query 嵌入稳定在几十毫秒内。", 0.82),
        ("EpisodicNote", "long_term", "实测 DeepSeek 与 Qwen 网关在系统前缀字节完全一致时均可稳定回报上游 cached_tokens。", 0.84),
        ("EpisodicNote", "long_term", "曾排查过一次 asyncpg 共享单会话并发 gather 触发操作冲突，改用独立子会话池后彻底解决。", 0.85),
        ("EpisodicNote", "long_term", "复习了 Kubernetes PodDisruptionBudget 与优雅退出 preStop 钩子对长连接 SSE 流式保护的作用。", 0.72),
        ("EpisodicNote", "long_term", "整理了 gRPC HTTP/2 多路复用在 L4 负载均衡下出现连接倾斜时切换 L7 Envoy 的实践经验。", 0.72),
        ("EpisodicNote", "long_term", "对比了 ClickHouse MergeTree 稀疏主索引与 PostgreSQL B-Tree 在实时分析与 OLTP 混合负载下的差异。", 0.70),
        ("EpisodicNote", "long_term", "记录了 DynamoDB 一致性哈希虚拟节点与热点分区自适应分裂（Adaptive Capacity）的权衡点。", 0.70),
        ("EpisodicNote", "long_term", "总结了 PyTorch FSDP ZeRO-3 通信计算重叠（all-gather prefetch）对多卡训练吞吐的提升原理。", 0.71),
        ("EpisodicNote", "long_term", "梳理了 Triton Inference Server 动态批处理 max_queue_delay_microseconds 对 P99 延迟的影响。", 0.73),
        ("EpisodicNote", "long_term", "整理了 OAuth2 PKCE 与短期 JWT + Refresh Token Rotation 防止令牌重放的安全设计。", 0.68),
        ("EpisodicNote", "long_term", "复盘了分布式事务 Transactional Outbox + 幂等消费者去重表替代 2PC 的工程落地细节。", 0.78),
    ]
    out: list[dict[str, Any]] = []
    for idx, (mtype, tier, content, imp) in enumerate(specs):
        meta = {"project_id": project_id} if mtype in ("ProjectDecision", "ProjectUnderstanding", "ProjectIssue") else {}
        out.append(
            {
                "mtype": mtype,
                "tier": tier,
                "content": content,
                "importance": imp,
                "meta": meta,
                "age_days": idx % 14,
            }
        )
    return out


async def _provision_temp_db(base_db_url: str) -> tuple[str, str]:
    source = make_url(base_db_url)
    temp_name = f"interviewbuddy_e6live_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
    admin_dsn = source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    admin_conn = await asyncpg.connect(admin_dsn)
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_name}"')
    finally:
        await admin_conn.close()
    temp_url = source.set(database=temp_name).render_as_string(hide_password=False)
    return temp_name, temp_url


async def _drop_temp_db(base_db_url: str, temp_name: str) -> None:
    source = make_url(base_db_url)
    admin_dsn = source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    admin_conn = await asyncpg.connect(admin_dsn)
    try:
        await admin_conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
            temp_name,
        )
        await admin_conn.execute(f'DROP DATABASE IF EXISTS "{temp_name}"')
    finally:
        await admin_conn.close()


async def _prepare_schema(db_url: str) -> None:
    from app.models import Base
    from app.platform.runtime.recovery_control import provision_known_installation

    if not urlparse(db_url).path.endswith("_test"):
        raise RuntimeError("E6 benchmark database URL must end with _test")
    conn = await asyncpg.connect(db_url.replace("+asyncpg", ""))
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as sa_conn:
            await sa_conn.run_sync(Base.metadata.create_all)
        for path in sorted((SERVER_ROOT / "migrations").glob("*.sql")):
            await conn.execute(path.read_text(encoding="utf-8"))
        async with async_sessionmaker(engine).begin() as session:
            await provision_known_installation(session)
    finally:
        await conn.close()
        await engine.dispose()


async def _seed_thousand_chunk_workload(factory: async_sessionmaker) -> dict[str, Any]:
    """Seed >=1,500 real PG16 search_chunks + parent chunks + BM25 stats + ProjectAnalysis + >=30 MemoryItems."""
    from app.models import (
        ImportSession,
        KnowledgeDocument,
        KnowledgeParentChunk,
        MemoryItem,
        Project,
        ProjectAnalysis,
        Question,
        SearchChunk,
        StudyNote,
        StudyNoteVersion,
        StudySession,
        Workspace,
    )

    t_seed = time.perf_counter()

    # Warm ONNX embedder & cross-encoder models cleanly once
    embedder = get_embedding_provider()
    reranker = get_rerank_provider()
    await embedder.embed_query("warmup bge-small-zh-v1.5")
    await reranker.rerank("warmup", ["warmup passage"])

    docs, _, _ = build_benchmark_corpus_and_splits()

    async with factory() as db:
        ws = Workspace(slug=f"e6-live-{uuid4().hex[:8]}", name="E6 Thousand-Chunk TTFT Workspace", is_demo=False)
        db.add(ws)
        await db.flush()
        ws_id = int(ws.id)

        # 1. Batch-ingest 160 multi-domain docs into real PG16 Small-to-Big + 512d HNSW + BM25 tables
        batch_items: list[dict[str, Any]] = []
        for idx, spec in enumerate(docs):
            ext = Path(spec["file_name"]).suffix.lower()
            parsed = parse_knowledge_bytes_in_process(ext, spec["raw_bytes"], KNOWLEDGE_POLICY)
            batch_items.append(
                {
                    "workspace_id": ws_id,
                    "source_kind": "uploaded_file",
                    "external_ref_id": f"e6doc-{idx:03d}-{spec['key']}",
                    "title": Path(spec["file_name"]).stem,
                    "markdown_body": parsed.text,
                    "parser_meta": {"original_file": spec["file_name"], **(parsed.meta or {})},
                }
            )
        batch_size = 40
        for start in range(0, len(batch_items), batch_size):
            await upsert_mirrored_markdown_sources_batch(db, batch_items[start : start + batch_size])
            await db.commit()

        # 2. Seed realistic library rows (Questions, StudyNotes, ImportSessions) so legacy sync scan has real work
        questions = [
            Question(
                short_code=f"E6Q-{i:03d}-{uuid4().hex[:6]}",
                workspace_id=ws_id,
                title=f"系统架构题 #{i}: pgvector HNSW iterative_scan 与 Raft PreVote 生产权衡",
                qtype="open",
                topic="distributed_systems",
            )
            for i in range(40)
        ]
        imports = [
            ImportSession(
                short_code=f"E6I-{i:02d}-{uuid4().hex[:6]}",
                workspace_id=ws_id,
                meta={
                    "interview_sets": [
                        {
                            "id": f"e6-set-{i}",
                            "title": f"AI Infra 面试真题集 #{i}",
                            "questions": [{"title": f"高频追问 {i}.{j}: KV-Cache 与并行检索延迟优化"} for j in range(5)],
                        }
                    ]
                },
            )
            for i in range(5)
        ]
        note_sessions = [
            StudySession(
                workspace_id=ws_id,
                title=f"E6 专题笔记会话 #{i}",
                status="active",
                context={"topic": "infra"},
            )
            for i in range(10)
        ]
        db.add_all([*questions, *imports, *note_sessions])
        await db.flush()
        for idx, ns in enumerate(note_sessions):
            note = StudyNote(workspace_id=ws_id, origin_session_id=ns.id, title=f"高并发检索复盘笔记 #{idx}")
            db.add(note)
            await db.flush()
            ver = StudyNoteVersion(
                note_id=note.id,
                title=f"高并发检索复盘笔记 #{idx}",
                body=(
                    f"## 复盘要点 #{idx}\n\n"
                    "多租户检索必须使用 `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` 配合 Okapi BM25 与 RRF 融合；"
                    "聊天读路径禁止做全量同步哈希扫描，需拆分为独立只读子会话并行 gather。"
                ),
                author="assistant",
                sources=[],
                session_ids=[ns.id],
                coverage=[],
            )
            db.add(ver)
            await db.flush()
            note.current_version_id = ver.id
        await db.commit()

        # Run initial library sync once during setup so library docs are cleanly mirrored before A/B starts
        hybrid_rag._SYNC_FINGERPRINT_CACHE.clear()
        await hybrid_rag.sync_workspace_library_chunks(db, ws_id)
        await db.commit()

        # 3. Seed realistic Project + ProjectAnalysis with multi-file verifiable snapshot evidence
        proj = Project(
            workspace_id=ws_id,
            name="InterviewBuddy Infra Core",
            repo_url="https://example.invalid/interviewbuddy-infra.git",
            owner="interviewbuddy",
            repo="infra-core",
            last_seen_sha=PROJECT_REVISION,
            generation=1,
        )
        db.add(proj)
        await db.flush()
        snap_files = _build_project_snapshot_files()
        analysis = ProjectAnalysis(
            project_id=proj.id,
            workspace_id=ws_id,
            request_key=f"e6-snap-{uuid4().hex[:8]}",
            focus="hybrid retrieval, consensus, streaming, cache, kv-cache, mvcc",
            status="SUCCESS",
            source_revision=PROJECT_REVISION,
            generation=1,
            pipeline_version="v2",
            coverage_status="COMPLETE",
            report_status="VALID",
            snapshot={
                "schema_version": 2,
                "source_revision": PROJECT_REVISION,
                "files": snap_files,
            },
            report={
                "summary": "Core retrieval, consensus, Kafka, Redis Singleflight, vLLM prefix cache, and PG XID monitors.",
                "unknowns": [],
            },
        )
        db.add(analysis)
        await db.flush()
        proj.latest_valid_analysis_id = analysis.id
        proj_id = int(proj.id)

        # 4. Seed 40 realistic MemoryItem rows + real 512d embedding_512 HNSW vectors
        now = datetime.now(timezone.utc)
        mem_specs = _build_memory_items_spec(proj_id)
        mem_rows: list[MemoryItem] = []
        for sp in mem_specs:
            ts = now - timedelta(days=int(sp["age_days"]))
            mem_rows.append(
                MemoryItem(
                    workspace_id=ws_id,
                    mtype=sp["mtype"],
                    tier=sp["tier"],
                    content=sp["content"],
                    importance=sp["importance"],
                    source="USER" if sp["tier"] == "core" else "CHAT_AUTO",
                    status=MemoryItem.STATUS_ACTIVE,
                    freshness="CURRENT",
                    extract_confidence=0.95,
                    meta=sp["meta"],
                    created_at=ts,
                    confirmed_at=ts,
                )
            )
        db.add_all(mem_rows)
        await db.flush()
        await ensure_memory_embeddings(db, mem_rows)
        await db.commit()

        # 5. Collect exact PG16 table counts and verify >= 1,500 child chunks & >= 30 memories with 512d vectors
        total_docs = int(
            (await db.scalar(select(func.count(KnowledgeDocument.id)).where(KnowledgeDocument.workspace_id == ws_id))) or 0
        )
        total_parents = int(
            (await db.scalar(select(func.count(KnowledgeParentChunk.id)).where(KnowledgeParentChunk.workspace_id == ws_id))) or 0
        )
        total_children = int(
            (await db.scalar(select(func.count(SearchChunk.id)).where(SearchChunk.workspace_id == ws_id))) or 0
        )
        children_vec512 = int(
            (
                await db.execute(
                    text("SELECT count(*) FROM search_chunks WHERE workspace_id = :ws AND embedding_512 IS NOT NULL"),
                    {"ws": ws_id},
                )
            ).scalar_one()
        )
        term_df_rows = int(
            (
                await db.execute(
                    text("SELECT count(*) FROM search_term_df WHERE scope_key = :sk"),
                    {"sk": f"ws:{ws_id}"},
                )
            ).scalar_one()
        )
        ws_stats_chunks = int(
            (
                await db.execute(
                    text("SELECT chunk_count FROM search_workspace_stats WHERE scope_key = :sk"),
                    {"sk": f"ws:{ws_id}"},
                )
            ).scalar_one()
        )
        mem_total = int(
            (await db.scalar(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == ws_id))) or 0
        )
        mem_vec512 = int(
            (
                await db.execute(
                    text("SELECT count(*) FROM memory_items WHERE workspace_id = :ws AND embedding_512 IS NOT NULL"),
                    {"ws": ws_id},
                )
            ).scalar_one()
        )

    assert total_children >= 1500, f"Expected >= 1500 child chunks, got {total_children}"
    assert children_vec512 >= 1500, f"Expected >= 1500 512d HNSW chunks, got {children_vec512}"
    assert mem_total >= 30 and mem_vec512 >= 30, f"Expected >= 30 HNSW memory items, got {mem_total}/{mem_vec512}"

    return {
        "workspace_id": ws_id,
        "project_id": proj_id,
        "corpus": {
            "total_documents": total_docs,
            "child_chunks": total_children,
            "child_chunks_with_embedding_512": children_vec512,
            "parent_chunks": total_parents,
            "search_term_df_rows": term_df_rows,
            "search_workspace_stats_chunks": ws_stats_chunks,
            "library_questions": len(questions),
            "library_study_notes": len(note_sessions),
            "library_import_sessions": len(imports),
            "project_snapshot_files": len(snap_files),
            "memory_items": mem_total,
            "memory_items_with_embedding_512": mem_vec512,
            "seed_wall_seconds": round(time.perf_counter() - t_seed, 2),
            "bi_encoder": embedder.model_id,
            "cross_encoder": reranker.model_id,
        },
    }


def _compose_study_messages(
    query: str,
    rag_hits: list[dict[str, Any]],
    proj_sources: list[dict[str, Any]],
    memories: list[Any],
) -> list[dict[str, str]]:
    """Build realistic grounded messages from the 3 gathered sources for live streaming LLM TTFT."""
    rag_snips = [
        f"[RAG:{i + 1}] {str(h.get('title') or '')}: {str(h.get('snippet') or h.get('parent_text') or '')[:320]}"
        for i, h in enumerate(rag_hits[:3])
    ]
    proj_snips = [
        f"[CODE:{s.get('path') or s.get('label')}] {str(s.get('text') or '')[:300]}"
        for s in proj_sources
        if s.get("kind") in ("project_code", "project_test", "project_caller", "project_documentation")
    ][:3]
    mem_snips = [f"[MEM:{m.mtype}] {str(m.content or '')[:160]}" for m in memories[:5]]

    system = (
        "你是 InterviewBuddy 资深 AI 工程面试教练。严格依据给定的知识库片段、项目源码与用户记忆回答，"
        "用 2~3 句高密度中文工程结论作答，引用具体参数与文件名。"
    )
    context_block = "\n".join(
        [
            "### 知识库检索证据",
            *(rag_snips or ["(无匹配)"]),
            "### 项目源码证据",
            *(proj_snips or ["(无匹配)"]),
            "### 用户长期记忆",
            *(mem_snips or ["(无匹配)"]),
        ]
    )
    user = f"{context_block}\n\n### 当前提问\n{query}"
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


async def _stream_llm_ttft(
    *,
    cfg: dict[str, Any],
    messages: list[dict[str, str]],
) -> dict[str, Any]:
    """Execute real streaming `deepseek-v4-flash` (`thinking=disabled`) and capture exact TTFT."""
    wire_messages = normalize_messages(messages)
    headers = {"Authorization": f"Bearer {cfg['api_key']}"}
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": wire_messages,
        "temperature": 0.1,
        "max_tokens": 800,
    }
    dialect = resolve_dialect(cfg["provider"], cfg["model"])
    dialect.apply_request_options(
        payload,
        cfg=cfg,
        stream=True,
        json_mode=False,
        response_format=None,
        tools=None,
        tool_choice=None,
        reasoning_effort=None,
        cache_prefix=True,
        prompt_cache_key=None,
    )

    first_chunk_perf: float | None = None

    async def _on_content(delta: str) -> None:
        nonlocal first_chunk_perf
        if first_chunk_perf is None and delta:
            first_chunk_perf = time.perf_counter()

    t0 = time.perf_counter()
    t0_ref = [t0]
    call_meta: dict[str, Any] = {"transport_events": []}
    rec_evt, rec_hdr = build_transport_hooks(call_meta, t0_ref)
    outcome_sink: dict[str, Any] = {}
    outcome = await execute_transport_call(
        cfg=cfg,
        headers=headers,
        payload=payload,
        tools=None,
        stream=True,
        timeout=60.0,
        total_timeout=90.0,
        first_content_timeout=45.0,
        on_content=_on_content,
        on_reasoning=None,
        call_meta=call_meta,
        t0=t0,
        record_transport_event=rec_evt,
        record_response_headers=rec_hdr,
        outcome_sink=outcome_sink,
    )
    total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    assert outcome.get("ok"), (
        f"Live streaming LLM call failed: error={outcome.get('error_info')} "
        f"stream_error={call_meta.get('stream_error')} finish={call_meta.get('finish_reason')}"
    )

    if first_chunk_perf is not None:
        ttft_ms = round((first_chunk_perf - t0) * 1000.0, 2)
    else:
        ttft_ms = float(call_meta.get("first_content_ms") or total_ms)

    return {
        "llm_ttft_ms": ttft_ms,
        "stream_first_content_ms": call_meta.get("first_content_ms"),
        "response_headers_ms": call_meta.get("response_headers_ms"),
        "llm_total_ms": total_ms,
        "output_chars": len(str(outcome.get("content_out") or "")),
        "usage": outcome.get("validated_usage") or {},
        "reported_model": call_meta.get("reported_model"),
    }


async def _run_baseline_serial(
    factory: async_sessionmaker,
    *,
    ws_id: int,
    proj_id: int,
    query: str,
    llm_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Baseline: sequential legacy sync scan + RAG v2 -> project evidence -> memory HNSW -> streaming LLM."""
    t_gather_start = time.perf_counter()
    async with factory() as db:
        # Stage A: legacy full-workspace content scan / hash check + knowledge retrieval
        t_sync0 = time.perf_counter()
        hybrid_rag._SYNC_FINGERPRINT_CACHE.clear()
        sync_res = await hybrid_rag.sync_workspace_library_chunks(db, ws_id)
        legacy_sync_ms = round((time.perf_counter() - t_sync0) * 1000.0, 2)

        t_rag0 = time.perf_counter()
        rag_out = await hybrid_rag.retrieve_knowledge_v2(
            db,
            workspace_id=ws_id,
            query=query,
            include_public=False,
            include_debug=False,
            top_k_docs=5,
            allow_llm_rewrite=False,
            bypass_cache=True,
        )
        rag_ms = round((time.perf_counter() - t_rag0) * 1000.0, 2)
        knowledge_ms = round(legacy_sync_ms + rag_ms, 2)

        # Stage B: project evidence lookup
        t_proj0 = time.perf_counter()
        proj_sources = await collect_project_evidence(db, ws_id, [], proj_id, query)
        project_ms = round((time.perf_counter() - t_proj0) * 1000.0, 2)

        # Stage C: A10 PG HNSW memory vector retrieval
        t_mem0 = time.perf_counter()
        memories = await query_workspace_memories_pgvector(
            db,
            workspace_id=ws_id,
            query=query,
            mtypes=ALL_BENCH_MEMORY_TYPES,
            project_id=proj_id,
            limit=12,
        )
        memory_ms = round((time.perf_counter() - t_mem0) * 1000.0, 2)

    gather_total_ms = round((time.perf_counter() - t_gather_start) * 1000.0, 2)

    messages = _compose_study_messages(query, rag_out["results"], proj_sources, memories)
    stream_res = await _stream_llm_ttft(cfg=llm_cfg, messages=messages)
    e2e_ttft_ms = round(gather_total_ms + stream_res["llm_ttft_ms"], 2)

    return {
        "mode": "serial_gather_with_legacy_sync_check",
        "legacy_sync_ms": legacy_sync_ms,
        "legacy_sync_fast_path": bool(sync_res.get("fast_path")),
        "knowledge_retrieve_ms": rag_ms,
        "knowledge_ms": knowledge_ms,
        "project_ms": project_ms,
        "memory_ms": memory_ms,
        "gather_total_ms": gather_total_ms,
        "llm_ttft_ms": stream_res["llm_ttft_ms"],
        "llm_total_ms": stream_res["llm_total_ms"],
        "e2e_ttft_ms": e2e_ttft_ms,
        "hits": {
            "knowledge_docs": len(rag_out["results"]),
            "project_code_excerpts": sum(
                1 for s in proj_sources if s.get("provenance") in ("repository_observation", "repository_documentation")
            ),
            "memories_recalled": len(memories),
        },
        "llm_stream": stream_res,
    }


async def _run_candidate_parallel(
    factory: async_sessionmaker,
    *,
    ws_id: int,
    proj_id: int,
    query: str,
    llm_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Candidate: independent read-only sub-session asyncio.gather over RAG v2 + project + memory HNSW -> streaming LLM."""
    branch_ms: dict[str, float] = {}
    dirty_counts: dict[str, int] = {}

    async def _branch_knowledge():
        t0 = time.perf_counter()
        async with factory() as sub:
            res = await hybrid_rag.retrieve_knowledge_v2(
                sub,
                workspace_id=ws_id,
                query=query,
                include_public=False,
                include_debug=False,
                top_k_docs=5,
                allow_llm_rewrite=False,
                bypass_cache=True,
            )
            dirty_counts["knowledge"] = len(sub.new) + len(sub.dirty) + len(sub.deleted)
        branch_ms["knowledge_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return res

    async def _branch_project():
        t0 = time.perf_counter()
        async with factory() as sub:
            res = await collect_project_evidence(sub, ws_id, [], proj_id, query)
            dirty_counts["project"] = len(sub.new) + len(sub.dirty) + len(sub.deleted)
        branch_ms["project_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return res

    async def _branch_memory():
        t0 = time.perf_counter()
        async with factory() as sub:
            res = await query_workspace_memories_pgvector(
                sub,
                workspace_id=ws_id,
                query=query,
                mtypes=ALL_BENCH_MEMORY_TYPES,
                project_id=proj_id,
                limit=12,
            )
            dirty_counts["memory"] = len(sub.new) + len(sub.dirty) + len(sub.deleted)
        branch_ms["memory_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return res

    t_gather_start = time.perf_counter()
    rag_out, proj_sources, memories = await asyncio.gather(
        _branch_knowledge(),
        _branch_project(),
        _branch_memory(),
    )
    gather_total_ms = round((time.perf_counter() - t_gather_start) * 1000.0, 2)
    readonly_clean = all(v == 0 for v in dirty_counts.values())
    assert readonly_clean, f"Candidate read-only gather produced dirty ORM writes: {dirty_counts}"

    messages = _compose_study_messages(query, rag_out["results"], proj_sources, memories)
    stream_res = await _stream_llm_ttft(cfg=llm_cfg, messages=messages)
    e2e_ttft_ms = round(gather_total_ms + stream_res["llm_ttft_ms"], 2)

    return {
        "mode": "wave4_wave5_parallel_readonly_gather",
        "knowledge_ms": branch_ms["knowledge_ms"],
        "project_ms": branch_ms["project_ms"],
        "memory_ms": branch_ms["memory_ms"],
        "gather_total_ms": gather_total_ms,
        "readonly_zero_db_writes": readonly_clean,
        "llm_ttft_ms": stream_res["llm_ttft_ms"],
        "llm_total_ms": stream_res["llm_total_ms"],
        "e2e_ttft_ms": e2e_ttft_ms,
        "hits": {
            "knowledge_docs": len(rag_out["results"]),
            "project_code_excerpts": sum(
                1 for s in proj_sources if s.get("provenance") in ("repository_observation", "repository_documentation")
            ),
            "memories_recalled": len(memories),
        },
        "llm_stream": stream_res,
    }


async def run_live_benchmark(
    *,
    env_file: Path,
    database_url: str,
    output: Path | None,
) -> dict[str, Any]:
    env_vars = _load_env_file(env_file)
    base_url = env_vars.get("LLM_BASE_URL") or os.environ.get("LLM_BASE_URL") or ""
    api_key = env_vars.get("LLM_API_KEY") or os.environ.get("LLM_API_KEY") or ""
    model = env_vars.get("LLM_MODEL") or "deepseek-v4-flash"
    if not (base_url and api_key):
        raise RuntimeError("Missing LLM_BASE_URL / LLM_API_KEY in secrets env file")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for E6 isolated PG16 benchmark")

    llm_cfg: dict[str, Any] = {
        "provider": "deepseek",
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "thinking": "disabled",
        "output_limit": 200,
    }

    temp_name, temp_url = await _provision_temp_db(database_url)
    engine = create_async_engine(temp_url, pool_size=8, max_overflow=4)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        await _prepare_schema(temp_url)
        seeded = await _seed_thousand_chunk_workload(factory)
        ws_id = seeded["workspace_id"]
        proj_id = seeded["project_id"]

        # 1 excluded warmup query so ONNX runtime + PG16 HNSW buffers + TLS/DNS are realistically warm
        warmup_baseline = await _run_baseline_serial(
            factory, ws_id=ws_id, proj_id=proj_id, query=WARMUP_QUERY["query"], llm_cfg=llm_cfg
        )
        warmup_candidate = await _run_candidate_parallel(
            factory, ws_id=ws_id, proj_id=proj_id, query=WARMUP_QUERY["query"], llm_cfg=llm_cfg
        )

        paired_trials: list[dict[str, Any]] = []
        for idx, qspec in enumerate(PAIRED_QUERIES):
            order = ("baseline", "candidate") if idx % 2 == 0 else ("candidate", "baseline")
            trial_sides: dict[str, Any] = {}
            for side in order:
                if side == "baseline":
                    trial_sides["baseline"] = await _run_baseline_serial(
                        factory, ws_id=ws_id, proj_id=proj_id, query=qspec["query"], llm_cfg=llm_cfg
                    )
                else:
                    trial_sides["candidate"] = await _run_candidate_parallel(
                        factory, ws_id=ws_id, proj_id=proj_id, query=qspec["query"], llm_cfg=llm_cfg
                    )

            b = trial_sides["baseline"]
            c = trial_sides["candidate"]
            paired_trials.append(
                {
                    "trial_index": idx + 1,
                    "query_id": qspec["id"],
                    "query": qspec["query"],
                    "execution_order": list(order),
                    "baseline": b,
                    "candidate": c,
                    "paired_delta": {
                        "gather_delta_ms": round(c["gather_total_ms"] - b["gather_total_ms"], 2),
                        "gather_speedup_ratio": round(b["gather_total_ms"] / max(c["gather_total_ms"], 0.01), 2),
                        "e2e_ttft_delta_ms": round(c["e2e_ttft_ms"] - b["e2e_ttft_ms"], 2),
                    },
                }
            )

        b_list = [t["baseline"] for t in paired_trials]
        c_list = [t["candidate"] for t in paired_trials]

        b_gather_stats = _stats([x["gather_total_ms"] for x in b_list])
        c_gather_stats = _stats([x["gather_total_ms"] for x in c_list])
        b_e2e_stats = _stats([x["e2e_ttft_ms"] for x in b_list])
        c_e2e_stats = _stats([x["e2e_ttft_ms"] for x in c_list])

        summary = {
            "baseline_serial_gather_with_legacy_sync_check": {
                "legacy_sync_ms": _stats([x["legacy_sync_ms"] for x in b_list]),
                "knowledge_retrieve_ms": _stats([x["knowledge_retrieve_ms"] for x in b_list]),
                "knowledge_ms": _stats([x["knowledge_ms"] for x in b_list]),
                "project_ms": _stats([x["project_ms"] for x in b_list]),
                "memory_ms": _stats([x["memory_ms"] for x in b_list]),
                "gather_total_ms": b_gather_stats,
                "llm_ttft_ms": _stats([x["llm_ttft_ms"] for x in b_list]),
                "llm_total_ms": _stats([x["llm_total_ms"] for x in b_list]),
                "e2e_ttft_ms": b_e2e_stats,
            },
            "candidate_wave4_wave5_parallel_readonly_gather": {
                "knowledge_ms": _stats([x["knowledge_ms"] for x in c_list]),
                "project_ms": _stats([x["project_ms"] for x in c_list]),
                "memory_ms": _stats([x["memory_ms"] for x in c_list]),
                "gather_total_ms": c_gather_stats,
                "llm_ttft_ms": _stats([x["llm_ttft_ms"] for x in c_list]),
                "llm_total_ms": _stats([x["llm_total_ms"] for x in c_list]),
                "e2e_ttft_ms": c_e2e_stats,
                "readonly_zero_db_writes_verified": all(x["readonly_zero_db_writes"] for x in c_list),
            },
            "paired_comparison": {
                "gather_speedup_ratio": round(
                    float(b_gather_stats["p50"] or 0.0) / max(float(c_gather_stats["p50"] or 0.01), 0.01), 2
                ),
                "gather_speedup_ratio_mean": round(
                    float(b_gather_stats["mean"] or 0.0) / max(float(c_gather_stats["mean"] or 0.01), 0.01), 2
                ),
                "gather_delta_ms_p50": round(
                    float(c_gather_stats["p50"] or 0.0) - float(b_gather_stats["p50"] or 0.0), 2
                ),
                "gather_delta_ms_mean": round(
                    float(c_gather_stats["mean"] or 0.0) - float(b_gather_stats["mean"] or 0.0), 2
                ),
                "e2e_ttft_delta_ms": round(
                    float(c_e2e_stats["p50"] or 0.0) - float(b_e2e_stats["p50"] or 0.0), 2
                ),
                "e2e_ttft_delta_ms_mean": round(
                    float(c_e2e_stats["mean"] or 0.0) - float(b_e2e_stats["mean"] or 0.0), 2
                ),
                "paired_query_gather_delta_ms_p50": _stats(
                    [t["paired_delta"]["gather_delta_ms"] for t in paired_trials]
                )["p50"],
                "paired_query_e2e_ttft_delta_ms_p50": _stats(
                    [t["paired_delta"]["e2e_ttft_delta_ms"] for t in paired_trials]
                )["p50"],
            },
        }

        report = {
            "benchmark": "wave7_e6_ttft_live_parallel_gather",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "python_version": sys.version.split()[0],
            "synthetic_transport": False,
            "synthetic_sleep_ms": 0,
            "live_real_llm": True,
            "isolated_database": temp_name,
            "llm": {
                "provider": llm_cfg["provider"],
                "model": llm_cfg["model"],
                "thinking": llm_cfg["thinking"],
                "stream": True,
            },
            "protocol": {
                "warmup_queries_excluded": 1,
                "repeats": len(PAIRED_QUERIES),
                "alternating_ab_ba": True,
                "baseline": "serial_gather_with_legacy_sync_check",
                "candidate": "wave4_wave5_parallel_readonly_gather",
            },
            "corpus": seeded["corpus"],
            "summary": summary,
            "warmup_excluded": {
                "query_id": WARMUP_QUERY["id"],
                "baseline_gather_ms": warmup_baseline["gather_total_ms"],
                "baseline_llm_ttft_ms": warmup_baseline["llm_ttft_ms"],
                "candidate_gather_ms": warmup_candidate["gather_total_ms"],
                "candidate_llm_ttft_ms": warmup_candidate["llm_ttft_ms"],
            },
            "paired_trials": paired_trials,
        }

        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        return report
    finally:
        await engine.dispose()
        await _drop_temp_db(database_url, temp_name)


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 7 E6 Real Thousand-Chunk PG16 + Live Streaming TTFT Benchmark")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_SECRETS_PATH)
    parser.add_argument(
        "--database-url",
        type=str,
        default=os.environ.get("DATABASE_URL") or get_settings().database_url,
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "docs" / "benchmarks" / "e6-ttft-live-20261207.json",
    )
    args = parser.parse_args()
    report = asyncio.run(
        run_live_benchmark(
            env_file=args.env_file,
            database_url=args.database_url,
            output=args.output,
        )
    )
    print(
        json.dumps(
            {
                "benchmark": report["benchmark"],
                "corpus": report["corpus"],
                "summary": report["summary"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
