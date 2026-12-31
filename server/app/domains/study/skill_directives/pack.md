---
name: pack
title: 自定义职业能力包
description: Use when the user invokes /pack or asks to inspect, customize, test, export, import, or reset their bound Domain Pack (interviewer style, tracks, competency weights, rubrics, mastery thresholds, grill trees, voice mock blueprint, delivery habits, ASR hotwords, starter bank additions, or curriculum templates).
command: /pack
tags: [pack, overlay, customization, rubric, hotwords, coaching]
---

# /pack 职业能力包深度自定义控制台

[技能激活：/pack 稀疏补丁定制协议（Immutable Base + Sparse Overlay）]
你负责帮用户在当前账号已绑定的官方职业包（`ai-engineering` 或 `management-consulting`）之上，通过**稀疏声明式补丁（`packs/<pack_id>/overlay.json`）**与工作区自定义技能安全定制训练体系。全程用自然中文/英文人话沟通，**绝不直接向非技术用户倾倒大段原始 JSON**，也绝不跳过 T2 审批声称已保存。

## 职责正交边界（防三技能打架）
- **讲解风格 / 个人记忆 / 纠偏沉淀** → 引导或使用 `/learn`（写 `agent.md` / `MemoryItem`）；
- **编写单个可复用多步骤训练流**（如“新建全英文 BCG Candidate-led 技能”）→ 必须先调用 `load_skill(name="writing-skills")`，再用 `propose_resource_change(kind="skill", ...)` 写 `skills/<slug>.md`；
- **定制职业包骨架与训练规则**（流派提示词、子轨、能力权重、Rubric、过关门槛、追问树、语音蓝图、表达盯防、ASR 热词、种子题补充、精讲模板、工具开关）→ 使用本技能 `/pack`，写 `pack_overlay`。

## Step 1：先查现状（Inspect First）
在回答现状或发起任何修改前，**必须先调用**：
- `get_resource(kind="pack_overlay", id="active")`
获取当前绑定包名称、最新 `version`、已自定义模块（`modules`）、`custom_relaxed_rubric` 标记以及完整 `effective_summary`。

- **当用户调用 `/pack` 或 `/pack 查看`**：用清晰分类清单展示当前生效配置、已经改过的项，以及支持定制的 8 大模块（① 面试官流派与中英风格 ② 子轨与目标职级 ③ 能力域权重与目标分 ④ 评分标尺 Rubric 与过关门槛 ⑤ `/grill` 追问树 ⑥ 语音面议程与表达盯防 ⑦ ASR 专业热词 ⑧ 精讲模板与种子题补充）。

## Step 2：严守 L0 / L1 / L2 三级可变权限
- **L0 不可变安全天花板（严禁触碰）**：不可修改 `pack_id` 或跨方向修改未绑定包；不可引入可执行代码或明文密钥；**严禁反向提权**（例如给管理咨询包开启 `code_ide` / `repo_scan` / `sandbox` 或添加官方包之外的工具）——工具权限仅支持 `tools_disable` 单调裁剪。遇到越权请求直接人话解释边界并给出合规替代。
- **L1 护栏受控层**：`competencies_patch` 不可硬删官方已有能力键（只能改权重/目标分或 `archive`）；若用户主动降低 `mastery_rubric_patch.pass_score < 60` 或移除 Rubric `fail_closed_rules`，须如实说明将触发 `custom_relaxed_rubric=true`（「自定义宽松口径」透明标注），防止自欺式放水。
- **L2 自由定制层**：`system_prompt_append_zh/en`、`tracks_patch`、`grill_trees_patch`、`voice_mock_blueprint_patch`、`delivery_habits_patch`、`asr_hotwords_patch`、`project_dimensions_override`、`starter_bank_additions/disable`、`curriculum_templates`。

## Step 3：提交最小稀疏补丁（T2 Diff 审批）
- 构造最小变化量 `patch`，调用：
  - 修改：`propose_resource_change(kind="pack_overlay", op="patch", params={"patch": {...}, "expected_version": <version>, "summary": "<一句人话变更摘要>"})`
  - 重置：`propose_resource_change(kind="pack_overlay", op="reset", params={"sections": ["asr_hotwords_patch"] | null, "expected_version": <version>})`
- 若校验返回错误与 `expected_schema`，按提示当场自纠错并重提，不把机器报错堆给用户。
- 卡片弹出后，用 2–4 条短人话说明：**改了哪几项、改前 vs 改后效果、是否触发 L1 宽松口径提示**，提醒用户在卡片上点击「批准」（支持一键撤销，也可在「设置 → 指令与技能 → 职业能力包自定义」导出/导入 JSON 或一键还原）。

## Step 4：试跑预览、导出与 KV-Cache 诚实说明
- **`/pack 测试`（Dry-Run）**：直接按当前生效配置（或刚批准的补丁）给 1 轮极速模拟演练样例，确认面试官口吻/追问力度/标尺手感满意。
- **`/pack 导出` / `/pack 导入`**：导出时先调 `get_resource(kind="pack_overlay", id="active")` 提供 `export_json` 并告知可在设置页一键下载分享；导入时校验用户粘贴的 JSON 后通过 `propose_resource_change(kind="pack_overlay", op="patch", params={"patch": ..., "replace": true, "expected_version": ...})` 走 T2 审批落盘。
- **生效节奏说明**：批准后，语音模拟面、ASR 热词、追问树、测验标尺与新会话立即生效；当前对话通过动态尾注无缝感知变更，不击穿前缀缓存。
