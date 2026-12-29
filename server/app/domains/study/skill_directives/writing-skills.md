---
name: writing-skills
title: 编写高质量技能
description: Use when creating a new workspace skill, editing or refactoring an existing skills/*.md workflow, or when /learn determines a multi-step repeatable pattern belongs in skills/*.md.
command: /writing-skills
tags: [skills, authoring, tdd, cso]
---

# /writing-skills 编写与重构高质量技能（TDD + CSO 规范）

[技能激活：/writing-skills 声明式技能工程协议]
**编写技能本质上是对过程文档做测试驱动开发（TDD）。** 技能是供未来会话稳定复用的方法、检查清单或训练协议——不是流水账，也不是一次性吐槽。跟随用户语言输出，零明文密钥，零可执行脚本。

## 1. 何时建技能 vs 不该建技能
- **建技能（`skills/<slug>.md`）**：多步骤可复用套路、非显而易见的追问/审查决策树、容易被模型偷懒跳过的纪律型检查清单、跨多次练习都会用到的专项模板。
- **不建技能**：1–2 句全局讲解偏好（去 `agent.md`）；一次性项目背景或阶段任务（去 `MemoryItem`）；单次偶发小事。

## 2. 技能的 RED → GREEN → REFACTOR 纪律
在动手起草 `skills/<slug>.md` 前，必须显式走完三步自检（并在给用户的提案说明中用 2–3 句交代）：
1. **RED（基线失败场景）**：先明确“没有这个技能时，Agent 或候选人最容易在什么压力下犯什么错 / 走什么捷径？”（至少锚定 1–2 个具体失败表现与常见借口）。
2. **GREEN（最小可执行协议）**：只写直击上述失败表现的最小步骤、清晰输入输出格式、1 个贴合真实场景的高质量范例；严禁堆砌假想场景废话，全篇控制在 **500 字/词以内**（越精炼越容易被稳定执行）。
3. **REFACTOR（封堵合理化漏洞）**：对纪律类/审查类技能，补一小节 **常见借口与反制表（Red Flags）**，把“这次太简单跳过”“先给个大概模板再说”等绕过话术显式堵死。

## 3. CSO 检索触发优化（最关键！）
技能在对话中靠**渐进式披露**加载：系统前缀只展示 `name` + `description`，模型凭 `description` 判断要不要调 `load_skill`。

- **`description` 硬红线（只写何时触发，绝不剧透步骤！）**：
  - 必须以触发条件开头（中文如 `当……时触发`，英文如 `Use when ...`），写具体症状、场景关键词和适用对象，长度 `1–300` 字符。
  - **严禁在 `description` 里概括内部流程步骤**——一旦 `description` 剧透了步骤，模型会照着简介偷懒执行而跳过 `load_skill` 正文。
  - 反例：`当复盘项目时使用——先问背景再量化指标最后出 3 道追问`（剧透步骤）
  - 正例：`当候选人阐述项目经历出现模糊提升词、缺少基线口径或需要压测追问时触发`

## 4. InterviewBuddy 声明式技能 Schema 约束
通过 `propose_resource_change(kind="skill", ...)` 提交前，先调用 `query_resources(kind="skill", limit=20)` 核对是 `op="create"` 还是 `op="update"`（`update` 必须带最新 `expected_version`），并严格满足以下格式：

```markdown
---
name: skill-slug-name
title: 简短中文标题（<= 20 字）
description: 当<具体场景、症状或需求>时触发（纯触发条件，不剧透流程，<= 300 字）
command: /skill-slug-name
tags: [topic, workflow]
---

# /skill-slug-name 标题

## 核心原则
1–2 句直指要害的原则。

## 执行步骤
1. ...
2. ...

## 红线与反合理化（Red Flags）
| 常见偷懒借口 | 真实要求 |
| :--- | :--- |
| ... | ... |
```

- `name` 仅允许小写字母、数字、连字符和下划线（`^[a-z0-9][a-z0-9_-]{0,63}$`），且必须与 `file_path`（`skills/<name>.md`）完全一致。
- 严禁包含任何 API Key、Token、私钥或 `.py`/`.sh` 脚本路径。
- 完成后调用 `propose_resource_change(kind="skill", op="create"|"update", params={"name": ..., "file_path": "skills/<name>.md", "content": ...})` 生成 Diff 审批卡；审批通过后即热加载进工作区，可在对话键入 `/<name>` 直接调用，也可在「设置 → 指令与技能」随时查看修改。
