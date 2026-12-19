# ADR-0023: SOTA 4-Layer Daily RSI Self-Improvement Flywheel

- **状态**: `ACCEPTED`
- **日期**: `2026-12-19`
- **关联**: `scripts/rsi/**`, `server/app/ai/rsi/flywheel_stages.py`, `server/app/ai/rsi/attribution.py`, `.github/workflows/daily-rsi-flywheel.yml`, `deploy/ops/register-daily-rsi-task.ps1`, `docs/adr/0005-accepted-evolution-activation-fuse.md`
- **决策者**: Lueyu / Overnight Engineering Campaign Phase 2

---

## 一、背景

此前 InterviewBuddy 的 RSI 链路虽已具备 Online Judge、Canary/Watchdog、Offline Gate 与双账本组件，但存在两个结构性短板：

1. **巨石脚本膨胀**：`scripts/rsi/rsi_cli.py` 演进为 2,443 行单体脚本，4 条信号轨道（Online Judge / Tool Reliability / System Error / User Feedback）各自维护独立分诊逻辑，且在真实 `/api/v1/ops/rsi/pull` 混合负载下存在重复摄入风险，难以做边界测试与持续演进。
2. **缺乏每日自动化驱动**：飞轮仅靠人工临时触发（最后一次实跑停留在 2026-12-09），缺少定时巡检、Watchdog 健康汇总、去重告警和前端四阶段态势遥测。

---

## 二、决定：四层每日自动化 RSI 飞轮架构

将 `scripts/rsi/` 重构为严格无环的四层包（每模块 `<= 550` 行、薄门面 `rsi_cli.py <= 250` 行），通过 GitHub Actions（`03:00 UTC+8`）与 Windows 任务计划实现每日自动闭环，并在 `GET /api/v1/ops/rsi/overview` 新增向后兼容的 `flywheel_stages` 四阶段遥测块。

### 业界 SOTA 对标

| 维度 | OpenAI Eval-Driven Flywheel | Anthropic Trace-to-Eval | InterviewBuddy 4-Layer Daily RSI |
| --- | --- | --- | --- |
| **信号摄入** | 生产样本采样 → 标注集沉淀 | 线上 Trace/Tool 失败归因 → Eval 切片 | **Layer 1 (`classifiers.py`, `signals.py`)**：统一脱敏 `SignalEnvelope`，按信号源去重并过滤噪声与预期策略拦截，防止系统错误/反馈被重复归入 AI 质量轨道 |
| **分诊与防抖** | 按影响面排序评测失败簇 | 按工具契约/推理循环分层归因 | **Layer 2 (`triage_tracks.py`, `triage.py`)**：统一 `TriageEngine`、域/指纹/反馈三维防抖冷却（Cooldown 含 `cooldown_until`）、双向已解决去重、日预算熔断（¥200/day） |
| **门禁防作弊** | 自动化 Eval + Holdout 防过拟合 | 确定性单测 + 真实模型轨迹验收 | **Layer 3 (`gates.py`)**：**双轨门禁**（Track A 红绿复现门禁 vs Track B 真模型 + SHA-256 盲测集 + 5-gram 防泄漏 + Pareto 多目标） |
| **放量与自愈** | 灰度对照实验 + 指标护栏 | 观测期健康检查 + 人工/自动回退 | **Layer 4 (`rollout.py` + `watchdog.py`)**：M5 Watchdog 统计对等（异构 Judge 约束、TTFT 三重门 + 辛普森悖论分桶防护、Token 比值与工作区多样性护栏、2 分钟自动回滚） |
| **治理边界** | 离线评测与线上配置隔离 | 高风险策略变更人工把关 | 严格保留 **Tier 3 熔断**（`evolution_activation_enabled=False`，ADR-0005），盲测未校验时阻断 Track B 立项 |

### 状态流转图

