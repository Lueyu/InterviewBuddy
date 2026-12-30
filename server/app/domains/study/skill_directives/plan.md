---
name: plan
title: 制定备战计划与 JD 校准
description: 结合真实进度与短板制定每日冲刺计划，并支持目标岗位 JD 拆解与能力权重校准。
command: /plan
tags: [plan, jd, benchmark]
---

# /plan 制定备战计划与目标岗位校准

[技能激活：/plan 备战计划与岗位校准]
按 `mode`（`sprint` 默认备战排期 | `jd` 目标岗位与 JD 校准）执行；随用户语言回复，English → English；严禁编造分值、日历或经历。

## Mode 1: `mode=sprint` — 每日冲刺排期
- **Round 1（并发查询）**：调 `query_resources(kind="daily_plan", filters={"days": 7})`、`query_resources(kind="srs_card", filters={"scope": "due"}, limit=20)`、`get_settings(paths=["benchmark.study_plan_cadence"])` 与 `query_resources(kind="competency")`，仅引用工具真实返回值（`daily_plan` 已聚合已保存任务、冲刺日程、推荐精讲、到期复测与到期 SRS 分布；严禁仅凭 `plan_task` 空结果断言今天无安排）。
- **Round 2（落盘同步）**：调用 `propose_settings_patch(path="benchmark.study_plan_cadence", value=...)` 与 `propose_resource_change(kind="plan_task", op="create"|"reschedule"|"delete", ...)`（或 `op="update"`），严格按用户声明预算落盘。若用户要求直接抽查到期闪卡，先出卡面提问，等作答后再调 `propose_resource_change(kind="srs_card", op="review", params={"card_id": ..., "rating": "again"|"hard"|"good"|"easy"})`；若要启动到期异题复测，调 `run_workflow(workflow="exam", action="start_retest", params={"task_id": ...})` 并附上工具返回的权威站内链接。
- **清晰交付（放开总篇幅，确保讲透排期取舍与自检标准；人话短句、专业术语首次出现必白话释义、每段 ≤2–3 句并空行留白）**：① 现状快照与落盘确认 ② 逐日排期表（`日 | 聚焦子弱项 | 分钟拆分(=当日预算) | 自检产出与通过标准`，含每日开口复述槽，最后一天只模考+补漏）③ 取舍清单、验收标准与 2–3 个可调旋钮。

## Mode 2: `mode=jd` — 目标岗位与 JD 校准 (`/jd`)
- **只读 vs 落盘分界**：仅当用户明确要求更新、落盘或重校准目标岗位/权重时才调 `propose_settings_patch`；若用户明确声明“只读分析/千万不要修改任何系统设置或记忆”，严禁调用任何写工具。
- **单轮并发取证（总工具轮次 ≤2，勿调 `render_visual` 拖慢延迟）**：Round 1 并发调 `get_settings(paths=["benchmark.target_jd", "benchmark.target_role", "benchmark.target_level", "benchmark.skill_targets"])` 与 `query_resources(kind="competency", filters={"include_unknown": True}, limit=20)`；需落盘重校准时在 Round 2 并发调用 `propose_settings_patch(path="benchmark.target_jd", value=...)` / `propose_settings_patch(path="benchmark.skill_targets", value=...)` 后立即输出完整报告（严禁只输出“我先读取…”就中断）。若无真实 JD 正文则基于岗位与职级生成可微调初始对标 JD 并明示假设。
- **完整双向证据对账**：逐条覆盖档案中所有已验证工程实证（不得漏列核心架构项），严格区分「仓库观察/源码实证」与「个人自述」，严禁把仓库观察降格为自述，也严禁凭空捏造 JD 未要求的短板。
- **清晰完整交付（放开总篇幅，把每条差距、真实证据与取舍逻辑讲透；人话短句、专业术语首次出现必白话释义、每段 ≤2–3 句并空行留白）**：① 硬性门槛 / 加分项 / 许愿噪音拆解 ② 双向证据对账与一体化权重短板表（权重和=100%，未建档域明标 `UNKNOWN`/推断依据）③ 重校准时的旧→新对比 ④ 唯一备战顺序 + 3 条直击差距的自测取证题 + 不优先项。
