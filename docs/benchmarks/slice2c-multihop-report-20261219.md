# Slice 2C Multi-Hop Long-Term Memory Breakthrough Report (Zero-Neo4j Pareto Reversal)

- **Date (UTC):** `2026-12-19`
- **Raw Held-Out Receipt:** [`slice2c-multihop-eval-20261219.json`](./slice2c-multihop-eval-20261219.json)
- **Frozen Prior Baselines (Unmodified, Apples-to-Apples SHA-256 Locks):**
  - [`slice2-memory-blind-20261219.json`](./slice2-memory-blind-20261219.json) (`blind_sha256=17d28da5...`)
  - [`slice2-memory-public-20261219.json`](./slice2-memory-public-20261219.json) (`longmemeval_sha256`, `locomo_sha256`)
- **Total Cumulative Weekend BYOK Ledger Spend After Run:** **¥15.0350 CNY** / ¥1,500.00 hard fuse (**1.00%** of fuse; `0` degraded cases across all 960 QA + 960 judge evaluations in the final receipt).

---

## 1. Problem Statement & Honest-Ruler Isolation Protocol

In Slice 2B (`aa26bffa`), pruning 30+ legacy heuristics lifted in-domain `BLIND_TEST` QA to `100.0%` and `LoCoMo` QA by `+12.5pp–+13.8pp`, but exposed a real multi-hop trade-off on **`LongMemEval-S`**:
- Flagship QA dropped **`79.0% → 71.0%`** because the single flat cutoff (`0.14`) pruned secondary multi-session (`AllEv@5 0.958 → 0.736`) and temporal-reasoning (`0.839 → 0.649`) evidence chunks whose single-query cross-encoder probabilities were diluted across multiple events.

To fix this **without post-hoc tuning on locked test sets** and **without adding Neo4j/Graphiti stateful ops tax on 2C2G ECS**, we followed a strict zero-leakage calibration protocol:
1. Built an isolated 80-item **`DEV_MULTIHOP_80`** calibration set (40 disjoint `LongMemEval-S` + 40 disjoint `LoCoMo` queries sampled from the unused complement of `longmemeval_s_cleaned.json` and `locomo10.json` with hard `0%` ID/question overlap assertions against `slice2_public_eval_180.json`), combined with existing in-domain `DEV_40` = **120 isolated DEV queries**.
2. Audited `ranking.py` / `budget_assembler.py` / `auto_recall.py`, ablated every candidate mechanism strictly on the 120-query isolated DEV set, locked production parameters, and ran **one-shot evaluation** on the **exact same SHA-256 locked 240-item held-out suite** (`BLIND_TEST 60` + `LongMemEval-S 100` + `LoCoMo 80`) executing **actual production code**.

---

## 2. Three Root Causes Discovered & Validated on Isolated 120-Query DEV

1. **Stage-1 Pre-Rerank Stopword Swamping (`ranking.py:271` — 0ms / ¥0):**
   - Previous Stage-1 shortlist scored `cos + 0.15 * hits` (`Top-24`) using unbounded substring matching, where short English stopwords (`in`, `on`, `at`, `did`, `may`) matched inside unrelated words (`thinking`, `month`, `Saturday`) and Chinese 2-grams added up to `+3.60`, swamping `Qwen3-Embedding-4B` cosine (`[0, 1]`).
   - Replaced with word-boundary stopword-hygiene `clean_lexical_coverage` + **`RRF(dense_rank, clean_lex_rank, k=60)` at `Top-32`** (aligned 1-to-1 with `query_workspace_memories_pgvector(limit=32)`): on isolated `DEV_MULTIHOP_80`, `LME_DEV40` pool coverage hit **`100.0%`**, and `LOC_DEV40` jumped **`+6.25pp Hit@5` (`0.750 → 0.8125`)** and **`+7.55pp MRR` (`0.540 → 0.615`)**.
2. **Decoupled Two-Stage Recall Gate + Soft Per-Session Diversity (`recall_gate.py` — 0ms / ¥0):**
   - A flat scalar cutoff (`0.14`) coupled two contradictory jobs: **Query-Level OOD Gate** vs **Item-Level Secondary Support Retention**.
   - Decoupled into **`primary_cutoff = 0.16`** (query-level OOD gate on highest non-anchor item) + **`secondary_cutoff = 0.10`** (strictly above the `0.80 × √0.01 × 1.12 = 0.0896` orthogonal-distractor noise ceiling, applied only once query clears `0.16`) + **`max_per_session = 2`** with overflow backfill (cosine-MMR was tested on DEV and **pruned** because it hurt `LOC_DEV40` by `-6 to -10pp`).
   - On isolated 120-query DEV: `IN_DEV40` `R@5` `0.984 → 1.000`, `MultiHop R@5` `0.900 → 1.000`, `OOD F1` `1.000`; `LME_DEV40` `AllEv@5` `0.760 → 0.860 (+10.0pp)`, `OOD F1` `0.182 → 0.462 (+28.0pp)` with leaner average context (`3.48` vs `4.08` chunks).
