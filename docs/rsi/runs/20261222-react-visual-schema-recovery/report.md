# RSI 优化报告 · 20261222-react-visual-schema-recovery（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（确定性工具契约与观测回传 Bugfix Track · `tier2_bugfix`，`target_domain = "bugfix"`；本次仅走确定性 Red→Green 单测与回归门禁，未跑实机 LLM 评测，严格遵守 AI 质量域反伪造实测规则）
- **目标错误指纹**：`tool:8c5943a9c35b4eb4`（线上 `render_visual` / `INVALID_VISUAL_SCHEMA`）
- **分支 / PR**：`rsi/20261222-react-visual-schema-recovery` → `dev`（基于 `origin/dev@16f97079`）
- **改动文件与 Diff 要点**：
  - `server/app/ai/harness/tools/generic/visual_tool.py`（124L → 284L）：
    - 在 `validate_render_visual_call` 的全部校验失败返回（`UNKNOWN_VISUAL_KIND`、`INVALID_VISUAL_SPEC`、`ValidationError`、`VISUAL_VALIDATION_FAILED`）上附带低基数、脱敏的 `extra={"validation_fields": ...}`（复用 `extract_validation_fields(exc)`，对 `extra_forbidden` 统一归约为 `<extra_field>`，绝不回显未信任键名或输入值）。
    - 新增 `execute_render_visual_arguments`，在进入同一套严格 Pydantic 与证据溯源校验之前，安全解析字符串化 JSON `spec`（拒绝 `NaN`/`Infinity`）并将扁平传参 `{kind, ...}` 规范化为 `{kind, spec: {...}}`；当 `spec` 缺失、非法 JSON 或非对象时，透传至 `validate_render_visual_call` 返回带目标 `kind` 的结构化 `teaching_error`（含 `expected_schema`、`suggestions`、`validation_fields`），彻底消除裸字符串 `"spec must be an object"`。
    - 新增 `build_visual_rejection` 与 `_bound_expected_schema`（上限 3600 字符，超限自动压缩保留 `required` 与精简 `properties` 摘要），在可恢复重试时向 LLM 转发有界 `expected_schema`、`suggestions` 与 `validation_fields`，并为 `ReActStepRecord` 生成尊重 `SECRET_ERROR_CODES` 与 `redact_telemetry_text` 脱敏规则的预览字段。
  - `server/app/ai/harness/loop/react_helpers.py`（550L → 544L）：
    - `execute_visual_render_call` 统一委托 `execute_render_visual_arguments` 处理 `render_visual`。
    - `_extract_visual_dedup_key` 兼容字符串化 `spec` 与扁平传参，保证不同包装形态的同标题卡片仍准确去重。
    - `_append_synthetic_observation` 新增可选关键字参数 `tool_target`、`validation_fields`、`arguments_preview`、`result_preview` 并写入 `ReActStepRecord`（100% 向后兼容既有调用方）。
  - `server/app/ai/harness/loop/react.py`（526L → 531L）：
    - `render_*` 分支统一计算 `v_target = extract_tool_target(tc.name, tc.arguments)` 并写入 `ReActStepRecord`。
    - 视觉校验失败分支改为通过 `build_visual_rejection` 构造 `rej_payload` 与脱敏遥测字段：保留既有 `error_code="invalid_visual_schema"` / `"visual_schema_retry_exhausted"` 与重试上限行为 100% 不变，同时把有界 `expected_schema`、`suggestions`、`validation_fields` 传回模型，并将 `validation_fields` 与脱敏 `result_preview` 落盘到 `ReActStepRecord`。
  - `server/tests/test_render_visual_schema_recovery.py`：新增 6 条确定性 Red→Green 回归测试，覆盖字符串化 `spec`、扁平 `{kind, ...}` 规范化与零放宽严格校验、畸形/空 `spec` 与未知 `kind` 结构化 `teaching_error`、ReAct 观测回传与 `ReActStepRecord` 遥测记录、重试上限与跨形态去重，以及 `SECRET_ERROR_CODES` 与敏感文本脱敏及超大 schema 截断保护。

## 二、具体优化思路是什么
- **触发问题与线上证据**：
  - 线上 ECS 遥测（`https://interview-buddy.com`，近 14 天截至 2026-12-20 `ebaf33a8`，样本 `session:447:msg:2808`）显示 `render_visual` 错误率高达 **70%**（首次通过率仅 30%，7/10 次失败报 `INVALID_VISUAL_SCHEMA`，其中 `deepseek-v4-flash` 6/9 失败），将全局 `tool_actionable_first_pass_rate` 拉低至 79.0%。
  - 在 `msg:2808` 中，模型第 1 轮先调用了 `describe_capabilities(query="diagram")`，仍于第 2、3 轮连续两次命中 `invalid_visual_schema`，且遥测 `validation_fields` 为空（`[]`），直到第 4 轮才成功。
