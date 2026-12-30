# 快速开始：60 秒自托管（T2）、CLI 配对（T1）与本地开发

> 完整图文操作手册（4 组 8 篇，覆盖伴学技能、全双工语音、测评沙箱、9 支柱题库、CLI 与 FAQ）见在线文档中心：**[https://www.interview-buddy.com/docs](https://www.interview-buddy.com/docs)**。

准备 Git、Python 3.12+ 与带 Compose v2 的 Docker（Windows / macOS 可用 Docker Desktop）。InterviewBuddy 的服务端与前端在 **T1（云端 + 本地原生 CLI）** 与 **T2（完全自托管）** 之间共享同一套代码底座；**严禁在业务层按环境分叉**，拓扑默认值仅由 `server/app/platform/runtime/` 内的 `DEPLOYMENT_PROFILE` 与 `APP_SECURITY_PROFILE` 决定。

---

## 1. 安装宿主机原生 CLI 与 `codekit`

无论是 T2 自托管一键启动，还是 T1 连接云端执行本地源码深挖与 Docker 沙箱，都建议在宿主机专用 Python 3.12+ 环境中安装两个本地包（直接运行在宿主机，以便复用本机 Git 凭据、系统钥匙串与 Docker）：

```shell
git clone https://github.com/Lueyu/InterviewBuddy.git
cd InterviewBuddy
python -m pip install -e packages/codekit -e packages/cli
```

安装完成后可通过 `interviewbuddy --version` 核对版本，并通过 `interviewbuddy --help` 查看全部 11 组子命令：`pair`、`daemon`、`model`、`agent`、`policy`、`research`、`curriculum`、`plugin`、`byok`、`mcp`、`selfhost`（短别名 `up` / `reconnect` 等价于启动/重连后台守护）。

> 如果仅需连接线上服务（T1）而不克隆本仓库，也可直接通过官方包源运行：`npx -y interviewbuddy pair <6位配对码> --server https://www.interview-buddy.com` 或 `uv tool install --upgrade interviewbuddy-cli`。

---

## 2. 路径 A：T2 完全自托管 · 60 秒本机启动（推荐）

在仓库根目录执行：

```shell
interviewbuddy selfhost up
```

该命令按以下顺序完成幂等回环启动：
1. 生成/复用仅限当前用户权限的回环环境文件（默认 `DEPLOYMENT_PROFILE=self_hosted`、`APP_SECURITY_PROFILE=oss_local`，仅绑定 `127.0.0.1`）。
2. 执行 `docker compose` 拉起 `postgres`（`pgvector/pgvector:pg16`，支持 `halfvec`）、`server`（API）、`worker`（`app.entrypoints.workers.project_worker`）与 `web`（Nginx + React SPA）。
3. 轮询 `/readyz` 就绪后，调用 `/api/v1/devices/pair/start` 与 `/api/v1/devices/pair/complete` 自动完成本机设备配对，将设备令牌写入系统钥匙串（或 `0600` `.credentials` 回退文件），并在本地 `<IB_HOME>` 写入 `config.toml`（无密钥）。
4. 后台拉起宿主机原生 Edge WSS 守护进程（`interviewbuddy daemon start`，上线时自动排空离线邮箱），并打开本机工作台（`http://127.0.0.1:5173/`）。
5. 进入首次引导 `OnboardingWizard` 时，系统检测到 `device_paired === true` 会**自动跳过第 5 步「连接电脑」**，直接进入训练工作台。

常用配套参数与运维命令：
- 使用严格人工登记模式（不启用 `oss_local` 自动登记 `recovery_control`）：`interviewbuddy selfhost up --hardened`
- 仅启动容器与配对、不拉起守护进程/浏览器：`interviewbuddy selfhost up --no-agent --no-browser`
- 查看状态与停止栈：`interviewbuddy selfhost status`、`interviewbuddy selfhost down`
- 手动使用特定私有环境文件（例如兼容既有 `personal/runtime/personal.env`）：`interviewbuddy selfhost up --env-file personal/runtime/personal.env`

> **安全边界提示**：恢复自外部备份的数据库默认保留 `RECOVERY_QUARANTINED` 隔离状态，`oss_local` 自动引导绝不会覆盖已有 `RESTORE` 隔离记录或 `hardened` 门禁。备份与恢复规程见 [`../deploy/BACKUP_RECOVERY.md`](../deploy/BACKUP_RECOVERY.md)。

---

## 3. 路径 B：T1 云端服务 + 本地设备配对

如果你连接已部署的云端服务，只需将本机作为执行代码深挖、只读 `git`/`rg` 与本地 Docker 沙箱的设备节点：

1. 在浏览器登录云端工作区，打开 **设置 → 设备（`/settings?tab=devices`）** 生成 6 位一次性配对码。
2. 在本机执行配对与设备守护进程：

```shell
interviewbuddy pair <6位配对码> --server https://your-server.example.com
interviewbuddy up
interviewbuddy daemon status
```

> 提示：`interviewbuddy up`（等价于 `interviewbuddy daemon start`）启动后台出站 Edge WSS 守护进程；`interviewbuddy agent doctor --readonly` 为一次性只读自检命令，不会作为常驻守护进程运行。

配对后的常用本地操作（与 [`packages/cli/interviewbuddy_cli/main.py`](../packages/cli/interviewbuddy_cli/main.py) 保持严格一致）：
- **本地深度分析、导出并确认推送脱敏卡片**：
  ```shell
  interviewbuddy research /path/to/your-repo --deep --export-card --push
  ```
- **生成/导入可交互 HTML 架构精讲与管理本地 A2A 代理（`codex` / `claude`）**：
  ```shell
  interviewbuddy curriculum runners
  interviewbuddy curriculum tasks
  ```
- **管理本机目录访问策略（`ask | workspace | global`）与授权根目录**：
  ```shell
  interviewbuddy policy status
  interviewbuddy policy add /path/to/your-repo
  interviewbuddy policy mode ask
  ```
- **管理本机模型密钥（仅存系统 Keychain，不上传云端）与 BYOK 路由**：
  ```shell
  interviewbuddy model setup
  interviewbuddy model list
  interviewbuddy byok status
  ```
- **本机一次性健康诊断与同源校验升级**：
  ```shell
  interviewbuddy agent doctor
  interviewbuddy daemon upgrade
  ```

---

## 4. 产品能力边界与 MCP 接入

所有新建入口与运行时边界均由 [`server/app/platform/runtime/product_boundary.py`](../server/app/platform/runtime/product_boundary.py) 与 [ADR 0024](adr/0024-dual-career-pack-isolation-and-binding.md) 统一约束：
- **`active_new`（双旗舰开放新建）**：`ai-engineering` AI 工程主线（伴学、`/repo` `/sysdesign` `/tech-tutor`、9 支柱题库、代码沙箱、全双工语音 `/voice`、备战档案 `/twin` 与 `/settings?tab=devices` 本机配对）与 `management-consulting` 管理咨询主线（`/case`、`/pei`、商业方案测评与文档脱敏）；每个账号在完成首次引导或产生会话/测评后锁定单一职业方向，防跨方向数据污染。
- **`historical_readonly`（历史只读）**：既有历史归档工作区保留只读查阅与 JSON 导出，不污染当前绑定方向。
- **`manual_only`（仅手动操作）**：记忆手动编辑/置顶/撤回、`/learn` Diff 审批写入 `agent.md` 与历史报告查阅。
- **`frozen`（已冻结）**：自定义 Domain Pack 新建与规则保存、本地动态插件执行（已有配置可只读查看）、浏览器扩展新配对与夜间自动记忆整理。

配对或启动本地服务后，可通过两种方式将只读上下文接入外部通用 Agent：
- **本地 `stdio`**：运行 `python -m app.entrypoints.mcp_stdio --client-name claude-code-local`
- **远程 Streamable HTTP**：通过 `POST /api/v1/mcp/tokens` 签发只读作用域令牌（`mcp:read`），再配置 `https://<host>/mcp`（写入与教练写权限已冻结）。

完整配置片段与审批边界见 **[`mcp/claude-code-setup.md`](mcp/claude-code-setup.md)**。

---

## 5. Windows 与源码直跑注意事项

若不使用 Docker Compose 一体化启动，而在 Windows 上分别源码运行前后端与 Worker（详见 [`getting-started-windows.md`](getting-started-windows.md)）：

1. **PostgreSQL 16 + `pgvector` 0.7+**：迁移 [`server/migrations/20261210_halfvec_and_podcast_object_store.sql`](../server/migrations/20261210_halfvec_and_podcast_object_store.sql) 会在检测到 `halfvec` 类型时将 `search_chunks` 与 `memory_items` 向量列升级为 `halfvec(512)` / `halfvec(1024)`；推荐直接使用 `pgvector/pgvector:pg16` 镜像。若底层 PG 未装 `halfvec`，迁移会安全保留原列。
2. **前端构建与凭据隔离**：`web/` 构建仅传 `VITE_API_BASE=/api/v1`（见 [`docker-compose.yml`](../docker-compose.yml)），**严禁设置 `VITE_API_TOKEN`**；API 访问令牌仅在浏览器运行时由用户登录输入并存入当前标签页 `sessionStorage`。
3. **三进程同时启动**（`server/` 目录下）：
   - API 服务：`python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`
   - 统一后台 Worker（处理项目分析、Exam Judge-v2 评分与学习笔记；夜间自动 Memory Dreaming 当前已冻结）：`python -m app.entrypoints.workers.project_worker`
   - 本地 Edge WSS 守护进程（可选，需先配对）：`interviewbuddy daemon start`
4. **运行隔离测试**：始终使用 `server/run_isolated_tests.py`（自动建 `*_test` 独立库并清空外部收费 Key）：
   ```shell
   cd server
   python run_isolated_tests.py tests -q --tb=short
   ```
5. **历史声明式 Pack 规范参考**：[`../packs/CONTRIBUTING_PACK.md`](../packs/CONTRIBUTING_PACK.md) 保留为只读结构参考；在线新建自定义 Domain Pack 当前已冻结。
