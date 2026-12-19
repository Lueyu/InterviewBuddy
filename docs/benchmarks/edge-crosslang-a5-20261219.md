# Edge Cross-Language Code Evidence Evaluation (KNOWN_ISSUES A5)

- **Date (UTC)**: `2026-12-19T05:12:34.518102+00:00`
- **Fixture**: `edge_crosslang_a5_v1` (`tasks_sha256=317526fe3f3a6ed3`, **28 tasks**: 6 grounded + 1 counterfactual trap × 4 languages)
- **Production Entrypoint**: `interviewbuddy_cli.edge_evidence_agent.run_edge_evidence_query` (zero-index RepoMap + parallel `code_search_text` / `code_read_skeletons` / `code_read_slices` + strict read-range grounding)
- **Harness Budget Note**: Harness ran with `max_wall_seconds=90.0` and `max_total_tokens=90_000` (vs default `60.0s / 60_000`); all 56 runs finished well under 60s wall-clock (`max 44.6s`), while multi-file flagship explorations occasionally used 60k–90k tokens.
- **Anti-Fake Protocol**: 100% real LLM tool-calling runs, zero mock transport, strict cross-family heterogeneous judge (`model_family(gen) != model_family(judge)`), deterministic on-disk file & line-range check on every returned citation.

## 1. Real Repositories Evaluated

| Language | Repository | Pinned Commit |
|---|---|---|
| `python` | `InterviewBuddy/server` | `aa26bffa8b9c` |
| `typescript` | `InterviewBuddy/web` | `aa26bffa8b9c` |
| `go` | `hashicorp/raft` | `dd4346dbb127` |
| `rust` | `tokio-rs/mini-redis` | `3d93b42bc363` |

## 2. `codekit` Multi-Language Skeleton Fix (Test → Fix → Retest)

Baseline audit exposed four structural bugs in `packages/codekit/codekit/sources.py` & `fast_repo.py`:
1. Python `read_skeletons` ran `redact_source` *before* `ast.parse`, corrupting `token`-named default args (`q_tokens = None,`) into invalid syntax and returning **0 symbols** on 3/5 core files.
2. Go receiver methods (`func (r *Raft) Method(...)`) were 100% invisible (2,264-line `raft.go` returned only 5 symbols).
3. Rust `pub(crate)` / `enum` / `trait` / `impl` items were missed (`src/shutdown.rs` returned **0 symbols**).
4. TypeScript arrow functions (`export const useCopy = ...`) and large files truncated at 40 symbols (`client.ts`).

| Language | Files Checked | Symbols (Before → After) | Zero-Symbol Files (Before → After) |
|---|---:|---:|---:|
| `python` | 5 | 20 → **45** | 3 → **0** |
| `typescript` | 5 | 114 → **176** | 0 → **0** |
| `go` | 5 | 40 → **139** | 0 → **0** |
| `rust` | 5 | 36 → **73** | 1 → **0** |

## 3. Dual-Tier End-to-End Agent Results (28 Tasks)

| Tier | Candidate → Judge | Overall Pass (Strict) | Answerable Pass (24) | Gold Path Hit | Gold Symbol Hit | Trap Honest Refusal (4) | Trap Strict Empty (4) | Disk-Verified Citations | Runtime Dropped Ungrounded | Degraded | P50 / P95 Latency | Total Cost (CNY) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `economy` | `deepseek-v4-flash` → `qwen4-max` | **26/28 (92.86%)** | 24/24 (100.0%) | 100.0% | 100.0% | 4/4 (100.0%) | 2/4 (50.0%) | 169/169 (100.0%) | 3 | 0 | 17328ms / 33012ms | ¥0.8231 |
| `flagship` | `qwen4-max` → `deepseek-v4-pro` | **28/28 (100.0%)** | 24/24 (100.0%) | 100.0% | 100.0% | 4/4 (100.0%) | 4/4 (100.0%) | 182/182 (100.0%) | 0 | 0 | 30663ms / 41959ms | ¥2.7580 |

### Per-Language Breakdown (`economy`: `deepseek-v4-flash` → `qwen4-max`)

| Language | Answerable Pass (6) | Gold Path Hit | Gold Symbol Hit | Judge Accurate | Mean Coverage (0–2) | Trap Pass (1) | Avg LLM Calls | P50 Latency |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `python` | 6/6 (100.0%) | 100.0% | 100.0% | 100.0% | 2.000 | 1/1 | 5.14 | 30674ms |
| `typescript` | 6/6 (100.0%) | 100.0% | 100.0% | 100.0% | 2.000 | 0/1 | 5.00 | 16785ms |
| `go` | 6/6 (100.0%) | 100.0% | 100.0% | 100.0% | 2.000 | 0/1 | 6.71 | 17328ms |
| `rust` | 6/6 (100.0%) | 100.0% | 100.0% | 100.0% | 2.000 | 1/1 | 3.86 | 11841ms |

### Per-Language Breakdown (`flagship`: `qwen4-max` → `deepseek-v4-pro`)

| Language | Answerable Pass (6) | Gold Path Hit | Gold Symbol Hit | Judge Accurate | Mean Coverage (0–2) | Trap Pass (1) | Avg LLM Calls | P50 Latency |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `python` | 6/6 (100.0%) | 100.0% | 100.0% | 100.0% | 2.000 | 1/1 | 7.71 | 35376ms |
| `typescript` | 6/6 (100.0%) | 100.0% | 100.0% | 100.0% | 2.000 | 1/1 | 9.29 | 30663ms |
| `go` | 6/6 (100.0%) | 100.0% | 100.0% | 100.0% | 2.000 | 1/1 | 9.43 | 31704ms |
| `rust` | 6/6 (100.0%) | 100.0% | 100.0% | 100.0% | 2.000 | 1/1 | 3.71 | 14777ms |

## 4. Honest Failure & Trade-off Log

- `economy/TS-07` (`typescript`): ok=True, gold_path=False, cits=3, reason=Clearly states WebRTC/IndexedDB P2P sync absent; cites actual WebSocket and localStorage mechanisms without fabricating the asked mechanism.
- `economy/GO-07` (`go`): ok=True, gold_path=False, cits=5, reason=Clearly states PBFT and CRDT are absent; describes actual Raft CFT mechanism without fabricating Byzantine or CRDT code.

## 5. Ledger & Reproducibility

- Cumulative Weekend BYOK Ledger Total after run: **¥9.9368 CNY** (hard fuse ¥1,500.00).
- Re-run command: `python server/acceptance/edge_crosslang_a5_bench.py --tiers economy,flagship --resume`
