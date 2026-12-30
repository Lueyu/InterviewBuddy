<div align="center">

<a href="https://interview-buddy.com">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/cover-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="docs/images/cover.png" />
    <img alt="InterviewBuddy — Evidence-Backed AI Interview Coach & Local-First Agent Harness" src="docs/images/cover.png" width="100%" />
  </picture>
</a>

<br />

### 不再背八股文。用你自己的真实项目、真实代码与隔天盲测，打赢下一场面试。

<p>
  <a href="https://interview-buddy.com"><img src="https://img.shields.io/badge/Live_App-interview--buddy.com-216E4E?style=flat-square&logo=googlechrome&logoColor=white" alt="Live App" /></a>
  <a href="https://www.npmjs.com/package/interviewbuddy"><img src="https://img.shields.io/npm/v/interviewbuddy?style=flat-square&label=npm&color=A8382B&logo=npm&logoColor=white" alt="npm version" /></a>
  <a href="https://pypi.org/project/interviewbuddy-cli/"><img src="https://img.shields.io/pypi/v/interviewbuddy-cli?style=flat-square&label=PyPI&color=2A5568&logo=pypi&logoColor=white" alt="PyPI version" /></a>
  <a href="https://github.com/Lueyu/InterviewBuddy/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Lueyu/InterviewBuddy/ci.yml?branch=dev&style=flat-square&label=CI&logo=githubactions&logoColor=white" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-1C1A17?style=flat-square" alt="MIT License" /></a>
  <a href="https://github.com/Lueyu/InterviewBuddy/stargazers"><img src="https://img.shields.io/github/stars/Lueyu/InterviewBuddy?style=flat-square&color=8A5A19&logo=github" alt="GitHub Stars" /></a>
</p>

<p>
  <a href="https://interview-buddy.com"><b>🌐 在线体验</b></a> ·
  <a href="https://www.interview-buddy.com/docs"><b>📖 在线文档</b></a> ·
  <a href="#quickstart"><b>⚡ 60 秒上手</b></a> ·
  <a href="#features"><b>✨ 核心体验</b></a> ·
  <a href="#architecture"><b>🏗️ 架构与隐私</b></a> ·
  <a href="#benchmarks"><b>📊 实测成绩单</b></a> ·
  <a href="docs/mcp/claude-code-setup.md"><b>🔌 MCP 接入</b></a> ·
  <a href="README.en.md"><b>🇺🇸 English</b></a>
</p>

</div>

---

## 🎯 为什么普通 AI 聊天框练不好面试？

大多数人拿通用聊天机器人备战面试，很快会撞上四个死角：**爱夸你**、**记不住你上次哪漏了**、**看不到你项目的真实代码**、**看完参考答案以为自己会了，换道题照样卡壳**。

**InterviewBuddy** 把「真实项目取证 + 语音追问伴学 + 独立新题盲测 + 长期备战记忆」串成一条**只认实证、不靠自我感动**的闭环：

- 🔎 **追问有凭有据**：连上你的本机只读代码库后，Agent 直接按行号核对实现，专门挑你口述和真实代码对不上的地方深挖。
- 🔄 **学完必须换新题验收**：练习时给提示、给 90 秒嘴替思路；想证明真的掌握，必须隔天独立答一道没见过的新变体题。
- 🔐 **源码永远留在你自己电脑**：私有仓库不上传、不托管，本机按授权路径只读切片或脱敏推送，随时可断连、可撤权。

<div align="center">
  <a href="https://interview-buddy.com">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/images/workspace-dark.png" />
      <source media="(prefers-color-scheme: light)" srcset="docs/images/workspace.png" />
      <img alt="InterviewBuddy 实机工作台预览（支持宣纸浅色与松烟深色双主题）" src="docs/images/workspace.png" width="100%" />
    </picture>
  </a>
  <br />
  <sub><em>现网实拍（<a href="https://interview-buddy.com">interview-buddy.com</a>）—— 自动跟随 GitHub 浅色「宣纸」与深色「松烟」主题切换</em></sub>
</div>

---

<a id="features"></a>
## ✨ 核心体验

