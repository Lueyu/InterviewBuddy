# CAREER-36 · Wave 2 (W2) 完成交接单

- **分支 / 工作树**：`feat/career36-w2-reliability-and-edge`（切自 W1 合入后的 `origin/dev` `680dd24`）
- **覆盖清单**：全部 16 项后端 / Harness / Edge WSS / CLI / 容器与运维审计问题（`IB-08, IB-09, IB-10, IB-11, IB-12, IB-14, IB-15, IB-19, IB-24, IB-25, IB-26, IB-27, IB-28, IB-29, IB-38, IB-39`）

---

## 一、三轨核心改动摘要

### 轨道 A · Harness 权限、ReAct 预算与 MCP 控制层（`IB-08, 14, 25, 26, 27, 28`）
- **`IB-08`**：新增 `server/app/ai/harness/policy/mode_guard.py`，收紧只读即时生效，放宽只读（`readonly -> normal`）强制走绑定 `(workspace_id, session_id, actor_account_id, prior_mode, resource_version, expires_at, single_use_nonce)` 的可信 Web HITL 一次性确认；同轮收紧后立即同步 `ctx.session_write_mode = "readonly"` 拦截后续动作。
- **`IB-14`**：新增 `server/app/ai/harness/loop/budget_guard.py`，ReAct 每轮与多工具批次内**每次派发前**重查单调时钟 `time.monotonic()` 与 DB 取消位，透传剩余预算并包裹 `asyncio.timeout_at`，超时零新派发，在途超时标 `outcome_unknown=True` + `check_receipt_before_retry=True`。
- **`IB-25`**：`domains/study/plugin.py`、`turn_loader.py`、`voice_mock.py` 彻底分离平台硬限（`PLATFORM_VOICE_DAILY_MOCK_HARD_LIMIT=2`）与个人提醒偏好（`effective_limit = min(hard, personal)`），通过 `Workspace FOR UPDATE` 消除末额并发竞争，Chat 与 REST 一致暴露分离上限。
- **`IB-26`**：`toolset.py` 将冻结能力 `call_local_plugin` 移出候选工具面（保留执行期 409 拒绝），`sandbox_run` 校验在线状态；CLI `daemon_ws.py` 经真实探测 `docker`/`git` 后才声明能力。
- **`IB-27`**：`harness/mcp/server.py`、`gateway.py`、`api/v1/mcp_http.py` 修复默认上下文解析 `TypeError`，缺失身份或非法头 fail-closed 返回结构化 `McpUnauthorizedError` / HTTP 400，严禁跨空间 `workspace_id`（含嵌套 `params.workspace_id`）。
- **`IB-28`**：`coach_contract.py`、`visual_dedup.py`、`orchestrator.py` 清洗模型侧不可信 `force_retake`，仅可信用户展开覆盖静默偏好；自动重练卡计数仅在 `save("completed")` 后按消息 ID 原子幂等递增。

### 轨道 B · 短事务受理、无环冷启装配、版本化迁移与停机恢复（`IB-15, 19, 24, 38, 39`）
- **`IB-15`**：拆分 `server/app/api/v1/study_chat_accept.py` 实现三阶段受理（短事务校验幂等键与容量并立即 `COMMIT` 释放行锁 → 锁外慢资料检索/外调 → 写回前按 `attempt`/`accept_version`/`cancelled`/租约围栏校验），彻底消除慢检索持锁导致同会话读 55P03。
- **`IB-19`**：清除 `rubric_judge.py`、`bootstrap.py`、`tools/registry.py`、`exam_hooks.py` 全部 4 处反向动态导入，新增 `entrypoints/runtime_assembly.py` 由 Web/Worker/MCP 顶层装配并完整后再发布注册表；强化 `test_architecture_boundaries.py` 检测静态/相对/字面动态反向导入并附 9 项负例测试；验证 `--noconftest` 两种冷启动导入顺序全绿。
- **`IB-24`**：重写 `server/migrate.py` 引入 `schema_migrations(filename, sha256, applied_at)`、PostgreSQL `pg_advisory_lock` 单写互斥、每文件独立事务原子回滚、篡改校验和报错与 `R__*` 可重复修复约定；`main.py` 建表加 `pg_advisory_xact_lock`。
- **`IB-38`**：清理 `competency.py` `>= 3` 后不可达 `< 2` 分支；在 `.github/workflows/ci.yml` 新增阻断式 `static-gates` 任务（架构边界冷启 + Ruff 高危错误阻断），`test_ci_gate.py` 11/11 全绿。
- **`IB-39`**：将 `main.py`、`service.py`、`router.py`、`executor.py` 静默吞错改为低基数结构化原因码日志；`executor.py` 明确区分 `USER_CANCELLED` vs `SHUTDOWN_CANCELLED`，清理后重新抛出 `CancelledError` 保留父级取消语义，并按阶段区分 `QUEUED` 回退与在途 `OUTCOME_UNKNOWN`。

