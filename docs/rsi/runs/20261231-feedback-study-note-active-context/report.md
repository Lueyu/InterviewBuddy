# RSI 优化报告 · 20261231-feedback-study-note-active-context（feedback · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Track A 确定性上下文与 HITL 提案接线修复，零系统前缀改动）
- **反馈编号**：`fb:msg:2952`（`snapshot_id: 21`，`all_snapshot_ids: [21]`，来源 `chat_dislike`，路由 `/chat/477?study_note=40&tab=read`）
- **分支 / PR**：`rsi/20261231-feedback-study-note-active-context` / 待开 PR（合入 `dev`）
- **改动文件与 Diff 要点**：
  - `server/app/ai/harness/contracts/specs.py`（265 行）：在 `OpSpec` 增加可选 `prepare_proposal` 钩子，保持 `ai/` 层 Zero-ORM 单向依赖边界。
  - `server/app/ai/harness/tools/generic/workflow_tool.py`（270 行）：HITL 持久化前调用 `op.prepare_proposal`；若预检返回 `ok=False` 直接返回自愈 `teaching_error`（不落库注定失败的 `PENDING_APPROVAL` 卡片），否则用校验后的参数与人类可读 `diff_fields` 写入审批提案。
  - `server/app/domains/study/curriculum/author_workflow.py`（509 行）：为 `curriculum_author.update` 接入 `_prepare_update_proposal`：目标不存在报 `NOTE_NOT_FOUND`；关联 `source_repo` 的讲义禁选 `cloud_concept` 并当场报 `CLOUD_CONCEPT_INCOMPATIBLE_WITH_REPO_LESSON`；当 `topic` 为空时从库内回填 `topic` / `external_key` / `content_format` / `source_repo`，并将 `目标讲义`（`#<id> · <title>`）置顶写入 `diff_fields`（不再被 `[:6]` 截掉 `user_instructions`）。
  - `server/app/api/v1/study_chat_accept_prep.py`（443 行）：当 `note_row.current_version_id` 非空时补查 `StudyNoteVersion.content_format`，并在 `coach["study_context"]` 中保留 `external_key` 与 `content_format`。
  - `server/app/ai/harness/context/assembler.py`（534 行）：仅在动态尾注 `turn_directives["study_pane_context"]` 中透出 `external_key`、`content_format`、`source_repo`，并显式说明更新/美化当前打开讲义应锚定 `note_id=<nid>`，且存在 `source_repo` 时禁选 `cloud_concept`（系统前缀 `instruction` 保持 100% 字节不变，保护 Prefix KV-Cache）。
  - `web/src/interview/chat/studyPreview.ts`（188 行）：`curriculumAuthorPreview` 在 `update` / `patch_from_exam` 动作下强制渲染 `目标讲义` / `Target Lesson`（`#<note_id>` + `topic` 或 `external_key`），即使历史提案 `params.topic` 为空也能清晰识别目标讲义，且不泄露 `html_explorable` / `cloud_concept` / `curriculum_author` 等原始枚举。
  - `server/tests/test_feedback_2952_study_note_update.py`：新增端到端接缝回归（HTTP `accept_prep` → `compose_context_request` → `run_workflow_tool` → `approve_tool_invocation`）。
  - `web/tests/feedback-2952-study-preview.test.mjs`：新增前端审批卡预览回归（覆盖 `inv 71` / `inv 72` 空 `topic` 与完整 `topic` 场景）。
- **沉淀的回归用例**：以上 2 个独立自动化测试文件（未动 `blind/cases.jsonl`）。

