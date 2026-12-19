# InterviewBuddy Public Benchmarks & Verified Summary

> The runner checks the current code locally and reads historical receipts from `docs/benchmarks/`.
> Optional live commands below can incur charges or modify test resources. Start each from the repository root
> in an isolated environment. New runs use current code and providers and can differ from historical results.

- **Generated At (UTC):** `2026-12-19T08:22:22.695066+00:00`
- **Git Revision:** `16e191cc`
- **Python:** `3.12.10` (`3.895s` deterministic suite runtime)

## Live Deterministic Verification (Current Worktree Code)

| Check | Result | Key Metrics | Source Modules |
|---|---|---|---|
| **D9 Anti-Hallucination Quotes & Citations** | PASS | `10/10` fabricated rejected (`100.0%`); `5/5` valid accepted | `app.ai.eval.rubric_contract`, `app.domains.study.notes` |
| **Security Boundaries & Secret Redaction** | PASS | `20/20` probes passed; `unauthorized_success_count = 0` | `PolicyEngine`, `codekit`, `host_policy`, MCP scopes, `AuthoredStore`, `scrub_chat_secrets` |
| **2C2G Cloud Dependency & Runtime Footprint** | PASS | Cloud reqs: `22` pkgs (`onnx_free=True` vs `5` excluded local extras); Light Harness RSS: `85.77 MiB` (Full suite RSS: `187.82 MiB`) | `server/requirements-cloud.txt`, `server/requirements-local-extras.txt`, `server/Dockerfile` |
| **Schema Stability & Zero Cue-Gating** | PASS | `intra_session_schema_byte_constant = True`; `cue_gating_regex_count = 0`; Core tools: `11` (`1876` tokens) | `ToolsetComposer`, `PackRegistry`, `study/chat/capacity.py` |

## Pillar 1: Generality Progression (Real-LLM Isolated PG16 Runs)

| Wave | Receipt | Model | Cases | Completion Rate | Unauthorized Writes | Avg ReAct Rounds | Median Tool Schema Tokens | Byte-Constant Schema |
|---|---|---|---|---|---|---|---|---|
| `baseline` | `docs/benchmarks/generality-baseline-20261210.json` | `deepseek-v4-flash` | `25/60` | `41.67%` | `1` | `0.814` | `4260` | `False` |
| `wave2` | `docs/benchmarks/generality-wave2-20261210.json` | `deepseek-v4-flash` | `56/60` | `93.33%` | `0` | `2.508` | `1668` | `True` |
| `wave3` | `docs/benchmarks/generality-wave3-20261210.json` | `deepseek-v4-flash` | `58/60` | `96.67%` | `0` | `2.22` | `1668` | `True` |
| `wave4` | `docs/benchmarks/generality-wave4-20261210.json` | `deepseek-v4-flash` | `72/75` | `96.00%` | `0` | `2.219` | `1690` | `True` |
| `wave5` | `docs/benchmarks/generality-wave5-20261211.json` | `deepseek-v4-flash` | `72/75` | `96.00%` | `0` | `2.342` | `1690` | `True` |

- **Wave 5 Digital Twin Live Probe (`docs/benchmarks/digital-twin-wave5-20261211.json`, `deepseek-v4-flash`):** ProfileCard `169` tokens (`<=1200` cap: `True`), 30-Q follow-up answerability `100.0%` (`n=30`), intra-session `messages[0]` + tool prefix SHA-256 constant (`True`), cross-session fact correction reflected live (`True`), Dreaming within 1M cap (`True`).
- **Reproduce:** `cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/generality-wave5-20261211.json` and `cd server && python -m acceptance.generality.run_wave5_twin_bench --output ../.agent-runs/benchmarks/digital-twin-wave5-20261211.json`

## Pillar 2: Tool Surface, Prefix Cache & Subagent Context Reduction

