# RSI 优化报告 · 20261222-feedback-import-task-visibility-links（feedback · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（用户反馈确定性缺陷修复 · `tier2_feedback`）
- **对应反馈**：`fb:snap:14`（`snapshot_id=14`，路由 `/library/notes`，`content_fingerprint=accdd5b695e27be8`）
- **分支 / 基线**：`rsi/20261222-feedback-import-task-visibility-links`（基于 `origin/dev@16f97079`，无损移植自 Dec-18 验证提交 `c528d566`，完整保留 Wave 5A/5B/5C、PR #385 与 Campaign 1 全部变更）
- **改动文件与 Diff 要点**：
  - `server/app/domains/assessment/live_tasks/state.py`：`serialize_background_task` 对 `kind == "import_interview_notes"` 且 `status == "completed"` 的任务返回 `result_url = "/library/notes"`（进行中/失败/取消仍为 `None`），保留 `case_proposal`、`require_new_pack`、`require_exam_pack_capabilities` 与 `.with_for_update()` 等最新改动；模块行数 `548` 行（严格满足 `<= 550` 架构门禁）。
  - `web/src/interview/tasks/TaskCenterContext.tsx`：新增 `trackTask` 接口与 `normalizeTrackedTask` 归一化工具，在 `202` 响应后同步将任务写入列表、即时抬升 `activeCount` 并建立 SSE 流（消除 `openDrawer` 中止刷新竞态）；并在 SSE 终态回调中用 `if (snapshot.kind === "ai_live_exam")` 保护 `concurrency.active - 1`，防止非出卷后台任务误扣减 AI 实时出卷并发槽位；保留 `const streams = streamsRef.current` 的 ESLint 修复。
  - `web/src/interview/library/InterviewNotes.tsx`、`web/src/interview/chat/PolicyDecisionCard.tsx`：提交 `/tasks/import-interview-notes` 收到 `202` 回执后立即调用 `taskCenter.trackTask(task)` 再异步刷新；完整保留 `PolicyDecisionCard` 的 `form.append("files", ...)` 与 `FAILED` HITL 展示，以及 `InterviewNotes` 的 `embedded` 属性与 `?batch=` 待审核面经面板。
  - `web/src/interview/tasks/TaskCenterDrawer.tsx`：新增按 `task.kind` / `task.source` 分派的 `completedActionLabel` 辅助函数，面经导入显示「查看面经 →」并跳转 `/library/notes`，本机深度扫描显示「查看扫描结果 →」，AI 实时出卷保持「打开试卷 →」，进行中任务保留「查看进度 →」；详情页底部不再对已完成面经导入重复渲染「打开试卷 →」；保留 `selectedTaskId` / `selectedThinkingLogCount` 的 ESLint 修复。
  - `server/tests/test_import_task_result_url.py`、`web/tests/import-task-visibility-links.test.mjs`：移植前后端 Red→Green 回归测试（后端单测在 `--noconftest` 下使用 `os.environ.setdefault("DATABASE_URL", ...)` 安全自包含）。

## 二、具体优化思路是什么
- **触发问题与根因**：
  - 用户在 `/library/notes` 提交反馈 `fb:snap:14`：「导入面经，然后后台任务没有进行中任务，显示面经导入任务已完成后点击链接，链接到的是之前的ai组卷」。
  - `origin/dev@16f97079` 上仍存在三处确定性缺陷：
    1. **进行中任务立即可见性竞态**：`InterviewNotes.tsx` 与 `PolicyDecisionCard.tsx` 提交 `/tasks/import-interview-notes` 后未将 `202` 返回的任务快照写入 `TaskCenterContext`，仅触发异步 `refresh()`；用户立刻点开任务中心时 `openDrawer()` 的 `refresh()` 会 `abort()` 前一次请求，使抽屉瞬间呈现「当前没有运行中的后台任务」。
    2. **已完成任务缺省链接与 CTA 错标**：`state.py` 未为已完成 `import_interview_notes` 填充 `result_url = "/library/notes"`，而 `TaskCenterDrawer.tsx` 将所有 `source === "background_task"` 一律硬编码为「打开试卷 →」，导致列表行与详情页文案/落点错位。
    3. **并发槽位误扣**：`TaskCenterContext.tsx` 在任意 `background_task` 到达终态时都执行 `concurrency.active - 1`，可能破坏运行中的 `ai_live_exam` 并发计数。
- **方案取舍**：
  - 复用 `TaskCenterContext` 现有 `upsertTask` 机制补齐通用 `trackTask` 入口，并对不完整回执做安全默认值归一化，最小侵入同时覆盖 `/library/notes` 与聊天卡片上传两条入口。

## 三、为什么觉得有效
1. **Red → Green 确定性验证（基于 `origin/dev@16f97079`）**：
   - **Red（补丁前）**：
     - 后端 `pytest --noconftest tests/test_import_task_result_url.py -q --tb=short`：exit `1`（1 failed, 1 passed：`completed["result_url"]` 为 `None != '/library/notes'`）。
     - 前端 `node --import ./tests/register.mjs --test tests/import-task-visibility-links.test.mjs`：exit `1`（0 pass / 2 fail：`activeCount` 为 `0 !== 1`；已完成面经导入被错标为 `["查看详情 →","打开试卷 →"]`）。
   - **Green（补丁后）**：
     - 后端 `pytest --noconftest tests/test_import_task_result_url.py tests/test_architecture_boundaries.py -q --tb=short`：**16 passed**（exit `0`），`state.py` 实测 `548` 行（`<= 550`）。
     - 后端 `ruff check`（阻塞规则集）：`All checks passed!`（exit `0`）。
     - 前端 `npm.cmd run typecheck`（`tsc --noEmit`）：exit `0`。
     - 前端 `npm.cmd test`：**656 / 656 passed**（exit `0`，含专项回归 2/2）。
     - 前端 `npm.cmd run lint`（`eslint src`）：exit `0`。
     - 前端 `npm.cmd run knip`：本次改动文件 **0 问题**（仅存在 `origin/dev@48b448a1` 预置的 1 处无关未使用导出类型 `LibraryCurriculumSummary` in `src/query/keys.ts:39:18`）。
     - 前端 `npm.cmd run build`（`vite build`）：**`✓ built in 20.63s`**（exit `0`；注：Windows 本机 `C:\Users\...\Temp` 下 esbuild 存在临时文件占用锁，切换隔离 `TEMP/TMP` 至 D 盘后稳定构建通过）。
2. **风险与回滚**：不涉及数据库结构变更或迁移，纯前后端序列化与状态同步修复，可随时安全 `git revert`。
