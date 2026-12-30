<div align="center">

<a href="https://interview-buddy.com">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/cover-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="docs/images/cover.png" />
    <img alt="InterviewBuddy — Evidence-Backed AI Interview Coach & Local-First Agent Harness" src="docs/images/cover.png" width="100%" />
  </picture>
</a>

<br />

### Stop reciting canned answers. Practice against your real projects, real code, and blind retests.

<p>
  <a href="https://interview-buddy.com"><img src="https://img.shields.io/badge/Live_App-interview--buddy.com-216E4E?style=flat-square&logo=googlechrome&logoColor=white" alt="Live App" /></a>
  <a href="https://www.npmjs.com/package/interviewbuddy"><img src="https://img.shields.io/npm/v/interviewbuddy?style=flat-square&label=npm&color=A8382B&logo=npm&logoColor=white" alt="npm version" /></a>
  <a href="https://pypi.org/project/interviewbuddy-cli/"><img src="https://img.shields.io/pypi/v/interviewbuddy-cli?style=flat-square&label=PyPI&color=2A5568&logo=pypi&logoColor=white" alt="PyPI version" /></a>
  <a href="https://github.com/Lueyu/InterviewBuddy/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Lueyu/InterviewBuddy/ci.yml?branch=dev&style=flat-square&label=CI&logo=githubactions&logoColor=white" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-1C1A17?style=flat-square" alt="MIT License" /></a>
  <a href="https://github.com/Lueyu/InterviewBuddy/stargazers"><img src="https://img.shields.io/github/stars/Lueyu/InterviewBuddy?style=flat-square&color=8A5A19&logo=github" alt="GitHub Stars" /></a>
</p>

<p>
  <a href="https://interview-buddy.com"><b>🌐 Live App</b></a> ·
  <a href="https://www.interview-buddy.com/docs"><b>📖 Docs</b></a> ·
  <a href="#quickstart"><b>⚡ 60s Quickstart</b></a> ·
  <a href="#features"><b>✨ What You Get</b></a> ·
  <a href="#architecture"><b>🏗️ Architecture &amp; Privacy</b></a> ·
  <a href="#benchmarks"><b>📊 Benchmarks</b></a> ·
  <a href="docs/mcp/claude-code-setup.md"><b>🔌 MCP</b></a> ·
  <a href="README.md"><b>🇨🇳 简体中文</b></a>
</p>

</div>

---

## 🎯 Why Generic Chatbots Fail at Interview Prep

Generic AI chat windows flatter your answers, forget where you struggled last week, cannot inspect your actual codebase, and trick you into feeling prepared right after reading a sample answer.

**InterviewBuddy** closes the loop with **evidence-grounded coaching, local source verification, and spaced blind retests**:

- 🔎 **Challenge claims against real code**: Pair your laptop once so the agent verifies your spoken architecture claims against exact local file paths and line numbers.
- 🔄 **Prove mastery on unseen questions**: Practice freely with hints and 90-second coaching retakes — then pass an independent, unseen variant the next day to earn real skill credit.
- 🔐 **Your private code never leaves your machine**: No repo hosting, no cloud cloning. Authorized read-only slices flow through an outbound encrypted tunnel you control.

<div align="center">
  <a href="https://interview-buddy.com">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/images/workspace-en-dark.png" />
      <source media="(prefers-color-scheme: light)" srcset="docs/images/workspace-en.png" />
      <img alt="InterviewBuddy live workbench preview in adaptive Paper light and Soot dark themes" src="docs/images/workspace-en.png" width="100%" />
    </picture>
  </a>
  <br />
  <sub><em>Live capture from <a href="https://interview-buddy.com">interview-buddy.com</a> — automatically adapts to your GitHub light ("Paper") or dark ("Soot") theme</em></sub>
</div>

---

<a id="features"></a>
## ✨ What You Get

