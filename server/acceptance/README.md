# `server/acceptance/` — 验收门禁与离线评测脚本目录

本目录存放后端持续验收、离线基准与评测探针脚本。按用途分为两类：

## 1. 活跃脚本（顶层 `server/acceptance/*.py`）

由 CI、评测流水线、RSI 闭环、公开基准或单元测试直接调用，**不得随意移动或改名**：

- **CI 阻断门禁**（`.github/workflows/ci.yml`）：`auto_quality.py`（及辅助模块 `auto_quality_session.py`）
- **RSI 自进化门禁**（`.agents/skills/rsi-flywheel/`）：`rsi_gate.py`
- **L1 评测流水线**（`scripts/eval/core/l1_runner.py`）：
  - `b9_workflow_signals_bench.py`、`c8_memory_nli_bench.py`、`c9_long_context_live_bench.py`
  - `d5_shadow_judge_bench.py`、`f1_f4_outbox_drain_bench.py`
  - `g11_multiprocess_metrics_verify.py`、`k5_otlp_jaeger_verify.py`、`library_quality.py`
  - `trajectory_eval.py`
- **手工浏览器 / 独立验证器**（`docs/agent/workflow.md` 等）：
  - `study_browser.py`（手工浏览器端到端验收）、`coach_review_verify.py`（独立人工核验脚本，由 `test_eval_cli.py` 明确排除在 L1 自动批跑之外）
- **公开基准与回归测试依赖**（`server/scripts/run_public_benchmarks.py`、`server/tests/`）：
  - `c2_long_context_bench.py`、`c10_prefix_cache_live_bench.py`、`e6_ttft_live_bench.py`
  - `edge_crosslang_a5_bench.py`、`judge_meta_eval.py`、`rag_ablation_a1.py`、`rag_benchmark_v2.py`
  - `rag_e2e_generation_eval.py`、`rag_golden_corpus_v3.py`、`rag_golden_v3.py`、`rag_public_benchmarks.py`
  - `routing_b2_eval.py`、`rsi_watchdog_live_validation.py`、`slice2_memory_ablation_bench.py`
  - `slice2_memory_harness.py`、`slice2_memory_scoring.py`、`slice2c_multihop_eval.py`
  - `w4_judge_extra_eval.py`、`w4_r02_r08_probe.py`、`w4_risk_probes_run.py`

## 2. 历史一次性探针归档（`server/acceptance/archive/`）

仅保留已完工历史波次的一次性数据集构造或离线消融探针（经全仓引用扫描确认无 CI / L1 / 公开基准 / 单测引用）。
**注意**：本目录下脚本为只读历史快照，归档后目录层级加深一级，不保证可直接原地运行（如需历史重跑请先调整脚本内 `parents[1]` / 相对导入路径）：

- `build_slice1_dataset.py`、`build_slice2_datasets.py`
- `coach_official_strong.py`、`coach_review_fixture.py`、`coach_shadow_judge.py`
- `e4_prefix_ttft_bench.py`
- `slice1_l2_pareto_bench.py`、`slice1_l3_public_bench.py`、`slice2c_multihop_dev_ablation.py`
