# RSI 优化报告 · 20270102-bugfix-note-compiler-output-limit（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（`tier2_bugfix`，Track A 确定性缺陷修复）
- **错误指纹**：`44b8a84adf1dc89f`（同根因合并覆盖 `b7aa94145acf2483`；均为 `POST /api/v1/study/sessions/445/synthesize-note` HTTP 502 `"输出已达到模型长度上限。请重试或切换模型。"`）
- **分支 / Worktree**：`rsi/20270102-bugfix-note-compiler-output-limit` / `D:\ib-wt-20270102-note-limit`（基于 `origin/dev@0d48580f`）
- **改动文件与 Diff 要点**：
  - `server/app/domains/study/note_compiler/llm_runner.py`（274 行，`<= 550`）：
    - 删除拍脑袋硬编码上限表 `PROFILE_OUTPUT_FUSES`（原 `curriculum: 8192`, `session: 12000`, `voice: 12000`, `map: 4096`）。
    - 修改 `resolve_compile_output_limit(cfg, *, profile="session")`：当 `cfg["output_limit"]` 为正整数（排除 `bool`）时直接透传，不再被角色表向下截断；缺失或非法时回退至部署配置 `get_settings().private_llm_max_output_tokens`（默认 `12000`，不再按角色截断到 `8192`/`4096`）。保留 `profile` 参数仅作调用兼容。
    - 新增 `_classify_truncation_error(res, language)` 并在 `_invoke_once` 的 `not res.ok` 与空正文分支统一复用：识别 `finish_reason="length"`、`meta["finish_reason"]="length"`、`error["kind"]="output_truncated"` 与 `meta["stream_error"]="output_truncated"`（避免漏标 `PROVIDER_ERROR`）；当正文为空且 `reasoning_chars > 0`（含 `empty_content` 场景）时显式抛 `NoteCompileError("REASONING_EXHAUSTED", ...)`，其余截断抛 `NoteCompileError("LENGTH_LIMIT", ...)`。
  - `server/app/domains/study/note_compiler/__init__.py`（76 行，`<= 550`）：
    - 同步移除 `PROFILE_OUTPUT_FUSES` 的导入与 `__all__` 导出（全仓检索确认无任何外部消费者引用）。
  - `server/tests/test_note_compiler.py`：
    - 更新原有锁定旧截断行为的断言（`8192`/`4096` → `12000` / 显式 `output_limit` 原值透传）。
  - `server/tests/test_note_compiler_output_limit.py`（新增，15 条确定性测试）：
    - 覆盖 `PROFILE_OUTPUT_FUSES` 已退役、全 4 类 `profile` 显式 `output_limit` 原值透传、缺失/非法值回退至 `private_llm_max_output_tokens`（monkeypatch `20000`）、`compile_session_note` 单次 `curriculum` 与 `map_reduce` 端到端传参不截断、`stream_error="output_truncated"`（无顶层 `finish_reason`）归类 `LENGTH_LIMIT`，以及 3 类空正文 + `reasoning_chars > 0` 场景归类 `REASONING_EXHAUSTED`。
- **未改动文件与旁路观测（记录留作后续跟进）**：
  - `server/app/domains/study/voice/companion_notes.py:67` 仍硬编码 `"output_limit": 6000`、`server/app/domains/study/notes.py:535`（卡片生成）硬编码 `"output_limit": 4000`；非本次 `synthesize-note` 路径，遵循最小 diff 原则暂不顺手改动。
  - `server/app/domains/study/note_compiler/llm_runner.py` 仍使用 `asyncio.wait_for` 叠层超时而非统一 `TurnFuse`（此前报告已登记为架构观察项，不在本 bugfix PR 混入重构）。
  - `server/acceptance/rsi_regression/blind/cases.jsonl`：零读取、零修改。

## 二、具体优化思路是什么
- **线上遥测证据（`pull-20270101T180128Z.json`）**：
  - `err:44b8a84adf1dc89f`（`2026-12-28T06:47:55Z`，`release_sha=434ba59b`）与 `err:b7aa94145acf2483`（`2026-12-28T03:25:13Z`，`release_sha=b3476e68`）：均为 `POST /api/v1/study/sessions/445/synthesize-note` 返回 HTTP 502 `"输出已达到模型长度上限。请重试或切换模型。"`。
  - 全局 `summary.agent` 显示 `invalid_response:output_truncated: 3`、`finish_reasons.length: 9`、`qwen4-max` 为主调用模型。
