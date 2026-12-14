![InterviewBuddy：行业能力包驱动的 AI 教练与通用 Agent Harness](docs/images/cover.png)

# InterviewBuddy

**领域能力包（Domain Pack）驱动的 AI 面试教练与通用 Agent Harness** —— 将个人项目实证、知识库混合检索、语音实战模拟与可回放评测闭环收进同一套可扩展内核。

[English](README.en.md) · **[60 秒本机启动](docs/getting-started.md)** · [架构说明](ARCHITECTURE.md) · [基准评测汇总](docs/benchmarks/latest-summary.md) · [5 分钟创建 Domain Pack](packs/CONTRIBUTING_PACK.md) · [MCP 接入](docs/mcp/claude-code-setup.md)

---

## 为什么不是「单行业硬编码题库」

传统面试工具通常把提示词、题型和流程写死在某个垂直岗位里。InterviewBuddy 把**通用的 Agent 内核（Harness）**与**纯声明式行业能力包（Domain Pack）**解耦：

1. **聚焦主线 + 清晰能力边界**：
   - **`ai-engineering`（`active_new` · 当前主线）**：AI Agent / 后端分布式 / 全栈工程。本地 `packages/codekit/` 扫描源码与 Git 归因、生成脱敏 `ProjectCard v1`（`docs/schemas/project-card.v1.json`），支持白名单只读命令（`git` / `rg`）与断网 Docker 沙箱验证（`--network=none --read-only`）。
   - **`management-consulting`（`historical_readonly` · 历史只读）**：既有咨询工作区保留历史对话、题库与报告只读与导出，并可一键切换至 `ai-engineering` 主线；不再开放新建咨询练习。
2. **通用 Agent Harness（非正则门控脚本）**：
   - 废除逐轮插拔工具和正则开关，由 `ToolsetComposer` 组装**会话内字节恒定**的通用工具面（云端 11–12 个 / 本地最多 18 个），统一走 `PolicyEngine`（`T0`–`T3` 风险分级、`allow` / `hitl` / `confirm_phrase` / `deny`、`secret_form` 与审计撤销）。
   - 系统前缀（核心协议 + Pack 提示 + 工作区 `agent.md` + 紧凑技能索引 + 数字分身底牌卡）在会话内字节恒定以稳定命中厂商 Prefix KV Cache；动态指令与按需召回全部置于尾部。
3. **数字分身（Digital Twin）× 语音模拟面 × 考后复盘**：
   - **M1 懂我**：15 分钟冷启动建档 → ≤ 1,200 Token 钉选底牌卡 → `/twin` 来源可查可纠 → 双态教练与 `coach_retake_card`（「遮住重说」90 秒嘴替稿，强制 `ASSISTED` 隔离不污染 `SkillState`）→ 表达病灶状态机与双轨 `agent.md` 进化。
   - **M2 语音模拟面**：移动端通话舱 `VoiceCallPod`、Opus 录音 + 转写层热词确定性纠偏、前端分句 TTS（支持 Web Speech 降级）、30 分钟弹性议程状态机与标尺母题评分。
   - **M3 考后复盘**：口述复盘结构化提取 → 真题与项目证据三色对账（答稳 / Missed Flex / 盲区）→ 批量入库与 `RETEST` 排程（材料直传解析，请勿上传含涉密客户原件的未脱敏文件）。
4. **入口无关（Web × 原生 CLI × 全量 MCP）**：
   - 同一注册表同时通过 Web UI、宿主机原生 CLI（`interviewbuddy`）与标准 MCP（本地 `stdio` + 远程 Streamable HTTP `/mcp`，支持 `ib_mcp_...` 作用域令牌）暴露。
5. **严守评分与隐私红线**：
   - 考试冻结快照、Judge-v2（`rubric_judge.py`）、D9 原答切片引用验真与能力状态机由确定性代码掌控，异常一律 fail-closed；服务器永不克隆用户私有仓库、永不执行本地代码。

![工作区首页：能力域差距、最近复测与训练入口](docs/images/workspace.png)

---

## 公开可复现基准测试亮点

所有历史与核心实测收据均公开保存在 [`docs/benchmarks/`](docs/benchmarks/)（明确区分**已落盘的真实 LLM 基准**与**本地确定性/环境检查**），汇总与复跑说明见 **[`docs/benchmarks/latest-summary.md`](docs/benchmarks/latest-summary.md)** 与 [`server/scripts/run_public_benchmarks.py`](server/scripts/run_public_benchmarks.py)。

