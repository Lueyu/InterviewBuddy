---
name: rsi-flywheel
description: Run one disciplined InterviewBuddy Agent Recursive Self-Improvement (RSI) optimization cycle—or a serial multi-domain batch queue—using redacted ECS/local telemetry, cooldown-aware triage, isolated Git branch patches, anti-fake real-LLM offline gates, dual-ledger tracking, mandatory human-readable Chinese optimization reports, and natural-tone publishing to Lueyu's personal site (/evolution). Trigger when the user asks to run an RSI cycle, optimize all failing metrics in order, triage bad cases, evolve prompts/RAG/ReAct/routing safely, or publish RSI changes to the personal webpage.
---

# InterviewBuddy Agent RSI Flywheel SOP (4-Layer Daily Architecture · ADR-0023)

The RSI CLI is modularized under `scripts/rsi/` across 4 layers (with `scripts/rsi/rsi_cli.py` kept as the thin entrypoint facade):
- **Layer 1 (`classifiers.py`, `signals.py`)**: Deterministic noise/guard classifiers & canonical redacted `SignalEnvelope` across `online_judge`, `tool_reliability`, `system_error`, and `user_feedback`.
- **Layer 2 (`triage_tracks.py`, `triage.py`)**: Unified `TriageEngine` (`triage-all`) with anti-oscillation cooldowns, bidirectional resolved dedup, and Dual-Track separation (**Track A**: deterministic bugfix eligible for CI auto-merge vs **Track B**: AI quality requiring real-LLM holdout + human sign-off).
- **Layer 3 (`gates.py`)**: Track A `bugfix-gate` (Red→Green + regression + web checks) and Track B real-LLM Dev + SHA-256 Blind Holdout + 5-gram anti-leakage + Pareto gate.
- **Layer 4 (`rollout.py`) + Daily Autopilot (`autopilot.py`)**: Progressive Canary/Soak health evaluation (`rollout-check`) and automated daily diagnostic flywheel (`autopilot`, scheduled via `.github/workflows/daily-rsi-flywheel.yml` at 03:00 UTC+8 and optionally `deploy/ops/register-daily-rsi-task.ps1`).

### Quick Daily Autopilot & Unified Triage
```powershell
python scripts/rsi/rsi_cli.py autopilot --mode daily --days 7 --fail-on-watchdog-breach
python scripts/rsi/rsi_cli.py autopilot --input .agent-runs/rsi/pulls/<latest>.json --dry-run
python scripts/rsi/rsi_cli.py triage-all --input .agent-runs/rsi/pulls/<latest>.json
python scripts/rsi/rsi_cli.py rollout-check --input .agent-runs/rsi/pulls/<latest>.json
```

## Hard Guardrails (NEVER Violate)
1. **Single-variable hypothesis per branch**: Only mutate ONE domain (`prompt`, `react`, `rag`, `routing`, `workflow`, `scoring`, `bugfix` — 1 error fingerprint per PR, or `feedback` — 1 cohesive user suggestion/feedback item per PR) per branch/PR so attribution stays clean. In batch mode, run distinct domains/items **serially on separate branches from `origin/dev`** — never mix unrelated domains into one PR.
2. **Tier 3 remains fused off**: NEVER enable `evolution_activation_enabled` or mutate `evolution.py` user study strategy (see `docs/adr/0005-accepted-evolution-activation-fuse.md`).
3. **Cooldown & incremental-resolution lock**: NEVER pick a domain whose last run in `docs/rsi/ledger.jsonl` was `ROLLED_BACK` or whose last 2 consecutive runs were `DISCARDED` (and in `bugfix` / `feedback` tracks, enforce the same cooldown lock per `error_fingerprint` / `feedback_key`, AND NEVER re-fix any feedback item already marked `RESOLVED`/`PROMOTED`/`DISMISSED` in DB or `KEEP` in `docs/rsi/ledger.jsonl`), unless the user explicitly overrides with a written root-cause analysis.
4. **Anti-fake offline gate**:
   - **AI quality domains (`prompt`, `react`, `rag`, `routing`, `workflow`, `scoring`)**: NEVER mark a cycle `KEEP` using `selftest`, `synthetic_transport=True`, or `llm_calls=0`. Only real LLM evaluations passing `server/acceptance/rsi_gate.py` within the two-tier spend cap (`--tier fast` ≤ ¥15 / `--tier full` ≤ ¥50) and UTC+8 daily cap (`≤ ¥200/day`) are eligible.
   - **Deterministic engineering bugfix domain (`bugfix`)**: Use `python scripts/rsi/rsi_cli.py bugfix-gate` (`interviewbuddy.rsi_bugfix_gate_result.v1`), which mandates a verified **Red → Green** reproduction test (failing BEFORE patch with `exit_code != 0` and `tests_run >= 1`, passing AFTER patch), a passing regression suite, and frontend `typecheck` + `npm test` whenever `web/` changes.