- **三处根因拆解**：
  1. **观测信息在 `react.py` 被丢弃**：`validate_render_visual_call` 本已生成包含 `expected_schema`、`suggestions` 的结构化 `teaching_error`，但 `react.py` 仅截取 `message` 拼成 `{"status": "rejected", "error_code": "invalid_visual_schema", "reason": warn_text}` 返回模型，迫使模型盲目重试；同时 `_append_synthetic_observation` 未记录 `tool_target`、`validation_fields` 和脱敏 `result_preview`，导致 RSI 遥测看不到失败字段与卡片类型（`validation_fields: []`）。
  2. **参数包装容错缺失且早退为裸字符串**：`react_helpers.py` 在 `raw_spec` 非 `Mapping` 时直接返回裸字符串 `"spec must be an object"`，既未解析模型常见的字符串化 JSON `spec` 或扁平 `{kind, ...}` 传参，也在 `spec` 确实缺失/畸形时绕过了 `validate_render_visual_call` 的结构化 schema 指引。
  3. **`visual_tool.py` 缺少 `validation_fields` 结构化字段**：`ValidationError` 捕获分支未像 `workflow_tool.py` / `resource_tools.py` 那样附带 `extract_validation_fields(exc)`，导致上下游无法聚类精确失配字段。
- **方案取舍**：
  - **严格零放宽校验**：绝不放宽 Pydantic 校验（含 `extra="forbid"`、嵌套 `diagram.kind` 必填项、`basis="project"` 证据溯源检查），仅做参数载体规范化与结构化纠错观测透传；工具 JSON Schema 对外字节保持 100% 不变，不影响 Prefix KV-Cache。
  - **单点收敛 + 严格 550 行门禁**：`react_helpers.py` 原本已触顶 550 行，将 `render_visual` 规范化与拒绝载荷构造收敛至 `visual_tool.py`（284L），使 `react_helpers.py` 反而精简至 544L，`react.py` 维持 531L，全部满足架构红线。

## 三、为什么觉得有效
1. **因果机理**：
   - 字符串化 `spec` 与扁平非嵌套 `kind` 卡片（如 `analogy_card`、`table` 等）可在首轮直接通过规范化后进入同一套严格校验，消除无意义的包装报错；
   - 真正字段错误或缺失 `spec` 时，模型首轮拒绝观测即拿到精确的 `validation_fields`、`suggestions` 与完整有界 `expected_schema`（13 种内置卡片 schema 均在 652–2808 字符，完整落入 3600 字符上限），无需盲猜字段重试；
   - `ReActStepRecord` 同步落盘 `tool_target`（如 `render_visual:diagram`）、低基数 `validation_fields` 与脱敏 `result_preview`，使后续线上 RSI 聚类可直接定位具体卡片类型与高发失配字段。
2. **确定性 Red→Green 与回归门禁实证**：
   - **Red（补丁前）**：`pytest --noconftest tests/test_render_visual_schema_recovery.py -q --tb=short` 退出码 `1`（6/6 失败，精确复现 `'spec must be an object'`、`expected_schema` 丢失、`validation_fields` 为空）。
   - **Green + 架构边界**：`pytest --noconftest tests/test_render_visual_schema_recovery.py tests/test_architecture_boundaries.py -q --tb=short` 退出码 `0`（20/20 通过，含 6 条新测试 + 14 条架构边界与 550 行上限检查）。
   - **非 PG 视觉/ReAct 回归集**：跨 `test_render_visual_schema_recovery.py`、`test_architecture_boundaries.py`、`test_harness_loop_termination_and_ports.py`、`test_process_timeline_and_parallel_react.py`、`test_w4_teaching_tools.py` 及 `test_chat19_harness_regressions.py` 视觉/ReAct 核心用例共 **56/56 通过**（退出码 `0`）。
   - **Ruff 阻塞规则检查**：`ruff check --select E9,F63,F7,F82,B023,B017,B005,B009,F811,B026,F402,E401,F841,B007,E741,E731` 退出码 `0`（`All checks passed!`）。
   - **门禁裁决**：`verdict = "KEEP"`（`tier2_bugfix`）。
3. **预期线上收益与风控回滚条件**：
   - 预期显著降低 `render_visual` 的 `INVALID_VISUAL_SCHEMA` 错误率与连续失败重试轮次，并恢复 `tool_reliability` 对视觉卡片失败字段的可观测性。
   - 回滚方式：纯内存工具校验与观测构造改动，无数据库变更或外部协议变更，可直接 `git revert`。
