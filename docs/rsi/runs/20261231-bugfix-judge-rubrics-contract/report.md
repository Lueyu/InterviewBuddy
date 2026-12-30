# RSI 优化报告 · 20261231-bugfix-judge-rubrics-contract（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`，生产者-消费者契约对齐）
- **目标错误指纹**：`judge-rubrics-snapshot-contract-mismatch`（承接 PR #620 `judge-snapshot-blindness-hallucination-fp` 的 Stage 2 契约收口）
- **分支 / 基线**：`rsi/20261231-bugfix-judge-rubrics-contract`（基于 `origin/dev@493d9cff`）
- **改动文件与 Diff 要点**：
  - `server/app/ai/rsi/judge_rubrics.py`（172 → 183 行，保持 `<= 550` 行；`RUBRIC_VERSION_*` 与 4 个 `extra="forbid"` Pydantic 输出 Schema 零改动）：
    1. `_CHAT_JUDGE_SYSTEM`：补充 `placeholder_preview=true`（遗留 trace 缺少真实工具预览）指引——严禁**仅**因遗留预览缺失就标注 `hallucination` 或扣减 `groundedness`；补充在指控漏调工具前先核对 `react.included_tool_outputs_count` 与 `react.omitted_tool_outputs_count`。保留原有 `injected_context`、`truncated`、`elapsed_ms`、`reply_truncated` 约束。
    2. `_EXAM_GEN_JUDGE_SYSTEM`：补充先核对 `options_truncated=true`、`omitted_questions_count` 与 `truncated_fields`，严禁因快照长度上限截断选项而误罚 `format_broken`；明确对 `rubric.has_answer_index=true` 的确定性客观题（MCQ/TF/fill_blank）预期为精简要点评分标准，不得要求开放题式的多档权重细则。
    3. `_EXAM_SCORING_JUDGE_SYSTEM`：补充核算总分前须将 `gained_points`/`total_points` 与 `total_steps_count`、`included_steps_count`、`omitted_steps_count` 及 `truncated_fields`（`'step_results'` / `'step_details'`）对账，严禁在快照字节上限省略步骤或详情时指控算术不一致；明确 InterviewBuddy 确定性判定阈值 `PARTIAL`（`>= 0.4` 分值占比）与 `WRONG`（`< 0.4` 分值占比），供核查单维度部分得分与整题 `WRONG` 判定是否自洽。
  - `server/tests/test_judge_rubrics_snapshot_contract.py`（新增 7 个测试项）：端到端核验 `snapshots.py` 确实产出上述全部元数据字段、`judge_rubrics.py` 系统提示词显式消费全部契约字段、`_rubric_spec_for_kind` 路由正确，且 4 个结果 Schema 保持 `extra="forbid"` 严格拒收未知字段。
- **未改动项**：`server/app/ai/rsi/snapshots.py`、`server/app/ai/rsi/online_judge.py`、`blind/cases.jsonl`、`evolution.py` 均未改动。`test_prompt_registry.py` 冻结 manifest 仅覆盖 24 个生产 bundle，不含 `judge_rubrics.py`，已确认无哈希漂移。

## 二、具体优化思路是什么
- **触发问题与定位证据**：PR #620 已在生产者侧 `server/app/ai/rsi/snapshots.py` 新增 `placeholder_preview`、`included_tool_outputs_count`/`omitted_tool_outputs_count`、`options_truncated`、`omitted_questions_count`、`truncated_fields`、`rubric.has_answer_index` 与 `total_steps_count`/`included_steps_count`/`omitted_steps_count`，但消费者侧 `server/app/ai/rsi/judge_rubrics.py` 仍沿用旧文案（`_EXAM_GEN_JUDGE_SYSTEM` 与 `_EXAM_SCORING_JUDGE_SYSTEM` 完全未提及这些字段与截断语义，`_CHAT_JUDGE_SYSTEM` 未提及遗留占位预览与工具调用省略计数）。
- **根因拆解**：
  1. 若 Judge 不知道 `placeholder_preview=true` 代表遗留 trace 缺少真实结果预览、不知道 `omitted_tool_outputs_count` 代表被截断未展示的调用，仍会把快照缺失当成幻觉或漏调工具；
  2. 若 Judge 不知道 `options_truncated`、`omitted_questions_count` 与 `truncated_fields`，会把快照字节上限截断的选项或步骤误判为 `format_broken` 或总分/分题算术不符；
  3. 确定性判定规则在 `server/app/domains/assessment/grading/scorer.py:230,257` 与 `server/app/ai/eval/rubric_judge.py:224` 已统一使用 `>= 0.4` 为 `PARTIAL`、`< 0.4` 为 `WRONG`，但 Online Judge 提示词原先未披露该阈值，容易在“单点有分但总占比 `< 0.4`”场景下误标 `verdict_mismatch`。