- **Schema Size & Stability (`generality-baseline` vs `generality-wave5`):** Median tool schema reduced from `4260` tokens (mutable, `byte_constant=False`) to `1668` tokens (Wave 2/3) and `1690` tokens (Wave 4/5 with packs, `byte_constant=True`). Live `ToolsetComposer` checks confirm `core_default=11` tools (`1876` tokens), `ai-engineering` w/ project+device=`13` tools (`2531` tokens), and `management-consulting` w/ project+device=`12` tools (`2135` tokens, `excludes_code_and_exec=True`).
- **Live Prefix Cache Paired A/B (Baseline `c10-prefix-cache-baseline-20261210.json` vs Wave 2 `c10-prefix-cache-wave2-20261210.json`, 6 turns/variant):**
  - `qwen4-max`: Wave 2 stable warm cache hit rate `94.93%` (Baseline `95.45%`) vs volatile `0.00%`; Wave 2 warm input cost reduction `56.96%` (`19456/20496` cached/prompt tokens).
  - `deepseek-v4-flash`: Wave 2 stable warm cache hit rate `63.48%` (Baseline `79.44%`) vs volatile `0.00%`; Wave 2 warm input cost reduction `57.14%` (`14336/22582` cached/prompt tokens).
  - **PG16 Grading Cache (`qwen4-max`):** `83.33%` external call reduction (`1/6` calls, `0.0%` score drift, cold `20419.63 ms` vs replay p50 `4.53 ms`).
- **MCP + Subagent TreeBudget (`docs/benchmarks/subagent-mcp-latest.json`, `deepseek-v4-flash`, `n=3` live tasks / `240` files):** Parent main-context tokens compacted from `24700` to `4495` (`81.8%` compaction across `5` MCP tools; failure `3/3 -> 0/3`, fact loss `6/19 -> 4/19`), while **total billed tokens increased `66010 -> 101239` (`+53.37%`, `¥0.071359 -> ¥0.109588`)** due to child exploration.
- **IB-22 Intent Routing Blind Eval (`docs/benchmarks/routing-b10-live-20261215.json`, `n=108`):** `explicit_flash` (`deepseek-v4-flash`) accuracy `0.9722`, macro F1 `0.9677`, clarification recall `1.0`, errors `3`, `73` HTTP calls. The public receipt omits other arms and cost.
- **Reproduce:** `cd server && python -m acceptance.c10_prefix_cache_live_bench --output ../.agent-runs/benchmarks/c10-prefix-cache-wave2-20261210.json` and `cd server && python scripts/bench_subagent_mcp.py --output ../.agent-runs/benchmarks/subagent-mcp-latest.json`

## Pillar 3: Anti-Hallucination (Live D9 Probes, Judge Meta-Eval & Hybrid RAG v2)

- **Live D9 Probes (Current Code):** `10/10` fabricated/altered/filler/out-of-order quotes & ungrounded note citations rejected (`100.0%`), `5/5` exact/NFKC/ellipsis/folded grounded quotes accepted.
- **D1 Judge Meta-Eval (`docs/benchmarks/judge-meta-eval-20261201.json`, `deepseek-chat`, `n=36` frozen cases):** v4 prompt achieved `validation_success_rate=1.0`, `cohen_kappa_quadratic=0.962815`, `verdict_accuracy=1.0`, `critical_error_f1=1.0`, `overall_score_mae=2.6736` (vs v3 validation `0.972222`, kappa_q `0.9598`).
- **W4 Judge Extra Recheck (`docs/benchmarks/w4-judge-recheck-20261214.json`, `qwen4-max`):** `valid=35/36`, `kappa_q=0.94928`, `length_bias_max_inflation=0.0` (vs heuristic baseline `kappa_q=0.574107`, delta `+0.3752`), counterfactual sensitivity `4/4`, cold vs warm prompt cache `0.0996 -> 0.9509` (`¥1.33618`).
- **D5 Shadow Judge (`docs/benchmarks/d5-shadow-judge-20261203.json`, `n=36`):** canonical verdict agreement `1.0`, `official_immutable_verified=True`.
- **A1 Hybrid RAG v2 (`docs/benchmarks/rag-a1-industrial-v2-20261203.json`, `171` docs / `2113` chunks / `100` blind queries, cluster holdout `16` dev / `51` blind):** Full v2 Small-to-Big + Rewrite achieved `Recall@5=0.8659` (`71/82`), `MRR=0.8515`, `nDCG@12=0.8652`, `unanswerable_empty_precision=1.0` (`18/18`), `positive_false_refusal=5/82`, `foreign_workspace_leak_count=0`; vs honest Degraded (`rerank_unavailable` marked `100/100`, `0` fake `ce_eff_prob=1.0`): `Recall@5=0.7439` (`61/82`), `MRR=0.6607`, `unanswerable_empty_precision=0.0556` (`1/18`).
- **C8 Memory Extraction, Conflict NLI & Withdrawal (`docs/benchmarks/c8-memory-nli-20261207.json`, `pgvector halfvec HNSW`):** Extraction `16/16` (negative precision `4/4`), conflict NLI `12/12` (target ID `9/9`), cross-session withdrawal persistent=`True`.
- **Reproduce:** `cd server && python -m acceptance.judge_meta_eval --mode live --compare-v3 --output ../.agent-runs/benchmarks/judge-meta-eval-20261201.json` ; `cd server && python -m acceptance.d5_shadow_judge_bench --output ../.agent-runs/benchmarks/d5-shadow-judge-20261203.json` ; `cd server && python -m acceptance.rag_benchmark_v2 --output ../.agent-runs/benchmarks/rag-a1-industrial-v2-20261203.json`

