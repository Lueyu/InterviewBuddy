# RSI 优化报告 · 20261222-bugfix-approvals-poll-rate-limit（bugfix · KEEP）

## 一、改了哪些东西
- **改动层级**：Tier 2（Bugfix Track · `tier2_bugfix`）
- **目标错误指纹**：`cd854aabb944c46f`（连带根治同源指纹 `11d252afc5c693fb` 以及被连带拖垮的 `4d614d0e8175a22a`、`/memory`、`/library/summary`、`/exams`、`/projects` 429 连锁报错）
- **分支 / 基线**：`rsi/20261222-bugfix-approvals-poll-rate-limit`（基于 `origin/dev@3ec05d6f`，无损移植自 Dec-18 验证提交 `f85a27f2`，完整保留 PR #378、#385、#408、#413、#415、#416、#417 全部后续改动：Portal 覆盖层、静默无窗守护进程、离线一键重连卡片、`npx/uvx/up` 配对指引与零 ESLint/Knip 债务）
- **改动文件与 Diff 要点**：
  - `web/src/interview/layout/EdgeStatusCapsule.tsx`：重构 `CrossDeviceAskCard` 轮询调度，以自调度 `setTimeout` 替代无条件 `setInterval(..., 5000)`，并由 `EdgeStatusCapsule` 透传 `hasOnlineDevice={isOnline}`：
    1. 遇到 HTTP `401`/`403` 或失效 Cookie 会话错误（`重新登录|账号已变更`）立即熔断轮询（`authPaused = true`），仅在收到 `cp-session-changed`、`DEVICES_CHANGED_EVENT` 或组件重新挂载后恢复；
    2. 引入单调递增 `pollEpoch` 与按次 `AbortController`：当 `cp-session-changed` / `DEVICES_CHANGED_EVENT` 触发会话切换或设备刷新时递增 `pollEpoch` 并中止旧在途请求，旧请求迟到的 `401`/`403` 或响应严格丢弃，绝不冻结新会话轮询；
    3. 遇到 HTTP `429`（含 `AUTH_RATE_LIMITED` / `API_RATE_LIMITED`）遵守响应 `retry_after` 并执行有界指数退避（`min(60s, max((retryAfter + 2)s, 15s * 2^(hits - 1)))`）；在活跃 `429` 退避期间若穿插非 `429` 异常，不缩减 `lastBackoffDelayMs` 退避窗口；200 恢复后重置正常节奏；
    4. 页面处于后台隐藏态（`document.visibilityState === "hidden"`）暂停轮询，切回前台时若处于正常态立即刷新一次、若仍处于退避窗口内则继续按退避延迟调度（防止反复切标签页绕过限流退避）；
    5. 增加 `inFlight` 并发互斥锁并清理死引用与冗余初值（满足 ESLint v10 `no-useless-assignment`）；所有已配对设备均离线且无待决审批时巡检周期降频至 `30s`（在线或存在待审批项维持 `5s`），并保留 `handleDecision` 失败后主动刷新能力。
  - `web/tests/approvals-poll-backoff.test.mjs`：移植并扩展为 8 个确定性虚拟时钟 Red→Green 用例，覆盖 `401` 熔断与重登恢复、`403` 熔断与设备刷新恢复、`429 AUTH_RATE_LIMITED` 连续指数退避与 200 恢复、大 `Retry-After`（25s → 27s）遵守、隐藏页暂停与恢复、离线设备 `30s` 降频、`hidden -> visible` 不绕过活跃 429 退避 + 60s 上限封顶 + 卸载后零请求，以及旧会话在途 `401` 迟到不冻结新会话轮询。