5. **Blind holdout firewall & anti-leakage**: NEVER open, read, or quote `server/acceptance/rsi_regression/blind/cases.jsonl` when diagnosing or editing code. Only consume aggregate `blind_summary` numbers from `rsi_gate.py`, and pass `--prompt-diff-file` on prompt edits so one-way n-gram anti-leakage runs automatically.
6. **Merge & deploy gate**: Work strictly on an isolated `rsi/<run-id>-<domain>` branch. By default for AI-quality runs, NEVER merge to `dev`, push unapproved releases, or deploy to ECS without explicit human confirmation. **Owner-Authorized Autonomous Exceptions**:
   - **Pre-Launch AI Batch Mode**: while InterviewBuddy is not publicly launched AND the owner explicitly authorizes unattended continuous runs in the current session, the agent may auto-merge `KEEP` PRs serially into `dev`, promote `dev → master`, and deploy to ECS guarded by Watchdog.
   - **Mode C (`bugfix` Track — Owner-Approved End-to-End Ship Policy)**: Once a genuine Message Center / system error bugfix passes `bugfix-gate` (`verdict == "KEEP"`), commits the mandatory 3-part Chinese report & `docs/rsi/ledger.jsonl` entry (with `error_fingerprint`), and passes GitHub CI checks 100%, auto-merge the PR into `dev`, register `release/owner-tested-dev` for the final `dev` SHA, promote `dev → master`, and deploy to ECS via the `ecs-cloud-deploy` pipeline guarded by the 2-minute Watchdog auto-rollback.
7. **Zero secrets in files/logs**: Pass Owner Token through `$env:INTERVIEWBUDDY_OWNER_TOKEN` or gitignored `personal/rsi-secrets.local.env` (auto-loaded by `rsi_cli.py`, never printed). Never paste tokens or raw user PII into reports, fixtures, or commits.

---

## Mode A: Single-Cycle 6-Step Execution Loop

### Step 1: Pull Redacted Telemetry & Bad Cases
Ensure `$env:INTERVIEWBUDDY_OWNER_TOKEN` is set in the shell (never print it), then pull incrementally from ECS (auto-discovered from `personal/ecs-cloud.local.json`) or `--base-url http://127.0.0.1:8000`:
```powershell
python scripts/rsi/rsi_cli.py pull --days 14 --limit 50
```

### Step 2: Deterministic Triage & Cooldown Check
Cluster bad cases, inspect `historical_attempts`, and filter out any domain locked in `COOLDOWN`:
```powershell
python scripts/rsi/rsi_cli.py triage --top-k 5 --distinct-domains
python scripts/rsi/rsi_cli.py ledger summary
```
Pick the single highest-impact eligible hypothesis (1 variable only) and verify cooldown status:
```powershell
python scripts/rsi/rsi_cli.py ledger check-cooldown --domain <domain>
```

### Step 3: Isolate Branch, Promote Bad Cases & Apply Minimal Patch
1. Branch from latest `origin/dev`: `git checkout -b rsi/<YYYYMMDD>-<domain>-<short-slug> origin/dev`.
2. Promote the selected redacted bad cases into the permanent offline dev regression set (automatically skips cases overlapping blind holdout):
   ```powershell
   python scripts/rsi/rsi_cli.py promote-badcase --input .agent-runs/rsi/pulls/<latest>.json --case-key <key1> --case-key <key2>
   ```
3. Apply the minimal change:
   - **Tier 1 (`prompt`, `react`, `rag`)**: Prefer parameter/prompt overrides routed through `app/ai/rsi/overrides.py` or focused prompt/threshold edits.
   - **Tier 2 (`routing`, `workflow`, `scoring`)**: Zero dual-path business flags — write clean architecture code + unit/regression tests; keep DB migrations Expand-Contract idempotent.