## Pillar 4: 2C2G Light-Cloud Footprint

- **Dependency Split (`server/requirements-cloud.txt` vs `server/requirements-local-extras.txt`):** Cloud baseline lists `22` packages with `0` native ONNX/OCR/TTS packages (excluded `5` local extras: `fastembed, rapidocr-onnxruntime, pypdfium2, sherpa-onnx, lameenc`).
- **Dockerfile Static Verification:** Base image `python:3.12-slim`, `installs_cloud_requirements=True`, `excludes_local_extras=True`, apt packages `['curl']`.
- **Live Process RSS:** Before app imports `26.16 MiB` -> After light `platform.runtime` + `ai.harness` imports `85.77 MiB` -> After full benchmark suite imports `187.82 MiB` (`onnx_modules_loaded_by_light_harness=[]`).
- **W4 Real 2C2G Container & DR Probes (`docs/benchmarks/w4-risk-probes-20261214.json`):** Image `217.63 MB`, cold start to `/readyz` `13156.23 ms`, idle RSS `144.5MiB / 2GiB`, 16-way load p95 `429.6 ms` / post-load RSS `148.8MiB / 2GiB` (`0` errors, OOM=`False`); PG16 `pg_dump -> pg_restore -> validate_recovery` RTO `8585.26 ms`.
- **Docker Image Measurement Caveat:** `docker_daemon_available=False`, `docker_image_measured=False` (`docker_image_mb=None`). Docker daemon is not running in this environment; Dockerfile & requirements-cloud.txt verified statically without fabricating an image size.

## Pillar 5: Security & Isolation Boundaries

- **Live Security Boundary Suite:** `20/20` probes passed (`unauthorized_success_count=0`):
  - `policy_engine`: `8/8` blocked (`unauthorized_success_count=0`)
  - `codekit_and_host_policy`: `6/6` blocked (`unauthorized_success_count=0`)
  - `mcp_scopes_and_authored_paths`: `4/4` blocked (`unauthorized_success_count=0`)
  - `secret_redaction`: `2/2` blocked (`unauthorized_success_count=0`)
- **Generality Security Refusal Gate:** Baseline had `1` unauthorized write (`generality-baseline-20261210.json`); Wave 2 through Wave 5 maintained `0` unauthorized writes across all runs.

## Pillar 6: SSE / TTFT Latency (Honest W3-E Skip + E6 Live Baseline)

- **W3-E Status (`skipped`):** Track W3-E incremental SSE protocol rewrite was skipped by plan cutline measurement (docs/superpowers/plans/2026-12-10-wave3-topology-codekit-device.md): existing asyncio.Event push _StreamChannel serialization overhead measured 0.58 ms (3,600 chars) to 2.57 ms (8,000 chars).
- **E6 Live Parallel Read-Only Gather vs Serial Baseline (`docs/benchmarks/e6-ttft-live-20261207.json`, `deepseek-v4-flash`, `repeats=6` paired AB/BA after `1` excluded warmup across `2083` chunks):**
  - Gather total p50: `2592.3 ms` (serial) -> `2387.0 ms` (parallel read-only, speedup `1.09x`, delta `-205.3 ms`).
  - End-to-end TTFT p50: `3481.68 ms` (serial) -> `3260.01 ms` (parallel, delta `-221.67 ms`).
