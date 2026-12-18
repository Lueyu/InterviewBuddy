# Campaign 1（全仓对抗审计 · 实锤排雷与小体验打磨 · CLI/API 巨石瘦身与棘轮门禁）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to execute this plan task-by-task, with parallel read-only audit dispatch for Slice 1A and strict independent review + CI verification before each merge to `origin/dev`.

**Goal:** Deliver all four Campaign 1 vertical slices (`1A` 5-track adversarial audit, `1B` verified P0/P1 bugfixes + subtle UX polish, `1C-1` `daemon_ws.py` split + CLI ratchet guardrail, `1C-2` Top-5 API router split + API ratchet guardrail), verified by automated tests, independent review, and GitHub CI, and merged cleanly into `origin/dev` without touching `master` or ECS.

**Architecture:** Slice 1A runs five independent read-only audit tracks in parallel against `origin/dev@129a935e` (four code-review tracks plus one live headless-browser journey against an isolated local stack) and merges verified findings into `.agent-runs/weekend-20261219/audit_findings.md`. Slices 1B, 1C-1, and 1C-2 execute sequentially on fresh isolated git worktrees branched from latest `origin/dev`, each gated by targeted + full regression tests, `test_architecture_boundaries.py`, independent read-only review, and green GitHub CI before merging to `origin/dev`.

**Tech Stack:** Python 3.12 (`server/.venv`), FastAPI, SQLAlchemy async + PostgreSQL 16 (`pgvector/pgvector:pg16`), React/TypeScript/Vite (`web/`), Playwright/Chromium headless verification, pytest, `gh` CLI.

---

## Locked File & Line Baseline (`origin/dev@129a935e`)

### CLI Oversized Files (`packages/cli/interviewbuddy_cli/`, threshold `<= 550` lines)
- **Split target (Slice 1C-1):** `packages/cli/interviewbuddy_cli/daemon_ws.py` (`2240` lines -> 4 modules `<= 550` lines each: `daemon_lifecycle.py`, `daemon_rpc_code.py`, `daemon_rpc_exec.py`, `daemon_ws.py`)
- **Ratchet ceiling map (locked current lines, decrease-only):**
  - `local_agent_tools.py`: `1153`
  - `local_agent.py`: `1086`
  - `local_policy.py`: `932`
  - `edge_evidence_agent.py`: `699`
  - `main.py`: `698`

### API v1 Oversized Files (`server/app/api/v1/`, threshold `<= 550` lines)
- **Split targets (Slice 1C-2, Top 5 all `<= 550` lines):**
  1. `server/app/api/v1/study_chat.py` (`1570` lines)
  2. `server/app/api/v1/settings.py` (`1522` lines)
  3. `server/app/api/v1/exams.py` (`1294` lines)
  4. `server/app/api/v1/bank.py` (`1173` lines)
  5. `server/app/api/v1/ops.py` (`1070` lines)
- **Ratchet ceiling map (locked current lines, decrease-only):**
  - `memory.py`: `919`
  - `devices.py`: `849`
  - `study_chat_accept.py`: `760`
  - `twin.py`: `656`
  - `projects.py`: `643`

---

### Task 1 (Slice 1A): Five-Track Read-Only Adversarial Audit + Headless UX Walk

**Files:**
- Read-only target checkout: `D:/agent-interview/.worktrees/weekend-hardening-spec` (`origin/dev@129a935e`)
- Create (local ignored run artifact): `D:/agent-interview/.agent-runs/weekend-20261219/audit_findings.md`
- Create (screenshots if Track 5 finds UX issues): `D:/agent-interview/.agent-runs/weekend-20261219/screenshots/`