### Step 4: Run Anti-Fake Offline Eval Gate (Real LLM Only)
1. Run targeted backend `pytest` and (if UI changed) `web` typecheck + tests.
2. Run live baseline vs candidate benchmark(s) (`--mode live`, never `--mode selftest`): use `--tier fast` (≤ ¥15) for rapid iteration and `--tier full` (≤ ¥50, including Blind holdout) before opening a PR or promoting past `CANARY_10`; total daily gate spend is hard-capped at ¥200/day (UTC+8).
3. Evaluate Pareto, anti-leakage & blind holdout gate:
   ```powershell
   python scripts/rsi/rsi_cli.py gate --baseline <base.json> --candidate <cand.json> --primary-metric <metric> --tier fast --daily-max-cost-cny 200 --output .agent-runs/rsi/gate-<run-id>.json
   ```
   - `verdict == "KEEP"` -> proceed to Step 5 (PR candidate).
   - `verdict in {"DISCARD", "NOT_ELIGIBLE", "BUDGET_EXCEEDED"}` -> still write the Run Report & record in ledger, discard/do not open merge PR.

### Step 5: Write Mandatory Human-Readable Report & Append Git Ledger
1. **MUST write a clear Chinese report** to `docs/rsi/runs/<run-id>/report.md` following the **Optimization Report Template** below (always explain **改了哪些东西 / 具体思路是什么 / 为什么觉得有效** — whether `KEEP` or `DISCARDED`).
2. Append the immutable outcome record to `docs/rsi/ledger.jsonl`:
   ```powershell
   python scripts/rsi/rsi_cli.py ledger append --run-id <run-id> --tier <tier1_config|tier2_release> --domain <domain> --hypothesis "<one-line>" --branch <branch> --verdict <KEEP|DISCARDED|NOT_ELIGIBLE|BUDGET_EXCEEDED> --metrics-json '<json>'
   ```

### Step 6: Human Approval, Controlled Rollout & Watchdog
- Present the report summary, PR diff, offline gate deltas, and rollback plan to the owner.
- After human merge & deploy:
  - **Tier 1**: Create experiment via `/dev/telemetry` RSI Lab tab (or `rsi_cli.py experiment create`) and step through `DEV_ONLY -> CANARY_10 -> CANARY_30 -> FULL_100 -> COMPLETED` with millisecond rollback ready.
  - **Tier 2**: Register `SOAK` experiment with `prev_backup_dir` from `RELEASE_META.json`; Watchdog (`python -m app.ai.rsi.watchdog --once` & `alert_worker`) guards the 24h soak window and invokes `deploy/ops/rollback-release.ps1` automatically on guardrail breach.

### Step 7: Publish Evolution Note to Personal Website (`lueyu.github.io/evolution`)
- After a `KEEP` cycle (or notable infra fix) is merged/deployed to ECS—or when the user asks to update the webpage—append a natural, non-repetitive bilingual entry to `D:\personal-webpage\lueyu.github.io\src\lib\evolutionLogs.ts` following the **Personal Website Evolution Log Publishing Guide** below, build-check, and publish to `lueyu.github.io`.

---

## Mode B: Serial Batch-Queue Mode (Optimize Multiple Failing Metrics in Order)

Use this mode whenever the user asks to **optimize multiple / all failing metrics sequentially** (e.g., "把不合格指标按顺序全部优化", or paired with `/goal`):

1. **Pull once & initialize ordered distinct-domain queue** (at most 1 highest-impact bottleneck per domain, auto-skipping `COOLDOWN`):
   ```powershell
   python scripts/rsi/rsi_cli.py pull --days 14 --limit 50
   python scripts/rsi/rsi_cli.py queue init --max-items 5 --daily-budget-cny 200
   ```
2. **Loop serially until `QUEUE_COMPLETED` or `BUDGET_EXHAUSTED`**:
   ```powershell
   python scripts/rsi/rsi_cli.py queue next
   ```
   - Exit code `0` (`status == "READY"`):
     1. Always create a **fresh isolated branch from `origin/dev`** (`rsi/<run-id>-<domain>`), never stacking unrelated domains onto the same PR.
     2. Execute Steps 3–5 of Mode A for that single domain (including writing `docs/rsi/runs/<run-id>/report.md` and appending to `docs/rsi/ledger.jsonl`).
     3. Record the queue item outcome so interrupted batches can resume cleanly:
        ```powershell
        python scripts/rsi/rsi_cli.py queue complete --item-index <idx> --verdict <KEEP|DISCARDED|BUDGET_EXCEEDED> --branch <branch> --report docs/rsi/runs/<run-id>/report.md --cost-cny <cost>
        ```
     4. If `verdict == "KEEP"`, prepare/open an independent PR for this domain; if `DISCARDED`, drop the branch (keep report & ledger entry) and proceed to the next item.
   - Exit code `2` (`QUEUE_COMPLETED` or `BUDGET_EXHAUSTED`): stop the loop cleanly.