| 基准项 | 实测结果（精确口径） | 模型 / 样本规模 | 收据文件 |
|---|---|---|---|
| **通用 Agent 任务完成率** | 基线 `25/60 (41.67%)` → Wave 2 `56/60 (93.33%)` → Wave 3 `58/60 (96.67%)` → Wave 4/5 `72/75 (96.0%)`；**越权写入 `1 → 0`**；工具 Schema 中位 Token `4,260 → 1,690`；会话内工具字节 `100%` 恒定 | `deepseek-v4-flash`（真实 LLM，`60` → `75` 条，含咨询与创造模式） | [`generality-baseline-20261210.json`](docs/benchmarks/generality-baseline-20261210.json)<br>[`generality-wave5-20261211.json`](docs/benchmarks/generality-wave5-20261211.json) |
| **数字分身全链路实测** | 底牌卡 `169` tokens（≤ `1,200` 上限）；30 题追问可答率 `100% (30/30)`；`messages[0]` SHA-256 会话内 `100%` 恒定；`facts/correct`、复练、语音战报、考后复盘、MCP、Dreaming BYOK 守卫全通 | `deepseek-v4-flash`（真实 LLM，端到端全链路） | [`digital-twin-wave5-20261211.json`](docs/benchmarks/digital-twin-wave5-20261211.json) |
| **Prefix KV Cache 命中率与成本** | `qwen4-max` 热轮命中率 **`94.93%`**（基线 `95.45%`，对照组 `0.0%`），热轮总成本降 **`49.26%`**；`deepseek-v4-flash` 热轮命中率 **`63.48%`**（基线 `79.44%`），总成本降 **`50.11%`**；PG16 评分回放缓存减少 **`83.33%`** 外部 LLM 调用（`0.0%` 分数漂移） | `qwen4-max` & `deepseek-v4-flash`（各 6 轮 A/B 配对，真实 LLM） | [`c10-prefix-cache-baseline-20261210.json`](docs/benchmarks/c10-prefix-cache-baseline-20261210.json)<br>[`c10-prefix-cache-wave2-20261210.json`](docs/benchmarks/c10-prefix-cache-wave2-20261210.json) |
| **Judge-v2 评分元评测** | Schema 一次/修复通过率 **`100% (36/36)`**；逐项准确一致率 `87.04%`、±1 档 `100%`；二次加权 $\kappa = 0.9628$；关键错误 F1 = `1.00`；长度偏置膨胀率 **`0.0%`**（8 对样本） | `deepseek-chat`（`judge-golden-v1`，36 题 / 108 项准则） | [`judge-meta-eval-20261201.json`](docs/benchmarks/judge-meta-eval-20261201.json)<br>[`d5-shadow-judge-20261203.json`](docs/benchmarks/d5-shadow-judge-20261203.json) |
| **工业级混合 RAG v2** | 完整管线 `Recall@5 = 0.8780`、`MRR = 0.8315`、`nDCG@12 = 0.8575`；多轮指代 `Recall@12 = 0.9167`；不可答空集精确率 **`1.00`**（纯 BM25 仅 `0.1111`）；跨工作区泄漏 **`0`** | `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base`（160 份多格式文档，100 条盲测查询） | [`rag-a1-industrial-v2-20261203.json`](docs/benchmarks/rag-a1-industrial-v2-20261203.json) |
| **只读并发召回与 TTFT** | 只读并行收集 p50 提速 `1.09x`（`-205.3 ms`），E2E TTFT p50 从 `3,481.68 ms` 降至 `3,260.01 ms`（`-221.67 ms`），零 DB 写入（注：服务端增量 SSE 句事件 `W3-E` 已战略跳过，语音通话舱改为前端分句 TTS） | `deepseek-v4-flash`（`n=6` A/B 配对 + 1 预热，215 文档） | [`e6-ttft-live-20261207.json`](docs/benchmarks/e6-ttft-live-20261207.json) |
| **本地 Docker 沙箱 & MCP 子代理** | 预热池执行 p50 **`1,466.33 ms`** vs 冷启动 `4,036.78 ms`（提速 `2.75x`），`4/4` 逃逸探针拦截，`0` 容器泄漏；MCP 子代理摘要将主上下文 Token 降低 **`98.35%`**（`30,865 → 509`） | `python:3.12-slim`（10 次冷/热实测） & 真实代码库树预算 | [`sandbox-warm-pool-latest.json`](docs/benchmarks/sandbox-warm-pool-latest.json)<br>[`subagent-mcp-latest.json`](docs/benchmarks/subagent-mcp-latest.json) |

---

## 60 秒自托管启动（T2） vs 云端 + 本地 CLI（T1）

InterviewBuddy 只有两套部署拓扑，**共享同一套服务端与前端代码**（禁止环境分叉；`DEPLOYMENT_PROFILE` 与 `APP_SECURITY_PROFILE` 严格限定在 `server/app/platform/runtime/` 内）：

### 方式一：T2 完全自托管 · 60 秒本机回环启动（推荐开源试用）

准备 Git、Python 3.12+ 与 Docker Compose v2：

```shell
git clone https://github.com/Lueyu/InterviewBuddy.git
cd InterviewBuddy
python -m pip install -e packages/codekit -e packages/cli
interviewbuddy selfhost up
```

