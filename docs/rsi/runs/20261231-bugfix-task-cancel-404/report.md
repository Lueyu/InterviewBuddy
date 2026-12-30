# RSI 优化报告 · 20261231-bugfix-task-cancel-404（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`d7119b8a357b6cb0`（`POST /tasks/task_255b562a90574b53/cancel` 在 `/exam` 返回 HTTP `404 Background task not found` × 3，`diag:client_error:552`，`release_sha: "cf891472"`）
- **分支 / 基线**：`rsi/20261231-bugfix-task-cancel-404`（基于 `origin/dev@cd832c98`）
- **改动文件与 Diff 要点**：
  - `web/src/interview/tasks/TaskCenterContext.tsx`（941 → 940 行，满足既有 `<= 941` 护栏上限）：
    1. 新增 `cancelInFlightRef`（`Map<string, Promise<BackgroundTaskItem | null>>`），对同一 `taskId` 的并发 `cancelTaskById` 请求做同步在途去重（即使在 React 尚未提交 `disabled` 状态前连点 3 次，也只发出 1 次 `POST /tasks/{id}/cancel`），并在工作空间切换时清空映射、通过 `cancelInFlightRef.current.get(taskId) === slot.p` 隔离切工作空间后的迟到响应；
    2. 抽取 `removeTaskLocally(taskId, clearErrorsForTask)` 供 `dismissTaskById` 与 `cancelTaskById`（404 分支）复用；
    3. 当 `cancelTask(taskId)` 返回 `ApiError(status === 404)` 时，保留首次 404 错误在消息中心可见（不静默吞错），立即调用 `removeTaskLocally(taskId, false)` 移除失效任务、清理对应 `chatTaskBindings` / `selectedTaskId` / SSE 订阅并触发 `refresh()` 对账；非 404 错误（如 500）保留任务以便用户重试取消；
    4. 在 `launchLiveExamTask` 写入新创建任务前中止并清理在途旧 `refresh()`（`refreshRef.current?.abort()`），防止发射前发出的旧 `GET /tasks` 晚到后冲掉刚创建的新任务。
  - `web/src/interview/exam/ExamConfiguration.tsx`（1208 → 1207 行，满足既有 `<= 1208` 护栏上限）：
    - 使用 `sawLaunchedRef` 记录已在 `TaskCenterContext.tasks` 中出现过的 `launchedTaskId`：当任务曾在中心出现、后续因 404 取消驱逐、跨标签页删除或移除而从 `tasks` 中消失时，`activeLaunchedTask` 返回 `null`，不再退回冻结的 `launchedFallbackTask` 复活僵尸 `running`/`queued` 卡片。
  - `web/tests/task-cancel-stale-404.test.mjs`（新增 4 个确定性 Red→Green 单测）：覆盖 404 取消驱逐 + 三连点去重 + `/exam` 不复活僵尸卡片 + 中止 SSE + 保留消息中心 404 记录、并发 `cancelTaskById` 去重与 500 保留任务、跨标签页删除刷新消失与旧预拉取 `refresh()` 不冲掉新任务、正常 200 取消更新状态。
- **未改动后端接口**：`server/app/domains/assessment/live_tasks/lifecycle.py` 的 `cancel_live_exam_task` 保留对未知 / 跨工作空间任务的 `404` 隔离语义（已存在的终态任务原本即幂等返回 `200`）。

## 二、具体优化思路是什么
- **线上证据与 16ms 现象核实**：
  - 遥测 `diag:client_error:552` 在 `2026-12-29T07:23:45.808Z` → `07:23:45.824Z`（16ms 内）记录了 3 条 `POST /tasks/task_255b562a90574b53/cancel` `404 Background task not found`，对应 3 个不同 `request_id`（`occurrences=1`）。
  - 核查 `web/src/interview/tasks/errorTelemetrySync.ts` 与 `server/app/ai/telemetry/error_fingerprint.py:record_client_error_batch` 可知：客户端按 `req:${request_id}` 去重并在 1500ms 批量窗口后一次上报这 3 条独立 404 响应，服务端循环入库耗时约 16ms，说明 1.5s 窗口内确实向后端发出了 3 次独立 `POST /cancel`。
