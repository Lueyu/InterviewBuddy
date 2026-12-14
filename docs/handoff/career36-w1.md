# CAREER-36 · Wave 1 (W1) 完成交接单

- **分支 / 工作树**：`feat/career36-w1-core-loop` @ `D:\agent-interview\.tmp\w1-worktree`（切自 `origin/dev` `2b23cf3`，当前为本地未提交改动，待用户真机终验确认后提交/开 PR 合入 `dev`）
- **覆盖清单**：**彻底移除 NDA 脱敏流程** + **记忆系统防污染重写** + **按行业 Pack 动态配置能力域** + **`IB-01, IB-02, IB-03, IB-04, IB-05, IB-06, IB-07, IB-13` + `B-02, B-03`** + 顺带修复 `IB-32` 移动端 `/twin` 错归播客与 4 列底栏

---

## 一、已完成的核心改动清单

### 1. NDA 脱敏全链路移除
- 删除前端 `web/src/interview/kit/PrivacyRedactionModal.tsx` 与 `web/src/lib/privacyRedactor.ts`，将 `safeMaterialUpload.ts` 收口为直接上传 helper，清理 `ChatWorkspace` / `TwinProfile` / `DebriefPanel` / `PolicyDecisionCard` / `ProjectImportCard` / `AddContextPopover` / `Collections` / `OnboardingWizard` 共 8 处弹窗拦截。
- 后端移除 `ephemeral_scanner.py` 的 `parse_redaction_map_json` / `apply_redaction_rules` 以及 `api/v1/knowledge.py`、`api/v1/projects.py` 的 `redaction_map` 参数，保留 RAM-only 直接多格式文档解析。

### 2. 记忆防污染重写与用户手控治理
- **止污**：[consolidator.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/ai/memory/long_term/consolidator.py)、[conflict.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/ai/memory/long_term/conflict.py)、[post_turn.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/study/chat/post_turn.py) 彻底移除离线正则兜底（LLM 失败/不可用时 fail-closed 返回 `[]`）；区分 `none / implicit / explicit / explicit_correction` 意图——日常闲聊提取只落 `STATUS_CANDIDATE`（未确认前不进上下文），严禁静默写入 `ACTIVE` 或覆盖 `USER / MANUAL / CONFIRMED` 核心档案。
- **体检与手控 API**：[memory.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/api/v1/memory.py) 新增 `POST /api/v1/memory/cleanup-auto`（支持 `dry_run` 预览与真实归档 `AI_AUTO` 与噪声记忆，严格保留用户手写/确认档案与考试记录）、`POST /api/v1/memory/{id}/dismiss`，`GET /api/v1/memory` 返回 `active_items`、`pending_candidates`、`auto_generated_count` 与 `legacy_noise_count`。