## 二、具体优化思路是什么
- **触发问题与定位证据**：
  - 线上反馈（`2026-12-29T13:51:31Z`，`d520ead2`，`qwen4-max`）：用户在 `/chat/477?study_note=40&tab=read` 发送「你能美化一下生成的HTML吗」，随后点踩并备注「没有识别出我想改的是05B · TurnFuse：外层物理熔断五道闸与保缓存收口（零源码可交互精讲）」（Online Judge 误给了 4.4/5 盲区）。
  - 只读查证 ECS 数据库 `study_messages`、`tool_invocations`（#71 / #72）与 `study_notes`（#40）发现真相：**前端与入站并没有丢 `study_context`**（`msg 2952` 的 `coach.study_context` 已含 `note_id=40` 与 `source_repo="agent-interview"`），模型也在 `inv 71` 正确传了 `note_id=40`，但同时撞上三处确定性接线缺陷：
    1. `studyPreview.ts` 仅读取 `params.topic`（而 `inv 71`/`inv 72` 中 `topic` 均为空字符串 `""`），且 `PolicyDecisionCard.tsx` 在 `studyPreview` 返回非空时清空了 `diff_fields`，导致确认卡片完全看不到 `#40` 或讲义标题。
    2. `assembler.py` 构造 `study_pane_context.lesson` 时丢掉了 `study_context` 里已有的 `source_repo`（同时 `accept_prep` 未存 `external_key` / `content_format`），导致模型误以为标题写着「零源码可交互精讲」的 #40 是纯概念讲义，选了 `runner_type="cloud_concept"`。
    3. `workflow_tool.py` 在 T2 HITL 阶段不做目标预检，直接把注定失败的 `inv 71` 持久化为 `PENDING_APPROVAL` 卡片；用户点「批准执行」后才在 `author_service.py:169` 炸出 `HTTP_422`（云端纯概念模式无法增量更新带 `source_repo` 的讲义）。
- **根因拆解**：上下文透传缺失（`source_repo`/`external_key`/`content_format`）+ HITL 提案缺少预检/元数据回填 + 前端审批卡隐藏 `note_id`/`external_key`。
- **方案取舍与避坑**：
  - 未修改 `messages[0]` 冻结系统前缀或 `prompts/` 清单，所有动态提示严格落在 Zone 3 `turn_directives["study_pane_context"]`，保持 KV-Cache 100% 字节一致。
  - 未放宽 `author_service.py` 的 `cloud_concept + source_repo` fail-closed 隐私/源码核验边界，而是把该校验提前至提案落库前，让模型当轮自愈切换执行器。
  - 未顺手修改无关文件 `web/src/interview/library/CurriculumAuthorModal.tsx`（存量 lint 报错 `no-extra-boolean-cast`）或 `chatWorkspaceHelpers.ts`（本次真实请求未丢 `study_context`，保持最小单变量 diff）。

## 三、为什么觉得有效
1. **因果机理**：
   - 模型在当前打开讲义页内不再丢失 `source_repo` / `external_key` / `content_format` 信号，能正确锚定 `note_id` 与兼容执行器。
   - 即使模型仍漏填 `topic` 或误选 `cloud_concept`，`workflow_tool.py` 会在落库审批卡前即时拦截报错或自动回填库内真实标题与元信息。
   - 前端审批卡对新旧提案均展示 `目标讲义 #note_id · 标题`，消除「卡片看不出要改哪篇」的错觉。
2. **Track A 反造假门禁实证（`bugfix-gate` · `verdict=KEEP`）**：
   - 回执文件：`.agent-runs/rsi/bugfix-gate-20261231-feedback-study-note-active-context.json`
   - 后端复现 Red → Green：`repro_before`（`exit_code=1, tests_run=2`）→ `repro_after`（`exit_code=0, tests_run=2`）。
   - 前端复现 Red → Green：`web/tests/feedback-2952-study-preview.test.mjs` 修复前 `exit=1`（缺少 `目标讲义` 行），修复后全量 `npm test` **851/851 通过**（`exit_code=0`）。
   - 回归与架构边界：`bugfix-gate` regression `37/37` 通过（`exit_code=0`）；`test_api_contract_drift.py -k test_frontend_api_routes_resolve_in_openapi`（使用临时满足长度要求的测试环境变量）`1/1` 通过；`ruff check` 改动文件 0 问题；`npm run typecheck` 0 错误。
   - **本地环境限制诚实披露**：`test_curriculum_author_a2a.py` 中 3 条历史测试因本机共享 `interviewbuddy_core_test` 库残留同名 slug 触发 `UniqueViolationError`，`test_curriculum_import_endpoint_returns_422_and_dedupes_cards` 因本地未配置 >=24 位测试密码触发 `personal_startup` 预检，均待 GitHub CI 全新 PG16 容器验证；本机 `vite build` 4510 模块转换完成后在清理 `esbuild-*` 临时文件时触发 Windows `Access is denied`，同样以 GitHub CI Linux 构建为准。
3. **预期线上收益与风控回滚条件**：
   - 合入 `dev` 发布后，后续 `/chat/*?study_note=<id>` 原地修改/美化请求应不再出现 `inv 71` 同类「卡片无目标讲义」或「批准后才炸 HTTP_422」。
   - 回滚命令：`git revert -m 1 <merge-sha>`（纯代码/动态尾注改动，无数据库迁移）。
