# RSI 优化报告 · 20261231-bugfix-code-search-timeout（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（`tier2_bugfix`，Track A 确定性缺陷修复）
- **错误指纹**：`tool:35aed4b3dde0bcef`（`EDGE_RPC_TIMEOUT`，大仓 `ORM-free` 搜索 3/17 失败，p95=15.06s）
- **分支 / Worktree**：`rsi/20261231-bugfix-code-search-timeout` / `D:\agent-interview\.worktrees\rsi-20261231-code-search-timeout`
- **改动文件与 Diff 要点**：
  - `packages/codekit/codekit/fast_repo.py`：
    1. 为 `git grep --untracked` 追加 `_ALL_SKIP_DIRS` 与 `pytest-of-*` 的 `:(top,exclude,glob,icase)**/<dir>/**` pathspec 排除规则，避免扫描已跟踪或未忽略的构建/依赖/数据大目录（不误伤 `src/dist.py` 等同名文件）。
    2. 用流式 `_read_raw_lines_up_to`（仅读至该文件最大命中行、遇未闭合 PEM 块继续读到 `END`、保持 `MAX_FILE_READ_BYTES` 与 `\x00` 二进制拒绝）与窗口化 `_verify_line_in_window`（仅对命中行及其相邻/跨空行/`Bearer`/YAML 多行/完整 PEM 私钥块跑 `redact_source`）替代整文件读入 + 整文件正则脱敏；补充行号越界/跨行折叠防护（如 `Bearer\n<token>` 折叠时返回空串不回显原文、不抛 `IndexError`）。
    3. 在 `_parse_grep_lines` 与 `fast_grep_repo` 双引擎（`git_grep` 与 `python_scan`）全链路传递并校验 `deadline`，超时统一返回 `ok=False, error_code="GREP_TIMEOUT", matches=[]`（不再返回 `ok=True` 的空/截断假成功），且每次 `subprocess.run` 与 `list_repo_safe_files` 均按剩余预算传参。
  - `packages/codekit/codekit/sources.py`：`LocalRepoSourceProvider.search_text` 新增可选参数 `allowed: Callable[[Path], bool] | None = None` 透传至 `fast_grep_repo`；将硬编码 `timeout=25.0` 统一收口为 `DEFAULT_TOOL_TIMEOUT_S`（`15.0s`），与 `daemon_rpc_search.py` 一致，为 30s Edge WSS RPC 超时预留 15s 缓冲；同时收紧 `search_text` 排版，使文件保持 `537` 行（满足 `test_codekit_package_file_size_ratchet <= 550`）。
  - `packages/cli/interviewbuddy_cli/daemon_rpc_search.py`：在 `_rpc_search_text` 中把 `check_privacy_blocklist(..., home_dir=self.home_dir).allowed` 作为 `allowed` 回调提前传入 `search_text`，确保隐私/受限文件在读取校验前即被拒绝（保留原 109–110 行后置过滤作为纵深防御）。
  - `packages/codekit/tests/test_fast_repo_search_timeout.py`（新增）与 `packages/cli/tests/test_edge_source_freshness.py`（新增 `test_rpc_search_text_blocks_denied_files_before_reading`）：覆盖 pathspec 排除、deadline 中止、大文件禁整文件脱敏、`timeout<=15.0` 与错误透传、多行秘密脱敏、非 Git 超时显式报错，以及隐私阻断文件零打开/零读取。
- **沉淀的回归用例**：确定性单元测试（未改动 `server/acceptance/rsi_regression/blind/cases.jsonl` 或 `dev/cases.jsonl`）。

