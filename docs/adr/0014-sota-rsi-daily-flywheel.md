# ADR-0014: SOTA 4-Layer Daily RSI Self-Improvement Flywheel

- **Status**: Accepted
- **Date**: 2026-12-19
- **Supersedes / Extends**: `docs/adr/0005-accepted-evolution-activation-fuse.md` (strictly preserves Tier 3 fuse)

---

## 一、背景与动机

此前 InterviewBuddy 的 RSI 链路虽然已经具备 Online Judge、Canary/Watchdog、Offline Gate 和双账本等核心部件，但存在两个结构性短板：

1. **巨石脚本膨胀**：`scripts/rsi/rsi_cli.py` 演进为 2,443 行单体脚本，4 条信号轨道（Online Judge / Tool Reliability / System Error / User Feedback）各自维护独立分诊逻辑，难以测试与演进。
2. **缺乏每日自动化驱动**：飞轮仅依赖人工临时触发（最后一次运行停留在 2026-12-09），无法每日自动完成线上遥测拉取、噪声清洗、Watchdog 巡检与待修队列沉淀。

本 ADR 定义面向生产的 **SOTA 四层每日自动化 RSI 飞轮（4-Layer Daily Self-Improvement Flywheel）**，将单体脚本重构为分层包 `scripts/rsi/`（每模块严格 `<= 550` 行），并通过 GitHub Actions 每日定时调度（`03:00 UTC+8`）与 Windows 任务计划脚本实现稳定日更。

---

## 二、业界 SOTA 对标

| 维度 | OpenAI Eval-Driven Flywheel | Anthropic Trace-to-Eval | InterviewBuddy 4-Layer Daily RSI |
| --- | --- | --- | --- |
| **信号摄入** | 生产样本采样 → 标注集沉淀 | 线上 Trace/Tool 失败归因 → Eval 切片 | **Layer 1 (`signals.py`)**：统一脱敏 `SignalEnvelope`，聚合 4 路信号并过滤噪声与预期策略拦截 |
| **分诊与防抖** | 按影响面排序评测失败簇 | 按工具契约/推理循环分层归因 | **Layer 2 (`triage.py`)**：统一 `TriageEngine`、域/指纹/反馈三维防抖冷却（Cooldown）、双向已解决去重、日预算熔断（¥200/day） |
| **门禁防作弊** | 自动化 Eval + Holdout 防过拟合 | 确定性单测 + 真实模型轨迹验收 | **Layer 3 (`gates.py`)**：**双轨门禁**（Track A 红绿复现门禁 vs Track B 真模型 + SHA-256 盲测集 + 5-gram 防泄漏 + Pareto 多目标） |
| **放量与自愈** | 灰度对照实验 + 指标护栏 | 观测期健康检查 + 人工/自动回退 | **Layer 4 (`rollout.py` + `watchdog.py`)**：异构 Judge 约束、TTFT 三重门 + 辛普森悖论分层防护、2 分钟 Watchdog 自动回滚 |
| **治理边界** | 离线评测与线上配置隔离 | 高风险策略变更人工把关 | 保留 **Tier 3 熔断**（`evolution_activation_enabled=False`，ADR-0005），严禁绕过盲测防火墙 |

---

## 三、四层飞轮架构与状态流转

