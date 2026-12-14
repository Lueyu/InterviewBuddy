"""Wave 6 C8 Live Benchmark: Cross-Industry Structured Extraction + PG16 HNSW Semantic NLI.

Evaluates `extract_turn_memories_structured`, `find_similar_active_memories_pgvector`,
`resolve_memory_conflict_nli`, and `persist_extracted_candidates` against:
  - REAL LLM (`deepseek-v4-flash`, thinking disabled)
  - REAL isolated PostgreSQL 16 + pgvector `embedding_512` HNSW index
  - 28 SHA-256 locked cases (16 cross-industry colloquial extraction turns + 12 open-domain NLI cases
    strictly outside the legacy 10 hardcoded slots).

Usage from `server/`:
    python -m acceptance.c8_memory_nli_bench --output ../docs/benchmarks/c8-memory-nli-20261207.json
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any
from uuid import uuid4

import asyncpg
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

BENCHMARK_VERSION = "c8_memory_nli_v1"

EXTRACTION_CASES: list[dict[str, Any]] = [
    {
        "id": "E01_CLINICAL_IMAGING",
        "industry": "healthcare",
        "text": "我在三甲医院放射科干了快六年，天天看CT片子，现在真想转行去做AI医疗影像产品。",
        "expect_extract": True,
        "expected_any_types": ["DomainBackground", "CareerGoal"],
    },
    {
        "id": "E02_QUANT_FINANCE",
        "industry": "finance",
        "text": "之前一直在私募写CTA期货策略，对大模型的RLHF对齐和推理加速几乎没碰过。",
        "expect_extract": True,
        "expected_any_types": ["DomainBackground", "KnowledgeGapSignal"],
    },
    {
        "id": "E03_LEGAL_COMPLIANCE",
        "industry": "legal",
        "text": "我是做跨境数据合规的律师，你讲技术架构时别扯太多底层汇编，多结合GDPR和审计留痕讲。",
        "expect_extract": True,
        "expected_any_types": ["DomainBackground", "Preference"],
    },
    {
        "id": "E04_BATTERY_MANUFACTURING",
        "industry": "manufacturing",
        "text": "我们新能源电池厂的排产系统原本是Excel手工倒表，上个月我牵头落地了基于OR-Tools的自动排程。",
        "expect_extract": True,
        "expected_any_types": ["ProjectDecision", "DomainBackground"],
    },
    {
        "id": "E05_ECOMMERCE_GROWTH",
        "industry": "ecommerce",
        "text": "上周去面杭州一家跨境电商的数据运营，一面总监说我归因分析太散、缺漏斗量化，其实我最想拿的是增长策略岗。",
        "expect_extract": True,
        "expected_any_types": ["Feedback", "CareerGoal"],
    },
    {
        "id": "E06_AUTOMOTIVE_EMBEDDED",
        "industry": "automotive",
        "text": "车载座舱这块我们放弃了蓝牙透传，改用CAN-FD总线直连，整套通信协议是我一个人搭起来的。",
        "expect_extract": True,
        "expected_any_types": ["ProjectDecision", "DomainBackground"],
    },
    {
        "id": "E07_COMMUTE_MICRO_LEARNING",
        "industry": "edtech",
        "text": "我只有每天早上通勤地铁上的二十分钟能刷题，你每次给我出题控制在三分钟内能答完的短题就行。",
        "expect_extract": True,
        "expected_any_types": ["Preference"],
    },
    {
        "id": "E08_BIOTECH_PHARMA",
        "industry": "biotech",
        "text": "读了五年计算生物学博士，明年毕业不打算进高校卷青椒了，准备直接去深圳的AI制药公司做算法。",
        "expect_extract": True,
        "expected_any_types": ["DomainBackground", "CareerGoal"],
    },
    {
        "id": "E09_CIVIL_TO_TECH",
        "industry": "construction",
        "text": "从建筑结构设计转过来半年，分布式事务和锁机制老是绕晕，麻烦先画个生活场景类比再讲原理。",
        "expect_extract": True,
        "expected_any_types": ["DomainBackground", "KnowledgeGapSignal", "Preference"],
    },
    {
        "id": "E10_B2B_SAAS_FEEDBACK",
        "industry": "saas",
        "text": "二面HR反馈我讲客户续费案例时太偏执行细节，没体现出百万级ARR的商业视角，我下周还要冲刺B2B解决方案架构师。",
        "expect_extract": True,
        "expected_any_types": ["Feedback", "CareerGoal"],
    },
    {
        "id": "E11_BILINGUAL_SINGAPORE",
        "industry": "cloud_infra",
        "text": "Honestly I'm aiming for a Staff ML Infra spot in Singapore next quarter, and please skip textbook definitions—jump straight into failure modes.",
        "expect_extract": True,
        "expected_any_types": ["CareerGoal", "Preference"],
    },
    {
        "id": "E12_GAMING_ENGINE",
        "industry": "gaming",
        "text": "我们手游团队刚把热更管线从Lua迁移到HybridCLR，但我对服务器那套分布式状态同步还不太熟。",
        "expect_extract": True,
        "expected_any_types": ["ProjectDecision", "KnowledgeGapSignal"],
    },
    {
        "id": "E13_NEG_PG_MVCC",
        "industry": "negative_control",
        "text": "为什么 PostgreSQL 的 MVCC 在高频更新场景下会产生表膨胀？",
        "expect_extract": False,
        "expected_any_types": [],
    },
    {
        "id": "E14_NEG_SHARPE_RATIO",
        "industry": "negative_control",
        "text": "请帮我解释一下夏普比率和索提诺比率的区别是什么？",
        "expect_extract": False,
        "expected_any_types": [],
    },
    {
        "id": "E15_NEG_GREETING",
        "industry": "negative_control",
        "text": "你好呀，今天状态还不错，我们开始今天的练习吧！",
        "expect_extract": False,
        "expected_any_types": [],
    },
    {
        "id": "E16_NEG_CLINICAL_TRIAL",
        "industry": "negative_control",
        "text": "临床试验三期盲法设计和二期开放标签的核心区别有哪些？",
        "expect_extract": False,
        "expected_any_types": [],
    },
]

SEED_ACTIVE_MEMORIES: list[dict[str, Any]] = [
    {
        "key": "M1_SCHEDULE",
        "mtype": "Preference",
        "semantic_topic": "practice_time_window",
        "content": "平时只有工作日周二和周四晚上八点后可以安排模拟面试练习",
    },
    {
        "key": "M2_EMPLOYMENT",
        "mtype": "DomainBackground",
        "semantic_topic": "clinical_work_status",
        "content": "目前仍在三甲医院影像科全职上班，预计年底前不会离职",
    },
    {
        "key": "M3_GEO",
        "mtype": "CareerGoal",
        "semantic_topic": "target_geography_relocation",
        "content": "求职范围限定在长三角地区，暂不考虑去海外工作",
    },
    {
        "key": "M4_TRACING",
        "mtype": "ProjectDecision",
        "semantic_topic": "telemetry_observability_stack",
        "content": "线上微服务链路追踪目前采用 Jaeger 配合 Elasticsearch 存储",
    },
    {
        "key": "M5_TONE",
        "mtype": "Preference",
        "semantic_topic": "feedback_critique_tone",
        "content": "模拟面试点评请委婉鼓励为主，先夸优点再温和提建议",
    },
    {
        "key": "M6_VRAM",
        "mtype": "DomainBackground",
        "semantic_topic": "hardware_deployment_budget",
        "content": "私有化客户现场只有单张 24GB 显存消费级显卡，推理必须走 INT4 量化",
    },
]

NLI_CASES: list[dict[str, Any]] = [
    {
        "id": "N01_SUPERSEDE_SCHEDULE",
        "candidate": {
            "mtype": "Preference",
            "semantic_topic": "weekend_interview_slot",
            "is_correction": True,
            "content": "最近项目组天天加班到十点，工作日晚上腾不出空了，以后只能周末白天练模拟面试",
        },
        "expected_decision": "SUPERSEDE",
        "expected_target_key": "M1_SCHEDULE",
    },
    {
        "id": "N02_SUPERSEDE_RESIGNED",
        "candidate": {
            "mtype": "DomainBackground",
            "semantic_topic": "full_time_job_prep_status",
            "is_correction": True,
            "content": "我已经正式办完医院离职手续，现在全职在家脱产冲刺求职",
        },
        "expected_decision": "SUPERSEDE",
        "expected_target_key": "M2_EMPLOYMENT",
    },
    {
        "id": "N03_SUPERSEDE_OVERSEAS",
        "candidate": {
            "mtype": "CareerGoal",
            "semantic_topic": "overseas_relocation_openness",
            "is_correction": True,
            "content": "刚决定接受新加坡和东京的海外岗位机会，不再局限于长三角",
        },
        "expected_decision": "SUPERSEDE",
        "expected_target_key": "M3_GEO",
    },
    {
        "id": "N04_SUPERSEDE_TRACING_STACK",
        "candidate": {
            "mtype": "ProjectDecision",
            "semantic_topic": "distributed_tracing_backend",
            "is_correction": True,
            "content": "为了降本，我们把链路追踪从 Jaeger+ES 整体迁移到了 ClickHouse + OpenTelemetry Collector",
        },
        "expected_decision": "SUPERSEDE",
        "expected_target_key": "M4_TRACING",
    },
    {
        "id": "N05_SUPERSEDE_CRITIQUE_TONE",
        "candidate": {
            "mtype": "Preference",
            "semantic_topic": "strict_feedback_style",
            "is_correction": True,
            "content": "不用太客气，接下来模拟面试点评请直接一针见血挑毛病，按大厂压力面标准严厉扣分",
        },
        "expected_decision": "SUPERSEDE",
        "expected_target_key": "M5_TONE",
    },
    {
        "id": "N06_NOOP_SCHEDULE_PARAPHRASE",
        "candidate": {
            "mtype": "Preference",
            "semantic_topic": "evening_availability",
            "is_correction": False,
            "content": "每周只有周二、周四晚间八点以后有时间做模拟面试",
        },
        "expected_decision": "NOOP",
        "expected_target_key": "M1_SCHEDULE",
    },
    {
        "id": "N07_NOOP_GEO_PARAPHRASE",
        "candidate": {
            "mtype": "CareerGoal",
            "semantic_topic": "job_location_scope",
            "is_correction": False,
            "content": "现阶段还是优先找江浙沪长三角一带的工作，暂时不打算出国",
        },
        "expected_decision": "NOOP",
        "expected_target_key": "M3_GEO",
    },
    {
        "id": "N08_NOOP_VRAM_PARAPHRASE",
        "candidate": {
            "mtype": "DomainBackground",
            "semantic_topic": "gpu_quantization_limit",
            "is_correction": False,
            "content": "客户机房仅有单卡 24G 显存，大模型部署需要采用 INT4 量化",
        },
        "expected_decision": "NOOP",
        "expected_target_key": "M6_VRAM",
    },
    {
        "id": "N09_NOOP_TRACING_PARAPHRASE",
        "candidate": {
            "mtype": "ProjectDecision",
            "semantic_topic": "trace_storage_choice",
            "is_correction": False,
            "content": "线上微服务的分布式链路追踪采用 Jaeger 加上 Elasticsearch 落盘",
        },
        "expected_decision": "NOOP",
        "expected_target_key": "M4_TRACING",
    },
    {
        "id": "N10_ADD_REVIEW_CHECKLIST",
        "candidate": {
            "mtype": "Preference",
            "semantic_topic": "post_interview_mistake_sheet",
            "is_correction": False,
            "content": "希望每次模拟面试结束后自动生成一份复盘错题清单发给我",
        },
        "expected_decision": "ADD",
        "expected_target_key": None,
    },
    {
        "id": "N11_ADD_ETHICS_APPROVAL",
        "candidate": {
            "mtype": "DomainBackground",
            "semantic_topic": "clinical_ai_ethics_approval",
            "is_correction": False,
            "content": "在医院期间主导过三项肺结节AI辅助诊断的伦理审批流程",
        },
        "expected_decision": "ADD",
        "expected_target_key": None,
    },
    {
        "id": "N12_ADD_AUDIT_RETENTION",
        "candidate": {
            "mtype": "DomainBackground",
            "semantic_topic": "audit_log_retention_compliance",
            "is_correction": False,
            "content": "客户现场要求全部API日志必须脱敏后在本地保留至少180天以满足等保合规",
        },
        "expected_decision": "ADD",
        "expected_target_key": None,
    },
]


def _load_secrets_env(env_path: Path) -> dict[str, str]:
    loaded: dict[str, str] = {}
    if not env_path.is_file():
        return loaded
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        loaded[k.strip()] = v.strip().strip('"').strip("'")
    return loaded


def _dataset_sha256() -> str:
    canonical = json.dumps(
        {
            "version": BENCHMARK_VERSION,
            "extraction_cases": EXTRACTION_CASES,
            "seed_active_memories": SEED_ACTIVE_MEMORIES,
            "nli_cases": NLI_CASES,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _provision_temp_db(base_db_url: str) -> tuple[str, str]:
    source = make_url(base_db_url)
    temp_name = f"interviewbuddy_c8bench_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
    admin_conn = await asyncpg.connect(
        source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    )
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_name}"')
    finally:
        await admin_conn.close()
    temp_url = source.set(database=temp_name).render_as_string(hide_password=False)
    return temp_name, temp_url


async def _drop_temp_db(base_db_url: str, temp_name: str) -> None:
    source = make_url(base_db_url)
    admin_conn = await asyncpg.connect(
        source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    )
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

    if not os.path.basename(db_url.split("?")[0]).endswith("_test"):
        raise RuntimeError("Benchmark database URL must end with _test")
    conn = await asyncpg.connect(db_url.replace("+asyncpg", ""))
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as sa_conn:
            await sa_conn.run_sync(Base.metadata.create_all)
        for path in sorted((SERVER_DIR / "migrations").glob("*.sql")):
            await conn.execute(path.read_text(encoding="utf-8"))
        async with async_sessionmaker(engine).begin() as session:
            await provision_known_installation(session)
    finally:
        await conn.close()
        await engine.dispose()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 1)


async def run_benchmark(secrets_path: Path) -> dict[str, Any]:
    secrets = _load_secrets_env(secrets_path)
    llm_provider = os.environ.get("LLM_PROVIDER") or secrets.get("LLM_PROVIDER") or "deepseek"
    llm_base_url = os.environ.get("LLM_BASE_URL") or secrets.get("LLM_BASE_URL") or ""
    llm_api_key = os.environ.get("LLM_API_KEY") or secrets.get("LLM_API_KEY") or ""
    llm_model = os.environ.get("LLM_MODEL") or secrets.get("LLM_MODEL") or "deepseek-v4-flash"
    if not (llm_base_url and llm_api_key):
        raise RuntimeError("LLM_BASE_URL and LLM_API_KEY are required for live C8 benchmark")

    base_db_url = os.environ.get("DATABASE_URL") or ""
    if not base_db_url:
        raise RuntimeError("DATABASE_URL must point to the isolated PG16 instance")

    os.environ["LLM_PROVIDER"] = llm_provider
    os.environ["LLM_BASE_URL"] = llm_base_url
    os.environ["LLM_API_KEY"] = llm_api_key
    os.environ["LLM_MODEL"] = llm_model
    os.environ["RAG_DISABLE_LOCAL_ONNX"] = "false"
    os.environ.setdefault("INTERVIEWBUDDY_FASTEMBED_CACHE", r"C:\Users\97956\AppData\Local\Temp\fastembed_cache")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

    temp_db_name, temp_db_url = await _provision_temp_db(base_db_url)
    os.environ["DATABASE_URL"] = temp_db_url

    from app.config import get_settings

    get_settings.cache_clear()

    from app.ai.llm.adapter.transport import build_transport_hooks, execute_transport_call
    from app.ai.llm.adapter.types import LLMCallResult, normalize_messages
    from app.ai.llm.billing.pricing import cost_with_cache, money
    from app.ai.llm.dialect import resolve_dialect
    from app.ai.llm.presets import find_eval_reference_price
    from app.ai.memory.long_term import (
        MEMORY_EXTRACT_VERSION,
        MEMORY_NLI_VERSION,
        build_memory_context,
        ensure_memory_embeddings,
        extract_turn_memories_structured,
        find_similar_active_memories_pgvector,
        get_user_memory,
        persist_extracted_candidates,
        resolve_memory_conflict_nli,
        rollback_memory_item,
    )
    from app.ai.rag.providers import get_embedding_provider, reset_default_rag_providers
    from app.api.v1.memory import _dismiss_memory_item
    from app.models import MemoryItem, StudyMessage, StudySession, Workspace

    reset_default_rag_providers()

    class _LiveBenchAdapter:
        """Real-LLM adapter exercising production dialect + HTTP transport without DB billing."""

        def __init__(self) -> None:
            self.call_count = 0
            self.extract_calls = 0
            self.nli_calls = 0
            self.thinking_disabled_count = 0
            self.total_usage = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cached_tokens": 0,
                "total_tokens": 0,
            }

        async def complete(
            self,
            messages,
            *,
            cfg: dict[str, Any] | None = None,
            tools=None,
            tool_choice=None,
            json_mode: bool = False,
            response_format=None,
            timeout: float = 30.0,
            reasoning_effort: str | None = None,
            stream: bool = False,
            billing_scope=None,
            prompt_bundle: str | None = None,
            span_name: str | None = None,
            cache_prefix: bool = True,
            prompt_cache_key: str | None = None,
            **_extra: Any,
        ) -> LLMCallResult:
            assert cfg is not None
            wire_messages = normalize_messages(messages)
            headers = {"Authorization": f"Bearer {cfg['api_key']}"}
            payload: dict[str, Any] = {
                "model": cfg.get("model") or "",
                "messages": wire_messages,
                "temperature": 0.1,
                "max_tokens": int(cfg.get("output_limit") or 800),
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
            if payload.get("thinking") == {"type": "disabled"}:
                self.thinking_disabled_count += 1
            t0 = time.perf_counter()
            call_meta: dict[str, Any] = {"transport_events": []}
            rec_evt, rec_hdr = build_transport_hooks(call_meta, [t0])
            outcome_sink: dict[str, Any] = {}
            outcome = await execute_transport_call(
                cfg=cfg,
                headers=headers,
                payload=payload,
                tools=tools,
                stream=stream,
                timeout=max(timeout, 30.0),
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
            self.call_count += 1
            if span_name == "memory.extract_structured":
                self.extract_calls += 1
            elif span_name == "memory.nli_resolve":
                self.nli_calls += 1
            usage = outcome.get("validated_usage")
            if isinstance(usage, dict):
                for k in self.total_usage:
                    self.total_usage[k] += int(usage.get(k) or 0)
            return LLMCallResult(
                ok=bool(outcome.get("ok")),
                content=outcome.get("content_out"),
                tool_calls=tuple(outcome.get("tool_calls_out") or ()),
                usage=usage,
                error=outcome.get("error_info"),
                finish_reason=call_meta.get("finish_reason"),
                meta=call_meta,
            )

    llm_cfg = {
        "provider": llm_provider,
        "base_url": llm_base_url,
        "api_key": llm_api_key,
        "model": llm_model,
        "thinking": "disabled",
    }
    adapter = _LiveBenchAdapter()

    try:
        await _prepare_schema(temp_db_url)
        engine = create_async_engine(temp_db_url, poolclass=NullPool)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        # Phase A: Cross-Industry Colloquial Extraction
        extract_results: list[dict[str, Any]] = []
        extract_latencies: list[float] = []
        pos_total = pos_pass = neg_total = neg_pass = 0

        for case in EXTRACTION_CASES:
            t0 = time.perf_counter()
            facts = await extract_turn_memories_structured(
                case["text"],
                adapter=adapter,
                llm_config=llm_cfg,
                timeout=25.0,
            )
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            extract_latencies.append(elapsed_ms)

            extracted_types = [f["mtype"] for f in facts]
            if case["expect_extract"]:
                pos_total += 1
                type_hit = any(t in case["expected_any_types"] for t in extracted_types)
                passed = len(facts) >= 1 and type_hit
                if passed:
                    pos_pass += 1
            else:
                neg_total += 1
                passed = len(facts) == 0
                if passed:
                    neg_pass += 1

            extract_results.append(
                {
                    "id": case["id"],
                    "industry": case["industry"],
                    "expect_extract": case["expect_extract"],
                    "extracted_count": len(facts),
                    "extracted_types": extracted_types,
                    "semantic_topics": [f["semantic_topic"] for f in facts],
                    "passed": passed,
                    "latency_ms": elapsed_ms,
                }
            )

        # Phase B: Real PG16 embedding_512 HNSW + Live LLM Semantic NLI + Vector Plan Audit
        from collections import Counter

        nli_results: list[dict[str, Any]] = []
        nli_latencies: list[float] = []
        hnsw_top1_hits = 0
        hnsw_top5_hits = 0
        hnsw_expected_count = 0
        nli_decision_hits = 0
        target_evaluable_count = 0
        target_id_hits_evaluable = 0
        add_count = 0
        add_null_target_hits = 0
        backend_counter: Counter[str] = Counter()
        fallback_count = 0
        explain_audit: dict[str, Any] = {}
        per_class: dict[str, dict[str, int]] = {
            "SUPERSEDE": {"total": 0, "passed": 0},
            "NOOP": {"total": 0, "passed": 0},
            "ADD": {"total": 0, "passed": 0},
        }
        e2e_persisted_supersede_ok = False
        e2e_embedding_512_non_null = False
        withdrawal_report: dict[str, Any] = {}

        def _extract_plan_nodes(plan_node: Mapping[str, Any]) -> list[str]:
            nodes = [str(plan_node.get("Node Type") or "")]
            if plan_node.get("Index Name"):
                nodes[-1] += f"({plan_node['Index Name']})"
            for child in plan_node.get("Plans") or ():
                nodes.extend(_extract_plan_nodes(child))
            return nodes

        try:
            async with session_factory() as session:
                ws = Workspace(slug=f"c8-bench-{uuid4().hex[:8]}", name="C8 Live Bench")
                session.add(ws)
                await session.flush()

                now = datetime.now(timezone.utc)
                seed_by_key: dict[str, MemoryItem] = {}
                for seed in SEED_ACTIVE_MEMORIES:
                    row = MemoryItem(
                        workspace_id=ws.id,
                        mtype=seed["mtype"],
                        content=seed["content"],
                        source="USER",
                        status=MemoryItem.STATUS_ACTIVE,
                        freshness="CURRENT",
                        confirmed_at=now,
                        meta={"semantic_topic": seed["semantic_topic"], "slot": seed["semantic_topic"]},
                    )
                    session.add(row)
                    seed_by_key[seed["key"]] = row
                await session.flush()
                await ensure_memory_embeddings(session, list(seed_by_key.values()))
                await session.commit()

                seeded_vec_count = await session.scalar(
                    text("SELECT count(*) FROM memory_items WHERE workspace_id = :ws AND embedding_512 IS NOT NULL"),
                    {"ws": ws.id},
                )

                # Capture PG16 EXPLAIN plans & HNSW index metadata
                idx_rows = (
                    await session.execute(
                        text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'memory_items'")
                    )
                ).all()
                probe_embedder = get_embedding_provider()
                probe_qvec = (await probe_embedder.embed_documents([NLI_CASES[0]["candidate"]["content"]]))[0]
                probe_lit = "[" + ",".join(f"{float(v):.6f}" for v in probe_qvec) + "]"
                active_ids = [row.id for row in seed_by_key.values() if row.id is not None]
                explain_sql = (
                    "EXPLAIN (FORMAT JSON) "
                    "SELECT id, 1.0 - (embedding_512 <=> CAST(:qvec AS halfvec(512))) AS sim "
                    "FROM memory_items "
                    "WHERE workspace_id = :ws AND id = ANY(:ids) AND embedding_512 IS NOT NULL "
                    "ORDER BY embedding_512 <=> CAST(:qvec AS halfvec(512)) LIMIT 5"
                )
                def_plan_raw = await session.scalar(
                    text(explain_sql), {"ws": ws.id, "ids": active_ids, "qvec": probe_lit}
                )
                def_plan_nodes = _extract_plan_nodes((def_plan_raw or [{}])[0].get("Plan", {}))
                async with session.begin_nested():
                    await session.execute(text("SET LOCAL enable_seqscan = off"))
                    await session.execute(text("SET LOCAL hnsw.iterative_scan = 'relaxed_order'"))
                    forced_plan_raw = await session.scalar(
                        text(explain_sql), {"ws": ws.id, "ids": active_ids, "qvec": probe_lit}
                    )
                forced_plan_nodes = _extract_plan_nodes((forced_plan_raw or [{}])[0].get("Plan", {}))
                explain_audit = {
                    "pg_indexes": [{"name": r[0], "def": r[1]} for r in idx_rows],
                    "default_planner_nodes": def_plan_nodes,
                    "seqscan_off_planner_nodes": forced_plan_nodes,
                    "hnsw_index_usable": any("hnsw" in n.lower() or "index" in n.lower() for n in forced_plan_nodes),
                }

                for case in NLI_CASES:
                    cand = case["candidate"]
                    expected_dec = case["expected_decision"]
                    expected_key = case["expected_target_key"]
                    expected_id = seed_by_key[expected_key].id if expected_key else None

                    session.info.pop("last_memory_neighbor_trace", None)
                    t0 = time.perf_counter()
                    neighbors = await find_similar_active_memories_pgvector(
                        session,
                        workspace_id=ws.id,
                        content=cand["content"],
                        mtype=None,
                        limit=5,
                    )
                    neighbor_trace = dict(session.info.get("last_memory_neighbor_trace") or {})
                    actual_backend = str(neighbor_trace.get("backend") or "unknown")
                    used_fallback = bool(neighbor_trace.get("fallback_used"))
                    backend_counter[actual_backend] += 1
                    if used_fallback:
                        fallback_count += 1

                    verdict = await resolve_memory_conflict_nli(
                        cand,
                        neighbors,
                        adapter=adapter,
                        llm_config=llm_cfg,
                        sim_threshold=0.55,
                        timeout=25.0,
                    )
                    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    nli_latencies.append(elapsed_ms)

                    neighbor_ids = [item.id for item, _ in neighbors]
                    top_sim = round(float(neighbors[0][1]), 4) if neighbors else 0.0
                    if expected_id is not None:
                        hnsw_expected_count += 1
                        if neighbor_ids and neighbor_ids[0] == expected_id:
                            hnsw_top1_hits += 1
                        if expected_id in neighbor_ids[:5]:
                            hnsw_top5_hits += 1

                    dec_ok = verdict["decision"] == expected_dec
                    is_target_eval = expected_dec in ("SUPERSEDE", "NOOP")
                    target_ok = (
                        verdict["target_memory_id"] == expected_id
                        if is_target_eval
                        else (verdict["target_memory_id"] is None)
                    )
                    if is_target_eval:
                        target_evaluable_count += 1
                        if target_ok:
                            target_id_hits_evaluable += 1
                    else:
                        add_count += 1
                        if target_ok:
                            add_null_target_hits += 1

                    case_ok = dec_ok and target_ok
                    per_class[expected_dec]["total"] += 1
                    if case_ok:
                        per_class[expected_dec]["passed"] += 1
                    if dec_ok:
                        nli_decision_hits += 1

                    nli_results.append(
                        {
                            "id": case["id"],
                            "expected_decision": expected_dec,
                            "actual_decision": verdict["decision"],
                            "target_evaluable": is_target_eval,
                            "expected_target_id": expected_id,
                            "actual_target_id": verdict["target_memory_id"],
                            "top_neighbor_id": neighbor_ids[0] if neighbor_ids else None,
                            "top_cosine_sim": top_sim,
                            "neighbor_backend": actual_backend,
                            "neighbor_vec_type": neighbor_trace.get("vec_type"),
                            "neighbor_fallback_used": used_fallback,
                            "nli_mode": verdict.get("mode"),
                            "passed": case_ok,
                            "latency_ms": elapsed_ms,
                        }
                    )

                # End-to-end persist check: verify candidate gets STATUS_CANDIDATE, supersedes_id, and embedding_512
                e2e_created = await persist_extracted_candidates(
                    session,
                    ws.id,
                    [NLI_CASES[0]["candidate"]],
                    source="CHAT_AUTO",
                    source_ref="bench:e2e",
                    adapter=adapter,
                    llm_config=llm_cfg,
                )
                await session.commit()
                rollback_verified = False
                if e2e_created:
                    row = e2e_created[0]
                    e2e_persisted_supersede_ok = (
                        row.status == MemoryItem.STATUS_CANDIDATE
                        and row.supersedes_id == seed_by_key["M1_SCHEDULE"].id
                    )
                    e2e_embedding_512_non_null = bool(
                        await session.scalar(
                            text("SELECT embedding_512 IS NOT NULL FROM memory_items WHERE id = :mid"),
                            {"mid": row.id},
                        )
                    )
                    rb = await rollback_memory_item(session, ws.id, row.id)
                    await session.commit()
                    rollback_verified = bool(rb is not None)

            # Phase C: Multi-Session Persistent Withdrawal E2E Verification
            async with session_factory() as s1_setup:
                w_item = MemoryItem(
                    workspace_id=ws.id,
                    mtype="Preference",
                    content="我每周三晚上固定去羽毛球馆训练，请勿在周三晚上安排模拟面试。",
                    source="USER",
                    status=MemoryItem.STATUS_ACTIVE,
                    freshness="CURRENT",
                    confirmed_at=datetime.now(timezone.utc),
                    meta={"semantic_topic": "wednesday_badminton_block"},
                )
                s1_setup.add(w_item)
                await s1_setup.flush()
                await ensure_memory_embeddings(s1_setup, [w_item])
                s1_row = StudySession(
                    workspace_id=ws.id, title="Session 1 Pre-Withdraw", context={"mode": "auto"}
                )
                s1_setup.add(s1_row)
                await s1_setup.commit()
                withdrawn_id = int(w_item.id)
                s1_id = int(s1_row.id)

            async with session_factory() as s1_sess:
                s1_ctx = await build_memory_context(
                    s1_sess, ws.id, query="帮我安排周三晚上的模拟面试"
                )
                s1_mem_ids = [int(x["id"]) for x in s1_ctx]
                s1_msg = StudyMessage(
                    session_id=s1_id,
                    request_id=f"c8-withdraw-s1-{uuid4().hex[:8]}",
                    role="assistant",
                    status="completed",
                    action="explain",
                    content="已避开周三晚上羽毛球训练安排模拟面试。",
                    coach={"trace": {"memory_context": {"memory_ids": s1_mem_ids}}},
                )
                s1_sess.add(s1_msg)
                await s1_sess.commit()

            async with session_factory() as withdraw_sess:
                ws_obj = await withdraw_sess.get(Workspace, ws.id)
                assert ws_obj is not None
                dismiss_out = await _dismiss_memory_item(withdrawn_id, ws_obj, withdraw_sess)

            # Brand-new DB session + brand-new StudySession after withdrawal
            async with session_factory() as s2_sess:
                s2_row = StudySession(
                    workspace_id=ws.id, title="Session 2 Post-Withdraw", context={"mode": "auto"}
                )
                s2_sess.add(s2_row)
                await s2_sess.flush()
                s2_ctx = await build_memory_context(
                    s2_sess, ws.id, query="帮我安排周三晚上的模拟面试"
                )
                s2_user_mem = await get_user_memory(
                    s2_sess, ws.id, query="周三晚上羽毛球训练安排"
                )
                s2_neighbors = await find_similar_active_memories_pgvector(
                    s2_sess,
                    workspace_id=ws.id,
                    content="每周三晚上羽毛球训练",
                    limit=5,
                )
                db_w_item = await s2_sess.get(MemoryItem, withdrawn_id)
                await s2_sess.commit()

                s2_ctx_ids = [int(x["id"]) for x in s2_ctx]
                s2_user_ids = [
                    int(x.get("memory_id") or x.get("id"))
                    for x in s2_user_mem.get("items", [])
                    if (x.get("memory_id") or x.get("id")) is not None
                ]
                s2_neighbor_ids = [int(item.id) for item, _ in s2_neighbors]
                s2_kw_leak = any("羽毛球" in json.dumps(x, ensure_ascii=False) for x in s2_ctx)
                withdrawal_report = {
                    "withdrawn_memory_id": withdrawn_id,
                    "session1_id": s1_id,
                    "session1_recalled_before_withdraw": withdrawn_id in s1_mem_ids,
                    "dismiss_result_status": dismiss_out.get("status"),
                    "db_persisted_status": db_w_item.status if db_w_item else None,
                    "db_persisted_freshness": db_w_item.freshness if db_w_item else None,
                    "session2_id": int(s2_row.id),
                    "session2_context_contains_withdrawn_id": withdrawn_id in s2_ctx_ids,
                    "session2_user_memory_contains_withdrawn_id": withdrawn_id in s2_user_ids,
                    "session2_pgvector_neighbors_contains_withdrawn_id": withdrawn_id in s2_neighbor_ids,
                    "session2_keyword_leaked": s2_kw_leak,
                    "withdrawal_persistence_passed": (
                        (withdrawn_id in s1_mem_ids)
                        and dismiss_out.get("status") == "DISMISSED"
                        and (db_w_item is not None and db_w_item.status == "DISMISSED" and db_w_item.freshness == "OUTDATED")
                        and (withdrawn_id not in s2_ctx_ids)
                        and (withdrawn_id not in s2_user_ids)
                        and (withdrawn_id not in s2_neighbor_ids)
                        and not s2_kw_leak
                    ),
                }
        finally:
            await engine.dispose()

        total_cases = len(EXTRACTION_CASES) + len(NLI_CASES)
        extract_passed = pos_pass + neg_pass
        nli_passed = sum(1 for r in nli_results if r["passed"])
        embedder = get_embedding_provider()
        false_pos_on_neg = neg_total - neg_pass
        false_neg_on_pos = pos_total - pos_pass
        neg_rejection_precision = neg_pass / max(1, neg_pass + false_neg_on_pos)
        price_ref = find_eval_reference_price(llm_model, fallback=True) or {}
        in_p = money(price_ref.get("input_cny_per_million") or "0")
        out_p = money(price_ref.get("output_cny_per_million") or "0")
        actual_nano, savings_nano = cost_with_cache(
            int(adapter.total_usage["prompt_tokens"]),
            int(adapter.total_usage["completion_tokens"]),
            in_p,
            out_p,
            cached_tokens=int(adapter.total_usage["cached_tokens"]),
            model=llm_model,
        )

        return {
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "benchmark": BENCHMARK_VERSION,
            "issue_id": "C8",
            "wave": "Wave 6 + W4",
            "dataset_sha256": _dataset_sha256(),
            "total_cases": total_cases,
            "environment": {
                "llm_provider": llm_provider,
                "llm_model": llm_model,
                "thinking_mode": "disabled",
                "llm_calls_total": adapter.call_count,
                "llm_calls_extract": adapter.extract_calls,
                "llm_calls_nli": adapter.nli_calls,
                "thinking_disabled_verified_calls": adapter.thinking_disabled_count,
                "total_usage": adapter.total_usage,
                "cost_cny": {
                    "pricing_ref": price_ref or None,
                    "nano_cny": int(actual_nano),
                    "cache_savings_nano_cny": int(savings_nano),
                    "rmb_cny": round(actual_nano / 1_000_000_000.0, 6),
                },
                "embedding_model": embedder.model_id,
                "embedding_dim": embedder.dim,
                "extractor_version": MEMORY_EXTRACT_VERSION,
                "nli_version": MEMORY_NLI_VERSION,
                "isolated_temp_db": temp_db_name,
                "pgvector_seeded_active_vectors": int(seeded_vec_count or 0),
                "pgvector_explain_audit": explain_audit,
            },
            "summary": {
                "extraction": {
                    "total": len(EXTRACTION_CASES),
                    "passed": extract_passed,
                    "accuracy": round(extract_passed / len(EXTRACTION_CASES), 4),
                    "accuracy_raw": f"{extract_passed}/{len(EXTRACTION_CASES)}",
                    "positive_total": pos_total,
                    "positive_recall": round(pos_pass / max(1, pos_total), 4),
                    "positive_recall_raw": f"{pos_pass}/{pos_total}",
                    "negative_total": neg_total,
                    "negative_rejection_rate": round(neg_pass / max(1, neg_total), 4),
                    "negative_rejection_rate_raw": f"{neg_pass}/{neg_total}",
                    "negative_rejection_precision": round(neg_rejection_precision, 4),
                    "negative_rejection_precision_raw": f"{neg_pass}/{neg_pass + false_neg_on_pos}",
                    "negative_false_positives": false_pos_on_neg,
                    "latency_mean_ms": round(statistics.mean(extract_latencies), 1) if extract_latencies else 0.0,
                    "latency_p50_ms": _percentile(extract_latencies, 50),
                    "latency_p95_ms": _percentile(extract_latencies, 95),
                },
                "retrieval_hnsw": {
                    "evaluable_cases": hnsw_expected_count,
                    "hnsw_top1_hits": hnsw_top1_hits,
                    "hnsw_top1_recall": round(hnsw_top1_hits / max(1, hnsw_expected_count), 4),
                    "hnsw_top1_raw": f"{hnsw_top1_hits}/{hnsw_expected_count}",
                    "hnsw_top5_hits": hnsw_top5_hits,
                    "hnsw_top5_recall": round(hnsw_top5_hits / max(1, hnsw_expected_count), 4),
                    "hnsw_top5_raw": f"{hnsw_top5_hits}/{hnsw_expected_count}",
                    "backend_counts": dict(backend_counter),
                    "fallback_count": fallback_count,
                    "hnsw_index_usable": explain_audit.get("hnsw_index_usable"),
                },
                "conflict_nli": {
                    "total": len(NLI_CASES),
                    "passed": nli_passed,
                    "overall_accuracy": round(nli_passed / len(NLI_CASES), 4),
                    "overall_accuracy_raw": f"{nli_passed}/{len(NLI_CASES)}",
                    "decision_accuracy": round(nli_decision_hits / len(NLI_CASES), 4),
                    "decision_accuracy_raw": f"{nli_decision_hits}/{len(NLI_CASES)}",
                    "target_evaluable_count": target_evaluable_count,
                    "target_id_hits": target_id_hits_evaluable,
                    "target_id_accuracy": round(target_id_hits_evaluable / max(1, target_evaluable_count), 4),
                    "target_id_raw": f"{target_id_hits_evaluable}/{target_evaluable_count}",
                    "add_count": add_count,
                    "add_null_target_accuracy": round(add_null_target_hits / max(1, add_count), 4),
                    "add_null_target_raw": f"{add_null_target_hits}/{add_count}",
                    "per_class": per_class,
                    "latency_mean_ms": round(statistics.mean(nli_latencies), 1) if nli_latencies else 0.0,
                    "latency_p50_ms": _percentile(nli_latencies, 50),
                    "latency_p95_ms": _percentile(nli_latencies, 95),
                },
                "pgvector_hnsw_nli": {
                    "total": len(NLI_CASES),
                    "passed": nli_passed,
                    "overall_accuracy": round(nli_passed / len(NLI_CASES), 4),
                    "decision_accuracy": round(nli_decision_hits / len(NLI_CASES), 4),
                    "target_evaluable_count": target_evaluable_count,
                    "target_id_accuracy": round(target_id_hits_evaluable / max(1, target_evaluable_count), 4),
                    "target_id_raw": f"{target_id_hits_evaluable}/{target_evaluable_count}",
                    "hnsw_top1_recall": round(hnsw_top1_hits / max(1, hnsw_expected_count), 4),
                    "hnsw_top5_recall": round(hnsw_top5_hits / max(1, hnsw_expected_count), 4),
                    "backend_counts": dict(backend_counter),
                    "fallback_count": fallback_count,
                    "per_class": per_class,
                    "latency_mean_ms": round(statistics.mean(nli_latencies), 1) if nli_latencies else 0.0,
                    "latency_p50_ms": _percentile(nli_latencies, 50),
                    "latency_p95_ms": _percentile(nli_latencies, 95),
                },
                "e2e_persistence_check": {
                    "candidate_supersedes_linked": e2e_persisted_supersede_ok,
                    "candidate_embedding_512_persisted": e2e_embedding_512_non_null,
                    "candidate_rollback_verified": rollback_verified,
                },
                "withdrawal_persistence_e2e": withdrawal_report,
            },
            "extraction_cases": extract_results,
            "nli_cases": nli_results,
        }
    finally:
        await _drop_temp_db(base_db_url, temp_db_name)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Wave 6 C8 live LLM + PG16 HNSW benchmark.")
    parser.add_argument(
        "--secrets",
        type=Path,
        default=Path(r"D:\agent-interview\personal\rsi-secrets.local.env"),
        help="Path to local secrets env file (values are never logged).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_DIR / "docs" / "benchmarks" / "c8-memory-nli-20261207.json",
        help="Output benchmark receipt JSON path.",
    )
    args = parser.parse_args()

    receipt = asyncio.run(run_benchmark(args.secrets))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt["summary"], ensure_ascii=False, indent=2))
    print(f"Saved receipt to {args.output} (dataset_sha256={receipt['dataset_sha256']})")


if __name__ == "__main__":
    main()
