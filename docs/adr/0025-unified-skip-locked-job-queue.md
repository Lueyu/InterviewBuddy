# ADR 0025: 统一 PostgreSQL `FOR UPDATE SKIP LOCKED` 持久任务队列与可配置并发度

- 状态: `ACCEPTED`（替代 [ADR-0001](./0001-global-single-worker-concurrency.md)）
- 日期: 2026-12-20
- 关联: [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) F2；代码 [job_queue.py](../../server/app/platform/runtime/job_queue.py)、[assessment/jobs.py](../../server/app/domains/assessment/jobs.py)、[project/jobs.py](../../server/app/domains/project/jobs.py)、[podcast/jobs.py](../../server/app/domains/podcast/jobs.py)、[config.py](../../server/app/config.py)；并发实测 [test_f2_skip_locked_workers.py](../../server/tests/test_f2_skip_locked_workers.py)
- 决策者: Lueyu

## 背景

[ADR-0001](./0001-global-single-worker-concurrency.md) 记录了早期为控制 2C2G 单机 LLM 账单与上游限流而实现的全局单并发机制，但存在三项结构性短板（`KNOWN_ISSUES F2`）：

1. **三套队列语义漂移与代码重复**：评分（`assessment/jobs.py`）、项目分析（`project/jobs.py`）、播客（`podcast/jobs.py`）各自维护租约过期、心跳续期、超时回收与终态保护逻辑。
2. **全局锁扩大化与不可水平扩展**：`project/jobs.py` 不仅在 `claim_step` 持有全局 `pg_advisory_xact_lock(20261117, 0)`，连 `_owned`（心跳、完成、失败）与 `control_run`、`archive_project` 也串行阻塞在该全局锁上；同时 `assessment` 与 `project` 将并发上限硬编码为 `1`，无法在多 Worker / 更高配机型上横向扩展。
3. **缺少真实 PostgreSQL 多 Worker 并发竞争实测**：此前没有针对真实 PostgreSQL 多独立会话并发认领、并发上限不变量及过期租约 Fencing Token 拒写的自动化证明。

## 决定

在四层架构的 `app.platform.runtime.job_queue` 中抽取统一持久任务队列与租约原语（严格遵守 `platform` 零反向依赖 `ai`/`domains`/`api`/`entrypoints`），并将三套队列全部迁入同一契约（Retire on Replace）：

1. **原子行认领统一采用 `SELECT ... FOR UPDATE SKIP LOCKED`**：
   - `assessment`（`ScoringStep`）、`project`（`ProjectAnalysis`, `AnalysisStep`）、`podcast`（`PodcastEpisode`）的候选认领 SQL 全部下推可认领谓词（`QUEUED` / 到期 `RETRY_WAIT` / 过期 `RUNNING`）并通过 `skip_locked_candidates()` 附加 `FOR UPDATE ... SKIP LOCKED`，消除行锁等待与重复认领。
2. **可配置并发度 + 按工作区隔离（默认保持 2C2G 安全值 `1`）**：
   - 在 `Settings` 新增 `worker_max_concurrency`（默认 `1`，范围 `1..64`）与 `worker_workspace_max_concurrency`（默认 `0` 表示不单独限单工作区，可配 `1..32` 防噪声邻居）。
   - `acquire_claim_admission()` 仅在极短（亚毫秒）的**认领事务窗口**内获取独立命名空间（`ADMISSION_LOCK_NAMESPACE=20261220`，与 `project_jobs.enqueue` 的 `(20261117, project.id)` 严格隔离）且按池隔离的事务级准入互斥锁（`POOL_KEY_LLM_WORKERS=0` 由评分+项目分析共享，`POOL_KEY_PODCAST_WORKERS=1` 由播客独立使用），防止 MVCC `READ COMMITTED` 下多 Worker 同时读取旧计数突破 `max_concurrency`。
   - **彻底移除执行期、心跳、完成、失败、自愿释放、`control_run` 与 `archive_project` 上的全局 advisory lock**：这些路径严格遵守单一规范父→子行级锁序（`Workspace -> Exam -> Run -> Step` 或 `Project -> ProjectAnalysis -> AnalysisStep`，`claim_step` 先无锁有界发现候选再按父→子顺序 `FOR UPDATE SKIP LOCKED`），心跳/完成/释租统一在加锁后采样时钟检验租约，多 Worker 执行期完全并行且无 AB-BA 死锁或过期租约复活风险。
3. **统一 Fencing Token 与租约状态机原语**：
   - `ScoringStep` / `AnalysisStep` 统一复用 `grant_fenced_lease`（单调递增 `fencing_token` + `attempt_count`）、`is_fenced_lease_owned`、`renew_fenced_lease`、`release_fenced_lease`（释放同时递增 `fencing_token` 废止旧凭据）、`revoke_fenced_lease` 与 `clear_fenced_lease`。
   - `PodcastEpisode` 统一复用 `token_lease_predicate`、`claim_token_lease`、`renew_token_lease`、`cas_finish_token_lease`、`release_token_lease` 的 UUID 令牌原子 CAS。

## 备选方案

| 方案 | 放弃理由 |
|---|---|
| 引入 Redis / Celery / RabbitMQ 作为外部任务队列 | 违背单机 2C2G 极简部署约束；无法与业务状态表在单 PostgreSQL 事务内保持 ACID 与 Outbox 强一致 |
| 纯 `FOR UPDATE SKIP LOCKED` 不做准入计数 | 无法严格保证 `peak_active <= worker_max_concurrency`（在 `READ COMMITTED` 下 4 个并发事务可能同时看到未达上限而超发昂贵 LLM 调用） |
| 保留三套独立租约实现仅调大数字 | 无法消除语义漂移，且 `project/jobs.py` 在心跳/控制路径上的全局锁仍会拖垮并发吞吐 |

## 后果

**收益**：
- 默认 `worker_max_concurrency=1` 100% 保持 2C2G 单机成本安全与既有测试兼容；扩容至 `N > 1` 时多 Worker 真正并行执行且严格遵守 `peak_active <= max_concurrency` 与单工作区上限。
- 真实 PostgreSQL 18 并发测试（`test_f2_skip_locked_workers.py`）证明 4 并发独立会话在评分、项目分析、播客三队列上实现零重复认领、精确一次完成、过期租约崩溃接管与过期 Worker 凭据 100% 拒写。
- 消除重复租约样板代码，所有受管模块保持 `<= 550` 行与严格单向四层 DAG。

**代价与约束**：
- 高并发下若单机同时开启几十个 Worker 轮询，认领事务上的亚毫秒准入锁可能成为微热点；当前定位（`1..64` 级 LLM Worker，单任务耗时数秒至数分钟）认领占比 `< 0.1%`，远非瓶颈。若未来扩展至数百无状态短任务 Worker，可按 `workspace_id % K` 对 `admission_lock_key` 分片。