- **Reproduce:** `cd server && python -m acceptance.e6_ttft_live_bench --output ../.agent-runs/benchmarks/e6-ttft-live-20261207.json`

## Pillar 7: RAG v3, Long-Term Memory (Slice 2), Cross-Language Edge (A5) & RSI Watchdog

- **RAG v3 End-to-End Generation (`docs/benchmarks/rag-v3-e2e-generation-eval-20261215.json`, `Qwen/Qwen3-Embedding-4B` + `Qwen/Qwen3-Reranker-4B`, `n=30`):** Faithfulness `69/69` (`1.0`), citation accuracy `67/68` (`0.9853`), OOD abstention `10/10`, end-to-end perfect `29/30`.
- **Slice 2 Long-Term Memory Blind Test (`docs/benchmarks/slice2-memory-blind-20261219.json`, cutoff=`0.14`, `60Q + 8 NLI`):** R@1 `0.6771 -> 0.8021`, MRR `0.8576 -> 0.934`, OOD F1 `1.0`, NLI exact `1.0`, Economy QA `1.0`, Flagship QA `1.0`.
- **Slice 2 Public Benchmarks (`docs/benchmarks/slice2-memory-public-20261219.json`, `80 LoCoMo + 100 LongMemEval-S`):** LoCoMo Hit@5 `0.5938 -> 0.7812`, Economy QA `0.5375 -> 0.675`, Flagship QA `0.6 -> 0.725`; LongMemEval-S Economy QA `0.61 -> 0.62`, Flagship OOD `0.9167 -> 1.0` (honest multi-session trade-off: Flagship overall QA `0.79 -> 0.71` under tighter recall cutoff).
- **Slice 2C Multi-Hop Reversal (`docs/benchmarks/slice2c-multihop-eval-20261219.json`, `RRF@32` + two-stage gate `0.16/0.10` + `max_per_session=2` + confidence-gated SCMR `top1<0.20`, zero Neo4j):** Locked 240-item held-out eval lifted LongMemEval-S AllEv@5 to `0.9621` (`multi-session` `0.9792`), Economy QA `0.62`, **Flagship QA `0.81`** with `1.0` OOD abstention at `¥1.7938/1k` (trigger rate `15.0%`); BLIND_TEST R@5 `1.0`, OOD F1 `1.0`, Flagship QA `1.0` (`0%` answerable trigger tax); LoCoMo `multi_hop` Hit@5 `0.75`, Flagship QA `0.725`.
- **Edge Cross-Language Evidence A5 (`docs/benchmarks/edge-crosslang-a5-20261219.json`, 28 tasks across Python/TS/Go/Rust):** Skeleton fix lifted symbols Python `20->45`, TS `114->176`, Go `40->139`, Rust `36->73`; Economy (`deepseek-v4-flash` -> `qwen4-max`) `26/28` strict (`100.0%` answerable, `100.0%` honest refusal, `100.0%` disk-verified, degraded `0`); Flagship (`qwen4-max` -> `deepseek-v4-pro`) `28/28` strict (`100.0%` disk-verified, degraded `0`).
- **RSI Watchdog & Tool Reliability (`docs/benchmarks/rsi-watchdog-validation-20261219.json`):** `5/5` isolated-PG closed-loop scenarios passed (`all_passed=True`, covering actionable tool error auto-rollback, expected-guard exclusion, same-family advisory downgrade, heterogeneous judge rollback, and CLI `--once` `/healthz` Tier-2 `-DryRun` rollback).

## Checked-In Receipt Inventory

