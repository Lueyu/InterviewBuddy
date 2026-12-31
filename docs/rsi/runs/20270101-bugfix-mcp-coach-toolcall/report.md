# RSI 优化报告 · 20270101-bugfix-mcp-coach-toolcall（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`mcp-coach-toolcall-attr-error`（P1 运行时崩溃：`mcp_coach._run_llm_coach_loop` 误将 `AgentAdapter.complete()` 返回的 `tuple[ToolCallItem, ...]` 当作 dict 列表读取并调用 `.get("id")`）
- **分支 / 基线**：`rsi/20270101-bugfix-mcp-coach-toolcall`（基于 `origin/dev@789b5976`）
- **改动文件与 Diff 要点**：
  - `server/app/domains/study/mcp_coach.py`（357 → 358 行，`<= 550`）：
    1. 复用既有导出 helper `app.ai.llm.adapter._normalize_tool_call`（位于 `types.py:48-72`，已由 `adapter/__init__.py` 导出，支持 `ToolCallItem.to_wire()` 与标准 OpenAI function-call dict 校验归一化，零重复造轮子）；
    2. 将 `res.tool_calls[:4]` 归一化为标准 OpenAI function-call dict 列表 `wire_calls`（`{"id": ..., "type": "function", "function": {"name": ..., "arguments": ...}}`），并同步写入 `assistant` 消息的 `tool_calls` 字段（保持与后续 `role="tool"` 观察消息 1:1 配对，避免 >4 调用时产生孤儿 `tool_call_id`）；
    3. 直接读取 `tc["function"]["name"]`、`tc["function"]["arguments"] or "{}"` 与 `tc["id"]`，消除静默丢弃 `ToolCallItem` 及 `AttributeError`；
    4. 按 `ruff I001` 整理文件顶部 1 行 `import logging` 顺序（无行为变化）。
  - `server/tests/test_mcp_policy.py`：
    - 将 `test_mcp_coach_extracts_ui_visual_block_and_respects_denied_llm` 中掩盖崩溃的 dict mock 替换为真实 `ToolCallItem` 实例；同步按 `ruff I001` 整理既有 import 顺序（无行为变化）。
  - `server/tests/test_rsi_mcp_coach_toolcall.py`（新增 3 条 Red→Green 回归测试）：
    1. 经公开入口 `run_mcp_coach` 传入真实 `ToolCallItem`（`render_visual`），断言无 `AttributeError`、未降级到 `_build_deterministic_reply`、`assistant.tool_calls` 为标准 OpenAI dict 列表且通过 `normalize_messages()` 校验、`role="tool"` 的 `tool_call_id` 精确匹配且 `obs["ok"] is True`、Round 2 返回真实回答与 `analogy_card`；
    2. 验证历史 OpenAI dict 形态 `tool_calls` 仍兼容并归一化为 list[dict]；
    3. 验证受限/未知工具与 5 个并发 `ToolCallItem` 被精确截断至 4 个、1:1 `tool_call_id` 配对并返回 `error_code="TOOL_NOT_AVAILABLE"`。
- **全仓其他调用点排查结果（仅汇报、未混改）**：
  - 扫描 `server/app/**/*.py` 全部 `.tool_calls`、`tool_call` + `.get(`、`tc["..."]` 及 `adapter.complete(` 调用点：
    - **未发现其他误把 `res.tool_calls` 当 dict 调用 `.get(` 或下标访问的 `adapter.complete` 调用点**；
    - `react.py:143` 复用 `_rh._sanitize_tool_call_wire(tc)`（内部调 `tc.to_wire()`）；`react.py`、`react_executor.py`、`react_helpers.py` 均通过 `.name`/`.arguments` 属性读取 `ToolCallItem`；
    - `trajectory.py:52`（`serialize_tool_calls`）与 `types.py:48`（`_normalize_tool_call`）均已同时兼容 `ToolCallItem` 与 `Mapping`；
    - `replay_transport.py:80,132,219,269`、`replay_service.py:49`、`transport.py:278,357,412` 均处理 dict 载荷/序列化边界（其中 `replay_transport.py:264` 原样透传 `LLMCallResult.tool_calls`）。
