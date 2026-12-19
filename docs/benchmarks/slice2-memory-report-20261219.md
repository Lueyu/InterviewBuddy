# Slice 2 Long-Term Memory Decoupling, Heuristic Pruning & Flagship Multi-Model Benchmark Report

- **Date:** 2026-12-19
- **Baseline:** `origin/dev@a9700ff4` (post Slice 2A Zero-ORM `AutoRecallStorePort` & `embedding_model` vector isolation)
- **Raw Receipts:**
  - Stage 4 DEV Grid & Factor Ablation: [`slice2-memory-dev-20261219.json`](./slice2-memory-dev-20261219.json)
  - Stage 5A Locked In-Domain BLIND: [`slice2-memory-blind-20261219.json`](./slice2-memory-blind-20261219.json)
  - Stage 5B Public LongMemEval-S + LoCoMo (180 items): [`slice2-memory-public-20261219.json`](./slice2-memory-public-20261219.json)
- **Total Real BYOK Spend (Verified Ledger):** **¥3.3995 CNY** across 27,782 embedded memory chunks (`Qwen/Qwen3-Embedding-4B`), 180+100 cross-encoder rerank calls (`Qwen/Qwen3-Reranker-4B`), live NLI conflict calls (`deepseek-v4-flash`), and 960 end-to-end QA + 960 strict cross-family judge calls (`1,920` LLM calls, **`0` degraded cases**).

---

## 1. Honest-Ruler Protocol & Anti-Leakage Hygiene

| Dataset | Scope & Size | SHA-256 Lock | Leakage / Anti-Fake-AI Guards |
| :--- | :--- | :--- | :--- |
| **In-Domain `DEV`** | 40 queries + 8 NLI pairs across personas `P1..P4` | `6c39d4dbf3aa` | Disjoint personas (`persona_overlap=[]`); identical `importance=0.95` on stale/fresh pairs (no confounder). |
| **In-Domain `BLIND_TEST`** | 60 queries + 8 NLI pairs across personas `P5..P10` | `17d28da57a9a` | Max DEV↔BLIND 4-gram Jaccard = **`0.1538`** (`<= 0.25`); touched strictly once after freezing production code. |
| **Public `LongMemEval-S`** | 100 stratified items (40–53 real haystack distractor sessions/item, 6 categories + 12 `_abs` traps) | `e49e4d59808b` | Raw source `longmemeval_s_cleaned.json` (`d6f21ea9d60a`), fixed `seed=20261219`. |
| **Public `LoCoMo`** | 80 stratified items across all 10 multi-session conversations (5 categories incl. 16 adversarial `cat=5`) | `b01ef4b0be10` | Raw source `locomo10.json` (`79fa87e90f04`), fixed `seed=20261219`. |
| **Heterogeneous Judging** | Economy: `deepseek-v4-flash` → **`qwen4-max`** judge<br>Flagship: `qwen4-max` → **`deepseek-v4-pro`** judge | Enforced in code | `judge_heterogeneous=True`, `degraded_cases=0` across all 12 QA suites, `tokens_used > 0`. |

---

## 2. Stage 4 — Isolated DEV 5-Arm Ablation & Brutal Complexity Pruning

Evaluated **3,888 grid configurations** strictly on `DEV` (40 queries + 8 live NLI conflict pairs) using real SiliconFlow `Qwen/Qwen3-Embedding-4B` (512-d) + `Qwen/Qwen3-Reranker-4B` under pre-committed objective `0.35·R@5 + 0.25·MRR + 0.20·FreshOverStale + 0.20·OOD_F1`.

### 2.1 Five-Arm Comparison on DEV