```mermaid
flowchart TD
    S1["Layer 1 · Unified Signal Ingestion (signals.py)\nOnline Judge / Tool Reliability / System Error / User Feedback\n-> Canonical Redacted SignalEnvelope"]
    S2["Layer 2 · Unified Triage & Anti-Oscillation (triage.py)\nNoise & Guard Filter + Cooldown Lock + Resolved Dedup + Daily Budget Fuse"]
    TA["Track A · Deterministic Bugfix\nSystem 5xx / Tool Runtime / Tool Contract / Deterministic UI Bug"]
    TB["Track B · AI Quality Proposal\nPrompt / RAG / ReAct / Routing / Scoring / Model Drift"]
    G1["Layer 3A · Bugfix Gate (gates.py)\nRed -> Green Repro + Regression + Web Typecheck/Test"]
    G2["Layer 3B · Real-LLM Holdout Gate (rsi_gate.py)\nreal_llm_only + SHA-256 Blind Holdout + 5-gram Anti-Leakage + Pareto"]
    M1["CI Green -> Auto-Merge to dev"]
    M2["Human Review & Sign-Off -> Merge to dev"]
    L4["Layer 4 · Progressive Rollout & Watchdog (rollout.py / watchdog.py)\nTier 1: DEV_ONLY -> CANARY_10 -> CANARY_30 -> FULL_100 -> COMPLETED\nTier 2: 24h SOAK -> COMPLETED"]
    RB["Auto-Rollback + Domain/Fingerprint COOLDOWN"]
    LD["Dual Ledger\nGit: docs/rsi/ledger.jsonl | DB: rsi_experiments"]

    S1 --> S2
    S2 --> TA
    S2 --> TB
    TA --> G1
    TB --> G2
    G1 -- "KEEP" --> M1
    G2 -- "KEEP" --> M2
    M1 --> L4
    M2 --> L4
    L4 -- "Guardrail Breach" --> RB
    L4 -- "Healthy / Soak Done" --> LD
    RB --> LD
    LD -. "Next Daily Cycle (03:00 UTC+8)" .-> S2
```

### 包模块边界（`scripts/rsi/`）

| 层级 | 模块 | 职责 |
| --- | --- | --- |
| Layer 0 | `client.py`, `ledger.py` | 零硬编码凭据发现（支持 `RSI_OWNER_TOKEN`/`RSI_BASE_URL` 与本地 `.env`）、敏感信息脱敏、安全 HTTP、不可变 Git 账本与冷却计算 |
| Layer 1 | `signals.py` | `SignalEnvelope` 规范化、4 源信号聚合去重与旧版拉取包兼容合成 |
| Layer 2 | `classifiers.py`, `triage_tracks.py`, `triage.py` | 确定性噪声/预期守卫分类、`TriageEngine` 统一 4 轨分诊与 Track A/B 队列分离 |
| Layer 3 | `gates.py` | Track A 红绿回归门禁、Track B 真模型盲测门禁委托、`promote_bad_cases` 5-gram 防泄漏与盲测集 SHA-256 校验 |
| Layer 4 | `rollout.py` | 灰度实验生命周期接口与确定性 `PROMOTE / HOLD / ROLLBACK / COMPLETE_SOAK` 建议 |
| 编排与入口 | `autopilot.py`, `cli.py`, `rsi_cli.py` | 每日自动飞轮（输出 `.agent-runs/rsi/daily/<YYYY-MM-DD>.{md,json}` 与 GitHub Summary）、薄门面 `rsi_cli.py`（`<= 250L`）100% 兼容历史调用 |

---

## 四、核心治理不变量

1. **双轨发版策略（Dual-Track Ship Policy）**：
   - **Track A（确定性工程修复）**：系统错误 `REAL_BUG_CANDIDATE`、工具运行时 Bug `TOOL_RUNTIME_BUG`、确定性工具参数契约摩擦 `TOOL_CONTRACT_FRICTION` 与确定性 UI/API 缺陷，通过 `bugfix-gate`（明确红→绿复现 + 回归测试 + 前端 `typecheck/test`）且 GitHub CI 100% 绿灯后，允许自动合入 `dev`。
   - **Track B（AI 质量优化提案）**：`prompt / react / rag / routing / workflow / scoring`、模型漂移 `TOOL_MODEL_DRIFT` 与 ReAct 循环预算优化，必须通过 `real_llm_only=true` 的 Dev + SHA-256 锁定盲测集 + Pareto 门禁（`fast <= ¥15`、`full <= ¥50`、日上限 `¥200/day`），且默认必须经人工审批签字后方可合入。
