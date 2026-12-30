# RSI 优化报告 · 20261231-bugfix-online-judge-snapshot-fidelity（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`judge-snapshot-blindness-hallucination-fp`（7 天 ECS Online Judge 中 `groundedness: 2.95`、`hallucination` 标签 38 次、`12-30` 均分跌至 `3.38`；代表样本 `judge:study_chat:msg:2992`、`msg:2936`、`judge:exam_scoring:scoring_run:31`、`judge:exam_generation:exam:39`）
- **分支 / 基线**：`rsi/20261231-bugfix-online-judge-snapshot-fidelity`（基于 `origin/dev@675dfc73`）
- **改动文件与 Diff 要点**：
  - `server/app/ai/harness/loop/telemetry_preview.py`（新增 166 行，纯叶子模块，仅依赖标准库与 `chat_secret_guard`）：
    1. 新增 `format_tool_args_telemetry`（上限 180 字符）与 `format_tool_result_telemetry`（上限 700 字符），生成紧凑脱敏 JSON 遥测摘要；
    2. 严格保留 `SECRET_ERROR_CODES` 排除与 `redact_telemetry_text` 前置脱敏（密钥/Bearer/JWT/DSN/邮箱/手机号），同时剥离内部 `_` 前缀字段与无信息噪音字段（`source_authority`、`ui_navigate`、`allowed_tools`、`ok` 态下的 `hint`）；
    3. 按优先级排列字段（如将 `question` 排在 `questions` 列表之前，避免 `get_resource:exam` 单题详情被列表挤出 700 字符窗口）；
    4. 对 `code_read_slices` / `code_read_skeletons` 的 `slices` / `skeletons` 条目仅保留 `path`、`start_line`、`end_line`、`lines`、`chars`、`truncated` 等元数据，绝不把原始多行源码正文灌入 trace / snapshot。
  - `server/app/ai/harness/loop/react_helpers.py`（549 → 533 行）：
    1. `ReActStepRecord` 新增可选字段 `ui_result_summary: str = ""`；
    2. `execute_single_agent_tool`（成功与 4 条错误路径）改为把紧凑脱敏遥测写入 `arguments_preview` / `result_preview`，同时继续用 `summarize_tool_result` 写入 `ui_result_summary`，将「面向用户的中文展示文案」与「面向 Trace / Online Judge 的遥测证据」彻底解耦；
    3. 清理未使用的 `summarize_tool_args` / `redact_telemetry_text` 导入。
  - `server/app/ai/harness/loop/process_timeline.py`（548 → 547 行）：
    - `finish_tool` 优先读取 `result_summary or step_rec.ui_result_summary or step_rec.result_preview`，保持前端 `tool_done` / `part_update` 中文展示文案 100% 不变（`part_stream.py` 零改动），且兼容直接构造 `result_preview` 的既有单测。
  - `server/app/ai/rsi/_snapshot_redact.py`（新增 106 行）+ `server/app/ai/rsi/snapshots.py`（544 → 507 行）：
    1. 为满足受管模块 `<= 550` 行门禁，将 `_clean_text`、`_sanitize_bounded_obj`、`_bounded_list_by_bytes` 原样抽离至 `_snapshot_redact.py`（脱敏正则零改动）；
    2. `build_study_chat_snapshot`：对遗留 trace 中的 UI 占位词 `"已完成查证并纳入本轮推导"`（或非渲染/非计划类 `ok` 工具空预览）显式标记 `placeholder_preview: true` 且不再将该占位词冒充 `result_preview`；将 `tool_outputs` 字节上限由 `4500` 提至 `9600` 以完整容纳 6 条带实参/结果的调用，并在 `react` 中输出 `included_tool_outputs_count` / `omitted_tool_outputs_count`；
    3. `build_exam_scoring_snapshot`：始终输出 `total_steps_count`、`included_steps_count`、`omitted_steps_count` 与 `truncated_fields`（字节上限截断标记 `"step_results"`；第 5 题起省略详情标记 `"step_details"`）；
    4. `build_exam_generation_snapshot`：将选择题选项上限由 `100` 提至 `260` 字符、默认 `max_sample_bytes` 由 `4096` 提至 `6000`；超出 260 字符或超过 6 个选项时标记 `options_truncated: true`，并始终输出 `total_questions_count`、`included_questions_count`、`omitted_questions_count`、`truncated_fields`。
  - `server/tests/test_online_judge_snapshot_fidelity.py`（新增 4 个确定性 Red → Green 用例）。
- **未改动项（严格隔离 Track A）**：`server/app/ai/harness/loop/part_stream.py`、`server/app/ai/rsi/judge_rubrics.py`、`server/app/ai/rsi/online_judge.py`、`evolution.py` 均未改动；未触碰盲测集。

