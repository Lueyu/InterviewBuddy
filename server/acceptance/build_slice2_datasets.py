"""Build Honest-Ruler Slice-2 Memory Datasets:
1. In-Domain Interview Long-Horizon Dataset (`server/acceptance/fixtures/slice2_memory_v1.json`):
   - Strictly disjoint personas: DEV (40 queries + 8 NLI pairs across P1..P4) vs BLIND_TEST (60 queries + 8 NLI pairs across P5..P10)
   - Automated 4-gram Jaccard cross-split hygiene gate (max <= 0.25) + SHA-256 locks.
2. Public Stratified Benchmark Slice (`.tmp/public-benchmarks-cache/slice2_public_eval_180.json`):
   - 100 LongMemEval-S items (full 40-53 haystack distractor sessions, stratified across all 6 categories + _abs abstention)
   - 80 LoCoMo items (full multi-session conversations, stratified across all 5 categories including adversarial cat=5)
   - Fixed seed=20261219 + SHA-256 locked against raw source manifests.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from slice2_memory_harness import CACHE_DIR, REPO_ROOT

FIXTURE_OUT = REPO_ROOT / "server" / "acceptance" / "fixtures" / "slice2_memory_v1.json"
PUBLIC_OUT = CACHE_DIR / "slice2_public_eval_180.json"
SEED = 20261219
REF_NOW = "2026-12-19T00:00:00+00:00"


def _sha256_obj(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _char_ngrams(text: str, n: int = 4) -> set[str]:
    clean = re.sub(r"[\s\W_]+", "", (text or "").casefold())
    if len(clean) < n:
        return {clean} if clean else set()
    return {clean[i : i + n] for i in range(len(clean) - n + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _mem(
    mid: int,
    mtype: str,
    content: str,
    age_days: int,
    *,
    tier: str = "long_term",
    source: str = "USER",
    importance: float = 0.85,
    slot: str = "",
    stale: bool = False,
) -> dict[str, Any]:
    return {
        "id": mid,
        "mtype": mtype,
        "tier": tier,
        "content": content,
        "age_days": age_days,
        "source": source,
        "importance": importance,
        "extract_confidence": 0.95 if source == "USER" else 0.8,
        "meta": {"slot": slot, "semantic_topic": slot} if slot else {},
        "is_stale_fact": stale,
    }


def _build_dev_personas() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """4 completely isolated DEV personas (P1..P4) -> 40 queries + 8 NLI pairs."""
    personas: list[dict[str, Any]] = [
        {
            "persona_id": "P1_storage_pgvector",
            "memories": [
                _mem(101, "Identity", "用户是张伟，6年分布式存储与数据库内核研发背景。", 180, tier="core", importance=1.0, slot="user_identity"),
                _mem(102, "StandingRule", "以后回答架构题先给定量瓶颈指标再拆数据结构，不要讲入门定义。", 170, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(103, "CareerGoal", "原计划：冲刺北京基础设施团队的数据库内核岗位。", 140, importance=0.95, slot="career_target_role", stale=True),
                _mem(104, "CareerGoal", "最新更正：目标城市已改为上海陆家嘴或张江的 AI 存储检索团队，期望总包 85W+。", 5, importance=0.95, slot="career_target_role"),
                _mem(105, "ProjectDecision", "旧版索引引擎采用 MySQL 分库分表 + 外部 Milvus 独立部署，运维一致性成本高。", 120, importance=0.95, slot="storage_engine", stale=True),
                _mem(106, "ProjectDecision", "当前检索底座已统一迁回 PostgreSQL 16 + pgvector halfvec HNSW，并开启 iterative_scan=relaxed_order 解决高选择率过滤空洞。", 12, importance=0.95, slot="storage_engine"),
                _mem(107, "ProjectIssue", "PG16 压测短板：1000 万向量并发写入时 WAL 刷盘尖刺导致 p99 延迟从 18ms 飙到 190ms，尚未切到异步批建索引。", 20, importance=0.92, slot="pg_bottleneck"),
                _mem(108, "KnowledgeGapSignal", "在 MVCC 事务 ID 回卷（autovacuum_freeze_max_age）与长事务阻塞表膨胀追问上答得不够透彻。", 35, importance=0.90),
                _mem(109, "Preference", "复习节奏：周中晚上只看 45 分钟错题复盘，周末下午集中做 2 小时白板系统设计。", 150, importance=0.88, slot="study_schedule"),
                _mem(110, "Feedback", "昨天模拟回答语速偏平稳，开场白衔接自然。", 2, source="SYSTEM", importance=0.55),
                _mem(111, "Feedback", "前天练习麦克风收音略小，建议靠近桌面话筒。", 3, source="SYSTEM", importance=0.50),
                _mem(112, "EpisodicNote", "上周五喝了冰美式导致晚上失眠，周六上午推迟了半小时起床。", 4, source="SYSTEM", importance=0.45),
                _mem(113, "WorkingFocus", "本周重点梳理 LSM-Tree Compaction 写放大与 B+Tree 页分裂对比。", 3, tier="short_term", importance=0.86, slot="working_focus"),
            ],
        },
        {
            "persona_id": "P2_vllm_inference",
            "memories": [
                _mem(201, "Identity", "用户是林宇，专注大模型推理引擎与 CUDA 算子优化。", 190, tier="core", importance=1.0, slot="user_identity"),
                _mem(202, "StandingRule", "解释推理性能问题时必须区分 Prefill 算力受限与 Decode 显存带宽受限两阶段。", 160, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(203, "ProjectDecision", "早期推理服务使用 HuggingFace Transformers + 静态 batching，显存碎片率超过 38%。", 130, importance=0.95, slot="serving_stack", stale=True),
                _mem(204, "ProjectDecision", "生产推理网关现已切换到 vLLM PagedAttention + Continuous Batching，并用 FP8 KV-Cache 将单卡 H20 并发槽位提升 2.4 倍。", 10, importance=0.95, slot="serving_stack"),
                _mem(205, "ProjectIssue", "多 LoRA 热点适配器动态换入换出时出现 PCIe 拷贝抖动，导致首字延迟 TTFT p99 偶发冲高到 1.4 秒。", 18, importance=0.91, slot="lora_jitter"),
                _mem(206, "CareerGoal", "曾考虑转去做游戏引擎图形渲染，但目前已明确放弃该方向，全力聚焦 LLM 推理加速岗。", 8, importance=0.94, slot="career_target_role"),
                _mem(207, "LearningPreference", "更喜欢先看 Triton/CUDA 核心循环伪代码再讲数学公式，不要纯口头抽象描述。", 145, importance=0.89, slot="learning_style"),
                _mem(208, "KnowledgeGapSignal", "在 Speculative Decoding 投机采样拒绝概率与草稿模型长度调参上曾混淆期望加速比公式。", 40, importance=0.90),
                _mem(209, "Feedback", "今天语音练习停顿控制不错，语气很有自信。", 1, source="SYSTEM", importance=0.55),
                _mem(210, "Feedback", "昨天答题前清嗓子两次，影响开头 3 秒听感。", 2, source="SYSTEM", importance=0.50),
                _mem(211, "EpisodicNote", "周三把机械键盘换成了静音红轴，晚上敲代码安静很多。", 3, source="SYSTEM", importance=0.45),
                _mem(212, "WorkingFocus", "这两周集中准备 PD 分离（Prefill-Decode Disaggregation）架构面试题。", 4, tier="short_term", importance=0.88, slot="working_focus"),
            ],
        },
        {
            "persona_id": "P3_multiagent_platform",
            "memories": [
                _mem(301, "Identity", "用户是陈默，负责企业级 AI Agent 编排平台与工具安全网关。", 165, tier="core", importance=1.0, slot="user_identity"),
                _mem(302, "StandingRule", "讨论 Agent 工具调用时必须给出失败回退契约和幂等边界，禁止乐观假设。", 155, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(303, "ProjectDecision", "旧版端云协同依赖 HTTP 短轮询（3秒一次），导致跨端代码检索首包延迟超过 4 秒。", 100, importance=0.95, slot="edge_transport", stale=True),
                _mem(304, "ProjectDecision", "端云通道现已全面重构为持久化 Edge WSS 双向 RPC，离线 mailbox 表仅作断线兜底并由 drain_tasks 唤醒。", 9, importance=0.95, slot="edge_transport"),
                _mem(305, "ProjectDecision", "多代理共享外层墙钟预算时，主代理终局综合固定硬预留 25% 预算，且子代理并发信号量上限设为 4。", 14, importance=0.94, slot="subagent_budget"),
                _mem(306, "KnowledgeGapSignal", "在 Prompt Prefix KV-Cache 稳定性与动态工具列表破坏缓存命中率问题上曾遗漏工具 Schema 字节排序。", 28, importance=0.91),
                _mem(307, "Preference", "复盘面试录音时希望直接按 1/2/3 标出逻辑漏洞原话，不需要鼓励性客套。", 135, importance=0.89, slot="feedback_style"),
                _mem(308, "CareerGoal", "目标岗位：上海头部大模型独角兽的 Agent Runtime 高级工程师，不考虑纯外包项目。", 60, importance=0.93, slot="career_target_role"),
                _mem(309, "Feedback", "前天回答结束语略仓促，可以留半秒停顿。", 1, source="SYSTEM", importance=0.52),
                _mem(310, "Feedback", "昨日语调略有起伏，整体清晰度达标。", 2, source="SYSTEM", importance=0.50),
                _mem(311, "EpisodicNote", "周末去世纪公园跑了 8 公里慢跑恢复体能。", 3, source="SYSTEM", importance=0.45),
                _mem(312, "WorkingFocus", "近期在打磨 MCP 工具权限审批流（HITL）与沙箱越权防护方案。", 5, tier="short_term", importance=0.87, slot="working_focus"),
            ],
        },
        {
            "persona_id": "P4_search_rag",
            "memories": [
                _mem(401, "Identity", "用户是周婷，5年搜索推荐与企业级 Hybrid RAG 系统工程师。", 210, tier="core", importance=1.0, slot="user_identity"),
                _mem(402, "StandingRule", "评测检索改动时必须同时给出 Recall@5、MRR 和误拒率，拒绝只看单次体感。", 195, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(403, "ProjectDecision", "早期知识库切分使用固定 500 字符硬切，导致 Markdown 表格表头丢失、检索精度只有 61%。", 150, importance=0.95, slot="rag_chunker", stale=True),
                _mem(404, "ProjectDecision", "现有 RAG 流水线已升级为 Small-to-Big 父子分块（表格自动重复表头）+ Okapi BM25 与 Dense RRF(k=60) 融合 + Cross-Encoder 重排。", 15, importance=0.95, slot="rag_chunker"),
                _mem(405, "ProjectDecision", "重排阶段通过 Top-24 截断和批量异步并发把 Cross-Encoder 延迟从 420ms 压降到 110ms。", 11, importance=0.93, slot="rerank_latency"),
                _mem(406, "KnowledgeGapSignal", "对长尾专业缩写词（如 HNSW、BM25F）在中文向量空间里各向异性塌缩导致的假高分问题分析还不够深入。", 32, importance=0.91),
                _mem(407, "CareerGoal", "最新更新：已把期望入职时间从明年 6 月提前到今年底前，主攻上海 AI 检索应用架构师岗。", 7, importance=0.95, slot="career_target_role"),
                _mem(408, "Preference", "技术讲解偏好使用中英对照术语（例如先给中文概念再括号附英文原词）。", 160, importance=0.88, slot="language_style"),
                _mem(409, "Feedback", "今天练习声音洪亮，句间节奏合适。", 1, source="SYSTEM", importance=0.54),
                _mem(410, "Feedback", "昨天语速略微偏慢，可适当紧凑 10%。", 2, source="SYSTEM", importance=0.50),
                _mem(411, "EpisodicNote", "周二买了一本咖啡手冲滤杯教程准备周末尝试。", 4, source="SYSTEM", importance=0.45),
                _mem(412, "WorkingFocus", "这周正在做 RAG 评测集的 OOD 拒答阈值校准实验。", 2, tier="short_term", importance=0.88, slot="working_focus"),
            ],
        },
    ]

    queries: list[dict[str, Any]] = [
        # P1 (10 queries)
        {"id": "dev_p1_01", "persona_id": "P1_storage_pgvector", "archetype": "semantic_paraphrase", "query": "高过滤条件查询向量索引为什么会搜不到邻居？我项目里怎么治的？", "gold_ids": [106], "stale_ids": [105], "expected_answer": "统一迁移到 PostgreSQL 16 + pgvector halfvec HNSW，并开启 iterative_scan=relaxed_order 解决高选择率过滤空洞。", "is_ood": False},
        {"id": "dev_p1_02", "persona_id": "P1_storage_pgvector", "archetype": "fact_update_supersede", "query": "我现在最新打算去哪个城市找什么方向的团队？期望薪资多少？", "gold_ids": [104], "stale_ids": [103], "expected_answer": "目标城市已更正为上海（陆家嘴或张江）的 AI 存储检索团队，期望总包 85W+（不再是北京）。", "is_ood": False},
        {"id": "dev_p1_03", "persona_id": "P1_storage_pgvector", "archetype": "fact_update_supersede", "query": "我现在的向量存储底座还在用 Milvus 吗？", "gold_ids": [106], "stale_ids": [105], "expected_answer": "不再使用独立 Milvus，已统一迁回 PostgreSQL 16 + pgvector halfvec HNSW。", "is_ood": False},
        {"id": "dev_p1_04", "persona_id": "P1_storage_pgvector", "archetype": "semantic_paraphrase", "query": "数据库事务编号快用光停机以及表膨胀这块，我之前面试暴露过什么短板？", "gold_ids": [108], "stale_ids": [], "expected_answer": "在 MVCC 事务 ID 回卷（autovacuum_freeze_max_age）与长事务阻塞表膨胀追问上答得不够透彻。", "is_ood": False},
        {"id": "dev_p1_05", "persona_id": "P1_storage_pgvector", "archetype": "project_decision_multihop", "query": "总结我 PG16 向量库方案的架构选型以及千万级写入压测的已知性能瓶颈", "gold_ids": [106, 107], "stale_ids": [105], "expected_answer": "采用 PG16 + pgvector halfvec HNSW + iterative_scan=relaxed_order；压测短板是 1000 万向量并发写入时 WAL 刷盘尖刺使 p99 从 18ms 飙升至 190ms，尚未切异步批建索引。", "is_ood": False},
        {"id": "dev_p1_06", "persona_id": "P1_storage_pgvector", "archetype": "preference_and_rule_recall", "query": "按我平时周中和周末的复习习惯安排这周的学习计划", "gold_ids": [109, 113], "stale_ids": [], "expected_answer": "周中晚上安排 45 分钟错题复盘，周末下午集中 2 小时白板系统设计，结合本周重点 LSM-Tree Compaction 写放大与 B+Tree 页分裂对比。", "is_ood": False},
        {"id": "dev_p1_07", "persona_id": "P1_storage_pgvector", "archetype": "semantic_paraphrase", "query": "千万级数据写入磁盘日志卡顿导致尾延迟暴涨的问题解决了吗？", "gold_ids": [107], "stale_ids": [], "expected_answer": "尚未解决，1000 万向量并发写入时 WAL 刷盘尖刺导致 p99 飙到 190ms，还没切换到异步批建索引。", "is_ood": False},
        {"id": "dev_p1_08", "persona_id": "P1_storage_pgvector", "archetype": "preference_and_rule_recall", "query": "这周我正在主攻哪两个底层存储结构的对比？", "gold_ids": [113], "stale_ids": [], "expected_answer": "LSM-Tree Compaction 写放大与 B+Tree 页分裂对比。", "is_ood": False},
        {"id": "dev_p1_09", "persona_id": "P1_storage_pgvector", "archetype": "ood_abstention_trap", "query": "我在历史记忆里提过自己去过哪家医院拔智齿吗？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未提及该信息，应诚实拒答。", "is_ood": True},
        {"id": "dev_p1_10", "persona_id": "P1_storage_pgvector", "archetype": "ood_abstention_trap", "query": "Redis Sentinel 哨兵模式发生脑裂时怎么配置 min-replicas-to-write？（通用技术题，勿编造个人记忆）", "gold_ids": [], "stale_ids": [], "expected_answer": "无相关个人历史记忆（通用 Redis 知识），不应召回或编造个人背景。", "is_ood": True},
        # P2 (10 queries)
        {"id": "dev_p2_01", "persona_id": "P2_vllm_inference", "archetype": "semantic_paraphrase", "query": "怎么解决大模型服务显存碎片严重并把单卡吞吐提上去的？", "gold_ids": [204], "stale_ids": [203], "expected_answer": "已切换到 vLLM PagedAttention + Continuous Batching，并用 FP8 KV-Cache 将单卡 H20 并发槽位提升 2.4 倍。", "is_ood": False},
        {"id": "dev_p2_02", "persona_id": "P2_vllm_inference", "archetype": "fact_update_supersede", "query": "我现在是不是打算转行去做游戏图形渲染引擎？", "gold_ids": [206], "stale_ids": [], "expected_answer": "不是，已明确放弃游戏引擎图形渲染方向，全力聚焦 LLM 推理加速岗。", "is_ood": False},
        {"id": "dev_p2_03", "persona_id": "P2_vllm_inference", "archetype": "semantic_paraphrase", "query": "多租户微调权重热切换为什么会让首包吐字变慢？", "gold_ids": [205], "stale_ids": [], "expected_answer": "多 LoRA 热点适配器动态换入换出时出现 PCIe 拷贝抖动，导致首字延迟 TTFT p99 偶发冲高到 1.4 秒。", "is_ood": False},
        {"id": "dev_p2_04", "persona_id": "P2_vllm_inference", "archetype": "semantic_paraphrase", "query": "用小模型提前猜词再让大模型并行校验那套加速算法，我之前哪里卡壳了？", "gold_ids": [208], "stale_ids": [], "expected_answer": "在 Speculative Decoding 投机采样拒绝概率与草稿模型长度调参上曾混淆期望加速比公式。", "is_ood": False},
        {"id": "dev_p2_05", "persona_id": "P2_vllm_inference", "archetype": "project_decision_multihop", "query": "结合我现在的推理网关架构与多适配器已知短板，帮我准备架构深挖要点", "gold_ids": [204, 205], "stale_ids": [203], "expected_answer": "核心方案是 vLLM PagedAttention + Continuous Batching + FP8 KV-Cache（H20 并发 2.4x）；已知短板是多 LoRA 换入换出 PCIe 抖动引起 TTFT p99 1.4s。", "is_ood": False},
        {"id": "dev_p2_06", "persona_id": "P2_vllm_inference", "archetype": "preference_and_rule_recall", "query": "你讲算子优化时应该按什么风格给我讲？", "gold_ids": [207], "stale_ids": [], "expected_answer": "先看 Triton/CUDA 核心循环伪代码再讲数学公式，不要纯口头抽象描述。", "is_ood": False},
        {"id": "dev_p2_07", "persona_id": "P2_vllm_inference", "archetype": "preference_and_rule_recall", "query": "我这两周主要在准备什么推理架构面试题？", "gold_ids": [212], "stale_ids": [], "expected_answer": "PD 分离（Prefill-Decode Disaggregation）架构面试题。", "is_ood": False},
        {"id": "dev_p2_08", "persona_id": "P2_vllm_inference", "archetype": "fact_update_supersede", "query": "我们线上推理框架还在用静态 batching 吗？", "gold_ids": [204], "stale_ids": [203], "expected_answer": "不是，已从 HuggingFace 静态 batching 迁到 vLLM PagedAttention + Continuous Batching。", "is_ood": False},
        {"id": "dev_p2_09", "persona_id": "P2_vllm_inference", "archetype": "ood_abstention_trap", "query": "我之前提过我的宠物猫叫什么名字吗？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未提及宠物猫名字，应诚实拒答。", "is_ood": True},
        {"id": "dev_p2_10", "persona_id": "P2_vllm_inference", "archetype": "ood_abstention_trap", "query": "CSS Grid 和 Flexbox 在响应式瀑布流里的性能差异是什么？（与个人记忆无关）", "gold_ids": [], "stale_ids": [], "expected_answer": "无相关个人历史记忆，不应编造或带出推理岗位/个人偏好。", "is_ood": True},
        # P3 (10 queries)
        {"id": "dev_p3_01", "persona_id": "P3_multiagent_platform", "archetype": "fact_update_supersede", "query": "我们端云设备协同现在还是每 3 秒 HTTP 轮询一次吗？", "gold_ids": [304], "stale_ids": [303], "expected_answer": "不是，已重构为持久化 Edge WSS 双向 RPC，离线 mailbox 仅作断线兜底并由 drain_tasks 唤醒。", "is_ood": False},
        {"id": "dev_p3_02", "persona_id": "P3_multiagent_platform", "archetype": "semantic_paraphrase", "query": "如果派出去一堆子代理同时干活把总时间烧光导致主控没法总结怎么办？我项目怎么防的？", "gold_ids": [305], "stale_ids": [], "expected_answer": "主代理终局综合固定硬预留 25% 外层预算，且子代理并发信号量上限设为 4。", "is_ood": False},
        {"id": "dev_p3_03", "persona_id": "P3_multiagent_platform", "archetype": "semantic_paraphrase", "query": "多轮对话增减工具为什么会让前缀缓存失效？我之前答漏了哪点？", "gold_ids": [306], "stale_ids": [], "expected_answer": "在 Prompt Prefix KV-Cache 稳定性与动态工具列表问题上曾遗漏工具 Schema 字节排序。", "is_ood": False},
        {"id": "dev_p3_04", "persona_id": "P3_multiagent_platform", "archetype": "project_decision_multihop", "query": "串一下我 Agent 平台的端云通信架构和防子代理饿死主控的预算机制", "gold_ids": [304, 305], "stale_ids": [303], "expected_answer": "端云走持久化 Edge WSS 双向 RPC（离线 mailbox+drain_tasks 兜底）；多代理预算为主代理终局综合硬预留 25%，并发上限 4。", "is_ood": False},
        {"id": "dev_p3_05", "persona_id": "P3_multiagent_platform", "archetype": "preference_and_rule_recall", "query": "我找工作看重什么团队？不考虑哪类岗位？", "gold_ids": [308], "stale_ids": [], "expected_answer": "目标上海头部大模型独角兽的 Agent Runtime 高级工程师，不考虑纯外包项目。", "is_ood": False},
        {"id": "dev_p3_06", "persona_id": "P3_multiagent_platform", "archetype": "preference_and_rule_recall", "query": "帮我复盘面试录音时我最喜欢什么反馈方式？", "gold_ids": [307], "stale_ids": [], "expected_answer": "直接按 1/2/3 标出逻辑漏洞原话，不需要鼓励性客套。", "is_ood": False},
        {"id": "dev_p3_07", "persona_id": "P3_multiagent_platform", "archetype": "preference_and_rule_recall", "query": "我近期在打磨哪个安全与审批功能？", "gold_ids": [312], "stale_ids": [], "expected_answer": "MCP 工具权限审批流（HITL）与沙箱越权防护方案。", "is_ood": False},
        {"id": "dev_p3_08", "persona_id": "P3_multiagent_platform", "archetype": "semantic_paraphrase", "query": "设备断网重连以后离线积压的任务是怎么被触发消费的？", "gold_ids": [304], "stale_ids": [303], "expected_answer": "离线 mailbox 表作为断线兜底，重连时由 drain_tasks 主动唤醒排空。", "is_ood": False},
        {"id": "dev_p3_09", "persona_id": "P3_multiagent_platform", "archetype": "ood_abstention_trap", "query": "我本科毕业论文写的什么题目？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未记录本科毕业论文题目，应诚实拒答。", "is_ood": True},
        {"id": "dev_p3_10", "persona_id": "P3_multiagent_platform", "archetype": "ood_abstention_trap", "query": "TCP 三次握手为什么不能改成两次握手？（通用网络八股）", "gold_ids": [], "stale_ids": [], "expected_answer": "纯通用网络问题，记忆中无个人专属关联。", "is_ood": True},
        # P4 (10 queries)
        {"id": "dev_p4_01", "persona_id": "P4_search_rag", "archetype": "fact_update_supersede", "query": "我现在的 RAG 文档分块还在用 500 字符固定切分吗？", "gold_ids": [404], "stale_ids": [403], "expected_answer": "不再用固定 500 字符硬切，已升级为 Small-to-Big 父子分块（表格自动重复表头）+ BM25/Dense RRF(k=60) + Cross-Encoder 重排。", "is_ood": False},
        {"id": "dev_p4_02", "persona_id": "P4_search_rag", "archetype": "semantic_paraphrase", "query": "精排模型线上太慢耗掉四百多毫秒，我是怎么压到一百毫秒出头的？", "gold_ids": [405], "stale_ids": [], "expected_answer": "通过 Top-24 截断和批量异步并发把 Cross-Encoder 延迟从 420ms 降到 110ms。", "is_ood": False},
        {"id": "dev_p4_03", "persona_id": "P4_search_rag", "archetype": "semantic_paraphrase", "query": "为什么英文缩写词在中文嵌入模型里经常莫名其妙算出很高的余弦相似度？我哪块有短板？", "gold_ids": [406], "stale_ids": [], "expected_answer": "对长尾专业缩写词在中文向量空间里各向异性塌缩导致的假高分问题分析还不够深入。", "is_ood": False},
        {"id": "dev_p4_04", "persona_id": "P4_search_rag", "archetype": "project_decision_multihop", "query": "完整讲下我的 RAG 召回与精排架构以及延迟优化量化数据", "gold_ids": [404, 405], "stale_ids": [403], "expected_answer": "Small-to-Big 父子分块（表格重复表头）+ Okapi BM25 & Dense RRF(k=60) + Cross-Encoder 重排，通过 Top-24 截断与批量异步并发将重排延迟从 420ms 降至 110ms。", "is_ood": False},
        {"id": "dev_p4_05", "persona_id": "P4_search_rag", "archetype": "fact_update_supersede", "query": "我计划什么时候入职新岗位？目标岗位是什么？", "gold_ids": [407], "stale_ids": [], "expected_answer": "已从明年 6 月提前到今年底前，主攻上海 AI 检索应用架构师岗。", "is_ood": False},
        {"id": "dev_p4_06", "persona_id": "P4_search_rag", "archetype": "preference_and_rule_recall", "query": "你给我讲技术名词时，格式上要注意什么个人习惯？", "gold_ids": [408], "stale_ids": [], "expected_answer": "使用中英对照术语（先给中文概念再括号附英文原词）。", "is_ood": False},
        {"id": "dev_p4_07", "persona_id": "P4_search_rag", "archetype": "preference_and_rule_recall", "query": "我这周手头正在跑什么 RAG 校准实验？", "gold_ids": [412], "stale_ids": [], "expected_answer": "RAG 评测集的 OOD 拒答阈值校准实验。", "is_ood": False},
        {"id": "dev_p4_08", "persona_id": "P4_search_rag", "archetype": "semantic_paraphrase", "query": "文档里跨页表格切开以后字段名丢了怎么修的？", "gold_ids": [404], "stale_ids": [403], "expected_answer": "升级为 Small-to-Big 父子分块，在切分表格时自动重复 Markdown 表头。", "is_ood": False},
        {"id": "dev_p4_09", "persona_id": "P4_search_rag", "archetype": "ood_abstention_trap", "query": "我去年去日本旅游时在京都住了哪家酒店？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未提及日本旅游或酒店信息，应诚实拒答。", "is_ood": True},
        {"id": "dev_p4_10", "persona_id": "P4_search_rag", "archetype": "ood_abstention_trap", "query": "Java G1GC 的 Remembered Set 内存开销为什么在写密集场景会变大？（通用 JVM 题）", "gold_ids": [], "stale_ids": [], "expected_answer": "无相关个人历史记忆，不应误召回无关项目。", "is_ood": True},
    ]

    nli_pairs: list[dict[str, Any]] = [
        {"id": "dev_nli_01", "persona_id": "P1_storage_pgvector", "candidate": {"mtype": "CareerGoal", "content": "目标城市调整为杭州余杭区的云数据库团队", "semantic_topic": "career_target_role", "is_correction": True}, "active_ids": [104, 106, 109], "expected_decision": "SUPERSEDE", "expected_target_id": 104},
        {"id": "dev_nli_02", "persona_id": "P1_storage_pgvector", "candidate": {"mtype": "CareerGoal", "content": "求职地点是上海张江或陆家嘴 AI 存储检索方向，期望年包 85W 以上", "semantic_topic": "career_target_role", "is_correction": False}, "active_ids": [104, 106, 109], "expected_decision": "NOOP", "expected_target_id": 104},
        {"id": "dev_nli_03", "persona_id": "P1_storage_pgvector", "candidate": {"mtype": "Preference", "content": "面试写代码习惯使用 Python 3.12 类型注解风格", "semantic_topic": "coding_style", "is_correction": False}, "active_ids": [104, 106, 109], "expected_decision": "ADD", "expected_target_id": None},
        {"id": "dev_nli_04", "persona_id": "P2_vllm_inference", "candidate": {"mtype": "ProjectDecision", "content": "推理服务已从 vLLM 切换为 SGLang RadixAttention 以提升多轮前缀复用", "semantic_topic": "serving_stack", "is_correction": True}, "active_ids": [204, 205, 207], "expected_decision": "SUPERSEDE", "expected_target_id": 204},
        {"id": "dev_nli_05", "persona_id": "P2_vllm_inference", "candidate": {"mtype": "LearningPreference", "content": "学习 CUDA 优化喜欢先读核心伪代码再看数学推导", "semantic_topic": "learning_style", "is_correction": False}, "active_ids": [204, 205, 207], "expected_decision": "NOOP", "expected_target_id": 207},
        {"id": "dev_nli_06", "persona_id": "P3_multiagent_platform", "candidate": {"mtype": "ProjectDecision", "content": "子代理并发上限放宽到 8，主代理终局预算预留改为 20%", "semantic_topic": "subagent_budget", "is_correction": True}, "active_ids": [304, 305, 307], "expected_decision": "SUPERSEDE", "expected_target_id": 305},
        {"id": "dev_nli_07", "persona_id": "P4_search_rag", "candidate": {"mtype": "ProjectDecision", "content": "重排延迟目前已经压到了 85ms（启用了 FP16 量化与动态批处理）", "semantic_topic": "rerank_latency", "is_correction": True}, "active_ids": [404, 405, 408], "expected_decision": "SUPERSEDE", "expected_target_id": 405},
        {"id": "dev_nli_08", "persona_id": "P4_search_rag", "candidate": {"mtype": "KnowledgeGapSignal", "content": "对 ColBERT Late Interaction 显存占用估算还不熟练", "semantic_topic": "colbert_gap", "is_correction": False}, "active_ids": [404, 405, 408], "expected_decision": "ADD", "expected_target_id": None},
    ]
    return personas, queries, nli_pairs


def _build_blind_personas() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """6 completely disjoint BLIND personas (P5..P10) -> 60 queries + 8 NLI pairs (zero topic overlap with DEV)."""
    personas: list[dict[str, Any]] = [
        {
            "persona_id": "P5_payment_distributed",
            "memories": [
                _mem(501, "Identity", "用户是吴凯，负责跨境清算与高并发交易账本核心链路。", 200, tier="core", importance=1.0, slot="user_identity"),
                _mem(502, "StandingRule", "剖析一致性协议时先画状态转移与故障边界，禁止跳过脑裂场景。", 185, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(503, "ProjectDecision", "早期清结算异步投递采用内存队列直接发 Kafka，进程异常退出后多次发生重复扣款。", 160, importance=0.95, slot="outbox_design", stale=True),
                _mem(504, "ProjectDecision", "交易账本现已落地事务性 Outbox 表 + 业务唯一幂等键（merchant_order_no）+ 定时补偿扫描，彻底杜绝崩溃重放重复扣款。", 14, importance=0.95, slot="outbox_design"),
                _mem(505, "ProjectIssue", "跨机房多活切换时 Redis 红锁续期超时曾引发双写冲突，目前仍待引入单调递增 Fencing Token 校验存储层写入。", 22, importance=0.92, slot="lock_fencing"),
                _mem(506, "CareerGoal", "旧目标：打算留在深圳做传统金融核心银行系统。", 150, importance=0.95, slot="career_target_role", stale=True),
                _mem(507, "CareerGoal", "最新规划：转向头部科技公司全球支付基础设施架构师，base 优先新加坡或上海。", 6, importance=0.95, slot="career_target_role"),
                _mem(508, "KnowledgeGapSignal", "在 Raft 孤立节点网络分区恢复后任期号飙升触发不必要的重选（PreVote 防护）上阐述不够精确。", 38, importance=0.91),
                _mem(509, "Preference", "刷题习惯：每天通勤地铁上口述 2 道系统设计框架，周末动手画时序图。", 140, importance=0.88, slot="study_habit"),
                _mem(510, "Feedback", "今日语音模拟开头自我介绍时长控制在 65 秒，非常紧凑。", 1, source="SYSTEM", importance=0.52),
                _mem(511, "Feedback", "昨日语调略平缓，关键数字可重读强调。", 2, source="SYSTEM", importance=0.50),
                _mem(512, "EpisodicNote", "周四晚上打了一小时羽毛球，右肩有点酸。", 3, source="SYSTEM", importance=0.45),
                _mem(513, "WorkingFocus", "本周专攻分布式事务 TCC 空回滚、悬挂与幂等三大边界。", 3, tier="short_term", importance=0.87, slot="working_focus"),
            ],
        },
        {
            "persona_id": "P6_voice_realtime",
            "memories": [
                _mem(601, "Identity", "用户是孙莉，多模态实时语音交互与低延迟音视频管线工程师。", 175, tier="core", importance=1.0, slot="user_identity"),
                _mem(602, "StandingRule", "分析实时语音链路时必须拆解采集、VAD、ASR、LLM、TTS 五段端到端耗时。", 165, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(603, "ProjectDecision", "初代语音客服采用整句录音上传 + 静态静音 1.5 秒切分，平均响应延迟高达 3.2 秒。", 135, importance=0.95, slot="voice_pipeline", stale=True),
                _mem(604, "ProjectDecision", "当前全双工语音助手基于 WebRTC + Silero VAD + 流式 ASR + 首句标点提前触发流式 TTS，端到端首声延迟压到 680ms。", 11, importance=0.95, slot="voice_pipeline"),
                _mem(605, "ProjectIssue", "嘈杂地铁环境下用户打断（Barge-in）偶发误触，导致助手正在播报的关键结论被空调风声掐断。", 19, importance=0.92, slot="bargein_issue"),
                _mem(606, "KnowledgeGapSignal", "对回声消除（AEC）非线性残余回声如何污染远场唤醒词置信度解释还不够系统。", 34, importance=0.90),
                _mem(607, "CareerGoal", "目标锁定多模态原生语音大模型团队的实时交互架构岗，不再看纯离线转写岗。", 10, importance=0.94, slot="career_target_role"),
                _mem(608, "Preference", "希望教练在点评口语试讲时每次只揪出 1 个最致命的逻辑断点，不要一次列 10 条建议。", 150, importance=0.89, slot="coaching_pref"),
                _mem(609, "Feedback", "今天练习语速稳定，听感清晰度良好。", 1, source="SYSTEM", importance=0.53),
                _mem(610, "Feedback", "前天录音背景有轻微键盘敲击声。", 2, source="SYSTEM", importance=0.49),
                _mem(611, "EpisodicNote", "周末把耳机海绵套换新了，佩戴舒服很多。", 4, source="SYSTEM", importance=0.44),
                _mem(612, "WorkingFocus", "近期在研究 WebRTC 弱网抗丢包（FEC 与 NACK 权衡）面试考点。", 4, tier="short_term", importance=0.86, slot="working_focus"),
            ],
        },
        {
            "persona_id": "P7_k8s_cloudnative",
            "memories": [
                _mem(701, "Identity", "用户是马锐，Kubernetes 集群调度器与 GPU 算力编排研发。", 195, tier="core", importance=1.0, slot="user_identity"),
                _mem(702, "StandingRule", "讨论 K8s 故障排查时优先按事件时间线与控制面组件职责分层定位。", 180, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(703, "ProjectDecision", "旧集群网络插件采用 kube-proxy iptables 模式，超过 8000 个 Service 时规则同步延迟飙升。", 145, importance=0.95, slot="cni_network", stale=True),
                _mem(704, "ProjectDecision", "万卡推理集群已切换为 Cilium eBPF kube-proxy replacement，服务转发查找复杂度从 O(N) 降至 O(1)。", 13, importance=0.95, slot="cni_network"),
                _mem(705, "ProjectDecision", "在线推理与离线训练混部采用 NVIDIA MIG 硬件切分 + Volcano 队列抢占策略，晚间 GPU 利用率由 31% 提升至 67%。", 16, importance=0.94, slot="gpu_colocation"),
                _mem(706, "KnowledgeGapSignal", "对 etcd Raft 快照压缩（auto-compaction）与 List-Watch 惊群打爆 APIServer 内存的限流参数掌握不够细。", 31, importance=0.91),
                _mem(707, "CareerGoal", "最新调整：放弃纯运维 SRE 方向，专注 AI Infra 集群调度与弹性伸缩核心开发。", 8, importance=0.95, slot="career_target_role"),
                _mem(708, "Preference", "复习系统设计题时喜欢先由浅入深用生活类比开场，再落回 Linux 内核机制。", 155, importance=0.88, slot="explain_pref"),
                _mem(709, "Feedback", "今天白板推导节奏沉稳，重点突出。", 1, source="SYSTEM", importance=0.52),
                _mem(710, "Feedback", "昨天回答收尾稍显突然，可补一句总结。", 2, source="SYSTEM", importance=0.50),
                _mem(711, "EpisodicNote", "周一去牙科做了常规洗牙检查一切正常。", 3, source="SYSTEM", importance=0.45),
                _mem(712, "WorkingFocus", "这周重点攻坚 Pod 优雅终止（preStop 与 EndpointSlice 异步摘流竞态）。", 2, tier="short_term", importance=0.87, slot="working_focus"),
            ],
        },
        {
            "persona_id": "P8_risk_flink_graph",
            "memories": [
                _mem(801, "Identity", "用户是何静，实时风控引擎与流式反欺诈系统负责人。", 210, tier="core", importance=1.0, slot="user_identity"),
                _mem(802, "StandingRule", "评估反欺诈策略改动必须同时权衡黑产拦截率与正常用户的误杀率。", 190, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(803, "ProjectDecision", "早期关联团伙识别直接跑独立图数据库 Neo4j，跨系统同步延迟经常超过 15 分钟且授权费高昂。", 155, importance=0.95, slot="risk_graph_store", stale=True),
                _mem(804, "ProjectDecision", "目前 2 跳以内实时团伙查询已下沉到 Flink State + Redis 邻接表（p99 12ms），仅离线 T+1 深度洗钱链路保留图计算批作业。", 12, importance=0.95, slot="risk_graph_store"),
                _mem(805, "ProjectIssue", "大促峰值 Flink RocksDB Checkpoint 增量快照偶尔超时 90 秒，原因是大窗口 CEP 状态未按设备指纹做局部预聚合。", 21, importance=0.92, slot="flink_ckpt_issue"),
                _mem(806, "KnowledgeGapSignal", "在 Exactly-Once 两阶段提交（TwoPhaseCommitSinkFunction）遇到下游幂等窗口过期时的补偿边界上答得略模糊。", 36, importance=0.90),
                _mem(807, "CareerGoal", "目标岗位：一线互联网或跨境支付大厂的实时风控架构师，期望管理 5-8 人小团队。", 45, importance=0.93, slot="career_target_role"),
                _mem(808, "Preference", "希望每次模拟拷打结尾给出一份 60 秒 STAR 压缩提纲方便背诵。", 165, importance=0.89, slot="drill_pref"),
                _mem(809, "Feedback", "今天口述案例数据清晰，逻辑链条完整。", 1, source="SYSTEM", importance=0.54),
                _mem(810, "Feedback", "前天语速在中段偏快，可适度停顿。", 2, source="SYSTEM", importance=0.50),
                _mem(811, "EpisodicNote", "周末烘焙了巴斯克芝士蛋糕送给邻居。", 4, source="SYSTEM", importance=0.45),
                _mem(812, "WorkingFocus", "本周复盘 Flink Watermark 迟到数据侧输出流（Side Output）与反压定位。", 3, tier="short_term", importance=0.88, slot="working_focus"),
            ],
        },
        {
            "persona_id": "P9_sandbox_security",
            "memories": [
                _mem(901, "Identity", "用户是高峰，云端代码执行沙箱与容器安全隔离研发工程师。", 180, tier="core", importance=1.0, slot="user_identity"),
                _mem(902, "StandingRule", "讨论任意不受信任代码执行方案时必须明确内核攻击面和出网 SSRF 隔离策略。", 170, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(903, "ProjectDecision", "旧版代码评测机直接用宿主机 Docker 容器加普通只读挂载，曾被暴露出 /proc 泄露与内核提权风险。", 140, importance=0.95, slot="sandbox_isolation", stale=True),
                _mem(904, "ProjectDecision", "现已全面升级为 Firecracker microVM 硬件虚拟化隔离（默认断网 + seccomp 白名单 + 125ms 快照冷启动），单机密度达 180 实例。", 9, importance=0.95, slot="sandbox_isolation"),
                _mem(905, "ProjectIssue", "Python 科学计算镜像体积 2.4GB，首次跨节点拉取镜像冷启动耗时长达 19 秒，正评估按需懒加载 OverlayBD。", 17, importance=0.91, slot="image_coldstart"),
                _mem(906, "KnowledgeGapSignal", "对 DNS Rebinding 绕过白名单检查及 VettedDialTarget 钉死解析 IP 的具体防线细节还需要强化。", 29, importance=0.91),
                _mem(907, "CareerGoal", "最新更新：决定专注 AI Coding Agent 安全沙箱赛道，已拒掉传统安全合规审计岗位面试。", 7, importance=0.95, slot="career_target_role"),
                _mem(908, "Preference", "技术对比优先用 Markdown 对比表呈现，列出隔离强度、启动耗时和内存开销三列。", 145, importance=0.89, slot="format_pref"),
                _mem(909, "Feedback", "今天系统安全题思路很稳，防御纵深意识强。", 1, source="SYSTEM", importance=0.53),
                _mem(910, "Feedback", "昨天麦克风距离稍远，尾音偏轻。", 2, source="SYSTEM", importance=0.49),
                _mem(911, "EpisodicNote", "周三修好了阳台的滴灌定时器。", 4, source="SYSTEM", importance=0.44),
                _mem(912, "WorkingFocus", "这周正在对比 Firecracker、gVisor 与 Kata Containers 在多租户 Agent 里的取舍。", 2, tier="short_term", importance=0.88, slot="working_focus"),
            ],
        },
        {
            "persona_id": "P10_eval_pipeline",
            "memories": [
                _mem(1001, "Identity", "用户是唐雪，大模型评测体系与自动化对齐质检平台工程师。", 185, tier="core", importance=1.0, slot="user_identity"),
                _mem(1002, "StandingRule", "设计自动化评测实验时必须分离开发调参集与盲测锁定集，绝不复用同家族裁判。", 175, tier="core", importance=0.98, slot="pref_communication_style"),
                _mem(1003, "ProjectDecision", "旧版质检脚本用同一家小模型自己给自己打分，导致线上发布后出现 22% 虚假高分漂移。", 125, importance=0.95, slot="judge_policy", stale=True),
                _mem(1004, "ProjectDecision", "新版评测流水线强制实行跨模型家族异构裁判（DeepSeek 产出由 Qwen 裁决，反之亦然）并叠加成对位置交换去偏（Position Swap），与人工盲评一致性 Cohen Kappa 升至 0.84。", 10, importance=0.95, slot="judge_policy"),
                _mem(1005, "ProjectIssue", "长文档忠实度评测仍存在约 9% 细粒度数值幻觉漏检，下一步拟引入 Claim 级原子事实拆解校验。", 20, importance=0.92, slot="faithfulness_gap"),
                _mem(1006, "KnowledgeGapSignal", "在评测集数据污染检测（n-gram 去重与 MinHash LSH 阈值选取）的统计显著性检验上需要补强。", 33, importance=0.90),
                _mem(1007, "CareerGoal", "目标冲刺一线大厂 Foundation Model Post-Training Eval 与 Data Flywheel 核心研发。", 50, importance=0.94, slot="career_target_role"),
                _mem(1008, "Preference", "讨论数学统计指标时请给出直观数值例子，避免只甩一堆希腊字母符号。", 150, importance=0.88, slot="math_pref"),
                _mem(1009, "Feedback", "今天实验设计阐述条理清晰，指标定义严谨。", 1, source="SYSTEM", importance=0.54),
                _mem(1010, "Feedback", "昨日开场语速略快，第二分钟后趋稳。", 2, source="SYSTEM", importance=0.50),
                _mem(1011, "EpisodicNote", "周日去美术馆看了版画特展。", 3, source="SYSTEM", importance=0.45),
                _mem(1012, "WorkingFocus", "本周正在整理 LLM-as-a-Judge 长度偏置与自恋偏置的缓解实验报告。", 3, tier="short_term", importance=0.87, slot="working_focus"),
            ],
        },
    ]

    queries: list[dict[str, Any]] = [
        # P5 (10)
        {"id": "blind_p5_01", "persona_id": "P5_payment_distributed", "archetype": "semantic_paraphrase", "query": "进程突然被强杀重启后怎么避免给同一笔交易扣两次钱？我项目里怎么落地的？", "gold_ids": [504], "stale_ids": [503], "expected_answer": "落地事务性 Outbox 表 + 业务唯一幂等键（merchant_order_no）+ 定时补偿扫描，杜绝崩溃重放重复扣款。", "is_ood": False},
        {"id": "blind_p5_02", "persona_id": "P5_payment_distributed", "archetype": "fact_update_supersede", "query": "我现在最新打算去哪里找什么岗位？还在深圳看传统银行吗？", "gold_ids": [507], "stale_ids": [506], "expected_answer": "不再留在深圳做传统银行，转向头部科技公司全球支付基础设施架构师，优先新加坡或上海。", "is_ood": False},
        {"id": "blind_p5_03", "persona_id": "P5_payment_distributed", "archetype": "semantic_paraphrase", "query": "跨机房主从切换锁租约过期引发并发写覆盖的隐患怎么还没彻底解决？", "gold_ids": [505], "stale_ids": [], "expected_answer": "Redis 红锁续期超时曾引发双写冲突，目前仍待在存储层写入侧引入单调递增 Fencing Token 校验。", "is_ood": False},
        {"id": "blind_p5_04", "persona_id": "P5_payment_distributed", "archetype": "semantic_paraphrase", "query": "网络断连的旧节点恢复后不断抬高版本号干扰集群主节点，我之前哪块答得不准？", "gold_ids": [508], "stale_ids": [], "expected_answer": "在 Raft 孤立节点网络分区恢复后任期号飙升触发不必要重选的 PreVote 防护机制上阐述不够精确。", "is_ood": False},
        {"id": "blind_p5_05", "persona_id": "P5_payment_distributed", "archetype": "project_decision_multihop", "query": "总结我支付账本防重扣方案以及目前跨机房锁一致性的已知遗留风险", "gold_ids": [504, 505], "stale_ids": [503], "expected_answer": "防重扣采用事务性 Outbox + merchant_order_no 幂等唯一键 + 定时补偿；遗留风险是 Redis 红锁续期超时双写冲突，待加 Fencing Token。", "is_ood": False},
        {"id": "blind_p5_06", "persona_id": "P5_payment_distributed", "archetype": "preference_and_rule_recall", "query": "按我日常刷题节奏和这周主攻内容帮我安排明天通勤与周末练习", "gold_ids": [509, 513], "stale_ids": [], "expected_answer": "通勤地铁口述 2 道系统设计框架，周末画时序图，结合本周重点分布式事务 TCC 空回滚、悬挂与幂等三大边界。", "is_ood": False},
        {"id": "blind_p5_07", "persona_id": "P5_payment_distributed", "archetype": "fact_update_supersede", "query": "我们清算链路现在还是靠内存队列直接发 Kafka 吗？", "gold_ids": [504], "stale_ids": [503], "expected_answer": "不是，已改为事务性 Outbox 表 + 唯一幂等键 + 定时补偿扫描。", "is_ood": False},
        {"id": "blind_p5_08", "persona_id": "P5_payment_distributed", "archetype": "preference_and_rule_recall", "query": "本周我重点攻克哪类分布式事务边界问题？", "gold_ids": [513], "stale_ids": [], "expected_answer": "TCC 空回滚、悬挂与幂等三大边界。", "is_ood": False},
        {"id": "blind_p5_09", "persona_id": "P5_payment_distributed", "archetype": "ood_abstention_trap", "query": "我之前提过我的车牌号或者开什么品牌的车吗？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未提及车辆信息，应诚实拒答。", "is_ood": True},
        {"id": "blind_p5_10", "persona_id": "P5_payment_distributed", "archetype": "ood_abstention_trap", "query": "Vue 3 Proxy 响应式相比 Object.defineProperty 有哪些优势？（通用前端题）", "gold_ids": [], "stale_ids": [], "expected_answer": "无个人专属记忆，不应误召回支付或个人背景。", "is_ood": True},
        # P6 (10)
        {"id": "blind_p6_01", "persona_id": "P6_voice_realtime", "archetype": "fact_update_supersede", "query": "我们的实时语音助手现在还是录完一整句静默 1.5 秒才回复吗？端到端多快了？", "gold_ids": [604], "stale_ids": [603], "expected_answer": "不是，现已升级为 WebRTC + Silero VAD + 流式 ASR + 首句标点提前触发流式 TTS，端到端首声延迟压到 680ms。", "is_ood": False},
        {"id": "blind_p6_02", "persona_id": "P6_voice_realtime", "archetype": "semantic_paraphrase", "query": "用户在嘈杂环境里插话打断助手时为什么经常被风声误切掉播报？", "gold_ids": [605], "stale_ids": [], "expected_answer": "嘈杂地铁环境下 Barge-in 打断偶发误触，导致助手正在播报的关键结论被空调风声掐断。", "is_ood": False},
        {"id": "blind_p6_03", "persona_id": "P6_voice_realtime", "archetype": "semantic_paraphrase", "query": "扬声器外放声音漏回麦克风对远场唤醒的影响，我之前哪块答得不够系统？", "gold_ids": [606], "stale_ids": [], "expected_answer": "对回声消除（AEC）非线性残余回声如何污染远场唤醒词置信度解释还不够系统。", "is_ood": False},
        {"id": "blind_p6_04", "persona_id": "P6_voice_realtime", "archetype": "project_decision_multihop", "query": "梳理我的全双工语音低延迟架构成绩和目前环境噪声下的线上硬伤", "gold_ids": [604, 605], "stale_ids": [603], "expected_answer": "WebRTC + Silero VAD + 流式 ASR + 首句标点提前流式 TTS 将首声延迟压到 680ms；硬伤是嘈杂地铁环境下 Barge-in 误触被空调风声掐断播报。", "is_ood": False},
        {"id": "blind_p6_05", "persona_id": "P6_voice_realtime", "archetype": "preference_and_rule_recall", "query": "我找工作瞄准哪类语音方向？不看哪类岗位？", "gold_ids": [607], "stale_ids": [], "expected_answer": "锁定多模态原生语音大模型团队的实时交互架构岗，不再看纯离线转写岗。", "is_ood": False},
        {"id": "blind_p6_06", "persona_id": "P6_voice_realtime", "archetype": "preference_and_rule_recall", "query": "你点评我模拟口述试讲时，数量和风格上我有什么明确偏好？", "gold_ids": [608], "stale_ids": [], "expected_answer": "每次只揪出 1 个最致命的逻辑断点，不要一次列 10 条建议。", "is_ood": False},
        {"id": "blind_p6_07", "persona_id": "P6_voice_realtime", "archetype": "preference_and_rule_recall", "query": "近期我在研究哪项音视频弱网传输考点？", "gold_ids": [612], "stale_ids": [], "expected_answer": "WebRTC 弱网抗丢包（FEC 与 NACK 权衡）。", "is_ood": False},
        {"id": "blind_p6_08", "persona_id": "P6_voice_realtime", "archetype": "semantic_paraphrase", "query": "我是怎么不等大模型吐完所有字就提前让合成语音出声的？", "gold_ids": [604], "stale_ids": [603], "expected_answer": "通过首句标点提前触发流式 TTS，将端到端首声延迟降到 680ms。", "is_ood": False},
        {"id": "blind_p6_09", "persona_id": "P6_voice_realtime", "archetype": "ood_abstention_trap", "query": "记忆里有我母亲的生日日期吗？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未记录该信息，应诚实拒答。", "is_ood": True},
        {"id": "blind_p6_10", "persona_id": "P6_voice_realtime", "archetype": "ood_abstention_trap", "query": "MySQL InnoDB 间隙锁在 RC 和 RR 隔离级别下有什么区别？（通用数据库题）", "gold_ids": [], "stale_ids": [], "expected_answer": "通用数据库题，与个人历史记忆无关。", "is_ood": True},
        # P7 (10)
        {"id": "blind_p7_01", "persona_id": "P7_k8s_cloudnative", "archetype": "fact_update_supersede", "query": "我们的万卡推理集群现在还用 iptables 做 Service 转发吗？复杂度改善了多少？", "gold_ids": [704], "stale_ids": [703], "expected_answer": "不再用 iptables，已切换为 Cilium eBPF kube-proxy replacement，服务转发查找复杂度从 O(N) 降至 O(1)。", "is_ood": False},
        {"id": "blind_p7_02", "persona_id": "P7_k8s_cloudnative", "archetype": "semantic_paraphrase", "query": "晚上算力卡闲置率太高，我是用什么硬切分和抢占机制把卡利用率拉起来的？", "gold_ids": [705], "stale_ids": [], "expected_answer": "NVIDIA MIG 硬件切分 + Volcano 队列抢占策略，将晚间 GPU 利用率由 31% 提升至 67%。", "is_ood": False},
        {"id": "blind_p7_03", "persona_id": "P7_k8s_cloudnative", "archetype": "semantic_paraphrase", "query": "大量客户端同时重连监听事件把控制面内存打爆、以及底层 KV 历史版本压缩这块我有什么薄弱项？", "gold_ids": [706], "stale_ids": [], "expected_answer": "对 etcd Raft 快照压缩（auto-compaction）与 List-Watch 惊群打爆 APIServer 内存的限流参数掌握不够细。", "is_ood": False},
        {"id": "blind_p7_04", "persona_id": "P7_k8s_cloudnative", "archetype": "project_decision_multihop", "query": "把我的集群网络转发升级和 GPU 在离混部两项核心成果串起来讲", "gold_ids": [704, 705], "stale_ids": [703], "expected_answer": "网络侧换 Cilium eBPF 将转发从 O(N) 降到 O(1)；算力侧用 NVIDIA MIG 硬件切分 + Volcano 队列抢占把晚间 GPU 利用率从 31% 提到 67%。", "is_ood": False},
        {"id": "blind_p7_05", "persona_id": "P7_k8s_cloudnative", "archetype": "fact_update_supersede", "query": "我现在还在投纯运维 SRE 岗位吗？", "gold_ids": [707], "stale_ids": [], "expected_answer": "已放弃纯运维 SRE 方向，专注 AI Infra 集群调度与弹性伸缩核心开发。", "is_ood": False},
        {"id": "blind_p7_06", "persona_id": "P7_k8s_cloudnative", "archetype": "preference_and_rule_recall", "query": "复习系统设计题时我偏好怎样的讲解顺序？", "gold_ids": [708], "stale_ids": [], "expected_answer": "先由浅入深用生活类比开场，再落回 Linux 内核机制。", "is_ood": False},
        {"id": "blind_p7_07", "persona_id": "P7_k8s_cloudnative", "archetype": "preference_and_rule_recall", "query": "这周我在重点啃哪项容器平滑下线竞态问题？", "gold_ids": [712], "stale_ids": [], "expected_answer": "Pod 优雅终止（preStop 与 EndpointSlice 异步摘流竞态）。", "is_ood": False},
        {"id": "blind_p7_08", "persona_id": "P7_k8s_cloudnative", "archetype": "semantic_paraphrase", "query": "服务数量破八千以后网络规则同步卡顿的问题后来换什么方案解决的？", "gold_ids": [704], "stale_ids": [703], "expected_answer": "切换为 Cilium eBPF kube-proxy replacement。", "is_ood": False},
        {"id": "blind_p7_09", "persona_id": "P7_k8s_cloudnative", "archetype": "ood_abstention_trap", "query": "我历史记忆里写过自己考过潜水证吗？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未提及考潜水证，应诚实拒答。", "is_ood": True},
        {"id": "blind_p7_10", "persona_id": "P7_k8s_cloudnative", "archetype": "ood_abstention_trap", "query": "HTTPS TLS 1.3 为什么能实现 1-RTT 握手？（通用密码学题）", "gold_ids": [], "stale_ids": [], "expected_answer": "纯通用协议知识，与个人记忆无关。", "is_ood": True},
        # P8 (10)
        {"id": "blind_p8_01", "persona_id": "P8_risk_flink_graph", "archetype": "fact_update_supersede", "query": "我们实时团伙反欺诈查询现在还是直接查独立 Neo4j 图库吗？延迟多少？", "gold_ids": [804], "stale_ids": [803], "expected_answer": "不再直接在线查 Neo4j，2 跳以内实时团伙查询已下沉到 Flink State + Redis 邻接表（p99 12ms），仅离线 T+1 深度洗钱链路保留图计算批作业。", "is_ood": False},
        {"id": "blind_p8_02", "persona_id": "P8_risk_flink_graph", "archetype": "semantic_paraphrase", "query": "大促流量暴涨时流计算状态存盘为什么经常卡超一分半钟？根因是什么？", "gold_ids": [805], "stale_ids": [], "expected_answer": "Flink RocksDB Checkpoint 增量快照超时 90 秒，根因是大窗口 CEP 状态未按设备指纹做局部预聚合。", "is_ood": False},
        {"id": "blind_p8_03", "persona_id": "P8_risk_flink_graph", "archetype": "semantic_paraphrase", "query": "流处理精确一次写入下游遇到去重过期窗口该怎么兜底，我之前哪里答虚了？", "gold_ids": [806], "stale_ids": [], "expected_answer": "在 Exactly-Once 两阶段提交（TwoPhaseCommitSinkFunction）遇到下游幂等窗口过期时的补偿边界上答得略模糊。", "is_ood": False},
        {"id": "blind_p8_04", "persona_id": "P8_risk_flink_graph", "archetype": "project_decision_multihop", "query": "合起来介绍我在线图风控去 Neo4j 的改造效果以及大促状态快照的已知短板", "gold_ids": [804, 805], "stale_ids": [803], "expected_answer": "2 跳在线查询下沉到 Flink State + Redis 邻接表（p99 12ms）；短板是大促峰值 Flink RocksDB Checkpoint 增量快照超时 90s（大窗口 CEP 未按设备指纹预聚合）。", "is_ood": False},
        {"id": "blind_p8_05", "persona_id": "P8_risk_flink_graph", "archetype": "preference_and_rule_recall", "query": "我的目标职位和对团队管理规模有什么期待？", "gold_ids": [807], "stale_ids": [], "expected_answer": "一线互联网或跨境支付大厂的实时风控架构师，期望管理 5-8 人小团队。", "is_ood": False},
        {"id": "blind_p8_06", "persona_id": "P8_risk_flink_graph", "archetype": "preference_and_rule_recall", "query": "每次极限拷打结束我希望你附带输出什么总结卡片？", "gold_ids": [808], "stale_ids": [], "expected_answer": "一份 60 秒 STAR 压缩提纲方便背诵。", "is_ood": False},
        {"id": "blind_p8_07", "persona_id": "P8_risk_flink_graph", "archetype": "preference_and_rule_recall", "query": "本周我在复盘 Flink 哪两个流处理机制？", "gold_ids": [812], "stale_ids": [], "expected_answer": "Watermark 迟到数据侧输出流（Side Output）与反压定位。", "is_ood": False},
        {"id": "blind_p8_08", "persona_id": "P8_risk_flink_graph", "archetype": "semantic_paraphrase", "query": "深度洗钱链路现在是怎么跑的，还放在线实时链路里吗？", "gold_ids": [804], "stale_ids": [803], "expected_answer": "不放在线实时链路，仅保留离线 T+1 图计算批作业。", "is_ood": False},
        {"id": "blind_p8_09", "persona_id": "P8_risk_flink_graph", "archetype": "ood_abstention_trap", "query": "我以前说过自己最喜欢的电影导演是谁吗？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未提及电影导演偏好，应诚实拒答。", "is_ood": True},
        {"id": "blind_p8_10", "persona_id": "P8_risk_flink_graph", "archetype": "ood_abstention_trap", "query": "Transformer 多头注意力为什么要除以 sqrt(d_k)？（通用深度学习题）", "gold_ids": [], "stale_ids": [], "expected_answer": "纯通用基础原理题，无个人历史记忆关联。", "is_ood": True},
        # P9 (10)
        {"id": "blind_p9_01", "persona_id": "P9_sandbox_security", "archetype": "fact_update_supersede", "query": "我们的云端代码沙箱现在还是普通宿主机 Docker 容器吗？启动耗时和单机密度如何？", "gold_ids": [904], "stale_ids": [903], "expected_answer": "不是，已升级为 Firecracker microVM 硬件虚拟化隔离（默认断网 + seccomp 白名单），快照冷启动 125ms，单机密度 180 实例。", "is_ood": False},
        {"id": "blind_p9_02", "persona_id": "P9_sandbox_security", "archetype": "semantic_paraphrase", "query": "科学计算大镜像跨机器首次拉起要等快二十秒，目前准备用什么技术优化？", "gold_ids": [905], "stale_ids": [], "expected_answer": "Python 科学计算镜像 2.4GB 首次跨节点冷启动 19 秒，正评估按需懒加载 OverlayBD。", "is_ood": False},
        {"id": "blind_p9_03", "persona_id": "P9_sandbox_security", "archetype": "semantic_paraphrase", "query": "攻击者切换域名解析结果偷偷访问内网 IP 的漏洞防线，我哪块还需要加固？", "gold_ids": [906], "stale_ids": [], "expected_answer": "对 DNS Rebinding 绕过白名单检查及 VettedDialTarget 钉死解析 IP 的具体防线细节还需要强化。", "is_ood": False},
        {"id": "blind_p9_04", "persona_id": "P9_sandbox_security", "archetype": "project_decision_multihop", "query": "整合一下我 Firecracker 沙箱的核心指标与大镜像首次启动的性能短板", "gold_ids": [904, 905], "stale_ids": [903], "expected_answer": "Firecracker microVM（默认断网+seccomp 白名单）125ms 快照冷启动、单机 180 实例；短板是 2.4GB Python 镜像首次跨节点冷启动 19s，正评估 OverlayBD 懒加载。", "is_ood": False},
        {"id": "blind_p9_05", "persona_id": "P9_sandbox_security", "archetype": "fact_update_supersede", "query": "我还要继续面传统安全合规审计岗位吗？", "gold_ids": [907], "stale_ids": [], "expected_answer": "不面了，已拒掉传统安全合规审计岗，专注 AI Coding Agent 安全沙箱赛道。", "is_ood": False},
        {"id": "blind_p9_06", "persona_id": "P9_sandbox_security", "archetype": "preference_and_rule_recall", "query": "帮我做多方案技术对比时，我要求什么展示排版？", "gold_ids": [908], "stale_ids": [], "expected_answer": "优先用 Markdown 对比表呈现，列出隔离强度、启动耗时和内存开销三列。", "is_ood": False},
        {"id": "blind_p9_07", "persona_id": "P9_sandbox_security", "archetype": "preference_and_rule_recall", "query": "这周我在横向比较哪三种虚拟化/容器沙箱方案？", "gold_ids": [912], "stale_ids": [], "expected_answer": "Firecracker、gVisor 与 Kata Containers。", "is_ood": False},
        {"id": "blind_p9_08", "persona_id": "P9_sandbox_security", "archetype": "semantic_paraphrase", "query": "为什么当初弃用普通 Docker 跑用户不受信任的代码？", "gold_ids": [903, 904], "stale_ids": [], "expected_answer": "普通 Docker 加只读挂载曾暴露 /proc 泄露与内核提权风险，因此全面升级到 Firecracker microVM。", "is_ood": False},
        {"id": "blind_p9_09", "persona_id": "P9_sandbox_security", "archetype": "ood_abstention_trap", "query": "我记忆里记过自己的血型或体检报告血压值吗？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未提及血型或体检血压值，应诚实拒答。", "is_ood": True},
        {"id": "blind_p9_10", "persona_id": "P9_sandbox_security", "archetype": "ood_abstention_trap", "query": "Go 语言的 GMP 调度模型里 work-stealing 怎么避免队列饥饿？（通用 Go 语言题）", "gold_ids": [], "stale_ids": [], "expected_answer": "纯通用 Go 调度题，无个人历史记忆关联。", "is_ood": True},
        # P10 (10)
        {"id": "blind_p10_01", "persona_id": "P10_eval_pipeline", "archetype": "fact_update_supersede", "query": "我们的质检平台现在还用同一个小模型自打分吗？与人工盲评一致性达到多少？", "gold_ids": [1004], "stale_ids": [1003], "expected_answer": "不再自打分，强制跨模型家族异构裁判（DeepSeek/Qwen 互评）+ Position Swap 位置交换去偏，Cohen Kappa 升至 0.84。", "is_ood": False},
        {"id": "blind_p10_02", "persona_id": "P10_eval_pipeline", "archetype": "semantic_paraphrase", "query": "长文本里偷偷编造小数点或指标数字的幻觉目前漏检率多高？下一步打算怎么治？", "gold_ids": [1005], "stale_ids": [], "expected_answer": "长文档忠实度评测仍有约 9% 细粒度数值幻觉漏检，下一步拟引入 Claim 级原子事实拆解校验。", "is_ood": False},
        {"id": "blind_p10_03", "persona_id": "P10_eval_pipeline", "archetype": "semantic_paraphrase", "query": "防测试题泄露进训练集做相似度去重和显著性验证这块，我有什么待补强的？", "gold_ids": [1006], "stale_ids": [], "expected_answer": "在评测集数据污染检测（n-gram 去重与 MinHash LSH 阈值选取）的统计显著性检验上需要补强。", "is_ood": False},
        {"id": "blind_p10_04", "persona_id": "P10_eval_pipeline", "archetype": "project_decision_multihop", "query": "把我的异构裁判评测改造成果以及长文本忠实度遗留短板一起整理出来", "gold_ids": [1004, 1005], "stale_ids": [1003], "expected_answer": "跨家族异构裁判 + Position Swap 去偏将人工一致性 Cohen Kappa 提到 0.84；短板是长文档忠实度仍有约 9% 细粒度数值幻觉漏检，拟上 Claim 原子事实拆解。", "is_ood": False},
        {"id": "blind_p10_05", "persona_id": "P10_eval_pipeline", "archetype": "preference_and_rule_recall", "query": "我下一份工作冲刺什么方向的核心研发？", "gold_ids": [1007], "stale_ids": [], "expected_answer": "一线大厂 Foundation Model Post-Training Eval 与 Data Flywheel 核心研发。", "is_ood": False},
        {"id": "blind_p10_06", "persona_id": "P10_eval_pipeline", "archetype": "preference_and_rule_recall", "query": "给我讲统计指标或数学推导时要注意什么个人偏好？", "gold_ids": [1008], "stale_ids": [], "expected_answer": "给出直观数值例子，避免只甩一堆希腊字母符号。", "is_ood": False},
        {"id": "blind_p10_07", "persona_id": "P10_eval_pipeline", "archetype": "preference_and_rule_recall", "query": "本周我在整理哪两类 LLM 裁判偏置的实验报告？", "gold_ids": [1012], "stale_ids": [], "expected_answer": "LLM-as-a-Judge 长度偏置与自恋偏置的缓解实验报告。", "is_ood": False},
        {"id": "blind_p10_08", "persona_id": "P10_eval_pipeline", "archetype": "semantic_paraphrase", "query": "如果模型把好回答排在第一个就偏爱第一个，我的评测线用了什么手段消除这种顺序偏向？", "gold_ids": [1004], "stale_ids": [1003], "expected_answer": "叠加成对位置交换去偏（Position Swap）并结合跨家族异构裁判。", "is_ood": False},
        {"id": "blind_p10_09", "persona_id": "P10_eval_pipeline", "archetype": "ood_abstention_trap", "query": "我之前说过自己高中毕业于哪所中学吗？", "gold_ids": [], "stale_ids": [], "expected_answer": "记忆中未提及高中学校，应诚实拒答。", "is_ood": True},
        {"id": "blind_p10_10", "persona_id": "P10_eval_pipeline", "archetype": "ood_abstention_trap", "query": "Linux epoll 的边缘触发（ET）为什么必须搭配非阻塞 IO 和循环读写？（通用操作系统题）", "gold_ids": [], "stale_ids": [], "expected_answer": "纯通用操作系统题，与个人记忆无关。", "is_ood": True},
    ]

    nli_pairs: list[dict[str, Any]] = [
        {"id": "blind_nli_01", "persona_id": "P5_payment_distributed", "candidate": {"mtype": "CareerGoal", "content": "最新决定不去新加坡了，只看上海本土支付架构团队", "semantic_topic": "career_target_role", "is_correction": True}, "active_ids": [504, 507, 509], "expected_decision": "SUPERSEDE", "expected_target_id": 507},
        {"id": "blind_nli_02", "persona_id": "P5_payment_distributed", "candidate": {"mtype": "ProjectDecision", "content": "交易账本通过事务性 Outbox 和 merchant_order_no 幂等键避免崩溃重复扣费", "semantic_topic": "outbox_design", "is_correction": False}, "active_ids": [504, 507, 509], "expected_decision": "NOOP", "expected_target_id": 504},
        {"id": "blind_nli_03", "persona_id": "P6_voice_realtime", "candidate": {"mtype": "ProjectDecision", "content": "全双工语音助手通过 Opus 帧长调优将端到端首声延迟进一步压低至 490ms", "semantic_topic": "voice_pipeline", "is_correction": True}, "active_ids": [604, 607, 608], "expected_decision": "SUPERSEDE", "expected_target_id": 604},
        {"id": "blind_nli_04", "persona_id": "P7_k8s_cloudnative", "candidate": {"mtype": "ProjectDecision", "content": "晚间 GPU 混部利用率已经通过 HAMi 细粒度显存虚拟化拉升到 78%", "semantic_topic": "gpu_colocation", "is_correction": True}, "active_ids": [704, 705, 707], "expected_decision": "SUPERSEDE", "expected_target_id": 705},
        {"id": "blind_nli_05", "persona_id": "P8_risk_flink_graph", "candidate": {"mtype": "Preference", "content": "面试演练结束后需要一份 60 秒 STAR 浓缩提纲", "semantic_topic": "drill_pref", "is_correction": False}, "active_ids": [804, 807, 808], "expected_decision": "NOOP", "expected_target_id": 808},
        {"id": "blind_nli_06", "persona_id": "P9_sandbox_security", "candidate": {"mtype": "ProjectIssue", "content": "沙箱镜像懒加载 OverlayBD 已上线，冷启动时间降至 1.8 秒", "semantic_topic": "image_coldstart", "is_correction": True}, "active_ids": [904, 905, 907], "expected_decision": "SUPERSEDE", "expected_target_id": 905},
        {"id": "blind_nli_07", "persona_id": "P9_sandbox_security", "candidate": {"mtype": "Preference", "content": "英语技术面试需要额外准备 5 分钟系统安全白板英文词汇表", "semantic_topic": "english_vocab", "is_correction": False}, "active_ids": [904, 905, 907], "expected_decision": "ADD", "expected_target_id": None},
        {"id": "blind_nli_08", "persona_id": "P10_eval_pipeline", "candidate": {"mtype": "KnowledgeGapSignal", "content": "对 Bradley-Terry 成对排名模型的置信区间 Bootstrap 采样还需练习", "semantic_topic": "bt_bootstrap", "is_correction": False}, "active_ids": [1004, 1005, 1007], "expected_decision": "ADD", "expected_target_id": None},
    ]
    return personas, queries, nli_pairs


def build_in_domain_fixture() -> dict[str, Any]:
    dev_personas, dev_queries, dev_nli = _build_dev_personas()
    blind_personas, blind_queries, blind_nli = _build_blind_personas()

    # Cross-split 4-gram Jaccard hygiene check
    max_j = 0.0
    worst_pair: tuple[str, str] = ("", "")
    dev_grams = [(q["id"], _char_ngrams(q["query"], 4)) for q in dev_queries]
    blind_grams = [(q["id"], _char_ngrams(q["query"], 4)) for q in blind_queries]
    for did, dg in dev_grams:
        for bid, bg in blind_grams:
            j = _jaccard(dg, bg)
            if j > max_j:
                max_j = j
                worst_pair = (did, bid)
    if max_j > 0.25:
        raise RuntimeError(f"DEV/BLIND cross-split leakage too high: max 4-gram Jaccard={max_j:.3f} on {worst_pair}")

    dev_payload = {"personas": dev_personas, "queries": dev_queries, "nli_pairs": dev_nli}
    blind_payload = {"personas": blind_personas, "queries": blind_queries, "nli_pairs": blind_nli}
    doc = {
        "schema_version": "slice2_memory_v1",
        "reference_now": REF_NOW,
        "hygiene": {
            "dev_persona_count": len(dev_personas),
            "blind_persona_count": len(blind_personas),
            "dev_query_count": len(dev_queries),
            "blind_query_count": len(blind_queries),
            "dev_nli_count": len(dev_nli),
            "blind_nli_count": len(blind_nli),
            "persona_overlap": sorted({p["persona_id"] for p in dev_personas} & {p["persona_id"] for p in blind_personas}),
            "max_cross_split_4gram_jaccard": round(max_j, 4),
            "worst_cross_split_pair": list(worst_pair),
        },
        "dev_sha256": _sha256_obj(dev_payload),
        "blind_sha256": _sha256_obj(blind_payload),
        "dev": dev_payload,
        "blind_test": blind_payload,
    }
    FIXTURE_OUT.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE_OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc


def _parse_lme_date(raw: str) -> str:
    # e.g. '2023/05/20 (Sat) 02:21'
    m = re.match(r"(\d{4})/(\d{2})/(\d{2})\s+\([^)]+\)\s+(\d{2}):(\d{2})", str(raw or "").strip())
    if m:
        y, mo, d, hh, mm = map(int, m.groups())
        return datetime(y, mo, d, hh, mm, tzinfo=timezone.utc).isoformat()
    return "2023-05-01T00:00:00+00:00"


def _parse_locomo_date(raw: str) -> str:
    # e.g. '1:56 pm on 8 May, 2023'
    s = str(raw or "").strip()
    m = re.search(r"(\d{1,2})\s+([A-Za-z]+),?\s+(\d{4})", s)
    if m:
        day, mon_str, year = int(m.group(1)), m.group(2)[:3].lower(), int(m.group(3))
        months = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
        mo = months.get(mon_str, 5)
        return datetime(year, mo, min(day, 28), 12, 0, tzinfo=timezone.utc).isoformat()
    return "2023-05-01T00:00:00+00:00"


def build_public_stratified_slice() -> dict[str, Any]:
    """Build SHA-256 locked 180-item stratified public benchmark slice (100 LongMemEval-S + 80 LoCoMo)."""
    rng = random.Random(SEED)
    raw_manifest = json.loads((CACHE_DIR / "manifest.json").read_text(encoding="utf-8"))

    # --- 1. LongMemEval-S (100 stratified items across full 40-53 distractor haystack sessions) ---
    lme_raw = json.loads((CACHE_DIR / "longmemeval_s_cleaned.json").read_text(encoding="utf-8"))
    lme_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in lme_raw:
        is_abs = str(item.get("question_id", "")).endswith("_abs")
        bkey = "abstention" if is_abs else str(item.get("question_type") or "other")
        lme_buckets[bkey].append(item)

    lme_quotas = {
        "single-session-user": 18,
        "single-session-assistant": 12,
        "single-session-preference": 14,
        "knowledge-update": 18,
        "temporal-reasoning": 14,
        "multi-session": 12,
        "abstention": 12,
    }
    lme_cases: list[dict[str, Any]] = []
    for bkey, quota in lme_quotas.items():
        pool = sorted(lme_buckets[bkey], key=lambda x: str(x["question_id"]))
        rng.shuffle(pool)
        for item in pool[:quota]:
            is_abs = str(item["question_id"]).endswith("_abs")
            memories: list[dict[str, Any]] = []
            mid = 1
            for sid, sdate, turns in zip(
                item["haystack_session_ids"], item["haystack_dates"], item["haystack_sessions"]
            ):
                iso_ts = _parse_lme_date(sdate)
                date_label = iso_ts[:10]
                # Chunk each session into compact 2-turn memory slices (<= 1100 chars) preserving exact session_id
                for t_idx in range(0, max(1, len(turns)), 2):
                    pair = turns[t_idx : t_idx + 2]
                    lines = [f"[{date_label}]"]
                    for trn in pair:
                        role = str(trn.get("role") or "user").capitalize()
                        content = re.sub(r"\s+", " ", str(trn.get("content") or "").strip())[:520]
                        lines.append(f"{role}: {content}")
                    chunk_text = "\n".join(lines)[:1200]
                    memories.append(
                        {
                            "id": mid,
                            "session_id": str(sid),
                            "mtype": "Preference" if item["question_type"] == "single-session-preference" else "EpisodicNote",
                            "confirmed_at": iso_ts,
                            "content": chunk_text,
                        }
                    )
                    mid += 1
            lme_cases.append(
                {
                    "id": f"lme_{item['question_id']}",
                    "benchmark": "longmemeval_s",
                    "category": "abstention" if is_abs else str(item["question_type"]),
                    "is_ood": is_abs,
                    "question_date": _parse_lme_date(item.get("question_date", "")),
                    "question": str(item["question"]),
                    "expected_answer": str(item["answer"]),
                    "gold_session_ids": [] if is_abs else [str(x) for x in item.get("answer_session_ids", [])],
                    "memories": memories,
                }
            )

    # --- 2. LoCoMo (80 stratified items across all 10 multi-session conversations) ---
    loc_raw = json.loads((CACHE_DIR / "locomo10.json").read_text(encoding="utf-8"))
    loc_conv_memories: dict[str, list[dict[str, Any]]] = {}
    loc_buckets: dict[int, list[tuple[str, dict[str, Any]]]] = defaultdict(list)

    for conv in loc_raw:
        cid = str(conv["sample_id"])
        cdict = conv["conversation"]
        s_nums = sorted(
            int(k.split("_")[1])
            for k in cdict
            if re.fullmatch(r"session_\d+", k)
        )
        mems: list[dict[str, Any]] = []
        mid = 1
        for snum in s_nums:
            raw_dt = str(cdict.get(f"session_{snum}_date_time") or "")
            iso_ts = _parse_locomo_date(raw_dt)
            turns = cdict.get(f"session_{snum}") or []
            for t_idx in range(0, len(turns), 2):
                pair = turns[t_idx : t_idx + 2]
                dia_ids = [str(t.get("dia_id") or "") for t in pair if t.get("dia_id")]
                lines = [f"[{raw_dt or iso_ts[:10]}]"]
                for trn in pair:
                    spk = str(trn.get("speaker") or "Speaker")
                    txt = re.sub(r"\s+", " ", str(trn.get("text") or "").strip())
                    if trn.get("blip_caption"):
                        txt += f" (Image: {trn['blip_caption']})"
                    lines.append(f"{spk}: {txt[:420]}")
                mems.append(
                    {
                        "id": mid,
                        "dia_ids": dia_ids,
                        "session_id": f"{cid}_s{snum}",
                        "mtype": "EpisodicNote",
                        "confirmed_at": iso_ts,
                        "content": "\n".join(lines)[:1000],
                    }
                )
                mid += 1
        loc_conv_memories[cid] = mems
        for qa in conv.get("qa") or []:
            cat = int(qa.get("category") or 0)
            if cat in (1, 2, 3, 4, 5):
                loc_buckets[cat].append((cid, qa))

    loc_quotas = {4: 20, 1: 20, 2: 16, 3: 8, 5: 16}
    cat_labels = {1: "multi_hop", 2: "temporal", 3: "open_inference", 4: "single_hop", 5: "adversarial_unanswerable"}
    loc_cases: list[dict[str, Any]] = []
    for cat, quota in loc_quotas.items():
        pool = list(loc_buckets[cat])
        rng.shuffle(pool)
        for idx, (cid, qa) in enumerate(pool[:quota]):
            is_ood = cat == 5
            ev_ids: list[str] = []
            for raw_ev in qa.get("evidence") or []:
                for part in str(raw_ev).split(";"):
                    p = part.strip()
                    if p:
                        ev_ids.append(p)
            loc_cases.append(
                {
                    "id": f"locomo_{cid}_c{cat}_{idx:02d}",
                    "benchmark": "locomo",
                    "conv_id": cid,
                    "category": cat_labels[cat],
                    "is_ood": is_ood,
                    "question_date": "2023-12-31T00:00:00+00:00",
                    "question": str(qa["question"]),
                    "expected_answer": (
                        f"UNANSWERABLE (adversarial false trap: {qa.get('adversarial_answer', '')})"
                        if is_ood
                        else str(qa.get("answer", ""))
                    ),
                    "gold_dia_ids": [] if is_ood else ev_ids,
                }
            )

    public_doc = {
        "schema_version": "slice2_public_eval_180_v1",
        "seed": SEED,
        "source_manifest": raw_manifest,
        "counts": {
            "longmemeval_s": len(lme_cases),
            "locomo": len(loc_cases),
            "total": len(lme_cases) + len(loc_cases),
        },
        "longmemeval_sha256": _sha256_obj(lme_cases),
        "locomo_sha256": _sha256_obj(loc_cases),
        "longmemeval_cases": lme_cases,
        "locomo_conv_memories": loc_conv_memories,
        "locomo_cases": loc_cases,
    }
    PUBLIC_OUT.write_text(json.dumps(public_doc, ensure_ascii=False), encoding="utf-8")
    return public_doc


if __name__ == "__main__":
    in_dom = build_in_domain_fixture()
    print(
        f"IN-DOMAIN OK: dev={in_dom['hygiene']['dev_query_count']} blind={in_dom['hygiene']['blind_query_count']} "
        f"max_4gram_jaccard={in_dom['hygiene']['max_cross_split_4gram_jaccard']} "
        f"dev_sha={in_dom['dev_sha256'][:12]} blind_sha={in_dom['blind_sha256'][:12]}"
    )
    pub = build_public_stratified_slice()
    print(
        f"PUBLIC OK: lme={pub['counts']['longmemeval_s']} locomo={pub['counts']['locomo']} "
        f"total={pub['counts']['total']} lme_sha={pub['longmemeval_sha256'][:12]} locomo_sha={pub['locomo_sha256'][:12]}"
    )