- [ ] **Step 1: Dispatch 4 parallel read-only code audit subagents**
  - **Track 1 (Security & Dual-Role Isolation):** Audit `server/app/api/v1/`, `server/app/domains/auth/`, `server/app/platform/`, `web/src/interview/` for `standard` vs `developer`/`owner` leaks (`/ops/*`, `/dev/*`, telemetry probes on mount), tenant boundary gaps, secret leakage in logs/errors, untrusted import injection bypasses, and PR #359–#362 curriculum endpoints.
  - **Track 2 (Tool Honesty & Protocol Remnants):** Audit `server/app/ai/harness/tools/`, `server/app/ai/harness/loop/`, `packages/cli/interviewbuddy_cli/`, `packages/codekit/codekit/` for `ok=True` on incomplete/queued tasks, `except Exception` swallowed failures or class-name-only errors, empty-list fallback short-circuits, `device_tasks` zombie producers, and stale `interviewbuddy agent` copy.
  - **Track 3 (Concurrency, Locks & State Machine Races):** Audit `server/app/domains/study/chat/`, `server/app/domains/assessment/`, `server/app/domains/curriculum/`, worker lease renewals, SSE stream abort/cleanup races, billing/quota idempotency, and DB lock contention.
  - **Track 4 (Structural Debt & Contract Drift):** Audit Wave 1–2 compatibility shims, backend JSON response keys vs `web/src/interview/` TypeScript interfaces, raw internal enum/hash IDs rendered to users, dead buttons/handlers, and orphaned endpoints (especially in PR #359–#362 curriculum UI/API).
  - Every finding MUST include exact `file:line`, verified code evidence, concrete reproduction path, severity (`P0`/`P1`/`P2`), and minimal fix recommendation. Zero speculative findings.

- [ ] **Step 2: Run Track 5 (Live Headless Browser Full-Stack UX Walk)**
  - Start isolated local PostgreSQL 16 (`pgvector/pgvector:pg16` on a dedicated non-personal port/container) or verify existing isolated test runtime, boot backend + frontend from `origin/dev@129a935e` on loopback with empty provider keys (synthetic demo workspace).
  - Exercise end-to-end user journey via Playwright/headless Chromium: Login/Onboarding → Settings/Model config → Library/Projects/Curriculum → Chat workspace → Timed Exam → Review/Debrief.
  - Capture console errors, failed HTTP requests (`4xx`/`5xx`), broken empty states, confusing error/copy strings, clipping/overflow issues, and before-screenshots into `.agent-runs/weekend-20261219/screenshots/`.

- [ ] **Step 3: Cross-verify & deduplicate findings**
  - Main coordinator independently verifies every reported P0/P1 finding directly against `origin/dev@129a935e` source lines; discard any false positive.
  - Write consolidated report to `D:/agent-interview/.agent-runs/weekend-20261219/audit_findings.md`.

---

### Task 2 (Slice 1B): Fix Verified P0/P1 Findings + Subtle UX Polish

**Files:**
- Worktree: `D:/agent-interview/.worktrees/c1-1b-audit-fixes` branched from latest `origin/dev` (`fix/campaign1-audit-p0-p1-and-ux-polish`)
- Modify: exact files validated in `audit_findings.md` (P0 and high-confidence P1 only; strictly no layout/theme/route overhauls, no `ChatWorkspace.tsx` structural rewrite)
- Test: dedicated Red->Green regression tests under `server/tests/`, `packages/cli/tests/`, `packages/codekit/tests/`, and `web/src/**/__tests__/` or `*.test.tsx`

- [ ] **Step 1: Create clean worktree from `origin/dev`**
  ```powershell
  git fetch origin dev
  git worktree add -b fix/campaign1-audit-p0-p1-and-ux-polish D:/agent-interview/.worktrees/c1-1b-audit-fixes origin/dev
  ```

- [ ] **Step 2: Implement each verified P0/P1 bugfix using strict TDD (Red -> Green)**
  - Write minimal failing reproduction test first, confirm FAIL on unmodified code, implement minimal fix, confirm PASS.
  - Keep every modified file under its line ceiling (`<= 550` lines for managed modules).

- [ ] **Step 3: Apply confirmed subtle UX micro-polish from Track 5**
  - Apply only copy clarity, empty-state guidance, actionable error hints, loading feedback, and local alignment/overflow tweaks.
  - Re-run headless browser check and capture after-screenshots to `.agent-runs/weekend-20261219/screenshots/` with a before/after table for `MONDAY_BRIEF.md`.

- [ ] **Step 4: Full local verification**
  ```powershell
  D:/agent-interview/server/.venv/Scripts/python.exe -m pytest packages/codekit/tests packages/cli/tests -q --tb=short
  D:/agent-interview/server/.venv/Scripts/python.exe -m pytest server/tests/test_architecture_boundaries.py -q --tb=short
  # Plus targeted + full isolated PG16 backend pytest & frontend test/typecheck/build
  npm --prefix web test
  npm --prefix web run typecheck
  npm --prefix web run build
  ```

- [ ] **Step 5: Independent read-only review + Push PR + Wait for green GitHub CI + Merge to `dev`**
  - Dispatch fresh read-only reviewer subagent on `git diff origin/dev...HEAD` to audit spec compliance, anti-fake-AI / tool honesty, dual-role safety, and zero unintended regressions. Fix any P0/P1 review comments and re-verify.
  - Push branch, open PR against `dev` with `gh pr create --base dev`, monitor `gh pr checks --watch`, merge into `dev` only after all required checks pass (`gh pr merge --merge --delete-branch`), then `git fetch origin dev`.

---

### Task 3 (Slice 1C-1): Split `daemon_ws.py` (2,240L -> 4 <=550L Modules) + CLI Ratchet Guardrail

**Files:**
- Worktree: `D:/agent-interview/.worktrees/c1-1c1-daemon-ws-split` branched from updated `origin/dev` (`refactor/campaign1-split-daemon-ws-and-cli-ratchet`)
- Create:
  - `packages/cli/interviewbuddy_cli/daemon_lifecycle.py` (`<= 550L`)
  - `packages/cli/interviewbuddy_cli/daemon_rpc_code.py` (`<= 550L`)
  - `packages/cli/interviewbuddy_cli/daemon_rpc_exec.py` (`<= 550L`)
- Modify:
  - `packages/cli/interviewbuddy_cli/daemon_ws.py` (`<= 550L`, preserving `EdgeDaemonWsClient` and all existing public/test-imported symbols via explicit re-exports and delegation/mixins)
  - `server/tests/test_architecture_boundaries.py` (add `test_cli_package_file_size_ratchet()` enforcing `<= 550L` for all new/split files and locked decrease-only ceilings for the 5 legacy oversized CLI files)
- Test: `packages/cli/tests/`, `packages/codekit/tests/`, `server/tests/test_architecture_boundaries.py`

- [ ] **Step 1: Create clean worktree from updated `origin/dev` & map every symbol/test import of `daemon_ws`**
  - Grep all imports and monkeypatches referencing `daemon_ws` across `packages/` and `server/` so zero consumer or test breaks.

- [ ] **Step 2: Add CLI ratchet boundary test first (Red)**
  - Add `test_cli_package_file_size_ratchet()` to `server/tests/test_architecture_boundaries.py` with `daemon_ws.py` enforced at `<= 550` (not in legacy allowlist) and the 5 remaining oversized files locked to their exact current line counts (`local_agent_tools.py: 1153`, `local_agent.py: 1086`, `local_policy.py: 932`, `edge_evidence_agent.py: 699`, `main.py: 698`).
  - Run pytest and verify FAIL on `daemon_ws.py: 2240 lines > 550`.

- [ ] **Step 3: Perform pure zero-behavior extraction into 4 cohesive modules (Green)**
  - `daemon_lifecycle.py`: process management (`start_daemon_background`, `stop_daemon`, `restart_daemon`, `install_daemon_autostart`, `write_daemon_state`, `read_daemon_state`, `_is_pid_running`), environment probes (`probe_docker_available`, `probe_git_available`), WS URL/TLS kwargs builders (`derive_ws_url`, `_is_loopback_ws_url`, `_ws_connect_extra_kwargs`, `_ws_connect_attempts`), `_utc_iso`, `_local_action_required`.
  - `daemon_rpc_code.py`: mixin/helper class implementing `_rpc_list_tree`, `_rpc_read_skeletons`, `_rpc_read_slices`, `_rpc_search_text`, `_rpc_repo_resolve_or_fetch`, `_extract_decl_symbol`, `_live_grep`, `_rpc_fast_search`, `_rpc_read_symbol_slice`, `_rpc_git_forensics`, `_resolve_authorized_repo_for_edge`.
  - `daemon_rpc_exec.py`: mixin/helper class implementing `_rpc_run_readonly_command`, `_rpc_sandbox_run`, `_rpc_deep_research`, `_rpc_deep_scan_start`, `_rpc_deep_scan_status`, `_rpc_query_local_code_evidence`, `_build_remote_agent_ctx`, `_await_cross_device_ask_approval`, `_check_repo_policy_and_ask`.
  - `daemon_ws.py`: `EdgeDaemonWsClient(DaemonCodeRpcMixin, DaemonExecRpcMixin)` retaining connection lifecycle, hello/roots/plugin sync, offline mailbox drain, policy watch loop, frame dispatch, and backward-compatible module-level re-exports (`__all__`).
  - Note on monkeypatch compatibility: any module-level globals patched by existing tests (e.g. `websockets`, `subprocess`, `shutil`, `read_daemon_state`, etc.) must resolve cleanly without stale bindings.

- [ ] **Step 4: Run full CLI, codekit, and architecture boundary tests**
  ```powershell
  D:/agent-interview/server/.venv/Scripts/python.exe -m pytest packages/codekit/tests packages/cli/tests server/tests/test_architecture_boundaries.py -q --tb=short
  ```
  - Verify line counts of all 4 modules `<= 550`.

- [ ] **Step 5: Independent read-only review + Push PR + Wait for green GitHub CI + Merge to `dev`**
  - Verify zero behavioral drift via independent read-only review, push PR to `dev`, wait for all required GitHub CI checks green, merge into `dev`, and `git fetch origin dev`.

---

### Task 4 (Slice 1C-2): Split Top-5 API v1 Monolith Routers (<=550L) + API Ratchet Guardrail

**Files:**
- Worktree: `D:/agent-interview/.worktrees/c1-1c2-api-router-split` branched from updated `origin/dev` (`refactor/campaign1-split-api-routers-and-ratchet`)
- Modify & split (all Top-5 modules and every new sibling module `<= 550L`):
  1. `server/app/api/v1/study_chat.py` (`1570L`) -> thin aggregator + cohesive sibling modules (`study_chat_sessions.py`, `study_chat_messages.py`, `study_chat_turns.py`, `study_chat_schemas.py` as needed)
  2. `server/app/api/v1/settings.py` (`1522L`) -> thin aggregator + cohesive sibling modules (`settings_models.py`, `settings_providers.py`, `settings_preferences.py`, `settings_diagnostics.py` as needed)
  3. `server/app/api/v1/exams.py` (`1294L`) -> thin aggregator + cohesive sibling modules (`exams_generation.py`, `exams_submission.py`, `exams_reports.py`, `exams_schemas.py` as needed)
  4. `server/app/api/v1/bank.py` (`1173L`) -> thin aggregator + cohesive sibling modules (`bank_crud.py`, `bank_import_export.py`, `bank_review.py` as needed)
  5. `server/app/api/v1/ops.py` (`1070L`) -> thin aggregator + cohesive sibling modules (`ops_health.py`, `ops_alerts.py`, `ops_admin.py` as needed)
- Modify:
  - `server/tests/test_architecture_boundaries.py` (add `test_api_v1_file_size_ratchet()` enforcing `<= 550L` across `server/app/api/v1/` with decrease-only ratchet map for the 5 secondary legacy files: `memory.py: 919`, `devices.py: 849`, `study_chat_accept.py: 760`, `twin.py: 656`, `projects.py: 643`)
- Create:
  - `server/tests/test_api_v1_route_contract.py` (snapshot test verifying every OpenAPI route path + HTTP method set stays 100% identical before vs after split)

- [ ] **Step 1: Create clean worktree from updated `origin/dev` & capture pre-split OpenAPI route fingerprint**
  - Export exact `(path, sorted(methods))` route table from `app.main:app` BEFORE any edits and lock it in `test_api_v1_route_contract.py`.
  - Scan all imports and `monkeypatch.setattr` targets against `study_chat`, `settings`, `exams`, `bank`, `ops` in `server/tests/`.

- [ ] **Step 2: Add API v1 ratchet test to `test_architecture_boundaries.py` (Red)**
  - Enforce `<= 550L` on all files in `server/app/api/v1/` except the 5 secondary legacy files locked at exact current lines.
  - Run pytest and verify FAIL on the Top-5 oversized files.

- [ ] **Step 3: Split each Top-5 router cleanly one by one, verifying targeted tests after each file**
  - Preserve original `router = APIRouter(...)` in each entry file using `router.include_router(...)`, preserving exact URL prefixes, dependencies, response models, status codes, and test-referenced helper exports.
  - Ensure zero circular imports and zero files `> 550` lines.

- [ ] **Step 4: Run full verification (OpenAPI route contract + architecture boundaries + isolated PG16 backend tests)**
  ```powershell
  D:/agent-interview/server/.venv/Scripts/python.exe -m pytest server/tests/test_architecture_boundaries.py server/tests/test_api_v1_route_contract.py -q --tb=short
  ```
  - Run full isolated PG16 backend pytest locally (if Docker PG16 running) and verify 100% green on GitHub Actions CI.

- [ ] **Step 5: Independent read-only review + Push PR + Wait for green GitHub CI + Merge to `dev`**
  - Dispatch independent read-only review on full diff, fix any issues, verify CI green, merge to `dev`, `git fetch origin dev`.

---

### Task 5: Campaign 1 Integration Verification & Consolidated Report

**Files:**
- Create: `D:/agent-interview/.agent-runs/weekend-20261219/CAMPAIGN1_REPORT.md`
- Update/Initialize: `D:/agent-interview/.agent-runs/weekend-20261219/MONDAY_BRIEF.md` (Campaign 1 section complete; Campaign 2/3 marked pending)

- [ ] **Step 1: Verify clean `origin/dev` HEAD contains all Campaign 1 PRs (`1B`, `1C-1`, `1C-2`, plus spec/plan docs)**
- [ ] **Step 2: Clean up temporary campaign worktrees cleanly while preserving `.agent-runs/weekend-20261219/` evidence & screenshots**
- [ ] **Step 3: Write `CAMPAIGN1_REPORT.md` and seed `MONDAY_BRIEF.md` with exact SHAs, PR links, verified test counts, before/after UX polish table, and zero unverified claims.**