- **方案取舍**：保持单变量契约对齐，不修改 `RUBRIC_VERSION_*`（避免无谓打断历史评分指标分组），不放宽 JSON Schema（保持 `extra="forbid"`），也不改动生产侧 24 个 Prompt Registry bundle。

## 三、为什么觉得有效
1. **因果机理**：将 PR #620 的生产者元数据语义逐字段写入对应 Judge 的系统提示词，并由生产者-消费者联动单测锁死，消除「快照诚实声明截断/占位，但 Judge 仍按未声明语境判罚」的接口失配。
2. **确定性门禁实证（Red → Green，无实模评测）**：
   - **重要说明**：本次属于 `tier2_bugfix` 确定性契约对齐，**未运行也未伪造任何 `rsi_gate.py` 真实 LLM 评测数字**；Online Judge 的真实线上判分效果将在部署后通过 **Meta-Eval** 持续观测。
   - **Red（补丁前）**：`python -m pytest server/tests/test_judge_rubrics_snapshot_contract.py -v --tb=short` 退出码 `1`（**3 failed, 4 passed / 7 collected**），生产者断言全部通过，仅 3 条消费者提示词契约断言失败（依次缺 `'placeholder_preview'`、`'options_truncated'`、`'gained_points'`）。
   - **Green（补丁后）**：
     - 专项契约复现（`test_judge_rubrics_snapshot_contract.py`）：**7 / 7 passed**（exit `0`）。
     - 回归与架构门禁（`test_online_judge_snapshot_fidelity.py`、`test_rsi_flywheel_self_hardening.py`、`test_chat445_regressions.py`、`test_single_workspace_no_demo_and_rsi_seams.py` [不含需本机 `DATABASE_URL` >= 24 字符密钥的 `test_ops_health_ledger_and_transport_summary`]、`test_architecture_boundaries.py`、`test_s2_judge_strict_schema.py`、`test_judge_meta_eval.py`、`test_rsi_m2_online_judge.py`、`test_prompt_registry.py::test_canonical_hashing_and_extractors`、`test_prompt_registry.py::test_all_bundles_resolve_and_match_frozen_manifest`）：**56 / 56 passed**（exit `0`）。
     - Ruff：`python -m ruff check server/app/ai/rsi/judge_rubrics.py server/tests/test_judge_rubrics_snapshot_contract.py` → `All checks passed!`（exit `0`）。
     - **`bugfix-gate` 裁决**：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`, `error_fingerprint = "judge-rubrics-snapshot-contract-mismatch"`）。
     - 注：`test_ops_health_ledger_and_transport_summary` 在本机无个人安全环境变量时于导入 `app.main` 触发 `require_secure_personal_startup()` 报错，将由远端 GitHub Actions 完整 CI 覆盖验证。
3. **上线后观测与回滚条件**：
   - 上线后通过 Meta-Eval 与 `/dev/telemetry` 观测 `study_chat` / `exam_generation` / `exam_scoring` 三条 Online Judge 链路的假阳性（尤其遗留 `placeholder_preview` 引发的 `hallucination`、截断选项引发的 `format_broken`、截断步骤引发的算术误判与 `0.4` 阈值误判）是否回落，同时确认真实错误检出率未钝化（无漏判飙升）。
   - 本改动仅限 3 条 Judge 提示词文本与新增契约单测，无 DB 迁移或 API 变更，如 Meta-Eval 显示校准退化可通过 `git revert <merge_sha>` 一键回滚。
