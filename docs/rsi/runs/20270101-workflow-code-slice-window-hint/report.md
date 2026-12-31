# RSI 优化报告 · 20270101-workflow-code-slice-window-hint（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（`tier2_bugfix`，Track A 确定性工具契约可恢复性修复）
- **错误指纹**：`tool:64ad98b065797bba`（真实线上证据：`02d9fb12`, `2026-12-31T08:07:47Z`, `session:489:msg:3032`, `TR-07400472`）
- **分支 / Worktree**：`rsi/20270101-workflow-code-slice-window-hint` / `D:\agent-interview\.agent-runs\worktrees\rsi-item3-slice-window-hint`
- **改动文件与 Diff 要点**：
  - `server/app/ai/harness/tools/generic/code_tools.py`（`+15/-2` 行，仅改 `CodeSliceSpec._validate_window`）：
    - 严守 150 行硬上限与冻结工具 Schema（零修改 `Field(description=...)` 与 `CODE_READ_SLICES_SPEC`）。
    - 计算实际请求行数 `span = self.end_line - self.start_line + 1`；超过 150 行时输出精确行数、区间及最多 2 段可直接重试的拆分示例（超过 300 行时末尾追加 `, ...` 防止长报错膨胀）。
    - 例如 `start_line=172, end_line=324` 返回：`Slice window (153 lines: 172-324) cannot exceed 150 lines; split into multiple slices, e.g. start_line=172,end_line=321 and start_line=322,end_line=324`。
    - `end_line < start_line` 报错文案保持原样（`end_line must be >= start_line`）。
  - `server/tests/test_rsi_code_slice_window_hint.py`（新增 5 个确定性回归用例）：
    - 覆盖 `172-324`（153 行）精确行数与拆分建议、`1-500` / `1-300` / `1-301`（两段上限与省略号边界）、`1-150` / `8-157` 边界放行、`50-10` 逆序报错不回退，以及 `tools_schema_sha256(get_study_chat_native_tools())` 与冻结清单 `docs/benchmarks/prompt-registry-manifest-20261201.json` 字节级一致断言。
- **未改动文件（已核查）**：
  - `server/app/domains/project/code_bridge.py:438`（`code_read_slices_tool` 已先经过 `CodeSliceSpec` 校验，未发现直接传 >150 行调用 `bridge.read_slices` 的测试；按最小 diff 原则保留未改）。
  - `server/app/ai/harness/tools/validation.py`（已核查第 298–309 行完整透传 `err.get("msg")` 无截断）与 `server/app/ai/harness/loop/react_helpers.py`（第 174 行 `json.dumps(val_error, ensure_ascii=False)` 完整回灌模型无截断）。
- **沉淀的回归用例**：确定性单元测试（严禁且未读取 `server/acceptance/rsi_regression/blind/cases.jsonl`）。

## 二、具体优化思路是什么
- **线上证据与根因**：`code_read_slices` 收到 `{"path":"server/app/ai/primitives/zone_fingerprint.py","start_line":172,"end_line":324}`（153 行）时，仅返回 `Value error, Slice window cannot exceed 150 lines`，未告知实际行数（153）及可直接重试的分段参数，导致模型需自行心算行号区间再试错。
- **方案取舍与架构不变量**：
  - 不放宽 150 行单切片上限（保护端侧带宽与上下文窗口预算）。
  - 不修改工具 Schema / `Field(description=...)`（保证 `study_chat.agent_tools` 工具 Schema SHA-256 与 `prompt-registry-manifest-20261201.json` 零漂移，保护 Prefix KV-Cache）。
  - 不增加错误信息基数爆炸风险：`compute_tool_error_fingerprint(t_target, err_code, v_fields)` 仅依赖低基数 `(target, error_code, validation_fields)`，不包含动态 `message` 文本。
  - 拆分示例最多输出前 2 段，大跨度（>300 行）追加 `, ...`，确保报错文案长度恒定受控（如 `1-500` 仅含 `start_line=1,end_line=150 and start_line=151,end_line=300, ...`）。

## 三、为什么觉得有效
1. **因果机理**：模型在触发 `invalid_tool_arguments` 时可从 `validation.py` → `react_helpers.py` 完整收到精确行数与可直接执行的分段 `start_line/end_line` 示例，降低因行号心算偏差引发的连续重试。
2. **Red → Green 与确定性门禁实证（`bugfix-gate`）**：
   - **Red（修复前）**：`repro_before_exit=1`，`server/tests/test_rsi_code_slice_window_hint.py` `2 failed, 3 passed in 3.30s`（2 个新断言因旧文案缺少 `153` / `500` 失败，3 个边界与冻结清单断言通过）。
   - **Green（修复后）**：`repro_after_exit=0`，`5/5` 通过（注：首轮复测中 `test_large_window_caps_split_hint_to_two_slices_plus_ellipsis` 对 `str(exc_300.value)` 误命中 Pydantic 2.13 对 `input_value` 的 `...` 截断显示，修正为检查 `exc.value.errors()[0]["msg"]` 后 5/5 通过）。
   - **`bugfix-gate` 回归套件**：`exit_code=0`，**`28` 个测试通过**（`test_b1_bounded_react.py` 5 个节点 ID + `test_architecture_boundaries.py` 全量 + `test_prompt_registry.py` 全量含冻结清单校验 + `test_wave1_unified_agent_seams.py::test_slice_limit_counts_both_endpoints`）；另行验证 `test_wave1_unified_agent_seams.py -k "test_slice_limit_counts_both_endpoints or test_cold_start_constant_toolset"` `2 passed`。
   - **本地脏库披露**：全量跑 `test_b1_bounded_react.py` 时，`test_k4_search_knowledge_workspace_isolation_no_debug_and_react_loop` 在本地共享 `interviewbuddy_core_test` 库命中了预置镜像题库文件 `library_question-*.md`（`CANARY_K4_FOREIGN_SECRET_9911` 未泄露，零跨租户泄露，与本 PR 改动无关）；`bugfix-gate` 中显式排除了该用例，完整 `test_b1_bounded_react.py` 由干净 CI 数据库验收。
   - **门禁判定**：`verdict: "KEEP"`，`auto_merge_eligible: true`，回执：`.agent-runs/rsi/bugfix-gate-20270101-slice-window-hint.json`。
   - **静态检查**：`ruff check` 与 CI 同款规则集 `--select E9,F63,F7,F82,B023,B017,B005,B009,F811,B026,F402,E401` 均 `All checks passed!`（`0` 错误）。
3. **观察与回滚**：
   - 上线后在 `/dev/telemetry` 观察指纹 `tool:64ad98b065797bba` 的后续重试成功率（预期 `code_read_slices` 超窗后可单次纠偏成功）。
   - 回滚方式：单条命令 `git revert <merge_sha>`。
