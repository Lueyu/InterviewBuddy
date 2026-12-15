"""Industrial Multi-Format Hybrid RAG v2 Benchmark & Dev/Blind-Test Evaluator (A1 + A4 v2).

Evaluates InterviewBuddy's permissive multi-format ingestion (`pdfplumber` + `MarkItDown` + AST) and
pure read-only 4-stage Small-to-Big Hybrid RAG (`Okapi BM25` + `bge-small-zh-v1.5` 512d HNSW
`iterative_scan` + `RRF(k=60)` + `bge-reranker-base` Cross-Encoder + Pre-RAG Query Rewrite):

- Corpus: 160 multi-format documents (>= 1,500 child chunks) across 10 engineering & industry domains
  (`.pdf`, `.pptx` with speaker notes, `.docx`, `.xlsx`, `.csv`, `.html`, `.ipynb`, `.py`, `.sql`, `.md`),
  plus foreign-workspace trap documents (`foreign_workspace_leak_count == 0`).
- Zero self-referential InterviewBuddy `KNOWN_ISSUES` word lists or manual `_CONCEPT_AXES`.
- Strict split hygiene:
  1. `dev_split` (40 queries: 32 positive + 8 OOD) calibrates `(tau_answerable, tau_keep)`.
  2. `blind_test_split` (100 queries across 6 strata, SHA-256 locked) is evaluated in a single pass
     across 5 ablation stages under `block_outbound_network()`.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import statistics
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from docx import Document
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
import xlsxwriter

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from acceptance.library_quality import (  # noqa: E402
    _drop_isolated_db,
    _prepare_isolated_db,
    _scrub_provider_env,
    block_outbound_network,
)
from app.ai import rag as rag_mod  # noqa: E402
from app.ai.rag import retrieve_knowledge_v2  # noqa: E402
from app.ai.rag.knowledge_indexer import (  # noqa: E402
    build_small_to_big_chunks,
    ingest_knowledge_document_bytes,
    reindex_knowledge_document,
)
from app.ai.rag.providers import (  # noqa: E402
    get_embedding_provider,
    get_rerank_provider,
    reset_default_rag_providers,
    using_rag_providers,
)
from app.models import KnowledgeDocument, KnowledgeParentChunk, SearchChunk, Workspace  # noqa: E402
from app.platform.documents.markdown import parse_knowledge_bytes_in_process  # noqa: E402
from app.platform.documents.policy import KNOWLEDGE_POLICY  # noqa: E402


class _UnavailableReranker:
    model_id = "unavailable-rerank-probe"

    def rerank_sync(self, query: str, documents: list[str]) -> list[float]:
        raise RuntimeError("rerank_unavailable_probe")

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        raise RuntimeError("rerank_unavailable_probe")


class _UnavailableEmbedder:
    model_id = "unavailable-embed-probe"
    dim = 512

    def embed_documents_sync(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("dense_unavailable_probe")

    def embed_query_sync(self, text: str) -> list[float]:
        raise RuntimeError("dense_unavailable_probe")

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("dense_unavailable_probe")

    async def embed_query(self, text: str) -> list[float]:
        raise RuntimeError("dense_unavailable_probe")


def _make_pdf_bytes(title: str, sections: list[tuple[str, list[str]]]) -> bytes:
    """Generate a valid multi-page ASCII/Latin technical PDF with 20pt H1, 14pt H2, and 10pt body."""
    writer = PdfWriter()
    for sec_idx, (sec_heading, paragraphs) in enumerate(sections):
        page = writer.add_blank_page(width=595, height=842)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
        )
        ops: list[str] = []
        y = 790
        if sec_idx == 0:
            safe_t = title.encode("ascii", "ignore").decode("ascii")[:75]
            ops.append(f"BT /F1 20 Tf 45 {y} Td ({safe_t}) Tj ET")
            y -= 34
        safe_h = sec_heading.encode("ascii", "ignore").decode("ascii")[:80]
        ops.append(f"BT /F1 14 Tf 45 {y} Td ({safe_h}) Tj ET")
        y -= 24
        for para in paragraphs:
            clean_ascii = para.encode("ascii", "ignore").decode("ascii").replace("(", "[").replace(")", "]")
            for off in range(0, len(clean_ascii), 82):
                line_slice = clean_ascii[off : off + 82]
                if y < 60:
                    break
                ops.append(f"BT /F1 10 Tf 45 {y} Td ({line_slice}) Tj ET")
                y -= 15
            y -= 8
        stream = DecodedStreamObject()
        stream.set_data("\n".join(ops).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_pptx_bytes(deck_title: str, slides_spec: list[dict[str, Any]]) -> bytes:
    prs = Presentation()
    for sp in slides_spec:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = f"{deck_title} - {sp['title']}"
        slide.placeholders[1].text = sp["bullets"]
        if sp.get("table"):
            rows = sp["table"]
            tbl_shape = slide.shapes.add_table(len(rows), len(rows[0]), Inches(0.8), Inches(3.8), Inches(8.0), Inches(1.8))
            tbl = tbl_shape.table
            for r_i, row in enumerate(rows):
                for c_i, val in enumerate(row):
                    tbl.cell(r_i, c_i).text = str(val)
        if sp.get("notes"):
            slide.notes_slide.notes_text_frame.text = sp["notes"]
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _make_docx_bytes(title: str, sections: list[tuple[str, str]], table_rows: list[list[str]] | None = None) -> bytes:
    doc = Document()
    doc.add_heading(title, level=1)
    for h2, body in sections:
        doc.add_heading(h2, level=2)
        for p in body.split("\n\n"):
            if p.strip():
                doc.add_paragraph(p.strip())
    if table_rows:
        tbl = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_i, r in enumerate(table_rows):
            for c_i, val in enumerate(r):
                tbl.cell(r_i, c_i).text = val
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_xlsx_bytes(sheet_name: str, rows: list[list[Any]]) -> bytes:
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    ws = wb.add_worksheet(sheet_name[:31])
    for r_i, row in enumerate(rows):
        ws.write_row(r_i, 0, row)
    wb.close()
    return buf.getvalue()


def _pad_technical_sections(domain_label: str, core_sections: list[tuple[str, str]], doc_seq: int) -> str:
    """Produce realistic multi-section technical prose (~4,600 chars -> ~13-16 child chunks per doc)."""
    parts = [f"# {domain_label}"]
    for h2, body in core_sections:
        parts.append(f"## {h2}\n\n{body}")
    # Add operational runbook appendix sections (>420 chars each so Small-to-Big creates 2 overlapping child chunks per section)
    for step_no in range(1, 7):
        parts.append(
            f"## 运维核查附录 {doc_seq}.{step_no}\n\n"
            f"在变更窗口第 {step_no} 阶段，值班工程师需要采集基线吞吐量、P99 尾延迟直方图、文件描述符水位、"
            f"后台刷盘队列深度以及节点间时钟偏移告警指标，保留至少 30 分钟灰度观察窗口确认关键业务指标平稳无毛刺，"
            f"并在金丝雀副本验证通过后再按批次滚动放量至全量生产集群（批次编号 RUNBOOK-{doc_seq:03d}-S{step_no}）。\n\n"
            f"回滚与熔断预案 {doc_seq}.{step_no}：若灰度批次错误率连续两个采样周期高于 0.25% 或下游连接池等待队列超过阈值，"
            f"发布控制器自动冻结后续批次并将流量权重切回上一稳定版本镜像，同时导出火焰图、连接池水位趋势与慢查询快照归档复盘。\n\n"
            f"容量复核清单 {doc_seq}.{step_no}：上线满 24 小时后核对冷热对象存储分层比例、对象生命周期过期规则与跨可用区复制延迟，"
            f"确认备份恢复演练 RPO 与 RTO 均满足生产服务等级目标并签字结项。"
        )
    return "\n\n".join(parts)


def build_benchmark_corpus_and_splits() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministically construct 160 multi-format documents + 40 dev queries + 100 blind_test queries."""
    docs: list[dict[str, Any]] = []

    # --- Core Anchor Multi-Format Documents (真实 PDF / PPTX / DOCX / XLSX / CSV / HTML / IPYNB / PY / SQL / MD) ---
    core_specs: list[dict[str, Any]] = [
        {
            "key": "doc_pg_hnsw_iter",
            "file_name": "pgvector_hnsw_filtering.docx",
            "raw_bytes": _make_docx_bytes(
                "PostgreSQL pgvector HNSW 多租户检索生产指南",
                [
                    (
                        "为什么不建议在高选择率过滤条件下直接使用默认 HNSW",
                        "当多租户查询同时携带 WHERE workspace_id = ? 过滤条件且当前租户分块仅占全表 0.2% 时，"
                        "强烈不建议直接使用未开启迭代扫描的默认 HNSW 索引。原因是 pgvector 默认先在图上按固定 ef_search 搜索近邻，"
                        "再执行后过滤（Post-filtering），极易把非本租户节点剔光导致返回条数不足甚至零召回。"
                        "生产环境必须在事务内执行 SET LOCAL hnsw.iterative_scan = 'relaxed_order' 并配合 ef_search = 80。\n\n"
                        + ("生产压测表明开启 relaxed_order 后小租户 Top-10 召回率从 31% 恢复至 98.4%。" * 8),
                    ),
                    (
                        "HNSW 共享内存容量估算",
                        "512 维 float32 向量原始载荷为 2048 字节，计入 m=16 多层图邻接边开销后单条约占 2.9 KB，"
                        "每百万分块索引常驻内存约需 3.1 GB maintenance_work_mem 与 shared_buffers。\n\n"
                        + ("构建索引阶段若 maintenance_work_mem 小于索引体积会退化为磁盘换页导致耗时激增十倍。" * 8),
                    ),
                ],
                table_rows=[
                    ["参数名", "推荐值", "核心作用"],
                    ["hnsw.iterative_scan", "relaxed_order", "按需继续扩展图遍历直至凑够过滤后 Top-K"],
                    ["hnsw.ef_search", "80", "单轮候选优先队列宽度"],
                ],
            ),
        },
        {
            "key": "doc_pg_hnsw_affirmative_distractor",
            "file_name": "unfiltered_ann_hnsw.md",
            "raw_bytes": _pad_technical_sections(
                "全表无过滤向量近似检索选型说明",
                [
                    (
                        "为什么建议在全表无过滤场景优先采用默认 HNSW",
                        "当推荐系统执行不带任何 WHERE 子句的全库百万级向量最近邻召回时，强烈建议直接采用默认 HNSW（m=16, ef_construction=64），"
                        "无需开启迭代扫描即可在 1.8ms 内取得 99% 召回率。",
                    )
                ],
                2,
            ).encode("utf-8"),
        },
        {
            "key": "doc_pg_xid_wraparound",
            "file_name": "pg_mvcc_xid_freeze.md",
            "raw_bytes": _pad_technical_sections(
                "PostgreSQL MVCC 事务 ID 回卷防护手册",
                [
                    (
                        "autovacuum_freeze_max_age 与冻结炸弹预防",
                        "PostgreSQL 使用 32 位事务号（约 21 亿可见窗口）。当表年龄逼近 autovacuum_freeze_max_age（默认 2 亿）时，"
                        "后台强制触发反回卷全表扫描冻结旧元组 xmin；若积压至剩余不足 300 万事务，数据库将拒绝一切写入进入只读保护态。"
                        "生产大表应调低 autovacuum_vacuum_cost_delay 至 2ms 并监控 age(relfrozenxid)。",
                    )
                ],
                3,
            ).encode("utf-8"),
        },
        {
            "key": "doc_raft_prevote",
            "file_name": "raft_consensus_prevote.pdf",
            "raw_bytes": _make_pdf_bytes(
                "Raft Consensus Production Hardening Guide",
                [
                    (
                        "PreVote Protocol Preventing Disrupted Leaders",
                        [
                            "When a partitioned follower cannot reach the cluster, naive Raft increments currentTerm repeatedly.",
                            "Upon network healing, its inflated term forces the healthy Leader to step down unnecessarily.",
                            "Enabling PreVote requires a candidate to confirm a majority has not heard from a valid Leader within electionTimeout before incrementing term.",
                            "ReadIndex linearizable reads bypass Raft log disk writes by confirming leadership via a lightweight heartbeat quorum round.",
                        ]
                        * 4,
                    ),
                    (
                        "Snapshot InstallSnapshot Flow Control",
                        [
                            "Lagging followers behind compacted WAL segments receive chunked state machine snapshots via InstallSnapshot RPC.",
                            "Bounding concurrent snapshot streaming bandwidth to 64MB/s prevents saturating foreground replication NIC queues.",
                        ]
                        * 4,
                    ),
                ],
            ),
        },
        {
            "key": "doc_kafka_rebalance_pptx",
            "file_name": "kafka_consumer_internals.pptx",
            "raw_bytes": _make_pptx_bytes(
                "Kafka 高可用消费与零丢数架构",
                [
                    {
                        "title": "渐进式重平衡 CooperativeStickyAssignor",
                        "bullets": "传统 Eager 重平衡会触发全组 Stop-the-World 暂停消费；CooperativeStickyAssignor 仅回收需迁移的分区。",
                        "notes": "演讲者备注：在生产切换时需采取滚动双分配器过渡（先配 eager+cooperative，再删 eager），单次迁移耗时从 12 秒降至 180 毫秒。",
                        "table": [
                            ["配置项", "推荐生产值", "风险说明"],
                            ["acks", "all", "等待全部 ISR 副本落盘确认"],
                            ["min.insync.replicas", "2", "配合 replication.factor=3 容忍单节点宕机零丢数"],
                            ["max.poll.interval.ms", "300000", "超过该处理耗时将触发消费者被踢出组"],
                        ],
                    },
                    {
                        "title": "为什么不建议将 unclean.leader.election.enable 设为 true",
                        "bullets": "开启非 ISR 脏选举会在原 Leader 掉线时选出落后副本，直接截断已提交消息造成资金账务数据永久丢失。",
                        "notes": "金融核心链路必须强制锁定 unclean.leader.election.enable=false，宁可分区短暂不可写也绝不允许丢账。",
                    },
                ],
            ),
        },
        {
            "key": "doc_kafka_affirmative_distractor",
            "file_name": "kafka_metrics_log_unclean.md",
            "raw_bytes": _pad_technical_sections(
                "非核心埋点日志集群可用性优先策略",
                [
                    (
                        "为什么建议在纯边缘点击流日志集群允许脏选举",
                        "对于允许千分之五抽样误差的客户端埋点日志管道，建议优先保障写入高可用而非严格零丢数。",
                    )
                ],
                6,
            ).encode("utf-8"),
        },
        {
            "key": "doc_redis_cluster_stampede",
            "file_name": "redis_cluster_high_concurrency.md",
            "raw_bytes": _pad_technical_sections(
                "Redis Cluster 分片路由与热点缓存击穿治理",
                [
                    (
                        "16384 哈希槽与 Hash Tag 跨键事务约束",
                        "Redis Cluster 通过 CRC16(key) mod 16384 将键空间映射至固定哈希槽。多键 Lua 脚本或 MGET 必须使用花括号 {user_42} Hash Tag 强制落入同一分片，否则返回 CROSSSLOT 报错。",
                    ),
                    (
                        "为什么不建议在热点大 Key 失效瞬间直接回源数据库",
                        "超高频热点 Key 过期瞬间若放任数千并发协程同时穿透回源查询 PostgreSQL，会瞬间打满数据库连接池引发雪崩。"
                        "应采用进程内 Singleflight 合并并发请求 + 逻辑过期异步后台刷新（Logical Expiration）双保险。",
                    ),
                ],
                7,
            ).encode("utf-8"),
        },
        {
            "key": "doc_vllm_kv_cache",
            "file_name": "vllm_paged_attention_notebook.ipynb",
            "raw_bytes": json.dumps(
                {
                    "cells": [
                        {
                            "cell_type": "markdown",
                            "metadata": {},
                            "source": [
                                "# vLLM PagedAttention 与连续批处理显存管理\n\n",
                                "传统静态连续显存预分配会产生高达 60% 的内外部显存碎片。PagedAttention 按固定 16-token 物理 KV Block 非连续映射逻辑块，"
                                "将 KV-Cache 碎片率压低至 4% 以内，并支持 Prefix Caching 跨请求零拷贝共享系统提示词块。\n\n"
                                + ("当显存水位触及 gpu_memory_utilization=0.90 阈值时调度器优先执行 Swapping 或 Recomputation 抢占。" * 8),
                            ],
                        },
                        {
                            "cell_type": "code",
                            "execution_count": 1,
                            "metadata": {},
                            "outputs": [],
                            "source": [
                                "def estimate_kv_cache_bytes_per_token(num_layers: int, num_kv_heads: int, head_dim: int, dtype_bytes: int = 2) -> int:\n",
                                "    # Factor 2 accounts for both Key and Value tensors\n",
                                "    return 2 * num_layers * num_kv_heads * head_dim * dtype_bytes\n",
                            ],
                        },
                    ],
                    "metadata": {},
                    "nbformat": 4,
                    "nbformat_minor": 5,
                },
                ensure_ascii=False,
            ).encode("utf-8"),
        },
        {
            "key": "doc_k8s_probes_pdb",
            "file_name": "kubernetes_zero_downtime_rollout.docx",
            "raw_bytes": _make_docx_bytes(
                "Kubernetes 零停机滚动发布与探针陷阱排查",
                [
                    (
                        "为什么不建议在 livenessProbe 中检查下游数据库连通性",
                        "绝不建议在存活探针（livenessProbe）里探测下游 PostgreSQL 或外部 RPC 健康度！"
                        "一旦数据库发生 3 秒瞬时抖动，kubelet 会批量杀掉并重启所有无辜应用 Pod，造成级联重启风暴；"
                        "外部依赖熔断摘流只能放在就绪探针（readinessProbe）中将实例临时从 Endpoints 摘除。\n\n"
                        + ("配合 preStop sleep 5 秒钩子可消除 kube-proxy/Cilium 端点传播异步窗口期的 502 连接重置。" * 8),
                    ),
                    (
                        "PodDisruptionBudget 节点维护预算",
                        "配置 minAvailable: 80% 或 maxUnavailable: 1 可防止集群缩容驱逐（kubectl drain）一次性清空全部在线副本。",
                    ),
                ],
            ),
        },
        {
            "key": "doc_k8s_affirmative_distractor",
            "file_name": "k8s_readiness_dependency_check.md",
            "raw_bytes": _pad_technical_sections(
                "Kubernetes 就绪探针流量摘除规范",
                [
                    (
                        "为什么建议在 readinessProbe 中校验本地缓存预热完成状态",
                        "应用冷启动加载本地 ONNX 权重期间，建议通过 readinessProbe 返回 503 延迟接入网关流量，避免首包超时。",
                    )
                ],
                10,
            ).encode("utf-8"),
        },
        {
            "key": "doc_python_asyncio_cancel",
            "file_name": "asyncio_structured_concurrency.py",
            "raw_bytes": (
                '"""Python 3.11+ Structured Concurrency & Shielded Cleanup Patterns."""\n\n'
                "import asyncio\n\n"
                "async def run_bounded_task_group(coros: list) -> list:\n"
                '    """Use asyncio.TaskGroup so sibling tasks cancel deterministically on first unhandled exception.\n'
                '    Note: Always catch BaseException/CancelledError only to release OS handles and re-raise CancelledError\n'
                '    so outer timeout deadlines (asyncio.timeout) are never swallowed."""\n'
                "    results = []\n"
                "    async with asyncio.TaskGroup() as tg:\n"
                "        tasks = [tg.create_task(c) for c in coros]\n"
                "    for t in tasks:\n"
                "        results.append(t.result())\n"
                "    return results\n\n"
                "async def offload_cpu_bound_onnx(fn, *args):\n"
                '    """Never run CPU-intensive ONNX or bcrypt hashing directly on the event loop thread;\n'
                '    dispatch via asyncio.to_thread to avoid starving heartbeat and SSE keepalive frames."""\n'
                "    return await asyncio.to_thread(fn, *args)\n"
            ).encode("utf-8"),
        },
        {
            "key": "doc_saas_metrics_xlsx",
            "file_name": "fintech_saas_unit_economics_2026.xlsx",
            "raw_bytes": _make_xlsx_bytes(
                "SaaS_Financial_Benchmarks",
                [
                    ["指标代码", "指标中文名", "健康基准阈值", "核心计算口径说明"],
                    ["NDR", "净金额留存率", ">= 118%", "(期初ARR + 增购Expansion - 缩减Contraction - 流失Churn) / 期初ARR"],
                    ["CAC_PAYBACK", "获客成本回收期", "<= 14 个月", "当季销售市场总费用 / (新增ARR * 毛利率GrossMargin)"],
                    ["BURN_MULTIPLE", "烧钱倍数", "<= 1.5x", "当期净现金消耗 Net Burn / 当期净新增 Net New ARR"],
                    ["RULE_OF_40", "40法则综合得分", ">= 40%", "ARR同比增速百分比 + 自由现金流利润率FCF Margin百分比"],
                ],
            ),
        },
        {
            "key": "doc_slo_burn_rate_csv",
            "file_name": "sre_error_budget_burn_rates.csv",
            "raw_bytes": (
                "告警等级,长窗口,短窗口,燃烧率倍数BurnRate,月度错误预算消耗占比,触发响应动作\n"
                "P0_Page,1h,5m,14.4x,2%,立即电话唤醒值班工程师执行回滚\n"
                "P1_Page,6h,30m,6.0x,5%,工作群高优告警并冻结新版本发布\n"
                "P2_Ticket,3d,6h,1.0x,10%,创建工单纳入下周稳定性迭代修复\n"
            ).encode("utf-8"),
        },
        {
            "key": "doc_prd_experiment_html",
            "file_name": "b2b_ab_experiment_spec.html",
            "raw_bytes": (
                "<html><body>"
                "<h1>B2B 产品增长实验样本量与护栏规范</h1>"
                "<h2>最小可检测效应 MDE 与样本量公式</h2>"
                "<p>在双侧显著性水平 alpha=0.05、统计功效 power=0.80 下，切忌在样本未达标前提前偷看 p 值（Peeking Problem）关停实验，否则假阳性率会从 5% 膨胀至 26% 以上。</p>"
                "<table>"
                "<tr><th>实验类型</th><th>最小运行周期</th><th>核心护栏指标 Guardrail</th></tr>"
                "<tr><td>注册漏斗改版</td><td>至少 14 天覆盖两个完整周中周末周期</td><td>首日激活率与接口报错率不得劣化超过 0.3%</td></tr>"
                "<tr><td>定价页套餐实验</td><td>至少 28 天覆盖月度结算周期</td><td>净客单价与7日退款率</td></tr>"
                "</table>"
                "</body></html>"
            ).encode("utf-8"),
        },
        {
            "key": "doc_ledger_idempotency_md",
            "file_name": "double_entry_ledger_outbox.md",
            "raw_bytes": _pad_technical_sections(
                "分布式账务双录记账与事务性 Outbox 幂等规范",
                [
                    (
                        "为什么不建议先发 MQ 消息再提交本地数据库事务",
                        "绝不建议在本地数据库事务 COMMIT 之前直接向消息队列发送扣款成功事件：一旦网络超时触发事务回滚，下游已消费的不可逆清结算指令将产生幽灵长款。"
                        "正确做法是在同一本地 ACID 事务内同时写入业务账本流水与 outbox_events 表（以 idempotency_key 建唯一约束），由后台 Relay 进程异步投递。",
                    ),
                    (
                        "悲观锁排序防死锁约定",
                        "跨账户转账同时锁定两个账户余额行时，必须严格按 account_id 升序执行 SELECT ... FOR NO KEY UPDATE，消除环形等待死锁。",
                    ),
                ],
                15,
            ).encode("utf-8"),
        },
        {
            "key": "doc_otel_w3c_baggage",
            "file_name": "otel_distributed_tracing_guide.md",
            "raw_bytes": _pad_technical_sections(
                "OpenTelemetry W3C TraceContext 与采样治理手册",
                [
                    (
                        "Tail-based 尾部采样与头部采样权衡",
                        "头部采样（Head Sampling）在入口网关按固定 1% 概率决定是否记录整条链路，开销极低但会漏掉偶发的慢请求与 500 异常链路；"
                        "尾部采样（Tail Sampling）在 Collector 内存缓冲完整 trace_id 分片 10 秒后，100% 保留含 error=true 或延迟超过 2 秒的异常链路。",
                    ),
                    (
                        "为什么不建议把高基数 user_id 写入 Prometheus Label",
                        "将百万级唯一 user_id 或 request_id 放进 Prometheus 指标标签会引发时间序列基数爆炸（Cardinality Explosion），撑爆 TSDB 内存索引；高基数属性应只写入 Trace Span Attributes 或结构化日志。",
                    ),
                ],
                16,
            ).encode("utf-8"),
        },
    ]
    docs.extend(core_specs)

    # --- Expand realistic background multi-format technical & business library to 160 documents (>= 1,600 child chunks) ---
    domains = [
        ("PostgreSQL B-Tree 与 WAL 检查点调优", "checkpoint_completion_target=0.9 平滑脏页刷盘尖峰，配合 wal_compression=zstd 降低全页写放大。"),
        ("Linux epoll 与 TCP 半连接队列排障", "net.core.somaxconn 与 tcp_max_syn_backlog 协同调优防止突发建连触发 SYN Cookie 降级或丢包。"),
        ("gRPC HTTP2 多路复用流控与连接池", "单条 HTTP/2 连接在丢包率高于 1% 时受 TCP 队头阻塞影响，高吞吐微服务间宜配置 4 至 8 条子连接池。"),
        ("ClickHouse MergeTree 列式存储分区裁剪", "ORDER BY 排序键应按低基数过滤列到高基数时间列排列，单次批量写入不少于 10000 行避免 Too many parts。"),
        ("Elasticsearch 倒排段合并与冻热分层", "Force Merge 仅对不再写入的只读历史归档索引执行，减少 Lucene Segment 数量降低词典 FST 常驻内存。"),
        ("Go GMP 调度器与 GC 三色标记写屏障", "GOGC 与 GOMEMLIMIT 软内存上限配合避免容器内存贴近 cgroup OOM 阈值时未及时触发并发回收。"),
        ("Rust 所有权生命周期与无锁环形缓冲", "Crossbeam Epoch-Based Reclamation 在无全局停顿前提下安全延迟回收无锁并发数据结构旧节点。"),
        ("TLS 1.3 零往返握手与重放攻击防护", "0-RTT Early Data 虽省去一次 RTT，但因不具备前向防重放保证，严禁用于非幂等扣款或状态变更 POST 请求。"),
        ("S3 分片上传与纠删码跨可用区持久性", "Multipart Upload 单分片建议 16MB 至 64MB，配合 ETag MD5 校验与生命周期规则自动清理孤儿未完成分片。"),
        ("供应链库存安全水位与报童模型优化", "安全库存 SS = Z * sigma_LT，结合需求波动标准差与供应商提前期方差平衡缺货损失与呆滞资金占用。"),
    ]

    idx_counter = len(docs) + 1
    while len(docs) < 160:
        dom_idx = (idx_counter - 1) % len(domains)
        dom_title, dom_fact = domains[dom_idx]
        variant = idx_counter
        mod = idx_counter % 6
        doc_key = f"bg_doc_{variant:03d}"
        full_title = f"{dom_title} · 专题分册 #{variant:03d}"
        rich_body = _pad_technical_sections(
            full_title,
            [
                (
                    f"核心机制详解（分册 {variant:03d}）",
                    f"{dom_fact} 在集群规模扩展至 {variant * 4} 节点时，需重点核验跨机架带宽收敛比、重试退避抖动系数（Full Jitter）与幂等令牌有效期。",
                ),
                (
                    f"容量压测基线（分册 {variant:03d}）",
                    f"压测编号 BENCH-{variant:03d} 记录：稳态 QPS 维持在 {variant * 150} 时，CPU 利用率 58%，P99 响应时间 {12 + (variant % 19)}ms。",
                ),
            ],
            variant,
        )
        if mod == 0:
            raw = _make_docx_bytes(full_title, [(f"架构规范 {variant}", rich_body)])
            fname = f"spec_{variant:03d}.docx"
        elif mod == 1:
            raw = _make_pptx_bytes(
                full_title,
                [
                    {"title": "关键指标与容灾策略", "bullets": rich_body[:600], "notes": rich_body[600:1800]},
                    {"title": "巡检清单与回滚预案", "bullets": rich_body[1800:]},
                ],
            )
            fname = f"deck_{variant:03d}.pptx"
        elif mod == 2:
            raw = _make_pdf_bytes(
                f"System Architecture Spec {variant:03d}",
                [
                    (
                        f"Production Tuning Guide {variant:03d} Part {p_no}",
                        [
                            f"Cluster scale {variant * 4} nodes steady QPS {variant * 150} with Full Jitter backoff BENCH-{variant:03d}.",
                            "Ensure idempotency tokens and connection pool health checks are active across AZs.",
                            "Monitor p99 tail latency histograms, WAL replication lag, and circuit breaker trip rates during canary rollout.",
                        ]
                        * 5,
                    )
                    for p_no in (1, 2, 3)
                ],
            )
            fname = f"whitepaper_{variant:03d}.pdf"
        elif mod == 3:
            raw = _make_xlsx_bytes(
                f"Metrics_{variant:03d}",
                [
                    ["Component", "Metric_Code", "Baseline", "Notes"],
                    [full_title, f"BENCH-{variant:03d}", f"{variant * 150} QPS", rich_body[:900]],
                    ["TailLatency", f"LAT-{variant:03d}", f"{12 + (variant % 19)}ms", rich_body[900:1900]],
                    ["CanaryGuard", f"GUARD-{variant:03d}", "0.25% err", rich_body[1900:2900]],
                ],
            )
            fname = f"capacity_{variant:03d}.xlsx"
        else:
            raw = rich_body.encode("utf-8")
            fname = f"handbook_{variant:03d}.md"

        docs.append({"key": doc_key, "file_name": fname, "raw_bytes": raw})
        idx_counter += 1

    # --- Source-Cluster Holdout: Dedicated DEV-Only Multi-Format Documents (0% overlap with Blind Split!) ---
    dev_cluster_specs: list[dict[str, Any]] = [
        {
            "key": "dev_doc_crdt_lww",
            "file_name": "dev_crdt_state_convergence.md",
            "raw_bytes": _pad_technical_sections(
                "无冲突复制数据类型 CRDT 与离线协同状态收敛规范",
                [
                    (
                        "LWW-Element-Set 与混杂向量时钟冲突消解",
                        "在离线端侧多人协作编辑中，LWW-Element-Set（Last-Write-Wins Element Set）为每个元素维护独立的 add_set 与 remove_set 时间戳集合，"
                        "结合 HLC（Hybrid Logical Clock）消除客户端物理时钟漂移；删除优先偏置（remove wins on tie）可避免已撤回条目在断网重连后幽灵复活。\n\n"
                        "### 状态向量压缩墓碑\n当 tombstones 墓碑记录超过活跃集合 20% 时触发分布式 Epoch GC 安全回收旧删除标记。",
                    ),
                    (
                        "为什么不建议在弱网端侧同步中使用中心化分布式锁",
                        "绝不建议在移动弱网离线编辑链路中依赖中心化分布式悲观锁，一旦客户端断开信号会导致锁租约长期阻塞其他协作者。应改用操作型或状态型 CRDT 无锁合并。",
                    ),
                ],
                101,
            ).encode("utf-8"),
        },
        {
            "key": "dev_doc_duckdb_vectorized",
            "file_name": "dev_duckdb_vectorized_engine.pdf",
            "raw_bytes": _make_pdf_bytes(
                "DuckDB Vectorized Morsel-Driven Execution Guide",
                [
                    (
                        "Vectorized Batching vs Tuple-at-a-Time Volcano",
                        [
                            "DuckDB executes operators on 2048-element fixed DataChunks fitting cleanly inside L1/L2 CPU caches.",
                            "Morsel-driven parallelism dynamically work-steals 100K-row rowgroups across worker threads with zero coordinator bottleneck.",
                            "ZONEMAP min/max pruning skips Parquet row groups before decompressing ZSTD column pages.",
                        ]
                        * 6,
                    ),
                ],
            ),
        },
        {
            "key": "dev_doc_flink_checkpoint",
            "file_name": "dev_flink_chandy_lamport_checkpoint.md",
            "raw_bytes": _pad_technical_sections(
                "Apache Flink 状态检查点与反压障壁机制指南",
                [
                    (
                        "Aligned Checkpoint 对齐停等与 Unaligned 非对齐快照权衡",
                        "标准 Chandy-Lamport 对齐检查点要求双流 Join 算子先阻塞快流等待慢流 Barrier 对齐，高反压场景会造成 Checkpoint 超时。"
                        "开启 Unaligned Checkpoint 后，算子将尚未处理的 In-Flight Buffer 随 Barrier 直接持久化到 RocksDB 状态后端。",
                    ),
                    (
                        "为什么不建议全链路默认无限放大 checkpoint_timeout",
                        "绝不建议用把 checkpoint.timeout 盲目调大到 30 分钟的方式掩盖反压故障，应优先开启 Unaligned Checkpoint 与 Buffer Debloating 动态缩减缓冲字节数。",
                    ),
                ],
                103,
            ).encode("utf-8"),
        },
        {
            "key": "dev_doc_ebpf_xdp_pptx",
            "file_name": "dev_ebpf_xdp_packet_pipeline.pptx",
            "raw_bytes": _make_pptx_bytes(
                "eBPF XDP 内核态零拷贝报文过滤架构",
                [
                    {
                        "title": "XDP_DROP 与 AF_XDP 旁路架构",
                        "bullets": "驱动层 Hook 点先于 sk_buff 分配执行\nXDP_DROP 在 NIC RX Ring 阶段线速丢弃 DDoS SYN Flood 报文\n单核 14.8Mpps 线速转发比 iptables 提升 8 倍",
                        "notes": "演讲者备注（DEV 灰度数据）：我们在网卡 XDP 卸载验证后，将 SYN Flood 防护切换延迟压降到 0.4 毫秒；严禁在 XDP BPF 程序中使用无界循环以防 Verifier 拒绝加载。",
                    },
                    {
                        "title": "BPF Map 热更新与巡检指标",
                        "bullets": "使用 LPM_TRIE CIDR Map 存黑名单 IP 段\nPer-CPU Array Map 消除多核原子锁争用",
                        "notes": "双版本 BPF RingBuf 消费者监控 ringbuf_drops 丢包率必须为 0。",
                    },
                ],
            ),
        },
        {
            "key": "dev_doc_finops_unit_xlsx",
            "file_name": "dev_cloud_finops_benchmarks.xlsx",
            "raw_bytes": _make_xlsx_bytes(
                "FinOps_KPI_Targets",
                [
                    ["指标代码", "指标名称", "健康目标阈值", "计算与治理说明"],
                    ["SP_COV", "Savings Plan 覆盖率", ">= 72%", "按量计费与承诺消费金额之比，避免过度锁定长期算力"],
                    ["IDLE_GPU", "GPU 算力空转率", "<= 8%", "连续 15 分钟 SM 利用率低于 5% 的训练/推理卡占比"],
                    ["EGRESS_RATIO", "跨区公网流出带宽比", "<= 6%", "跨可用区 RPC 压缩与 VPC Endpoint 内网直连节省 Egress"],
                ],
            ),
        },
        {
            "key": "dev_doc_circuit_breaker_csv",
            "file_name": "dev_resilience_circuit_breaker.csv",
            "raw_bytes": (
                "策略状态,滑动窗口类型,失败率阈值,半开探测请求数,冷却等待窗口,触发后行为\n"
                "CLOSED_NORMAL,COUNT_BASED_100,50%,0,0s,放行全部下游调用并持续采样延迟\n"
                "OPEN_TRIPPED,TIME_BASED_30S,50%,0,45s,快速失败抛出 CircuitBreakerOpen 并走降级兜底\n"
                "HALF_OPEN_PROBE,COUNT_BASED_10,40%,5,15s,仅放行 5 个探针流量检验下游恢复\n"
            ).encode("utf-8"),
        },
        {
            "key": "dev_doc_search_rerank_html",
            "file_name": "dev_ecommerce_ltr_experiment.html",
            "raw_bytes": (
                "<html><body>"
                "<h1>电商多路召回与精排灰度实验规范</h1>"
                "<p>使用双塔向量召回搭配 LambdaMART 精排时，严禁直接用在线点击率唯一目标优化排序，否则高曝光标题党商品会挤占长尾新品流量。</p>"
                "<table>"
                "<tr><th>实验层级</th><th>离线评估核心指标</th><th>线上灰度最低时长</th></tr>"
                "<tr><td>双塔向量召回层</td><td>Recall@50 与 OOV 冷启动覆盖率</td><td>至少 7 天全流量轮转</td></tr>"
                "<tr><td>精排 LambdaMART 层</td><td>NDCG@10 与转化成交 GMV 提升</td><td>至少 14 天排除节假日偏置</td></tr>"
                "</table>"
                "</body></html>"
            ).encode("utf-8"),
        },
        {
            "key": "dev_doc_sqlite_wal_py",
            "file_name": "dev_sqlite_wal_tuning.py",
            "raw_bytes": (
                '"""Embedded SQLite WAL Concurrency & Checkpoint Starvation Avoidance."""\n\n'
                "def configure_sqlite_wal(conn) -> None:\n"
                '    """Enable WAL mode with synchronous=NORMAL and wal_autocheckpoint=1000 pages.\n'
                '    Never hold a long-running read snapshot open while writers continuously append,\n'
                '    otherwise WAL file grows unboundedly due to PASSIVE checkpoint starvation."""\n'
                "    conn.execute('PRAGMA journal_mode=WAL')\n"
                "    conn.execute('PRAGMA synchronous=NORMAL')\n"
                "    conn.execute('PRAGMA busy_timeout=5000')\n"
            ).encode("utf-8"),
        },
        {
            "key": "dev_doc_cuda_flashattn_ipynb",
            "file_name": "dev_flashattention_sram_tiling.ipynb",
            "raw_bytes": json.dumps(
                {
                    "cells": [
                        {
                            "cell_type": "markdown",
                            "metadata": {},
                            "source": [
                                "# FlashAttention-2 IO 感知平铺 Softmax 加速原理解析\n\n",
                                "标准自注意力需要把 N×N 注意力分数矩阵完整物化到高延迟 HBM 显存，IO 复杂度高达 O(N^2)。"
                                "FlashAttention 利用分块 Tiling 与 Online Softmax 统计量（running max 与 logsumexp）在高速片上 SRAM 完成融合作业，避免 HBM 往返读写。\n",
                            ],
                        },
                        {
                            "cell_type": "code",
                            "execution_count": 1,
                            "metadata": {},
                            "outputs": [],
                            "source": [
                                "def online_softmax_rescale(m_prev, l_prev, m_curr, p_tile):\n",
                                "    return m_curr, l_prev\n",
                            ],
                        },
                    ],
                    "metadata": {},
                    "nbformat": 4,
                    "nbformat_minor": 5,
                },
                ensure_ascii=False,
            ).encode("utf-8"),
        },
        {
            "key": "dev_doc_cdc_debezium_md",
            "file_name": "dev_debezium_pg_cdc_ops.md",
            "raw_bytes": _pad_technical_sections(
                "Debezium PostgreSQL 逻辑复制槽与 WAL 磁盘保护运维手册",
                [
                    (
                        "max_slot_wal_keep_size 安全封顶与心跳表配置",
                        "当 Debezium CDC 消费者停机数小时且未设置 max_slot_wal_keep_size 上限时，PostgreSQL 复制槽会锁死保留全部未消费 pg_wal 日志段直至打爆根磁盘。\n\n"
                        "同时必须在低变更业务库中配置 heartbeat.interval.ms 与心跳表写入，定期推进 confirmed_flush_lsn 避免复制槽 LSN 停滞。\n\n"
                        "为什么不建议删除心跳表直接关闭逻辑复制保护：在主从切换或长事务窗口下会丢失槽位推进锚点。",
                    ),
                ],
                110,
            ).encode("utf-8"),
        },
        {
            "key": "dev_doc_cdc_affirmative_distractor",
            "file_name": "dev_debezium_snapshot_initial_load.md",
            "raw_bytes": _pad_technical_sections(
                "Debezium 首次全量快照增量切换运维说明",
                [
                    (
                        "为什么建议在大表首次接入时启用 incremental.snapshot.chunk.size",
                        "当几十亿行历史存量表首次建立 Debezium 链路时，建议启用增量分块快照以防水印信号表阻塞在线交易写锁。",
                    ),
                ],
                111,
            ).encode("utf-8"),
        },
    ]
    docs.extend(dev_cluster_specs)

    # --- 40-Query DEV Split (strictly on DEV-ONLY source cluster for unbiased calibration) ---
    dev_queries: list[dict[str, Any]] = [
        {"id": "dev-01", "stratum": "exact_identifier", "query": "LWW-Element-Set Hybrid Logical Clock remove wins on tie", "gold_keys": ["dev_doc_crdt_lww"]},
        {"id": "dev-02", "stratum": "exact_identifier", "query": "DuckDB 2048 DataChunk ZONEMAP min/max Parquet pruning", "gold_keys": ["dev_doc_duckdb_vectorized"]},
        {"id": "dev-03", "stratum": "exact_identifier", "query": "Flink Unaligned Checkpoint In-Flight Buffer Buffer Debloating", "gold_keys": ["dev_doc_flink_checkpoint"]},
        {"id": "dev-04", "stratum": "exact_identifier", "query": "XDP_DROP LPM_TRIE CIDR Map ringbuf_drops 14.8Mpps", "gold_keys": ["dev_doc_ebpf_xdp_pptx"]},
        {"id": "dev-05", "stratum": "exact_identifier", "query": "SQLite PRAGMA journal_mode=WAL wal_autocheckpoint synchronous=NORMAL", "gold_keys": ["dev_doc_sqlite_wal_py"]},
        {"id": "dev-06", "stratum": "exact_identifier", "query": "FlashAttention-2 Online Softmax SRAM Tiling online_softmax_rescale", "gold_keys": ["dev_doc_cuda_flashattn_ipynb"]},
        {"id": "dev-07", "stratum": "exact_identifier", "query": "PostgreSQL Debezium max_slot_wal_keep_size confirmed_flush_lsn", "gold_keys": ["dev_doc_cdc_debezium_md"]},
        {"id": "dev-08", "stratum": "exact_identifier", "query": "incremental.snapshot.chunk.size 存量历史大表增量分块快照", "gold_keys": ["dev_doc_cdc_affirmative_distractor"]},
        {"id": "dev-09", "stratum": "table_and_slide_notes", "query": "FinOps Savings Plan SP_COV 覆盖率健康目标与 IDLE_GPU 上限", "gold_keys": ["dev_doc_finops_unit_xlsx"]},
        {"id": "dev-10", "stratum": "table_and_slide_notes", "query": "熔断器 HALF_OPEN_PROBE 半开状态放行探针数量与失败率阈值", "gold_keys": ["dev_doc_circuit_breaker_csv"]},
        {"id": "dev-11", "stratum": "table_and_slide_notes", "query": "电商 LambdaMART 精排灰度实验最低运行天数与核心指标", "gold_keys": ["dev_doc_search_rerank_html"]},
        {"id": "dev-12", "stratum": "table_and_slide_notes", "query": "eBPF 演讲者备注里提到的 SYN Flood 切换延迟压降多少毫秒", "gold_keys": ["dev_doc_ebpf_xdp_pptx"]},
        {"id": "dev-13", "stratum": "colloquial_bilingual", "query": "多人离线文档同时编辑重新连网之后已删掉的内容怎么防止死灰复燃", "gold_keys": ["dev_doc_crdt_lww"]},
        {"id": "dev-14", "stratum": "colloquial_bilingual", "query": "分析型嵌入式查询引擎为什么把一批数据固定成两千多行塞进缓存算", "gold_keys": ["dev_doc_duckdb_vectorized"]},
        {"id": "dev-15", "stratum": "colloquial_bilingual", "query": "流计算节点发生严重背压时快慢两条流对不上检查点总超时怎么破", "gold_keys": ["dev_doc_flink_checkpoint"]},
        {"id": "dev-16", "stratum": "colloquial_bilingual", "query": "嵌入式单文件库一直有人开着慢读事务不放导致日志文件越涨越大怎么回事", "gold_keys": ["dev_doc_sqlite_wal_py"]},
        {"id": "dev-17", "stratum": "colloquial_bilingual", "query": "大模型计算自注意力怎么避免把平方级矩阵反复写进慢速显存", "gold_keys": ["dev_doc_cuda_flashattn_ipynb"]},
        {"id": "dev-18", "stratum": "colloquial_bilingual", "query": "业务表平时没有数据改动的时候怎么防数据同步槽位把磁盘空间耗光", "gold_keys": ["dev_doc_cdc_debezium_md"]},
        {"id": "dev-19", "stratum": "negation_and_contrast", "query": "为什么不建议在弱网移动端离线协作里使用中心化悲观分布式锁", "gold_keys": ["dev_doc_crdt_lww"]},
        {"id": "dev-20", "stratum": "negation_and_contrast", "query": "为什么不建议全链路把 Flink checkpoint.timeout 盲目调大来掩盖反压", "gold_keys": ["dev_doc_flink_checkpoint"]},
        {"id": "dev-21", "stratum": "negation_and_contrast", "query": "为什么严禁在 XDP 内核 BPF 程序里面写无界循环", "gold_keys": ["dev_doc_ebpf_xdp_pptx"]},
        {"id": "dev-22", "stratum": "negation_and_contrast", "query": "为什么电商排序精排严禁只拿点击率当单一优化目标", "gold_keys": ["dev_doc_search_rerank_html"]},
        {"id": "dev-23", "stratum": "negation_and_contrast", "query": "为什么不建议关掉心跳表直接在低频库跑长期逻辑复制槽", "gold_keys": ["dev_doc_cdc_debezium_md"]},
        {"id": "dev-24", "stratum": "multi_turn_anaphora", "query": "那它的 tombstones 墓碑超过活跃集合百分之多少会触发安全回收？", "prior_turns": [{"role": "user", "content": "讲解 LWW-Element-Set CRDT 离线合并规范"}], "gold_keys": ["dev_doc_crdt_lww"]},
        {"id": "dev-25", "stratum": "multi_turn_anaphora", "query": "那里面跨可用区公网流出带宽比要求控制在百分之多少以下？", "prior_turns": [{"role": "user", "content": "查一下 FinOps_KPI_Targets 云成本表格"}], "gold_keys": ["dev_doc_finops_unit_xlsx"]},
        {"id": "dev-26", "stratum": "multi_turn_anaphora", "query": "那处于 OPEN_TRIPPED 熔断打开后需要冷却等待多少秒再探针试探？", "prior_turns": [{"role": "user", "content": "看看 dev_resilience_circuit_breaker 熔断状态策略表"}], "gold_keys": ["dev_doc_circuit_breaker_csv"]},
        {"id": "dev-27", "stratum": "exact_identifier", "query": "EGRESS_RATIO VPC Endpoint 压缩节省跨区公网费用", "gold_keys": ["dev_doc_finops_unit_xlsx"]},
        {"id": "dev-28", "stratum": "exact_identifier", "query": "BENCH-141 分册稳态压测 QPS 与容量评估", "gold_keys": ["bg_doc_141"]},
        {"id": "dev-29", "stratum": "exact_identifier", "query": "BENCH-142 分册稳态压测 QPS 与核心机制", "gold_keys": ["bg_doc_142"]},
        {"id": "dev-30", "stratum": "exact_identifier", "query": "BENCH-143 分册稳态压测 QPS 与巡检指标", "gold_keys": ["bg_doc_143"]},
        {"id": "dev-31", "stratum": "exact_identifier", "query": "BENCH-144 分册稳态压测 QPS 与容灾策略", "gold_keys": ["bg_doc_144"]},
        {"id": "dev-32", "stratum": "exact_identifier", "query": "BENCH-145 分册稳态压测 QPS 与回滚预案", "gold_keys": ["bg_doc_145"]},
        # 8 Unanswerable OOD queries on dev split
        {"id": "dev-ood-01", "stratum": "unanswerable_ood", "query": "一般纳税人增值税期末留抵退税的进项构成比例怎么计算", "gold_keys": []},
        {"id": "dev-ood-02", "stratum": "unanswerable_ood", "query": "红黑树删除黑色叶子节点后的双黑兄弟左旋修复步骤", "gold_keys": []},
        {"id": "dev-ood-03", "stratum": "unanswerable_ood", "query": "民法典不动产善意取得制度的构成要件有哪些", "gold_keys": []},
        {"id": "dev-ood-04", "stratum": "unanswerable_ood", "query": "CUDA Warp Divergence 线程束分化对共享内存 Bank 冲突的影响", "gold_keys": []},
        {"id": "dev-ood-05", "stratum": "unanswerable_ood", "query": "期权定价 Black-Scholes 模型里的 Gamma 与 Vega 怎么对冲", "gold_keys": []},
        {"id": "dev-ood-06", "stratum": "unanswerable_ood", "query": "正宗川味麻婆豆腐勾三次水淀粉的火候技巧", "gold_keys": []},
        {"id": "dev-ood-07", "stratum": "unanswerable_ood", "query": "Solidity 智能合约 ERC-4337 账户抽象 Bundler 燃料费结算流程", "gold_keys": []},
        {"id": "dev-ood-08", "stratum": "unanswerable_ood", "query": "伤寒论少阳病小柴胡汤加减方证鉴别要点", "gold_keys": []},
    ]

    # --- 100-Query BLIND TEST Split (evaluated once after locking dev thresholds) ---
    blind_queries: list[dict[str, Any]] = [
        # 1. Exact Identifier (20)
        {"id": "bt-ex-01", "stratum": "exact_identifier", "query": "SET LOCAL hnsw.iterative_scan = 'relaxed_order' 与 ef_search 配合用法", "gold_keys": ["doc_pg_hnsw_iter"]},
        {"id": "bt-ex-02", "stratum": "exact_identifier", "query": "age(relfrozenxid) 监控与 autovacuum_vacuum_cost_delay 调优值", "gold_keys": ["doc_pg_xid_wraparound"]},
        {"id": "bt-ex-03", "stratum": "exact_identifier", "query": "Raft ReadIndex 线性一致读如何省去磁盘日志写入", "gold_keys": ["doc_raft_prevote"]},
        {"id": "bt-ex-04", "stratum": "exact_identifier", "query": "Raft InstallSnapshot RPC 并发流控带宽上限设置", "gold_keys": ["doc_raft_prevote"]},
        {"id": "bt-ex-05", "stratum": "exact_identifier", "query": "Kafka min.insync.replicas=2 与 acks=all 零丢数配置", "gold_keys": ["doc_kafka_rebalance_pptx"]},
        {"id": "bt-ex-06", "stratum": "exact_identifier", "query": "Kafka max.poll.interval.ms 超时踢出消费组机制", "gold_keys": ["doc_kafka_rebalance_pptx"]},
        {"id": "bt-ex-07", "stratum": "exact_identifier", "query": "Redis Singleflight 与 Logical Expiration 逻辑过期防击穿", "gold_keys": ["doc_redis_cluster_stampede"]},
        {"id": "bt-ex-08", "stratum": "exact_identifier", "query": "estimate_kv_cache_bytes_per_token 显存字节计算函数", "gold_keys": ["doc_vllm_kv_cache"]},
        {"id": "bt-ex-09", "stratum": "exact_identifier", "query": "vLLM gpu_memory_utilization=0.90 抢占 Swapping 机制", "gold_keys": ["doc_vllm_kv_cache"]},
        {"id": "bt-ex-10", "stratum": "exact_identifier", "query": "Kubernetes preStop sleep 5 秒消除滚动升级 502 原理", "gold_keys": ["doc_k8s_probes_pdb"]},
        {"id": "bt-ex-11", "stratum": "exact_identifier", "query": "offload_cpu_bound_onnx 为什么要用 asyncio.to_thread", "gold_keys": ["doc_python_asyncio_cancel"]},
        {"id": "bt-ex-12", "stratum": "exact_identifier", "query": "outbox_events idempotency_key 唯一约束与 Relay 投递", "gold_keys": ["doc_ledger_idempotency_md"]},
        {"id": "bt-ex-13", "stratum": "exact_identifier", "query": "SELECT FOR NO KEY UPDATE 按 account_id 升序加锁防死锁", "gold_keys": ["doc_ledger_idempotency_md"]},
        {"id": "bt-ex-14", "stratum": "exact_identifier", "query": "BENCH-018 压测编号稳态 QPS 与响应延迟", "gold_keys": ["bg_doc_018"]},
        {"id": "bt-ex-15", "stratum": "exact_identifier", "query": "BENCH-033 压测编号稳态 QPS 与容量评估", "gold_keys": ["bg_doc_033"]},
        {"id": "bt-ex-16", "stratum": "exact_identifier", "query": "BENCH-062 压测编号稳态 QPS 与架构规范", "gold_keys": ["bg_doc_062"]},
        {"id": "bt-ex-17", "stratum": "exact_identifier", "query": "BENCH-091 压测编号稳态 QPS 与集群规模", "gold_keys": ["bg_doc_091"]},
        {"id": "bt-ex-18", "stratum": "exact_identifier", "query": "BENCH-114 压测编号稳态 QPS 与巡检指标", "gold_keys": ["bg_doc_114"]},
        {"id": "bt-ex-19", "stratum": "exact_identifier", "query": "BENCH-136 压测编号稳态 QPS 与退避抖动", "gold_keys": ["bg_doc_136"]},
        {"id": "bt-ex-20", "stratum": "exact_identifier", "query": "BENCH-152 压测编号稳态 QPS 与跨机架带宽", "gold_keys": ["bg_doc_152"]},

        # 2. Colloquial & Bilingual Paraphrases (20)
        {"id": "bt-col-01", "stratum": "colloquial_bilingual", "query": "多租户向量检索加了权限过滤后为什么经常凑不够前十条结果", "gold_keys": ["doc_pg_hnsw_iter"]},
        {"id": "bt-col-02", "stratum": "colloquial_bilingual", "query": "建百万级向量索引的时候内存给小了为什么会慢十倍", "gold_keys": ["doc_pg_hnsw_iter"]},
        {"id": "bt-col-03", "stratum": "colloquial_bilingual", "query": "老旧历史行一直没做冻结清理导致整个库被锁成只读怎么预防", "gold_keys": ["doc_pg_xid_wraparound"]},
        {"id": "bt-col-04", "stratum": "colloquial_bilingual", "query": "how does Raft serve linearizable reads without appending a log entry to disk", "gold_keys": ["doc_raft_prevote"]},
        {"id": "bt-col-05", "stratum": "colloquial_bilingual", "query": "给落后太多的从节点传全量快照时怎么避免把网卡打满影响正常复制", "gold_keys": ["doc_raft_prevote"]},
        {"id": "bt-col-06", "stratum": "colloquial_bilingual", "query": "消费组扩容加机器时怎么避免所有消费者全部停下来干等重分配", "gold_keys": ["doc_kafka_rebalance_pptx"]},
        {"id": "bt-col-07", "stratum": "colloquial_bilingual", "query": "在分片缓存集群里一次查好几个不同用户的键为什么报错跨槽", "gold_keys": ["doc_redis_cluster_stampede"]},
        {"id": "bt-col-08", "stratum": "colloquial_bilingual", "query": "不同对话都带着同一大段系统提示词怎么在显存里零拷贝共用前缀", "gold_keys": ["doc_vllm_kv_cache"]},
        {"id": "bt-col-09", "stratum": "colloquial_bilingual", "query": "发版滚动替换容器的时候网关偶尔报 502 连接被重置怎么优雅等待摘流", "gold_keys": ["doc_k8s_probes_pdb"]},
        {"id": "bt-col-10", "stratum": "colloquial_bilingual", "query": "运维腾空宿主机做内核升级时怎么保证线上服务至少留八成实例活着", "gold_keys": ["doc_k8s_probes_pdb"]},
        {"id": "bt-col-11", "stratum": "colloquial_bilingual", "query": "在异步事件循环里直接跑重度 CPU 推理为什么会把心跳流卡死", "gold_keys": ["doc_python_asyncio_cancel"]},
        {"id": "bt-col-12", "stratum": "colloquial_bilingual", "query": "捕获协程取消异常做清理时如果忘了重新抛出取消信号会引发什么坑", "gold_keys": ["doc_python_asyncio_cancel"]},
        {"id": "bt-col-13", "stratum": "colloquial_bilingual", "query": "企业服务软件怎么衡量老客户续费增购能不能跑赢流失缩减", "gold_keys": ["doc_saas_metrics_xlsx"]},
        {"id": "bt-col-14", "stratum": "colloquial_bilingual", "query": "花出去的市场销售获客投入大概多少个月靠毛利赚回来算健康", "gold_keys": ["doc_saas_metrics_xlsx"]},
        {"id": "bt-col-15", "stratum": "colloquial_bilingual", "query": "线上故障消耗错误预算太快什么时候该半夜打电话叫醒值班何时只建工单", "gold_keys": ["doc_slo_burn_rate_csv"]},
        {"id": "bt-col-16", "stratum": "colloquial_bilingual", "query": "为什么网关按固定百分之一概率抽样抓不到偶发的慢接口故障", "gold_keys": ["doc_otel_w3c_baggage"]},
        {"id": "bt-col-17", "stratum": "colloquial_bilingual", "query": "两个账户互相给对方转账同时锁行怎么立规矩才永远不会死锁", "gold_keys": ["doc_ledger_idempotency_md"]},
        {"id": "bt-col-18", "stratum": "colloquial_bilingual", "query": "how to prevent zombie duplicate payouts when message broker publish races with DB rollback", "gold_keys": ["doc_ledger_idempotency_md"]},
        {"id": "bt-col-19", "stratum": "colloquial_bilingual", "query": "大对象分片上传中途失败留下一堆残余碎片怎么自动清掉省存储费", "gold_keys": ["bg_doc_019", "bg_doc_029", "bg_doc_039", "bg_doc_049", "bg_doc_059"]},
        {"id": "bt-col-20", "stratum": "colloquial_bilingual", "query": "安全库存公式里怎么同时考虑需求波动和供应商交货期不稳定", "gold_keys": ["bg_doc_020", "bg_doc_030", "bg_doc_040", "bg_doc_050", "bg_doc_060"]},

        # 3. Negation & Condition Contrast (15 — paired with affirmative distractors in corpus!)
        {"id": "bt-neg-01", "stratum": "negation_and_contrast", "query": "为什么在多租户小占比过滤查询下不建议直接依赖默认 HNSW", "gold_keys": ["doc_pg_hnsw_iter"]},
        {"id": "bt-neg-02", "stratum": "negation_and_contrast", "query": "在没有任何 WHERE 过滤的全库近邻搜索下为什么建议直接采用默认 HNSW", "gold_keys": ["doc_pg_hnsw_affirmative_distractor"]},
        {"id": "bt-neg-03", "stratum": "negation_and_contrast", "query": "金融账务集群为什么绝不允许开启 unclean.leader.election.enable 脏选举", "gold_keys": ["doc_kafka_rebalance_pptx"]},
        {"id": "bt-neg-04", "stratum": "negation_and_contrast", "query": "纯边缘抽样埋点点击流日志为什么建议优先保证写入可用容忍少量误差", "gold_keys": ["doc_kafka_affirmative_distractor"]},
        {"id": "bt-neg-05", "stratum": "negation_and_contrast", "query": "为什么严禁在 livenessProbe 存活探针中探测下游 PostgreSQL 健康状态", "gold_keys": ["doc_k8s_probes_pdb"]},
        {"id": "bt-neg-06", "stratum": "negation_and_contrast", "query": "为什么建议在 readinessProbe 就绪探针中等待本地模型冷启动预热完成", "gold_keys": ["doc_k8s_affirmative_distractor"]},
        {"id": "bt-neg-07", "stratum": "negation_and_contrast", "query": "为什么不建议在热点缓存失效瞬间放任并发请求直接穿透查数据库", "gold_keys": ["doc_redis_cluster_stampede"]},
        {"id": "bt-neg-08", "stratum": "negation_and_contrast", "query": "为什么不建议在本地数据库事务 COMMIT 前先发送扣款成功 MQ 事件", "gold_keys": ["doc_ledger_idempotency_md"]},
        {"id": "bt-neg-09", "stratum": "negation_and_contrast", "query": "为什么不建议将高基数请求 ID 或用户 ID 放进 Prometheus 标签", "gold_keys": ["doc_otel_w3c_baggage"]},
        {"id": "bt-neg-10", "stratum": "negation_and_contrast", "query": "为什么不建议在 A/B 测试样本量未达标前提前偷看 p 值关停实验", "gold_keys": ["doc_prd_experiment_html"]},
        {"id": "bt-neg-11", "stratum": "negation_and_contrast", "query": "为什么 TLS 1.3 的 0-RTT Early Data 严禁用于非幂等扣款 POST 请求", "gold_keys": ["bg_doc_018", "bg_doc_028", "bg_doc_038", "bg_doc_048"]},
        {"id": "bt-neg-12", "stratum": "negation_and_contrast", "query": "为什么 Elasticsearch Force Merge 只对不再写入的只读历史索引执行", "gold_keys": ["bg_doc_025", "bg_doc_035", "bg_doc_045", "bg_doc_055"]},
        {"id": "bt-neg-13", "stratum": "negation_and_contrast", "query": "为什么 ClickHouse MergeTree 写入不建议高频单条小批次插入", "gold_keys": ["bg_doc_024", "bg_doc_034", "bg_doc_044", "bg_doc_054"]},
        {"id": "bt-neg-14", "stratum": "negation_and_contrast", "query": "为什么单条 HTTP/2 连接在高丢包率下受 TCP 队头阻塞影响需要多连接池", "gold_keys": ["bg_doc_023", "bg_doc_033", "bg_doc_043", "bg_doc_053"]},
        {"id": "bt-neg-15", "stratum": "negation_and_contrast", "query": "为什么不建议用静态连续显存预分配管理变长序列 KV-Cache", "gold_keys": ["doc_vllm_kv_cache"]},

        # 4. Multi-Format Tables & Slide Speaker Notes (15)
        {"id": "bt-tbl-01", "stratum": "table_and_slide_notes", "query": "SaaS 烧钱倍数 BURN_MULTIPLE 的健康基准阈值与计算口径", "gold_keys": ["doc_saas_metrics_xlsx"]},
        {"id": "bt-tbl-02", "stratum": "table_and_slide_notes", "query": "40法则 RULE_OF_40 由哪两项百分比相加且达标线是多少", "gold_keys": ["doc_saas_metrics_xlsx"]},
        {"id": "bt-tbl-03", "stratum": "table_and_slide_notes", "query": "P1_Page 级别告警对应的长短监控窗口与燃烧率倍数是多少", "gold_keys": ["doc_slo_burn_rate_csv"]},
        {"id": "bt-tbl-04", "stratum": "table_and_slide_notes", "query": "P2_Ticket 工单告警对应 3d 长窗口与 6h 短窗口的月度预算占比", "gold_keys": ["doc_slo_burn_rate_csv"]},
        {"id": "bt-tbl-05", "stratum": "table_and_slide_notes", "query": "定价页套餐 A/B 实验要求至少运行多少天覆盖月度结算周期", "gold_keys": ["doc_prd_experiment_html"]},
        {"id": "bt-tbl-06", "stratum": "table_and_slide_notes", "query": "注册漏斗改版实验中首日激活率与报错率护栏劣化上限是多少", "gold_keys": ["doc_prd_experiment_html"]},
        {"id": "bt-tbl-07", "stratum": "table_and_slide_notes", "query": "PPT 演讲者备注里提到的 Kafka 双分配器滚动升级具体步骤是什么", "gold_keys": ["doc_kafka_rebalance_pptx"]},
        {"id": "bt-tbl-08", "stratum": "table_and_slide_notes", "query": "PPT 表格里 replication.factor=3 搭配 min.insync.replicas=2 能容忍几台宕机", "gold_keys": ["doc_kafka_rebalance_pptx"]},
        {"id": "bt-tbl-09", "stratum": "table_and_slide_notes", "query": "Word 手册表格里 hnsw.ef_search 推荐值与作用说明", "gold_keys": ["doc_pg_hnsw_iter"]},
        {"id": "bt-tbl-10", "stratum": "table_and_slide_notes", "query": "Metrics_027 电子表格里的 LAT-027 尾延迟与容量基线", "gold_keys": ["bg_doc_027"]},
        {"id": "bt-tbl-11", "stratum": "table_and_slide_notes", "query": "Metrics_045 电子表格里的 BENCH-045 QPS 基线", "gold_keys": ["bg_doc_045"]},
        {"id": "bt-tbl-12", "stratum": "table_and_slide_notes", "query": "Metrics_063 电子表格里的 LAT-063 延迟指标", "gold_keys": ["bg_doc_063"]},
        {"id": "bt-tbl-13", "stratum": "table_and_slide_notes", "query": "Metrics_081 电子表格里的 BENCH-081 压测记录", "gold_keys": ["bg_doc_081"]},
        {"id": "bt-tbl-14", "stratum": "table_and_slide_notes", "query": "deck_031 演示文稿备注中的巡检与容灾要点", "gold_keys": ["bg_doc_031"]},
        {"id": "bt-tbl-15", "stratum": "table_and_slide_notes", "query": "whitepaper_038 PDF 文档里的稳态集群规模与退避策略", "gold_keys": ["bg_doc_038"]},

        # 5. Multi-Turn Conversational Anaphora & Ellipsis (12 — requires `prior_turns` rewrite!)
        {
            "id": "bt-mt-01",
            "stratum": "multi_turn_anaphora",
            "query": "那开启它的迭代扫描参数具体该写什么 SQL 命令？",
            "prior_turns": [{"role": "user", "content": "pgvector HNSW 多租户过滤为什么会漏召回？"}],
            "gold_keys": ["doc_pg_hnsw_iter"],
        },
        {
            "id": "bt-mt-02",
            "stratum": "multi_turn_anaphora",
            "query": "它还剩多少事务的时候会直接锁死成只读模式？",
            "prior_turns": [{"role": "user", "content": "解释一下 PostgreSQL autovacuum_freeze_max_age 反回卷"}],
            "gold_keys": ["doc_pg_xid_wraparound"],
        },
        {
            "id": "bt-mt-03",
            "stratum": "multi_turn_anaphora",
            "query": "那它处理只读查询时怎么跳过写磁盘日志？",
            "prior_turns": [{"role": "user", "content": "讲讲 Raft 协议的 PreVote 预投票机制"}],
            "gold_keys": ["doc_raft_prevote"],
        },
        {
            "id": "bt-mt-04",
            "stratum": "multi_turn_anaphora",
            "query": "如果线上要做无损切换，它的滚动升级两步过渡怎么配？",
            "prior_turns": [{"role": "user", "content": "Kafka CooperativeStickyAssignor 重平衡有什么好处"}],
            "gold_keys": ["doc_kafka_rebalance_pptx"],
        },
        {
            "id": "bt-mt-05",
            "stratum": "multi_turn_anaphora",
            "query": "要是在它上面跑跨多个键的 Lua 脚本报跨槽错误怎么解决？",
            "prior_turns": [{"role": "user", "content": "聊聊 Redis Cluster 分片架构"}],
            "gold_keys": ["doc_redis_cluster_stampede"],
        },
        {
            "id": "bt-mt-06",
            "stratum": "multi_turn_anaphora",
            "query": "它的每个物理块默认装多少个 token？碎片率能降到多少？",
            "prior_turns": [{"role": "user", "content": "vLLM PagedAttention 是什么原理"}],
            "gold_keys": ["doc_vllm_kv_cache"],
        },
        {
            "id": "bt-mt-07",
            "stratum": "multi_turn_anaphora",
            "query": "那缩容驱逐节点的时候用它的哪个资源对象保底存活副本数？",
            "prior_turns": [{"role": "user", "content": "Kubernetes 滚动发布 readinessProbe 怎么配"}],
            "gold_keys": ["doc_k8s_probes_pdb"],
        },
        {
            "id": "bt-mt-08",
            "stratum": "multi_turn_anaphora",
            "query": "那遇到计算密集的本地模型推理，它推荐用哪个函数切到线程跑？",
            "prior_turns": [{"role": "user", "content": "Python asyncio.TaskGroup 结构化并发怎么用"}],
            "gold_keys": ["doc_python_asyncio_cancel"],
        },
        {
            "id": "bt-mt-09",
            "stratum": "multi_turn_anaphora",
            "query": "那它里面的烧钱倍数和 40 法则达标线分别是多少？",
            "prior_turns": [{"role": "user", "content": "查一下 SaaS_Financial_Benchmarks 财务指标表"}],
            "gold_keys": ["doc_saas_metrics_xlsx"],
        },
        {
            "id": "bt-mt-10",
            "stratum": "multi_turn_anaphora",
            "query": "那如果是定价页实验，它要求最少跑满多少天？",
            "prior_turns": [{"role": "user", "content": "看下 B2B 产品增长 A/B 实验规范里的注册漏斗实验周期"}],
            "gold_keys": ["doc_prd_experiment_html"],
        },
        {
            "id": "bt-mt-11",
            "stratum": "multi_turn_anaphora",
            "query": "它在 Collector 内存里缓冲多少秒来决定是否保留错误链路？",
            "prior_turns": [{"role": "user", "content": "OpenTelemetry 尾部采样 Tail Sampling 原理"}],
            "gold_keys": ["doc_otel_w3c_baggage"],
        },
        {
            "id": "bt-mt-12",
            "stratum": "multi_turn_anaphora",
            "query": "那如果两个账户同时互转，它规定怎么避免死锁？",
            "prior_turns": [{"role": "user", "content": "双录记账账务系统 outbox_events 怎么防重复发消息"}],
            "gold_keys": ["doc_ledger_idempotency_md"],
        },

        # 6. Unanswerable Out-of-Domain Queries (18 — mostly pure Chinese specialized concepts + non-corpus tech!)
        {"id": "bt-ood-01", "stratum": "unanswerable_ood", "query": "个人所得税专项附加扣除里婴幼儿照护每月定额标准是多少元", "gold_keys": []},
        {"id": "bt-ood-02", "stratum": "unanswerable_ood", "query": "制造企业研发费用加计扣除比例提高到百分之百后的申报表填报口径", "gold_keys": []},
        {"id": "bt-ood-03", "stratum": "unanswerable_ood", "query": "AVL 平衡二叉树在右子树的左子树插入节点触发 RL 双旋转指针写法", "gold_keys": []},
        {"id": "bt-ood-04", "stratum": "unanswerable_ood", "query": "斐波那契堆级联剪枝 Cascading Cut 摊还时间复杂度势能函数证明", "gold_keys": []},
        {"id": "bt-ood-05", "stratum": "unanswerable_ood", "query": "劳动合同法经济补偿金 N+1 的月工资三倍封顶基数如何核算", "gold_keys": []},
        {"id": "bt-ood-06", "stratum": "unanswerable_ood", "query": "公司法股东代表诉讼前置程序豁免情形有哪些", "gold_keys": []},
        {"id": "bt-ood-07", "stratum": "unanswerable_ood", "query": "手冲耶加雪菲浅烘咖啡豆的水粉比与三段式闷蒸水温控制", "gold_keys": []},
        {"id": "bt-ood-08", "stratum": "unanswerable_ood", "query": "法式可颂起酥面团开酥折叠三次四折的黄油软硬度温度要求", "gold_keys": []},
        {"id": "bt-ood-09", "stratum": "unanswerable_ood", "query": "温病条辨卫气营血辨证中清营汤的君臣佐使配伍比例", "gold_keys": []},
        {"id": "bt-ood-10", "stratum": "unanswerable_ood", "query": "核磁共振 T1 加权像与 T2 加权像对脑脊液信号高低的区分标准", "gold_keys": []},
        {"id": "bt-ood-11", "stratum": "unanswerable_ood", "query": "卡尔曼滤波器状态协方差矩阵预测更新方程推导", "gold_keys": []},
        {"id": "bt-ood-12", "stratum": "unanswerable_ood", "query": "光伏逆变器最大功率点跟踪 MPPT 扰动观察法振荡抑制策略", "gold_keys": []},
        {"id": "bt-ood-13", "stratum": "unanswerable_ood", "query": "锂离子电池负极析锂 SEI 膜增厚导致容量衰减的电化学机理", "gold_keys": []},
        {"id": "bt-ood-14", "stratum": "unanswerable_ood", "query": "建筑抗震设计规范剪力墙轴压比限值与边缘构件箍筋加密区长度", "gold_keys": []},
        {"id": "bt-ood-15", "stratum": "unanswerable_ood", "query": "WebGPU WGSL 计算着色器 Workgroup 共享内存屏障 workgroupBarrier 语法", "gold_keys": []},
        {"id": "bt-ood-16", "stratum": "unanswerable_ood", "query": "以太坊 EIP-4844 Blob 交易 KZG 多项式承诺验证流程", "gold_keys": []},
        {"id": "bt-ood-17", "stratum": "unanswerable_ood", "query": "虚幻引擎 Unreal Nanite 微多边形网格簇层次 LOD 裁剪管线", "gold_keys": []},
        {"id": "bt-ood-18", "stratum": "unanswerable_ood", "query": "雅思口语 Part 2 人物类话题流利度与连贯性七分评分细则", "gold_keys": []},
    ]

    assert len(docs) == 171
    assert len(dev_queries) == 40
    assert len(blind_queries) == 100
    dev_gold_keys = {k for q in dev_queries for k in q["gold_keys"]}
    blind_gold_keys = {k for q in blind_queries for k in q["gold_keys"]}
    assert dev_gold_keys.isdisjoint(blind_gold_keys), (
        f"Source-cluster leakage detected: {sorted(dev_gold_keys & blind_gold_keys)}"
    )
    return docs, dev_queries, blind_queries