| Capability | How It Helps You Right Away |
|---|---|
| 🎙️ **Slash Coaching & Full-Duplex Voice (`/voice`)** | Multi-turn structured probing (`/grill`, `/mianjing`, `/sysdesign`, `/review`) plus hands-free VAD voice practice with streaming sentence TTS and instant barge-in interruption (strictly isolated from formal exam ratings). |
| 📘 **Interactive HTML Curricula (`/tech-tutor`)** | Closed-book pre/post tests and gap-targeted intuition drills with approval-gated HTML lessons and SRS review cards, authored locally, from cloud knowledge, or via local CLI runners (`codex` / `claude` via `interviewbuddy curriculum`). |
| 💻 **Zero-Index Local Code Grounding & Sandboxes** | Connect your machine in one command for on-demand AST skeletons & line-verified slices across **Python, TypeScript, Go, and Rust**, paired with in-browser **Pyodide** and a networkless local Docker sandbox. |
| 🧠 **Prep Dossier, 9-Pillar Bank & Podcasts** | `/twin` builds 1/3/10-minute pitch cards, JD gap radars, and competency profiles; `/library` unifies the 9-pillar question bank (Mermaid guides + Wrong Book), manually audited memory, and blind-listening commute podcasts. |
| 🧭 **Two Flagship Career Tracks & Rules** | Officially active **AI Engineering** and **Management Consulting** tracks (one track per account to prevent cross-domain noise), 10 built-in LLM presets, ASR/TTS setup, `agent.md`, `/learn`, and a workspace Web Search toggle. |
| 🔌 **Web × 11-Group Native CLI × Read-Only MCP** | Browser, host CLI, and **Claude Code / Cursor** share the same core over read-only MCP (`stdio` or Streamable HTTP). |

---

<a id="quickstart"></a>
## ⚡ 60-Second Quickstart

Pick the path that matches how you want to start:

### Option 1 · Try Online Instantly (10 Seconds, Zero Install)

