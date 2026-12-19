# Campaign 2 Implementation Plan: Slice 2 Long-Term Memory Decoupling & Flagship Multi-Model Ablation

> **For agentic workers:** Execute Slice 2A and Slice 2B as two isolated worktree PRs merged serially into `origin/dev` (never `master`, never ECS production). Follow `evaluating-arch-tradeoffs` 5-stage scientific discipline: Zero-ORM decoupling & vector isolation first (2A), then Honest-Ruler dataset build, DEV-only grid ablation & brutal pruning, and one-shot dual-tier BLIND + Public evaluation with strict cross-family heterogeneous judging (2B).

**Goal:** Eliminate the last ORM boundary exemption in `ai/harness/context/`, fix cross-model `embedding_512` vector-space pollution in memory recall/NLI, empirically calibrate & prune unvalidated heuristics in `ai/memory/long_term/ranking.py` on an isolated `DEV` split, and publish verifiable flagship dual-tier Pareto receipts across in-domain `BLIND_TEST` + public `LongMemEval` & `LoCoMo` benchmarks.

**Parent Spec:** [2026-12-19-weekend-hardening-and-slice2-design.md](../specs/2026-12-19-weekend-hardening-and-slice2-design.md)

---

## Slice 2A: Zero-ORM `auto_recall` Decoupling & `embedding_model` Vector Isolation

**Branch / Worktree:** `refactor/campaign2-slice2-memory-decouple` from `origin/dev@3447933b`

### Task 2A-1: Define Zero-ORM `AutoRecallStorePort`
- **File:** `server/app/ai/harness/contracts/ports.py` (`<= 550L`)
- Add typed `AutoRecallStorePort(Protocol)` with three minimal async read methods:
  1. `load_active_memories(workspace_id: int, *, query: str, limit: int = 80) -> list[dict[str, Any]]`
  2. `expand_one_hop_links(workspace_id: int, memory_ids: list[int], *, limit: int = 4) -> list[dict[str, Any]]`
  3. `load_recent_exam_misses(workspace_id: int, *, since: datetime, limit: int = 3) -> list[dict[str, Any]]`
- Zero imports from `sqlalchemy`, `app.models`, or `app.db`.

### Task 2A-2: Implement `SqlAlchemyAutoRecallStore` Domain Adapter
- **Files:**
  - Create `server/app/domains/study/chat/auto_recall_port.py` (`<= 550L`)
  - Re-export `SqlAlchemyAutoRecallStore` from `server/app/domains/study/chat/ports.py` (`<= 550L`)
- Move all 11 ORM queries (`MemoryItem`, `KnowledgeLink`, `Question`, `Project`, `ProjectCard`, `StudyNote`, `KnowledgeDocument`, `Skill`, `Exam`, `ExamQuestion`, `ExamAnswer`) into `SqlAlchemyAutoRecallStore`.
- Unify memory recall scoring inside `load_active_memories` with `ai/memory/long_term/ranking.py` (`rank_memories_hybrid` via `asyncio.to_thread` after `ensure_memory_embeddings` when query is non-empty), attaching normalized `semantic_score` while preserving deterministic lexical fallback when no remote embedding/rerank key is configured.

### Task 2A-3: Refactor `auto_recall.py` to 100% Zero-ORM & Remove Boundary Exemption
- **Files:**
  - `server/app/ai/harness/context/auto_recall.py` (`<= 550L`)
  - `server/app/domains/study/coach_contract.py` (keep `<= 550L`, currently 546L!)
  - `server/tests/test_architecture_boundaries.py`
  - `server/tests/test_auto_recall.py`
  - `server/tests/test_voice_report_agent_loop.py`
- Refactor `build_turn_auto_recall(store: AutoRecallStorePort, workspace_id: int, query: str, ...)` so `auto_recall.py` has **zero** `sqlalchemy`, `app.models`, or `app.db` imports.
- Combine store-provided `semantic_score` (when present) with lexical/provenance tie-breaking cleanly inside `auto_recall.py`, keeping `<turn_auto_recall>` token budgeting and mid-session delta surfacing identical.
- Wire `coach_contract.py` to pass `SqlAlchemyAutoRecallStore(session)` (keeping `coach_contract.py <= 550L`).
- **Delete `_HARNESS_CONTEXT_ORM_ALLOWLIST`** from `server/tests/test_architecture_boundaries.py` so `ai/harness/{context,contracts,tools,loop}` enforces 100% zero-ORM boundary with zero exemptions.