### 3. 核心闭环与证据诚实度（`IB-01..07`, `IB-13`, `B-02/03`）
- **`IB-01 / B-03`**：[learning.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/api/v1/learning.py) 落地真实幂等 `POST /api/v1/learning/retests/schedule`（持久化 `LearningTask` + `client_submission_key` 去重 + 明确 `question_added: false`）；[CoachRetakeCard.tsx](file:///D:/agent-interview/.tmp/w1-worktree/web/src/interview/chat/CoachRetakeCard.tsx) 与 [TeachingRenderers.tsx](file:///D:/agent-interview/.tmp/w1-worktree/web/src/interview/teaching/TeachingRenderers.tsx) 彻底清除 `catch` 假成功，失败保留原稿并支持同键重试。
- **`IB-02 / B-02`**：[learning.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/api/v1/learning.py) 强化 `POST /api/v1/learning/tasks/{task_id}/retest`（未到期 409 拒绝、重复进入复用、无父任务独立复测正常开考、仅更新原任务）；[ChatWorkspace.tsx](file:///D:/agent-interview/.tmp/w1-worktree/web/src/interview/chat/ChatWorkspace.tsx) 承接 `?retest_task_id=<id>` 横幅直达绑定复测。
- **`IB-03 / IB-04 / IB-05 / IB-06 / IB-07`**：[profile_card.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/learning/profile_card.py)、[competency.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/assessment/competency.py)、[twin.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/api/v1/twin.py)、[source_verification.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/study/source_verification.py) 实现逐题独立性过滤、缺标记观测排除（`[missing, False, True] -> [0, 0, 3]`）、未校准一律标“近期估计”、重练固定记辅助 + 无效会话 404 前置拒绝 + `client_submission_key` 幂等、代码徽标仅对可信仓库源码片段亮起。
- **`IB-13`**：[prompt_composer.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/study/chat/prompt_composer.py)、[orchestrator.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/study/chat/orchestrator.py)、[tool_fit.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/study/chat/tool_fit.py)、[streaming.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/study/chat/streaming.py) 解耦“纯文字/不画图”与工具集，仅过滤 `render_*` 视觉工具，保留所有非视觉检索/项目/记忆工具。

### 4. 按行业 Pack 动态可配置 + Gate 1 v2 精修低熵前端
- [twin_dashboard.py](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/learning/twin_dashboard.py) 与 [TwinProfile.tsx](file:///D:/agent-interview/.tmp/w1-worktree/web/src/interview/settings/TwinProfile.tsx) / [TwinOverviewTab.tsx](file:///D:/agent-interview/.tmp/w1-worktree/web/src/interview/settings/TwinOverviewTab.tsx) / [TwinMemoryTab.tsx](file:///D:/agent-interview/.tmp/w1-worktree/web/src/interview/settings/TwinMemoryTab.tsx) / [TwinProjectsTab.tsx](file:///D:/agent-interview/.tmp/w1-worktree/web/src/interview/settings/TwinProjectsTab.tsx) 100% 按当前工作区生效 Pack 动态渲染能力域（已单测覆盖 `ai-engineering` 与 `management-consulting` 双 Pack 动态切换）；更新 [competencies.json](file:///D:/agent-interview/.tmp/w1-worktree/packs/ai-engineering/competencies.json) 与 [mianjing.md](file:///D:/agent-interview/.tmp/w1-worktree/server/app/domains/study/skill_directives/mianjing.md)。
- 前端 1:1 落地获批的 Figma v2 低熵设计（[Figma 节点 10-2](https://www.figma.com/design/tNtqyWj9mv9MeVCylv4Gas?node-id=10-2)）：宣纸日间 & 松烟夜间、984px 居中编辑栏、三 Tab 分流、单焦点到期复测卡 + 内嵌时间线、三珠掌握度点阵开放细线表、移动端 4 列单行底栏。

---

## 二、验收证据摘要

| 验证维度 | 结果 | 关键回执 |
| --- | --- | --- |
| 后端 NDA & 记忆套（隔离 PG） | **PASS** | `84 passed`（含 `test_w1_memory_hygiene_and_no_nda.py`、`test_architecture_boundaries.py`） |
| 后端核心闭环 & 动态 Pack（隔离 PG） | **PASS** | `135 passed` + `42 passed` + `24 passed`（含 `test_w1_core_loop_and_evidence.py`） |
| 后端对齐旧记忆回归（隔离 PG） | **PASS** | `39 passed, 0 failed`（1 项 pgvector 扩展用例因测试机未装 pgvector 扩展已显式标记跳过） |
| 受管模块 `<= 550` 行与四层依赖门禁 | **PASS** | `test_architecture_boundaries.py` 全绿，所有修改的受管模块均 `<= 550` 行 |
| 前端 `typecheck` / `test` / `build` | **PASS** | `tsc --noEmit` 0 错、`364 / 364 passed`、`vite build` 0 错 |
| Gate 3 真机浏览器端到端（`127.0.0.1:18765`） | **PASS** | Desktop `1440x900` 亮/暗 + Mobile `390x844` 零溢出、记忆预览/清理/确认/增删改持久化、零 NDA 直接上传 `sample-mianjing.md` 200 OK、到期复测 `#1` -> `POST /learning/tasks/1/retest` 200 OK 直入 `/exam/3`、`0 console.error`、`0 pageerror`、`0` 内部枚举泄露 |

---

## 三、下一步（会话 2 · W2 入口）

1. 用户完成 W1 实机试跑（`http://127.0.0.1:18765`）并确认提交合入 `dev` 后，即可开新会话执行 **W2（16 项纯后端/CLI/容器：`IB-08, 09, 10, 11, 12, 14, 15, 19, 24, 25, 26, 27, 28, 29, 38, 39`）**。
2. W2 建议从合入 W1 后的最新 `origin/dev` 切分支，使用 `/goal` + `/teamwork` 按总计划的三轨独占文件域无人值守跑穿。
3. **测试环境提示**：本机系统 Python `C:\Users\97956\AppData\Local\Programs\Python\Python312\python.exe` 具备完整依赖（`mcp` + `python-pptx`），执行测试需将 `$env:TEMP`/`$env:TMP` 指向工作区内 `.tmp` 目录，隔离 PG 集群可继续使用 `127.0.0.1:55432`（`D:\agent-interview\.tmp\w1-pgdata`）。
