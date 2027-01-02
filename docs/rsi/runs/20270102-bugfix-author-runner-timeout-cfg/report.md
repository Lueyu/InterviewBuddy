# RSI 优化报告 · 20270102-bugfix-author-runner-timeout-cfg（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`author-runner-nonexistent-timeout-settings`（来源：Item 5B / PR #667 顺带发现）
- **分支 / 基线**：`rsi/20270102-bugfix-author-runner-timeout-cfg`（基于 `origin/dev@2306cbf8`）
- **改动文件与 Diff 要点**：
  - `server/app/domains/study/curriculum/author_cloud_runner.py`（548 → 544 行，`+4 / -8`，`<= 550`）：
    1. 第 381-382 行将不存在的 `settings.study_generation_timeout_seconds`（原静默回退 `600.0`）替换为 `app/config.py:106` 真实声明的外层墙钟配置 `settings.study_timeout_seconds`（兜底 `MAX_STUDY_TIMEOUT_SECONDS = 1800`），并去掉对合法 `1..59s` 配置的 `60.0` 静默抬升（改为 `max(1.0, ...)`，上限仍钳在 `MAX_STUDY_TIMEOUT_SECONDS`）；
    2. 第 383-384 行将不存在的 `settings.study_stream_idle_timeout_seconds`（原静默回退 `90.0`）替换为 `app/config.py:131` 真实声明的 `settings.study_first_content_timeout_seconds`（默认 `180s`，兜底 `TurnFuse` 的 `DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS = 90.0`，下界 `max(1.0, ...)`）。
  - `server/tests/test_rsi_author_runner_timeout_cfg.py`（新增 4 条 Red→Green 测试）：
    1. 真实 `Settings(_env_file=None)` 默认值透传 `wall_timeout = 1800.0`、`stream_idle_timeout = 180.0`；
    2. 自定义 `study_timeout_seconds=420` 与 `study_first_content_timeout_seconds=240` 生效；
    3. 同时携带旧的虚构属性名（`study_generation_timeout_seconds=111`、`study_stream_idle_timeout_seconds=22`）时完全忽略，只读取真实字段；
    4. 缺失/零值兜底到 `MAX_STUDY_TIMEOUT_SECONDS` / `DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS`，超上限钳位至 `1800.0`，小墙钟（`30s`）被诚实尊重且 `effective_stream_idle_timeout() <= 30.0`。
- **严守单变量边界**：未新增任何 `config.py` 配置项，未修改 `DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS` 语义，未改动 `author_cloud_runner.py:134-144`（`_on_reasoning` 与 `adapter.complete` 参数），未触碰 `blind/cases.jsonl`。

## 二、具体优化思路是什么
- **触发问题与定位证据**：
  - `server/app/domains/study/curriculum/author_cloud_runner.py:383,386`（引入于 `89e4739f`）通过 `getattr` 读取了 `app/config.py` 从未声明的两个字段：`study_generation_timeout_seconds` 和 `study_stream_idle_timeout_seconds`。全仓检索确认仅 `author_cloud_runner.py` 引用这两个字段名，导致生产运行时永远静默回退到硬编码 `600.0s` 墙钟与 `90.0s` 流静默超时，完全无视运维配置。
- **语义核查（排除误报）**：
  - 核查 `server/app/ai/llm/stream.py:328,366,408-410`：`ChatCompletionStream` 在每次 `content`、`reasoning_content`/`reasoning` 或 `tool_calls` 增量到达时均更新 `self._last_activity_ms = now_ms` 并触发 `_on_activity()`。因此 `author_cloud_runner.py:134-136` 的 `_on_reasoning` 仅负责 8 秒节流的 UI 进度心跳，不需要额外重置空闲计时；而 `stream_idle_timeout` 是严格意义上的静默间隔看门狗（而非活跃思考时长上限）。
  - 对照全仓其他 `TurnFuse` 调用点（`turn_runner.py:132`、`react_executor.py:113`、`subagents/runtime.py:237-244`、`study/chat/service.py:186`），全部统一读取 `settings.study_timeout_seconds`（默认 `MAX_STUDY_TIMEOUT_SECONDS = 1800`）与 `settings.study_first_content_timeout_seconds`（默认 `180`，PR #476 专为慢 TTFT 推理模型设定），与 `app/config.py:127-129` 注释完全一致。
- **方案取舍**：
  - 直接对齐上述 4 处既有约定，不新增冗余配置或新 helper 模块；顺带将行数从 548 行精简至 544 行，远离 550 行架构红线。
  - 未修改 `author_cloud_runner.py:142` 的 `timeout=total_cap`（留待独立单变量评审，不夹带传输层行为变化）。

## 三、为什么觉得有效
1. **因果机理**：课程生成（`concept_cloud` Markdown 与 `html_explorable`）重度依赖长推理模型。修复前，慢 TTFT/长思考前的静默期被错误压到 `90s`（配置 `study_first_content_timeout_seconds=180` 完全失效），总墙钟被暗锁在 `600s` 且不可通过 `STUDY_TIMEOUT_SECONDS` 调参；修复后统一回到 `TurnFuse` 单一事实源，同时挂死流仍受 `stream_idle_timeout`（`180s`）与 `_is_task_cancelled` 快速保护，不增加卡死盲等风险。
2. **Red → Green 与门禁实证（基于 `origin/dev@2306cbf8`）**：
   - **Red（补丁前）**：`tests/test_rsi_author_runner_timeout_cfg.py` 退出码 `1`（**4 failed / 4**：实测返回 `600.0`、`600.0`、`111.0`、`600.0`，分别偏离预期 `1800.0`、`420.0`、`500.0`、`1800.0`）。
   - **Green（补丁后）**：
     - 专项复现（`tests/test_rsi_author_runner_timeout_cfg.py`）：**4 / 4 passed**（exit `0`）。
     - 回归 + 架构门禁（`test_architecture_boundaries.py`、`test_rsi_prompt_bundle_telemetry.py`、`test_chat477_regressions.py`、`test_turn_fuse_sota.py`）：**49 / 49 passed**（合专项共 **53 / 53 passed**，exit `0`）。注：需合规 PG 密码的集成测试（如 `test_curriculum_author_a2a.py`）由 GitHub Actions CI PG16 全量验收。
     - `ruff check`（改动与新增 2 个 Python 文件）：`All checks passed!`（exit `0`）；`author_cloud_runner.py` 行数 `544 <= 550`。
     - **`bugfix-gate` 裁决**：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`, `repro_before = exit 1 / 4`, `repro_after = exit 0 / 4`, `regression = exit 0 / 49`, `diff_files = ["server/app/domains/study/curriculum/author_cloud_runner.py"]`）。
3. **风险与回滚**：仅修改 `author_cloud_runner.py` 4 行配置读取并新增 1 个纯单测文件，无 DB/迁移/前端/Schema 变更，合并后可单条 `git revert <merge_sha>` 安全回滚。上线后重点关注课程生成任务的 `stream_idle_timeout` 与 `wall_time_exhausted` 报错率及耗时分布。
