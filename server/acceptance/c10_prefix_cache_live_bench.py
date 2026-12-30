"""Wave 7 C10 Live Benchmark: Real Upstream Prefix Prompt Caching Paired A/B + Real PG16 Grading Cache.

Evaluates InterviewBuddy's stable-prefix architecture (C7 + C3 + C9) against the legacy
volatile-prefix anti-pattern using REAL upstream LLM APIs (both `qwen4-max` and
`deepseek-v4-flash` with `thinking={"type": "disabled"}`) AND verifies real PostgreSQL 16
`assessment_judge_cache` zero-drift deterministic replay.

ZERO synthetic_transport, ZERO MockTransport, ZERO asyncio.sleep.
Every `cached_tokens`, `prompt_tokens`, latency, and PG16 row is captured verbatim.

Usage from `server/`:
    python -m acceptance.c10_prefix_cache_live_bench --output ../docs/benchmarks/c10-prefix-cache-live-20261207.json
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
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
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.ai.eval.rubric_judge import judge_frozen_answer  # noqa: E402
from app.ai.primitives.token_counter import DEFAULT_TOKEN_COUNTER  # noqa: E402
from app.ai.llm.adapter.transport import build_transport_hooks, execute_transport_call  # noqa: E402
from app.ai.llm.adapter.types import LLMCallResult, normalize_messages  # noqa: E402
from app.ai.llm.billing.pricing import NANO_CNY, BillingScope, cost, cost_with_cache, money  # noqa: E402
from app.ai.llm.dialect import extract_usage_metrics, resolve_dialect  # noqa: E402
from app.ai.llm.presets import PROVIDER_PRESETS  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.domains.assessment.grading.cache import lookup_cached_judgement  # noqa: E402

DEFAULT_SECRETS_PATH = Path(r"D:\agent-interview\personal\rsi-secrets.local.env")

# Realistic >= 3,200-token InterviewBuddy system prompt + frozen Epoch-1 study reference context.
# Mirrors production C7/C3/C9 prompt layout: immutable coach contract + frozen pinned facts +
# frozen Epoch-1 rolling summary + frozen workspace knowledge excerpts.
_INTERVIEWBUDDY_SYSTEM_AND_EPOCH_CONTEXT = """# InterviewBuddy 伴学教练系统契约（Stable Prefix / C7+C3+C9）

你是 InterviewBuddy 资深 AI 工程面试与系统架构伴学教练。所有教学输出必须严格遵守以下不可变规则：
1. 证据优先与零编造原则：
   - 凡涉及项目代码、数据库表结构、检索指标、基准报告或评分细则，必须严格引用上下文已提供的事实，禁止虚构文件路径、函数名、性能数据或未出现的配置项。
   - 若上下文证据不足，必须显式标注证据缺口（scope_gap）并指出需要补充查证的对象，不得用泛化套话填补。
2. 渐进式七步教学法（Seven-Step Mastery Protocol）：
   - 先建立问题边界与失败模式，再拆解核心机制、关键权衡、生产故障演练与面试追问应答。
   - 每次回答保持工程密度与结构化层次，优先给出因果链路、量化阈值和反例边界，避免空泛概念堆砌。
3. 不可变前缀纪律（KV-Cache / Prefix Caching Discipline）：
   - 系统指令、核心档案记忆（Core Memory）、冻结的 Pinned Facts、Epoch-1 阶段滚动摘要与参考资料摘要固定位于消息前缀，在单个 Epoch 周期内字节完全一致。
   - 严禁在 system prompt 头部插入动态时间戳、随机请求 ID、易变计数或实时检索易变块，确保上游推理引擎的 RadixAttention / Prefix Cache 能够跨多轮稳定命中。
4. 输出规范：
   - 默认使用中文工程术语（保留必要的英文原名如 HNSW、BM25、RRF、MVCC、PreVote、PagedAttention、KV-Cache）。
   - 本次基准测试回合请保持精炼准确：每轮直接用 2~3 句高密度技术总结作答，严格引用下方冻结 Epoch 参考资料中的机制与数值。

## [FROZEN CORE MEMORY & PINNED FACTS — EPOCH 1]
- candidate_profile: 资深后端/AI Infra 工程师，6 年分布式存储与高并发网关经验，目标岗位为一线大厂 Senior AI Agent Infrastructure Engineer。
- standing_rule_1: 禁止用笼统的“提升性能/优化架构”敷衍，所有结论必须落到具体参数、复杂度、锁粒度或实测延迟边界。
- standing_rule_2: 回答数据库与检索问题时优先分析 PostgreSQL 16 + pgvector 生产行为与故障恢复路径。
- standing_rule_3: 涉及 LLM 推理与 Agent Harness 时必须区分 Prefill 阶段与 Decode 阶段成本，明确 Prefix Cache 命中率对 TTFT 与输入单价的真实影响。
- standing_rule_4: 每次复盘评分与评测实验必须坚持防作弊原则——禁止合成假延迟、禁止用正则白名单替代语义理解、禁止用 Dev 集泄漏污染 Blind Test。
- active_project: InterviewBuddy AI Agent 面试与伴学平台（FastAPI + Async SQLAlchemy + PostgreSQL 16 + pgvector HNSW + ONNX BGE Bi-Encoder/Cross-Encoder + OpenTelemetry Trace）。

## [FROZEN EPOCH-1 ROLLING SUMMARY — ARCHITECTURE & RETRIEVAL DOSSIER]