| Arm | Objective | Recall@1 | Recall@5 | MRR | Fresh > Stale | OOD F1 | False Rej |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Arm 0** (`lexical_floor`, local no-key) | 0.4949 | 0.4062 | 0.5312 | 0.5156 | 0.3077 | 0.5926 | 0.3438 |
| **Arm 1** (`minimal_neural`, linear CE + Dense, no decay) | 0.8639 | 0.7344 | 0.9531 | 0.8906 | 0.5385 | 1.0000 | 0.0000 |
| **Arm 2** (`legacy_prod`, 30+ magic constants, BGE 0.36 floor) | 0.9369 | 0.7656 | 0.9688 | 0.9062 | 0.9231 | 0.9333 | 0.0000 |
| **Arm 3** (`dev_calibrated` grid winner: `simple_3tier` + `flat`, `cutoff=0.10`) | **0.9768** | **0.8594** | **1.0000** | **0.9688** | **0.9231** | **1.0000** | **0.0000** |
| **Pruned Production `ranking.py`** (`pruned_production_ranking`, 2-tier imp + 3-tier decay, `cutoff=0.14`) | **0.9655** | 0.8281 | 0.9844 | 0.9453 | 0.9231 | **1.0000** | **0.0000** |
| **Arm 4** (`calibrated + live NLI`, 8/8 exact NLI) | **0.9961** | **0.8906** | **1.0000** | **0.9844** | **1.0000** | **1.0000** | **0.0000** |

### 2.2 Single-Factor Pruning Evidence (What Was Deleted vs Kept)

| Factor Tested on DEV | Variant A → Variant B | Objective Δ | Decision in Production `ranking.py` |
| :--- | :--- | :---: | :--- |
| **Legacy BGE `0.36` Floor** | `dense_floor=0.36` (`0.9565`) → `0.0` for Qwen3 (`0.9768`) | **+0.0203** (`R@5 +4.7pp`) | **PRUNED** hardcoded `_BGE_ISOTROPIC_FLOOR=0.36`; replaced with model-aware `_dense_isotropic_floor(model_id)` (`0.36` only for `bge-*`, `0.0` for isotropic models). |
| **14-Entry `_TYPE_IMPORTANCE` + `tier`/`user`/`conf` Boosts** | `legacy_type_boosts` (`0.9748`, `MRR 0.9609`) → `flat` (`0.9768`, `MRR 0.9688`) | **+0.0020** (`MRR +0.8pp`) | **PRUNED** all 14 magic floats + `tier_boost`/`user_boost`/`conf_factor`; production uses minimal 2-tier durability factor (`1.12` Durable/Anchor vs `0.90` Tactical, `±0.03` explicit tie-break) solely to preserve the `test_a6_memory_ranking.py` durable-vs-tactical invariant. |
| **14-Entry `_DECAY_PROFILE` (28 floats)** | `decay_none` (`0.8842`, `FOS 0.539`) vs `simple_3tier` (`0.9768`, `FOS 0.923`) vs `legacy_14tier` (`0.9748`) | **+0.0926** vs none; **+0.0020** vs 14-tier | **COLLAPSED** 14 pairs → 3 durability tiers: DEV grid tested Durable `(165d, 0.70)`; production sets Durable `(180d, 0.72)` alongside Anchor `(365d, 0.90)` and Tactical `(45d, 0.50)` to satisfy `test_a6_memory_ranking.py`'s `180d CareerGoal >= 0.85` contract. |
| **Cross-Encoder `sqrt(ce_prob)`** | `linear` (`0.9565`, `R@5 0.953`) → `sqrt` (`0.9768`, `R@5 1.000`) | **+0.0203** (`R@5 +4.7pp`) | **KEPT BY DATA** — `Qwen3-Reranker-4B` outputs sharp probabilities; `sqrt` widens separation between soft paraphrases (`0.04–0.15`) and hard negatives (`<0.003`). |
| **`+0.26` Additive Offset + `rel_gate` Jump + Multi-Item `_PROJECT_QUERY_RE` Floor** | `legacy_prod` (`OOD F1 0.933`, `R@1 0.766`) → continuous `0.80·√ce + 0.15·dense + 0.05·lex` (`OOD F1 1.000`, `R@1 0.859`) | **+0.0399** (`OOD F1 +6.7pp`) | **PRUNED** discontinuous offset & multi-item regex score floor; calibrated `MEMORY_RECALL_MIN_SCORE = 0.14` (pruned prod DEV `max_ood_score = 0.0973`, `min_gold_score = 0.1198` on one secondary multihop item, giving `OOD F1 = 1.0000` with `+44%` margin above worst OOD and `Recall@5 = 0.9844`; single-item fast path keeps `_PROJECT_QUERY_RE`). |

