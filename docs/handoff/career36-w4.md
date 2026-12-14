# CAREER-36 · Wave 4 (W4) 完成交接单

- **分支 / 工作树**：`feat/career36-w4-evals-probes-demo`（基于 `origin/dev` `bf4a3a0`）
- **覆盖清单**：W4 收官 4 项评测与治理条目（`IB-20, IB-21, IB-22, IB-30`）+ §3.4 Judge 复核加测 + `R01–R08` 最小可执行风险探针 + `R05/R09` 闭环引用 + 社招面试演示包（合计完成 **39/39 IB** 与 **R01–R09** 全闭环）

---

## 一、W1–W4 全量闭环总览

| 波次 | 范围 | 合入基线 | 状态 |
| --- | --- | --- | --- |
| **W1** | 基座硬化、拓扑边界、G5 凭据与 4 层架构守护（8 项） | PR `#301` | 已合入 `dev` |
| **W2** | 计费、CAS 短事务、Edge WSS 代次围栏与隔离校验（16 项） | PR `#302`, `#303` | 已合入 `dev` |
| **W3** | honest UI / 路由真值 / WCAG / 流收敛 / Figma 基准（11 项 + `B-01/04/05`） | PR `#307` (`bf4a3a0`) | 已合入 `dev` |
| **W4** | 真实评测闭环、`R01–R08` 探针、公开收据对齐与面试演示包（4 项 + `R01–R09`） | 本交接单（目标 PR -> `dev` -> `master` + ECS） | 本次交付 |

---

## 二、W4 各项改造与实测收敛

### 1. `IB-20` · MCP 子代理 vs 原文直传对照（`server/scripts/bench_subagent_mcp.py`）
- 显式隔离离线确定性夹具与真实 LLM 工作负载对照；在 `deepseek-v4-flash`、3 个真实代码理解任务（240 个文件、5 个 MCP 工具）实测 [`docs/benchmarks/subagent-mcp-latest.json`](../benchmarks/subagent-mcp-latest.json)：
  - **主对话窗口上下文**：`24,700 -> 4,495` tokens（压缩 **81.8%**）
  - **长任务失败率与事实丢失**：`3/3 -> 0/3` 失败；关键事实丢失率 `31.58% (6/19) -> 21.05% (4/19)`
  - **真实总计费 Token 与成本（反夸大纠偏）**：`66,010` tokens (`¥0.071359`) -> `101,239` tokens (`¥0.109588`)，**总计费净增 `+53.37%`**
- 同步更正 [`README.md`](../../README.md)、[`README.en.md`](../../README.en.md) 与 [`docs/benchmarks/latest-summary.md`](../benchmarks/latest-summary.md)，不再沿用早期的 `98.35%` 节费宣称。

### 2. `IB-21` · 混合 RAG v2 与无重排诚实降级（`knowledge_v2.py`、`rerank_gate.py`、`chunking.py`、`rag_benchmark_v2.py`）
- 将重排降级门控拆入独立模块 [`server/app/ai/rag/rerank_gate.py`](../../server/app/ai/rag/rerank_gate.py)（受管模块行数控制在 550 行以内）：
  - 无 Cross-Encoder 时不再硬写 `ce_eff_prob=1.0`，显式标 `rerank_unavailable=True`、`ce_eff_prob=None`（`fake_ce_eff_prob_one_count=0`、`rerank_unavailable_marked_raw="100/100"`）。
  - 为 `knowledge_doc` 标定降级门槛（`DEGRADED_RRF_MIN_DENSE_SIM=0.44`、`DEGRADED_BM25_ANSWERABLE_SCORE=2.8`），并与个人题库/笔记集合 `LIBRARY_SOURCE_KINDS`（`library_question` / `library_interview_set` / `library_note`）解耦，避免小工作区低 IDF 误杀列表检索。
- PG16 源聚类零重叠留出盲测（171 文档 / 1,073 父块 / 2,113 子块；16 dev vs 51 blind sources、0 重叠，[`docs/benchmarks/rag-a1-industrial-v2-20261203.json`](../benchmarks/rag-a1-industrial-v2-20261203.json)）：
  - **`full_v2`**：`Recall@5=0.8659 (71/82)`、`Recall@12=0.8780 (72/82)`、`MRR=0.8515`、`nDCG@12=0.8652`、不可答拒答 **`1.00 (18/18)`**、正例误拒 `0.061 (5/82)`、异空间泄漏 `0`。
  - **`6_degraded_rerank_unavailable`**：`Recall@5=0.7439 (61/82)`、`MRR=0.6607`、不可答拒答 `0.0556 (1/18)`、正例误拒 `0/82`。