### 专题一：PostgreSQL 16 + pgvector HNSW 过滤召回与迭代扫描（Iterative Scan）
在多租户企业知识库检索中，每条切片均带有 `workspace_id` 与 `source_kind` 过滤条件。pgvector 0.8 之前的经典 HNSW 图检索在带高选择性 `WHERE` 过滤（例如单租户数据仅占全表 1%~5%）时存在严重的过早终止问题（Post-Filtering Recall Collapse）：
- 当仅设置 `hnsw.ef_search = 80` 且关闭迭代扫描时，HNSW 仅在全局图中访问约 80 个近邻候选节点，随后再按 `workspace_id = :ws` 执行后置过滤；若这 80 个全局近邻恰好大多属于其他租户，最终返回结果可能不足 Top-K 甚至为空，导致召回率断崖式下跌。
- 开启 `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` 后，PostgreSQL 会在首轮 `ef_search` 候选被 `WHERE` 条件过滤不足时，按需增量扩展 HNSW 优先队列继续遍历邻接图，直到凑足目标 `LIMIT` 条满足过滤条件的有效向量或达到扫描上限 `hnsw.max_scan_tuples`。
- 与 `strict_order` 相比，`relaxed_order` 允许轻微放松近似距离单调性以换取显著更低的 CPU 与内存缓冲开销；当后端还有 RRF 融合与 Cross-Encoder 精排兜底时，`relaxed_order` 是在多租户过滤场景下兼顾高召回与低尾延迟的首选配置。
- 在索引构建参数上，512 维 `BAAI/bge-small-zh-v1.5` 归一化向量采用余弦距离算子 `vector_cosine_ops`，推荐 `m = 16, ef_construction = 64`；建索引前需确保 `maintenance_work_mem` 充足避免图层次退化。
- 生产隔离纪律：任何检索 SQL 都必须在 `WHERE` 子句中强绑定 `workspace_id = :ws`（或在允许公共题库时显式限定 `workspace_id = :ws OR workspace_id IS NULL`），并通过外租户陷阱文档（Foreign Tenant Trap）回归测试保证 `foreign_workspace_leak_count == 0`。

### 专题二：工业级 Small-to-Big 四阶段混合检索管线（Okapi BM25 + HNSW + MaxP RRF + Cross-Encoder）
InterviewBuddy RAG v2 严格遵循读写彻底解耦原则——检索热路径（`retrieve_knowledge_v2`）100% 只读，零表写入、零同步哈希扫描、零临时建索引：
- **Stage 0（门控指代消解 / Query Rewrite）**：仅当多轮对话出现代词指代（如“它”“上面那个参数”“这种方法”）且存在 `prior_turns` 时触发轻量重写；独立完整问句零开销直通，避免无谓延迟与语义漂移。
- **Stage 1a（真 Okapi BM25 词法召回）**：基于持久化表 `search_term_df`（每词项文档频率 DF）与 `search_workspace_stats`（工作区总切片数 `N` 与平均词长 `avgdl`），按 Robertson-Walker 标准公式计算 IDF 与词频饱和度（`k1 = 1.2, b = 0.75`）。对专有名词、错误码、SQL 参数名（如 `autovacuum_freeze_max_age`、`unclean.leader.election.enable`）具有极高精确召回能力，彻底克服纯向量检索对罕见符号与精确数字不敏感的短板。
- **Stage 1b（512 维稠密语义召回）**：由本地 ONNX `BAAI/bge-small-zh-v1.5` 生成 512 维查询向量，通过 PG16 `embedding_512 <=> CAST(:qvec AS vector)` 结合 `hnsw.iterative_scan = 'relaxed_order'` 召回语义近邻，弥补口语化中英混写与同义改写导致的词法失配。
- **Stage 2（MaxP 文档级 RRF 融合）**：传统 chunk 级 RRF 容易让被切成数十段的长文档刷屏挤占 Top-K。InterviewBuddy 采用 MaxP 文档级倒数排名融合（`RRF_K = 20`），按文档最佳子块排名计算双路互补得分，并对同文档次优子块施加温和衰减因子（`0.25 * intra_idx`），将双路互补红利传播回文档内最相关子块，再以单文档子块上限约束构造紧凑的精排候选池（`RERANK_POOL_LIMIT`）。
- **Stage 3（Cross-Encoder 全交叉注意力精排与可回答性门控）**：对候选子块运行 `BAAI/bge-reranker-base` 交叉编码器，捕捉否定语义（如“为什么不建议开启 unclean leader election”与正面推荐干扰项之间的极性反转）和表格/幻灯片备注细节。通过 Dev 集网格校准冻结的双阈值（`MIN_CE_ANSWERABLE_SCORE`、`MIN_CE_KEEP_SCORE`），在 OOD 不可回答问句上主动返回空集拒答，杜绝低相关噪声污染生成上下文。
- **Stage 4（Small-to-Big 父块回填）**：检索与精排在细粒度 400~500 字子块上完成以保证信噪比，最终按 `parent_chunk_id` 回填完整 1,200~1,800 字父块（`knowledge_parent_chunks`）送入 LLM，既保留精确定位又不丢失上下文表格、代码定义和前后因果说明。

### 专题三：PostgreSQL MVCC 事务 ID 回卷防护与高并发锁治理
PostgreSQL 使用 32 位无符号事务 ID（XID），模 $2^{32}$ 环形比较形成约 21 亿事务的可见性窗口：
- 当表上最老未冻结元组的年龄 `age(relfrozenxid)` 接近 `autovacuum_freeze_max_age`（默认 2 亿）时，系统会强制启动抗回卷 vacuum（anti-wraparound autovacuum），即使手工关闭了表级 autovacuum 也无法阻止。
- 若多张大表在同一业务高峰期同时触及 2 亿阈值，会爆发“冻结风暴（Freeze Storm）”，引发剧烈磁盘随机 IO、WAL 暴涨与查询尾延迟飙升；若继续积压至距离回卷仅剩不足 300 万事务，PostgreSQL 将拒绝一切写入以防止历史数据瞬间“穿越到未来”而不可见。
- 生产治理组合拳：对高频更新大表适当调低 `autovacuum_vacuum_cost_delay`（例如 2ms）、提高 `autovacuum_vacuum_cost_limit`、按表错峰配置 `autovacuum_freeze_min_age` 与 `autovacuum_freeze_table_age`，并持续告警监控 `pg_class.relfrozenxid` 与长事务 `backend_xmin`（长空闲事务 `idle in transaction` 会死锁全局 `xmin` 边界导致 vacuum 无法回收死元组）。