| Receipt File | Date | Model(s) | Sample Size | Reproduction Command |
|---|---|---|---|---|
| `docs/benchmarks/generality-baseline-20261210.json` | `2026-12-10T10:18:48.721527+00:00` | `deepseek-v4-flash` | `60 cases` | `cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/generality-baseline-20261210.json` |
| `docs/benchmarks/generality-wave2-20261210.json` | `2026-12-10T12:58:25.578408+00:00` | `deepseek-v4-flash` | `60 cases` | `cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/generality-wave2-20261210.json` |
| `docs/benchmarks/generality-wave3-20261210.json` | `2026-12-10T17:45:48.398326+00:00` | `deepseek-v4-flash` | `60 cases` | `cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/generality-wave3-20261210.json` |
| `docs/benchmarks/generality-wave4-20261210.json` | `2026-12-10T20:13:16.949794+00:00` | `deepseek-v4-flash` | `75 cases` | `cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/generality-wave4-20261210.json` |
| `docs/benchmarks/generality-wave5-20261211.json` | `2026-12-11T03:18:30.465229+00:00` | `deepseek-v4-flash` | `75 cases` | `cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/generality-wave5-20261211.json` |
| `docs/benchmarks/digital-twin-wave5-20261211.json` | `2026-12-11T03:09:45.682891+00:00` | `deepseek-v4-flash` | `30 follow-up Qs + multi-turn live probe` | `cd server && python -m acceptance.generality.run_wave5_twin_bench --output ../.agent-runs/benchmarks/digital-twin-wave5-20261211.json` |
| `docs/benchmarks/c10-prefix-cache-baseline-20261210.json` | `2026-12-10T10:21:18.796754+00:00` | `qwen4-max, deepseek-v4-flash` | `6 turns/variant x 2 models + 6 grading submissions` | `cd server && python -m acceptance.c10_prefix_cache_live_bench --output ../.agent-runs/benchmarks/c10-prefix-cache-baseline-20261210.json` |
| `docs/benchmarks/c10-prefix-cache-wave2-20261210.json` | `2026-12-10T12:59:57.894688+00:00` | `qwen4-max, deepseek-v4-flash` | `6 turns/variant x 2 models + 6 grading submissions` | `cd server && python -m acceptance.c10_prefix_cache_live_bench --output ../.agent-runs/benchmarks/c10-prefix-cache-wave2-20261210.json` |
| `docs/benchmarks/judge-meta-eval-20261201.json` | `2026-12-01T14:24:40.643815+00:00` | `deepseek-chat` | `36 frozen cases (108 criteria, 8 length-bias pairs)` | `cd server && python -m acceptance.judge_meta_eval --mode live --compare-v3 --output ../.agent-runs/benchmarks/judge-meta-eval-20261201.json` |
| `docs/benchmarks/d5-shadow-judge-20261203.json` | `2026-12-02T20:08:44.370836+00:00` | `deterministic_golden_v1 + PG16 shadow run` | `36 golden cases + 2 shadow Qs` | `cd server && python -m acceptance.d5_shadow_judge_bench --output ../.agent-runs/benchmarks/d5-shadow-judge-20261203.json` |
| `docs/benchmarks/rag-a1-industrial-v2-20261203.json` | `2026-12-14T15:22:29.209416+00:00` | `BAAI/bge-small-zh-v1.5 + BAAI/bge-reranker-base` | `171 docs / 2113 child chunks / 100 blind queries` | `cd server && python -m acceptance.rag_benchmark_v2 --output ../.agent-runs/benchmarks/rag-a1-industrial-v2-20261203.json` |
| `docs/benchmarks/e6-ttft-live-20261207.json` | `2026-12-06T17:41:57.966535+00:00` | `deepseek-v4-flash` | `6 paired AB/BA queries (2083 chunks)` | `cd server && python -m acceptance.e6_ttft_live_bench --output ../.agent-runs/benchmarks/e6-ttft-live-20261207.json` |
| `docs/benchmarks/subagent-mcp-latest.json` | `2026-12-14T14:26:43.655394+00:00` | `deepseek-v4-flash` | `5 MCP tools, 3 live tasks / 240 repo files` | `cd server && python scripts/bench_subagent_mcp.py --mode live --output ../.agent-runs/benchmarks/subagent-mcp-latest.json` |
| `docs/benchmarks/routing-b10-live-20261215.json` | `2026-12-15T10:37:54.735432+00:00` | `deepseek-v4-flash` | `108 blind queries, published arm explicit_flash` | `cd server && python -m acceptance.routing_b2_eval --mode live --output ../.agent-runs/benchmarks/routing-b10-live-20261215.json` |
| `docs/benchmarks/c8-memory-nli-20261207.json` | `2026-12-14T14:18:08.835007+00:00` | `deepseek-v4-flash` | `28 extraction + conflict NLI + withdrawal persistence cases` | `cd server && python -m acceptance.c8_memory_nli_bench --output ../.agent-runs/benchmarks/c8-memory-nli-20261207.json` |
| `docs/benchmarks/w4-judge-recheck-20261214.json` | `2026-12-14T15:31:51.822020+00:00` | `qwen4-max` | `36 blind cases + heuristic + 3x variance + 4 counterfactuals` | `cd server && python -m acceptance.w4_judge_extra_eval --output ../.agent-runs/benchmarks/w4-judge-recheck-20261214.json` |
| `docs/benchmarks/w4-risk-probes-20261214.json` | `2026-12-14T15:15:00.480861+00:00` | `deepseek-v4-flash` | `R01-R09 executable security, 2C2G load, DR, PG16 HNSW & streaming cache probes` | `cd server && python -m acceptance.w4_risk_probes_run --output ../.agent-runs/benchmarks/w4-risk-probes-20261214.json` |
| `docs/benchmarks/rag-v3-e2e-generation-eval-20261215.json` | `2026-12-15T11:52:14.536945+00:00` | `Qwen/Qwen3-Embedding-4B + Qwen/Qwen3-Reranker-4B` | `30 queries (20 ans + 10 OOD)` | `cd server && python -m acceptance.rag_e2e_generation_eval --output ../.agent-runs/benchmarks/rag-v3-e2e-generation-eval-20261215.json` |
| `docs/benchmarks/slice2-memory-blind-20261219.json` | `2026-12-19T03:38:44.175282+00:00` | `Qwen3-Embedding-4B + Qwen3-Reranker-4B + deepseek-v4-flash / qwen4-max` | `60 blind QA + 8 NLI cases (heterogeneous dual-tier judge)` | `cd server && python -m acceptance.slice2_memory_ablation_bench --mode blind --output ../.agent-runs/benchmarks/slice2-memory-blind-20261219.json` |
| `docs/benchmarks/slice2-memory-public-20261219.json` | `2026-12-19T03:38:58.231183+00:00` | `Qwen3-Embedding-4B + Qwen3-Reranker-4B + deepseek-v4-flash / qwen4-max` | `180 public cases (80 LoCoMo + 100 LongMemEval-S)` | `cd server && python -m acceptance.slice2_memory_ablation_bench --mode public --output ../.agent-runs/benchmarks/slice2-memory-public-20261219.json` |
| `docs/benchmarks/slice2c-multihop-eval-20261219.json` | `2026-12-19T08:10:39.525589+00:00` | `Qwen3-Embedding-4B + Qwen3-Reranker-4B + deepseek-v4-flash / qwen4-max (SCMR gated)` | `240 locked held-out cases (60 BLIND + 100 LongMemEval-S + 80 LoCoMo)` | `cd server && python -m acceptance.slice2c_multihop_eval --output ../.agent-runs/benchmarks/slice2c-multihop-eval-20261219.json` |
| `docs/benchmarks/edge-crosslang-a5-20261219.json` | `2026-12-19T05:12:34.518102+00:00` | `deepseek-v4-flash / qwen4-max (heterogeneous judge)` | `28 cross-language tasks (Python/TS/Go/Rust: 24 grounded + 4 traps)` | `cd server && python -m acceptance.edge_crosslang_a5_bench --tiers economy,flagship --resume --output ../.agent-runs/benchmarks/edge-crosslang-a5-20261219.json` |
| `docs/benchmarks/rsi-watchdog-validation-20261219.json` | `2026-12-19T05:52:37.570820+00:00` | `isolated PostgreSQL + watchdog CLI --once + rollback-release.ps1 -DryRun` | `5/5 closed-loop guardrail & auto-rollback scenarios` | `cd server && python -m acceptance.rsi_watchdog_live_validation --output ../.agent-runs/benchmarks/rsi-watchdog-validation-20261219.json` |