### Task 2A-4: Enforce `embedding_model` Vector Space Isolation
- **Files:**
  - `server/app/ai/memory/long_term/ranking.py` (`<= 550L`)
  - `server/app/ai/memory/long_term/nli_resolver.py` (`<= 550L`)
- In `query_workspace_memories_pgvector` (`ranking.py`):
  - Filter SQL pgvector query by `AND embedding_model = :embed_model` (binding `embedder.model_id`), matching `bm25_and_hnsw.py`.
  - If all pgvector rows mismatch or return empty, fall back cleanly to returning `eligible_rows` so Python `rank_memories_hybrid` enforces `row.embedding_model == embedder.model_id` without mixing vector spaces.
- In `find_similar_active_memories_pgvector` (`nli_resolver.py`):
  - Filter SQL pgvector query by `AND embedding_model = :embed_model` (binding `embedder.model_id`).
  - In Python cosine fallback, NEVER compute cosine similarity against rows whose `row.embedding_model != embedder.model_id`; treat foreign-model vectors as non-comparable (`0.0`) or fall back to lexical overlap when zero rows share the active model.
  - Record `embedding_model: embedder.model_id` in `session.info["last_memory_neighbor_trace"]`.

### Task 2A-5: Slice 2A TDD Tests, Review & CI Merge
- **File:** `server/tests/test_campaign2_slice2_decouple.py`
- Cover:
  1. Pure unit test of `build_turn_auto_recall` with an in-memory fake `AutoRecallStorePort` (zero DB/ORM).
  2. Static AST assertion that `auto_recall.py` imports zero `sqlalchemy`/`app.models`/`app.db` and `_HARNESS_CONTEXT_ORM_ALLOWLIST` is gone.
  3. Vector-space isolation test proving a legacy `BAAI/bge-small-zh-v1.5` 512-d vector on `MemoryItem` is NEVER mixed into `Qwen/Qwen3-Embedding-4B` cosine ranking or NLI neighbor search (both SQL parameter capture and Python fallback).
  4. Unified semantic ranking integration in `SqlAlchemyAutoRecallStore` (both with active semantic embedder/reranker and no-key lexical fallback).
- Verify: `pytest` on all memory/auto_recall/architecture tests + `ruff check` → independent read-only review (`APPROVE`) → push PR 2A → wait for 5/5 GitHub CI green → merge to `origin/dev`.

---

## Slice 2B: Flagship Multi-Model Memory Ablation, Heuristic Pruning & Public Benchmark Receipts

**Branch / Worktree:** `feat/campaign2-slice2-memory-ablation` from post-2A `origin/dev`

### Task 2B-1: Shared Budget Guard & Resumable Async Harness
- **File:** `server/acceptance/slice2_memory_harness.py` (helper library, `<= 550L`)
- Tracks every real API call (LLM generation, cross-family Judge, SiliconFlow Embedding & Rerank) into `D:\agent-interview\.agent-runs\weekend-20261219\budget_ledger.jsonl` with ¥1,200 warning throttle and ¥1,500 hard stop.
- Enforces `asyncio.Semaphore(8..12)`, exponential backoff on HTTP 429/5xx, per-item JSONL `--resume` checkpointing keyed by `(dataset, case_id, arm, model)`, and anti-fake-AI assertions (`llm_calls > 0`, `tokens_used > 0`, `degraded_cases == 0`, strict `model_family(candidate) != model_family(judge)`).