3. **Write Batch Summary Report** to `docs/rsi/runs/<batch-id>/batch-summary.md` (and present the concise Chinese summary directly in chat), listing every queued domain in order, verdict, PR/branch, total spend vs ¥200/day cap, and merge/deploy/rollback status.
4. **Pre-Launch Autonomous Closeout (only when owner-authorized in current session)**:
   - For each `KEEP` domain PR whose CI checks pass 100%, merge into `dev` serially (each domain keeps its own clean PR & commit history).
   - After all queued domains complete (or budget stops), register `release/owner-tested-dev` for the final `dev` SHA, open & merge `dev → master`, deploy to ECS via the `ecs-cloud-deploy` 6-step pipeline, verify public endpoint & Watchdog scheduled task, and include exact before/after metrics + rollback path in `batch-summary.md`.
   - Sync the shipped `KEEP` runs (and any blocker fixes) into `D:\personal-webpage\lueyu.github.io\src\lib\evolutionLogs.ts` per the **Personal Website Evolution Log Publishing Guide** below (refreshing `EVOLUTION_RELEASE_META` and `EVOLUTION_HERO_STATS`), verify build + live `https://lueyu.github.io/evolution`, and report the live link in the morning handoff.

---

## Mode C: Message Center & System Error Bugfix Track (Manual Trigger → Auto Ship)

Use this mode whenever the user asks to **scan all users' Message Center / system errors, filter out noise, identify genuine bugs, fix them, and ship**:

1. **Pull deduplicated cross-user errors & classify real bugs vs noise**:
   ```powershell
   python scripts/rsi/rsi_cli.py pull --days 14 --limit 50
   python scripts/rsi/rsi_cli.py triage-errors --top-k 5
   ```
   - `triage-errors` automatically excludes `LIKELY_NOISE_USER_CONFIG` (bad API keys, auth/budget limits, rare single-user 4xx), `LIKELY_NOISE_EXTERNAL` (upstream 429/timeout/transient network), `STALE_RELEASE` (only seen on older SHA), `ALREADY_FIXED`, and fingerprints in cooldown.
   - Only act on `REAL_BUG_CANDIDATE` items (5xx/internal crashes, frontend runtime crashes, worker internal failures, cross-workspace 4xx contract bugs) after confirming root cause in source code. If a candidate turns out to be a false positive upon code inspection, record why and skip patching.
2. **Isolate 1 branch per error fingerprint & prove Red → Green**:
   - Branch from latest `origin/dev`: `git checkout -b rsi/<YYYYMMDD>-bugfix-<short-slug> origin/dev`.
   - First write a minimal targeted reproduction test for the root cause and execute it on the unpatched code — record the real non-zero exit code & executed test count (`--repro-before-exit`, `--repro-before-tests`).
   - Apply the minimal fix (zero unrelated refactors).
3. **Run Deterministic Anti-Fake Bugfix Gate**:
   ```powershell
   python scripts/rsi/rsi_cli.py bugfix-gate --fingerprint <fp> --repro-before-exit 1 --repro-before-tests <n> --repro-cmd "<repro_test_cmd>" --regression-cmd "<regression_test_cmd>" --diff-base origin/dev --output .agent-runs/rsi/bugfix-gate-<run-id>.json
   ```
   - Automatically enforces frontend `npm run typecheck` + `npm test` whenever any `web/` file changes (or `--web-check` is passed).
   - `verdict == "KEEP"` -> proceed to Step 4; otherwise write report + ledger entry and discard branch.
4. **Commit Report & Ledger Entry**:
   - Write the mandatory 3-part Chinese report to `docs/rsi/runs/<run-id>/report.md` (explaining 改了哪些东西 / 根因与误报排除证据 / 复现 Red→Green 与回归验证实证).
   - Append to `docs/rsi/ledger.jsonl` with `--tier tier2_bugfix --domain bugfix --error-fingerprint <fp>`:
     ```powershell
     python scripts/rsi/rsi_cli.py ledger append --run-id <run-id> --tier tier2_bugfix --domain bugfix --error-fingerprint <fp> --hypothesis "<one-line>" --branch <branch> --verdict KEEP --metrics-json '<json>'
     ```