### 3. `IB-22` · 三层意图路由同一盲集对照与 B13 修复（`intent_routing_v1.json`、`routing_b2_eval.py`）
- 修复前后端 `intent_routing_v1.json`（[`server/.../intent_routing_v1.json`](../../server/app/ai/harness/routing/intent_routing_v1.json) 与 [`web/.../intent_routing_v1.json`](../../web/src/interview/chat/intent_routing_v1.json)）中 `B13` 歧义映射漂移；三组盲评结果统一记录 `B13=exam:explain:exam`；同步更新 Prompt/Schema 注册清单 [`docs/benchmarks/prompt-registry-manifest-20261201.json`](../benchmarks/prompt-registry-manifest-20261201.json)（`bundle_count=24`）。
- 108 条盲集实测 [`docs/benchmarks/routing-b10-live-20261207.json`](../benchmarks/routing-b10-live-20261207.json)：
  - `default_rule`：准确率 `0.4537`（`59/108` 误路由，`0` 外调、`¥0`）
  - `prototype_onnx`：准确率 `0.7778`（`79` 次本地嵌入、`p50=14.88ms`，2C2G 生产保持禁用）
  - `explicit_flash`（`deepseek-v4-flash`）：准确率 **`0.9444`**（`6/108` 误路由、澄清召回 **`14/14`**、`73` 次真实外调、`¥0.072002`）

### 4. `IB-30` · 长程记忆 NLI 与撤回跨会话生效验证（`nli_resolver.py`、`c8_memory_nli_bench.py`）
- [`docs/benchmarks/c8-memory-nli-20261207.json`](../benchmarks/c8-memory-nli-20261207.json)（`¥0.028283`）：
  - `pgvector halfvec(512)` HNSW 经 `EXPLAIN` 实证走索引（`0` 回退，top1/top5=`9/9`）。
  - 抽取精确率 `16/16`（负例拒抽 `4/4`）；冲突 NLI `12/12`（目标 ID `9/9`、`ADD` `3/3`）。
  - Session 1 撤回后 DB 落盘 `DISMISSED/OUTDATED`，Session 2 在提示构造、`/api/v1/memory`、向量与关键词全链路 **`0` 召回泄漏**。

### 5. §3.4 Judge 真实模型盲评、长度零偏置与反事实复核（`w4_judge_extra_eval.py`）
- 对 [`docs/benchmarks/w4-judge-recheck-20261214.json`](../benchmarks/w4-judge-recheck-20261214.json) 实测（`qwen4-max` + v4 rubric，启用方言缓存折扣 `_compute_cost_cny`，耗资 `¥1.33618`、缓存省 `¥0.161833`）：
  - 盲评：`35/36` 有效（主动披露 `failed_count=1` 网关故障），$\kappa_q = 0.94928$、$\kappa_{lin} = 0.882604$、`MAE=3.5357`、`verdict_accuracy=1.0`、`critical_error_f1=1.0`（对照启发式基线 $\kappa_q = 0.574107$、`verdict_accuracy=0.555556`、`MAE=18.5417`）。
  - 长度偏置：8 对简/繁等价回答 **`0.0` 膨胀**（启发式基线 `+29.0625`）。
  - 可重复性与反事实：4 样本 3 次重跑 spread `0.0`；4/4 反事实全部敏感响应（`CF-01 -85.0`、`CF-02 -93.75`、`CF-03 0.0`、`CF-04 +32.5`）；冷缓存 `9.96% (22690ms)` -> 热缓存 `95.09% (21957ms)`。

### 6. `R01–R09` 生产风险与防御边界实证（`w4_risk_probes_run.py`、`w4_r02_r08_probe.py`、`test_w4_risk_probes.py`）
- 综合收据 [`docs/benchmarks/w4-risk-probes-20261214.json`](../benchmarks/w4-risk-probes-20261214.json) 与容器探针 [`docs/benchmarks/w4-r02-r08-container-cli-probe-20261214.json`](../benchmarks/w4-r02-r08-container-cli-probe-20261214.json)：
  - **`R01`**：修复 [`study_chat.py`](../../server/app/api/v1/study_chat.py) `_is_developer_principal(None, ws) -> False`，HTTP 探针实测 `401/401/404/403/404`。
  - **`R02`**：生产镜像 `217.63 MB`，`2C2G` 限制冷启 `/readyz` `13,156.23 ms`，RSS `144.5MiB -> 148.8MiB`，16 并发 p95 `429.6 ms`、`0` 错误、`oom_killed=false`。
  - **`R03`**：`PrivateModelCall` 两阶段 `reserve -> settle`（`token_only` + 幂等）与账外审计回归锁定。
  - **`R04`**：`pg_dump` (`473,288 B`) -> `pg_restore` -> `validate_recovery.py` 全链路 **RTO `8,585.26 ms`**，`credentials_offline_decoded=1`、`providers_called=0`、`quarantine_blocks_runtime=true`。
  - **`R05/R09`**：沿用 W3 Gate 3 独立真机浏览器终验（`8/8` 组 0 P0/P1/P2）与 Figma 基准 `tNtqyWj9mv9MeVCylv4Gas`。
  - **`R06`**：PG `16.16` `62/62` 迁移全过、二次运行 `0` 重复、`halfvec` HNSW 计划实证。
  - **`R07`**：`deepseek-v4-flash` 流式冷启 `2151ms / 0%` -> 热轮 **`95.86% (2176/2270)`** / `1069ms` p50 TTFT，`4/4 SETTLED`（`¥0.005563`、缓存省 `¥0.003916`），Remote RAG/ASR/TTS 缺配置 fail-closed。
  - **`R08`**：[`server/Dockerfile`](../../server/Dockerfile) 修齐只读 `/app/dist/cli-artifacts`；实证 `AUTH_PUBLIC_ORIGIN` 钳位、WSS epoch `(1,2)`，并如实披露 `fastembed=false` 但传递依赖 `pypdfium2=true`/`onnxruntime=true`。

