# RSI 优化报告 · 20270102-bugfix-subagent-streaming-fuse（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`subagent-runtime-nonstreaming-hardcoded-timeout`（遥测 `pull-20270101T180128Z.json` 7d `summary.agent`：`timeout=2`、`stream_share=63.9%`、`p99=142959ms`）
- **分支 / 基线**：`rsi/20270102-bugfix-subagent-streaming-fuse`（基于 `origin/dev@f259453c`）
- **改动文件与 Diff 要点**：
  - `server/app/ai/harness/subagents/runtime.py`（339 → 386 行，`+50 / -3`，`<= 550`）：
    1. 新增 `_positive_finite_float` 与 `_read_subagent_fuse_defaults`：从 `settings.subagent_deep_dive_timeout_seconds` / `settings.study_timeout_seconds`（兜底 `MAX_STUDY_TIMEOUT_SECONDS`）与 `settings.study_first_content_timeout_seconds`（兜底 `TurnFuse` 的 `DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS`）派生外层墙钟与流静默超时，消灭硬编码 `180.0`；
    2. 在 `build_subagent_llm_caller` 内增加 `fallback_deadline_ref`，仅当 `wall_deadline_getter` 返回 `None` 时跨轮复用单调兜底截止时间；非空 `wall_deadline_getter` 仍严格优先；
    3. 改为 `stream=True`，通过 `TurnFuse(wall_deadline=now + total_cap, stream_idle_timeout=idle_default).effective_stream_idle_timeout(now=now)` 算出 `idle_cap`（严格满足 `0 < idle_cap <= total_cap <= MAX_STUDY_TIMEOUT_SECONDS`）；
    4. 仅在当次调用浅拷贝 `call_cfg = {**base_cfg, "stream_idle_timeout": idle_cap}` 上启用 `ChatCompletionStream` 活动看门狗，不原地污染 `resolved_state["cfg"]`（`caller.cfg`），并同步透传 `timeout=idle_cap`、`total_timeout=total_cap`、`first_content_timeout=idle_cap`；
    5. `prompt_bundle`、`prompt_cache_key`、`cache_prefix=True`、`billing_scope`、`tools` 与 `tool_choice` 保持字节级一致。
  - `server/tests/test_rsi_subagent_streaming_fuse.py`（新增 4 条 Red→Green 测试）：
    1. `dl is None` 时走 `settings`/`TurnFuse` 派生值并开启 `stream=True`、`stream_idle_timeout` 不污染 `caller.cfg`、保留 `prompt_bundle` 与 `prompt_cache_key` 字节级一致；
    2. `subagent_deep_dive_timeout_seconds` 优先级、显式 `wall_deadline_getter` 严格覆盖且将 `idle_cap` 钳到 `<= total_cap`、超大 deadline 钳到 `<= MAX_STUDY_TIMEOUT_SECONDS`、过期 deadline（`< 0.5s`）直接返回 `timeout`；
    3. 真实 `AgentAdapter.complete` + `ChatCompletionStream`（`httpx.MockTransport` SSE）：验证 `reasoning_content` + 分片 `tool_calls` + `cached_tokens` 往返无损，以及静默卡顿流在 `stream_idle_timeout` 快速失败（`error.kind == "timeout"`、`meta.stream_error == "stream_idle_timeout"`）；
    4. `get_settings()` 抛异常时兜底到 `MAX_STUDY_TIMEOUT_SECONDS` 与 `DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS`（而非硬编码 `180.0`）。
- **严守单变量边界**：未改动 `project_deep_dive.py`、未改动 `AgentAdapter`/`ChatCompletionStream` 传输层契约、未改动 `blind/cases.jsonl`、未引入无依据魔鬼数字或 `inspect.signature` 假兼容分支（已核查 `server/tests/` 下所有相关 fake adapter 均接受 `**kwargs`）。
- **顺带发现（未改动，留后续追踪）**：`server/app/domains/study/curriculum/author_cloud_runner.py:386` 读取了 `config.py` 中不存在的 `study_stream_idle_timeout_seconds`，导致始终回退 `90.0` 而非 `study_first_content_timeout_seconds`。