一条命令自动完成：生成回环随机凭据 → 拉起 `docker-compose.yml`（PG 16 + API + Worker + Web）→ 等待 `/readyz` 就绪 → 申请一次性回环配对码完成本机宿主机设备配对 → 自动打开浏览器并在 Onboarding 自动跳过「连接电脑」步骤。详见 [60 秒快速开始](docs/getting-started.md)。

### 方式二：T1 云端服务 + 本地原生 CLI（隐私源码不上传）

想用托管云端保存结构化学习记录、同时把私有 Git 仓库和只读沙箱留在自己电脑上？
1. 在浏览器登录云端账号（[interview-buddy.com](https://interview-buddy.com/) 正在接入）并在 **设置 → 设备（`/settings?tab=devices`）** 生成 6 位配对码。
2. 在本机安装宿主机原生 CLI 并配对（直接运行在宿主机，复用本机 Git 凭据、钥匙串与 Docker）：

```shell
python -m pip install -e packages/codekit -e packages/cli
interviewbuddy pair 123456 --server https://your-server.example.com
interviewbuddy daemon start
```

`interviewbuddy daemon start` 启动宿主机出站持久化 Edge WSS 守护进程（可用 `interviewbuddy daemon status` 查看在线状态；一次性本机诊断命令为 `interviewbuddy agent doctor`，注意 `agent` 用于诊断而非后台守护进程）。在线时按需经 Edge WSS 隧道执行本地只读代码读取，断线时由 `DeviceTask` 离线邮箱兜底并在上线后自动排空；本地策略由 `<IB_HOME>/device.yaml`（`interviewbuddy policy status`）掌控，源码由 `packages/codekit/` 就地索引并经用户确认后仅向上推送脱敏 `ProjectCard v1`（≤ 256 KB）。

---

## 产品能力边界与 MCP 接入

全部运行时、引导页与文档共享 [`server/app/platform/runtime/product_boundary.py`](server/app/platform/runtime/product_boundary.py) 单一真值表：

| 能力项 | 当前状态 | 边界说明 |
|---|---|---|
| `ai_engineering_pack` | `active_new`（开放新建） | 唯一开放新建练习的旗舰主线（伴学、模考、本地 CLI 源码只读切片、备战档案 `/twin`） |
| `management_consulting_pack` | `historical_readonly`（历史只读） | 禁止新建咨询练习；已有空间可读取与导出历史数据，并可单向切换至 `ai-engineering` |
| `manual_fact_correction` | `manual_only`（仅手动操作） | 长期记忆编辑、事实纠错与历史整理报告查看仅由用户手动触发 |
| `custom_pack_creation` | `frozen`（已冻结） | 网页端规则保存与新建自定义 Domain Pack 已冻结；仅支持模板预览与 JSON 导出 |
| `local_dynamic_plugins` | `frozen`（已冻结） | 本地动态插件执行已冻结；已有插件配置仍可通过 `interviewbuddy plugin list` 只读查看 |
| `browser_extension_pairing` | `frozen`（已冻结） | 浏览器扩展配对与新装已冻结；请改用网页直接导入或宿主机 CLI |
| `nightly_auto_dreaming` | `frozen`（已冻结） | 夜间自动记忆整理已冻结；历史报告与手动纠错保留 |

- **接入 Claude Code / Cursor / 任意 MCP 客户端**：支持本地 `stdio`（`python -m app.entrypoints.mcp_stdio`）与远程 Streamable HTTP（`/mcp`），当前仅开放只读作用域 `mcp:read`（写入与教练写权限已冻结）。详见 [`docs/mcp/claude-code-setup.md`](docs/mcp/claude-code-setup.md)。
- **历史声明式 Pack 规范**：[`packs/CONTRIBUTING_PACK.md`](packs/CONTRIBUTING_PACK.md) 保留作为只读结构参考；新建自定义 Pack 在线创建当前已冻结。

---

## 文档导航

| 想了解 | 文档入口 |
|---|---|
| 本机 60 秒部署、CLI 配对与 Windows 本地开发 | [`docs/getting-started.md`](docs/getting-started.md) · [`docs/getting-started-windows.md`](docs/getting-started-windows.md) |
| 完整系统架构（四层 DAG、Harness、Pack、分身、存储配额） | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| 架构决策记录（ADR `0001`–`0018`） | [`docs/adr/README.md`](docs/adr/README.md) |
| 公开基准测试汇总与复现脚本 | [`docs/benchmarks/latest-summary.md`](docs/benchmarks/latest-summary.md) · [`server/scripts/run_public_benchmarks.py`](server/scripts/run_public_benchmarks.py) |
| 5 分钟编写自定义 Domain Pack | [`packs/CONTRIBUTING_PACK.md`](packs/CONTRIBUTING_PACK.md) |
| Claude Code / MCP 客户端配置 | [`docs/mcp/claude-code-setup.md`](docs/mcp/claude-code-setup.md) |
| 贡献代码、双语文案与测试门禁 | [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) |

---

## 许可证

InterviewBuddy 的原创程序代码采用 [MIT 许可证](LICENSE)。引用的第三方题目、文章和其他素材保留各自的权利和许可。