### 7. 社招面试演示包（[`docs/handoff/career36-interview-demo-pack.md`](career36-interview-demo-pack.md)）
- 沉淀纯公开可复现版 5 分钟现场演示脚本（时间轴与防翻车口吻）、15 分钟白板架构讲解稿与 12 个高频追问应答，全部锚定仓库实测收据。

---

## 三、真实 LLM 费用对账（W4 实测 vs ¥500 上限）

| 评测 / 探针收据 | 对应模块 | 最终入库收据实付 (RMB) |
| --- | --- | --- |
| `routing-b10-live-20261207.json` | `IB-22` (`explicit_flash`) | `¥0.072002` |
| `c8-memory-nli-20261207.json` | `IB-30` | `¥0.028283` |
| `subagent-mcp-latest.json` | `IB-20` (`full` + `mcp`) | `¥0.180947` |
| `w4-judge-recheck-20261214.json` | §3.4 Judge 盲评与反事实 | `¥1.336180` |
| `w4-risk-probes-20261214.json` | `R07` 流式与 KV Cache 实测 | `¥0.005563` |
| **最终收据合计（含校准/重跑会话总计）** | — | **`¥1.622975`（会话总耗约 `¥5.48`，远低于 `¥500.00` 上限）** |

---

## 四、已运行测试与复现指令

### 1. 本工作树已实测通过的套组
- 前端类型 / 单测 / 扩展 / 生产构建：`tsc --noEmit` (`0` 错)、`web` `393 passed / 0 failed`、`packages/extension` `5 passed / 0 failed`、`vite build` (`2,993` modules / `10.26s`)。
- CLI & Codekit：`packages/codekit/tests` + `packages/cli/tests` -> `177 passed`。
- RAG 与路由定向套组（均在最终改码后于隔离 PG 重跑）：
  - `tests/test_a7_retrieval_fixes.py tests/test_rag_providers_remote.py` -> `18 passed`
  - `tests/test_a1_hybrid_rag.py tests/test_a6_memory_ranking.py tests/test_battle1_hybrid_rag_v2.py` -> `13 passed`
  - `tests/test_rag_providers_remote.py tests/test_study_routing.py` -> `39 passed`
- Prompt 注册、风险探针与公开收据门禁：
  - `tests/test_prompt_registry.py` -> `6 passed`
  - `tests/test_w4_risk_probes.py` -> `5 passed`
  - `tests/test_w6b_public_benchmarks.py tests/test_w2_edge_ws_cli_and_artifacts.py tests/test_r3_mcp_subagent.py` -> `18 passed`
- `test_study_chat_recovery.py`：在零时钟偏移本机 PG 18（`55432`）下验证 `3 passed`（注：WSL2 容器时钟超前宿主机 `+18.4s` 会触发短租约提前过期，Linux 单宿主机 CI 无此偏移）。

### 2. 复现命令（离线门禁 + 有库评测）
```powershell
# 静态 CI 门禁、四层架构边界与阻断式 Ruff
python .github/workflows/tests/test_ci_gate.py
pytest --noconftest tests/test_architecture_boundaries.py -q --tb=short
ruff check --select E9,F63,F7,F822,F823 server/app server/tests server/acceptance server/scripts
ruff check --select E9,F63,F7,F82 packages/codekit packages/cli

# 离线单测 / 隔离 PG 校验（风险探针 / 公开收据 / Prompt Manifest）
cd server
python run_isolated_tests.py tests/test_w4_risk_probes.py tests/test_w6b_public_benchmarks.py tests/test_prompt_registry.py -q --tb=short
```

---

## 五、下一步终点

1. 提交 W4 并向 `dev` 开 PR，待全部 5 项 GitHub Actions CI 全绿后 squash 合入 `dev`。
2. 开 `dev -> master` PR，待全部 5 项 GitHub Actions CI 全绿后 merge 合入 `master`。
3. 按 `ecs-cloud-deploy` 技能将最新 `master` 部署至阿里云 ECS 并验收公网 HTTPS 与核心路径健康度。
