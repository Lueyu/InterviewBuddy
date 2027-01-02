---
title: 反“壳通脑假”工程实录：如何用反事实敏感性门禁识破伪 AI 评测
slug: anti-fake-ai-eval
description: 拆解多代理工程中 6 类隐蔽的字符串填空与关键词冒充大模型推理陷阱，建立真调用凭证断言、显式无 Key 降级契约与跨输入反事实敏感性门禁。
category: guides
tags: [evaluation, testing, reliability, agent]
level: advanced
estimated_reading_minutes: 12
published_at: 2026-12-11
updated_at: 2026-12-11
status: published
source_type: original
sources: []
author: InterviewBuddy Engineering
---

## 一句话结论

**单测 100% 全绿绝不等于 AI Agent 真的在思考。** 工业级 Agent 验收必须同时锁死三条铁律：**主路径强制走真实结构化模型推理**、**无凭据降级必须显式披露 `generation_mode="degraded_no_llm"`（严禁静默伪装）**、**基准测试必须断言 `tokens_used > 0` 与跨输入反事实敏感性（Counterfactual Sensitivity）**。

## 为什么会出现“壳通脑假”

在复杂 Agent 系统或无人值守多代理并行开发中，接口契约（Pydantic Schema、HTTP 200、前端渲染字段）往往最先定死。为了迎合离线单元测试的确定性或绕过外部模型调用延迟，代码中极易滋生一种致命反模式——**外壳通路完全正常，大脑推理却是静态模板或规则启发式（Reward Hacking）**。

常见的六类高危伪 AI 陷阱包括：

1. **吞参空转**：函数签名接收了 `llm_adapter`，底层却用 `**_kwargs` 悄悄吞掉，直接返回 `tokens_used=0` 的拼装字典。
2. **填空模板冒充深度追问**：预设 30 条固定问题字符串，仅把用户的项目名塞进 `{project_name}` 占位符，换一个完全不同的架构照样问同样的问题。
3. **词集字面交集冒充语义对标**：用 `set(jd.split()) & set(resume.split())` 充当岗位差距分析，把“高并发流式尾延迟治理”与“异步事件循环背压”判成零相关。
4. **正则关键词冒充三色复盘审计**：检测口述文本里有没有出现“但是”“指标”几个字来打分，完全无视上下文因果逻辑是否自洽。
5. **固定问卷冒充动态反向访谈**：不管候选人上一轮回答了什么技术细节，永远按死板的 `0..5` 数组下标机械念下一题。
6. **静默降级（Silent Fallback）**：当环境变量缺少 API Key 或触发配额 429 时，`try/except` 悄悄吞掉异常退回硬编码模板，前端照常展示“AI 深度诊断已完成”。

## 显式降级契约（No Silent Fallback）

离线无 Key 环境允许提供基础兜底，但**绝不允许欺骗用户或污染评测指标**。所有生成与审计接口必须在返回结构中携带可机读的生成模式字段：

```python
from typing import Literal
from pydantic import BaseModel

class AuditResult(BaseModel):
    generation_mode: Literal["llm", "degraded_no_llm"]
    tokens_used: int
    llm_calls: int
    summary: str
    evidence_Anchors: list[str]
```

当 `generation_mode == "degraded_no_llm"` 时，前端必须立即渲染显式的恢复横幅，引导用户配置本机钥匙串 BYOK 或云端模型密钥，而不是把规则兜底包装成 AI 结论。

## 反事实敏感性（Counterfactual Sensitivity）门禁设计

如何用自动化测试一眼识破“只替换项目名字的 f-string 填空模板”？核心武器是**反事实双输入对照实验**：向同一接口喂入两份架构截然不同的真实项目材料（例如：**项目 A 为基于 Tree-sitter 与 WebSocket 反向隧道的本地代码检索守护进程**；**项目 B 为基于 pgvector 与 RRF 混合重排的企业多租户知识库**）。

合格的真推理产出必须同时满足两项硬断言：

```python
async def test_followup_generation_counterfactual_sensitivity(live_llm):
    res_edge = await generate_project_followups(EDGE_TUNNEL_PROJECT, llm_adapter=live_llm)
    res_rag = await generate_project_followups(PGVECTOR_RAG_PROJECT, llm_adapter=live_llm)

    # 1. 真调用硬证据：拒绝吞参和零 Token 假跑
    assert res_edge.generation_mode == "llm" and res_edge.tokens_used > 0
    assert res_rag.generation_mode == "llm" and res_rag.tokens_used > 0

    # 2. 剥离项目名后的结构与语义差异度：填空模板剥离名称后重合率接近 100%，会被直接拦截
    norm_edge = strip_entity_names(res_edge.questions)
    norm_rag = strip_entity_names(res_rag.questions)
    assert jaccard_overlap(norm_edge, norm_rag) < 0.25
    assert any("WebSocket" in q or "幂等" in q for q in res_edge.questions)
    assert any("RRF" in q or "召回" in q for q in res_rag.questions)
```

## 面试官追问自测清单

在社招二面或架构面谈到“你如何保障 Agent 系统的评估质量”时，建议按以下三层递进作答：

1. **契约层防静默退化**：讲清 `llm` 与 `degraded_no_llm` 的状态机隔离，说明为什么静默降级比报错更危险（会污染线上 A/B 指标与用户信任）。
2. **证据层锚定真实行号**：要求模型输出的每一条代码评判必须附带可核验的 `path:line` 引用，由确定性校验器二次核对文件与行号真实存在，剔除幻觉引用。
3. **评测层反事实对照**：介绍双输入反事实敏感性门禁与双评委（Dual-Judge）位置交换一致性校准（Cohen's Kappa），证明评测集无法被简单模板刷分。