## 二、具体优化思路是什么
- **触发问题与定位证据**：
  - 线上遥测在 `a510c05`（2026-12-16 13:20–13:47 UTC，19 次 `GET /api/v1/devices/approvals/pending`）及 `d442341`（2026-12-17 18:30 UTC，17 次 `GET /devices/approvals/pending`，`diag:api_error:516`）连续捕获 `429 AUTH_RATE_LIMITED`（`retry_after: 6`），并在同一秒内连带将 `/twin/profile`（`diag:api_error:517`）、`/memory`、`/library/summary`、`/exams` 等正常接口一起打成 `429`。
  - 从客户端错误时间戳（`1797427204190` → `1797427209184` → `1797427229166` → `1797427234175` → `1797427239181`）可见精确的 **5 秒**固定间隔。
- **根因拆解**：
  - 后端 `server/app/platform/auth/local_credentials.py:138-150` 对无效凭证请求维护全局单桶 `LocalAuthFailure(id=1)`（容量 10、**每 6 秒回复 1 个令牌**，桶空返回 `429 AUTH_RATE_LIMITED` + `Retry-After: 6`，并由 `server/app/api/errors.py` 自动提取至结构化字段 `error.retry_after`）。
  - 前端顶栏常驻组件 `CrossDeviceAskCard` 只要存在非撤销设备即无条件以 `setInterval(..., 5000)` 每 **5 秒**请求 `/devices/approvals/pending`，且 `catch {}` 完全吞掉 `401`/`403`/`429` 错误不暂停也不退避。
  - 由于 **5s 轮询频率 > 6s 桶回复速率**，任意一个会话过期或失去 Cookie 的标签页在 ~50 秒内即可永久打干全局认证失败桶，造成全站其他正常 API 请求连锁 `429`。
- **方案取舍**：
  - 保留后端全局认证失败令牌桶（防暴力撞库安全边界不可削弱），从前端轮询调度根源修复错误语义、退避策略、会话切换代际隔离与后台/离线降频；本次改动严格聚焦于 `EdgeStatusCapsule.tsx` 最小闭环，不修改全局 `client.ts` 错误解析器。

## 三、为什么觉得有效
1. **因果机理**：首次 `401`/`403` 即刻熔断轮询，彻底消除失效标签页持续消耗全局 10 令牌认证桶的可能；即使因并发请求偶发 `429`，至少 `15s`（远大于 `6s` 回复周期）起步、翻倍至 `60s` 封顶的 `Retry-After` 退避以及切标签页不绕过退避、非 429 异常不缩减退避、代际隔离旧在途请求的保护，保证令牌桶迅速恢复且会话切换安全无竞态。
2. **确定性 Red → Green 与全量前端门禁实证（基于 `origin/dev@3ec05d6f`）**：
   - **Red（补丁前，针对原始 `EdgeStatusCapsule.tsx`）**：`node --import ./tests/register.mjs --test tests/approvals-poll-backoff.test.mjs` 退出码 `1`（补丁前 6/6 核心断言全部失败：`401`/`403` 30s 内连发 7 次、`429 (retry_after=6)` 14s 内撞击 3 次、`429 (retry_after=25)` 26s 内撞击 6 次、隐藏页 25s 内空转 6 次、离线设备 25s 内轮询 6 次）。
   - **Green（补丁后）**：
     - 专项复现测试（`tests/approvals-poll-backoff.test.mjs`）：**8 / 8 passed**（exit `0`）。
     - `npm.cmd run typecheck`（`tsc --noEmit`）：exit `0`。
     - `npm.cmd test`（全量前端单测）：**664 / 664 passed**（exit `0`）。
     - `npm.cmd run lint`（`eslint src`）：exit `0`（0 errors, 0 warnings）。
     - `npm.cmd run knip`：exit `0`（0 warnings）。
     - `npm.cmd run build`（`vite build`）：**`✓ built in 9.88s`**（exit `0`）。
   - **门禁裁决**：`verdict = "KEEP"`。
3. **风险与回滚**：仅涉及单前端组件轮询调度与配套单测，无数据库/协议变更，必要时可 `git revert` 秒级回退。