2. **盲测防火墙与防泄漏（Blind Holdout Firewall & Anti-Leakage）**：
   - `server/acceptance/rsi_regression/blind/cases.jsonl` 由 `manifest.sha256`（LF 标准化 SHA-256）锁定；优化 Agent 严禁读取题面，仅消费聚合 `blind_summary` 与完整性状态。
   - `promote_bad_cases` 与 `rsi_gate.py` 均执行单向 5-gram 重叠检测，拦截向 Dev 集或 Prompt 泄露盲测题面。
3. **防抖冷却机制（Anti-Oscillation Cooldown）**：
   - 任意 `target_domain`、`error_fingerprint` 或 `feedback_key` 若最近一次记录为 `ROLLED_BACK`，或连续 2 次为 `DISCARDED`，立即进入 `COOLDOWN` 锁定，`TriageEngine` 自动跳过直至人工复盘解除。
4. **Tier 3 熔断保持关闭**：
   - 遵循 ADR-0005，`evolution_activation_enabled` 保持熔断关闭，绝不自动篡改用户学习策略。
5. **Watchdog 统计严谨性**：
   - 异构 Judge 才可触发自动回滚（同家族 Judge 仅作 Advisory Warning）；TTFT 回滚需满足绝对值 `>1500ms`、比值 `>1.40x`、样本 `>=30` 与上下文长度分桶一致（辛普森悖论防护）。

---

## 五、每日自动化调度与后端遥测对齐

1. **GitHub Actions（`.github/workflows/daily-rsi-flywheel.yml`）**：
   - 每日 `19:00 UTC`（北京时间 `03:00`）自动执行 `python scripts/rsi/rsi_cli.py autopilot --mode daily-digest --days 7 --fail-on-watchdog-breach`，支持 `workflow_dispatch` 手动触发（`daily-digest` / `dry-run`）。
   - 未配置 `RSI_OWNER_TOKEN` / `RSI_BASE_URL` 时优雅输出 `SKIPPED_UNCONFIGURED` 与配置指引（退出码 `0`，零异常噪音）。
   - 当发现 Track A/B 可执行候选或 Watchdog 越线时，幂等更新/创建唯一带 `<!-- interviewbuddy-rsi-daily-triage -->` 标记的 `rsi-daily-triage` Issue，绝不重复刷屏。
2. **Windows / ECS 本地定时任务（`deploy/ops/register-daily-rsi-task.ps1`）**：
   - 一条命令注册每日 03:00 计划任务（支持 `-DryRun` / `-Unregister`），命令行零明文密钥。
3. **后端四阶段遥测接口（`GET /api/v1/ops/rsi/overview`）**：
   - 新增向后兼容的 `flywheel_stages` 字段（`stage1_signals` / `stage2_triage` / `stage3_gates` / `stage4_rollout`），供前端 `RsiLabTab` 直观展示四层飞轮实时态势。

---

## 六、边界审计：`scripts/agent/nightly.py` vs `scripts/rsi/`

审计确认 `scripts/agent/nightly.py` 仍在被 `docs/agent/nightly.md`、`docs/agent/workflow.md`、`scripts/agent/review_board.py` 与 `scripts/agent/tests/test_nightly.py` 活跃引用，但两者职责正交、互不替代：

- **`scripts/agent/nightly.py`（产品发现/人工审批账本）**：面向“睡前研究新功能机会 → 编号审批 → 本地工作树交付”流程，账本位于 `.agent-runs/nightly.sqlite3`，不依赖生产遥测。
- **`scripts/rsi/`（生产遥测闭环 RSI 飞轮）**：面向“线上真实 Bad Case / 错误簇 / 工具失败 / 用户反馈 → 防抖分诊 → 双轨防作弊门禁 → 灰度与 Watchdog 自愈”，账本位于 `docs/rsi/ledger.jsonl` 与 PostgreSQL `rsi_experiments`。

因此保留 `scripts/agent/nightly.py` 及其测试原封不动，并在此明确边界，避免后续重复造轮子或职责混淆。