---

## 3. Stage 5A — One-Shot Locked `BLIND_TEST` (60 Queries + 8 Live NLI Pairs)

### 3.1 Retrieval & Live NLI Conflict Resolution

| Arm | Recall@1 | Recall@5 | MRR | nDCG@5 | Paraphrase MRR | Fresh > Stale | OOD F1 | False Rej |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Arm 0** (`lexical_floor`) | 0.7812 | 0.8438 | 0.8715 | 0.8389 | 0.9167 | 0.7778 | 0.9600 | 0.0208 |
| **Arm 2** (`legacy_prod`) | 0.6771 | 1.0000 | 0.8576 | 0.8891 | 0.7870 | 1.0000 | 0.9091 | 0.0000 |
| **Arm 3** (`pruned_calibrated_prod`, actual `ranking.py`) | **0.8021** (`+12.5pp`) | **1.0000** | **0.9340** (`+7.6pp`) | **0.9440** (`+5.5pp`) | **0.9444** (`+15.7pp`) | 0.8333 | **1.0000** (`+9.1pp`) | **0.0000** |
| **Arm 4** (`calibrated + live NLI`, **8/8 exact**) | **0.8646** | 0.9896 | **0.9653** | **0.9649** | **0.9722** | **1.0000** | **1.0000** | **0.0000** |

> Live NLI (`MEMORY_NLI_SYSTEM` + `deepseek-v4-flash`) achieved **16 / 16 (100.0%)** exact `(decision, target_memory_id)` accuracy across DEV (8/8) + BLIND (8/8) at ~¥0.0011/call (median `1.57s`, mean `1.74s` latency).

### 3.2 Dual-Tier End-to-End QA & Pareto Frontier (BLIND, `n=60`, 0 Degraded)

