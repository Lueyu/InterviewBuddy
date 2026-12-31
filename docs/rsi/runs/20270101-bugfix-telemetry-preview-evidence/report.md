# RSI 优化报告 · 20270101-bugfix-telemetry-preview-evidence（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`telemetry-preview-evidence-drop`（PR #620 后仍复现的 Online Judge 快照证据缺失与静默截断问题；线上案例 `judge:study_chat:msg:3016`, `sha=3f408ab3`, score `2.7`, tags `['hallucination', 'missed_tool']`；`msg:3038`, `sha=02d9fb12`, score `2.1`, `query_resources:daily_plan` 嵌套过深被裁切）
- **分支 / 基线**：`rsi/20270101-bugfix-telemetry-preview-evidence`（基于 `origin/dev@38e2d752`）
- **改动文件与 Diff 要点**：
  - `server/app/ai/harness/loop/telemetry_preview.py`（166 → 234 行，`<= 550`）：
    1. 将 `MAX_TELEMETRY_RESULT_CHARS` 从 `700` 提升至 `1500`（与 `snapshots.py` 的 `_TOOL_OUTPUTS_MAX_BYTES = 9600` 匹配，且纯 CJK 最坏 `1500 × 3 = 4500B < enqueue_rsi_eval_job.max_str_bytes=8192`）；
    2. 按真实返回值结构（`get_bank_question_detail` 与 `daily_plan`）补齐 `_PRIORITY_KEYS`：`options`、`rubric`、`answer_summary`、`answer`、`correct_answer`、`explanation`、`reference`、`keywords`、`date`、`is_today`、`day`、`due_retests`、`due_srs`、`due_count`、`criteria`、`recommended_lessons`、`by_topic`、`total`；
    3. 新增 `_redact_with_truncation`（使用 `redact_telemetry_text(..., max_len=max_len + 1)` 精确判定截断，避免 `len == max_len` 误报）与 `format_tool_result_telemetry_with_truncation(...) -> tuple[str, bool]`，在丢弃非噪声键、裁剪列表项（含 `slices`/`skeletons`）、截断叶节点字符串或最终长度超限时上报 `was_truncated=True`，并对字典写入 `"_preview_truncated": true`、对列表/长字符串末尾补 `…`；`format_tool_result_telemetry` 保留为兼容薄包装；
    4. 将 `format_tool_result_telemetry_with_truncation` 的遍历参数调整为 `depth=5`、`max_str=260`（避免 `daily_plan` 的 `items[i].items[j]` 被压成 80 字字符串，对齐 `snapshots.py` 的 `_MCQ_OPTION_LIMIT = 260`）；
    5. 完整保留 `SECRET_ERROR_CODES` 空串短路、`redact_telemetry_text` 脱敏、`code_read_slices`/`code_read_skeletons` 的 `strip_code_bodies=True` 及 `_OK_NOISY_KEYS`/`_ERR_NOISY_KEYS` 对 `html`/`raw_content`/`raw_json` 的剔除（剔除噪声与代码正文摘要不误标为截断）。
  - `server/app/ai/harness/loop/react_helpers.py`（533 → 540 行，`<= 550`）：
    - `ReActStepRecord` 末尾新增向后兼容字段 `preview_truncated: bool = False`；
    - 在 `execute_single_agent_tool` 主返回路径调用 `format_tool_result_telemetry_with_truncation` 并写入 `result_preview` 与 `preview_truncated`；同时按 `ruff I001` 顺序整理同文件导入块（无行为变化）。
  - `server/app/ai/harness/loop/react_executor.py`（446 → 447 行，`<= 550`）：
    - 在 `trace["agent_react"]["steps"]` 中按需透传 `"preview_truncated": True`（与既有 `subagent_meta` 条件展开风格一致）。
  - `server/app/ai/rsi/snapshots.py`（507 → 527 行，`<= 550`）：
    - 复用 `app.ai.harness.loop.telemetry_preview.MAX_TELEMETRY_RESULT_CHARS`（消除硬编码 `max_len=700`，单点定义）；
    - 新增 `_looks_truncated_preview`（识别末尾 `…`、`"_preview_truncated":true` 或以 `{`/`[` 开头但被历史截断导致的非法 JSON）；
    - 在 `build_study_chat_snapshot` 中保留 `truncated` 严格反映 LLM 上下文 `bounded.truncated`，同时在发生预览截断（上游标记、快照二次截断或历史特征命中）且非占位/非脱敏空串时显式写入 `item["preview_truncated"] = True`。
  - `server/tests/test_rsi_telemetry_preview_evidence.py`（新增 4 个 Red→Green 回归测试）：覆盖 (a) `get_bank_question_detail` 20+ 字段保留 `options`/`rubric`/`answer_summary` 并剔除 `html`/`raw_content`/`raw_json`/`source_authority`；(b) 超大 `daily_plan`、`question` 及历史截断 JSON 在 `build_study_chat_snapshot` 中诚实标记 `preview_truncated=True` 且保持 `truncated` 原义；(c) `SECRET_ERROR_CODES`、密钥脱敏与 `code_read_slices` 正文剥离不变；(d) 6 步满额 ASCII/CJK 预览严格受限于 `_TOOL_OUTPUTS_MAX_BYTES=9600`。
