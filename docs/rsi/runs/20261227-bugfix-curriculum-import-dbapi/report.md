# RSI 优化报告 · 20261227-bugfix-curriculum-import-dbapi（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（后端课程导入 Pydantic 校验与 PostgreSQL 写前净化修复）
- **分支 / PR**：`rsi/20261227-bugfix-curriculum-import-dbapi`（PR 合入 `dev`）
- **改动文件与 Diff 要点**：
  - `server/app/domains/study/curriculum/importer.py`：新增 `_resolve_topic_id`（内部先做 `_sanitize_pg_text` 净化，超 80 字符时保留前 71 字符 + 8 位 SHA-256 摘要，严格满足 `StudyNote.topic_id`/`StudyCard.topic_id` 的 `VARCHAR(80)` 约束且防尾部碰撞）；为 `CurriculumCardIn`（含 `list`/`tuple` 形态 `requires_dimensions`）、`CurriculumLessonIn`、`PersonalNotesPatchIn` 增加 `mode="before"` 文本净化校验器 `_sanitize_pg_text`，在入库和章节解析前剥离 PostgreSQL UTF-8 拒绝的 NUL 字节（`\x00`）与孤立 UTF-16 代理字符（`\ud800-\udfff`），保留合法 4 字节 emoji。
  - `server/tests/test_curriculum_import_dbapi_regression.py`：新增 4 项快速红绿单测覆盖超长 ASCII/CJK `external_key`（>80 字符）新建与已有 `StudyCard` 更新、空白/`\x00` `topic_id` 回退、尾部碰撞防护、全字段与 `tuple` 维度净化及 422 校验边界。
  - `server/tests/test_interactive_curriculum_slice1.py`：在既有真实 PostgreSQL/asyncpg + FastAPI HTTP 路由测试中追加 `POST /api/v1/study/curriculum/import` 真实落库回归（CJK >80 键、全字段与 JSONB `\u0000`/孤立代理清洗、新建+更新幂等、emoji 保留及超长显式 `topic_id`/纯 `\u0000` 必填字段 422）。

## 二、具体优化思路是什么
- **触发问题与定位证据**：2026-12-26 09:34:04Z 生产 ECS `POST /api/v1/study/curriculum/import` 出现 HTTP 500 `INTERNAL_ERROR`（`fp=94275e3fe9c1d28d`，`correlation_id=7c319e0b18bd431186f42390f642c7a0`，版本 `0c410c70`），ECS 日志记录 `exception_type=DBAPIError source=asyncpg.py line=855`。
- **根因拆解**：
  1. `CurriculumLessonIn.external_key` 允许 `max_length=120`，但 ORM 列 `StudyNote.topic_id` 与 `StudyCard.topic_id` 均为 `String(80)`；`import_curriculum_items` 未传 `topic_id` 时直接执行 `topic_id=item.topic_id or item.external_key`，当 `external_key` 长度在 81–120 之间时必触发 PostgreSQL `StringDataRightTruncationError`（`DBAPIError`）。
  2. 导入的课程 Markdown、卡片问答、JSONB 维度数组及个人笔记未过滤 `\x00`（NUL 字节）与孤立 UTF-16 代理字符，写入 PostgreSQL TEXT/VARCHAR 会抛 `CharacterNotInRepertoireError`，写入 JSONB 会抛 `UntranslatableCharacterError`（在 SQLAlchemy 均包装为 `DBAPIError`）。
- **方案取舍**：不盲目扩宽数据库列避免非必要 DDL 迁移，而是在 `importer.py` 入口做确定性哈希截断（保留可读前缀 + 8 位 SHA-256）与写前字符净化，幂等零风险。

## 三、为什么觉得有效
1. **因果机理**：所有外部导入课程在进入 `extract_sections` 与 SQLAlchemy `flush()` 之前即完成字符净化与 `topic_id <= 80` 归一，从源头彻底阻断 `StringDataRightTruncationError`、`CharacterNotInRepertoireError` 与 `UntranslatableCharacterError`。
2. **确定性红绿门禁与 CI 真库验证实证**：
   - 补丁前 Red（2 例核心复现）：`python -m pytest server/tests/test_curriculum_import_dbapi_regression.py -q` → `exit_code=1`（2/2 failed）。
   - 补丁后 Green：4/4 单元测试 passed；静态回归 `test_architecture_boundaries.py` 14/14 passed；`ruff check` exit 0；`bugfix-gate` 裁定 `verdict=KEEP`。
   - 真实 PostgreSQL 16 + `asyncpg` + HTTP `/api/v1/study/curriculum/import` 回归已纳入 `test_interactive_curriculum_slice1.py`，随 GitHub Actions `Backend · isolated pytest (full suite, zero exemptions)` 全量真库验证通过后合入（本机无常驻 PG 5432，故本地 `bugfix-gate` 跑非 DB 单元测试，真库由 CI 门禁兜底）。
3. **上线观测与回滚**：
   - 上线后盯 `/api/v1/study/curriculum/import` 5xx 率与 `fp=94275e3fe9c1d28d` 是否清零；如异常可直接 `git revert` 单 PR 回滚，无数据库 Schema 变更。
