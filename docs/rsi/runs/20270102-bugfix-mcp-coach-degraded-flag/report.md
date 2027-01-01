# RSI 优化报告 · 20270102-bugfix-mcp-coach-degraded-flag（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`mcp-coach-silent-degraded-fallback`（违背 `No Silent Fallback` 全局红线：`mcp_coach.run_mcp_coach` 在缺少凭据、工作区未授权模型、上游失败或 `_run_llm_coach_loop` 抛异常回落至 `_build_deterministic_reply` 时，未显式标注降级字段，且异常分支直接记录原始 `exc` 存在凭据泄漏风险）
- **分支 / 基线**：`rsi/20270102-bugfix-mcp-coach-degraded-flag`（基于 `origin/dev@5537056f`）
- **改动文件与 Diff 要点**：
  - `server/app/domains/study/mcp_coach.py`（358 → 381 行，`+27 / -4`，`<= 550`）：
    1. 复用既有脱敏原语 `app.platform.security.chat_secret_guard.redact_telemetry_text`（先脱敏后截断）；
    2. 为全部确定性兜底路径补齐显式 `degraded_reason`：工作区 `source == "denied"` → `EXTERNAL_MODEL_NOT_GRANTED`，缺少 `api_key` → `NO_ACTIVE_LLM_CREDENTIALS`，`_run_llm_coach_loop` 返回 `None` → `LLM_UPSTREAM_UNAVAILABLE`，`_run_llm_coach_loop` 抛异常 → `LLM_LOOP_ERROR:<脱敏后异常摘要(max_len=160)>`（且 warning 日志同步只打印脱敏摘要，不打原始 `exc`）；
    3. 在返回载荷与持久化 `StudyMessage.coach` 中统一写入 `generation_mode`（`"degraded_no_llm"` / `"llm"`）、`degraded`（`True` / `False`）与 `degraded_reason`（正常为 `None`），保留既有 `ok: True` / `status: "ok"` 等契约字段零破坏；
    4. 修正 `StudyMessage.model` 归因：降级时固定记录 `"deterministic-fallback"`，避免在未调用或调用失败时误标为配置模型名（如 `gpt-4o-mini`）；正常 LLM 路径继续记录 `cfg["model"]`（缺省 `"unknown"`）。
  - `server/tests/test_rsi_mcp_coach_degraded_flag.py`（新增 5 条 Red→Green 回归测试）：
    1. 缺失 `api_key` 兜底路径：断言 `degraded=True`、`generation_mode="degraded_no_llm"`、`degraded_reason="NO_ACTIVE_LLM_CREDENTIALS"`、`StudyMessage.model=="deterministic-fallback"`、`StudyMessage.coach` 持久化一致，且经过 `format_mcp_tool_result` 后 `structuredContent` 完整保留降级字段；
    2. `source == "denied"` 兜底路径：断言 `degraded_reason="EXTERNAL_MODEL_NOT_GRANTED"` 且不误记 `gpt-4o-mini`；
    3. `_run_llm_coach_loop` 抛异常兜底路径：注入模拟 OpenAI Key、GitHub PAT、`api_key=` 与邮箱，断言 `degraded_reason` 以 `LLM_LOOP_ERROR:RuntimeError:` 开头且响应与 warning 日志均不含任何原始凭据/邮箱并出现 `[REDACTED` 标记；
    4. `_run_llm_coach_loop` 返回失败/空内容路径：断言 `degraded_reason="LLM_UPSTREAM_UNAVAILABLE"` 与 `model="deterministic-fallback"`；
    5. 正常 LLM 路径：断言 `degraded=False`、`generation_mode="llm"`、`degraded_reason=None` 且 `model=="gpt-4o-mini"`。
- **严守单变量边界**：未改动 `_run_llm_coach_loop` 3 元组返回签名（兼容既有单测）、未改动 MCP 权限与脱敏边界、未改动前端/DB/Schema、未读取 `blind/cases.jsonl`。

## 二、具体优化思路是什么
- **根因定位**：
  1. PR #655 review 发现的隐患：`server/app/domains/study/mcp_coach.py:286-350` 在 `not has_llm`、`reply_text is None` 以及 `except Exception` 三类回落路径下均直接返回 `_build_deterministic_reply(...)` 且附带 `ok=True, status="ok"`，既未提供 `degraded` / `generation_mode` / `degraded_reason` 供调用方与遥测识别，也将 `StudyMessage.model` 误记为 `cfg["model"]`；
  2. 异常兜底日志直接 `%s` 输出 `exc`，若上游异常文本携带 API Key、Bearer Token 或邮箱信息，会造成日志泄密；
  3. 消费者核查：`tools_bridge._execute_ask_coach` 通过 `format_mcp_tool_result(coach_out, is_error=not bool(coach_out.get("ok", True)))` 原样透传脱敏后的字典到 MCP `structuredContent`，`web/` 无直接依赖旧字段的消费者；`test_mcp_policy.py`、`test_rsi_mcp_coach_toolcall.py`、`test_rsi_prompt_bundle_telemetry.py` 均保留兼容。
- **方案取舍**：
  - 复用仓库既有 canonical 词汇（`EXTERNAL_MODEL_NOT_GRANTED`、`NO_ACTIVE_LLM_CREDENTIALS`、`LLM_UPSTREAM_UNAVAILABLE`、`generation_mode="degraded_no_llm"`）与既有 `redact_telemetry_text`，不另造新脱敏器或新枚举；
  - 保持 `ok=True` / `status="ok"` 向后兼容，新增 `generation_mode` / `degraded` / `degraded_reason` 三元组字段对齐 `dream_report.py`、`workspace_resolver.py` 与 `resume_intake.py` 既有契约。

## 三、为什么觉得有效
1. **因果机理**：所有确定性兜底出口统一经过同一 `degraded` / `provenance` 收口点，彻底消除“静默用模板冒充 LLM 回答”与“模型名假归因”，并在异常进入日志与返回值前强制执行先脱敏后截断。
2. **Red → Green 与门禁实证（基于 `origin/dev@5537056f`）**：
   - **Red（补丁前）**：`tests/test_rsi_mcp_coach_degraded_flag.py` 退出码 `1`（**5 failed / 5**，均因缺少 `degraded` 显式字段失败）。
   - **Green（补丁后）**：
     - 专项复现（`test_rsi_mcp_coach_degraded_flag.py`）：**5 / 5 passed**（exit `0`）。
     - 回归 + 架构门禁（`test_rsi_mcp_coach_toolcall.py`、`test_mcp_policy.py`、`test_mcp_grading_boundary.py`、`test_mcp_registry_parity.py`、`test_rsi_prompt_bundle_telemetry.py`、`test_architecture_boundaries.py`）：**37 / 37 passed**（合专项共 **42 / 42 passed**，exit `0`）。
     - `ruff check`（改动与新增 2 个 Python 文件）：`All checks passed!`（exit `0`）。
     - **`bugfix-gate` 裁决**（`D:\agent-interview\.agent-runs\rsi\bugfix-gate-20270102-mcp-coach-degraded.json`）：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`, `repro_before = exit 1 / 5`, `repro_after = exit 0 / 5`, `regression = exit 0 / 37`）。
3. **风险与回滚**：仅涉及 `mcp_coach.py`（381 行）与 1 个新增测试文件，无 DB/迁移/前端/Schema 变更，可单条 `git revert <merge_sha>` 安全回滚。