## 二、具体优化思路是什么
- **根因拆解**：
  1. `server/app/ai/harness/subagents/runtime.py:255-269` 原先以非流式 `adapter.complete(..., timeout=max(0.5, rem))` 调用 LLM，既不开启 `stream=True`，也未设置 `total_timeout` / `first_content_timeout` / `cfg["stream_idle_timeout"]`。上游一旦静默挂起，调用会盲等完整墙钟（最多 180s+）才触发通用超时；同时长思考/多工具子代理无法借 SSE 增量重置活动看门狗，也不上报真实流式首包/静默错误码（如 `stream_idle_timeout`）。
  2. 当 `wall_deadline_getter` 返回 `None` 时硬编码 `180.0` 违反全局 `Outer Fuse Only` 约束；当 `dl` 超出 `MAX_STUDY_TIMEOUT_SECONDS`（1800s）时直接传入 `total_timeout` 会被 `AgentAdapter.complete` 以 `configuration` 拒绝。
- **方案取舍**：
  - 复用 `turn_runner.py:132` 与 `react_executor.py:113` 既有的 `study_first_content_timeout_seconds`（兜底 `TurnFuse.DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS = 90.0`）作为 `stream_idle_timeout` 配置源，不新增配置字段；
  - 将 `timeout` 与 `first_content_timeout` 设为 `idle_cap`、`total_timeout` 设为 `total_cap`（对齐 `stream_runner.py:331`）：既保证 TCP/响应头/静默分片在 `idle_cap` 快速失败，又保证持续输出推理或工具分片的子代理仅受外层 `total_cap` 约束；
  - 未启用 `allow_length_finish=True`：子代理输出为结构化 JSON / `tool_calls`，截断输出必须以 `output_truncated` 显式失败，不能静默吞下残缺 JSON。

## 三、为什么觉得有效
1. **因果机理**：流式 SSE + `ChatCompletionStream` 活动看门狗将“盲等墙钟”替换为“静默快速熔断（`stream_idle_timeout`）+ 活跃持续放行（受 `total_timeout` 外层兜底）”，且 `meta.stream_error` 与 `error.kind` 无缝流入 `AgentAdapter` 的 `agent_metrics`（`timeout:stream_idle_timeout`）与 `budget_guard.classify_llm_stop_reason`，同时保持前缀 KV-Cache 字节级不变。
2. **Red → Green 与门禁实证（基于 `origin/dev@f259453c`）**：
   - **Red（补丁前）**：`tests/test_rsi_subagent_streaming_fuse.py` 退出码 `1`（**4 failed / 4**：3 条因未传 `stream=True`，1 条真实 `AgentAdapter` 对 SSE 流返回 `LLM_INVALID_RESPONSE`）。
   - **Green（补丁后）**：
     - 专项复现（`tests/test_rsi_subagent_streaming_fuse.py`）：**4 / 4 passed**（exit `0`）。
     - 本地回归 + 架构门禁（`test_rsi_prompt_bundle_telemetry.py`、`test_architecture_boundaries.py`、`test_outer_fuse_harness_refactor.py`、`test_turn_fuse_sota.py`、`test_r3_mcp_subagent.py`、`test_g3_g2_subagents_and_checkpoints.py`）：**54 / 54 passed**（合专项共 **58 / 58 passed**，exit `0`）。注：本机开发库密码为短占位串，导入 `app.main` 的 `test_g2_checkpoints_api_enforces_developer_role_and_supports_fork` 与 `test_sota_obs_slice2_fuse_subagent_slo_metajudge.py` 留由 GitHub Actions CI ephemeral PG16（合规 40 位密码）全量验收。
     - `ruff check`（改动与新增 2 个 Python 文件）：`All checks passed!`（exit `0`）。
     - **`bugfix-gate` 裁决**：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`, `repro_before = exit 1 / 4`, `repro_after = exit 0 / 4`, `regression = exit 0 / 54`, `diff_files = ["server/app/ai/harness/subagents/runtime.py"]`）。
3. **风险与回滚**：仅修改 `runtime.py`（386 行）并新增 1 个测试文件，无 DB/迁移/前端/Schema 变更，合并后可单条 `git revert <merge_sha>` 安全回滚。上线后重点观察 `/dev/telemetry` 的 `summary.agent.stream_share`、`timeout` 细分（`timeout:stream_idle_timeout`）与 `p99`。