### 轨道 C · Edge WSS 代次围栏、移动端诚实边界、容器制品与离线 CLI（`IB-09, 10, 11, 12, 29`）
- **`IB-09`**：新增 `domains/devices/ws_approval_state.py`，为每次 WSS 连接分配单调 `connection_epoch`，审批绑定 `(device_id, request_id, connection_epoch)` 并严格区分 `pending / approved_by_user / delivered / acked / executed / denied / delivery_failed / outcome_unknown / expired_on_disconnect`，换线失效旧代次、发送失败绝不留 `approved` 且 `replay_allowed=False`；CLI `daemon_ws.py` 同步校验代次与发送 `ask_approval_ack`。
- **`IB-10`**：移除 `EdgeStatusCapsule.tsx` 与 `web/src/api/devices.ts` 中不可执行的移动端远程刷新与 `catch` 假成功提示，改为诚实本机执行指引、最近同步时间与只读状态刷新。
- **`IB-11`**：新增零 DB 依赖的 `domains/devices/cli_artifacts.py`，在 `server/Dockerfile` 构建期生成并自检 `/app/dist/cli-artifacts`（双 tar.gz + SHA-256 `manifest.json`，只读权限，移除源码树），`docker-compose.yml` 通过 `CLI_ARTIFACTS_DIR` 零宿主机挂载同源提供。
- **`IB-12`**：安装脚本（POSIX & PowerShell 5.1 零 `&&`）校验 SHA-256 并直接调用显式定位的可执行路径；CLI `main.py` 增加 `--version`，`README.md` / `README.en.md` / `docs/getting-started.md` 与 `main.py` 实际子命令完全对齐。
- **`IB-29`**：`domains/devices/__init__.py` 改为 PEP 562 延迟导入，离线 CLI 测试在完全无 `DATABASE_URL` / `API_TOKEN` 环境下 `app.db`/`app.config` 零加载通过。

---

## 二、验收实证

| 验证项 | 结果 |
| --- | --- |
| 轨道 A 隔离 PG 回归（13 文件） | `73 passed` |
| 轨道 B 隔离 PG 回归（12 文件） | `106 passed` |
| 轨道 C 隔离 PG 回归（5 文件）+ 离线零配置 CLI 测试（3 文件） | `53 passed` + `18 passed` |
| 三轨合拢集成验证（含 `test_v3_edge_wss_e2e.py`、`test_architecture_boundaries.py`、`test_registry_contracts.py` 与 3 个新 W2 套） | `44 passed in 61.35s` |
| 冷启双顺序 `--noconftest` + CI Gate 契约 + Ruff 阻断门禁 | 顺序 1 `3 passed`、顺序 2 `3 passed`、`test_ci_gate.py` `11 OK`、Ruff `All checks passed!` |
| 前端 `typecheck` / `test` / `build` | `tsc --noEmit` 0 错、`367 passed`、`vite build` 0 错 |
| 受管模块 `<= 550` 行与四层依赖门禁 | 全绿（全部修改的受管模块均 `<= 550` 行） |

---

## 三、下一步（会话 3 · W3 入口）

W2 PR 合入 `dev` 后，开启全新会话执行 **W3（前端 11 项 IB + B-01/04/05：`IB-16, 17, 18, 23, 31, 32, 33, 34, 35, 36, 37`）**，按总计划先确认 Figma 获批基准画板（`IB-35`），再分两轨实施并走 `one-pass-delivery` 独立浏览器终验。
