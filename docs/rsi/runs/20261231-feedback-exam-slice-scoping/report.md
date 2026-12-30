# RSI 优化报告 · 20261231-feedback-exam-slice-scoping（feedback · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Track A 确定性工作流参数与选题诚实度修复，系统前缀 `instruction` 零改动）
- **反馈编号**：`fb:msg:2986`（`snapshot_id: 29`，`all_snapshot_ids: [29]`，来源 `chat_dislike`，路由 `/chat/482`，`reason_tag: context_lost`，`viewport: 360x716`）
- **分支 / PR**：`rsi/20261231-feedback-exam-slice-scoping` / 待开 PR（合入 `dev`）
- **改动文件与 Diff 要点**：
  - `server/app/domains/bank/selection.py`（366 行）：为 `select_questions_for_exam` 新增可选切片参数 `topic`、`tags`、`lesson_code`；按全部标签精确交集、课节代码/既有 `SUBTAG_TO_LESSON` 映射、ASCII 词边界与中文短语/题目标签匹配打分排序，并通过 `resolve_pack_skill_aliases` 兼容包级能力域别名；命中切片筛选时严禁回退或用无关通用题补齐缺口。
  - `server/app/domains/assessment/create_workflow.py`（新增，460 行，遵循与 `retest_workflow.py` 同构拆分及 `<= 550` 行红线）：承载 `ExamCreateArgs` 与 `create_exam_wf`，扩展可选参数 `topic`、`tags`、`note_id`、`question_ids`（完全向后兼容 `kind`、`question_count`、`duration_minutes`、`skill_key`）；复用了 `note_mastery._clean_lesson_title`、`visible_question_workspace_clause` 与 `resolve_pack_skill_aliases`；在真正创建 `Exam` 行之前完成校验与选题，对跨租户/不存在的 `note_id` 或 `question_ids` 返回 `NOTE_NOT_FOUND` / `QUESTION_NOT_FOUND`（零存在性泄露），对 `PRACTICE_ONLY` / 待审核 / 禁用题型返回 `QUESTION_NOT_ELIGIBLE`，对切片 0 命中返回 `NO_SCOPED_QUESTIONS` 与教学建议（绝不创建通用垃圾试卷）；返回载荷始终携带诚实 `selection_scope`（含 `scoped`、`matched_scope`、`generic_fallback_used`、`applied_filters`、`requested_count`、`matched_count`、`selected_count`、`shortfall`、`scope_summary`），且严格保持闭卷防透题（不返回题干、选项、答案或评分细则）。
  - `server/app/domains/assessment/plugin.py`（185 行）：精简为声明式插件注册并重导出 `ExamCreateArgs` / `create_exam_wf`，在 `exam.create` 的 `OpSpec.description` 中补充切片出卷与 `NO_SCOPED_QUESTIONS` 说明（不触碰冻结系统前缀，保护 Prefix KV-Cache）。
  - `server/tests/test_feedback_2986_exam_scoping.py`（新增）：8 条回归测试覆盖 `topic` 部分命中不填充、多标签交集、`note_id` 标题切片与 `bank-tutor-L07` 课节映射、指定 `question_ids` 与拒绝 `PRACTICE_ONLY`、切片 0 命中 fail-closed 不建卷、无筛选向后兼容诚实 `selection_scope`、跨工作区 `note_id` / `question_ids` 隔离以及经 `run_workflow_tool` 真实入口的端到端接线。
- **沉淀的回归用例**：`server/tests/test_feedback_2986_exam_scoping.py`（未动 `blind/cases.jsonl`）。

## 二、具体优化思路是什么
- **触发问题与定位证据**：
  - 线上反馈（`2026-12-30T14:34:49Z`，`/chat/482`，`msg 2986`，`qwen4-max`）：用户点踩 `context_lost` 并追问 `"哎，你这个考试的题好像没有根据我今天学习的内容来走啊。"`。
  - 代码核查确认 `server/app/domains/assessment/plugin.py` 原 `ExamCreateArgs` 仅接受 `kind`、`question_count`、`duration_minutes`、`skill_key`，完全没有 `topic`、`tags`、`note_id` 或 `question_ids` 切片范围控制，导致模型调用 `exam.create` 为当天讲义（如 `05B · TurnFuse`）出后测时只能盲抽通用题；同时返回载荷缺少 `selection_scope`，模型误称“正好当今天 05B 的后测用”。
  - **附带观测（未扩改保持最小 diff）**：
    1. `snapshot 29` 中 `context_summary.tool_count` 为 `0`，原因在于 `web/src/interview/chat/ChatMessageThread.tsx:1073-1077` 仅读取 `effectiveMessage.trace?.agent_react?.steps.length`，且后端 `study_chat_messages.py:376` 原样落库未做服务端补全。
    2. 既有 `ExamCreateArgs.kind` 字面量使用 `"bank"` 而模型常量 `Exam.KIND_BANK == "bank_exam"`，本次按最小 diff 原则不顺带变更接口枚举，留待独立跟进。