| Arm × Tier (Generator → Heterogeneous Judge) | Overall Acc | Answerable Acc | OOD Abstain | p50 / p95 Latency | Cost / 1k Queries | Error Attribution (`ret / stale / conf / gen`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Legacy Prod × Economy (`deepseek-v4-flash` → `qwen4-max`) | 98.33% | 97.92% | 100.0% | 1,163 / 2,567 ms | ¥0.5048 | `0 / 0 / 0 / 1` |
| **Calibrated Prod × Economy (`deepseek-v4-flash` → `qwen4-max`)** | **100.00%** | **100.00%** | **100.0%** | 1,219 / **2,053 ms** | **¥0.4884 (-3.2%)** | **`0 / 0 / 0 / 0`** |
| Legacy Prod × Flagship (`qwen4-max` → `deepseek-v4-pro`) | 98.33% | 100.0% | 91.67% | 1,644 / 2,970 ms | ¥1.6128 | `0 / 0 / 0 / 1` |
| **Calibrated Prod × Flagship (`qwen4-max` → `deepseek-v4-pro`)** | **100.00%** | **100.00%** | **100.0%** | **1,563 / 2,899 ms** | **¥1.4783 (-8.3%)** | **`0 / 0 / 0 / 0`** |

---

## 4. Stage 5B — Public Benchmarks (`LoCoMo` 80 + `LongMemEval-S` 100 = 180 Items)

### 4.1 Retrieval Quality Across Real Multi-Session Haystacks

| Benchmark | Arm | Hit@1 | Hit@5 | All-Ev Recall@5 | MRR | nDCG@5 | OOD F1 | False Rej |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **LoCoMo (80)** | Arm 0 (`lexical_floor`) | 0.0781 | 0.0781 | 0.0443 | 0.0781 | 0.0517 | 0.2000 | 0.4531 |
| **LoCoMo (80)** | Arm 2 (`legacy_prod`) | 0.1875 | 0.5938 | 0.5240 | 0.3378 | 0.3723 | 0.0000 | 0.0000 |
| **LoCoMo (80)** | **Arm 3 (`calibrated_prod`)** | **0.4062 (`+21.9pp`)** | **0.7812 (`+18.7pp`)** | **0.7073 (`+18.3pp`)** | **0.5628 (`+22.5pp`)** | **0.5864 (`+21.4pp`)** | 0.0000 | **0.0000** |
| **LongMemEval-S (100)** | Arm 0 (`lexical_floor`) | 0.3750 | 0.5341 | 0.4034 | 0.4330 | 0.3683 | 0.0000 | 0.0114 |
| **LongMemEval-S (100)** | Arm 2 (`legacy_prod`) | **0.9545** | **0.9886** | **0.9688** | **0.9697** | **0.9352** | 0.0000 | 0.0000 |
| **LongMemEval-S (100)** | **Arm 3 (`calibrated_prod`)** | 0.9432 | 0.9659 | 0.8968 | 0.9517 | 0.8923 | **0.4444 (`+44.4pp`)** | 0.0227 |

### 4.2 Dual-Tier End-to-End QA & Pareto Frontier (Public 180 Items, `0` Degraded)

| Benchmark | Arm × Tier | Overall Acc | Answerable Acc | OOD Abstain | p50 Latency | Cost / 1k Queries | 4-Bucket Errors (`ret / stale / conf / gen`) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **LoCoMo (80)** | Legacy × Economy (`deepseek-v4-flash`) | 53.75% | 43.75% | 93.75% | 1,080 ms | ¥0.8015 | `25 / 0 / 0 / 12` |
| **LoCoMo (80)** | **Calibrated × Economy (`deepseek-v4-flash`)** | **67.50% (`+13.8pp`)** | **60.94%** | 93.75% | 1,090 ms | **¥0.7859 (-1.9%)** | **`14 / 0 / 0 / 12`** |
| **LoCoMo (80)** | Legacy × Flagship (`qwen4-max`) | 60.00% | 51.56% | 93.75% | 1,432 ms | ¥2.4065 | `23 / 0 / 0 / 9` |
| **LoCoMo (80)** | **Calibrated × Flagship (`qwen4-max`)** | **72.50% (`+12.5pp`)** | **67.19%** | 93.75% | 1,502 ms | **¥2.2299 (-7.3%)** | **`12 / 0 / 0 / 10`** |
| **LongMemEval-S (100)** | Legacy × Economy (`deepseek-v4-flash`) | 61.00% | 56.82% | 91.67% | 1,102 ms | ¥1.2763 | `2 / 0 / 0 / 37` |
| **LongMemEval-S (100)** | **Calibrated × Economy (`deepseek-v4-flash`)** | **62.00% (`+1.0pp`)** | 56.82% | **100.0%** | **1,028 ms** | **¥0.8780 (-31.2%)** | `3 / 0 / 0 / 35` |
| **LongMemEval-S (100)** | Legacy × Flagship (`qwen4-max`) | **79.00%** | **77.27%** | 91.67% | 1,566 ms | ¥3.6433 | `2 / 0 / 0 / 19` |
| **LongMemEval-S (100)** | **Calibrated × Flagship (`qwen4-max`)** | 71.00% | 67.05% | **100.0%** | **1,502 ms** | **¥2.0628 (-43.4%)** | `3 / 0 / 0 / 26` |

### 4.3 Honest Root-Cause Diagnosis of Public Benchmark Trade-Offs

1. **Why Calibrated Prod Dominates LoCoMo (`+12.5pp–+13.8pp` QA, `+22.5pp` MRR) & BLIND (`100%` QA, `+12.5pp` R@1):**
   Removing legacy `_BGE_ISOTROPIC_FLOOR=0.36`, discontinuous `+0.26` offsets, and over-weighted lexical/decay noise allowed `Qwen3-Reranker-4B` + unclipped `Qwen3-Embedding-4B` to rank natural conversational turns accurately (`retrieval_miss` cut from `25 → 14` on Economy and `23 → 12` on Flagship).
2. **Why LongMemEval-S Exposed a Real Cutoff Trade-Off on Multi-Session / Temporal (`Flagship 79% → 71%` at `-43.4%` Cost):**
   - Legacy `arm2` never abstained (`OOD_F1 = 0.000`), always stuffing all Top-5 chunks (`125.7k` tokens) into the prompt—accidentally catching weak secondary multi-session clues (`ce ≈ 0.01`) at the cost of `+76.6%` higher Flagship token spend and OOD leaks (`91.7%` vs `100%`).
   - Calibrated `arm3` cut Flagship token cost by **-43.4%** (`¥3.64 → ¥2.06`) and achieved **100% OOD abstention (12/12)**, `100% Hit@5` on `single-session-user` / `single-session-assistant` / `knowledge-update`, and `+1.0pp` Economy QA (`62%` vs `61%`), **but** on 2-hop `multi-session` (`AllEv@5 0.958 → 0.736`) and `temporal-reasoning` (`0.839 → 0.649`), the single scalar cutoff (`0.14`) pruned secondary evidence chunks whose single-query rerank score was diluted across two distinct sub-entities.
3. **Experimental Caveat (Disclosed Honestly):** On LongMemEval `single-session-assistant` (12 items), BOTH arms hit **100.0% Hit@5 / 1.000 MRR** retrieval yet only **25.0% QA accuracy** because our benchmark turn-chunker capped individual assistant turns at `520` characters, truncating long tables/schedules mid-turn.

---

## 5. Honest Trade-Off Ledger (What Was Deliberately Skipped & Quantitative Revisit Triggers)

| Capability Deliberately Skipped Today | Factual Boundary Evidence | Quantitative Trigger to Revisit |
| :--- | :--- | :--- |
| **External Graph Database (Neo4j / Graphiti Temporal KG)** | On InterviewBuddy's core single-hop coaching, fact updates, preferences, and project decisions (`BLIND_TEST` 60 items + `LongMemEval single-session-user` + `knowledge-update`), PostgreSQL `pgvector` + `Qwen3` + pruned `ranking.py` + `nli_resolver.py` already hits **100.0% BLIND QA (60/60)**, **100.0% NLI conflict accuracy (16/16)**, and **94.4% LongMemEval single-session-user** at **¥0.49–¥1.48 / 1k queries** on 2C2G ECS with zero extra stateful infrastructure. | **TRIGGERED FOR NEXT-WAVE R&D (Query Decomposition, NOT Neo4j first):** Public multi-hop all-evidence miss exceeded the pre-committed `> 15%` threshold on both **LoCoMo `multi_hop`** (`30.0%` Hit@5 miss, `51.2%` AllEv miss) and **LongMemEval `multi-session`** (`26.4%` AllEv miss). However, error attribution shows single-query cutoff dilution—not graph storage—is the bottleneck; next wave should first test **multi-entity query decomposition + top-1-anchored adaptive secondary cutoff** on existing PostgreSQL before paying Neo4j's RAM/ops tax on 2C2G ECS. |
| **Post-Hoc Tuning on Public Benchmarks** | We deliberately refused to re-tune `MEMORY_RECALL_MIN_SCORE` after seeing LongMemEval-S `multi-session` results; all production constants remain locked strictly from isolated `DEV`. | Any future adaptive multi-hop cutoff must be calibrated on a new multi-hop `DEV` slice and validated on an untouched held-out set. |
| **Local ONNX Embedding/Rerank on Cloud ECS** | Cloud 2C2G ECS disables local ONNX (`RAG_DISABLE_LOCAL_ONNX=1`) and routes to SiliconFlow `Qwen3-Embedding-4B` + `Qwen3-Reranker-4B` (~¥0.0001/query); local zero-key users retain graceful lexical fallback (`Arm 0` `84.4%` R@5 on BLIND). | Revisit only if SiliconFlow SLA/latency regresses above p95 `> 1.5s` or domestic self-hosted GPU inference becomes cheaper. |
