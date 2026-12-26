# RSI 优化报告 · 20261227-feedback-import-project-isolation（feedback · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（对话新项目导入上下文全链路隔离修复，对应用户反馈 `fb:msg:1986` / `snapshot_id=11`）
- **分支 / PR**：`rsi/20261227-feedback-import-project-isolation`（PR 合入 `dev`）
- **改动文件与 Diff 要点**：
  - `server/app/domains/study/chat/nl_context_resolver.py` & `turn_loader.py` & `server/app/api/v1/study_chat_accept.py`：抽取共享正则 `NEW_PROJECT_IMPORT_VERB_RE`（单一事实源），细化 `isolate_new_project_import`（仅当无显式旧项目绑定 `nl_bound_project_id is None` 且为纯新项目导入意图或新外部 URL 时触发，避免误伤 `/repo` 对已有项目的深挖与显式对比），在纯新项目导入回合清零 `resolved_project_id`（即使无 URL），且单项目工作区收到无项目名的新导入语句时不再误写 `row.context["project_id"]`。
  - `server/app/ai/memory/long_term/ranking.py` & `server/app/ai/memory/long_term/budget_assembler.py`：将 `include_project_memories is False` 提升至最高优先级过滤（优先于 `project_id is not None` 且同步覆盖 `ProjectUnderstanding` / `ProjectIssue` / `ProjectDecision`）。
  - `server/app/ai/harness/context/auto_recall.py` & `server/app/domains/study/coach_contract.py`：新增 `exclude_project_context` 开关，在纯新项目导入回合过滤旧项目相关的 `mid_session_updates` 与 1-hop `project`/`project_card` 知识链接。
  - `server/app/domains/study/chat/turn_sources.py` & `server/app/domains/study/chat/turn_memory.py`：按 `isolate_new_project_import` 跳过无关旧项目档案、语音项目卡片、旧项目记忆（含自定义 ranker 分支）与上轮 `project_*` 引用继承，并透传 `exclude_project_context=True`。
  - `server/app/ai/harness/context/assembler.py`：在 `isolate_new_project_import` 回合禁止注入会话残留的旧 `project_dossier_summary`，并在每轮动态尾注 `turn_directives["project_import_mode"]` 中提示忽略无关旧项目（零触碰 `messages[0]` 系统前缀与工具常量集，100% 保持 Prefix KV-Cache 稳定）。
  - `server/app/domains/project/plugin.py`：非代码 URL 导入（`import_url_op`，同事务提交）与文本导入（`import_text_op`）完成后同步更新 `StudySession.context["project_id"]`，对齐 `repository_import.py`，确保导入后下一轮正确切至新项目。
  - `server/tests/test_import_project_isolation_regression.py`：新增 6 项红绿单测覆盖真实 `ranking`/`budget_assembler` 过滤（含 `project_id=1` 与 `ProjectDecision`）、真实 `build_turn_auto_recall` 隔离、完整 `_gather_sources`（纯导入 vs 正常问答 vs `/repo` 深挖三对照）、`assembler` KV-Cache 字节一致性、`import_text_op` 会话切换以及 `NEW_PROJECT_IMPORT_VERB_RE` 判定矩阵。

## 二、具体优化思路是什么
- **触发问题与定位证据**：线上用户反馈 `fb:msg:1986`（`snapshot_id=11`，`note="回复和我的问题不符，而且引用了其他项目"`）显示，在已有绑定项目的工作区对话里发起“帮我导入我的项目”时，回复被拉进了无关旧项目（如 CareerPilot）的记忆、档案与引用来源。
- **根因拆解**：
  1. 无 URL 导入回合未清零 `resolved_project_id`，且 `ranking.py` / `budget_assembler.py` 在 `project_id is not None` 时短路跳过 `include_project_memories=False`，同时 `ProjectDecision` 完全绕过该开关；
  2. `turn_sources.py` / `assembler.py` / `auto_recall.py` 仍拉取旧项目 dossier、语音项目卡、`prior` 项目引用、会话内旧项目增量记忆与 1-hop `project` 链接；
  3. 非代码 URL 与文本导入完成后未回写 `StudySession.context["project_id"]`，导致导入后的下一轮对话仍绑回旧项目。
- **方案取舍**：用精细信号 `isolate_new_project_import`（而非粗暴对全部 `is_project_import_turn` 一刀切）确保 `/repo` 已有项目深挖与显式对比不受影响；隔离仅作用于动态证据与每轮尾注，严守工具常量集与系统前缀 KV-Cache 不变量。

## 三、为什么觉得有效
1. **因果机理**：从受理、上下文装载、双路径记忆过滤、Auto-Recall、引用继承到导入后会话切换形成完整端到端隔离，彻底切断旧项目泄漏进纯新项目导入回合的全部路径，同时不伤及既有项目问答、`/repo` 深挖与前缀缓存。
2. **确定性红绿门禁实证（`bugfix-gate`）**：
   - 补丁前 Red：`python -m pytest server/tests/test_import_project_isolation_regression.py -q` → `exit_code=1`（复现旧项目 dossier/记忆/引用泄漏）。
   - 补丁后 Green：6/6 回归单测 passed；`test_architecture_boundaries.py` 14/14 passed（所有修改模块均 `<= 550` 行）；`ruff check` exit 0；`bugfix-gate` 裁定 `verdict=KEEP`。
3. **上线观测与回滚**：
   - 部署后在 ECS 执行 `rsi_cli.py feedback resolve --snapshot-id 11 --status RESOLVED` 同步状态，并持续监测项目导入类对话的点踩与引用错绑率；如异常可单 PR `git revert`。
