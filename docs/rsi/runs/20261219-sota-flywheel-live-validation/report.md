# RSI 优化与实网验证报告 · 20261219-sota-flywheel-live-validation（prompt · DISCARDED + 四层飞轮实网验真）

## 一、改了哪些东西
- **改动层级**：
  - **AI 质量候选（`prompt` 域，`tier1_config`）**：实验性收紧 `LIVE_EXAM_SYSTEM_PROMPT` 的 `fill_blank` 规则与示例后未通过真模型 Pareto 门禁（裁决 **`DISCARD`**），**已全量回滚 `server/app/domains/assessment/exams/schemas.py`**，业务 Prompt 保持零投机改动。
  - **飞轮底座实网缺陷修复（4 项真实端到端暴露的工程 bug）**：在真实 ECS `autopilot` 与真模型 `rsi_cli.py gate` 全链路演练中捕获并修复 4 项单测未覆盖的阻断/隐患缺陷。
- **分支 / PR**：`feat/overnight-rsi-live-validation`（基于 `origin/dev@f4226ce8`，仅本地提交未推未开 PR）
- **改动文件与 Diff 要点**：
  - [scripts/rsi/gates.py](../../../../scripts/rsi/gates.py) & [scripts/rsi/cli.py](../../../../scripts/rsi/cli.py)：新增 `extract_gate_passthrough` 并在 `run_track_b_ai_quality_gate` 剥离前导 `--`，修复 Python 3.12 下 `rsi_cli.py gate --baseline ...` 报 `unrecognized arguments` 且 `gate -- --baseline ...` 透传多余 `--` 导致 `rsi_gate.py` 必败的问题（保持 `cli.py <= 550` 行与四层无环 DAG）。
  - [server/acceptance/rsi_gate.py](../../../../server/acceptance/rsi_gate.py)：新增严格 Fail-Closed 校验器 `_sanitize_blind_summary`（在 `main()` 与 `evaluate_pareto_gate()` 双入口强校验 `manifest_verified is True` 与磁盘 `manifest.sha256`、非布尔有限数值、总题数与盲测集对齐、拒绝 `blind_budget_aborted`/空 `blind_cases`/`NaN`/`Infinity` 及不可信 `candidate.metric_ci` 膨胀）、新增 `_read_text_auto_encoding` 自动识别 Windows PowerShell UTF-16LE/BE `--prompt-diff-file` 防止 NUL 字节绕过 5-gram 防泄漏检测。
  - [scripts/rsi/client.py](../../../../scripts/rsi/client.py)：将 `tokens_used` 与 `session_tokens_total` 加入 `_SAFE_TOKEN_METRIC_KEYS`，避免整数 Token 计数指标在账本落盘时被误脱敏为 `"[REDACTED]"`。
  - [scripts/rsi/classifiers.py](../../../../scripts/rsi/classifiers.py) & [scripts/rsi/signals.py](../../../../scripts/rsi/signals.py)：新增严格十六进制短 SHA 前缀匹配 `release_sha_matches`（仅允许 7–40 位合法十六进制 Git SHA 前缀匹配，非十六进制标签仅精确匹配），防止线上 ECS `RELEASE_META.json`（8 位 `4bc155bd`）与数据库历史记录（7 位短 SHA）长度不一致时误杀当前版本真 Bug 为 `STALE_RELEASE`。
  - [server/tests/test_rsi_m4_gate_and_cli.py](../../../../server/tests/test_rsi_m4_gate_and_cli.py) & [scripts/rsi/tests/test_unified_triage_and_autopilot.py](../../../../scripts/rsi/tests/test_unified_triage_and_autopilot.py)：为 `rsi_gate.main` 单测隔离 `--spend-log`（根治每次跑 `pytest` 向真实 `.agent-runs/rsi/gate_spend.jsonl` 写入虚假 `¥1.35` 消费记录的污染），并补充 `rsi_cli.py gate` 透传、防火墙 `blind_summary` 强校验、防伪造篡改拒绝与 7/8 位 SHA 前缀匹配的回归单测。
  - [docs/rsi/ledger.jsonl](../../ledger.jsonl)：诚实追加本次 `DISCARDED` 记录（`prompt` 域仅 1 次 `DISCARDED`，未触发冷却锁定）。