- **根因拆解**：
  1. `retry_live_exam_task`、`delete_or_dismiss_task` 与 `clear_workspace_task_errors` 会物理删除 `BackgroundTask` 行；当跨标签页或本地残留快照已失效时，`POST /tasks/{id}/cancel` 合法返回 `404`。
  2. `TaskCenterContext.cancelTaskById` 原先没有任何在途去重，在 React 提交 `disabled={busyAction !== null}` 前的快速连点或卡片/抽屉双入口并发取消会发出多次重复 `POST /cancel`。
  3. `TaskCenterContext.cancelTaskById` 在 `catch {}` 中直接吞掉异常并返回 `null`，既未在 `404` 时移除失效任务，也未调用 `refresh()` 对账；卡片继续停留在 `running`/`queued` 且取消按钮保持可点，用户每次点击都会再次撞 `404` 且 SSE 重连不断。
  4. `ExamConfiguration.tsx` 原先写死 `tasks.find(...) ?? launchedFallbackTask`，即使 `tasks` 经对账或驱逐后移除了该任务，仍会用创建时的冻结快照在 `/exam` 上复活带可点「取消」按钮的僵尸卡片。
- **方案取舍**：
  - 不削弱后端租户隔离 `404`（也不为罕见竞态引入 tombstone 表）；
  - 不在 `client.ts` 中静默屏蔽 `/cancel` 的首次 `404` 上报，避免掩盖真实持久化故障；
  - 将并发去重、404 驱逐、对账刷新与旧 `refresh()` 竞态中止收敛在 `TaskCenterContext`，配合 `ExamConfiguration` 的 `sawLaunchedRef` 彻底消灭 `/exam` 僵尸卡片。

## 三、为什么觉得有效
1. **因果机理**：同一 `taskId` 的同帧连点或跨入口并发取消被 `cancelInFlightRef` 收敛为 1 次 HTTP POST；首次 `404` 即刻清理失效任务、终止 SSE 订阅并刷新列表，同时 `/exam` 不再从 `launchedFallbackTask` 复活已消失任务，彻底切断重复 `404` 循环。
2. **Red → Green 与全量门禁实证（基于 `origin/dev@cd832c98`）**：
   - **Red（补丁前）**：`node --import ./tests/register.mjs --test tests/task-cancel-stale-404.test.mjs` 退出码 `1`（3/4 失败：`cancelCalls` 实为 `3` 而非 `1`、并发 `cancelTaskById` 实为 `3` 而非 `1`、发射前旧 `refresh()` 丢弃新任务；正常 200 取消对照用例通过）。
   - **Green（补丁后）**：
     - 专项复现测试（`tests/task-cancel-stale-404.test.mjs`）：**4 / 4 passed**（exit `0`；注：`bugfix-gate` 输出 JSON 中 `repro_after.tests_run=404` 系 `parse_test_count` 误匹配测试名中的状态码 `404`，实际执行用例数为 `4`）。
     - 定向回归（`frontend-architecture-guardrails` + `minimal-chat-and-task-center` + `import-task-visibility-links`）：**12 / 12 passed**（合专项共 16 / 16 passed）。
     - `npm.cmd run typecheck`（`tsc --noEmit`）：exit `0`。
     - `npm.cmd test`（全量前端单测）：**855 / 855 passed**（exit `0`）。
     - `eslint`（本次改动文件 `TaskCenterContext.tsx`、`ExamConfiguration.tsx`）：exit `0`（全量 `npm.cmd run lint` 存在 `origin/dev` 既有无关错误 `CurriculumAuthorModal.tsx:346`，未夹带修改）。
     - `server/tests/test_architecture_boundaries.py`：**16 passed**（exit `0`）。
     - **`bugfix-gate` 裁决**：`verdict = "KEEP"`（`keep = true`, `auto_merge_eligible = true`）。
3. **风险与回滚**：仅涉及 2 个前端组件与 1 个新增单测文件，无后端/数据库/协议变更，可 `git revert` 一键回退。
