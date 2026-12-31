# RSI 优化报告 · 20270101-bugfix-edge-code-rpc-timeouts（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（`tier2_bugfix`，Track A 确定性缺陷修复）
- **错误指纹**：`tool:8213d2e607c552b4`（关联追踪 `tool:35aed4b3dde0bcef` / `tool:436f0069c68e71ac`）
- **分支 / Worktree**：`rsi/20270101-bugfix-edge-code-rpc-timeouts` / `D:\agent-interview\.agent-runs\worktrees\rsi-item2-edge-timeouts`
- **改动文件与 Diff 要点**：
  - `packages/cli/interviewbuddy_cli/daemon_rpc_code.py`（285 行，`<= 550`）：
    - 抽出纯同步辅助函数 `_read_single_slice_sync(...)`，将 `_rpc_read_slices` 每个切片中的 `check_privacy_blocklist(target_file, ...)`（含 `resolve` / `.git/config` 读盘）、`is_file()`、`stat().st_size`、`read_bytes()`（上限 12 切片 × 2MB）、UTF-8 解码、行裁剪与 `scrub_outbound_payload()` 全部移入 `asyncio.to_thread()`；保留 `already_approved` 跨切片复用、`OUTSIDE_AUTHORIZED_WORKSPACE`、`PRIVACY_BLOCKLIST_DENIED`、`file_too_large`、`binary_file`、`found=False`、`citation` 与 150 行上限等全部既有语义。
  - `packages/cli/interviewbuddy_cli/daemon_rpc_search.py`（369 行，`<= 550`）：
    - 抽出 `_filter_search_matches_sync(...)`，将 `_rpc_search_text` 后置校验循环中最高 100 条命中的 `resolve(strict=False)`、`check_privacy_blocklist()` 与 `scrub_outbound_payload()` 移入 `asyncio.to_thread()`。
    - 抽出 `_read_symbol_slice_sync(...)`，将 `_rpc_read_symbol_slice`（当 `code_read_slices` 携带 `symbol` 时由 `code_bridge.py:277-281` 分发调用）的 `is_symlink()`、`resolve(strict=False)`、`is_file()`、`check_privacy_blocklist()`、`stat()`、`read_text()` 与 `scrub_outbound_payload()` 移入 `asyncio.to_thread()`。
  - `packages/cli/interviewbuddy_cli/daemon_rpc_dispatch.py`（504 行，`<= 550`）：
    - 将 `_handle_rpc_request` 回传结果前的 `scrub_fn(result)` 改为 `await asyncio.to_thread(scrub_fn, result)`，防止大体积 `rpc_result`（如 12×150 行切片或 100 条搜索命中）在 WSS 事件循环线程同步执行递归正则脱敏。
  - `packages/cli/tests/test_daemon_read_slices_nonblocking.py`（新增）：
    - 通过确定性 `threading.Event` 握手（无 sleep 定时脆弱断言）验证 `_rpc_read_slices`（慢 `read_bytes` / 慢 `scrub_outbound_payload`）、`_rpc_read_symbol_slice`（慢 `read_text`）、`_rpc_search_text` 后置过滤（慢 `scrub_outbound_payload`）均不会阻塞同事件循环的并发协程；并覆盖隐私黑名单（相对/绝对路径）、路径逃逸、二进制文件、超限文件、缺失文件与跨切片审批复用回归断言。
- **未改动文件（已实证排除）**：
  - `packages/cli/pyproject.toml`（未锁 `websockets` 上界）、`packages/codekit/codekit/fast_repo.py`、`packages/codekit/codekit/fast_repo_files.py`、`server/app/domains/devices/ws_protocol.py`。
- **沉淀的回归用例**：确定性单元测试（未读取或改动 `server/acceptance/rsi_regression/blind/cases.jsonl`）。

## 二、具体优化思路是什么
- **线上证据（`02d9fb12`, `2026-12-31 16:31–16:44 +0800`，PR #621 上线后）**：
  - 本机 `daemon.json` 显示 `process_started_at = 2026-12-31T08:16:07Z`（`16:16:07 +0800`），且运行环境 `C:\Users\97956\.interviewbuddy\venv` 中 `codekit.fast_repo` 已含 `_verify_line_in_window=True`，确认线上的 `code_read_slices` `EDGE_RPC_TIMEOUT`（`>15000ms`, 2x）与 `code_search_text` `GREP_TIMEOUT`（`>15000ms`, 4x）/ `EDGE_RPC_TIMEOUT`（`>30000ms`, 4x，首通率 81.0%，P95 29.3s）确实发生在 PR #621 部署之后。