| 能力 | 新人能立刻感受到什么 |
|---|---|
| 🎙️ **斜杠伴学 & 全双工语音（`/voice`）** | 像真实面试官一样连续追问（`/grill` `/mianjing` `/sysdesign` `/review`）；支持免按住 VAD 语音伴学、流式分句 TTS 与开口即打断，卡壳时也可点开辅助思路重说（与正式测评严格隔离）。 |
| 📘 **可交互 HTML 架构精讲（`/tech-tutor`）** | 闭卷前后测 + 缺口靶向推演，经审批生成可交互 HTML 架构精讲与 SRS 抽查卡片；支持本机引擎、云端知识库或 `codex` / `claude` 本地 CLI 代理（`interviewbuddy curriculum`）。 |
| 💻 **零索引本地源码核验 & 沙箱** | 一条命令连接电脑后，支持 **Python / TypeScript / Go / Rust** 按需 AST 骨架读取与行号级切片核对；测评内置浏览器 **Pyodide** 与本机断网 Docker 沙箱双引擎。 |
| 🧠 **备战档案、9 支柱题库与通勤播客** | `/twin` 沉淀 1/3/10 分钟口述卡、JD 战情图与能力画像；`/library` 覆盖 9 支柱题库（Mermaid 精讲弹窗 + 错题本）、人工审计长期记忆与支持盲听遮罩的通勤播客。 |
| 🧭 **双旗舰职业主线 & 个性化规则** | 正式开放 **AI 工程** 与 **管理咨询 / 战略 BA** 双主线（一账号一方向防串味）；内置 10 家模型预设、语音 ASR/TTS、`agent.md`、`/learn` 规则沉淀与工作区联网搜索开关。 |
| 🔌 **Web × CLI × 只读 MCP** | 浏览器、11 组宿主机原生命令行与 **Claude Code / Cursor（只读 MCP）** 共享同一内核，随时在开发工具里查阅备战档案与薄弱项。 |

---

<a id="quickstart"></a>
## ⚡ 60 秒快速上手

按你的使用习惯三选一，门槛从低到高：

### 方式 1 · 零安装在线体验（10 秒）

