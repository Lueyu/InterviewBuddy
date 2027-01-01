# RSI 优化报告 · 20270102-bugfix-edge-rpc-cancel（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（`tier2_bugfix`，Track A 确定性缺陷修复）
- **错误指纹**：`tool:35aed4b3dde0bcef`（关联追踪 `err:70f05a0576250348` / `err:c1d0bff54503dfa0` / `tool:436f0069c68e71ac`）
- **分支 / Worktree**：`rsi/20270102-bugfix-edge-rpc-cancel` / `D:\ib-wt-20270102-rpc-cancel`（基于 `origin/dev@7495dc82`）
- **改动文件与 Diff 要点**（`7 files changed, 115 insertions(+), 20 deletions(-)` + 1 个新增回归测试）：
  - `server/app/domains/devices/ws_protocol.py`（382 行，`<= 550`）：
    - 新增共享辅助函数 `send_rpc_cancel(conn, request_id)`（并加入 `__all__`），以 `suppress(Exception, asyncio.CancelledError)` 尽力发送 `{"type": "rpc_cancel", "request_id": request_id}`，与 `ws_llm_dispatch.py:190-195` 协议保持一致。
  - `server/app/domains/devices/ws_hub.py`（549 行，`<= 550`）：
    - `EdgeWsHub.dispatch_rpc` 在 `asyncio.TimeoutError` 与 `asyncio.CancelledError` 分支均调用 `await send_rpc_cancel(conn, request_id)`，消除超时/取消后边缘守护进程继续空跑 RPC 与子进程的悬挂工作；移除类尾部 2 个多余空行确保受管文件维持 `<= 550` 行。
  - `packages/cli/interviewbuddy_cli/daemon_rpc_dispatch.py`（510 行，`<= 550`）：
    - 从权威外层协议字段 `frame.get("timeout_ms")` 提取正数 `rpc_timeout_ms`（复用 `rpc_request` 既有字段，不在 `code_bridge.py` 的 `params` 中重复塞副本），并透传给 `_rpc_fast_search`、`_rpc_search_text`、`_rpc_read_symbol_slice`。
  - `packages/cli/interviewbuddy_cli/daemon_rpc_search.py`（440 行，`<= 550`）：
    - 新增 `_remaining_grep_deadline(started, timeout_ms, default_s=15.0)`（按 `margin = min(2.0, max(0.05, outer_s * 0.15))` 为传输/脱敏/组帧预留安全余量，并扣除 `_check_repo_policy_and_ask` 审批等待耗时）与 `_grep_budget_exhausted_error`。
    - `_live_grep` 新增 `timeout: float = 15.0` 参数不再硬编码 `15.0`；`_rpc_read_symbol_slice` 在 `symbol` 定位的两次顺序 `_live_grep`（`decl_res` + `plain_res`）间共享同一 `deadline`，预算耗尽时直接返回 `GREP_TIMEOUT` 且跳过第二次检索。
    - `_rpc_fast_search` 与 `_rpc_search_text` 同步钳制内层 grep 超时至剩余外层 RPC 预算内（`timeout_ms=None` 时保持原签名与默认值兼容）。
  - `packages/codekit/codekit/sources.py`（546 行，`<= 550`）：
    - `LocalRepoSourceProvider.search_text` 新增可选参数 `timeout: float | None = None`，按 `max(0.05, min(DEFAULT_TOOL_TIMEOUT_S, float(timeout)))` 透传给 `fast_grep_repo`。
  - `packages/codekit/codekit/fast_repo.py`（518 行）与 `packages/codekit/codekit/fast_repo_files.py`（270 行）：
    - 将 `timeout` 下限从 `max(1.0, ...)` 降至 `max(0.05, ...)`，防止第二次 fallback grep 或小 `rem_ms` 剩余预算被静默膨胀至 `1.0s`；`_grep_timeout_result` 对 `< 1.0s` 的超时消息格式化为 `>0.3s` 避免显示 `>0s`。
  - `server/tests/test_edge_rpc_cancel_and_timeout_budget.py`（新增，8 条确定性测试）：
    - 覆盖 `dispatch_rpc` 超时/取消发 `rpc_cancel`、发送异常不掩盖原错误、Producer→Consumer 帧联调取消 daemon 在途任务、`read_symbol_slice` 双次 grep 共享截止线与跳过二次检索、`ask` 审批等待计入剩余预算、`search_text`/`fast_search` 遵循 `frame["timeout_ms"]` 及 `fast_grep_repo` 亚秒超时不膨胀。
- **未改动文件**：
  - `server/app/domains/project/code_bridge.py`：经核查 `_dispatch_symbol_slices_batch` 已通过 `hub.dispatch_rpc(..., timeout_ms=min(15_000, rem_ms))` 将权威 `timeout_ms` 写入 `rpc_request` 外层帧（`ws_hub.py:421`），遵循“一概念只定义一次”，无需在 `sl_params` 重复拷贝。
  - `server/acceptance/rsi_regression/blind/cases.jsonl`：零读取、零修改。