- **沉淀的回归用例**：复用并实网验真 `server/acceptance/rsi_regression/dev/cases.jsonl`（3 题）+ 2 题跨主题反事实 `fill_blank` 泛化探针（`vLLM PagedAttention & Prefix KV-Cache`、`Agent ReAct Tool-Calling Budget & Guardrails`）+ SHA-256 锁定盲测集（全程经 `run_blind_cases_with_budget` 隔离执行，零题面读取/输出）。

---

## 二、具体优化思路是什么

### 1. 真实生产 ECS 每日飞轮巡检结果（`autopilot --mode daily --days 14`）
在隔离 worktree 内自动读取 gitignored 主仓配置直连真实 ECS，退出码 `0`，零 Crash，零密钥/IP/PII 泄露（对 `.json`、`.md` 及 UTF-16LE 标准输出逐项正则与密钥原值交叉审计均为 `0` 命中）：
- **生产版本与兼容态**：ECS 当前运行 `4bc155bd`（PR #384 尚未发版到 ECS），新版四层客户端全量兼容现有 `/api/v1/ops/rsi/pull` 契约，状态 `ACTIONABLE_CANDIDATES_FOUND`，`blind_holdout.verified = true`（SHA-256 `5d3b1387...f04e` 校验通过），`Watchdog = IDLE`（活跃实验 `0` / 越线 `0`）。
- **Layer 1 信号摄入**：总信号 `95` → 有效 `30` / 过滤噪声 `65`（`online_judge=19`、`system_error=50` 中 49 条旧版过滤、`tool_reliability=15` 均属旧版、`user_feedback=11` 中 1 条 `DISMISSED` 已过滤）。
- **Layer 2 暴露的真实线上未修问题（留作后续独立单变量 PR 处理，不在本轮混改）**：
  1. **【P0 可观测根因】Online Judge 快照饥饿（4 处 `enqueue_rsi_eval_job` 调用点均仍存在于 `origin/dev@f4226ce8`）**：
     - `exam_generation`（`server/app/domains/assessment/live_tasks/persistence.py:357-370`）：仅上报元数据（题数/finish_reasons），未含题干、选项、答案与评分细则 → 线上 3/3 次全部被 `qwen4-max` 判 `1.67/5`（`format_broken`/`weak_rubric`）。
     - `exam_scoring`（`server/app/domains/assessment/worker/executor.py:422-444`）：仅上报分值与 `verdict`，未含题干、考生作答与证据引用 → 线上 2/2 次被判 `2.0–2.5/5`（`missing_evidence_quote`）。
     - `voice_report`（`server/app/domains/study/voice_mock_report.py:486-490`）：仅上报 `summary[:600]` 与轮数，无对话原话/代码证据 → 线上 1/1 次被判 `1.7/5`。
     - `study_chat`（`server/app/domains/study/chat/service.py:162-194`）：仅传 `source_labels` 而不传证据摘录、工具返回摘要与 `device_status`，导致 `msg:2804`/`2761`/`2759` 等读取工具或尾注状态的回复出现大量误报 `hallucination`（同时 `msg:2792` 仍存在真实工具重复循环与未证实数据拼接）。
  2. **未关闭的真实用户反馈（2026-12-16，DB `status=NEW`）**：
     - `fb:snap:13`（`/twin`）：点击 RAG 领域「开始测评」跳转到严肃测评选题型后，生成试卷未按 RAG 领域收敛。
     - `fb:snap:14`（`/library/notes`）：导入面经时后台任务不显示进行中，完成后点击结果链接跳转到旧的 AI 组卷。
     - 另有 `fb:msg:764` / `fb:msg:2731` / `fb:msg:1986` / `fb:msg:596` / `fb:msg:66` 等历史 `NEW` 反馈待逐项核销；同时观察到 `global_feedback` 中明确的功能缺陷（如 `fb:snap:13`/`14`）因未命中窄关键词集被分诊至 Track B，后续可优化分类词表。
  3. **Track A 历史遗留项**：`err:6bf08f80e30a9f49`（`podcast/PODCAST_SCRIPT_FAILED`, 4x, `last_seen=2026-12-10T01:10Z`）因 `release_shas=[]` 被标记 `seen_on_current_release=true` 而浮出（此前 `2026-12-09` 已通过 `fp=706af3d23cf0c8a3` 修复并上线，需确认 `2026-12-10` 是否为发版前残留或其他触发路径）。