- **根因拆解**：`exam.create` 契约缺少切片筛选参数 + 题库选题器未支持按讲义/主题/标签严格收敛 + 工具回执缺少诚实 `selection_scope` 元数据。
- **方案取舍与避坑**：
  - 未改动冻结系统前缀 `prompts.py` 与 `skill_directives/exam.md`，指导仅写在 `OpSpec.description` 与工具回执 `selection_scope` 中，保持 KV-Cache 100% 字节不变。
  - 未在 0 命中时静默回退通用题，而是在落库 `Exam` 之前 fail-closed 返回 `NO_SCOPED_QUESTIONS` 与 AI 实时出卷 / `exam.start_retest` 引导，避免脏试卷入库并堵死模型编造“已按今天内容出卷”的可能。
  - 将 `create_workflow.py` 拆分为与 `retest_workflow.py` 对称的同目录模块，既满足 `<= 550` 行与四层无环架构门禁，又保留 `plugin.py` 对 `ExamCreateArgs` / `create_exam_wf` 的完全向后兼容重导出。
  - 复用既有 `note_mastery._clean_lesson_title`、`tag_facets.SUBTAG_TO_LESSON` / `PILLAR_SET`、`visible_question_workspace_clause` 与 `resolve_pack_skill_aliases`，未重复造轮子；且保留 `note_id` 推断 `domain_id` 未命中时仅放宽推断域、绝不放宽 `topic`/`tags`/`lesson_code` 的收敛策略。

## 三、为什么觉得有效
1. **因果机理**：
   - Agent 现在可以直接按 `note_id`、`topic`、`tags` 或 `question_ids` 创建与学习切片严格对应的考试（并自动记录 `Exam.source_note_id`）。
   - 部分命中时不拿无关通用题凑数；0 命中时显式报错不建卷；即使调用方完全不传筛选条件，`selection_scope` 也明示“未指定筛选条件，非特定课程切片后测”，消除“盲抽通用题却声称命中讲义”的误导。
2. **Track A 反造假门禁实证（`bugfix-gate` · `verdict=KEEP`）**：
   - 回执文件：`.agent-runs/rsi/bugfix-gate-20261231-feedback-exam-slice-scoping.json`
   - Red → Green 复现：`repro_before`（`exit_code=1, tests_run=8`）→ `repro_after`（`exit_code=0, tests_run=8`）。
   - 回归与架构边界：`bugfix-gate` regression `36/36` 通过（含 `test_assessment_retest_scope.py`、`test_assessment_contract_guards.py`、`test_domain_plugins_wave2.py`、`test_registry_contracts.py`、`test_mcp_grading_boundary.py`、`test_architecture_boundaries.py`）。
   - 契约与静态检查：`test_api_contract_drift.py -k test_frontend_api_routes_resolve_in_openapi`（使用临时测试环境变量）`1/1` 通过；`ruff check --select E9,F,B` 改动源码 `0` 错误；新测试全量 `ruff check` `0` 错误。
   - **本地环境限制披露**：`test_exam_start_timer.py` 与 `test_twin_skill_exam_filter.py` 因本机共享默认 `DATABASE_URL` 测试口令短于 24 位被 `personal_startup.py` 预检拦截，待 GitHub CI 全新 PG16 容器全量验证。
3. **预期线上收益与风控回滚条件**：
   - 合入 `dev` 发布后，用户在课程讲义对话内要求出后测时，将按讲义/主题严格出卷或在题库无对应切片时如实引导改走 AI 实时出卷/`exam.start_retest`，不再发生“题不对课”。
   - 回滚命令：`git revert -m 1 <merge-sha>`（纯代码改动，无数据库迁移）。