- **已确认根因 vs 已排查排除项**：
  1. **已确认主根因（事件循环同步阻塞）**：`_rpc_read_slices`（`daemon_rpc_code.py`）、`_rpc_read_symbol_slice`（`daemon_rpc_search.py`，被带 `symbol` 的 `code_read_slices` 命中）、`_rpc_search_text` 后置过滤与 `_handle_rpc_request` 出口 `scrub_fn(result)` 均在 `asyncio` 主事件循环线程同步执行磁盘 I/O、`Path.resolve()`、`check_privacy_blocklist()`（含 `.git/config` 读盘）及递归正则脱敏；任一慢盘/AV 扫描/大结果脱敏都会冻结整个 WSS 事件循环，连带阻塞心跳 `ping`/`pong`、`rpc_cancel` 与并行 `search_text` 回帧直至超时。
  2. **已排除 — `websockets 17.4` `connection_lost` 异常非本次超时主因，亦非 `17.4` 独有回归**：
     - `C:\Users\97956\AppData\Local\InterviewBuddy\logs\daemon.log` 共 1,035 行（全部为同一 9 行堆栈重复 115 次）：`Connection.connection_lost(ConnectionResetError())` → `AttributeError: 'ClientConnection' object has no attribute 'recv_messages'`（`websockets/asyncio/connection.py:1031`）。
     - 实测 `websockets/asyncio/connection.py:92, 1010, 1031` 发现 `self.recv_messages` 仅在 `connection_made()` 中初始化；当 TCP/代理直连尝试在 `connection_made()` 前收到 RST 时，`connection_lost()` 无条件调用 `self.recv_messages.close()`。
     - **对照复现**：在系统 `Python312` 的 **`websockets 16.0`** 与 daemon venv 的 **`websockets 17.4`** 上直接实例化 `ClientConnection` 并调用 `connection_lost(ConnectionResetError())` **均复现完全相同的 `AttributeError`**，且 `daemon_ws.py` 无误用参数/关闭流程；同时 `daemon.log` 最后写入时间为 `2026-12-31 15:12:14`，早于 `16:16:07` 重启与 `16:31–16:44` 超时时段，故**不改 `packages/cli/pyproject.toml`**。
  3. **已排除 — `.tmp` 缺失与 `_GIT_EXCLUDE_PATHSPECS` 性能假设**：
     - `.tmp` 已位于 `packages/codekit/codekit/sources.py:33` 的 `_SKIP_PARTS`，因此已在 `_ALL_SKIP_DIRS` 与 `_GIT_EXCLUDE_PATHSPECS`（`:(top,exclude,glob,icase)**/.tmp/**`）内。
     - 对 `D:\agent-interview`（2,446 tracked / 10 untracked）实测：`git grep` 带 51 条 exclude 首次冷读 `4.421s`，热启 `0.391s`（**快于**不带 exclude 的 `0.495s`）；加 `--no-textconv` 为 `0.398s`（无增益）；宽泛词 `timeout`/`runtime`/`def `/`return `/`error_code` 的 `fast_grep_repo` 均为 `0.390s–0.512s`。按最小 diff 原则未改动 `fast_repo.py` 或盲目忽略 `docs/`。
  4. **超时对齐核查与后续观察项**：
     - `ws_protocol.py` 中 `search_text`/`fast_search` 为 `30_000ms`（内层 `DEFAULT_TOOL_TIMEOUT_S=15.0s`，留 15s 缓冲），`read_slices` 为 `15_000ms`，无 `search_text` 倒挂。
     - **附带发现（未在本次扩大 diff）**：`code_bridge.py:166` 调用 `read_symbol_slice` 的 `timeout_ms=min(15_000, rem_ms)`，而 `daemon_rpc_search.py:240,253` 在无 `path` 时可顺序执行两次 `_live_grep(..., timeout=15.0)`（理论 30s > 15s）；以及 `server/app/domains/devices/ws_hub.py:435-442` 超时时未像 `ws_llm_dispatch.py` 那样补发 `rpc_cancel`、`daemon_rpc_repo._check_repo_policy_and_ask` 每切片重复读取策略/扫描托管仓。上述均留作后续独立切片评估，避免本 PR 混域。
- **方案取舍**：
  - 零放宽任何隐私护栏（`check_privacy_blocklist`、路径逃逸检查、`_verify_line_in_window` 防 oracle、`source_disclosure_allowed`、`scrub_outbound_payload` 100% 保留）。
  - 通过 `_daemon_attr(...)` 在事件循环解析 collaborator 后传参进 `asyncio.to_thread()`，兼容既有 monkeypatch 测试，且严守 `<=550` 行棘轮。

## 三、为什么觉得有效
1. **因果机理**：将 `read_slices`、`read_symbol_slice`、`search_text` 后置过滤与 `rpc_result` 终局脱敏中的全部同步磁盘 I/O / 路径解析 / 隐私正则脱敏移出 `asyncio` 事件循环，确保单次慢切片或大结果脱敏不再连带堵死 WSS 心跳、取消指令和并行搜索回包。
2. **Red → Green 与确定性门禁实证（`bugfix-gate`）**：
   - **Red（修复前）**：`repro_before_exit=1`，`packages/cli/tests/test_daemon_read_slices_nonblocking.py` `4 failed, 1 passed`（`3.84s`），4 个事件循环阻塞握手测试全部按预期失败直至 `release.wait(timeout=0.5)` 超时，1 个隐私/语义保真测试通过。
   - **Green（修复后）**：`repro_after_exit=0`，`5/5` 通过；`bugfix-gate` 回归命令（`packages/cli/tests packages/codekit/tests server/tests/test_architecture_boundaries.py -q`）`exit_code=0`，**`293` 个测试通过**；`verdict: "KEEP"`，`auto_merge_eligible: true`。
   - **静态检查**：CI 同款 `ruff check ... --select E9,F63,F7,F82,B023,B017,B005,B009,F811,B026,F402,E401` 与改动新文件全量 `ruff check` 均 `All checks passed!`（`0` 错误）。
   - **门禁回执路径**：`.agent-runs/rsi/bugfix-gate-20270101-edge-code-rpc-timeouts.json`。
3. **上线运维与回滚条件**：
   - **需 Owner 手动同步重启本机 daemon**：本次修复位于 `packages/cli/interviewbuddy_cli/`（端侧守护进程），PR 合入 `dev` 后需在终端更新本地 CLI 安装包并执行 `interviewbuddy daemon restart`（本任务严格隔离，未触碰本机运行中进程或 `~/.interviewbuddy`）。
   - **监控与回滚**：重启后观察 `/dev/telemetry` 中 `tool:8213d2e607c552b4`（`code_read_slices` / `code_search_text` 的 `EDGE_RPC_TIMEOUT` 与 `GREP_TIMEOUT`）；如出现任何线程安全或隐私语义回归，可直接 `git revert <merge_sha>` 单条命令回滚。