- **严守单变量边界**：未修改 `mcp_coach.py` 策略/脱敏边界、`except Exception` 兜底逻辑（第 306 行，留作独立议题）或 `test_rsi_prompt_bundle_telemetry.py`；未读取 `blind/cases.jsonl`。

## 二、具体优化思路是什么
- **根因定位**：
  1. `AgentAdapter.complete()` 的契约类型是 `LLMCallResult.tool_calls: tuple[ToolCallItem, ...]`（`server/app/ai/llm/adapter/types.py:16-34`）；
  2. 旧 `mcp_coach.py:149-174` 直接把 `tuple[ToolCallItem, ...]` 塞入 `assistant` 消息、在第 151 行用 `isinstance(tc, dict)` 静默丢弃全部真实 `ToolCallItem`、并在第 174 行执行 `tc.get("id")` 抛 `AttributeError: 'ToolCallItem' object has no attribute 'get'`；
  3. 该崩溃被 `run_mcp_coach` 外层 `except Exception` 吞掉，静默降级为 `_build_deterministic_reply`，且既有单测 `test_mcp_policy.py:384` 用 dict mock 掩盖了这一 P1 缺陷。
  4. 此外旧代码将全部 `res.tool_calls` 写入 `assistant` 消息却只执行 `res.tool_calls[:4]`，一旦返回 >4 个工具调用，Round 2 会因孤儿 `tool_call_id` 被上游 API 拒绝。
- **方案取舍**：
  - 直接复用 `app.ai.llm.adapter._normalize_tool_call`（`types.py` 单一事实源），而非在 `mcp_coach.py` 新造转换函数，确保与 `normalize_messages()` 契约 100% 一致；
  - 对 `res.tool_calls[:4]` 统一归一化后再写入 `assistant.tool_calls` 与逐项执行，确保 `assistant` 与 `tool` 观察消息严格 1:1 配对。

## 三、为什么觉得有效
1. **因果机理**：真实 `ToolCallItem` 经 `to_wire()` 正确序列化为标准 OpenAI dict 列表后，工具可真实执行、`role="tool"` 观察值按精确 `tool_call_id` 回灌 Round 2，彻底消除 `AttributeError` 及其引发的静默模板降级，并保持历史 dict 兼容与 4 调用上限配对正确性。
2. **Red → Green 与门禁实证（基于 `origin/dev@789b5976`）**：
   - **Red（补丁前）**：`tests/test_rsi_mcp_coach_toolcall.py` 退出码 `1`（**3 failed / 3**）：真实 `run_mcp_coach` 触发警告 `MCP coach LLM loop fell back to deterministic summary: 'ToolCallItem' object has no attribute 'get'` 并返回确定性模板；未知/5 调用测试直抛 `AttributeError`；旧 dict 测试因 `assistant.tool_calls` 为 `tuple` 而非 `list` 失败。
   - **Green（补丁后）**：
     - 专项复现（`test_rsi_mcp_coach_toolcall.py`）：**3 / 3 passed**（exit `0`）。
     - 回归 + 架构门禁（`test_mcp_policy.py`、`test_mcp_grading_boundary.py`、`test_mcp_registry_parity.py`、`test_rsi_prompt_bundle_telemetry.py`、`test_architecture_boundaries.py`）：**34 / 34 passed**（合专项共 **37 / 37 passed**，exit `0`）。
     - `ruff check`（3 个改动/新增 Python 文件）：`All checks passed!`（exit `0`）。
     - **`bugfix-gate` 裁决**（`D:\agent-interview\.agent-runs\rsi\bugfix-gate-20270101-mcp-coach-toolcall.json`）：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`, `repro_before = exit 1 / 3`, `repro_after = exit 0 / 3`, `regression = exit 0 / 34`）。
3. **风险与回滚**：仅涉及 `mcp_coach.py` 单个调用循环与 2 个单测文件，无 DB/迁移/前端/Schema/提示词变更，可单条 `git revert <merge_sha>` 回滚。后续可在独立单变量 PR 中评估收窄 `run_mcp_coach` 第 305 行兜底异常并显式标记降级状态（`degraded=true`）。