### 专题四：Raft 共识协议生产加固（PreVote、ReadIndex 与快照流控）
在跨机房分布式元数据存储（如 etcd / TiKV / CockroachDB）中，原生论文版 Raft 存在三个典型线上陷阱：
- **分区孤立节点任期膨胀（Disrupted Leader）**：若某个 Follower 发生单向网络分区收不到 Leader 心跳，它会反复超时并自增 `currentTerm` 发起无果选举；待网络恢复后，它携带的畸高 `term` 会迫使健康的现有 Leader 立即退位并触发全集群抖动。引入 **PreVote** 两阶段预投票后，候选者在自增 `term` 前必须先向多数派确认当前没有活跃 Leader 且自身日志足够新，从而彻底隔离失联节点的噪声选举。
- **线性一致读加速（ReadIndex）**：传统方案把只读请求也写进 Raft WAL 日志会带来高磁盘刷盘开销。ReadIndex 协议允许 Leader 记录当前 `commitIndex` 并仅向多数派发送一轮轻量级心跳确认自己仍是合法 Leader，待状态机 `applyIndex >= readIndex` 后直接本地读内存/存储返回，兼顾严格线性一致性与高吞吐。
- **InstallSnapshot 带宽流控**：落后超过压缩点（WAL compaction point）的 Follower 必须通过 `InstallSnapshot` RPC 分块拉取状态机快照；生产环境需将单节点快照发送速率限制在例如 64MB/s，防止后台追赶流量打满前台业务复制网卡队列。

### 专题五：vLLM PagedAttention、连续批处理与 Prefix Caching 推理经济学
现代大模型服务端推理的核心瓶颈已从纯算力（FLOPs）转向显存带宽与 KV-Cache 容量管理：
- **PagedAttention 显存去碎片化**：传统静态预分配需要按 `max_model_len` 为每个请求连续保留 KV-Cache 显存，导致 60% 以上的内部碎片与保留浪费。PagedAttention 借鉴操作系统虚拟内存分页机制，将 KV-Cache 切分为固定 16-token 大小的物理 Block，通过 Block Table 非连续映射逻辑序列，将显存碎片率压低至 4% 以下，从而把同等显存下的有效并发 Batch Size 提升 2~4 倍。
- **Automatic Prefix Caching（APC / RadixAttention）**：当多个请求或同一多轮会话的连续回合共享完全一致的开头 token 序列时，推理引擎通过对每个 KV Block 的前缀内容计算哈希指纹，直接复用显存或主机内存池中的已计算 KV Block，跳过重复的 Prefill 矩阵乘法。
- **缓存失效反模式（Volatile Prefix Anti-Pattern）**：只要在 system prompt 最开头注入 1 个动态 token（例如当前秒级时间戳 `2026-12-07T01:30:00Z`、每次变化的 `request_id` 或每轮刷新的检索块），从第 0 个 Block 起整个前缀哈希链就会彻底错位，Prefix Cache 命中率瞬间归零，系统不得不对数千个历史 token 反复执行全量 Prefill 计算并支付全额标准输入费用。
- **定价与收益核算**：以 InterviewBuddy 内置模型目录为例，DeepSeek 系列缓存命中输入单价为标准输入的 10%（`cached_input_price_ratio = 0.1`），Qwen/DashScope 系列缓存命中输入单价为标准输入的 40%（`cached_input_price_ratio = 0.4`），OpenAI 系列为 50%，Anthropic 系列为 10%（写入 125%）。配合 C9 的 Epoch 冻结机制（单个 6-turn Epoch 内前缀 100% 字节稳定）与 C3 的确定性评分缓存（`assessment_judge_cache`），既能大幅降低高频多轮伴学输入账单，也能消除高并发场景下的 Prefill 排队延迟。

### 专题六：高并发 Agent Harness 并行证据收集与零写入热路径（E4/E6）
在伴学聊天请求进入 LLM 流式首字生成（TTFT）前，Harness 必须汇集三类上下文：知识库检索（RAG v2）、项目源码快照/本地检出证据（Project Evidence）、以及用户长期记忆（Memory HNSW）。
- **传统串行 + 读路径同步扫描反模式**：旧版实现先在主事务内执行工作区全量内容扫描与哈希一致性检查（`sync_workspace_library_chunks`），随后串行执行知识检索、项目源码匹配和记忆查询，任何单路慢查询都会线性叠加到用户等待首字的时间上，且读路径夹带写事务容易引发锁争用与连接池耗尽。
- **Wave 4 + Wave 5 并行只读架构**：彻底将知识库与记忆向量同步移至异步入库/写后路径；聊天读路径为每个证据分支分配独立短生命周期只读 `AsyncSession`，通过 `asyncio.gather` 并发执行 `retrieve_knowledge_v2`、`collect_project_evidence` 与 `query_workspace_memories_pgvector`（PG16 `embedding_512` HNSW），将多路证据收集的壁钟耗时从三路之和压缩至最慢单路附近，同时零写锁干扰、零数据漂移。

