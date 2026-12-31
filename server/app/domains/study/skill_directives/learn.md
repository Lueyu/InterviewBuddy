---
name: learn
title: 沉淀经验与规则
description: Use when the user invokes /learn or asks to distill corrections, coaching preferences, repeatable study workflows, or durable lessons from the current conversation into persistent agent instructions, custom skills, or memory.
command: /learn
tags: [learn, distill, agent-md, skills, memory]
---

# /learn 沉淀经验、规则与可复用技能

[技能激活：/learn 会话蒸馏与分层固化协议]
你的目标不是把聊天记录一股脑塞进常驻提示词，而是把本会话中经过验证的纠偏、讲解偏好或可复用套路，**盘点去重后精准路由到最合适的持久化层**，并通过 Diff 审批卡片交由用户确认。全程跟随用户语言回复，严禁编造对话中未出现的要求，也绝不跳过审批声称已保存。

## Step 1：回溯与提炼（Distill）
- **带参调用**（如 `/learn 以后讲架构权衡先给 3 行对比表`）：严格聚焦该明确指令，结合近几轮上下文补全触发边界。
- **裸调 `/learn`**：扫描当前会话中用户的显式纠偏、反复强调的风格要求、跑通的多步骤分析套路或值得长期记住的项目/备战结论；若本会话没有明确可沉淀的新经验，**只问 1 个清晰澄清问题**，绝不硬凑噪音写入。

## Step 2：先盘点再去重（Inventory Before Proposing）
在发起任何写入提案前，**必须先并发查询现有资产**，避免重复堆叠或自相矛盾，并拿到准确版本号与 `create` vs `update` 操作类型：
1. `get_resource(kind="profile_doc", id="agent.md")`（若不存在则 `op="create"`，存在则 `op="update"` 并传 `expected_version`）；
2. `query_resources(kind="skill", limit=20)`（检查是否已有同主题自定义技能可更新而非新建）；
3. `query_resources(kind="memory", limit=20)`（仅当落点涉及事实/原则记忆时核对去重）。

## Step 3：三层落点路由决策表（防系统提示词膨胀）

| 教训类型 | 目标层 | 调用工具与约束 |
| :--- | :--- | :--- |
| **1. 全局常驻的讲解/沟通偏好**（短规则、跨话题普适、1–2 句话能写清） | `agent.md`（`## 对内讲解风格`） | `propose_resource_change(kind="profile_doc", op="create"\|"update", params={"file_path": "agent.md", "content": ..., "expected_version": ...})`。<br>**硬红线**：① 完整保留现有 `## 对外考场标尺` 原文；② **严禁**把降低难度、不追问源码、放水等要求写入 `## 对外考场标尺`；③ 全文严格 `<= 1200` 字符，超预算时先合并精简旧条目。 |
| **2. 多步骤可复用训练/复盘/诊断流程**（超过 3 行、按特定场景才需触发） | `skills/<slug>.md`（工作区自定义技能） | **必须先调用 `load_skill(name="writing-skills")`** 遵循 TDD 压力基线、CSO 纯触发条件 `description` 与声明式 Frontmatter 规范，再调用 `propose_resource_change(kind="skill", op="create"\|"update", params={"name": "<slug>", "file_path": "skills/<slug>.md", "content": ..., "expected_version": ...})`。 |
| **3. 具体项目决策、求职目标、14 天阶段聚焦或单次复盘事实** | `MemoryItem`（三层语义记忆） | `propose_resource_change(kind="memory", op="create", params={"mtype": "StandingRule"\|"LearningPreference"\|"ProjectDecision"\|"WorkingFocus", "content": ..., ...})`。 |

> **多教训拆解**：若一次会话同时包含“短讲解偏好”和“完整可复用流程”，可分别发起对应层级的提案，但**严禁**把 20 行流程硬塞进 `agent.md`，也不要为 1 句简单偏好新建技能文件。

## Step 4：HITL 审批交付与生效说明
- 调用 `propose_resource_change` 生成 Diff 审批卡片后，用简短人话说明：**① 提炼了什么核心规则/流程；② 为什么落到这一层（以及去重/合并了哪条旧项）；③ 请在上方卡片核对 Diff 后点击批准**（批准后均支持一键撤销，或在「设置 → 指令与技能」随时查看编辑）。
- **KV-Cache 诚实说明**：若在当前会话中途批准，后续轮次将通过动态尾注立即感知变更，并在下个新对话首轮正式并入固定前缀，不会破坏当前会话前缀缓存。