- **严守单变量边界**：未修改 `part_stream.py`、`judge_rubrics.py` 或任何 UI/盲测文件（未读取 `blind/cases.jsonl`）。

## 二、具体优化思路是什么
- **根因定位**：
  1. `get_bank_question_detail` 在 `serialize_question()` 基础上追加了 `options`、`rubric`、`answer_html`、`answer_summary`、`keywords` 等字段（总键数 20+）。旧 `_PRIORITY_KEYS` 仅命中 `id`/`title`/`qtype`，按 `keys[:max_items * 2]`（12 键）截断后直接把第 13 键之后的 `options`/`rubric`/`answer_summary` 静默丢弃，但序列化出的 JSON 依然合法且 `truncated=false`。
  2. `daily_plan` 返回嵌套 `items[day].items[task]` 结构，旧 `depth=4` 与 `max_str=160` 在第 4 层把任务对象压成 80 字截断 JSON 串；且旧 `MAX_TELEMETRY_RESULT_CHARS=700` 与 `snapshots.py` 硬编码 `max_len=700` 双重截断却没有任何标记，致使 Online Judge 把残缺快照误判为模型幻觉（`msg:3016`、`msg:3038`）。
- **方案取舍**：
  - 区分两类截断：`truncated` 保持反映 LLM 实际收到的 `bounded.truncated`（避免把预览截断误算为工具迫使模型缺证据）；`preview_truncated` 诚实标出遥测预览自身发生了键/项/深度/长度截断，同时通过 `"_preview_truncated": true` / 末尾 `…` 与非法 JSON 探测覆盖未带新布尔字段的存量历史步骤与直接调用方。
  - 单点复用 `MAX_TELEMETRY_RESULT_CHARS = 1500`（`app.ai.rsi` → `app.ai.harness.loop.telemetry_preview` 为叶依赖，符合 `ai` 层无环规范）。

## 三、为什么觉得有效
1. **因果机理**：核心判据键优先排入前 12 槽位、深度放宽到 `5` 且单步字符上限提至 `1500`，使题目选项/评分标准/答案摘要与日程嵌套任务不再静默丢失；任何仍发生裁切的预览在预览串与 `tool_outputs` 元数据中均显式携带截断标志，从源头消除 Online Judge 将有据引用误判为幻觉的失真输入。
2. **Red → Green 与门禁实证（基于 `origin/dev@38e2d752`）**：
   - **环境注记**：共享 `D:\agent-interview\server\.venv` 中 `pytest`/`pydantic`/`sqlalchemy` 目录仅余 `__pycache__`（本任务未改动共享 venv），故 `pytest` 使用本机完整 Python 3.12 环境 `C:\Users\97956\AppData\Local\Programs\Python\Python312\Scripts\pytest.exe`（pytest 9.0.3），`ruff` 使用 `D:\agent-interview\server\.venv\Scripts\ruff.exe`（0.17.8），`rsi_cli.py` 使用 `D:\agent-interview\server\.venv\Scripts\python.exe`。
   - **Red（补丁前）**：`server/tests/test_rsi_telemetry_preview_evidence.py` 退出码 `1`（**3 failed, 1 passed** / 共 4 条：题干 `options` 被丢弃、`out_q` 无 `preview_truncated` 且 `truncated=False`、`MAX_TELEMETRY_RESULT_CHARS` 仍为 `700`；脱敏与代码正文剥离对照用例通过）。
   - **Green（补丁后）**：
     - 专项复现（`test_rsi_telemetry_preview_evidence.py`）：**4 / 4 passed**（exit `0`）。
     - 定向回归 + 架构门禁（`test_online_judge_snapshot_fidelity.py`、`test_judge_rubrics_snapshot_contract.py`、`test_chat445_regressions.py`、`test_chat471_slice3_quality_perf.py`、`test_rsi_flywheel_self_hardening.py`、`test_architecture_boundaries.py`）：**44 / 44 passed**（合专项共 **48 / 48 passed**，exit `0`）。
     - `ruff check`（全部 5 个改动/新增 Python 文件）：`All checks passed!`（exit `0`）。
     - **`bugfix-gate` 裁决**（`D:\agent-interview\.agent-runs\rsi\bugfix-gate-20270101-telemetry-preview.json`）：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`, `repro_before = 1/4`, `repro_after = 0/4`, `regression = 0/44`）。
3. **风险与回滚**：仅涉及 4 个后端遥测/快照模块与 1 个新增单测文件，无 DB/迁移/前端/提示词变更，可单条 `git revert <merge_sha>` 回滚；后续待真实线上 Online Judge 对 `msg:3016`/`msg:3038` 同类回合采样观察误判率变化（如需让 `judge_rubrics.py` 显式引用 `preview_truncated` 字段语义，可在独立单变量 PR 中跟进）。