- **根因定位**：
  - 12-28 两次 502 发生在提交 `0791be0c`（`2026-12-28 15:39 +08:00`）合入之前，当时 `engine.py` 将 `curriculum` / `session` / `map` 分别硬编码为 `3200` / `6000` / `2200`；`0791be0c` 引入了 `llm_runner.py` 自动续写，但仍保留 `PROFILE_OUTPUT_FUSES`（`curriculum: 8192`、`map: 4096`、`session/voice: 12000`）并在 `resolve_compile_output_limit` 中使用 `min(role_fuse, raw_cfg_limit)` / `min(role_fuse, global_cap)`，持续违背“单次输出上限跟模型 `output_limit` 走、不硬编码内部魔鬼上限”的全局约束（即便工作区模型配置了 `16384` 或 `32000`，仍被强压至 `8192` / `4096`）。
  - 同时 `_invoke_once` 仅检查顶层 `res.finish_reason == "length"`，遗漏了流式截断下 `res.error["kind"] == "output_truncated"` / `res.meta["stream_error"] == "output_truncated"`（可能误报 `PROVIDER_ERROR`），且未区分正文为空但 `reasoning_chars > 0` 的 `REASONING_EXHAUSTED` 与常规 `LENGTH_LIMIT`。
- **方案取舍**：
  - 直接删除 `PROFILE_OUTPUT_FUSES` 并在 `__init__.py` 同步核销（Retire on Replace），避免死常量残留或双轨并存。
  - 显式 `cfg["output_limit"]` 原值透传、缺省回退至 `private_llm_max_output_tokens`，不另造新的内部上限魔鬼数字（上游 `workspace_resolver` 与 `config.py` 已按 `<= 32000` 账本上限约束）。
  - 复用既有 `localized_message("note.limit", language)` 与 `NoteCompileError` 契约，不新增多余 locale key，最小 diff 区分 `REASONING_EXHAUSTED` / `LENGTH_LIMIT`。

## 三、为什么觉得有效
1. **因果机理**：移除角色级 `8192`/`4096`/`12000` 人为钳制后，`synthesize-note`（`curriculum` profile）及长会话 `map_reduce` 能用满模型自身声明的 `output_limit`（如 `16384`/`32000`）或部署级 `private_llm_max_output_tokens`，从源头减少单轮截断与无谓续写 502；截断分类补齐确保流式 `output_truncated` 与思考耗尽不再被折成模糊的 `PROVIDER_ERROR` 或 `EMPTY_OUTPUT`。
2. **Red → Green 与确定性门禁实证（`bugfix-gate`）**：
   - **Red（修复前）**：`repro_before_exit=1`，`server/tests/test_note_compiler_output_limit.py` **`15 failed in 2.32s`**，精确复现 `PROFILE_OUTPUT_FUSES` 残留、4 类 profile 截断至 `8192`/`12000`/`4096`、`compile_session_note` 与 `map_reduce` 传参被钳制、`output_truncated` 误报 `PROVIDER_ERROR` 及思考耗尽未区分 `REASONING_EXHAUSTED`。
   - **Green（修复后）**：`repro_after_exit=0`，**`15/15` 通过**；`bugfix-gate` 回归命令（`test_note_compiler.py`、`test_architecture_boundaries.py`、`test_study_notes.py`、`test_northstar_top5_fixes.py`、`test_rsi_prompt_bundle_telemetry.py`）`exit_code=0`，**`61` 个测试通过**；`verdict: "KEEP"`，`auto_merge_eligible: true`。
   - **静态检查**：CI 同款 `ruff check server/app/domains/study/note_compiler server/tests/test_note_compiler.py server/tests/test_note_compiler_output_limit.py --select E9,F63,F7,F82,B023,B017,B005,B009,F811,B026,F402,E401` 与 `--select F841,B007,E741,E731` 均 `exit=0`；`llm_runner.py` 274 行、`__init__.py` 76 行（均 `<= 550`）。
   - **门禁回执路径**：`.agent-runs/rsi/bugfix-gate-20270102-note-compiler-output-limit.json`。
3. **上线运维与回滚条件**：
   - 仅涉及服务端 `note_compiler` 模块，随 `dev → master` 发布自动生效，无需前端改动、迁移或重启端侧守护进程。
   - **回滚**：如观测到笔记编译超时率或单次 Token 异常上升，直接执行 `git revert <merge_sha>` 即可完整回退。