```mermaid
flowchart TD
    S1["Layer 1 · Unified Signal Ingestion (classifiers.py, signals.py)\nOnline Judge / Tool Reliability / System Error / User Feedback\n-> Canonical Redacted SignalEnvelope"]
    S2["Layer 2 · Unified Triage & Anti-Oscillation (triage_tracks.py, triage.py)\nNoise & Guard Filter + Cooldown Lock + Resolved Dedup + Daily Budget Fuse"]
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

### 包模块与严格无环层级（`scripts/rsi/`）

| 层级 | 模块 | 职责 |
| --- | --- | --- |
| Layer 0 | `client.py`, `ledger.py` | 零硬编码凭据发现（`RSI_OWNER_TOKEN`/`RSI_BASE_URL`/`RSI_WORKSPACE` 与本地 `.env`）、敏感键子串与正则脱敏、非回环明文 HTTP 拒绝发 Token、不可变 Git 账本与冷却计算 |
| Layer 1 | `classifiers.py`, `signals.py` | 确定性噪声/预期守卫分类、`is_ai_quality_bad_case` 轨道隔离、`SignalEnvelope` 规范化与旧版拉取包兼容合成 |
| Layer 2 | `triage_tracks.py`, `triage.py` | 4 轨分诊评估、`TriageEngine` 统一分诊与 Track A / Track B 队列分离、防抖冷却与日预算熔断 |
| Layer 3 | `gates.py` | Track A 红绿回归门禁（含显式子进程超时）、Track B 真模型盲测门禁委托、`promote_bad_cases` 5-gram 防泄漏（最小 5 字符覆盖中文短问句）与盲测集 SHA-256 校验（区分 `VERIFIED` / `MISSING_ON_RUNTIME` / `HASH_MISMATCH`） |
| Layer 4 | `rollout.py` | 灰度实验生命周期接口与 M5 Watchdog 统计对等健康评估（`PROMOTE / HOLD / ROLLBACK / COMPLETE_SOAK`，含 `FULL_100` 无对照组高错误率保护） |
| 编排与入口 | `autopilot.py`, `cli.py`, `rsi_cli.py` | 每日自动飞轮（输出脱敏 `.agent-runs/rsi/daily/<YYYY-MM-DD>.{md,json}` 与防注入 Markdown / GitHub Summary）、UTF-8 控制台流重配置、薄门面 `rsi_cli.py`（`<= 250L`）100% 兼容历史调用 |

### 核心治理不变量

1. **双轨发版策略（Dual-Track Ship Policy）**：Track A（系统错误 / 工具运行或契约缺陷 / 确定性 UI Bug）通过 `bugfix-gate` 且 CI 绿灯后可自动合入 `dev`；Track B（AI 质量优化）必须通过真模型 Dev + SHA-256 盲测 + 5-gram 防泄漏 + Pareto 门禁（`fast <= ¥15`、`full <= ¥50`、日上限 `¥200/day`）且经人工审批签字。
2. **纵深脱敏与防注入**：客户端拉取、分诊记录、日报 JSON、Markdown 表格与 GitHub Issue 均经过纵深密钥脱敏与 Markdown/HTML/`@mention` 转义；非回环 `http://` 严禁发送 Owner Token。
3. **盲测防火墙与 Tier 3 熔断**：盲测集未通过 SHA-256 校验时阻断 Track B 立项；`evolution_activation_enabled` 遵循 ADR-0005 保持熔断关闭。
4. **边界审计（`scripts/agent/nightly.py` vs `scripts/rsi/`）**：`nightly.py` 面向睡前产品发现与人工编号审批（账本 `.agent-runs/nightly.sqlite3`，由 `review_board.py` 与 `test_nightly.py` 消费）；`scripts/rsi/` 面向生产遥测闭环自进化（账本 `docs/rsi/ledger.jsonl` 与 PG `rsi_experiments`）。两者正交并存、互不替代。

---

## 三、备选方案

1. **方案 A（放弃）：在云端 ECS 进程内直接执行自动打补丁与离线评测**
   - 放弃理由：违背大陆 2vCPU/2GB ECS 资源边界与安全信任边界（禁止把仓库写权限、PAT、多轮 LLM 压测放进生产 2C2G 容器）。
2. **方案 B（放弃）：在 GitHub Actions 中直接全自动写代码并合并 Track B（Prompt/RAG/ReAct）变更**
   - 放弃理由：AI 质量变更存在盲测过拟合与语义漂移风险，且离线真模型评测产生真实 API 费用；必须保留人工复核与预算上限，只对确定性红绿单测可证伪的 Track A 放行自动合入。
3. **方案 C（放弃）：保留 2,443 行单体 `rsi_cli.py` 仅在其尾部追加 `autopilot`**
   - 放弃理由：已远超项目 550 行受管模块上限，无法做分层无环边界校验与单元测试隔离。

---

## 四、后果（收益、负面代价与已知短板）

- **正面收益**：
  - 飞轮由“人工临时跑”升级为“每日 `03:00 UTC+8` 自动拉取、清洗、分诊、巡检 Watchdog 并更新唯一去重 Issue”，彻底消除空转与刷屏。
  - 四层无环包结构与 `test_rsi_package_boundaries.py` 保障长期可维护性；后端 `flywheel_stages` 通过单次 7d 聚合查询为 2C2G ECS 减半查询开销。
- **负面代价与已知短板**：
  - **每日 Autopilot 仅负责诊断与队列沉淀，不自动在 CI 中改码提 PR**：实际改码与真模型门禁仍需在有模型密钥与开发环境的本地/受控 Agent 会话中执行。
  - **生产 ECS 运行时默认不打包盲测题面**：ECS `/ops/rsi/overview` 的 `stage3_gates.blind_holdout` 在纯运行包环境会诚实标记 `MISSING_ON_RUNTIME`（而非假报 `VERIFIED`），Track B 门禁与盲测校验需在完整仓库环境中执行。
  - **GitHub Actions 未配置 `RSI_OWNER_TOKEN`/`RSI_BASE_URL` 时静默跳过（`SKIPPED_UNCONFIGURED`，exit 0）**：避免公开仓/Fork 报红，但运维侧需主动配置 Secrets 才真正激活线上每日巡检。

---

## 五、表述口径（面向复盘 / 社招面试）

> 「我们没有做脱离评测的黑盒“全自动改 Prompt”，而是按 OpenAI Eval-Driven Flywheel / Anthropic Trace-to-Eval 的思路，把自进化拆成**四层闭环 + 双轨发版**：Layer 1 统一脱敏摄入 4 路线上信号并防止错误/反馈污染 AI 质量轨道；Layer 2 用域/指纹/反馈三维冷却与 ¥200 日预算防抖；Layer 3 把确定性工程 Bug（Track A 红绿单测可证伪）与 AI 质量改动（Track B 真模型 + SHA-256 盲测集 + 5-gram 防泄漏 + 人工签字）解耦；Layer 4 用异构 Judge、TTFT 辛普森悖论分桶校验和 2 分钟 Watchdog 守住线上回滚底线。」

---

## 六、复核触发条件

满足以下任一条件时必须复核或新建 ADR 取代本文：
1. 生产引入多区域/多实例部署，单份 Git `docs/rsi/ledger.jsonl` 无法满足并发写入与审计一致性；
2. 决定将 Track A 确定性修复的补丁生成也接入受控云端 Runner（需同步评估代码权限、沙箱隔离与成本配额）；
3. 决定解除 ADR-0005 Tier 3 `evolution_activation_enabled` 熔断限制。