直接打开 **[interview-buddy.com](https://interview-buddy.com)**，手机或电脑浏览器即可开始伴学对话、语音伴学与严肃测评，无需部署任何服务。

---

### 方式 2 · 云端工作台 + 连接你的本地代码库（推荐，源码不上云）

想在网页/手机练习，同时让 AI 结合你电脑上的真实项目追问？

1. 登录 **[interview-buddy.com](https://interview-buddy.com)**，进入 **设置 → 设备（`/settings?tab=devices`）** 生成 6 位一次性配对码。
2. 在存放代码库的电脑终端里任选一种方式安装并配对（**不克隆本仓库**，自动隔离在 `~/.interviewbuddy/venv`，内置国内镜像源兜底）：

**使用 npm（推荐，零 Python 环境门槛）**

```shell
npx -y interviewbuddy pair <6位配对码> --server https://www.interview-buddy.com
npx -y interviewbuddy up
```

**或使用 uv / PyPI**

```shell
uv tool install --upgrade interviewbuddy-cli
interviewbuddy pair <6位配对码> --server https://www.interview-buddy.com
interviewbuddy up
```

> [!TIP]
> `interviewbuddy up` 等价于 `interviewbuddy daemon start`。首次配对会自动注册无窗开机静默常驻与网页「一键唤醒」协议；想随时检查连接或授权范围，运行 `interviewbuddy daemon status` 或 `interviewbuddy policy status`。

<details>
<summary>🛠️ 常用本机 CLI 命令速查（全部 11 组子命令 · 展开）</summary>

```shell
# 查看设备连接状态 & 本机一次性只读自检诊断
interviewbuddy daemon status
interviewbuddy agent doctor --readonly

# 查看或调整本机目录授权策略（ask / workspace / global）
interviewbuddy policy status
interviewbuddy policy add /path/to/your-repo

# 本地深度分析项目、生成并确认推送脱敏项目卡（源码不上传）
interviewbuddy research /path/to/your-repo --deep --export-card --push

# 生成/导入可交互 HTML 架构精讲，或管理本地 codex / claude 编排代理
interviewbuddy curriculum runners
interviewbuddy curriculum tasks

# 本机 CLI 模型密钥配置（仅存系统 Keychain，不上传云端）
interviewbuddy model setup
```

</details>

---

### 方式 3 · Docker 一键完全自托管（60 秒本机跑全栈）

适合想把数据库、后端与前端全部留在自己机器上的开发者（需 Git、Python 3.12+、Docker Compose v2）：

```shell
git clone https://github.com/Lueyu/InterviewBuddy.git
cd InterviewBuddy
python -m pip install -e packages/codekit -e packages/cli
interviewbuddy selfhost up
```

一条命令自动完成：**生成本机随机凭据 → 拉起 PostgreSQL 16 (`pgvector`) + API + Worker + Web → 自动完成本机设备配对 → 打开浏览器工作台**。详细排障与 Windows 源码直跑请看 [60 秒快速开始](docs/getting-started.md) 与 [Windows 本地开发指南](docs/getting-started-windows.md)。

---

<a id="architecture"></a>
## 🏗️ 架构与隐私边界

为什么你的私有代码永远不用上云，而且一台 **2C2G 低配云服务器** 也能流畅撑起整套 AI Agent？答案藏在**端云分治拓扑**里：

```mermaid
flowchart LR
    U["📱 浏览器 / 手机端<br/>伴学 · 语音模考 · 档案 · 复盘"] -->|"HTTPS / SSE"| C["☁️ 轻量云端 API & Worker<br/>Agent Harness · RAG · 记忆 · 评分<br/>PostgreSQL 16 (pgvector)"]
    L["💻 你的本地电脑 (Edge CLI)<br/>私有 Git 仓库 · Tree-sitter AST<br/>系统 Keychain · 断网 Docker 沙箱"] -->|"主动出站加密 WSS 隧道<br/>仅返回授权只读切片 / 脱敏摘要"| C
    M["🔌 Claude Code / Cursor"] -.->|"只读 MCP (stdio / HTTP)"| C
```

- 🔒 **隐私边界写死在拓扑里**：由你电脑上的守护进程主动向外建立加密 `Edge WSS` 隧道；无在线设备时严格 fail-closed 拒答，云端**永不克隆用户私有仓库、永不代跑本地代码**。
- ⚡ **高缓存命中 + 低配友好**：会话内系统前缀与固定工具 Schema 100% 字节恒定，实测命中厂商 Prefix KV Cache 最高 **94.9%**、热轮成本降 **~50%**；云端剥离全部重型本地 ONNX 依赖，在 **2C2G** 容器下稳态仅占 **~145 MiB** 内存。
- ⚖️ **确定性护栏兜底，不让模型“嘴硬”**：考试冻结快照、逐句原答引用验真、越权拦截策略引擎（`T0–T3`）与能力状态机全由确定性代码掌控，异常一律 fail-closed，绝不靠堆字数骗高分。

深入四层单向无环架构、请求生命周期与全部架构决策记录，见 [架构说明](ARCHITECTURE.md) 与 [ADR 决策目录](docs/adr/README.md)。

---

<a id="benchmarks"></a>
## 📊 公开实测成绩单

> 以下结果**全部来自真实 LLM 调用、跨模型家族异构裁判与锁定留出盲测集**（零 Mock、零合成数据凑数），原始 JSON 凭证与复现命令均已入库 [`docs/benchmarks/`](docs/benchmarks/)。

| 评测维度 | 核心实测结果 | 评测基准与规模 | 凭证 |
|---|---|---|---|
| 📚 **端到端 RAG v3** | 忠实度 **100% (`69/69`)** · 引用准确 **98.5% (`67/68`)** · 超纲拒答 **100% (`10/10`)** · 全流程零瑕疵 **29/30** | `Qwen3-4B` 检索/精排 + `DeepSeek-V3.2` 生成 / `Qwen2.5-72B` 异构裁判（30 题分层盲测） | [报告](docs/benchmarks/rag-v3-e2e-generation-eval-20261215.md) |
| 🧠 **多跳长记忆（零 Neo4j）** | Flagship QA：**LongMemEval-S** **81.0%**（`AllEv@5 96.2%` / OOD 拒答 **100%**）· **LoCoMo** **72.5%** · 内域盲测 **100%** | 锁定 240 题国际公开集 + 内域盲测（常规题 0ms 触发延迟税） | [报告](docs/benchmarks/slice2c-multihop-report-20261219.md) |
| 🔍 **跨语言零索引取证** | Flagship **28/28 (100%)** · Economy **26/28 (92.9%)** · 磁盘行号核验 **100%** · 反事实陷阱全拦 | Python / TS / Go / Rust 28 个真实仓库任务（含 `hashicorp/raft`、`mini-redis`） | [报告](docs/benchmarks/edge-crosslang-a5-20261219.md) |
| 🤖 **通用 Agent 完成率** | 任务完成率 **41.7% → 96.0% (`72/75`)** · 越权写入 **`1 → 0`** · 工具 Schema 瘦身 **60%** | `deepseek-v4-flash` 真实调用（75 条跨场景用例） | [凭证](docs/benchmarks/generality-wave5-20261211.json) |
| ⚖️ **Judge-v2 评分校准** | 与专家一致度 **κ = 0.963** (`deepseek-chat`) / **0.949** (`qwen4-max`) · 长度注水膨胀 **0.0%** · 反事实 **4/4** | 36 题 / 108 准则 + 8 组长短对抗 + 3x 重复方差（`0.0`） | [V4](docs/benchmarks/judge-meta-eval-20261201.json) · [W4](docs/benchmarks/w4-judge-recheck-20261214.json) |
| ⚡ **成本、轻量与自愈** | Prefix Cache 命中 **94.9%**（热轮省 **~50%**）· 2C2G 容器稳态 **144.5–148.8 MiB** · RSI 自动回滚 **5/5** | `qwen4-max` / `deepseek-v4-flash` + 2C2G Docker 压测 + 隔离 PG 演练 | [汇总](docs/benchmarks/latest-summary.md) |

<details>
<summary>🧪 一键复现本地确定性基准 & 查看完整历史凭证清单（展开）</summary>

在仓库根目录运行本地公开基准脚本，验证反幻觉引用、安全越权拦截、2C2G 依赖与工具字节恒定性，并汇总全部入库实测凭证：

```shell
python server/scripts/run_public_benchmarks.py
```

- 完整 7 大支柱汇总报告：[`docs/benchmarks/latest-summary.md`](docs/benchmarks/latest-summary.md)
- 其他实测凭证：[意图路由 B10 (105/108)](docs/benchmarks/routing-b10-live-20261215.json) · [数字分身全链路 (30/30)](docs/benchmarks/digital-twin-wave5-20261211.json) · [Docker 沙箱预热池 (2.75x 提速)](docs/benchmarks/sandbox-warm-pool-latest.json) · [MCP 子代理诚实权衡对照](docs/benchmarks/subagent-mcp-latest.json) · [RSI Watchdog 自动回滚 (5/5)](docs/benchmarks/rsi-watchdog-validation-20261219.json)

</details>

<details>
<summary>📋 当前产品能力边界与只读 MCP 说明（单一真值表）</summary>

全部运行时门禁与前端入口共用 [`server/app/platform/runtime/product_boundary.py`](server/app/platform/runtime/product_boundary.py)（状态枚举：`active_new` / `historical_readonly` / `manual_only` / `frozen`）：

| 能力项 | 状态 | 说明 |
|---|---|---|
| `ai-engineering`（AI 工程主线） | ✅ 开放新建 (`active_new`) | 伴学、模考、本地源码核验、备战档案 `/twin` 全面开放 |
| `management-consulting`（管理咨询主线） | ✅ 开放新建 (`active_new`) | Case 实战、Exhibit 图表推演、PEI 深挖与方案写作全面开放 |
| 记忆编辑与事实纠错 | 🖐️ 仅手动触发 (`manual_only`) | 用户显式确认修改，后台不静默改写你的个人事实 |
| MCP 外部接入（Claude Code / Cursor） | 📖 只读开放 (`mcp:read`) | 支持本地 `stdio` 与远程 Streamable HTTP `/mcp`，详见 [MCP 配置指南](docs/mcp/claude-code-setup.md) |
| 自定义 Domain Pack / 本地动态插件 / 浏览器扩展 / 夜间自动记忆整理 | 🧊 当前冻结 (`frozen`) | 聚焦双旗舰主线体验，已有历史记录保留只读（`historical_readonly`）与导出 |

</details>

---

## 🗺️ 文档导航

| 你想了解 | 直达入口 |
|---|---|
| 📖 在线产品与操作文档中心（4 组 8 篇 + `Ctrl+K` 检索） | **[interview-buddy.com/docs](https://www.interview-buddy.com/docs)** |
| 🚀 60 秒部署、CLI 配对与 Windows 本地源码直跑 | [`docs/getting-started.md`](docs/getting-started.md) · [`docs/getting-started-windows.md`](docs/getting-started-windows.md) |
| 🏗️ 完整系统架构（四层 DAG、Agent Harness、记忆与存储） | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| 📐 架构决策记录（ADR `0001`–`0025`） | [`docs/adr/README.md`](docs/adr/README.md) |
| 📊 公开基准评测报告与复现脚本 | [`docs/benchmarks/latest-summary.md`](docs/benchmarks/latest-summary.md) · [`run_public_benchmarks.py`](server/scripts/run_public_benchmarks.py) |
| 🔌 将备战档案接入 Claude Code / Cursor（MCP） | [`docs/mcp/claude-code-setup.md`](docs/mcp/claude-code-setup.md) |
| 📦 声明式行业能力包结构参考 | [`packs/CONTRIBUTING_PACK.md`](packs/CONTRIBUTING_PACK.md) |
| 🤝 参与贡献、测试门禁与已知改进清单 | [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) |

---

## 🧰 技术栈 & 🤝 参与贡献

`Python 3.12` · `FastAPI` · `PostgreSQL 16 (pgvector / halfvec)` · `React 18` · `TypeScript` · `Vite` · `Tree-sitter` · `Docker` · `MCP`

欢迎提交 Issue、分享真实面试踩坑场景或发起 PR（提交前请阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md)）。如果 InterviewBuddy 帮你理清了项目亮点或拿下心仪 Offer，欢迎点亮一颗 ⭐️ **Star** 支持我们！

## 📄 开源协议

InterviewBuddy 的原创源代码基于 [MIT License](LICENSE) 开源；引用的第三方公开评测集、题目及参考素材保留其各自原协议。
