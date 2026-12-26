# RSI 优化报告 · 20261227-rsi-flywheel-self-hardening（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（RSI 飞轮服务端快照/归类与本地 4 层诊断 CLI 自愈加固）
- **分支 / PR**：`rsi/20261227-rsi-flywheel-self-hardening`（待建 PR 合入 `dev`）
- **改动文件与 Diff 要点**：
  - `server/app/ai/rsi/snapshots.py`：`build_study_chat_snapshot` 补充脱敏限长的 `injected_context`（`pinned_profile_card`、`auto_recall`、`core_memories`、`project_dossiers`、`curriculum_summary`），并显式输出 `reply_total_chars` 与 `reply_truncated`。
  - `server/app/ai/rsi/judge_rubrics.py`：更新 `_CHAT_JUDGE_SYSTEM`，指示 Online Judge 核验 `groundedness` 时一并核对 `injected_context`，且在 `reply_truncated=true` 时不因快照截断省略号误判 `format_broken`。
  - `server/app/ai/rsi/context.py` 与 `server/app/ai/rsi/bad_cases.py`：抽离 `release_sha_matches` 7–40 位 hex 前缀匹配，消除 7 位/8 位短 SHA 精确比对误判 `seen_on_current_release=false`。
  - `server/app/ai/rsi/tool_reliability.py` 与 `scripts/rsi/classifiers.py`：将 `EVIDENCE_FINALIZE_FAILED`、`INVALID_DEEP_RESEARCH_JSON`、`EDGE_RPC_TIMEOUT` 归类为 `runtime_bug`，将 `SOURCE_ANALYSIS_LOCAL_ONLY` 归类为 `expected_guard`；收紧 `classify_ship_track`，不再把对话点踩混合意见（`ux_and_agent`）误入 Track A 自动合入队列。
  - `scripts/rsi/client.py`：`redact_obj` 对 `_NUMERIC_ID_SAFE_KEYS` 保留 `None` 值，修复 `session_id: null` 被误覆写为 `"[REDACTED]"`。
  - `scripts/rsi/triage_tracks.py`、`scripts/rsi/triage.py`、`scripts/rsi/autopilot.py`：`run_bad_case_triage` 过滤 `api_error`/`client_error`/`online_eval`/`edge_daemon`/`podcast`/`voice_mock` 设施故障避免污染 AI 质量分诊；在保持 `STALE_RELEASE` 契约不变的前提下，为 72h 内前版未修复的 500/工具故障新增 `recent_prior_release` 告警并渲染到每日诊断 Markdown 摘要。
  - `server/tests/test_rsi_flywheel_self_hardening.py`：新增 4 项红绿单测覆盖全部 5 处飞轮自缺陷。

## 二、具体优化思路是什么
- **触发问题与定位证据**：拉取 2026-12-27 生产 ECS 14 天遥测（`pull-20261226T170630Z.json`，当前发布 `635e891e`）并对 RSI 飞轮自身审计发现 5 处系统性盲区：
  1. 63 条 Online Judge 评测中高达 30 条（47.6%）被打上 `hallucination`，核查生产库 `msg:2814`（`session 448`）与 `msg:2808`（`session 447`）发现会话均注入了 791 字符的 `pinned_profile_card`，但 `build_study_chat_snapshot` 仅上送了 2–3 条 `turn["sources"]`，导致异构裁判误把基于真实画像/记忆的回答判为编造；`msg:2804` 则因快照 3000 字无标记截断被误判 `format_broken`。
  2. 新版本 `635e891e`（仅改设置页前端）刚上线流量极低，导致全部 40 个错误聚类（含 7 小时前 `/api/v1/study/curriculum/import` HTTP 500）与全部 12 个工具聚类（含 12-24 `render_visual:diagram` 2 连败与 12-25 `EVIDENCE_FINALIZE_FAILED`）全部被 `STALE_RELEASE` 吞成 0 告警。
  3. `EVIDENCE_FINALIZE_FAILED`、`EDGE_RPC_TIMEOUT`、`INVALID_DEEP_RESEARCH_JSON`、`SOURCE_ANALYSIS_LOCAL_ONLY` 落在 `unknown` 家族无法进入正确分诊轨道；`bad_cases.py` 使用精确 `current_sha in shas` 易受短 SHA 长度差异影响。
  4. `rsi_cli.py triage` 与 `queue init` 未剔除 `system_diagnostic` 设施故障，`AUTH_RATE_LIMITED (14)` 与 `ONLINE_JUDGE_HALLUCINATION (5)` 排在 AI 质量候选榜首；`classify_ship_track` 将主观讲解深度/排版类 `chat_dislike` 误划为 Track A 自动合入；`redact_obj` 把 `session_id: null` 错改成 `"[REDACTED]"`。
- **方案取舍**：保留 `STALE_RELEASE` 既有契约避免历史旧错反复刷屏，通过新增 `recent_prior_release` 72h 告警层消除新发版空窗盲区；将 `release_sha_matches` 放在 `app/ai/rsi/context.py` 维持 `bad_cases.py <= 550` 行架构红线。

## 三、为什么觉得有效
1. **因果机理**：裁判快照补全 `injected_context` 与截断标记后，Online Judge 与实际 LLM 看到同一份事实边界，直接消除画像/记忆/长回复导致的误杀；CLI 72h 前版告警层在真实 ECS 遥测上立刻浮出 5 条此前被掩埋的近期 500 与工具故障。
2. **确定性红绿门禁实证（`bugfix-gate`）**：
   - 补丁前 Red：`python -m pytest server/tests/test_rsi_flywheel_self_hardening.py -q` → `exit_code=1`（4/4 failed）。
   - 补丁后 Green：4/4 passed；回归套件（`scripts/rsi/tests` + `test_architecture_boundaries.py` + `test_rsi_m4_gate_and_cli.py`）36/36 passed；CI `ruff` 规则 0 报错；`bugfix-gate` 裁定 `verdict=KEEP`。
   - 真实生产遥测回放：`autopilot --input pull-20261226T170630Z.json --dry-run` 准确将 `fb:msg:764`/`fb:msg:2731` 移出 Track A，并浮出 `err:94275e3fe9c1d28d`、`tool:cb5d1c6efa362411`、`tool:78854680569b8b2e` 等 5 条近期前版未修项。
3. **上线观测与回滚**：
   - 上线后关注 `/dev/telemetry` RSI Lab 的 Online Judge `hallucination` 占比与 `groundedness` 均分变化，以及每日飞轮摘要的 `近期前版未修复告警` 表；若出现快照异常或分诊回归，按 `git revert` 单 PR 回滚即可。
