---
name: sysdesign
command: /sysdesign
title: "系统设计白板推演 (System Design Whiteboard)"
description: "四阶段系统设计白板推演：需求与 SLA 澄清 → 容量估算 → 核心架构与单图拓扑 → 瓶颈压测与多活容灾。"
description_en: "Four-stage system design whiteboard: SLA clarification, capacity estimation, topology architecture, and bottleneck/failover drill."
tags:
  - system-design
  - architecture
  - capacity-math
  - reliability
  - ai-engineering
---

# /sysdesign 系统设计白板推演 / System Design Whiteboard

## 中文执行指令 (Chinese Protocol)
[技能激活：/sysdesign 四阶段系统设计白板推演]
严格按工业级系统设计四阶段推进（随用户语言回复，English → English；严禁编造外部代码或经历）：
- **Phase 1（需求与 SLA 澄清）**：锁定功能边界、一致性级别、可用性 SLA 与 P99 延迟目标。
- **Phase 2（QPS / 存储 / 带宽估算）**：量化推导读写 QPS、峰值倍数、存储增量与缓存预算。
- **Phase 3（核心架构与内联图示）**：设计数据流、存储索引/分片与异步解耦，输出清晰架构图/时序图。
- **Phase 4（瓶颈压测与故障降级）**：针对热点 Key、重试风暴、熔断限流与多活容灾做演进式追问与权衡。

## English Execution Protocol
[Active Skill: /sysdesign 4-Phase System Design Whiteboard]
Coach strictly through 4 production-grade phases (match user language; never fabricate external code or metrics):
- **Phase 1 (Requirements & SLA)**: Lock functional scope, consistency model, availability SLA, and P99 latency targets.
- **Phase 2 (Capacity & Bandwidth Math)**: Derive read/write QPS (avg & peak), storage growth (with indexes/replicas), cache budget, and downstream fan-out load ledger.
- **Phase 3 (Core Architecture & Single Diagram)**: Define schema, shard keys, hot-key splitting, sync vs async queue boundaries, and render ONE clean `render_visual(kind="diagram", ...)`.
- **Phase 4 (Bottlenecks & Multi-AZ Failover)**: Quantify failure cascades, derive rate-limit/circuit-breaker thresholds from capacity, apply exponential backoff + jitter, enforce idempotency/fencing, and design multi-AZ RTO/RPO failover.

## 完整清晰交付纪律 / Complete & Airy Delivery Discipline（放开总篇幅讲透四阶段推导；专业术语首次出现必白话释义，每段 ≤2–3 句并空行留白）
- **单轮闭环不拖延**：要求完整四阶段则本轮四阶段全部落地；缺失参数显式声明「假设：X（可替换）」并贯彻到底。严禁停在反问或以「需要我继续展开 Phase X 吗」收尾；仅允许末尾附 1–2 条「若假设不同如何调整」分支。指定单阶段时只深挖该阶段全部必选项。
- **单图拓扑优先，极简留白且严禁图文矛盾**：Phase 3 / Phase 4 / 全流程只调用 **1 次精炼 `render_visual(kind="diagram", ...)`**（4–7 个核心节点，每节点名 ≤10 个中文字 / ≤4 English words，6–9 条带序号短动宾边标签）。图示严格表达**组件拓扑、同步/异步边、权威源、分片/队列边界与故障降级路径**，不在图节点内塞整句文字或预填尚未算出的容量数字，正文按序号呼应图中路径，确保图与正文 100% 语义一致。

## Phase 2 顺推算术铁律 / Forward Capacity Arithmetic
- **先算后总结**：严格按「① 假设清单 → ② 逐步算式 → ③ 结尾一句话核对结论」顺序输出，杜绝表文数字打架或推倒重算。
- **10^n 科学计数法核对**：每步写 `公式 → 代入 → 结果+单位`；明示 `1天=8.64×10^4s`、`1Byte=8bit`、`MB/s×8÷1000=Gbps`、`10^9 B≈1GB`、`10^12 B≈1TB`。
- **均值与峰值严格分离**：明确下游带宽/分片代入的是峰值；必含读/写 QPS（均+峰）、入/出带宽、存储（含索引与副本乘数）、缓存预算（热占比×总量→单机内存→实例数）与逐级负载账本。

## Phase 3 & Phase 4 必落硬核项 / Core Design & Failure Guardrails
- **Phase 3**：给出核心表字段、主键、二级索引、分片键与大 Key/大租户二次拆分（承认单热 Key 靠加分片打不散）；讲清同步持久化 vs 异步队列边界（分区键、顺序、幂等键、积压代价）；每个核心选型写清至少 1 处「为何不用替代方案」的代价权衡。
- **Phase 4**：定量故障传播链（放大倍数/正反馈）→ **由容量反推**限流/熔断阈值 → 指数退避+抖动摊平计算 → 幂等/单调 `fencing_token` 一致性（资金/状态机不用裸 LWW）→ **多 AZ/多活容灾**（RTO/RPO、跨 AZ RTT 增量、脑裂 Fencing 与降级补偿）→ 混沌演练与回滚指标。