### Task 2B-2: Honest Ruler Datasets (SHA-256 Locked, Zero Leakage)
- **Public Benchmarks** cached in `D:\agent-interview\.tmp\public-benchmarks-cache\` with SHA-256 verification:
  - **LongMemEval** (`longmemeval_s_cleaned.json` / `longmemeval_oracle.json`): stratified ~100–120 items spanning `single-session-user`, `single-session-preference`, `knowledge-update`, `temporal-reasoning`, `multi-session`, and `_abs` OOD abstention traps (real distractor haystack retrieval, NOT oracle-only!).
  - **LoCoMo** (`locomo10.json`): stratified ~60–80 items across factual single-hop, temporal, multi-hop/update, and adversarial unanswerable categories.
- **In-Domain Interview Long-Horizon Dataset** (`server/acceptance/fixtures/slice2_memory_v1.json`, generated deterministically with 4-gram Jaccard hygiene check `<= 0.35` across splits):
  - **`DEV`** (40 items across isolated personas A–D): fact updates, preference drift, stale vs current project decisions, negation/withdrawal, high-lexical-overlap OOD traps.
  - **`BLIND_TEST`** (60 items across completely disjoint personas E–J, SHA-256 locked): touched ONLY once in Stage 5.

### Task 2B-3: Stage 4 — DEV-Only 5-Arm Grid Ablation & Brutal Complexity Pruning
- **File:** `server/acceptance/slice2_memory_ablation_bench.py` (`--mode dev_grid`)
- Real SiliconFlow `Qwen/Qwen3-Embedding-4B` + `Qwen/Qwen3-Reranker-4B` embeddings/reranking (cached per text hash on disk for zero redundant embedding spend during grid search!).
- Evaluate 5 arms strictly on `DEV`:
  - `Arm 0 (lexical_floor)`: Zero-key lexical + coverage floor (`RAG_DISABLE_LOCAL_ONNX=1`, no remote key).
  - `Arm 1 (minimal_neural)`: Clean `Qwen3-Embedding-4B` dense + `Qwen3-Reranker-4B` rerank, **zero** manual decay, zero `_TYPE_IMPORTANCE`, zero `tier/user` boosts, zero `_BGE_ISOTROPIC_FLOOR`.
  - `Arm 2 (legacy_prod)`: Current `ranking.py` verbatim (`_BGE_ISOTROPIC_FLOOR=0.36` + 30+ uncalibrated magic numbers).
  - `Arm 3 (dev_calibrated)`: Systematic grid search over fusion weights `(w_ce, w_dense, w_lex)`, dense calibration floor (model-aware vs 0.0), decay mode (off vs simple 2-tier half-life), importance mode (flat vs simple anchor/normal), and `MEMORY_RECALL_MIN_SCORE` OOD abstention threshold optimizing explicit objective `0.45 * Recall@5 + 0.30 * MRR + 0.25 * OOD_F1`.
  - `Arm 4 (calibrated_plus_nli)`: Winning Arm 3 retrieval paired with live `resolve_memory_conflict_nli` (`nli_resolver.py`) end-to-end on conflict/update cases.
- **Production Pruning Rule:** Delete from `server/app/ai/memory/long_term/ranking.py` every legacy heuristic (`_BGE_ISOTROPIC_FLOOR` for non-BGE models, unvalidated per-type weights/multipliers) that fails to improve over `Arm 1` / winning `Arm 3` on `DEV`. Keep `ranking.py <= 550L`, preserve all invariant contracts (`test_a6_memory_ranking.py`, `test_c5_*`, `test_autonomous_3tier_memory.py`, `test_battle1_*`).

### Task 2B-4: Stage 5 — One-Shot Dual-Tier BLIND + Public Eval & Receipts
- Run `--mode blind` and `--mode public` once with locked DEV hyperparameters across TWO real generation tiers:
  - **Economy Tier:** `deepseek-v4-flash` (strictly judged by cross-family **`qwen4-max`**)
  - **Flagship Tier:** `qwen4-max` (strictly judged by cross-family **`deepseek-v4-pro`**)
- Measure and persist:
  - Retrieval metrics (`Recall@1/3/5`, `MRR`, `nDCG@5`, OOD Abstention Precision/Recall/F1, False-Rejection Rate)
  - End-to-end QA Judge Accuracy (Economy vs Flagship)
  - Automatic 4-bucket Error Attribution (`retrieval_miss`, `stale_memory`, `conflict_unresolved`, `generation_hallucination`)
  - Pareto Table (`Accuracy × Latency p50/p95 × Cost per 1k queries`)
  - 3-Column Honest Trade-off Ledger (e.g., why Neo4j/Graphiti temporal graph is NOT added today + quantitative trigger `multi_hop_miss_rate > 15%`)
- **Output Files:**
  - `docs/benchmarks/slice2-memory-dev-20261219.json`
  - `docs/benchmarks/slice2-memory-blind-20261219.json`
  - `docs/benchmarks/slice2-memory-public-20261219.json`
  - `docs/benchmarks/slice2-memory-report-20261219.md`

### Task 2B-5: Final Verification, Review, CI Merge & Brief Update
- Run full memory + architecture + contract pytest suites + `ruff check` → independent read-only review (`APPROVE`) → push PR 2B → wait for 5/5 GitHub CI green → merge into `origin/dev` → update `D:\agent-interview\.agent-runs\weekend-20261219\MONDAY_BRIEF.md` with exact BYOK spend & benchmark deltas → clean up worktrees and ephemeral Postgres daemon.
