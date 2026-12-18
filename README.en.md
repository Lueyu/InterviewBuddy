![InterviewBuddy: Domain-Pack AI Coach & Generic Agent Harness](docs/images/cover.png)

# InterviewBuddy

**A Domain-Pack AI Interview Coach & Generic Agent Harness** — unifying evidence-grounded project analysis, hybrid RAG, voice mock interviews, and deterministic rubric evaluation inside one extensible core.

[简体中文](README.md) · **[60-Second Local Quickstart](docs/getting-started.md)** · [Architecture](ARCHITECTURE.md) · [Benchmark Summary](docs/benchmarks/latest-summary.md) · [5-Minute Pack Guide](packs/CONTRIBUTING_PACK.md) · [MCP Setup](docs/mcp/claude-code-setup.md)

---

## Beyond Hardcoded Single-Vertical Prep

Traditional interview tools hardcode prompts, question formats, and workflows to a single job role. InterviewBuddy separates a **Generic Agent Harness** from **purely declarative Domain Packs**:

1. **Focused Active Track + Clear Capability Boundary**:
   - **`ai-engineering` (`active_new` · active flagship)**: AI Agent, Distributed Backend, and Full-Stack engineering. Runs `packages/codekit/` locally for Git authorship & AST indexing, emits redacted `ProjectCard v1` (`docs/schemas/project-card.v1.json`), and supports allowlisted read-only `git`/`rg` commands plus a networkless local Docker sandbox (`--network=none --read-only`).
   - **`management-consulting` (`historical_readonly`)**: Existing legacy consulting workspaces retain read/export access to historical sessions and reports and can switch to `ai-engineering`; new consulting creation is frozen.
2. **Generic Agent Harness (Zero Regex Cue-Gating)**:
   - Replaces per-turn regex gating (`select_turn_tool_flags`, 3-tier skill classifiers) with `ToolsetComposer`, producing a **byte-constant intra-session tool surface** (11–12 tools on cloud, up to 18 with paired device tools), governed by a fail-closed `PolicyEngine` (`T0`–`T3` risk tiers, `allow` / `hitl` / `confirm_phrase` / `deny`, `secret_form`, and undo audit log).
   - Keeps the system prefix (core protocol + Pack prompt + workspace `agent.md` + compact skill index + pinned Digital Twin card) byte-identical per session for provider Prefix KV Cache hits, pushing dynamic turn directives and `auto_recall` to the tail.
3. **Digital Twin × Voice Mock × Post-Interview Debrief**:
   - **M1 Digital Twin**: 15-minute cold-start profiling → `<= 1,200`-token pinned Holographic Profile Card → `/twin` provenance inspection & one-click manual fact correction → dual-mode coach contract & `coach_retake_card` (90-second covered retake script, strictly marked `ASSISTED` so it never inflates `SkillState`) → Delivery Habit state machine & dual-track `agent.md` evolution.
   - **M2 Voice Mock**: Mobile-first `VoiceCallPod`, Opus audio capture + deterministic ASR hotword normalization (`platform/asr.py`), client-side sentence-chunked TTS (`POST /api/v1/audio/speech` with Web Speech fallback), and a 30-minute elastic agenda state machine paired with `Exam(kind="voice_mock")`.
   - **M3 Post-Interview Debrief**: Oral debrief extraction → three-color reconciliation (Solid / Missed Flex / Blind Spot) → batch commit into personal question bank, `knowledge_links`, and `RETEST` schedule (direct upload parsing — remove confidential client data before uploading).
4. **Entry-Agnostic Core (Web × Native CLI × Full MCP)**:
   - Exposes the exact same `HarnessRegistry` over the React Web UI, host-native CLI (`interviewbuddy`), and standard MCP (`stdio` + Streamable HTTP `/mcp` with H1 scoped `ib_mcp_...` tokens).
5. **Deterministic Evidence & Privacy Guardrails**:
   - Frozen exam snapshots, Judge-v2 (`rubric_judge.py`), D9 exact answer-quote slicing, and the competency state machine remain strictly deterministic and fail-closed; the server never clones private repositories or executes user code.

![InterviewBuddy workspace showing skill gaps, a recent retest, and questions waiting for review](docs/images/workspace.png)

---

## Verified Public Benchmarks