## 二、具体优化思路是什么
- **根因证据链**：
  1. `react_helpers.py:314-315` 原先直接把 UI 展示辅助函数 `summarize_tool_args` / `summarize_tool_result` 的输出塞进了 `ReActStepRecord.arguments_preview` / `result_preview`（再序列化进 `trace["agent_react"]["steps"]` 和 Online Judge 快照）。
  2. 对 `get_resource(kind="exam", id="41:1..41:5")`，`summarize_tool_args` 丢弃了 `id` 只剩 `"测评记录"`；而 `summarize_tool_result` 只识别 `items` 等复数列表键，不识别 `get_resource` 的单数 `item` 键，统一兜底返回 `"已完成查证并纳入本轮推导"`。对 `get_settings`，`items` 缺少 `title`/`snippet` 也只返回 `"命中 1 条"`。于是 `qwen4-max` Judge 既看不出 5 次并行调用参数不同，也看不见任何工具返回，批量误判 `hallucination` 与 `redundant_tools`。
  3. `build_exam_scoring_snapshot` 通过 `_bounded_list_by_bytes(..., max_bytes=4500)` 静默丢弃后半题，且第 5 题起省略详情，却未输出任何计数或截断标记，导致 Judge 把 `9.2/25` 与截断后的 `3.775/10` 误判为算术对不上。
  4. `build_exam_generation_snapshot` 在 `100` 字符处静默截断 MCQ 选项且无截断标识，导致 Judge 抱怨正确选项语意不完整。
- **方案取舍**：
  - 不改 `part_stream.py` 的用户面中文文案，而是新增 `ui_result_summary` 将 UI 展示与遥测证据解耦，避免把原始 JSON 暴露给终端用户，也避免破坏既有前端/时间线单测；
  - 对源码工具显式剔除原始多行代码正文，兼顾可观测性与隐私安全红线；
  - 本 PR 严守纯确定性遥测/快照修复（Track A），不混入 Judge Prompt 调整。

## 三、为什么觉得有效
1. **因果机理**：修复后 Online Judge 可直接看见每次工具调用的真实脱敏参数（如 `{"kind":"exam","id":"41:1"}`）、结构化返回摘录（如题干/得分/配置值）、代码片段元数据（无原文泄露）、旧占位预览标识（`placeholder_preview`）、完整 MCQ 选项（<= 260 字符）以及精确的计数与 `truncated_fields` 声明，从源头消除因快照失明/静默截断导致的虚假 `hallucination`、`redundant_tools` 与算术/选项误判。
2. **Red → Green 与门禁实证（基于 `origin/dev@675dfc73`）**：
   - **Red（补丁前）**：`python -m pytest server/tests/test_online_judge_snapshot_fidelity.py -v --tb=short` 退出码 `1`（**4 failed / 4 collected**）：`get_resource` 实为 `arguments_preview='测评记录'` / `result_preview='已完成查证并纳入本轮推导'`、`RAW_SECRET_REJECTED` 未清空 `arguments_preview`、`scoring` 缺 `total_steps_count`、`exam_generation` 选项在 100 字符处截断。
   - **Green（补丁后）**：
     - 专项复现（`test_online_judge_snapshot_fidelity.py`）：**4 / 4 passed**（`0.08s`，exit `0`）。
     - 定向回归 + 架构门禁（含 `test_process_timeline_and_parallel_react.py`、`test_chat471_slice3_quality_perf.py`、`test_chat445_regressions.py`、`test_plan_c_parts_and_incremental_sse.py`、`test_rsi_flywheel_self_hardening.py`、`test_b1_bounded_react.py`、`test_chat478_zh_thinking_and_tool_fixes.py`、`test_architecture_boundaries.py`）：**70 / 70 passed**（`15.56s`，exit `0`）。
     - Ruff：CI 门禁规则集（`E9,F,B`）全过；新增及 `snapshots.py` 文件全量 `ruff check` 全过（注：`process_timeline.py` 与 `react_helpers.py` 存在 `origin/dev` 既有 `I001` 导入排序提示，未做无关扩行重排以守住 `<= 550` 行上限）。
     - 行数核查：`telemetry_preview.py` 166L、`react_helpers.py` 533L、`process_timeline.py` 547L、`_snapshot_redact.py` 106L、`snapshots.py` 507L（均 `<= 550`）。
     - **`bugfix-gate` 裁决**：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`）。
     - 注：`test_dual_career_isolation_and_binding.py` 在本机无个人安全环境变量时于模块顶层导入 `app.main` 触发 `require_secure_personal_startup()` 报错，将由远端 GitHub Actions 完整 PostgreSQL CI 覆盖验证。
3. **后续 Track B 建议（不在本 PR 范围内）**：
   - 在 `server/app/ai/rsi/judge_rubrics.py` 中显式指导 Judge：遇到 `placeholder_preview=true` 时不得仅因预览缺失判幻觉；评估总分与步骤一致性前先核对 `total_steps_count` / `included_steps_count` / `omitted_steps_count` / `truncated_fields`；评估选项完整性前先核对 `options_truncated`。
4. **风险与回滚**：仅涉及遥测摘要构造、步骤记录可选字段与快照序列化（无数据库迁移/无协议破坏/无前端改动），可通过 `git revert` 一键回滚。