3. **Zero-Regex Signal-Uncertainty-Gated Multi-Hop Decomposition (`multihop.py` — `SCMR`):**
   - Sweeping `uncertainty_ceiling ∈ {0.0, 0.20, 0.25, 0.30, 0.35, 0.45, 1.01}` on isolated 120-query DEV revealed a sharp Pareto knee at **`top1_non_anchor_score < 0.20`**:
     - Fires on **`0/32 (0.0%)` answerable in-domain queries** (`0ms` latency tax on normal queries!),
     - Matches `100%` always-on LLM decomposition (`ceil=1.01`) to 4 decimal places on `LME_DEV40` (`Hit@5 0.882 → 0.971`, `AllEv@5 0.875 → 0.953`, `multi-session 0.979`, `temporal-reasoning 0.867`), while cutting planner calls by **84%**.
   - Runs workspace-scoped, billing-isolated `AgentAdapter.complete_structured` (max 3 atomic sub-queries, `3.5s` timeout, fail-open to 0ms baseline) and fuses sub-query rankings via `0.92` damped max-score fusion.

---

## 3. One-Shot Held-Out Results on SHA-256 Locked 240 Items (Actual Production Code, 0 Degraded)

### 3.1 `LongMemEval-S` (100 items × 40–53 real distractor sessions = 27,782 chunks)

| Arm | Retrieval `Hit@5` | Retrieval `AllEv@5` | `multi-session` `AllEv@5` | `temporal` `AllEv@5` | Economy QA (`deepseek-v4-flash`) | **Flagship QA (`qwen4-max`)** | OOD Abstention (12) | Flagship Cost / 1k |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Legacy Prod (`arm2`)** | 98.86% | 96.88% | 95.83% | 83.93% | 61.0% | 79.0% | 91.7% (leaks) | ¥3.643 |
| **Slice 2B (`arm3`, flat `0.14`)** | 96.59% | 89.68% | 73.61% | 64.88% | 62.0% | 71.0% | **100.0%** | ¥2.063 |
| **Slice 2C-Fast (`arm4a`, 0ms)** | 95.45% | 93.37% (`+3.7pp`) | 89.58% (`+16.0pp`) | 67.26% (`+2.4pp`) | **63.0%** (`100%` OOD) | **79.0%** (`+8.0pp` vs 2B, ties Legacy) | **100.0%** | ¥1.851 (`-49.2%` vs Legacy) |
| **Slice 2C-Full (`arm4b`, SCMR)** | **97.73%** | **96.21%** (`+6.5pp`) | **97.92%** (`+24.3pp`) | **77.98%** (`+13.1pp`) | **62.0%** (`100%` OOD) | **81.0%** (`+10.0pp` vs 2B, **`+2.0pp` beats Legacy!**) | **100.0%** (12/12) | **¥1.794** (**`-50.8%` vs Legacy!**) |

- **Gating Efficiency on `LongMemEval-S`:** Signal-uncertainty gate (`top1 < 0.20`) triggered on only **`15/100` (15.0%)** queries (`9/100` decomposed into multi-hop sub-queries, planner p50 `1,066ms`); **85% of queries paid `0ms` extra latency** and average context stayed lean (`3.84` chunks vs `5.0` legacy).

### 3.2 Locked In-Domain `BLIND_TEST` (60 items, Chinese, Zero Overlap with DEV)

| Arm | `Recall@1` | `Recall@5` | `MRR` | `OOD F1` | Composite Obj | Economy QA | **Flagship QA** | Flagship Cost / 1k |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Legacy Prod (`arm2`)** | 0.6771 | 1.0000 | 0.8576 | 0.9091 | 0.9462 | 98.33% | 98.33% | ¥1.613 |
| **Slice 2B (`arm3`, flat `0.14`)** | 0.8021 | 1.0000 | 0.9340 | **1.0000** | **0.9502** | **100.0%** | **100.0%** | ¥1.478 |
| **Slice 2C-Fast (`arm4a`, 0ms)** | **0.8021** | **1.0000** | **0.9340** | **1.0000** | **0.9502** | 96.67% (`0` miss) | **100.0%** (60/60) | **¥1.384** (`-6.4%` vs 2B) |
| **Slice 2C-Full (`arm4b`, SCMR)** | **0.8021** | **1.0000** | **0.9340** | **1.0000** | **0.9502** | 96.67% (`100%` OOD, `0` miss) | **100.0%** (60/60) | **¥1.415** (`-4.3%` vs 2B) |