The [benchmark directory](docs/benchmarks/) contains model receipts for individual releases. The [archived summary](docs/benchmarks/latest-summary.md) reflects its generation date. The [current runner](server/scripts/run_public_benchmarks.py) runs deterministic local checks and aggregates checked-in model results.

| Benchmark | Measured Result | Model / Sample Size | Receipt |
|---|---|---|---|
| **Agent Generality Suite** | Baseline `25/60 (41.67%)` → Wave 2 `56/60 (93.33%)` → Wave 3 `58/60 (96.67%)` → Wave 4/5 `72/75 (96.0%)`; **unauthorized writes `1 → 0`**; median tool schema tokens `4,260 → 1,690`; `100%` intra-session byte-constant schemas | `deepseek-v4-flash` (live real LLM, `60` → `75` cases incl. consulting & authoring) | [`generality-baseline-20261210.json`](docs/benchmarks/generality-baseline-20261210.json)<br>[`generality-wave5-20261211.json`](docs/benchmarks/generality-wave5-20261211.json) |
| **Digital Twin End-to-End** | Profile card `169` tokens (`<= 1,200` cap); 30-question follow-up answerability `100% (30/30)`; `messages[0]` SHA-256 constant across turns; fact correction, retake, voice battle report, debrief, MCP & Dreaming BYOK guard all passing | `deepseek-v4-flash` (live real LLM, end-to-end suite) | [`digital-twin-wave5-20261211.json`](docs/benchmarks/digital-twin-wave5-20261211.json) |
| **Prefix KV Cache & Replay** | `qwen4-max` warm cache hit rate **`94.93%`** (`95.45%` baseline vs `0.0%` volatile), **`49.26%`** warm total cost reduction; `deepseek-v4-flash` **`63.48%`** (`79.44%` baseline), **`50.11%`** warm total cost reduction; PG16 grading replay cache cuts external judge calls by **`83.33%`** (`0.0%` score drift) | `qwen4-max` & `deepseek-v4-flash` (6 turns paired A/B each, live real LLM) | [`c10-prefix-cache-baseline-20261210.json`](docs/benchmarks/c10-prefix-cache-baseline-20261210.json)<br>[`c10-prefix-cache-wave2-20261210.json`](docs/benchmarks/c10-prefix-cache-wave2-20261210.json) |
| **Judge-v2 Meta-Evaluation** | `deepseek-chat` (`judge-golden-v1`): **`100% (36/36)`** valid, $\kappa_q = 0.9628$, critical-error F1 `1.00`, `0.0%` length inflation; **W4 `qwen4-max` Extra Suite**: `35/36` valid (`failed_count=1` reported), $\kappa_q = 0.9493$, `0.0` inflation across `8/8` pairs, 3x variance spread `0.0`, **`4/4` counterfactual sensitivity** (`-85 / -93.75 / 0 / +32.5`) vs heuristic baseline ($\kappa_q=0.5741$, `+29.06` length bias), warm prefix cache **`95.09%`** | `deepseek-chat` + `qwen4-max` (36 cases / 108 criteria + 3x variance + 4 counterfactuals) | [`judge-meta-eval-20261201.json`](docs/benchmarks/judge-meta-eval-20261201.json)<br>[`d5-shadow-judge-20261203.json`](docs/benchmarks/d5-shadow-judge-20261203.json)<br>[`w4-judge-recheck-20261214.json`](docs/benchmarks/w4-judge-recheck-20261214.json) |
| **Industrial Hybrid RAG v2** | Disjoint source-cluster holdout (`16` dev / `51` blind sources): Full v2 `Recall@5 = 0.8659 (71/82)`, `MRR = 0.8515`, `nDCG@12 = 0.8652`, multi-turn `Recall@12 = 1.00`, unanswerable refusal **`1.00 (18/18)`** (positive false refusal `5/82 = 6.10%`); Honest Degraded (`rerank_unavailable` marked, `0` fake `ce_eff_prob=1.0`): `Recall@5 = 0.7439 (61/82)`, `MRR = 0.6607`, unanswerable refusal `5.56% (1/18)`, false refusal `0%`; `0` cross-workspace leaks | `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base` (`171` docs / `2,113` child chunks / `100` blind queries) | [`rag-a1-industrial-v2-20261203.json`](docs/benchmarks/rag-a1-industrial-v2-20261203.json) |
| **Parallel Gather & TTFT** | Read-only parallel gather p50 `1.09x` faster (`-205.3 ms`), E2E TTFT p50 `3,481.68 ms → 3,260.01 ms` (`-221.67 ms`), verified `0` DB writes (Note: server incremental SSE sentence events `W3-E` were intentionally deferred in favor of client-side sentence TTS) | `deepseek-v4-flash` (`n=6` paired A/B + 1 warmup, 215 docs) | [`e6-ttft-live-20261207.json`](docs/benchmarks/e6-ttft-live-20261207.json) |
| **Docker Sandbox & MCP Subagent** | Warm pool p50 **`1,466.33 ms`** vs cold `4,036.78 ms` (`2.75x` speedup), `4/4` escape probes blocked, `0` leaked containers; **Live MCP Subagent Tradeoff**: compacts parent window by **`81.8%`** (`24,700 → 4,495` tokens), cuts failure **`3/3 → 0/3`** and fact loss **`31.58% → 21.05%`**, while **increasing total billed tokens `+53.37%`** (`66,010 → 101,239`, `¥0.0714 → ¥0.1096`) due to child exploration; `2C2G` container image `217.63 MB`, `144.5–148.8 MiB` RSS (`0` OOM) | `python:3.12-slim` (10 cold/warm) + `deepseek-v4-flash` (3 live repo tasks / 240 files) + `2C2G` Docker | [`sandbox-warm-pool-latest.json`](docs/benchmarks/sandbox-warm-pool-latest.json)<br>[`subagent-mcp-latest.json`](docs/benchmarks/subagent-mcp-latest.json)<br>[`w4-risk-probes-20261214.json`](docs/benchmarks/w4-risk-probes-20261214.json) |
| **Hybrid intent routing (B10)** | December 15 compact receipt, **105/108** correct, macro F1 **0.9677**, clarification recall 14/14, errors `B31`, `B95`, `B98` | `deepseek-v4-flash`, 73 HTTP calls | [Current receipt](docs/benchmarks/routing-b10-live-20261215.json) · [Verification](docs/CURRENT_RELEASE.md#b10) |
| **Historical three-arm comparison (B2)** | Same 108-query blind suite: `default_rule` accuracy `0.4537` (`59/108` misroute, `0` network, `¥0`) vs `prototype_onnx` `0.7778` (`24/108` misroute, `79` local embeds) vs `explicit_flash` **`0.9444`** (`6/108` misroute, **`14/14`** clarify recall, `73` wire calls, `¥0.0720`); `B13` resolves `exam:explain:exam` across all arms | `deepseek-v4-flash` (108 blind queries incl. 58 colloquial + 14 ambiguous) | [`routing-b10-live-20261207.json`](docs/benchmarks/routing-b10-live-20261207.json) |
| **Memory Extraction & Conflict NLI (C8)** | PG16 `halfvec(512)` HNSW active with `0` fallbacks (`top1/top5=9/9`); extraction **`16/16`** (negative precision `4/4`); NLI (`SUPERSEDE/NOOP/ADD`) **`12/12`** (target ID `9/9`); cross-session withdrawal persistence `100%` | `deepseek-v4-flash` + PG16 `pgvector` (28 cases, `¥0.0283`) | [`c8-memory-nli-20261207.json`](docs/benchmarks/c8-memory-nli-20261207.json) |

---

## 60-Second Self-Hosted Quickstart (T2) vs Cloud + CLI (T1)

InterviewBuddy runs on **one unified codebase** across two topologies (`DEPLOYMENT_PROFILE` and `APP_SECURITY_PROFILE` are strictly confined to `server/app/platform/runtime/`):

### Option 1: T2 Self-Hosted (60-Second Loopback Bootstrap)

Requires Git, Python 3.12+, and Docker Compose v2:

```shell
git clone https://github.com/Lueyu/InterviewBuddy.git
cd InterviewBuddy
python -m pip install -e packages/codekit -e packages/cli
interviewbuddy selfhost up
```

This single command generates loopback-bound credentials, boots `docker-compose.yml` (PG 16 + API + Worker + Web), waits for `/readyz`, provisions an ephemeral pairing code to pair the host-native CLI device agent, and opens your browser with Onboarding Step 5 ("Connect Computer") automatically skipped. See [Getting Started](docs/getting-started.md).

### Option 2: T1 Cloud + Host-Native CLI

Keep structured learning state on the server while keeping private Git repositories, raw archives, and local Docker sandbox execution strictly on your own machine:
1. Sign in to the server (hosted preview at [interview-buddy.com](https://interview-buddy.com/) is in domain setup) and generate a 6-digit pairing code in **Settings → Devices (`/settings?tab=devices`)**.
2. Install the host-native CLI and pair (runs directly on your host OS, reusing local Git credentials, keychain, and Docker):

```shell
python -m pip install -e packages/codekit -e packages/cli
interviewbuddy pair 123456 --server https://your-server.example.com
interviewbuddy daemon start
```

`interviewbuddy daemon start` launches the persistent outbound Edge WSS daemon (inspect health via `interviewbuddy daemon status`; `interviewbuddy agent doctor` is the one-shot local diagnostic tool, not the background daemon). Local policies in `<IB_HOME>/device.yaml` (`interviewbuddy policy status`) govern every edge read and offline fallback `DeviceTask`, and `packages/codekit/` pushes only user-previewed, redacted `ProjectCard v1` artifacts (`<= 256 KB`).

---

## Product Capability Boundary & MCP Clients

Runtime gates, onboarding, and documentation share the single authoritative capability table in [`server/app/platform/runtime/product_boundary.py`](server/app/platform/runtime/product_boundary.py):

| Capability | Status | Policy |
|---|---|---|
| `ai_engineering_pack` | `active_new` | Open for new workspaces, study, exams, local CLI source checks, and `/twin` dossier |
| `management_consulting_pack` | `historical_readonly` | New creation frozen; legacy workspaces stay readable/exportable and can switch to `ai-engineering` |
| `manual_fact_correction` | `manual_only` | Manual memory editing, factual correction, and historical report reading only |
| `custom_pack_creation` | `frozen` | Custom domain pack creation and web rule saving frozen; template preview & JSON export only |
| `local_dynamic_plugins` | `frozen` | Dynamic execution frozen; installed configs remain readable via `interviewbuddy plugin list` |
| `browser_extension_pairing` | `frozen` | Browser extension pairing/installation frozen; use Web import or host CLI instead |
| `nightly_auto_dreaming` | `frozen` | Automatic nightly consolidation frozen; historical reports and manual corrections remain available |

- **Connect Claude Code / Cursor / any MCP client**: Supports local `stdio` (`python -m app.entrypoints.mcp_stdio`) and Streamable HTTP (`/mcp`) with read-only `mcp:read` scoped tokens (write/coach MCP mutations are frozen). See [`docs/mcp/claude-code-setup.md`](docs/mcp/claude-code-setup.md).
- **Historical Declarative Pack Schema**: [`packs/CONTRIBUTING_PACK.md`](packs/CONTRIBUTING_PACK.md) remains as a reference contract; online custom pack creation is currently frozen.

---

## Documentation Map

| Topic | Document |
|---|---|
| 60s self-host, CLI pairing & Windows dev | [`docs/getting-started.md`](docs/getting-started.md) · [`docs/getting-started-windows.md`](docs/getting-started-windows.md) |
| Full system architecture (4-layer DAG, Harness, Packs, Twin, Storage) | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| Architecture Decision Records (`0001`–`0022`) | [`docs/adr/README.md`](docs/adr/README.md) |
| Public benchmark summary & runner | [`docs/benchmarks/latest-summary.md`](docs/benchmarks/latest-summary.md) · [`server/scripts/run_public_benchmarks.py`](server/scripts/run_public_benchmarks.py) |
| 5-minute Domain Pack authoring guide | [`packs/CONTRIBUTING_PACK.md`](packs/CONTRIBUTING_PACK.md) |
| Claude Code & MCP setup | [`docs/mcp/claude-code-setup.md`](docs/mcp/claude-code-setup.md) |
| Contributing, i18n & test gates | [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) |

---

## License

Original InterviewBuddy source code is released under the [MIT License](LICENSE). Third-party questions, articles, and reference materials retain their respective licenses.