## 二、具体优化思路是什么
- **触发问题与定位证据**：线上 `tool:35aed4b3dde0bcef` 指向 `code_search_text` / Edge WSS `search_text` 在大仓检索 `ORM-free` 时出现 `EDGE_RPC_TIMEOUT`（3/17 失败，p95=15.06s）。
- **根因拆解**：
  1. `_load_file_lines_for_verify` 对每个命中文件读取最高 `2MB` 并执行整文件 `redact_source`（含多项正则扫描；本机基准 405KB Python 文件整文件脱敏耗时 `95.46ms`、600KB JSON 耗时 `166.02ms`，而单窗口脱敏仅 `0.0276ms`，相差约 `3458x`），且 `_parse_grep_lines` 在文件之间完全不检查 `deadline`。
  2. `git grep --untracked` 未传 `_ALL_SKIP_DIRS` 排除 pathspec，同时 `daemon_rpc_search.py:86` 未把 `allowed` 传入 `LocalRepoSourceProvider.search_text`，导致被隐私规则/忽略目录命中的文件仍被扫描和整文件读取，直到返回前才在后置过滤阶段丢弃。
  3. `sources.py:443` 写死 `timeout=25.0`，相对 `ws_protocol.py:146-147` 的 `30_000ms` RPC 超时仅剩 5s 余量；且 `_parse_grep_lines` 无超时退出、非 Git 回退 `python_scan` 在超时后仍返回 `ok=True, truncated=True`。
- **方案取舍与误报排除**：
  - 未通过放宽 `privacy_guard` 或移除多行秘密脱敏来换取速度：改用流式行读取 + 精确窗口（涵盖相邻行、跨空行赋值、`Bearer\n<token>`、YAML 多行与完整 `BEGIN..END PRIVATE KEY` 块），保持既有防泄漏与反 `[REDACTED]` Oracle 语义不变。
  - 沿用既有 `GREP_TIMEOUT` 错误码（不擅自重命名破坏 `test_edge_source_freshness.py` 现有契约），并确保双引擎超时均显式返回 `ok=False`。
  - 未改动 `device_agent.py`（离线邮箱路径，不在本次 Edge WSS RPC 超时热路径）与 `evolution.py`，保持单变量最小 diff。

## 三、为什么觉得有效
1. **因果机理**：
   - `git grep` 阶段先砍掉 `_ALL_SKIP_DIRS` 与 `pytest-of-*` 噪声树，减少无用磁盘遍历和候选命中；
   - 验证阶段先执行 `_safe_resolved_file` 与 `allowed` 拦截，阻断文件零打开/零读取；
   - 对允许的命中文件按最大命中行流式读取并对单行+多行秘密窗口脱敏，消除百毫秒级整文件正则开销；
   - `15.0s` 单源超时常数 + `deadline` 全链路检查为 30s Edge WSS RPC 留出 15s 余量，且超时必定透传 `ok=False, error_code="GREP_TIMEOUT"`。
2. **Red → Green 与确定性门禁实证（`bugfix-gate`）**：
   - **Red（修复前）**：`repro_before_exit=1`，`5` 个复现测试全部失败（`dist` pathspec 缺失、deadline 被忽略返回 `ok=True`、`search_text` 不接受 `allowed`、`python_scan` 超时返回 `ok=True`、`daemon_rpc_search` 打开并读取了 `blocked_mod.py` 与 `wechat files/notes.md`）。
   - **Green（修复后）**：`repro_after_exit=0`，`5/5` 通过（`1.82s`）；`bugfix-gate` 回归集 `25/25` 通过（`verdict: "KEEP"`, `auto_merge_eligible: true`）。
   - **全量包测试 & 静态门禁**：`packages/codekit/tests` + `packages/cli/tests` 共 `273 passed, 2 skipped`（`89.06s`，修复前已全绿；随后仅收紧 `fast_repo.py`/`test_edge_source_freshness.py` import 排序与 `sources.py` `search_text` 排版，并复跑 `bugfix-gate` 25/25 + `test_architecture_boundaries.py`）；`server/tests/test_architecture_boundaries.py` `16 passed in 4.91s`；CI 阻断 `ruff check` 全部 `All checks passed!`。
   - **门禁回执路径**：`.agent-runs/rsi/bugfix-gate-20261231-bugfix-code-search-timeout.json`。
3. **预期线上收益与风控回滚条件**：
   - 上线后关注 `/dev/telemetry` 中 `tool:35aed4b3dde0bcef` / `EDGE_RPC_TIMEOUT` 在 `search_text` 上的失败率与 p95 耗时，预期 p95 显著回落至 15s 预算内且零超时假成功。
   - 若出现合法文件被 pathspec 误排除或新的 `GREP_TIMEOUT`/脱敏回归，可直接 `git revert <merge_sha>` 单独回滚本 PR。