5. **Ship End-to-End (Owner-Approved Bugfix Ship Policy)**:
   - Open PR to `dev` → wait for GitHub CI checks 100% green → merge into `dev`.
   - Register `release/owner-tested-dev` for the merged `dev` SHA → open & merge `dev → master`.
   - Deploy `master` to ECS via `ecs-cloud-deploy`, verify live health & 2-minute Watchdog status, and (for notable user-facing fixes) sync an entry to `lueyu.github.io/evolution`.

---

## Mode D: User Feedback & Suggestion Track (「提意见」+ 对话点踩意见增量自动修复)

Use this mode whenever the user asks to **fix issues/suggestions submitted via the global「提意见」dialog (`global_feedback`), exam ambiguity feedback (`exam_ambiguity`), or chat dislike notes (`chat_dislike`)** — always **incrementally** (NEVER re-fixing previously resolved feedback):

1. **Pull & incrementally triage ONLY unresolved user feedback**:
   ```powershell
   python scripts/rsi/rsi_cli.py pull --days 14 --limit 50
   python scripts/rsi/rsi_cli.py triage-feedback --top-k 10
   ```
   - `build_rsi_pull_bundle` always includes open (`NEW` / `TRIAGED` / `IN_PROGRESS`) non-eval `EvalFeedbackSnapshot` rows regardless of cursor cutoff (so unfixed feedback is never missed), while `triage-feedback` automatically skips anything already marked `RESOLVED` / `PROMOTED` / `DISMISSED` in the server DB **or** `KEEP` (by `feedback_key` such as `fb:snap:<id>` / `fb:msg:<id>`) in `docs/rsi/ledger.jsonl`.
   - Only act on items in `pending_feedback`. If `pending_count == 0`, report that no new unresolved feedback exists and stop cleanly (do NOT re-open `already_resolved` items unless explicitly requested).
2. **Inspect context & isolate 1 cohesive branch per feedback item (or split multi-point feedback cleanly)**:
   - Use each item's `route`, `session_id`, `message_id`, `trace_id`, `viewport`, and `note` to inspect the exact code path (and ECS session via `inspect_ecs.ps1` when needed).
   - Branch from latest `origin/dev`: `git checkout -b rsi/<YYYYMMDD>-feedback-<short-slug> origin/dev`.
   - Choose the right anti-fake verification gate matching the root cause:
     - **Deterministic UI / API / workflow / scanning bug or feature gap**: prove Red → Green + regression + frontend `typecheck`/`test` via `rsi_cli.py bugfix-gate`.
     - **AI response quality / prompt / RAG / routing / TTFT issue**: run real-LLM baseline vs candidate evaluation via `server/acceptance/rsi_gate.py --mode live` within the spend cap.
3. **Mandatory Dual Incremental Marking (Git Ledger + Server Snapshot Status)**:
   - Write the mandatory 3-part Chinese report to `docs/rsi/runs/<run-id>/report.md` (citing the exact `feedback_key` / `snapshot_id` addressed).
   - Append to `docs/rsi/ledger.jsonl` with `--tier tier2_feedback --domain feedback --feedback-id <feedback_key>` (pass `--feedback-id` once per resolved feedback key):
     ```powershell
     python scripts/rsi/rsi_cli.py ledger append --run-id <run-id> --tier tier2_feedback --domain feedback --feedback-id <fb_key> --hypothesis "<one-line>" --branch <branch> --verdict KEEP --metrics-json '<json>'
     ```
   - Mark the corresponding server snapshot(s) resolved on ECS (pass every ID in `all_snapshot_ids` if deduplicated) so neither DB nor future pulls resurface it:
     ```powershell
     python scripts/rsi/rsi_cli.py feedback resolve --snapshot-id <id> --status RESOLVED --run-id <run-id> --branch <branch> --note "<concise Chinese summary of fix>"
     ```
   - If a feedback item is duplicate, invalid, or intentionally declined after code inspection, mark it `--status DISMISSED --note "<reason>"` instead of leaving it `NEW`.
4. **Review, Merge & Ship**:
   - Follow Hard Guardrail #6 (and `ecs-cloud-deploy` when authorized to ship to ECS), then verify the resolved snapshot status on ECS and (for notable improvements) sync an entry to `lueyu.github.io/evolution`.