## 二、具体优化思路是什么
- **线上遥测证据（`pull-20270101T180128Z.json`）**：
  - `tool:35aed4b3dde0bcef`（`code_search_text EDGE_RPC_TIMEOUT`）：4 次（`code_search_text` 共 42 次调用、8 次报错、首通率 `81.0%`、P95 `30031ms`）。
  - `err:70f05a0576250348`（`RPC read_slices 超时 >15000ms`）与 `err:c1d0bff54503dfa0`（`RPC search_text 超时 >30000ms`），以及 `tool:436f0069c68e71ac`（`GREP_TIMEOUT >15s`，4 次）。
- **根因定位（承接 PR #651 `20270101-bugfix-edge-code-rpc-timeouts` 遗留观测项）**：
  1. **云端超时/取消未下发 `rpc_cancel`**：`ws_hub.py:dispatch_rpc` 在 `TimeoutError` 与 `CancelledError` 时仅弹出 `_pending_rpcs[request_id]`，未向边缘守护进程发送 `rpc_cancel`（对比 `ws_llm_dispatch.py:190-195` 已发送，且 `daemon_rpc_dispatch.py:217-222` 消费端已支持按 `request_id` 取消任务）。这导致云端放弃等待或批处理提前退出后，端侧仍在继续执行旧搜索/切片工作，拖慢后续并发 RPC。
  2. **内层 grep 超时 > 外层 RPC 预算倒挂**：`daemon_rpc_dispatch.py` 仅对 `llm_complete` 读取 `frame["timeout_ms"]`，将其余代码检索 RPC 全部丢弃；`daemon_rpc_search.py` 的 `_live_grep` 硬编码 `timeout=15.0`，导致 `read_symbol_slice`（外层 `min(15_000, rem_ms) <= 15s`）在无 `path` 时可顺序跑两次 `15s`（理论 `30s > 15s`），即便单次也因零传输余量而在返回 `GREP_TIMEOUT` 前先触发云端 `EDGE_RPC_TIMEOUT`。且 `fast_grep_repo` / `_subproc_kwargs` 将 `<1s` 超时强制拉高到 `1.0s`，破坏了剩余预算语义。
- **方案取舍**：
  - 直接复用既有 `rpc_request.timeout_ms` 与 `rpc_cancel` 帧协议，不发明新字段、不改冻结工具 Schema、不放松任何隐私黑名单/红线逻辑。
  - 在 `daemon_rpc_search.py` 中基于请求开始时间 `started` 与 `margin_s = min(2.0, max(0.05, outer_s * 0.15))` 计算共享单调截止线，兼顾 `ask` 审批模式（65s 外层预算）与短 `rem_ms` 批处理切片场景。

## 三、为什么觉得有效
1. **因果机理**：超时/取消瞬间触发 `rpc_cancel` 切断端侧在途协程并释放调度队列；共享单调截止线与 `margin_s` 确保端侧 `git grep`/Python fallback 严格收敛在外层 RPC 预算之内，先以诚实的 `GREP_TIMEOUT` 提示缩小范围，而非无意义拖满至云端 `EDGE_RPC_TIMEOUT` 或遗留僵尸任务。
2. **Red → Green 与确定性门禁实证（`bugfix-gate`）**：
   - **Red（修复前）**：`repro_before_exit=1`，`server/tests/test_edge_rpc_cancel_and_timeout_budget.py` **`8 failed`**（`5.80s`），全部 8 条断言精确命中缺失 `rpc_cancel`、内层 `15.0s` 倒挂、忽略 `60s` 审批等待、忽略 `frame["timeout_ms"]` 及 `1.0s` 下限膨胀。
   - **Green（修复后）**：`repro_after_exit=0`，**`8/8` 通过**；`bugfix-gate` 回归命令（架构边界、`wave1`、`edge_agent_self_heal`、`edge_remote_boundary`、`w03_repository_boundary`、`chat478`、`daemon_read_slices_nonblocking`、`edge_source_freshness`、`campaign1_cli_honesty_and_lifecycle`、`fast_repo_search_timeout`、`sources`）`exit_code=0`，**`151` 个测试通过**；`verdict: "KEEP"`，`auto_merge_eligible: true`。
   - **全量补充扫描**：合并运行 `server` 相关测试 + 全量 `packages/cli/tests` + 全量 `packages/codekit/tests`：**`406 passed, 2 skipped, 0 failed`**（仅 `test_v3_edge_wss_e2e.py` 因本地无 24 位 `DATABASE_URL` 启动密钥在 setup 报错，由 PR CI 完整 PostgreSQL 环境验证）。
   - **静态检查**：CI 同款 `ruff check server packages/codekit packages/cli --select E9,F63,F7,F82,B023,B017,B005,B009,F811,B026,F402,E401` 与 `ruff check server --select F841,B007,E741,E731` 均 `exit=0`；全部受管文件 `<= 550` 行。
   - **门禁回执路径**：`.agent-runs/rsi/bugfix-gate-20270102-edge-rpc-cancel.json`。
3. **上线运维与回滚条件**：
   - 云端部分（`ws_hub.py` / `ws_protocol.py`）随 `dev → master` 发布生效；端侧部分（`daemon_rpc_*` / `codekit`）需 Owner 在更新本地 CLI 后执行 `interviewbuddy daemon restart` 生效。
   - **回滚**：如观测到异常取消或误报 `GREP_TIMEOUT`，可直接执行 `git revert <merge_sha>` 完整回退。