- **Gating Efficiency on `BLIND_TEST`:** Triggered on `12/60` (20.0%) — exclusively the 12 OOD queries (`1/60` decomposed); **`0/48` (0.0%) answerable in-domain queries incurred any decomposer call**.

### 3.3 Public `LoCoMo` (80 items across 10 multi-session conversations)

| Arm | Retrieval `Hit@5` | `multi_hop` `Hit@5` / `AllEv@5` | `open_inference` `Hit@5` | Economy QA | **Flagship QA** | OOD Abstention | Flagship Cost / 1k |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Legacy Prod (`arm2`)** | 59.38% | 45.0% / 25.2% | 25.0% | 53.75% | 60.00% | 93.75% | ¥2.407 |
| **Slice 2B (`arm3`, flat `0.14`)** | **78.12%** | 70.0% / 48.8% | 37.5% | **67.50%** | **72.50%** | 93.75% | ¥2.230 |
| **Slice 2C-Fast (`arm4a`, 0ms)** | 76.56% | **75.0% / 50.3%** | **50.0%** | 63.75% | 71.25% | 93.75% | ¥1.574 |
| **Slice 2C-Full (`arm4b`, SCMR)** | 76.56% | **75.0% / 50.3%** | **50.0%** | 61.25% | **72.50%** | 93.75% | **¥1.538** (**`-36.1%` vs Legacy!**) |

---

## 4. Honest Trade-Off Ledger (Disclosed Without Post-Hoc Test Tuning)

1. **`LoCoMo` `temporal` / `single_hop` Minor Retrieval Dip & Economy Sensitivity:** While Slice 2C lifted `LoCoMo multi_hop` (`Hit@5 70% → 75%`, `AllEv@5 48.8% → 50.3%`) and `open_inference` (`37.5% → 50.0%`) and held Flagship QA at **`72.50%`** (`-36.1%` cost vs Legacy), `LoCoMo temporal` retrieval dipped (`93.75% → 81.25%`) and `single_hop` dipped (`90% → 85%`) under `max_per_session=2` + `RRF@32`, contributing to Economy (`deepseek-v4-flash`) QA moving from `67.50%` to `61.25%–63.75%` (including 3 Economy adversarial OOD leaks vs Flagship `93.75%`). Similarly on `BLIND_TEST`, Economy had `2/60` generation-only hallucinations (`0` retrieval misses) under slightly richer `3.3`-chunk context (`96.67%` vs Flagship `100.0%`). Per our Honest-Ruler protocol, we **did not** post-hoc tweak parameters on locked test sets.
2. **Locked 520-Char Fixture Ceiling on `single-session-assistant`:** Both Slice 2B and Slice 2C kept `slice2_public_eval_180.json` byte-identical (SHA-256 locked). Long assistant tables/schedules remain truncated at 520 chars inside the benchmark fixture (`100.0%` retrieval yet `25.0%` QA, 3/12, across all arms on `single-session-assistant`), meaning real unconstrained production `LongMemEval-S` ceiling is higher than the `81.0%` reported here.
3. **Why Neo4j / Graphiti Still Fails ROI on 2C2G ECS:** With **`LongMemEval-S` Flagship at `81.0%` (`multi-session AllEv@5 97.9%`, `-50.8%` cost)**, **`BLIND_TEST` Flagship at `100.0%` (`Recall@5 100.0%`)**, and **`LoCoMo` Flagship at `72.5%` (`-36.1%` cost)**, lightweight PostgreSQL + `pgvector` + Two-Stage Gate + Confidence-Gated Multi-Hop Decomposition (`SCMR`) resolves the Slice 2B multi-session bottleneck with **zero extra stateful infrastructure**. Revisit an external graph store only if production telemetry shows `> 15%` 3-hop+ entity-chain failures on a `>= 4C8G` topology.

---

## 5. Reproducibility

```bash
cd server && python -m acceptance.slice2c_multihop_eval --output ../.agent-runs/benchmarks/slice2c-multihop-eval-20261219.json
```