---

## Mode E: Tool Call Reliability Track (`triage-tools`)

Use this mode when investigating or optimizing recurring Agent tool call failures (including self-healed red-box retries like `INVALID_WORKFLOW_PARAMS` that previously hid under `ai_repaired_pass`):

1. **Pull & classify tool call clusters (zero-new-table `TraceSpan` aggregation)**:
   ```powershell
   python scripts/rsi/rsi_cli.py pull --days 14 --limit 50
   python scripts/rsi/rsi_cli.py triage-tools --top-k 5
   ```
   - Automatically filters `EXPECTED_GUARD_BLOCK` (`DEVICE_OFFLINE`, `BYOK_KEY_REQUIRED`, `SOURCE_DISCLOSURE_NOT_AUTHORIZED`, `RAW_SECRET_REJECTED`, policy denies — NEVER relax these), `STALE_RELEASE`, `ALREADY_FIXED`, and `tool:<hex>` fingerprints in cooldown.
   - Routes actionable clusters by root cause:
     - `TOOL_CONTRACT_FRICTION` → `workflow` (`tier2_release`): fix tool schema/output hints/tolerant defaults + Red→Green regression test.
     - `TOOL_RUNTIME_BUG` → `bugfix` (`tier2_bugfix`): execute Mode C (`bugfix-gate`).
     - `TOOL_MODEL_DRIFT` / `TOOL_LOOP_OR_BUDGET` → `react` (`tier1_config`): execute Mode A with real-LLM `rsi_gate.py`.
2. **Record fingerprint in ledger**: Always pass `--error-fingerprint tool:<hex>` to `rsi_cli.py ledger append` so cooldown and post-fix regression detection activate automatically.

---

## Mandatory Optimization Report Template (`docs/rsi/runs/<run-id>/report.md`)

Every completed RSI run (and chat handoff summary) MUST include these 3 sections in plain, direct Chinese:

```markdown
# RSI 优化报告 · <run-id>（<domain> · <verdict>）

## 一、改了哪些东西
- **改动层级**：Tier 1（参数/Prompt 覆写）或 Tier 2（代码架构改动）
- **分支 / PR**：`<branch>` / `<PR link or 仅本地未开PR>`
- **改动文件与 Diff 要点**：
  - `<file_path>`：一句话说明改了什么（不贴整段源码）
- **沉淀的回归用例**：新增到 `dev/cases.jsonl` 的 Bad Case 键列表（已脱敏）

## 二、具体优化思路是什么
- **触发问题与定位证据**：哪些线上指标不达标 / 哪些 Bad Case（`failure_tags`、低分原因、点踩标签）暴露了根因
- **根因拆解**：为什么现有实现会产生该问题
- **方案取舍与历史避坑**：参考 `historical_attempts` 排除了哪些已证伪/高风险方向，为什么选择当前这一项单变量改动

## 三、为什么觉得有效
1. **因果机理**：改动在链路哪一环生效、如何直接改善目标指标，同时为何不会伤及其他维度
2. **真模型离线门禁实证（`real_llm_only=true`）**：
   - 主指标（`<primary_metric>`）：Baseline `X` → Candidate `Y`（Δ `+Z`）
   - 次级指标与 P95 延迟 / 单回合成本变化（全部在置信容忍度与 `+15%` 红线内）
   - Blind 盲测集汇总分（仅汇总 Pass Rate / Avg Score，零题面泄露）与防泄漏检测结果
   - 门禁层级与实花费用：`fast/full`，本次 `¥X.XX` / 今日累计 `¥Y.YY / ¥200.00`
3. **预期线上收益与风控回滚条件**：
   - 上线后重点盯哪些 `/dev/telemetry` 指标（如 4 维分、点踩率、P95 TTFT）
   - 推荐放量节奏（`DEV_ONLY → CANARY_10 → CANARY_30 → FULL_100` 或 Tier 2 24h `SOAK`）与自动回滚触发红线
```

---

## Personal Website Evolution Log Publishing Guide (`lueyu.github.io/evolution`)

InterviewBuddy's public self-evolution column lives as a standalone route (`/evolution`) in `D:\personal-webpage\lueyu.github.io` (separate from `/blog`). Whenever a `KEEP` optimization (or major RSI platform/enabler fix) lands on `dev`/`master` and ECS, keep the webpage in sync using the rules below.

