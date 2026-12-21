# RSI 优化报告 · 20261222-feedback-twin-skill-exam（feedback · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（用户反馈确定性缺陷修复 · `tier2_feedback`）
- **对应反馈**：`fb:snap:13`（`snapshot_id=13`，路由 `/twin`，`content_fingerprint=04f2ab434c7e87ed`）
- **分支 / 基线**：`rsi/20261222-feedback-twin-skill-exam`（基于 `origin/dev@5b430c4f`，整合 2026-12-18 经 Red→Green 验证的 `7a5d2569` 补丁，并补齐 Wave 5A/5B/5C 双职业包能力域键与数据库 `Skill` 映射桥接，同时完整保留 PR #381/#385/#415/#416 改动）
- **改动文件与 Diff 要点**：
  - `web/src/interview/settings/TwinOverviewTab.tsx`：能力域行「开始测评」链接改为同时携带能力域键与可读主题 `/exam?skill=<key>&topic=<displayName>`，保留向后兼容键并避免输入框裸露内部英文键。
  - `web/src/interview/exam/ExamWorkspace.tsx`：同步解析路由参数 `skill` 与 `topic`（`topic` 缺省时回退至 `skill`），并将 `skillKey` 与复合 `key` 透传给 `ConfigurationPage` / `ExamConfiguration`。
  - `web/src/interview/exam/ExamConfiguration.tsx`：新增 `skillKey` 入参并维护 `boundSkillKey` 状态；在桌面端与移动端组卷提交 payload 中随 `interview_agent.skill_key` 一并透传，同时完整保留 Wave 5B 双职业 `practical_format` 与 `caps.canCodeIde` 题型过滤；用户手动改写考察重点输入框时自动释放 `boundSkillKey`，确保人工覆盖生效；移动端速测同步展示带入的考察重点。
  - `server/app/domains/assessment/exams/schemas.py`：`InterviewExamConfig` 新增可选字段 `skill_key`（`max_length=64`）；`build_live_exam_system_prompt` 新增可选 `focus_topic` 并做换行清洗，严格保留冻结前缀 `LIVE_EXAM_SYSTEM_PROMPT` 以满足 Prompt Registry 指纹契约。
  - `server/app/domains/assessment/exams/validator.py` & `__init__.py`：新增 `resolve_pack_skill_aliases` 与 `resolve_live_skill_for_pack`，动态读取当前 `pack_id` 的 `competencies.json` 规范域键与中英文名称，且仅在 `pack_id == "ai-engineering"` 时展开 `_AI_LEGACY_SEED_SKILL_TO_PACK_DOMAIN` 双向映射（如 `rag_retrieval` ↔ `rag`、`agent_orchestration` ↔ `agent`/`tools`），在 `management-consulting` 下按规范域名称匹配 `ws-mece` 等工作区技能并严禁展开 AI 历史键，彻底杜绝跨赛道泄漏。
  - `server/app/domains/assessment/exams/paper_builder.py`：新增 `_skill_match_clause`（`func.lower(Skill.key).in_(candidate_keys) | func.lower(Skill.name).in_(candidate_names)`），接入 `fill_missing_live_questions_from_bank` L1 档与 `select_interview_paper`，避免 `/twin` 发起题库考/移动端速测因 pack 域键与库内 `Skill.key` 不一致触发 HTTP 409 或退化为 L2 跨领域补题；`generate_ai_live_paper` 保留 Wave 5A `resolve_pack_id_for_workspace` / `allow_code_ide` 隔离逻辑，按 `resolve_live_skill_for_pack` 解析技能并收窄 `focus_domains` / `focus_topic`，同时对 `topic`/`skill_key` 做空白清洗并以 `clean_topic or requested_focus` 兜底 `user_payload["topic"]`。
  - `server/app/domains/assessment/live_tasks/batch_stream.py`、`runner.py`、`state.py`：保留 Wave 5C `resolve_live_exam_grounding` 双职业上下文与 PR #416 `state.py` 改动，新增可选 `skill_key` 并通过 `resolve_live_skill_for_pack` 精确归因 `skill_id`（避免 `/twin` 能力分归因丢失）；`_stream_single_batch` 保留 `industry_label`/`target_role`/`target_level`，按目标能力域收窄 `focus_domains` 并注入 `focus_topic`/`focus_domain`/`skill_key`（`topic` 回退优先取 `requested_focus` 而非泛化岗位名）；`create_live_exam_task` 标题在 `topic` 为空时回退 `skill_key`。
  - `server/tests/test_twin_skill_exam_filter.py`、`web/tests/twin-skill-exam-routing.test.mjs`：覆盖前后端路由传参、Prompt 冻结前缀、真实 AI/管理咨询双赛道 `competencies.json` 别名解析与 SQL 过滤、非空 `skill_id` 归因、跨赛道零泄漏及题库 API 过滤。

