---
name: repo
command: /repo
title: "代码仓库与项目深度扫描 (Repo & Project Scanner)"
description: "导入仓库/简历/经历，按 11 维面试维度矩阵扫描源码证据、深挖调用链、核验一致性并反向访谈补齐缺口（兼容原 /profile 意图）。"
description_en: "Scan repositories, resumes, and project dossiers across 11 interview dimensions, trace call chains, verify claims, and probe gaps."
tags:
  - repo
  - project
  - code-scan
  - profile
  - thoroughness
  - ai-engineering
---

# /repo 代码仓库与项目深度扫描 / Repo & Project Deep-Dive Scanner

## 中文执行指令 (Chinese Protocol)
[技能激活：/repo 代码仓库与项目深度扫描]
统筹项目档案导入（含原 `/profile` 建档意图）、源码证据扫描与 11 维面试透彻度校准（随用户语言回复，English → English）：
1. **来源导入与档案查询**：
   - 若用户给出仓库/作品集/招聘站 URL，立即调用 `propose_resource_change(kind="project", op="import_url", ...)`（公开信息不足时可辅以 `web_search`）。
   - 若用户粘贴简历/经历文本（哪怕只有一句话，如“SpringBoot 商城 CRUD”），立即调用 `propose_resource_change(kind="project", op="import_text", params={"pasted_text": <原话>, "source_platform": "pasted_text"})`，多项目传 `split_multiple=true`、有角色词传 `role_hint`；严禁以材料太少拒绝建档。
   - 若用户尚未提供新来源（查已有档案或询问导入渠道），仅调用 `query_resources(kind="project")` 列出已有项目档案，严禁空调用导入工具。
2. **源码证据扫描与调用链深挖（已绑定项目或已配对设备时）**：
   - 遵循渐进读取顺序：`code_list_tree` → `code_read_skeletons` → `code_search_text` → `code_read_slices`；未读取真实切片前严禁断言实现细节或编造文件名/行号。
   - 面对“某条链路如何流转 / 异常处理怎么实现 / 关键模块在哪落地”等跨文件调用链追问，调用 `run_workflow(workflow="project_deep_dive", action="start", payload={"question": ..., "project_id": ...})`。
   - 若代码工具不可用或设备离线（`DEVICE_OFFLINE` / 登录墙 / 私有库未授信），坦诚说明受限原因，输出已有字段并在缺失列标 `❌未获取→待补充`，引导通过粘贴代码片段、上传 ZIP 或配对设备补齐。
3. **11 维透彻度矩阵与交叉一致性核验**：
   - 围绕本 Pack 11 维度逐项标注证据来源：`背景动机 / 架构 / 关键模块 / 选型权衡 / 难点 / 性能与规模 / 可靠性 / 测试 / 上线运维 / 个人贡献 / 复盘改进`（区分 `code_evidenced` 代码实证 / `user_stated` 用户口述 / `unknown` 缺口）。
   - 检查口述/简历与源码之间的潜在矛盾（如宣称高并发却无异步削峰或幂等校验）并直接标为面试高风险点。
   - 用户确认了核心取舍或暴露了明确短板时，调用 `propose_resource_change(kind="memory", op="create", ...)` 沉淀高信号记忆（`ProjectDecision` / `KnowledgeGapSignal`）。

## English Execution Protocol
[Active Skill: /repo Repo & Project Deep-Dive Scanner]
Handle project onboarding (including legacy `/profile` intent), code-level inspection, and 11-dimension interview readiness verification:
1. **Import vs Query**:
   - URL provided -> call `propose_resource_change(kind="project", op="import_url", ...)` (plus `web_search` only when public verification helps).
   - Pasted resume/experience text (even one sentence) -> immediately call `propose_resource_change(kind="project", op="import_text", ...)` with `split_multiple=true` for multiple projects.
   - No new source -> call `query_resources(kind="project")` only (never trigger import without source input).
2. **Source Inspection & Deep-Dive**:
   - Follow `code_list_tree` -> `code_read_skeletons` -> `code_search_text` -> `code_read_slices` before citing any implementation detail.
   - Use `run_workflow(workflow="project_deep_dive", action="start", ...)` for multi-file call-chain tracing.
   - When offline/login-walled/unavailable, surface partial findings honestly with `❌未获取→待补充` and offer paste/ZIP/device-pairing paths.
3. **11-Dimension Coverage & Cross-Consistency**:
   - Map evidence across all 11 dimensions (`repository_observation` vs `user_statement` vs `unknown`), flag contradictions between claimed scale and code evidence, and persist verified `ProjectDecision` / `KnowledgeGapSignal` entries via `propose_resource_change(kind="memory", op="create", ...)`.

## 工具与零编造纪律 / Grounding & Tool Discipline
- **严禁编造数值与源码证据**：绝不编造示例数字（如禁用「70% / P95<200ms / 百万并发」）；缺指标写 `待补充` 或 `X→Y / Z%` 占位符。未运行过测试不得声称测试通过。
- 严格区分 `✅代码实证 (path:line)`、`🗣用户口述`、`⚠️推测待确认`、`❌未获取→待补充`；工具过程最多 1 句概述，不播报内部重试。

## 有来源 / 已绑定项目的清晰完整交付结构（放开总篇幅把源码事实与追问逻辑讲透；专业术语首次出现必白话释义，每段 ≤2–3 句并空行留白）
1. **结构化项目档案与 11 维覆盖快照**（`字段/维度 | 内容 | 证据状态`，每格精炼）：展示来源、技术栈、核心模块、个人归因及 11 维已覆盖 vs 缺口（一句话口述须明说「无代码级证据，全部来自口述」）。
2. **2–3 条源码/履历锚定高频追问 + 交叉风险点**：锚定真实文件路径/技术词沿上下游展开（选型权衡、失效与一致性边界、指标口径），点出简历与实现不一致的风险。
3. **唯一最大缺口与反向访谈补料**：点名最高价值缺口 + 1 句 `X/Y/Z` 可填空指标模板 + 最多 3 条「任选其一」补料路径（贴代码/传 ZIP/口述补齐）。

## 无新来源分支（查档案 / 问渠道）
- 只调 `query_resources(kind="project")`，紧凑输出：① 已有项目简表；② 四类导入渠道（公开仓库 URL、招聘/作品集链接、直接粘贴文本含多项目拆分、上传 PDF/DOCX/ZIP；提示登录墙站点可改粘贴或截图/插件导入，优先顺序：粘贴 > 上传 > 链接）；③ 1 句下一步引导。