### 2. 真模型双盲门禁实测与 `fill_blank` 单变量假设定位
- 使用真实线上同款组合（被测模型 `deepseek-v4-flash` `thinking="disabled"` + 跨家族异构裁判 `qwen4-max`，`same_family_judge=false`，真实 HTTPS `execute_transport_call`，零 `selftest`/零 `synthetic_transport`）对 `dev/cases.jsonl` + 2 题跨领域反事实 `fill_blank` + SHA-256 锁定盲测集运行生产级基线测评：
  - `study_chat` 2 题全部高分通过（`dev-react-budget-001=3.7`、`dev-rag-abstain-001=4.7`，`study_chat_judge_norm=0.84`）。
  - **但 `fill_blank` 出题 3/3 全部低于 3.5 及格线（通过率 `0/3 = 0%`，均分 `3.00/5`，`fill_blank_judge_norm=0.6000`）**：`qwen4-max` 指出真实生成缺陷包括题干相邻泄漏答案（`执行 {{blank_1}} 去重`）、语境量词与参数名错配（`保留 {{blank_2}} 个` 却要求填 `top_k`）以及 `rubric_points` 未逐空绑定判分标准。
- **尝试的单变量改动（Attempt 1）**：仅修改 `server/app/domains/assessment/exams/schemas.py` 中 `LIVE_EXAM_SYSTEM_PROMPT` 第 3 条 `fill_blank` 约束与 `LIVE_EXAM_FORMAT_EXAMPLES["fill_blank"]`，显式要求零邻接泄漏、语法一致与逐空 Rubric。
- **反直觉实测结果与果断止损**：加长英文规则与详细 Rubric 示例后，反而在 `deepseek-v4-flash`（关闭思维链）上使 `fill_blank_judge_norm` 从 `0.6000` 跌至 `0.5553`（`-0.0447`），且输入/输出 token 同步膨胀 `+21.9%` 导致单回合成本比值飙升至 **`1.312x`（击穿 `1.15x` 红线）**。严格遵守反投机纪律，接受门禁 **`DISCARD`** 裁决并立即回滚 `schemas.py`；后续针对 `exam_generation` 应优先保留思考链/升级强模型或改用结构化后检校验，而非靠堆叠长 Prompt 规则。

---

## 三、为什么觉得有效
1. **飞轮端到端实证闭环（含 4 项底座修复的因果验证）**：
   - 本次实网验证在 `scripts/rsi/cli.py`、`server/acceptance/rsi_gate.py`、`scripts/rsi/classifiers.py` 和单测隔离中捕获并根治了 4 处仅靠合成单测无法暴露的真实断层（Python 3.12 `gate` 子命令不可调用、防火墙 `blind_summary` 在 CLI 入口丢失、7/8 位 SHA 前缀失配、`pytest` 污染真实 `gate_spend.jsonl`）。
   - 修复后，`python scripts/rsi/rsi_cli.py gate --baseline ... --candidate ... --tier fast --prompt-diff-file ... --pytest-targets ...` 原样跑通，准确拦截了质量退化且成本超标的候选改动，证明四层飞轮的**防假门禁、盲测防火墙、防泄漏屏障与预算账本**均处于真实可用状态。