## 二、具体优化思路是什么
- **触发问题与定位证据**：
  - 线上用户反馈 `fb:snap:13`：「备战档案点击rag领域开始测评，导航到严肃测评让我选择题型，然后出的卷子都不是rag的，这是怎么回事」。
  - 根因由四处断裂叠加：
    1. `TwinOverviewTab.tsx` 跳转 `/exam?skill=rag_retrieval`；
    2. `ExamWorkspace.tsx` 仅读取 `search.get('topic')`，丢弃了 `skill` 查询参数；
    3. 后端 `InterviewExamConfig` 缺少 `skill_key`，且 Wave 5A 引入的 `packs/<pack_id>/competencies.json` 域键（如 AI 赛道 `rag_retrieval`、管理咨询 `mc-mece-structuring`）与库内既有 `Skill.key`（如 `rag`、`ws-mece`）存在命名空间差异，单纯 `Skill.key == skill_key` 会导致题库考 409、L1 补题滑落 L2 及 `Question.skill_id = None`；
    4. `batch_stream.py` 传入全职业全部 `focus_domains`，未附带单域聚焦硬约束。
- **方案取舍**：
  - 采用「前端双传 `skill` + `topic`、用户改写 `topic` 自动释放 `skill_key`、后端按当前 `pack_id` 做单向无泄漏别名展开 + Prompt 冻结前缀后置强聚焦约束」方案，同时覆盖 AI 工程与管理咨询双赛道、桌面端与移动端、AI 实时出卷与题库组卷，且零跨赛道串轨。

## 三、为什么觉得有效
1. **因果机理**：从 `/twin` 任一能力域点击「开始测评」后，`skill` 与可读 `topic` 端到端贯穿路由、组卷页、AI 实时出卷异步批次与题库抽卷查询；后端按激活职业包动态桥接域键与数据库 `Skill`，确保 `Question.skill_id` 稳定归因回 `/twin` 能力矩阵；`LIVE_EXAM_SYSTEM_PROMPT` 冻结前缀零变更，全部改动受管 Python 文件严格低于 550 行红线（`exams/__init__.py` 74L、`paper_builder.py` 510L、`schemas.py` 532L、`validator.py` 335L、`batch_stream.py` 292L、`runner.py` 532L、`state.py` 548L）。
2. **验证门禁实证（隔离 worktree）**：
   - **架构边界门禁（`--noconftest`）**：`pytest --noconftest tests/test_architecture_boundaries.py -q --tb=short` → **14/14 passed**（exit `0`）。
   - **后端静态检查（Blocking Ruff）**：覆盖全部 8 个改动/新增 Python 文件 → **All checks passed**（exit `0`）。
   - **后端非 DB 单元测试与 Prompt Registry 指纹校验**：`test_prompt_registry.py`、`test_live_code_starter.py`、`test_case_proposal_exam.py`、`test_twin_skill_exam_filter.py` 非 PG 用例 → **18/18 passed**（exit `0`，含双职业真实 `competencies.json` 别名解析、SQL 编译过滤、非空 `skill_id` 归因与跨赛道防泄漏验证；本地无 PostgreSQL 服务，PG 集成用例留待 CI PostgreSQL 矩阵执行）。
   - **前端 TypeScript / ESLint / Knip / 构建 / 全量单测**：
     - `npm run typecheck`（`tsc --noEmit`）→ exit `0`。
     - `npm run lint`（`eslint src`）→ exit `0`。
     - `npm run knip` → exit `0`（零未使用导出/文件）。
     - `npm run build`（`vite build`）→ exit `0`。
     - `npm test` → **660/660 passed，0 failed**（exit `0`，含 `twin-skill-exam-routing.test.mjs` 4/4 与 `dual-career-onboarding-and-isolation.test.mjs` 16/16）。
3. **上线收益与回滚条件**：
   - 合入后 `/twin` → `/exam` 跨页定向测评（AI 实时出卷 + 已审核题库 + 移动端速测）在 AI 工程与管理咨询双赛道均严格收敛到目标能力域并准确回写能力证据，同时保留用户手动改题的覆盖权。
   - 不涉及数据库 schema 迁移，`skill_key` 全程可选向后兼容；如需回退直接 `git revert` 单次提交即可。