### 专题七：确定性跨运行评分缓存（C3 `assessment_judge_cache`）
开放题严格评分（`judge_frozen_answer`）要求 LLM 逐项核对冻结 Rubric、提取候选人原答逐字引用（`answer_quotes`）并输出严格 Schema JSON，单次调用耗时数秒且存在非零模型采样抖动：
- InterviewBuddy 以规范化 4 元组 + 元数据计算 SHA-256 键：`cache_key = sha256(workspace_id, question_version, answer_sha256, rubric_version, model_fingerprint, judge_version, prompt_version, language)`。
- 仅当结果通过严格 `validate_judgement`（`validation_status == "VALID"`）才幂等写入 PostgreSQL 16 `assessment_judge_cache`（`ON CONFLICT DO NOTHING`）。
- 重复评测、批量回归或幂等重试命中缓存时，系统从持久化行重新绑定当前 `answer_revision_id` 并再次执行 `validate_judgement` 强校验，以 0 次外部模型调用、毫秒级 PG 查询返回完全一致的分数与评语（0% accuracy/score drift）；一旦答案文本、评分标准版本或模型指纹发生任何变化，缓存键立即变更并安全未命中，杜绝陈旧分数污染。
"""

MULTI_TURN_QUESTIONS: tuple[str, ...] = (
    "第1轮：在多租户 PostgreSQL 16 + pgvector 场景下，开启 hnsw.iterative_scan='relaxed_order' 解决的核心问题是什么？它和 strict_order 如何权衡？",
    "第2轮：结合上面的 RAG v2 管线，为什么 Stage 2 要用 MaxP 文档级 RRF 而不是传统 chunk 级 RRF，并且最后还要做 Small-to-Big 父块回填？",
    "第3轮：PostgreSQL 的 autovacuum_freeze_max_age 触发机制是什么？如果多张大表同时触及阈值或存在长空闲事务会发生什么？",
    "第4轮：Raft 生产加固中，PreVote 和 ReadIndex 各自消除了原生 Raft 的哪类故障或性能瓶颈？",
    "第5轮：从 vLLM PagedAttention 和 Prefix Caching 的底层机制解释，为什么在 system prompt 开头加动态时间戳会导致缓存命中率归零？",
    "第6轮：综合前面五轮，说明 InterviewBuddy 如何把 Epoch 冻结前缀（C9）、并行只读收集（E4/E6）和 PG16 评分缓存（C3）协同起来降本增效？",
)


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


def _preset_pricing_for_model(provider: str, model: str) -> dict[str, Any]:
    """Lookup reference CNY/1M token pricing from InterviewBuddy's configured preset table + dialect ratio."""
    dialect = resolve_dialect(provider, model)
    m_low = model.lower()
    # Map live family models to their canonical InterviewBuddy preset catalog reference entry.
    if "qwen" in m_low:
        preset_id, ref_model = "qwen", "qwen-max"
    elif "deepseek" in m_low:
        preset_id, ref_model = "deepseek", "deepseek-chat"
    else:
        preset_id, ref_model = "openai", "gpt-4.1-mini"

    inp_str, out_str = "2", "8"
    for preset in PROVIDER_PRESETS:
        if preset.id == preset_id:
            for item in preset.models:
                if item.id == ref_model:
                    inp_str = item.input_cny_per_million
                    out_str = item.output_cny_per_million
                    break
    inp_nano = money(inp_str)
    out_nano = money(out_str)
    cached_ratio = float(dialect.cached_input_price_ratio)
    cached_inp_cny_per_m = round(float(inp_str) * cached_ratio, 4)
    return {
        "dialect": dialect.name,
        "reference_preset_provider": preset_id,
        "reference_preset_model": ref_model,
        "input_cny_per_million": inp_str,
        "output_cny_per_million": out_str,
        "cached_input_price_ratio": cached_ratio,
        "cached_input_cny_per_million": cached_inp_cny_per_m,
        "input_nano_per_million": inp_nano,
        "output_nano_per_million": out_nano,
    }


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


