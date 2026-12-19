# InterviewBuddy 4-Layer Agent RSI Flywheel & Dual Ledger

This directory stores the Git-tracked half of the InterviewBuddy Dual Ledger (`docs/rsi/ledger.jsonl` + per-run evidence in `docs/rsi/runs/<run-id>/report.md`), complementing the runtime PostgreSQL control plane (`rsi_experiments` / `rsi_experiment_events`).

For full architecture decisions, SOTA benchmarks, and dual-track ship policies, see [ADR-0023: SOTA 4-Layer Daily RSI Flywheel](../adr/0023-sota-rsi-daily-flywheel.md).

## 4-Layer Architecture (`scripts/rsi/`)

| Layer | Modules | Responsibility |
| --- | --- | --- |
| **Layer 0 · Foundation** | `client.py`, `ledger.py` | Zero-secret config discovery (`RSI_OWNER_TOKEN`/`RSI_BASE_URL`/`RSI_WORKSPACE` + gitignored `personal/rsi-secrets.local.env`), defensive redaction, immutable Git ledger & cooldown calculation |
| **Layer 1 · Unified Signals** | `classifiers.py`, `signals.py` | Deterministic noise/guard classifiers, Track A/B routing & canonical redacted `SignalEnvelope` unifying `online_judge`, `tool_reliability`, `system_error`, `user_feedback` |
| **Layer 2 · Unified Triage** | `triage_tracks.py`, `triage.py` | `TriageEngine` with domain/fingerprint/feedback cooldowns, bidirectional resolved dedup, ¥200/day budget fuse, and Track A vs Track B separation (`triage-all`) |
| **Layer 3 · Dual-Track Gates** | `gates.py` | Track A deterministic `bugfix-gate` (Red→Green + regression + web checks, CI auto-merge eligible) vs Track B real-LLM Dev + SHA-256 Blind Holdout + 5-gram anti-leakage + Pareto gate (human sign-off) |
| **Layer 4 · Rollout & Watchdog** | `rollout.py` | Canary/Soak experiment lifecycle & deterministic `PROMOTE / HOLD / ROLLBACK / COMPLETE_SOAK` recommendations |
| **Daily Autopilot & CLI** | `autopilot.py`, `cli.py`, `rsi_cli.py` | Daily automated flywheel (`autopilot`), Chinese Markdown/JSON digests in `.agent-runs/rsi/daily/`, GitHub Step Summary, and thin backward-compatible `rsi_cli.py` facade |

## Daily Automation

- **GitHub Actions**: `.github/workflows/daily-rsi-flywheel.yml` runs daily at `19:00 UTC` (`03:00 UTC+8`) and via `workflow_dispatch`. Configure repository secrets `RSI_OWNER_TOKEN` and `RSI_BASE_URL` (optional: `RSI_WORKSPACE`, `RSI_INSECURE_IP`). When unconfigured, it emits a structured `SKIPPED_UNCONFIGURED` summary and exits `0`.
- **Windows / ECS Scheduler**: Register a local daily task via `deploy/ops/register-daily-rsi-task.ps1` (supports `-DryRun` and `-Unregister`).
- **Offline / Local Dry Run**:
  ```powershell
  python scripts/rsi/rsi_cli.py autopilot --input .agent-runs/rsi/pulls/<latest>.json --dry-run
  python scripts/rsi/rsi_cli.py triage-all --input .agent-runs/rsi/pulls/<latest>.json
  ```

## Ledger Entry Schema (`docs/rsi/ledger.jsonl`)

Each line is one immutable JSON object appended via `scripts/rsi/rsi_cli.py ledger append`:

| Field | Type | Description |
| --- | --- | --- |
| `run_id` | string | Unique run identifier, e.g. `20261204-01` |
| `ts` | ISO-8601 | UTC timestamp |
| `tier` | `tier1_config` \| `tier2_release` \| `tier2_bugfix` \| `tier2_feedback` | Mutation tier |
| `target_domain` | string | Single mutated domain (`prompt`, `react`, `rag`, `routing`, `workflow`, `scoring`, `bugfix`, `feedback`) |
| `hypothesis` | string | Single-variable optimization hypothesis |
| `branch` | string | Isolated Git branch name |
| `verdict` | enum | `KEEP`, `DISCARDED`, `NOT_ELIGIBLE`, `BUDGET_EXCEEDED`, `ROLLED_BACK` |
| `release_sha` | string \| null | Deployed commit SHA (if rolled out) |
| `experiment_id` | int \| null | Corresponding `rsi_experiments.id` |
| `error_fingerprint` | string (optional) | System error or `tool:<hex>` fingerprint |
| `feedback_ids` | string[] (optional) | Resolved user feedback keys (`fb:snap:<id>`, `fb:msg:<id>`) |
| `metrics` | object | Key offline gate & online cohort deltas |
| `notes` | string | Brief post-mortem or operator note |

## Cooldown & Firewall Invariants

- **Anti-Oscillation Cooldown**: A domain, error/tool fingerprint, or feedback key automatically enters **COOLDOWN** if its latest ledger verdict is `ROLLED_BACK`, or its last **2 consecutive** verdicts are `DISCARDED`. `triage` and `triage-all` skip cooled-down targets automatically.
- **Blind Holdout Firewall**: `server/acceptance/rsi_regression/dev/cases.jsonl` grows from redacted production Bad Cases (`rsi_cli.py promote-badcase`, 5-gram filtered). `server/acceptance/rsi_regression/blind/cases.jsonl` is integrity-locked by `manifest.sha256` and must **never** be read by optimizing agents; `server/acceptance/rsi_gate.py` returns aggregate-only `blind_summary` metrics.
- **Overview Telemetry**: `GET /api/v1/ops/rsi/overview` returns an additive `flywheel_stages` summary (`stage1_signals`, `stage2_triage`, `stage3_gates`, `stage4_rollout`) powering the RSI Lab dashboard.