2. **真模型离线门禁实证（`real_llm_only=true`，`deepseek-v4-flash` + 异构裁判 `qwen4-max`）**：
   - **主指标（`fill_blank_judge_norm`）**：Baseline `0.6000`（3 题均分 `3.00/5`）→ Candidate `0.5553`（均分 `2.78/5`，**Δ `-0.0447`**，未达 `+0.01` 门槛）
   - **Dev 回归集（`dev/cases.jsonl`）**：Baseline `2/3` → Candidate `2/3`（`dev_regression_failed:2/3`）；`study_chat_judge_norm` `0.8400 → 0.8600`（`+0.02`，无退化）
   - **延迟与成本护栏**：P95 延迟 `20,868 ms → 22,413 ms`（`p95_latency_ratio = 1.074x ≤ 1.15x`）；单回合成本 `¥0.006865 → ¥0.009009`（**`cost_per_turn_ratio = 1.3123x > 1.15x` 越线拦截**）
   - **Blind 盲测集（`manifest_verified=true`，零题面泄露）**：Baseline `pass_rate = 0.6667`（`2/3`，均分 `3.6333`）→ Candidate `pass_rate = 0.6667`（`2/3`，均分 `3.7333`，`blind_pass_rate_delta = 0.0`）；UTF-16LE 正确解码后 5-gram 单向防泄漏检测 `leaked = false`、`max_overlap = 0.1369`（阈值 `0.35`，扫描 `3` 题）
   - **真实调用与费用回执（零降级 `degraded=0`，`http_errors=0`）**：
     - 正式配对 A/B（Baseline + Candidate）：`32` 次真实 HTTPS 调用（`deepseek-v4-flash` 16 次 + `qwen4-max` 16 次），总 Token `48,983`（Baseline `22,071` / Candidate `26,912`），实花 **`¥0.1270`**（Baseline `¥0.0549` + Candidate `¥0.0721`）
     - 本轮全过程累计（含首轮 12 次基线探针 + 2 次单题复现 + 32 次配对 A/B）：**`46` 次真实 LLM 调用**、**`68,723` tokens**、实花 **`¥0.1805`**（仅占 `--tier fast` ¥15 上限的 1.2%、UTC+8 ¥200 日预算的 0.09%）；`gate_spend.jsonl` 准确记账 Candidate 门禁费 `¥0.0721`，复跑 `autopilot` 报告正确显示 `¥0.07 / ¥200.00`。
   - **门禁裁决与测试验证**：`rsi_cli.py gate --tier fast` 返回退出码 `2`、裁决 **`DISCARD`**（诚实拒绝劣质候选）；`pytest scripts/rsi/tests server/tests/test_rsi_m4_gate_and_cli.py server/tests/test_architecture_boundaries.py` **`34 passed`**（`gate_spend.jsonl` 零测试污染）。
3. **预期线上收益与后续跟进建议**：
   - 本分支仅合入 4 项经过 Red→Green 验证的 RSI 飞轮基础设施修复与诚实 `DISCARDED` 验证报告，**零业务链路行为变更**，无线上回归风险（回滚仅需 `git revert` 该单一提交）。
   - **下一步最高 ROI 优先级队列**（均来自本次真实 ECS 巡检证据）：
     1. **Track A 专项 PR**：补齐 `exam_generation` / `exam_scoring` / `voice_report` / `study_chat` 4 处 `enqueue_rsi_eval_job` 快照证据字段，消除 100% 非对话线上裁判假阴性；
     2. **Track A 用户反馈 PR**：按单变量分别修复 `fb:snap:13`（`/twin` → RAG 严肃测评未带领域过滤）与 `fb:snap:14`（`/library/notes` 导入任务进度/跳转链接错位）；
     3. **Track B `prompt`/`exam_generation` 优化**：在保留思考预算或强模型路由的前提下重新验证 `fill_blank` 质量提升，避免仅靠在 `flash` 无思考模式堆叠长 Prompt。