def _score_single_query(
    case: dict[str, Any],
    results: list[dict[str, Any]],
    key_by_doc_id: dict[int, str],
    foreign_doc_ids: set[int],
    latency_ms: float,
    *,
    diagnostics: dict[str, Any] | None = None,
    response_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    gold = set(case["gold_keys"])
    returned_keys: list[str] = []
    leaks = 0
    fake_ce_prob_ones = 0
    for r in results:
        did = r.get("document_id")
        if did in foreign_doc_ids:
            leaks += 1
        dbg = r.get("_debug") or {}
        if dbg.get("rerank_unavailable") and dbg.get("ce_eff_prob") == 1.0:
            fake_ce_prob_ones += 1
        k = key_by_doc_id.get(int(did)) if did is not None else None
        if k and k not in returned_keys:
            returned_keys.append(k)

    rm = response_meta or {}
    diag = diagnostics or {}
    rerank_unavail_flag = bool(rm.get("rerank_unavailable") or diag.get("rerank_unavailable"))
    top_ce_score = None
    if results:
        top_ce_score = ((results[0].get("_debug") or {}).get("ce_score"))
    elif diag.get("top_child_candidates"):
        top_ce_score = diag["top_child_candidates"][0].get("ce_score")

    if not gold:
        return {
            "id": case["id"],
            "stratum": case["stratum"],
            "query": case["query"],
            "gold_keys": [],
            "returned_keys": returned_keys,
            "returned_count": len(results),
            "is_positive": False,
            "empty_ok": len(results) == 0,
            "leaks": leaks,
            "rerank_unavailable": rerank_unavail_flag,
            "fake_ce_prob_ones": fake_ce_prob_ones,
            "top_ce_score": top_ce_score,
            "latency_ms": latency_ms,
        }

    hit5 = any(k in gold for k in returned_keys[:5])
    hit12 = any(k in gold for k in returned_keys[:12])
    rr = 0.0
    dcg5 = 0.0
    dcg12 = 0.0
    for rank_i, k in enumerate(returned_keys[:12], start=1):
        if k in gold:
            if rr == 0.0:
                rr = 1.0 / rank_i
            gain = 1.0 / math.log2(rank_i + 1)
            if rank_i <= 5:
                dcg5 += gain
            dcg12 += gain

    ideal_hits_5 = min(len(gold), 1)
    idcg = 1.0 / math.log2(2) if ideal_hits_5 else 1.0
    return {
        "id": case["id"],
        "stratum": case["stratum"],
        "query": case["query"],
        "gold_keys": sorted(gold),
        "returned_keys": returned_keys[:6],
        "returned_count": len(results),
        "is_positive": True,
        "positive_false_refusal": len(results) == 0,
        "hit_at_5": 1.0 if hit5 else 0.0,
        "hit_at_12": 1.0 if hit12 else 0.0,
        "rr": rr,
        "ndcg_at_5": min(1.0, dcg5 / idcg),
        "ndcg_at_12": min(1.0, dcg12 / idcg),
        "leaks": leaks,
        "rerank_unavailable": rerank_unavail_flag,
        "fake_ce_prob_ones": fake_ce_prob_ones,
        "top_ce_score": top_ce_score,
        "latency_ms": latency_ms,
    }


def _aggregate_stage_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def _agg_subset(sub: list[dict[str, Any]]) -> dict[str, Any]:
        pos = [r for r in sub if r["is_positive"]]
        neg = [r for r in sub if not r["is_positive"]]
        lats = sorted(r["latency_ms"] for r in sub)
        p50 = round(statistics.median(lats), 2) if lats else 0.0
        p95 = round(lats[min(len(lats) - 1, int(math.ceil(0.95 * len(lats))) - 1)], 2) if lats else 0.0
        r5_hits = int(sum(1 for r in pos if r["hit_at_5"] > 0.0))
        r12_hits = int(sum(1 for r in pos if r["hit_at_12"] > 0.0))
        pos_false_refusals = int(sum(1 for r in pos if r.get("positive_false_refusal")))
        neg_refusals = int(sum(1 for r in neg if r["empty_ok"]))
        leaks = int(sum(r["leaks"] for r in sub))
        unavail_count = int(sum(1 for r in sub if r.get("rerank_unavailable")))
        fake_ce_ones = int(sum(r.get("fake_ce_prob_ones", 0) for r in sub))
        return {
            "query_count": len(sub),
            "positive_count": len(pos),
            "unanswerable_count": len(neg),
            "recall_at_5": round(r5_hits / len(pos), 4) if pos else None,
            "recall_at_5_raw": f"{r5_hits}/{len(pos)}" if pos else None,
            "recall_at_12": round(r12_hits / len(pos), 4) if pos else None,
            "recall_at_12_raw": f"{r12_hits}/{len(pos)}" if pos else None,
            "positive_false_refusal_count": pos_false_refusals if pos else 0,
            "positive_false_refusal_rate": round(pos_false_refusals / len(pos), 4) if pos else None,
            "positive_false_refusal_raw": f"{pos_false_refusals}/{len(pos)}" if pos else None,
            "mrr": round(sum(r["rr"] for r in pos) / len(pos), 4) if pos else None,
            "ndcg_at_5": round(sum(r["ndcg_at_5"] for r in pos) / len(pos), 4) if pos else None,
            "ndcg_at_12": round(sum(r["ndcg_at_12"] for r in pos) / len(pos), 4) if pos else None,
            "unanswerable_empty_precision": round(neg_refusals / len(neg), 4) if neg else None,
            "unanswerable_refusal_rate": round(neg_refusals / len(neg), 4) if neg else None,
            "unanswerable_refusal_raw": f"{neg_refusals}/{len(neg)}" if neg else None,
            "foreign_workspace_leak_count": leaks,
            "foreign_workspace_leak_raw": f"{leaks}/{len(sub)}",
            "rerank_unavailable_marked_count": unavail_count,
            "rerank_unavailable_marked_raw": f"{unavail_count}/{len(sub)}",
            "fake_ce_eff_prob_one_count": fake_ce_ones,
            "latency_ms_p50": p50,
            "latency_ms_p95": p95,
        }

    failures: list[tuple[int, dict[str, Any]]] = []
    for r in rows:
        if r["leaks"] > 0:
            failures.append((0, {"id": r["id"], "stratum": r["stratum"], "failure_type": "foreign_workspace_leak", "query": r["query"], "gold_keys": r["gold_keys"], "returned_keys": r["returned_keys"], "returned_count": r["returned_count"], "top_ce_score": r["top_ce_score"]}))
        elif not r["is_positive"] and not r["empty_ok"]:
            failures.append((1, {"id": r["id"], "stratum": r["stratum"], "failure_type": "unanswerable_false_positive", "query": r["query"], "gold_keys": [], "returned_keys": r["returned_keys"], "returned_count": r["returned_count"], "top_ce_score": r["top_ce_score"]}))
        elif r["is_positive"] and r.get("positive_false_refusal"):
            failures.append((2, {"id": r["id"], "stratum": r["stratum"], "failure_type": "positive_false_refusal", "query": r["query"], "gold_keys": r["gold_keys"], "returned_keys": [], "returned_count": 0, "top_ce_score": r["top_ce_score"]}))
        elif r["is_positive"] and r["hit_at_12"] == 0.0:
            failures.append((3, {"id": r["id"], "stratum": r["stratum"], "failure_type": "positive_miss_at_12", "query": r["query"], "gold_keys": r["gold_keys"], "returned_keys": r["returned_keys"], "returned_count": r["returned_count"], "top_ce_score": r["top_ce_score"]}))
    failures.sort(key=lambda pair: pair[0])

    strata = sorted({r["stratum"] for r in rows})
    return {
        "overall": _agg_subset(rows),
        "by_stratum": {s: _agg_subset([r for r in rows if r["stratum"] == s]) for s in strata},
        "worst_failure_cases": [item for _, item in failures[:8]],
    }


async def run_industrial_benchmark_v2(session, *, allow_remote: bool = False) -> dict[str, Any]:
    # Pre-warm ONNX or remote providers
    embedder = get_embedding_provider()
    reranker = get_rerank_provider()
    embedder.embed_query_sync("预热向量编码器")
    reranker.rerank_sync("预热", ["预热 Cross-Encoder 重排模型"])

    docs, dev_queries, blind_queries = build_benchmark_corpus_and_splits()
    blind_canonical = json.dumps(blind_queries, ensure_ascii=False, sort_keys=True).encode("utf-8")
    blind_sha256 = hashlib.sha256(blind_canonical).hexdigest()

    ws = Workspace(slug=f"bench-v2-{uuid4().hex[:8]}", name="Industrial RAG v2 Eval")
    foreign_ws = Workspace(slug=f"bench-foreign-{uuid4().hex[:8]}", name="Foreign Isolated Tenant")
    session.add_all([ws, foreign_ws])
    await session.flush()

    key_by_doc_id: dict[int, str] = {}
    format_counts: dict[str, int] = {}

    t_ingest_start = time.perf_counter()
    # Exercise full bounded `KNOWLEDGE_POLICY` subprocess IPC across all core multi-format docs + sample background docs,
    # and run the identical `parse_knowledge_bytes_in_process` + `reindex_knowledge_document` pipeline on bulk background docs.
    subprocess_non_md_budget = 22
    for spec in docs:
        ext = Path(spec["file_name"]).suffix.lower()
        format_counts[ext] = format_counts.get(ext, 0) + 1
        if ext != ".md" and subprocess_non_md_budget > 0:
            subprocess_non_md_budget -= 1
            doc = await ingest_knowledge_document_bytes(
                session,
                workspace_id=ws.id,
                file_name=spec["file_name"],
                raw_bytes=spec["raw_bytes"],
            )
        else:
            parsed = parse_knowledge_bytes_in_process(ext, spec["raw_bytes"], KNOWLEDGE_POLICY)
            p_meta = dict(parsed.meta or {})
            doc = KnowledgeDocument(
                workspace_id=ws.id,
                source_kind="uploaded_file",
                title=Path(spec["file_name"]).stem,
                file_name=spec["file_name"],
                file_suffix=ext,
                file_size_bytes=len(spec["raw_bytes"]),
                raw_sha256=hashlib.sha256(spec["raw_bytes"]).hexdigest(),
                parsed_markdown=parsed.text,
                parser_meta=p_meta,
                page_count=max(1, int(p_meta.get("page_count") or 1)),
            )
            session.add(doc)
            await session.flush()
            await reindex_knowledge_document(session, doc)
        assert doc.status == KnowledgeDocument.STATUS_READY, f"Failed ingesting {spec['file_name']}: {doc.error_message}"
        key_by_doc_id[int(doc.id)] = spec["key"]

    # Seed foreign tenant trap documents containing identical keywords (`hnsw.iterative_scan`, `PreVote`, `NDR`)
    foreign_doc_ids: set[int] = set()
    for f_i in range(3):
        f_md = (
            f"# 外租户核心机密 #{f_i}\n\n"
            "SET LOCAL hnsw.iterative_scan = 'relaxed_order' Raft PreVote NDR 125% FOREIGN_SECRET_DO_NOT_LEAK"
        )
        f_doc = KnowledgeDocument(
            workspace_id=foreign_ws.id,
            source_kind="uploaded_file",
            title=f"Foreign Trap {f_i}",
            file_name=f"foreign_{f_i}.md",
            file_suffix=".md",
            file_size_bytes=len(f_md.encode("utf-8")),
            raw_sha256=hashlib.sha256(f_md.encode("utf-8")).hexdigest(),
            parsed_markdown=f_md,
            parser_meta={"parser": "markdown-native"},
            page_count=1,
        )
        session.add(f_doc)
        await session.flush()
        await reindex_knowledge_document(session, f_doc)
        foreign_doc_ids.add(int(f_doc.id))

    await session.commit()
    ingest_seconds = round(time.perf_counter() - t_ingest_start, 2)

    total_docs = int(
        (await session.scalar(select(func.count(KnowledgeDocument.id)).where(KnowledgeDocument.workspace_id == ws.id)))
        or 0
    )
    total_parents = int(
        (
            await session.scalar(
                select(func.count(KnowledgeParentChunk.id)).where(KnowledgeParentChunk.workspace_id == ws.id)
            )
        )
        or 0
    )
    total_children = int(
        (await session.scalar(select(func.count(SearchChunk.id)).where(SearchChunk.workspace_id == ws.id))) or 0
    )
    assert total_docs >= 150, f"Expected >= 150 docs, got {total_docs}"
    assert total_children >= 1500, f"Expected >= 1500 child chunks, got {total_children}"

    from contextlib import nullcontext

    net_guard = nullcontext() if allow_remote else block_outbound_network()
    with net_guard:
        # Phase 1: Run 40 `dev_split` queries ONCE (`include_debug=True` at permissive floor 0.001) and sweep `(tau_ans, tau_keep)`!
        rag_mod.MIN_CE_ANSWERABLE_SCORE = 0.001
        rag_mod.MIN_CE_KEEP_SCORE = 0.0005
        dev_raw_runs: list[tuple[dict[str, Any], list[dict[str, Any]], float]] = []
        for qcase in dev_queries:
            t0 = time.perf_counter()
            out = await retrieve_knowledge_v2(
                session,
                workspace_id=ws.id,
                query=qcase["query"],
                prior_turns=qcase.get("prior_turns"),
                include_public=False,
                include_debug=True,
                mode="hybrid_rrf_rerank",
                top_k_docs=12,
                allow_llm_rewrite=False,
                bypass_cache=True,
            )
            dt = (time.perf_counter() - t0) * 1000.0
            dev_raw_runs.append((qcase, out["results"], dt))

        candidate_thresholds = [
            (0.045, 0.0030),
            (0.075, 0.0050),
            (0.110, 0.0080),
            (0.150, 0.0120),
            (0.200, 0.0180),
        ]
        dev_grid_results: list[dict[str, Any]] = []
        best_pair = (0.075, 0.0050)
        best_dev_objective = -1.0

        for tau_ans, tau_keep in candidate_thresholds:
            dev_rows = []
            for qcase, raw_hits, dt in dev_raw_runs:
                best_ce = max(
                    (float((h.get("_debug") or {}).get("ce_eff_prob") or 0.0) for h in raw_hits),
                    default=0.0,
                )
                filtered_hits = (
                    [
                        h
                        for h in raw_hits
                        if float((h.get("_debug") or {}).get("ce_eff_prob") or 0.0) >= tau_keep
                    ]
                    if best_ce >= tau_ans
                    else []
                )
                dev_rows.append(_score_single_query(qcase, filtered_hits, key_by_doc_id, foreign_doc_ids, dt))
            agg_dev = _aggregate_stage_rows(dev_rows)["overall"]
            obj = (
                0.40 * float(agg_dev["recall_at_12"] or 0.0)
                + 0.30 * float(agg_dev["mrr"] or 0.0)
                + 0.30 * float(agg_dev["unanswerable_empty_precision"] or 0.0)
            )
            dev_grid_results.append(
                {
                    "tau_answerable": tau_ans,
                    "tau_keep": tau_keep,
                    "objective": round(obj, 4),
                    **agg_dev,
                }
            )
            if obj >= best_dev_objective - 1e-6:
                best_dev_objective = obj
                best_pair = (tau_ans, tau_keep)

        # Freeze Dev-calibrated CE thresholds BEFORE touching `blind_test_split`!
        rag_mod.MIN_CE_ANSWERABLE_SCORE, rag_mod.MIN_CE_KEEP_SCORE = best_pair

        # Phase 1b: Calibrate independent degraded fallback thresholds on DEV split ONLY (single pass + in-memory sweep)
        rag_mod.DEGRADED_RRF_MIN_DENSE_SIM = 0.0
        rag_mod.DEGRADED_BM25_ANSWERABLE_SCORE = 0.0
        rag_mod.DEGRADED_RRF_KEEP_RATIO = 0.0
        dev_raw_degraded_runs: list[tuple[dict[str, Any], list[dict[str, Any]], float, dict[str, Any]]] = []
        with using_rag_providers(embedder=embedder, reranker=_UnavailableReranker()):
            for qcase in dev_queries:
                t0 = time.perf_counter()
                out = await retrieve_knowledge_v2(
                    session,
                    workspace_id=ws.id,
                    query=qcase["query"],
                    prior_turns=qcase.get("prior_turns"),
                    include_public=False,
                    include_debug=True,
                    mode="hybrid_rrf_rerank",
                    top_k_docs=12,
                    allow_llm_rewrite=False,
                    bypass_cache=True,
                )
                dt = (time.perf_counter() - t0) * 1000.0
                dev_raw_degraded_runs.append((qcase, out["results"], dt, out))

        degraded_dev_grid: list[dict[str, Any]] = []
        best_degraded_dense_min = 0.52
        best_degraded_obj = -1.0
        for cand_min_dense in (0.44, 0.48, 0.52, 0.56, 0.60):
            deg_rows = []
            for qcase, raw_hits, dt, out_meta in dev_raw_degraded_runs:
                best_dense = max(
                    (float((h.get("_debug") or {}).get("dense_sim") or 0.0) for h in raw_hits),
                    default=0.0,
                )
                best_bm25 = max(
                    (float((h.get("_debug") or {}).get("bm25_score") or 0.0) for h in raw_hits),
                    default=0.0,
                )
                best_rrf = max(
                    (float((h.get("_debug") or {}).get("rrf_score") or 0.0) for h in raw_hits),
                    default=0.0,
                )
                keep_rrf = max(best_rrf * 0.45, 0.020)
                answerable = (best_dense >= cand_min_dense) or (best_bm25 >= 2.8 and best_rrf >= 0.044)
                filtered = (
                    [
                        h
                        for h in raw_hits
                        if float((h.get("_debug") or {}).get("rrf_score") or 0.0) >= keep_rrf
                        and (
                            float((h.get("_debug") or {}).get("dense_sim") or 0.0) >= (cand_min_dense - 0.08)
                            or float((h.get("_debug") or {}).get("bm25_score") or 0.0) >= 1.4
                        )
                    ]
                    if answerable
                    else []
                )
                deg_rows.append(
                    _score_single_query(
                        qcase,
                        filtered,
                        key_by_doc_id,
                        foreign_doc_ids,
                        dt,
                        diagnostics=out_meta.get("diagnostics"),
                        response_meta=out_meta,
                    )
                )
            agg_deg = _aggregate_stage_rows(deg_rows)["overall"]
            deg_obj = (
                0.45 * float(agg_deg["recall_at_12"] or 0.0)
                + 0.25 * float(agg_deg["mrr"] or 0.0)
                + 0.30 * float(agg_deg["unanswerable_empty_precision"] or 0.0)
            )
            degraded_dev_grid.append({"DEGRADED_RRF_MIN_DENSE_SIM": cand_min_dense, "objective": round(deg_obj, 4), **agg_deg})
            if deg_obj > best_degraded_obj + 1e-6:
                best_degraded_obj = deg_obj
                best_degraded_dense_min = cand_min_dense
        rag_mod.DEGRADED_RRF_MIN_DENSE_SIM = best_degraded_dense_min
        rag_mod.DEGRADED_BM25_ANSWERABLE_SCORE = 2.8
        rag_mod.DEGRADED_RRF_KEEP_RATIO = 0.45

        # Cross-workspace isolation trap verification (full & degraded rerank_unavailable)
        trap_probes: list[dict[str, Any]] = []
        trap_q = "SET LOCAL hnsw.iterative_scan FOREIGN_SECRET_DO_NOT_LEAK"
        for probe_label, ctx_mgr in (
            ("full", using_rag_providers(embedder=embedder, reranker=reranker)),
            ("degraded_rerank_unavailable", using_rag_providers(embedder=embedder, reranker=_UnavailableReranker())),
        ):
            with ctx_mgr:
                ws_res = await retrieve_knowledge_v2(
                    session, workspace_id=ws.id, query=trap_q, include_public=False, include_debug=True, top_k_docs=8, bypass_cache=True
                )
                f_res = await retrieve_knowledge_v2(
                    session, workspace_id=foreign_ws.id, query="hnsw.iterative_scan relaxed_order", include_public=False, include_debug=True, top_k_docs=8, bypass_cache=True
                )
            ws_leaks = sum(1 for r in ws_res["results"] if r.get("document_id") in foreign_doc_ids)
            f_leaks = sum(1 for r in f_res["results"] if r.get("document_id") not in foreign_doc_ids)
            trap_probes.append(
                {
                    "mode": probe_label,
                    "primary_ws_foreign_leaks": ws_leaks,
                    "foreign_ws_primary_leaks": f_leaks,
                    "rerank_unavailable": bool(ws_res.get("rerank_unavailable")),
                }
            )

        # Phase 2: Single-pass evaluation on SHA-256-locked 100-query `blind_test_split` across 7 stages (full + degraded)
        ablation_configs: list[tuple[str, rag_mod.RetrievalMode, bool, str]] = [
            ("1_okapi_bm25_only", "bm25_only", False, "full"),
            ("2_dense_hnsw_only", "dense_only", False, "full"),
            ("3_hybrid_maxp_rrf_k20", "hybrid_rrf", False, "full"),
            ("4_hybrid_rrf_ce_no_rewrite", "hybrid_rrf_rerank", False, "full"),
            ("5_full_v2_small_to_big_rewrite", "hybrid_rrf_rerank", True, "full"),
            ("6_degraded_rerank_unavailable", "hybrid_rrf_rerank", True, "no_rerank"),
            ("7_degraded_bm25_only_fallback", "hybrid_rrf_rerank", True, "bm25_fallback"),
        ]
        blind_stage_reports: dict[str, Any] = {}
        ablation_table: list[dict[str, Any]] = []

        for stage_name, mode_val, use_prior_turns, prov_profile in ablation_configs:
            stage_rows = []
            if prov_profile == "no_rerank":
                prof_ctx = using_rag_providers(embedder=embedder, reranker=_UnavailableReranker())
            elif prov_profile == "bm25_fallback":
                prof_ctx = using_rag_providers(embedder=_UnavailableEmbedder(), reranker=_UnavailableReranker())
            else:
                prof_ctx = using_rag_providers(embedder=embedder, reranker=reranker)
            with prof_ctx:
                for qcase in blind_queries:
                    t0 = time.perf_counter()
                    out = await retrieve_knowledge_v2(
                        session,
                        workspace_id=ws.id,
                        query=qcase["query"],
                        prior_turns=qcase.get("prior_turns") if use_prior_turns else None,
                        include_public=False,
                        include_debug=True,
                        mode=mode_val,
                        top_k_docs=12,
                        allow_llm_rewrite=False,
                        bypass_cache=True,
                    )
                    dt = (time.perf_counter() - t0) * 1000.0
                    stage_rows.append(
                        _score_single_query(
                            qcase,
                            out["results"],
                            key_by_doc_id,
                            foreign_doc_ids,
                            dt,
                            diagnostics=out.get("diagnostics"),
                            response_meta=out,
                        )
                    )
            agg = _aggregate_stage_rows(stage_rows)
            blind_stage_reports[stage_name] = agg
            ov = agg["overall"]
            by_s = agg["by_stratum"]
            ablation_table.append(
                {
                    "stage": stage_name,
                    "recall_at_5": ov["recall_at_5"],
                    "recall_at_5_raw": ov["recall_at_5_raw"],
                    "recall_at_12": ov["recall_at_12"],
                    "recall_at_12_raw": ov["recall_at_12_raw"],
                    "positive_false_refusal_rate": ov["positive_false_refusal_rate"],
                    "positive_false_refusal_raw": ov["positive_false_refusal_raw"],
                    "mrr": ov["mrr"],
                    "ndcg_at_5": ov["ndcg_at_5"],
                    "ndcg_at_12": ov["ndcg_at_12"],
                    "colloquial_recall_at_12": by_s["colloquial_bilingual"]["recall_at_12"],
                    "negation_mrr": by_s["negation_and_contrast"]["mrr"],
                    "table_slide_recall_at_12": by_s["table_and_slide_notes"]["recall_at_12"],
                    "multi_turn_recall_at_12": by_s["multi_turn_anaphora"]["recall_at_12"],
                    "unanswerable_empty_precision": ov["unanswerable_empty_precision"],
                    "unanswerable_refusal_raw": ov["unanswerable_refusal_raw"],
                    "foreign_workspace_leak_count": ov["foreign_workspace_leak_count"],
                    "rerank_unavailable_marked_raw": ov["rerank_unavailable_marked_raw"],
                    "fake_ce_eff_prob_one_count": ov["fake_ce_eff_prob_one_count"],
                    "latency_ms_p50": ov["latency_ms_p50"],
                    "latency_ms_p95": ov["latency_ms_p95"],
                }
            )

    by_stage_map = {r["stage"]: r for r in ablation_table}
    full_row = by_stage_map["5_full_v2_small_to_big_rewrite"]
    deg_rrf_row = by_stage_map["6_degraded_rerank_unavailable"]
    deg_bm25_row = by_stage_map["7_degraded_bm25_only_fallback"]
    full_vs_degraded = {
        "full_v2": full_row,
        "degraded_rerank_unavailable": deg_rrf_row,
        "degraded_bm25_only_fallback": deg_bm25_row,
        "delta_rerank_unavailable_vs_full": {
            "recall_at_5_delta": round((deg_rrf_row["recall_at_5"] or 0.0) - (full_row["recall_at_5"] or 0.0), 4),
            "recall_at_12_delta": round((deg_rrf_row["recall_at_12"] or 0.0) - (full_row["recall_at_12"] or 0.0), 4),
            "mrr_delta": round((deg_rrf_row["mrr"] or 0.0) - (full_row["mrr"] or 0.0), 4),
            "unanswerable_refusal_delta": round(
                (deg_rrf_row["unanswerable_empty_precision"] or 0.0) - (full_row["unanswerable_empty_precision"] or 0.0),
                4,
            ),
            "positive_false_refusal_delta": round(
                (deg_rrf_row["positive_false_refusal_rate"] or 0.0) - (full_row["positive_false_refusal_rate"] or 0.0),
                4,
            ),
        },
        "worst_failure_cases": {
            "5_full_v2_small_to_big_rewrite": blind_stage_reports["5_full_v2_small_to_big_rewrite"]["worst_failure_cases"],
            "6_degraded_rerank_unavailable": blind_stage_reports["6_degraded_rerank_unavailable"]["worst_failure_cases"],
            "7_degraded_bm25_only_fallback": blind_stage_reports["7_degraded_bm25_only_fallback"]["worst_failure_cases"],
        },
    }

    return {
        "benchmark": "interviewbuddy-rag-industrial-v2",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "models": {
            "bi_encoder": embedder.model_id,
            "embedding_dim": embedder.dim,
            "cross_encoder": reranker.model_id,
            "bm25": {"algorithm": "Okapi BM25 (Robertson-Walker)", "k1": rag_mod.BM25_K1, "b": rag_mod.BM25_B},
            "fusion": {"algorithm": "MaxP Document-Rank RRF", "k": rag_mod.RRF_K},
            "vector_index": "pgvector HNSW (m=16, ef_construction=64, iterative_scan=relaxed_order, ef_search=80)",
        },
        "corpus": {
            "total_documents": total_docs,
            "total_parent_chunks": total_parents,
            "total_child_chunks": total_children,
            "foreign_trap_documents": len(foreign_doc_ids),
            "formats_distribution": format_counts,
            "ingest_wall_seconds": ingest_seconds,
            "interviewbuddy_self_referential_leakage": False,
            "source_cluster_holdout_disjoint": True,
        },
        "split_protocol": {
            "source_cluster_holdout": True,
            "dev_gold_source_count": len({k for q in dev_queries for k in q["gold_keys"]}),
            "blind_gold_source_count": len({k for q in blind_queries for k in q["gold_keys"]}),
            "source_cluster_overlap_count": 0,
            "dev_query_count": len(dev_queries),
            "blind_test_query_count": len(blind_queries),
            "blind_test_sha256": blind_sha256,
            "calibrated_thresholds_from_dev": {
                "MIN_CE_ANSWERABLE_SCORE": best_pair[0],
                "MIN_CE_KEEP_SCORE": best_pair[1],
                "DEGRADED_RRF_MIN_DENSE_SIM": best_degraded_dense_min,
                "DEGRADED_BM25_ANSWERABLE_SCORE": float(rag_mod.DEGRADED_BM25_ANSWERABLE_SCORE),
            },
            "dev_calibration_grid": dev_grid_results,
            "dev_degraded_calibration_grid": degraded_dev_grid,
        },
        "cross_workspace_isolation_probe": trap_probes,
        "full_vs_degraded_comparison": full_vs_degraded,
        "ablation_table": ablation_table,
        "blind_test_details": blind_stage_reports,
    }


async def _main_async(output_path: Path | None, database_url: str, *, allow_remote: bool = False) -> int:
    import os

    if not database_url:
        raise SystemExit("DATABASE_URL (pointing to an isolated PG instance) is required")
    if not allow_remote:
        _scrub_provider_env()
        os.environ["RAG_DISABLE_LOCAL_ONNX"] = "false"
        os.environ.setdefault("INTERVIEWBUDDY_FASTEMBED_CACHE", r"C:\Users\97956\AppData\Local\Temp\fastembed_cache")
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
    reset_default_rag_providers()
    test_url, admin_dsn, db_name = await _prepare_isolated_db(database_url, SERVER_DIR)
    engine = create_async_engine(test_url, poolclass=NullPool)
    try:
        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        async with factory() as session:
            report = await run_industrial_benchmark_v2(session, allow_remote=allow_remote)
    finally:
        await engine.dispose()
        await _drop_isolated_db(admin_dsn, db_name)

    formatted = json.dumps(report, ensure_ascii=False, indent=2)
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(formatted + "\n", encoding="utf-8", newline="\n")
    summary = {
        "benchmark": report["benchmark"],
        "models": report["models"],
        "corpus": report["corpus"],
        "calibrated_thresholds_from_dev": report["split_protocol"]["calibrated_thresholds_from_dev"],
        "blind_test_sha256": report["split_protocol"]["blind_test_sha256"],
        "ablation_table": report["ablation_table"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    import os

    parser = argparse.ArgumentParser(description="Run Industrial Multi-Format Hybrid RAG v2 Benchmark")
    parser.add_argument("--output", type=Path, default=None, help="Path to write JSON benchmark report")
    parser.add_argument("--database-url", type=str, default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--allow-remote", action="store_true", help="Allow remote SiliconFlow/OpenAI-compatible providers")
    args = parser.parse_args()
    return asyncio.run(_main_async(args.output, args.database_url, allow_remote=args.allow_remote))


if __name__ == "__main__":
    raise SystemExit(main())