Open **[interview-buddy.com](https://interview-buddy.com)** on desktop or mobile to start studying, chatting with Voice Companion, and taking mock exams immediately.

---

### Option 2 · Cloud Workspace + Local Code Verification (Recommended, Zero Code Upload)

Keep your learning records synced in the cloud while your private Git repos stay strictly on your own laptop:

1. Sign in at **[interview-buddy.com](https://interview-buddy.com)** and generate a 6-digit pairing code under **Settings → Devices (`/settings?tab=devices`)**.
2. Run one of the following on the machine holding your repos (no repo clone required; isolated inside `~/.interviewbuddy/venv`):

**Via npm (zero Python setup required)**

```shell
npx -y interviewbuddy pair <6-DIGIT-CODE> --server https://www.interview-buddy.com
npx -y interviewbuddy up
```

**Or via uv / PyPI**

```shell
uv tool install --upgrade interviewbuddy-cli
interviewbuddy pair <6-DIGIT-CODE> --server https://www.interview-buddy.com
interviewbuddy up
```

> [!TIP]
> `interviewbuddy up` aliases `interviewbuddy daemon start`. First-time pairing automatically registers silent background autostart and one-click wake from the web UI. Check connection health or directory policies anytime with `interviewbuddy daemon status` and `interviewbuddy policy status`.

<details>
<summary>🛠️ Everyday Local CLI Cheat Sheet (11 command groups)</summary>

```shell
# Inspect daemon health or run a read-only local diagnostic
interviewbuddy daemon status
interviewbuddy agent doctor --readonly

# Inspect or manage authorized local directories (ask / workspace / global)
interviewbuddy policy status
interviewbuddy policy add /path/to/your-repo

# Deep-analyze a local repo and push a redacted ProjectCard (source stays local)
interviewbuddy research /path/to/your-repo --deep --export-card --push

# Author or import interactive HTML curricula, or inspect local codex / claude runners
interviewbuddy curriculum runners
interviewbuddy curriculum tasks

# Configure local CLI model credentials (stored in OS Keychain only)
interviewbuddy model setup
```

</details>

---

### Option 3 · 60-Second Full Self-Hosted Stack (Docker)

Run PostgreSQL 16 (`pgvector`), API, Worker, Web UI, and host CLI entirely on `127.0.0.1` (requires Git, Python 3.12+, Docker Compose v2):

```shell
git clone https://github.com/Lueyu/InterviewBuddy.git
cd InterviewBuddy
python -m pip install -e packages/codekit -e packages/cli
interviewbuddy selfhost up
```

One command generates loopback credentials, boots the full Docker Compose stack, pairs your host machine, and opens the workspace in your browser. See [Getting Started](docs/getting-started.md) and [Windows Local Setup](docs/getting-started-windows.md) for manual dev mode and troubleshooting.

---

<a id="architecture"></a>
## 🏗️ Architecture & Privacy by Design

InterviewBuddy splits **lightweight cloud orchestration** from **local-first code access**, allowing the entire server stack to run comfortably on a **2 vCPU / 2 GB RAM** box while keeping private repositories strictly on your computer:

```mermaid
flowchart LR
    U["📱 Browser / Mobile UI<br/>Study · Voice Companion · Exam · Twin"] -->|"HTTPS / SSE"| C["☁️ Lightweight Cloud API & Worker<br/>Agent Harness · RAG · Memory · Rubric Judge<br/>PostgreSQL 16 (pgvector)"]
    L["💻 Your Machine (Host Edge CLI)<br/>Private Git Repos · Tree-sitter AST<br/>OS Keychain · Networkless Docker Sandbox"] -->|"Outbound Encrypted WSS Tunnel<br/>Authorized Read-Only Slices / Redacted Cards"| C
    M["🔌 Claude Code / Cursor"] -.->|"Read-Only MCP (stdio / HTTP)"| C
```

- 🔒 **Privacy enforced by topology**: Your local daemon opens an outbound encrypted `Edge WSS` tunnel. When your laptop is offline, code reads fail closed — the server **never clones private repos and never executes untrusted user code**.
- ⚡ **Prefix-cache friendly & 2C2G-ready**: Intra-session system prefixes and tool schemas stay 100% byte-constant, hitting up to **94.9% provider Prefix KV Cache** (~50% warm-turn cost cut). Stripping heavy local ONNX runtimes keeps the cloud container steady at **~145 MiB RSS**.
- ⚖️ **Deterministic guardrails over LLM guesswork**: Frozen exam snapshots, exact quote verification, tiered policy checks (`T0–T3`), and competency state transitions are enforced in deterministic code — immune to verbosity gaming or hallucinated citations.

Dive into the 4-layer acyclic architecture and Architecture Decision Records in [ARCHITECTURE.md](ARCHITECTURE.md) and [docs/adr/README.md](docs/adr/README.md).

---

<a id="benchmarks"></a>
## 📊 Verified Public Benchmarks

> Every score below comes from **live real-LLM runs, cross-family heterogeneous judges, and SHA-256-locked held-out sets** (zero mocks, zero synthetic padding). Raw JSON receipts and reproduction commands live in [`docs/benchmarks/`](docs/benchmarks/).

| Benchmark | Measured Result | Setup & Sample Size | Receipt |
|---|---|---|---|
| 📚 **End-to-End RAG v3** | Faithfulness **100% (`69/69`)** · Citation Accuracy **98.5% (`67/68`)** · OOD Abstention **100% (`10/10`)** · End-to-End Perfect **29/30** | `Qwen3-4B` Embed/Rerank + `DeepSeek-V3.2` Gen / `Qwen2.5-72B` Judge (30 stratified blind queries) | [Report](docs/benchmarks/rag-v3-e2e-generation-eval-20261215.md) |
| 🧠 **Multi-Hop Memory (Zero Neo4j)** | Flagship QA: **LongMemEval-S** **81.0%** (`AllEv@5 96.2%`, **100%** OOD abstention) · **LoCoMo** **72.5%** · In-Domain Blind **100%** | 240 locked held-out items (`0 ms` trigger tax on normal queries) | [Report](docs/benchmarks/slice2c-multihop-report-20261219.md) |
| 🔍 **Cross-Language Edge Grounding** | Flagship **28/28 (100%)** · Economy **26/28 (92.9%)** · Disk-Verified Citations **100%** · All traps refused | 28 live tasks across Python, TS, Go (`hashicorp/raft`) & Rust (`mini-redis`) | [Report](docs/benchmarks/edge-crosslang-a5-20261219.md) |
| 🤖 **Agent Harness Generality** | Completion **41.7% → 96.0% (`72/75`)** · Unauthorized writes **`1 → 0`** · Median tool schema **-60%** | `deepseek-v4-flash` live calls across 75 multi-domain tasks | [Receipt](docs/benchmarks/generality-wave5-20261211.json) |
| ⚖️ **Judge-v2 Meta-Eval** | Expert agreement **κ = 0.963** (`deepseek-chat`) / **0.949** (`qwen4-max`) · Length bias **0.0%** · Counterfactuals **4/4** | 36 frozen cases / 108 criteria + 8 length pairs + 3x variance (`0.0`) | [V4](docs/benchmarks/judge-meta-eval-20261201.json) · [W4](docs/benchmarks/w4-judge-recheck-20261214.json) |
| ⚡ **Cost, Footprint & Self-Heal** | Prefix Cache **94.9%** (**~50%** warm cost cut) · 2C2G container **144.5–148.8 MiB** RSS · RSI Watchdog **5/5** | `qwen4-max` / `deepseek-v4-flash` + 2C2G Docker load + isolated PG drill | [Summary](docs/benchmarks/latest-summary.md) |

<details>
<summary>🧪 Reproduce Local Checks & Browse All Checked-In Receipts</summary>

Run the deterministic benchmark verifier (anti-hallucination quotes, 20 security boundary probes, 2C2G dependency checks, byte-constant schema checks) and aggregate checked-in receipts locally:

```shell
python server/scripts/run_public_benchmarks.py
```

- Full 7-pillar summary: [`docs/benchmarks/latest-summary.md`](docs/benchmarks/latest-summary.md)
- Additional receipts: [Hybrid Intent Routing B10 (105/108)](docs/benchmarks/routing-b10-live-20261215.json) · [Digital Twin E2E (30/30)](docs/benchmarks/digital-twin-wave5-20261211.json) · [Docker Warm Sandbox (2.75x speedup)](docs/benchmarks/sandbox-warm-pool-latest.json) · [MCP Subagent Tradeoff Study](docs/benchmarks/subagent-mcp-latest.json) · [RSI Watchdog Auto-Rollback (5/5)](docs/benchmarks/rsi-watchdog-validation-20261219.json)

</details>

<details>
<summary>📋 Product Capability Boundary & Read-Only MCP Matrix</summary>

All runtime gates and UI surfaces share the single source of truth in [`server/app/platform/runtime/product_boundary.py`](server/app/platform/runtime/product_boundary.py) (status tiers: `active_new` / `historical_readonly` / `manual_only` / `frozen`):

| Capability | Status | Policy |
|---|---|---|
| `ai-engineering` track | ✅ Open (`active_new`) | Full study, mock exams, local code checks, and `/twin` dossier |
| `management-consulting` track | ✅ Open (`active_new`) | Case drills, Exhibit analysis, PEI coaching, and case-proposal exams |
| Memory & factual edits | 🖐️ Manual only (`manual_only`) | Explicit user edits and retractions only — never silently rewritten |
| External MCP (Claude Code / Cursor) | 📖 Read-only (`mcp:read`) | Local `stdio` and Streamable HTTP `/mcp` — see [MCP Setup](docs/mcp/claude-code-setup.md) |
| Custom packs / local dynamic plugins / browser extension / nightly auto-dreaming | 🧊 Frozen (`frozen`) | Focused on the two flagship tracks; existing historical records stay read-only (`historical_readonly`) & exportable |

</details>

---

## 🗺️ Documentation Map

| Topic | Link |
|---|---|
| 📖 Interactive Docs Center (4 groups · 8 guides · `Ctrl+K` search) | **[interview-buddy.com/docs](https://www.interview-buddy.com/docs)** |
| 🚀 60s self-host, CLI pairing & Windows dev | [`docs/getting-started.md`](docs/getting-started.md) · [`docs/getting-started-windows.md`](docs/getting-started-windows.md) |
| 🏗️ System architecture (4-layer DAG, Harness, Memory, Storage) | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| 📐 Architecture Decision Records (`0001`–`0025`) | [`docs/adr/README.md`](docs/adr/README.md) |
| 📊 Public benchmark summary & runner | [`docs/benchmarks/latest-summary.md`](docs/benchmarks/latest-summary.md) · [`run_public_benchmarks.py`](server/scripts/run_public_benchmarks.py) |
| 🔌 Claude Code / Cursor MCP integration | [`docs/mcp/claude-code-setup.md`](docs/mcp/claude-code-setup.md) |
| 📦 Declarative Domain Pack schema reference | [`packs/CONTRIBUTING_PACK.md`](packs/CONTRIBUTING_PACK.md) |
| 🤝 Contributing, test gates & known issues | [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`KNOWN_ISSUES.md`](KNOWN_ISSUES.md) |

---

## 🧰 Tech Stack & 🤝 Contributing

`Python 3.12` · `FastAPI` · `PostgreSQL 16 (pgvector / halfvec)` · `React 18` · `TypeScript` · `Vite` · `Tree-sitter` · `Docker` · `MCP`

Issues, real-world interview scenarios, and pull requests are welcome — please check [`CONTRIBUTING.md`](CONTRIBUTING.md) first. If InterviewBuddy helps you sharpen your story or land your next offer, consider giving it a ⭐️ **Star**!

## 📄 License

Original InterviewBuddy source code is licensed under the [MIT License](LICENSE). Third-party benchmark datasets, questions, and reference materials retain their respective licenses.
