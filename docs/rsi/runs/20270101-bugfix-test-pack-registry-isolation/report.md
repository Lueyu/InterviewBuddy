# RSI 优化报告 · 20270101-bugfix-test-pack-registry-isolation（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（`tier2_bugfix`，Track A 确定性缺陷修复）
- **错误指纹**：`ci-xdist-pack-registry-isolation`
- **分支 / Worktree**：`rsi/20270101-bugfix-test-pack-registry-isolation` / `D:\agent-interview\.agent-runs\worktrees\rsi-ci-pack-isolation`
- **改动文件与 Diff 要点**：
  - `server/app/entrypoints/capability_plugins.py`（94 行，`<= 550`）：
    - 在 `bootstrap_all_plugins(reset=True, registry=None)` 完成 Tier-A 插件注册后补调 `reg.packs.load_default_packs()`（仅在 `reset and registry is None` 时触发）。既消除 13 个直接调用 `bootstrap_all_plugins(reset=True)` 的测试文件把全局 `reg.packs` 清空并永久置 `_explicitly_cleared=True` 的污染源，又避免 `ensure_plugins_bootstrapped()` 传入 `registry=staged` 时重复加载，且完整保留生产环境下「显式 `packs.clear()` 后不自动重载」的契约。
  - `server/tests/test_pack3_grill_and_memory.py`（2 处 `finally`）：
    - 记录 `orig_cleared = reg.packs.explicitly_cleared`；若 `orig_packs` 非空则逐个 `register(..., overwrite=True)` 恢复（自动清零 `_explicitly_cleared`），若 `orig_packs` 为空且原本 `orig_cleared` 为 `False`，改为调用 `reg.packs.load_default_packs()`，防止把未显式清空的空注册表翻转成 `_explicitly_cleared=True`。
  - 7 个在 teardown 裸调 `reg.clear()` / `hreg.clear()` / `h_reg.clear()` 未恢复注册表的测试文件（全部改为在 `clear()` 后补调 `ensure_plugins_bootstrapped(reset=True)`）：
    - `server/tests/test_autonomous_3tier_memory.py`
    - `server/tests/test_generic_tools_errors.py`
    - `server/tests/test_generic_undo.py`（补导入 `ensure_plugins_bootstrapped`）
    - `server/tests/test_k2_hitl_tools.py`（2 处 `finally`）
    - `server/tests/test_nl_config_control_plane.py`
    - `server/tests/test_toolset_session_stable.py`（用 `try ... finally` 包裹 `yield`）
    - `server/tests/test_v5_models_skills_and_context.py`
  - `server/app/domains/study/chat/turn_loader.py`（行 64–69，0 净增行）：
    - 修正 CI 首次全量运行揭露的真实生产优先级缺陷：先查 `resolve_workspace_authored_pack_contract(int(ws_row.id), pack_id)`，再回退 `_resolve_effective_pack_contract(..., industry_key=...)`。此前因 `test_authoring_resources.py:603` 调 `bootstrap_all_plugins(reset=True)` 误清空了 `reg.packs`，`find_by_industry("general")` 返回 `None` 而掩盖了「官方包行业别名回退遮蔽工作区自定义 authored pack」的问题。
  - `server/tests/test_pack_registry_isolation.py`（新增，4 个无 DB 确定性回归测试）：
    - 验证 `bootstrap_all_plugins(reset=True)` 后 `ensure_plugins_bootstrapped()` 保持 `explicitly_cleared is False` 且已加载 `ai-engineering` 与 `management-consulting`；
    - 验证 `bootstrap_all_plugins(reset=True)` 后 `compose_context_request` 仍包含 `<domain_pack id="ai-engineering">`；
    - 负向契约测试：显式 `reg.packs.clear()` 仍置 `explicitly_cleared is True` 且阻止 `get_official_base_pack` / `ensure_plugins_bootstrapped` 自动重载；
    - 验证 `test_pack3_grill_and_memory.py` 在空非显式清空的 `PackRegistry` 上执行后不会将 `explicitly_cleared` 翻转为 `True`。
- **未改动**：`server/app/ai/harness/registry/bootstrap.py`、`server/app/ai/packs/registry.py`（严格保持生产 `explicitly_cleared` 语义）。

## 二、具体优化思路是什么
- **真实 CI 失败症状**：
  - PR #651 与 PR #652 的 `pytest-xdist` 并发分片中，随机出现 `PACK_NOT_FOUND: 未找到官方职业包 'management-consulting'`（`test_pack_overlay_and_pack_skill.py`、`test_obs_console_audit_fixes.py`）与缺少 `<domain_pack id="ai-engineering">`（`test_pr2_context_efficiency.py`）。