async def _call_chat_completion_verbatim(
    client: httpx.AsyncClient,
    *,
    cfg: dict[str, Any],
    messages: list[dict[str, Any]],
    max_tokens: int = 180,
    temperature: float = 0.1,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Execute one real upstream `/chat/completions` HTTP call and capture raw `usage` verbatim."""
    wire_messages = normalize_messages(messages)
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": wire_messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    dialect = resolve_dialect(cfg.get("provider"), cfg.get("model"))
    dialect.apply_request_options(
        payload,
        cfg=cfg,
        stream=False,
        json_mode=False,
        response_format=None,
        tools=None,
        tool_choice=None,
        reasoning_effort=None,
        cache_prefix=True,
        prompt_cache_key=None,
    )
    url = f"{cfg['base_url'].rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }

    t0 = time.perf_counter()
    resp = await client.post(url, headers=headers, json=payload, timeout=timeout)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    resp.raise_for_status()
    data = resp.json()

    raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    _, validated_usage, cache_info = extract_usage_metrics(raw_usage)
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") if isinstance(choice, dict) else {}
    content = str((msg or {}).get("content") or "").strip()
    finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None

    return {
        "latency_ms": elapsed_ms,
        "reported_model": data.get("model"),
        "finish_reason": finish_reason,
        "content": content,
        "raw_usage": raw_usage,
        "validated_usage": validated_usage or {},
        "cache_info": cache_info,
    }


async def _run_multi_turn_variant(
    client: httpx.AsyncClient,
    *,
    cfg: dict[str, Any],
    pricing: dict[str, Any],
    variant: str,
    run_nonce: str,
) -> dict[str, Any]:
    """Run 6 real multi-turn chat requests for either `stable_prefix` or `volatile_prefix`."""
    assert variant in ("stable_prefix", "volatile_prefix")
    history: list[dict[str, str]] = []
    turn_records: list[dict[str, Any]] = []
    system_hashes: list[str] = []

    stable_system = (
        f"[InterviewBuddy Epoch Session: {run_nonce} | variant=stable_prefix]\n"
        + _INTERVIEWBUDDY_SYSTEM_AND_EPOCH_CONTEXT
    )

    for turn_idx, user_q in enumerate(MULTI_TURN_QUESTIONS, start=1):
        if variant == "stable_prefix":
            system_msg = stable_system
        else:
            # Legacy anti-pattern: dynamic timestamp & retrieval nonce injected at byte 0 of system prompt.
            volatile_header = (
                f"[turn={turn_idx} ts={datetime.now(timezone.utc).isoformat()} "
                f"retrieval_nonce={uuid4().hex} volatile_cursor={turn_idx * 997}]\n"
            )
            system_msg = volatile_header + _INTERVIEWBUDDY_SYSTEM_AND_EPOCH_CONTEXT

        system_sha = hashlib.sha256(system_msg.encode("utf-8")).hexdigest()
        system_hashes.append(system_sha)

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_msg},
            *history,
            {"role": "user", "content": user_q},
        ]
        local_est_tokens = int(DEFAULT_TOKEN_COUNTER.count_messages(messages).tokens)

        res = await _call_chat_completion_verbatim(
            client,
            cfg=cfg,
            messages=messages,
            max_tokens=160,
            temperature=0.1,
            timeout=90.0,
        )
        raw_usage = res["raw_usage"]
        v_usage = res["validated_usage"]
        c_info = res["cache_info"]

        prompt_tokens = int(v_usage.get("prompt_tokens") or raw_usage.get("prompt_tokens") or 0)
        completion_tokens = int(v_usage.get("completion_tokens") or raw_usage.get("completion_tokens") or 0)
        cached_tokens = int(c_info.get("cached_tokens") or 0)
        hit_rate = round(cached_tokens / prompt_tokens, 4) if prompt_tokens > 0 else 0.0

        std_nano = cost(
            prompt_tokens,
            completion_tokens,
            pricing["input_nano_per_million"],
            pricing["output_nano_per_million"],
        )
        act_nano, sav_nano = cost_with_cache(
            prompt_tokens,
            completion_tokens,
            pricing["input_nano_per_million"],
            pricing["output_nano_per_million"],
            cached_tokens=cached_tokens,
            provider=cfg["provider"],
            model=cfg["model"],
        )
        std_input_nano = cost(prompt_tokens, 0, pricing["input_nano_per_million"], 0)
        act_input_nano, _ = cost_with_cache(
            prompt_tokens,
            0,
            pricing["input_nano_per_million"],
            0,
            cached_tokens=cached_tokens,
            provider=cfg["provider"],
            model=cfg["model"],
        )

        turn_records.append(
            {
                "turn": turn_idx,
                "is_warm_turn": turn_idx >= 2,
                "system_sha256": system_sha,
                "local_estimated_prompt_tokens": local_est_tokens,
                "latency_ms": res["latency_ms"],
                "reported_model": res["reported_model"],
                "finish_reason": res["finish_reason"],
                "response_chars": len(res["content"]),
                "raw_usage": raw_usage,
                "parsed": {
                    "prompt_tokens": prompt_tokens,
                    "cached_tokens": cached_tokens,
                    "uncached_prompt_tokens": max(0, prompt_tokens - cached_tokens),
                    "completion_tokens": completion_tokens,
                    "cache_hit_rate": hit_rate,
                    "cache_reported": bool(c_info.get("cache_reported")),
                },
                "cost_cny": {
                    "standard_total_cny": round(std_nano / NANO_CNY, 8),
                    "actual_total_cny": round(act_nano / NANO_CNY, 8),
                    "cache_savings_cny": round(sav_nano / NANO_CNY, 8),
                    "standard_input_cny": round(std_input_nano / NANO_CNY, 8),
                    "actual_input_cny": round(act_input_nano / NANO_CNY, 8),
                },
            }
        )

        # Append chronological turn to conversation history for next turn.
        history.append({"role": "user", "content": user_q})
        history.append({"role": "assistant", "content": res["content"][:480]})

    warm = [t for t in turn_records if t["is_warm_turn"]]
    warm_prompt = sum(t["parsed"]["prompt_tokens"] for t in warm)
    warm_cached = sum(t["parsed"]["cached_tokens"] for t in warm)
    warm_completion = sum(t["parsed"]["completion_tokens"] for t in warm)
    all_prompt = sum(t["parsed"]["prompt_tokens"] for t in turn_records)
    all_cached = sum(t["parsed"]["cached_tokens"] for t in turn_records)
    all_completion = sum(t["parsed"]["completion_tokens"] for t in turn_records)

    warm_std_nano = cost(warm_prompt, warm_completion, pricing["input_nano_per_million"], pricing["output_nano_per_million"])
    warm_act_nano, warm_sav_nano = cost_with_cache(
        warm_prompt,
        warm_completion,
        pricing["input_nano_per_million"],
        pricing["output_nano_per_million"],
        cached_tokens=warm_cached,
        provider=cfg["provider"],
        model=cfg["model"],
    )
    warm_std_in_nano = cost(warm_prompt, 0, pricing["input_nano_per_million"], 0)
    warm_act_in_nano, warm_sav_in_nano = cost_with_cache(
        warm_prompt,
        0,
        pricing["input_nano_per_million"],
        0,
        cached_tokens=warm_cached,
        provider=cfg["provider"],
        model=cfg["model"],
    )

    all_std_nano = cost(all_prompt, all_completion, pricing["input_nano_per_million"], pricing["output_nano_per_million"])
    all_act_nano, all_sav_nano = cost_with_cache(
        all_prompt,
        all_completion,
        pricing["input_nano_per_million"],
        pricing["output_nano_per_million"],
        cached_tokens=all_cached,
        provider=cfg["provider"],
        model=cfg["model"],
    )

    stable_transitions = sum(1 for a, b in zip(system_hashes, system_hashes[1:]) if a == b)
    total_transitions = max(1, len(system_hashes) - 1)

    return {
        "variant": variant,
        "turns_count": len(turn_records),
        "system_prefix_byte_stability_pct": round((stable_transitions / total_transitions) * 100.0, 2),
        "turn1_prompt_tokens": turn_records[0]["parsed"]["prompt_tokens"],
        "warm_turns": {
            "turn_indices": [t["turn"] for t in warm],
            "prompt_tokens_total": warm_prompt,
            "cached_tokens_total": warm_cached,
            "uncached_prompt_tokens_total": max(0, warm_prompt - warm_cached),
            "completion_tokens_total": warm_completion,
            "warm_cache_hit_rate": round(warm_cached / max(1, warm_prompt), 4),
            "standard_input_cost_cny": round(warm_std_in_nano / NANO_CNY, 8),
            "actual_input_cost_cny": round(warm_act_in_nano / NANO_CNY, 8),
            "input_cache_savings_cny": round(warm_sav_in_nano / NANO_CNY, 8),
            "input_cost_reduction_pct": round((warm_sav_in_nano / max(1, warm_std_in_nano)) * 100.0, 2),
            "standard_total_cost_cny": round(warm_std_nano / NANO_CNY, 8),
            "actual_total_cost_cny": round(warm_act_nano / NANO_CNY, 8),
            "total_cache_savings_cny": round(warm_sav_nano / NANO_CNY, 8),
            "total_cost_reduction_pct": round((warm_sav_nano / max(1, warm_std_nano)) * 100.0, 2),
        },
        "all_turns": {
            "prompt_tokens_total": all_prompt,
            "cached_tokens_total": all_cached,
            "completion_tokens_total": all_completion,
            "overall_cache_hit_rate": round(all_cached / max(1, all_prompt), 4),
            "standard_total_cost_cny": round(all_std_nano / NANO_CNY, 8),
            "actual_total_cost_cny": round(all_act_nano / NANO_CNY, 8),
            "total_cache_savings_cny": round(all_sav_nano / NANO_CNY, 8),
            "total_cost_reduction_pct": round((all_sav_nano / max(1, all_std_nano)) * 100.0, 2),
        },
        "latency_ms": _stats([t["latency_ms"] for t in turn_records]),
        "warm_latency_ms": _stats([t["latency_ms"] for t in warm]),
        "turns": turn_records,
    }


async def _bench_model_prefix_cache(
    client: httpx.AsyncClient,
    *,
    label: str,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    pricing = _preset_pricing_for_model(cfg["provider"], cfg["model"])
    run_nonce = f"{label}-{uuid4().hex[:10]}"

    stable = await _run_multi_turn_variant(
        client, cfg=cfg, pricing=pricing, variant="stable_prefix", run_nonce=run_nonce
    )
    volatile = await _run_multi_turn_variant(
        client, cfg=cfg, pricing=pricing, variant="volatile_prefix", run_nonce=run_nonce
    )

    stable_hit = float(stable["warm_turns"]["warm_cache_hit_rate"])
    volatile_hit = float(volatile["warm_turns"]["warm_cache_hit_rate"])
    hit_delta = round(stable_hit - volatile_hit, 4)

    return {
        "model": cfg["model"],
        "provider": cfg["provider"],
        "thinking_mode": cfg.get("thinking"),
        "pricing_reference": {
            k: v
            for k, v in pricing.items()
            if not k.endswith("_nano_per_million")
        },
        "paired_ab_summary": {
            "turn1_prompt_tokens_stable": stable["turn1_prompt_tokens"],
            "turn1_prompt_tokens_volatile": volatile["turn1_prompt_tokens"],
            "stable_warm_cached_tokens": stable["warm_turns"]["cached_tokens_total"],
            "stable_warm_prompt_tokens": stable["warm_turns"]["prompt_tokens_total"],
            "stable_warm_cache_hit_rate": stable_hit,
            "volatile_warm_cached_tokens": volatile["warm_turns"]["cached_tokens_total"],
            "volatile_warm_prompt_tokens": volatile["warm_turns"]["prompt_tokens_total"],
            "volatile_warm_cache_hit_rate": volatile_hit,
            "warm_cache_hit_rate_delta": hit_delta,
            "stable_warm_input_cost_reduction_pct": stable["warm_turns"]["input_cost_reduction_pct"],
            "volatile_warm_input_cost_reduction_pct": volatile["warm_turns"]["input_cost_reduction_pct"],
            "stable_warm_total_cost_reduction_pct": stable["warm_turns"]["total_cost_reduction_pct"],
            "stable_warm_cache_savings_cny": stable["warm_turns"]["total_cache_savings_cny"],
            "volatile_warm_cache_savings_cny": volatile["warm_turns"]["total_cache_savings_cny"],
        },
        "variants": {
            "stable_prefix": stable,
            "volatile_prefix": volatile,
        },
    }


class _LiveJudgeAdapter:
    """Real-LLM adapter exercising production dialect & HTTP transport for PG16 grading cache verification."""

    def __init__(self) -> None:
        self.external_calls = 0
        self.call_latencies_ms: list[float] = []
        self.call_usages: list[dict[str, Any]] = []

    async def complete(
        self,
        messages,
        *,
        cfg: dict[str, Any] | None = None,
        tools=None,
        tool_choice=None,
        json_mode: bool = False,
        response_format=None,
        timeout: float = 90.0,
        reasoning_effort: str | None = None,
        stream: bool = False,
        billing_scope=None,
        meta_sink: dict[str, Any] | None = None,
        cache_prefix: bool = True,
        prompt_cache_key: str | None = None,
        **_extra: Any,
    ) -> LLMCallResult:
        assert cfg is not None
        wire_messages = normalize_messages(messages)
        headers = {"Authorization": f"Bearer {cfg['api_key']}"}
        payload: dict[str, Any] = {
            "model": cfg["model"],
            "messages": wire_messages,
            "temperature": 0.0,
            "max_tokens": int(cfg.get("output_limit") or 4096),
        }
        dialect = resolve_dialect(cfg.get("provider"), cfg.get("model"))
        dialect.apply_request_options(
            payload,
            cfg=cfg,
            stream=stream,
            json_mode=json_mode,
            response_format=response_format,
            tools=tools,
            tool_choice=tool_choice,
            reasoning_effort=reasoning_effort,
            cache_prefix=cache_prefix,
            prompt_cache_key=prompt_cache_key,
        )
        t0 = time.perf_counter()
        t0_ref = [t0]
        call_meta: dict[str, Any] = {"transport_events": []}
        rec_evt, rec_hdr = build_transport_hooks(call_meta, t0_ref)
        outcome_sink: dict[str, Any] = {}
        outcome = await execute_transport_call(
            cfg=cfg,
            headers=headers,
            payload=payload,
            tools=tools,
            stream=stream,
            timeout=max(timeout, 60.0),
            total_timeout=None,
            first_content_timeout=None,
            on_content=None,
            on_reasoning=None,
            call_meta=call_meta,
            t0=t0,
            record_transport_event=rec_evt,
            record_response_headers=rec_hdr,
            outcome_sink=outcome_sink,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self.external_calls += 1
        self.call_latencies_ms.append(elapsed_ms)
        usage = outcome.get("validated_usage") or {}
        self.call_usages.append(dict(usage))
        if isinstance(meta_sink, dict):
            meta_sink.update(call_meta)
        return LLMCallResult(
            ok=bool(outcome.get("ok")),
            content=outcome.get("content_out"),
            tool_calls=tuple(outcome.get("tool_calls_out") or ()),
            usage=usage or None,
            error=outcome.get("error_info"),
            finish_reason=call_meta.get("finish_reason"),
            meta=call_meta,
        )


async def _provision_temp_db(base_db_url: str) -> tuple[str, str]:
    source = make_url(base_db_url)
    temp_name = f"interviewbuddy_c10live_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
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
        raise RuntimeError("C10 benchmark database URL must end with _test")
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


async def _verify_pg16_grading_cache(
    *,
    base_db_url: str,
    judge_cfg: dict[str, Any],
    replay_count: int = 5,
) -> dict[str, Any]:
    """Run 1 real LLM judge call + 5x identical PG16 replays + 2 negative isolation checks."""
    from app.models import AssessmentJudgeCache, Workspace

    golden_path = SERVER_ROOT / "acceptance" / "judge_golden_v1.json"
    golden = json.loads(golden_path.read_text(encoding="utf-8"))
    case = golden["cases"][0]  # G-HIGH-01

    temp_name, temp_url = await _provision_temp_db(base_db_url)
    engine = create_async_engine(temp_url, pool_size=4, max_overflow=2)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        await _prepare_schema(temp_url)
        async with factory() as db:
            ws = Workspace(slug=f"c10-grading-{uuid4().hex[:8]}", name="C10 Grading Cache Bench", is_demo=False)
            db.add(ws)
            await db.commit()
            ws_id = int(ws.id)
            await db.execute(delete(AssessmentJudgeCache))
            await db.commit()

        adapter = _LiveJudgeAdapter()

        # Submission 0: Cold miss -> executes 1 real upstream LLM judge call and writes to PG16.
        t_cold = time.perf_counter()
        first_res = await judge_frozen_answer(
            adapter,
            question_id=case["question_id"],
            answer_revision_id=5001,
            title=case["title"],
            skill_name=case["skill_name"],
            rubric=case["rubric"],
            text=case["answer_text"],
            llm_config=judge_cfg,
            billing_scope=BillingScope(ws_id, "c10:live:cold"),
            language="zh-CN",
            use_cache=True,
            cache_factory=factory,
            timeout=90.0,
        )
        cold_ms = round((time.perf_counter() - t_cold) * 1000.0, 2)
        assert adapter.external_calls == 1, f"Expected 1 real LLM judge call on cold miss, got {adapter.external_calls}"
        assert first_res["validation_status"] == "VALID"
        assert not first_res["request_meta"].get("grading_cache_hit")

        baseline_points = float(first_res["points"])
        baseline_verdict = str(first_res["verdict"])
        baseline_criteria = {
            c["criterion_id"]: int(c["score"]) for c in first_res["criterion_scores"]
        }

        # Replays 1..replay_count: identical (question_version, answer_sha256, rubric_version, model_fingerprint)
        replay_latencies_ms: list[float] = []
        replay_records: list[dict[str, Any]] = []
        exact_matches = 0
        cache_hits = 0

        for idx in range(1, replay_count + 1):
            rev_id = 5001 + idx
            t_rep = time.perf_counter()
            rep = await judge_frozen_answer(
                adapter,
                question_id=case["question_id"],
                answer_revision_id=rev_id,
                title=case["title"],
                skill_name=case["skill_name"],
                rubric=case["rubric"],
                text=case["answer_text"],
                llm_config=judge_cfg,
                billing_scope=BillingScope(ws_id, f"c10:live:replay:{idx}"),
                language="zh-CN",
                use_cache=True,
                cache_factory=factory,
                timeout=90.0,
            )
            rep_ms = round((time.perf_counter() - t_rep) * 1000.0, 2)
            replay_latencies_ms.append(rep_ms)

            is_hit = bool(rep["request_meta"].get("grading_cache_hit"))
            if is_hit:
                cache_hits += 1
            rep_criteria = {c["criterion_id"]: int(c["score"]) for c in rep["criterion_scores"]}
            same_score = (
                float(rep["points"]) == baseline_points
                and str(rep["verdict"]) == baseline_verdict
                and rep_criteria == baseline_criteria
                and int(rep["answer_revision_id"]) == rev_id
                and int((rep.get("usage") or {}).get("model_calls", -1)) == 0
            )
            if same_score:
                exact_matches += 1
            replay_records.append(
                {
                    "replay_index": idx,
                    "answer_revision_id": rev_id,
                    "grading_cache_hit": is_hit,
                    "latency_ms": rep_ms,
                    "points": float(rep["points"]),
                    "verdict": rep["verdict"],
                    "exact_score_match": same_score,
                    "external_model_calls_used": int((rep.get("usage") or {}).get("model_calls", 0)),
                }
            )

        assert adapter.external_calls == 1, f"Replays must make 0 external LLM calls, got total {adapter.external_calls}"

        # Inspect real PG16 assessment_judge_cache row
        async with factory() as db:
            row = (
                await db.execute(
                    select(AssessmentJudgeCache).where(AssessmentJudgeCache.workspace_id == ws_id)
                )
            ).scalar_one()
            pg_hit_count = int(row.hit_count)
            pg_cache_key = str(row.cache_key)
            pg_rubric_version = str(row.rubric_version)
            pg_model_fp = str(row.model_fingerprint)

        # Negative cache isolation probes: mutating answer_text or rubric_version MUST miss!
        mutated_answer_miss = (
            await lookup_cached_judgement(
                workspace_id=ws_id,
                question_id=case["question_id"],
                answer_revision_id=6001,
                title=case["title"],
                rubric=case["rubric"],
                text=case["answer_text"] + "（补充修改后的新表述）",
                cfg=judge_cfg,
                language="zh-CN",
                factory=factory,
            )
        ) is None

        mutated_rubric = deepcopy(case["rubric"])
        mutated_rubric["rubric_version"] = mutated_rubric["rubric_version"] + "-v2"
        mutated_rubric_miss = (
            await lookup_cached_judgement(
                workspace_id=ws_id,
                question_id=case["question_id"],
                answer_revision_id=6002,
                title=case["title"],
                rubric=mutated_rubric,
                text=case["answer_text"],
                cfg=judge_cfg,
                language="zh-CN",
                factory=factory,
            )
        ) is None

        total_submissions = 1 + replay_count
        call_reduction_pct = round(((total_submissions - adapter.external_calls) / total_submissions) * 100.0, 2)

        return {
            "isolated_database": temp_name,
            "golden_case_id": case["id"],
            "judge_model": judge_cfg["model"],
            "total_submissions": total_submissions,
            "external_llm_calls_executed": adapter.external_calls,
            "external_call_reduction_pct": call_reduction_pct,
            "replay_count": replay_count,
            "replay_cache_hits": cache_hits,
            "replay_cache_hit_rate": round(cache_hits / max(1, replay_count), 4),
            "exact_score_matches": exact_matches,
            "score_drift_pct": round(((replay_count - exact_matches) / max(1, replay_count)) * 100.0, 2),
            "pg_persisted_hit_count": pg_hit_count,
            "pg_cache_key_sha256": pg_cache_key,
            "pg_rubric_version": pg_rubric_version,
            "pg_model_fingerprint": pg_model_fp,
            "cold_llm_call_ms": cold_ms,
            "cold_llm_usage": adapter.call_usages[0] if adapter.call_usages else {},
            "cold_score": {
                "points": baseline_points,
                "max_points": float(first_res["max_points"]),
                "verdict": baseline_verdict,
                "criterion_scores": baseline_criteria,
            },
            "warm_replay_latency_ms": _stats(replay_latencies_ms),
            "speedup_cold_vs_replay_p50": round(
                cold_ms / max(float(_stats(replay_latencies_ms)["p50"] or 0.01), 0.01), 2
            ),
            "negative_isolation_checks": {
                "mutated_answer_text_missed": mutated_answer_miss,
                "mutated_rubric_version_missed": mutated_rubric_miss,
            },
            "replays": replay_records,
        }
    finally:
        await engine.dispose()
        await _drop_temp_db(base_db_url, temp_name)


async def run_live_benchmark(
    *,
    env_file: Path,
    database_url: str,
    output: Path | None,
) -> dict[str, Any]:
    env_vars = _load_env_file(env_file)
    flash_base_url = env_vars.get("LLM_BASE_URL") or os.environ.get("LLM_BASE_URL") or ""
    flash_api_key = env_vars.get("LLM_API_KEY") or os.environ.get("LLM_API_KEY") or ""
    flash_model = env_vars.get("LLM_MODEL") or "deepseek-v4-flash"

    qwen_base_url = env_vars.get("RSI_JUDGE_BASE_URL") or flash_base_url
    qwen_api_key = env_vars.get("RSI_JUDGE_API_KEY") or flash_api_key
    qwen_model = env_vars.get("RSI_JUDGE_MODEL") or "qwen4-max"

    if not (flash_base_url and flash_api_key):
        raise RuntimeError("Missing LLM_BASE_URL / LLM_API_KEY in secrets env file")
    if not (qwen_base_url and qwen_api_key):
        raise RuntimeError("Missing RSI_JUDGE_BASE_URL / RSI_JUDGE_API_KEY in secrets env file")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required for real PG16 grading cache verification")

    qwen_cfg: dict[str, Any] = {
        "provider": "qwen",
        "base_url": qwen_base_url,
        "api_key": qwen_api_key,
        "model": qwen_model,
        "thinking": None,
        "output_limit": 4096,
    }
    flash_cfg: dict[str, Any] = {
        "provider": "deepseek",
        "base_url": flash_base_url,
        "api_key": flash_api_key,
        "model": flash_model,
        "thinking": "disabled",
        "output_limit": 4096,
    }

    prompt_local_tokens = int(
        DEFAULT_TOKEN_COUNTER.count_messages(
            [{"role": "system", "content": _INTERVIEWBUDDY_SYSTEM_AND_EPOCH_CONTEXT}]
        ).tokens
    )

    async with httpx.AsyncClient(timeout=90.0) as client:
        qwen_res = await _bench_model_prefix_cache(client, label="qwen4max", cfg=qwen_cfg)
        flash_res = await _bench_model_prefix_cache(client, label="ds4flash", cfg=flash_cfg)

    grading_cache_res = await _verify_pg16_grading_cache(
        base_db_url=database_url,
        judge_cfg=qwen_cfg,
        replay_count=5,
    )

    report = {
        "benchmark": "wave7_c10_prefix_cache_live",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "python_version": sys.version.split()[0],
        "synthetic_transport": False,
        "synthetic_sleep_ms": 0,
        "live_real_llm": True,
        "protocol": {
            "turns_per_variant": len(MULTI_TURN_QUESTIONS),
            "warm_turn_indices": [2, 3, 4, 5, 6],
            "system_prompt_chars": len(_INTERVIEWBUDDY_SYSTEM_AND_EPOCH_CONTEXT),
            "system_prompt_local_estimated_tokens": prompt_local_tokens,
            "variants": {
                "stable_prefix": "C7+C3+C9 byte-identical system prompt + append-only chronological multi-turn history; dynamic query at tail",
                "volatile_prefix": "Legacy anti-pattern injecting per-turn timestamp + retrieval nonce at byte 0 of system prompt",
            },
            "models_evaluated": [qwen_model, flash_model],
        },
        "summary": {
            qwen_model: qwen_res["paired_ab_summary"],
            flash_model: flash_res["paired_ab_summary"],
            "pg16_grading_cache": {
                "judge_model": grading_cache_res["judge_model"],
                "total_submissions": grading_cache_res["total_submissions"],
                "external_llm_calls_executed": grading_cache_res["external_llm_calls_executed"],
                "external_call_reduction_pct": grading_cache_res["external_call_reduction_pct"],
                "replay_cache_hit_rate": grading_cache_res["replay_cache_hit_rate"],
                "score_drift_pct": grading_cache_res["score_drift_pct"],
                "pg_persisted_hit_count": grading_cache_res["pg_persisted_hit_count"],
                "cold_llm_call_ms": grading_cache_res["cold_llm_call_ms"],
                "warm_replay_p50_ms": grading_cache_res["warm_replay_latency_ms"]["p50"],
                "speedup_cold_vs_replay_p50": grading_cache_res["speedup_cold_vs_replay_p50"],
                "negative_isolation_passed": all(grading_cache_res["negative_isolation_checks"].values()),
            },
        },
        "models": {
            qwen_model: qwen_res,
            flash_model: flash_res,
        },
        "pg16_grading_cache_verification": grading_cache_res,
    }

    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 7 C10 Real Upstream Prefix Cache + PG16 Grading Cache Benchmark")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_SECRETS_PATH)
    parser.add_argument(
        "--database-url",
        type=str,
        default=os.environ.get("DATABASE_URL") or get_settings().database_url,
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "docs" / "benchmarks" / "c10-prefix-cache-live-20261207.json",
    )
    args = parser.parse_args()
    report = asyncio.run(
        run_live_benchmark(
            env_file=args.env_file,
            database_url=args.database_url,
            output=args.output,
        )
    )
    print(json.dumps({"benchmark": report["benchmark"], "summary": report["summary"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