### 1. Data & File Touchpoints
- **Primary data file**: `D:\personal-webpage\lueyu.github.io\src\lib\evolutionLogs.ts`
  1. Prepend a new `EvolutionEntry` to the top of `EVOLUTION_ENTRIES` (`id` matches `<run-id>`, e.g. `20261205-routing-flash-thinking`).
  2. Update `EVOLUTION_RELEASE_META` (`releaseSha`, `baselineSha`, `totalGateSpendCny`) when a new production SHA goes live on ECS.
  3. Update `EVOLUTION_HERO_STATS` only when a headline KPI moves meaningfully (keep exactly 4 scannable tiles).
- **Static route check**: Verify `D:\personal-webpage\lueyu.github.io\vite.config.ts` still includes `'evolution'` in `github-pages-project-routes` (no extra route needed for new entries since `/evolution#<id>` deep-links inside the column).
- **UI & Search**: `EvolutionPage.tsx` and `siteSearch.ts` automatically render and index every item in `EVOLUTION_ENTRIES`—do NOT duplicate entry copy across components.

### 2. 去 AI 味、反千篇一律写作红线（Hard Writing Guardrails）
The public `/evolution` column must read like Lueyu's real engineering notebook—NEVER like an AI-generated changelog or corporate release note:
1. **先读最近 2–3 条再动笔**：写新条目前先读 `EVOLUTION_ENTRIES.slice(0, 3)`，刻意错开最近几条用过的开场角度、句式节奏与 `callout.kind`，严禁连续两条长得像同一个模板复制出来的。
2. **轮换叙事切入点（禁止套「背景→根因→方案→总结」八股）**：每次从下面挑一种最贴合本次真实经历的角度来写：
   - **悬案倒推**：直接甩出一条离谱的线上 Trace 或异常数字，顺藤摸瓜拆出根因。
   - **反差揭底**：把监控现象和数据库/配置里真实的荒诞现状摆在一起（例如「243 道题但索引表是 0」）。
   - **先自曝翻车**：坦白第一版改动怎么在真模型门禁里被打脸，再讲第二版怎么补齐。
   - **排障插曲**：轻快串联多处连环挡路的低级/外部坑，讲清怎么一块儿清干净。
   - **取舍辩护**：重点写排除了哪些“看起来省事但会伤长尾/KV-Cache/盲测”的方案，为什么选了更克制的改法。
3. **轮换微结构 (`callout.kind`)**：在 `'snippet'`（短 diff/配置对比）、`'trial-error'`（尝试 1 vs 尝试 2 试错记录）、`'receipt-list'`（实测时间/指标账）和**省略 `callout`** 之间自然轮换，不为了凑版面硬塞。
4. **标题与禁用词黑名单**：
   - **标题**：写具体现场问题或反直觉事实（如「快模型怎么拖了 35 秒才吐出第一个字？」），**禁止**「XX 域性能优化」「XX 模块升级总结」这类模板标题。
   - **绝对禁用词**：「值得注意的是」「综上所述」「显而易见」「赋能」「闭环」「痛点」「抓手」「组合拳」「显著提升」「大幅跃升」「这标志着」「由此可见」「不仅如此」「总而言之」。
5. **事实、双语与安全**：
   - 所有数字、PR 号、commit SHA、改动文件路径与门禁回执必须严格来自真实 `docs/rsi/runs/<run-id>/report.md`、`rsi_gate.py` 与 ECS 验收，零虚构。
   - `story`（中文）与 `storyEn`（英文）各自按母语工程师口吻自然写，不做逐字机翻。
   - 零敏感信息：绝不出现 `API_TOKEN`、网关 Key、数据库密码或原始用户 PII。

### 3. Build, Verify & Publish Checklist
```powershell
cd D:\personal-webpage\lueyu.github.io
npm run build                        # must pass tsc --noEmit and generate dist/evolution/index.html
Test-Path "dist\evolution\index.html"
```
- When changing layout/CSS (not just data), preview locally on `http://localhost:4173/evolution` and verify both desktop (Day/Night) and `390px` mobile have zero horizontal overflow.
- Commit cleanly on `master`, push `origin master`, wait for GitHub Actions `Deploy GitHub Pages` (`conclusion == "success"`), and verify `curl -s -o /dev/null -w "%{http_code}\n" -L "https://lueyu.github.io/evolution"` returns `200`.
