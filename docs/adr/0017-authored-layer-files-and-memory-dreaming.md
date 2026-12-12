# ADR 0017: 作者层文件化（AuthoredStore）与夜间记忆整理（Memory Dreaming）

> 部分决定已由 [ADR 0020](0020-ai-engineering-product-boundary.md) 取代。自动记忆整理在所有部署上均已关闭。保留历史报告和受控的手动入口。以下保留原始取舍。

- 状态: `ACCEPTED`
- 日期: 2026-12-11
- 关联: [2026-12-10-generic-harness-and-plugin-packs-design.md](../superpowers/specs/2026-12-10-generic-harness-and-plugin-packs-design.md) §16–§17、[2026-12-11-digital-twin-and-voice-coach-design.md](../superpowers/specs/2026-12-11-digital-twin-and-voice-coach-design.md) §6.6–§6.7；`server/app/platform/workspace/authored_store.py`、`server/app/api/v1/{devices.py,dreaming.py,twin.py}`、`server/app/ai/memory/long_term/dreaming.py`、`server/app/domains/learning/{dream_report.py,agent_md_sections.py}`、`packages/cli/interviewbuddy_cli/profile_sync.py`
- 决策者: Lueyu

## 背景

随通用 Harness 与数字分身（M1）演进，工作区配置、教练人设（`agent.md`）和用户自定义技能需要在「人用本地编辑器修改」和「Agent 在聊天中演化」之间共享单一事实源；与此同时，原有记忆系统（`ai/memory/long_term/consolidator.py`）仅在单轮对话结束时做轻量提取，缺少跨会话的去重合并、NLI 矛盾整理、考后薄弱点归纳与次日训练预备。两项能力同时面临三类风险：
1. **数据分层混杂**：把 API Key 写入配置文件、或者让用户/Dreaming 任务直接修改评测历史，都会破坏密钥隔离与评分公信力；
2. **文件热重载与并发覆盖**：用户用编辑器修改坏了 `agent.md` / `settings.yaml` 或 CLI 与 Web 并发修改时，不能让系统带病崩溃或静默丢改；
3. **Dreaming 算力失控**：如果在云端默认开启每晚批处理（每人百万 Token 预算），20 个活跃用户就能直接击穿全站 `¥40/日` 消费熔断。

## 决定

1. **严格划分三类数据层的事实源与写权限**：
   - **作者层（AuthoredStore，`server/app/platform/workspace/authored_store.py`）**：涵盖 `agent.md`、非密钥 `settings.yaml`、工作区 `skills/*.md` 与 `packs/<id>/*`。遵循**「服务器在哪就以哪为准」**：
     - **T1 云端**：`DbDocumentStore`（PG `authored_documents` 表）为事实源；本地 CLI 通过 `interviewbuddy profile pull / push`（经 `/api/v1/authored` 与 `/api/v1/authored/{doc_path:path}`）拉取编辑，携带 `base_version` 乐观并发检查（409 返回 diff 冲突）。
     - **T2 自托管**：`LocalFileStore` 以工作区 `profile/` 目录为事实源，读取时按 `mtime` 零依赖热加载，解析失败保留上一份合法缓存并发出告警事件。
     - **安全不变量**：`ensure_no_authored_secrets` 拒绝一切明文 API Key / PAT / PEM 私钥与可执行后缀；`agent.md` 固定「对内讲解风格」与「对外考场标尺」两区块（每区 ≤ 8 条、总 ≤ 600 字），位于会话前缀末尾、下一会话生效。
   - **密钥层**：永远只存于加密 DB（AES-GCM/Fernet `secret_storage.py`），绝不落入 `authored_documents` 或 YAML。
   - **证据层**：考试、作答、评分、`SkillState`、`CompetencySnapshot`、计费账本与审计日志永远留在 PG 且**不可由作者层或 Dreaming 改写**。