- **已确认的 3 类跨文件状态泄漏根因**：
  1. **`bootstrap_all_plugins(reset=True)` 直接操作全局注册表但未重载默认职业包**（13 个测试文件调用）：内部执行 `reg.clear()` → `self.packs.clear()`，将 `_packs` 置空且 `_explicitly_cleared=True`，随后只重装 10 个 Tier-A 插件。若同一 xdist worker 此前已令 `_PLUGINS_BOOTSTRAPPED=True`，后续 `ensure_plugins_bootstrapped()` 命中 `bootstrap.py:269` 早退返回空 `packs`；所有检查 `not packs_reg.explicitly_cleared` 的调用方（`get_official_base_pack`、`resolve_pack_contract`、`grill_engine`、`mastery_rubric` 等）均拒绝自动重载。
     - **修复前最小跨文件复现**：`test_pack3_grill_and_memory.py::test_grill_rubric_pack_isolates_packs_and_falls_back_cleanly` → `test_registry_contracts.py::test_principal_runtime_pack_and_entrypoints_bootstrap` → `test_pack_overlay_and_pack_skill.py`（2 个用例 `assert base is not None` 必现失败）。
  2. **7 个测试文件在 teardown 裸调 `reg.clear()` 未恢复**（`test_autonomous_3tier_memory.py`、`test_generic_tools_errors.py`、`test_generic_undo.py`、`test_k2_hitl_tools.py`、`test_nl_config_control_plane.py`、`test_toolset_session_stable.py`、`test_v5_models_skills_and_context.py`）：离开测试时留下 `_plugins={}`、`_packs={}`、`_explicitly_cleared=True`；后续不先调 `ensure_plugins_bootstrapped()` 的测试（如直接调 `compose_context_request`）同样拒绝重载默认职业包，导致 `<domain_pack id="ai-engineering">` 丢失。
  3. **`test_pack3_grill_and_memory.py` 恢复逻辑未保存 `orig_cleared`**：当进入测试时 `orig_packs` 为空且 `explicitly_cleared=False`，`finally` 执行 `reg.packs.clear()` 后空循环不会清除标志位，永久翻转为 `explicitly_cleared=True`。
- **方案取舍**：
  - 不在 `bootstrap.py:269` 或 `PackRegistry` 中绕过 `explicitly_cleared`，因为生产环境依赖「显式 clear 后不自动重载」契约；也不在 `conftest.py` 加 `autouse` 强行重载，避免干扰 `monkeypatch.setenv("INTERVIEWBUDDY_PACKS_DIR", ...)` 等隔离测试。
  - 在 `capability_plugins.py` 仅对 `reset and registry is None` 补齐 `reg.packs.load_default_packs()`，并对 8 个泄漏测试文件逐一收敛 `finally` 恢复，做到源头止漏且零破坏生产契约。

## 三、为什么觉得有效
1. **Red → Green 确定性实证（`bugfix-gate`）**：
   - **跨文件复现（修复前）**：`test_pack3_grill_and_memory` → `test_registry_contracts` → `test_pack_overlay_and_pack_skill` 必现 `2 failed, 2 passed`（`base is None`）。
   - **Red（修复前）**：`server/tests/test_pack_registry_isolation.py` `exit_code=1`，`3 failed, 1 passed`（3 个泄漏用例全红，负向契约测试绿）。
   - **Green（修复后）**：`server/tests/test_pack_registry_isolation.py` `4/4 passed`（`exit_code=0`）；跨文件序列 + `test_packs_loader_and_toolset.py` + `test_architecture_boundaries.py` + `test_wave2_review_fixes.py::test_f4_skill_directives_and_prompts_align_with_harness_registry` + `test_w2_concurrency_startup_and_migrations.py::test_ib19_failed_bootstrap_never_publishes_half_initialized_registry_and_inverted_hooks` 共 **`30/30 passed`**（`bugfix-gate` 回执：`verdict: "KEEP"`，`auto_merge_eligible: true`）。
   - **此前全量局部验证**：包含 `test_pack_registry_isolation.py` 在内的 9 目标组合 `33 passed in 23.10s`。
   - **静态检查**：CI 同款 `ruff check` 与新/改核心文件全量 `ruff check` 均为 `All checks passed!`（`0` 错误）。
   - **门禁回执路径**：`.agent-runs/rsi/bugfix-gate-20270101-test-pack-registry-isolation.json`。
2. **完整全仓验证边界说明**：
   - 本机未启用带匹配 CI 密钥的独立全量 PG16 `pytest -n`，7 个 DB 依赖测试文件（`test_autonomous_3tier_memory.py` 等）的完整端到端运行将由 PR GitHub Actions 5/5 全套 `pytest-xdist` 门禁终验。
3. **回滚条件**：
   - 纯测试隔离与 `bootstrap_all_plugins(reset=True)` 直接调用补全，无数据迁移、无运行时配置变更；如出现任何非预期回归，可执行 `git revert <merge_sha>` 单条命令回滚。