2. **记忆可导出可编辑 + 夜间 Memory Dreaming（5 阶段批处理）**：
   - 长期记忆仍以 PG `memory_items`（`halfvec(512)` HNSW 检索 + NLI 消解）为事实源，支持 `/api/v1/memory/export` 导出 Markdown 压缩包与 `/api/v1/memory/import-diff` 差异回流。
   - `server/app/ai/memory/long_term/dreaming.py`（及 `domains/learning/dream_report.py`、`api/v1/dreaming.py` `/api/v1/memory/dream-reports/latest` & `/api/v1/memory/dream/run`）在工作区**空闲 ≥ 2 小时且当日未运行**时执行 5 阶段离线整理：① 短记忆 TTL 清理、去重合并与 NLI 矛盾连边（写 `knowledge_links(relation="contradicts")`）；② 从当日会话/考试提炼薄弱点与 `RETEST` 提案；③ 预生成明日复测题与播客稿；④ 归纳沟通受阻信号并生成 `agent.md` 提案；⑤ 产出「梦境晨报」。
   - **门禁与成本护栏**：
     - 全部记忆写入受 `PolicyEngine` 与 `memory.edit_approval`（默认 `required` → 晨报内 `T2` 批量审批卡；该开关自身为 `T2` 且仅可在 Web UI 批准）约束；
     - `dreaming.nightly_token_budget` 默认 **1,000,000 tokens/人/晚**；
     - **`DEPLOYMENT_PROFILE=cloud` 下 `dreaming.enabled` 默认 `false` 且强制要求用户已配置自有 BYOK 密钥**（`BYOK_REQUIRED`），禁止消耗平台公共额度；`self_hosted` 下默认 `true`。

## 备选方案

| 方案 | 放弃理由 |
|---|---|
| 强制要求 T1 云端和本地电脑做双向实时文件同步 | 引入分布式文件冲突与离线合并灾难，与「T1 服务器为单一事实源」原则冲突 |
| 把记忆也彻底改为只读 Markdown 文件而不存 PG | 丧失 `pgvector` HNSW 毫秒级语义近邻召回与 NLI 冲突图谱检索能力 |
| Dreaming 在云端对免费额度用户默认全开 | 夜间长上下文整理极耗 Token，会瞬间击穿平台每日 ¥40 全站熔断线 |

## 后果

**收益**：
- **可审计、可人工版本控制的教练人格**：用户可以像维护 `CLAUDE.md` 一样用本地编辑器调整 `agent.md`，同时享受结构化 Schema 兜底与秘密扫描保护；
- **睡后自动整理而不越权**：Dreaming 把跨会话碎片与表达受阻模式沉淀为晨报提案，同时零触碰证据表、`1M` Token 硬顶与 BYOK 门槛保住了多租户成本安全（[`digital-twin-wave5-20261211.json`](../benchmarks/digital-twin-wave5-20261211.json) 实测 `dreaming_default_disabled_byok_guard=true`, `dreaming_budget_ceiling=1000000`）。

**代价与已知短板**：
- 在 T1 云端，本地改完 `profile/` 文件后需执行一次 `interviewbuddy profile push`（其中 `profile_doc` 进入 `T2` 审批，`skills/*`/`packs/*` 必须在 Web 聊天创作流审批），并非编辑保存即自动上云；
- 隐式沟通受阻识别依赖模型语义与 `_FRICTION_RE` 辅助信号并经夜间归纳，需要积累跨会话样本才显现效果，首日冷启动用户仍主要靠显式纠偏或 `/settings/twin` 手工编辑。

## 表述口径

> 我们把工作区可定制内容划分为**「作者层（`AuthoredStore`）、密钥层（加密 DB）、证据层（只读 PG）」**：T2 直接用 `LocalFileStore` 热加载 `profile/`，T1 以 `DbDocumentStore` 为事实源并允许 CLI 用 `base_version` 乐观并发 `pull/push`；Dreaming 作为空闲 ≥ 2 小时的离线批处理，带 `1M` Token/晚预算、云端默认关闭且强制 BYOK 守卫，产出全部走 `PolicyEngine` 审批卡，绝不改写任何评分证据。

## 复核触发条件

- 若未来需要支持多设备同时在线编辑同一工作区 `agent.md`，须升级并合并冲突解决 UX（Web 端三方合并视图）；
- 当积累足够多匿名用户的夜间 Dreaming 晨报采纳率数据后，可评估基于真实采纳率调整 `DEFAULT_IDLE_HOURS`（当前 2 小时）与批处理阶段顺序。
