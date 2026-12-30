import type { DocGuide } from '../types';

export const CLI_AND_HOST_GUIDES: ReadonlyArray<DocGuide> = [
  {
    slug: 'cli-edge',
    groupId: 'cli-hosting',
    order: '06',
    tab: { zh: '命令', en: 'CLI' },
    shortTitle: {
      zh: '配对电脑与 CLI',
      en: 'Pairing & CLI reference',
    },
    title: {
      zh: '配对本机电脑与 11 组 CLI 速查',
      en: 'Pair your computer and 11-group CLI reference',
    },
    lead: {
      zh: '在存放代码仓库的电脑上安装原生命令行工具，通过主动出站 WSS 隧道与云端或自托管站点安全联动。运行 interviewbuddy --help 可随时查看当前版本全部命令。',
      en: 'Install the native CLI on the computer holding your repositories to connect securely over an outbound WSS tunnel. Run interviewbuddy --help anytime for full command syntax.',
    },
    sections: [
      {
        id: 'install-scripts',
        heading: {
          zh: '一步安装并检查连接状态',
          en: 'Install and verify connection status',
        },
        paragraphs: [
          {
            zh: '推荐直接通过官方 npm（npx -y interviewbuddy）或 PyPI（uv tool install --upgrade interviewbuddy-cli）安装；内网或自托管环境也可切换至 PowerShell 5.1 / macOS & Linux 站点安装脚本。完成配对前，状态检查会显示未连接。',
            en: 'Install directly from official registries via npm (npx -y interviewbuddy) or PyPI (uv tool install --upgrade interviewbuddy-cli), or switch to the PowerShell 5.1 / macOS & Linux site script tabs for self-hosted environments. Status reports disconnected until paired.',
          },
        ],
        command: {
          id: 'cli-install',
          title: { zh: '通过官方 npm / PyPI 安装并检查状态（含站点脚本兜底）', en: 'Install via official npm / PyPI (with site script fallback)' },
          npx: `npx -y interviewbuddy --version\nnpx -y interviewbuddy daemon status`,
          uvx: `uv tool install --upgrade interviewbuddy-cli\ninterviewbuddy --version\ninterviewbuddy daemon status`,
          powershell: `Invoke-RestMethod '{ORIGIN}/install.ps1' | Invoke-Expression; if ($?) { interviewbuddy --help; if ($LASTEXITCODE -eq 0) { interviewbuddy daemon status } }`,
          posix: `curl -fsSL '{ORIGIN}/install.sh' | sh && interviewbuddy --help && interviewbuddy daemon status`,
        },
        keywords: ['npx', 'npm', 'uv', 'pypi', 'install.ps1', 'install.sh', 'powershell 5.1', 'LASTEXITCODE'],
      },
      {
        id: 'eight-commands',
        heading: {
          zh: '11 组 CLI 命令速查',
          en: '11-group CLI command reference',
        },
        paragraphs: [
          {
            zh: '每条命令以 interviewbuddy 开头（或用 npx -y interviewbuddy 代理执行）。常用短别名 interviewbuddy up 与 reconnect 等价于启动/重连后台守护进程。',
            en: 'Prefix every command with interviewbuddy (or npx -y interviewbuddy). Short aliases interviewbuddy up and reconnect start or reconnect the background daemon directly.',
          },
        ],
        table: {
          headers: [
            { zh: '命令组', en: 'Command' },
            { zh: '高频用法', en: 'Common usage' },
            { zh: '用途', en: 'Purpose' },
          ],
          rows: [
            [
              { zh: 'pair', en: 'pair' },
              { zh: 'pair <配对码> --server <地址>', en: 'pair <code> --server <url>' },
              { zh: '把当前电脑绑定到账号，自动注册无窗开机常驻与 interviewbuddy:// 一键唤醒。', en: 'Bind this computer to your account and auto-register silent autostart and interviewbuddy:// one-click wake.' },
            ],
            [
              { zh: 'daemon', en: 'daemon' },
              { zh: 'up / daemon status / daemon upgrade', en: 'up / daemon status / daemon upgrade' },
              { zh: '管理后台出站 Edge WSS 守护（含 start、stop、restart、upgrade、install-autostart、install-uri-handler）。', en: 'Manage outbound Edge WSS daemon (start/up, stop, restart, SHA-256 upgrade, autostart, URI handler).' },
            ],
            [
              { zh: 'model', en: 'model' },
              { zh: 'model setup / model list / model test', en: 'model setup / model list / model test' },
              { zh: '交互式配置本机 CLI 使用的大模型（凭据仅存系统钥匙串，不上传云端）。', en: 'Guided local-only LLM setup stored strictly in OS Keychain (never uploaded to cloud).' },
            ],
            [
              { zh: 'agent', en: 'agent' },
              { zh: 'agent doctor --readonly / --fix', en: 'agent doctor --readonly / --fix' },
              { zh: '本机 ReAct 自诊断代理：检查出站隧道、目录权限与本地模型，加 --fix 允许修复。', en: 'Local self-diagnosis agent checking tunnel, permissions, and local models (add --fix to repair).' },
            ],
            [
              { zh: 'policy', en: 'policy' },
              { zh: 'policy status / mode / add <目录>', en: 'policy status / mode / add <path>' },
              { zh: '在本机管理访问策略（ask | workspace | global）、授权根目录及单仓库授权。', en: 'Manage local access mode (ask | workspace | global), authorized roots, and repository grants.' },
            ],
            [
              { zh: 'research', en: 'research' },
              { zh: 'research . --deep --attach <文件> --push', en: 'research . --deep --attach <file> --push' },
              { zh: 'Docker-free 源码与异构文档（.pptx/.pdf/.xlsx/.ipynb/.sqlite）分析；--deep 用本机模型，--push 上传脱敏项目卡。', en: 'Docker-free repository and document (.pptx/.pdf/.xlsx/.ipynb/.sqlite) analysis; --deep uses local model, --push uploads redacted card.' },
            ],
            [
              { zh: 'curriculum', en: 'curriculum' },
              { zh: 'curriculum generate / import / runners / tasks', en: 'curriculum generate / import / runners / tasks' },
              { zh: '生成、增量更新或导入可交互 HTML 精讲课，管理本地白名单代理（codex / claude）与 A2A 任务。', en: 'Generate, update, or import interactive HTML lessons, enable local CLI runners (codex / claude), and claim/submit A2A tasks.' },
            ],
            [
              { zh: 'plugin', en: 'plugin' },
              { zh: 'plugin list', en: 'plugin list' },
              { zh: '只读查看本地历史插件配置；伴学中动态插件执行已按产品边界冻结。', en: 'Read-only inspection of legacy local plugin configs; dynamic execution in chat is frozen.' },
            ],
            [
              { zh: 'byok', en: 'byok' },
              { zh: 'byok status', en: 'byok status' },
              { zh: '查看本机模型密钥状态（旧云端密钥同步命令已退役）。', en: 'Inspect local key status (legacy cloud key sync is retired).' },
            ],
            [
              { zh: 'mcp', en: 'mcp' },
              { zh: 'mcp install / mcp serve', en: 'mcp install / mcp serve' },
              { zh: '为 Claude Code 或 Cursor 生成 .mcp.json 或启动本地只读 stdio MCP 桥接。', en: 'Write .mcp.json for Claude Code / Cursor or run the local read-only stdio MCP server.' },
            ],
            [
              { zh: 'selfhost', en: 'selfhost' },
              { zh: 'selfhost up / status / down', en: 'selfhost up / status / down' },
              { zh: '60 秒启动、巡检或停止本机 127.0.0.1 完全自托管 Docker Compose 栈。', en: 'Start, inspect, or stop the loopback 127.0.0.1 self-hosted Docker Compose stack.' },
            ],
          ],
        },
        command: {
          id: 'cli-research-example',
          title: { zh: '在当前项目目录运行快速源码检查', en: 'Inspect the current repository locally' },
          powershell: `interviewbuddy research .`,
          posix: `interviewbuddy research .`,
        },
        keywords: ['pair', 'daemon', 'model', 'agent', 'policy', 'research', 'curriculum', 'plugin', 'byok', 'mcp', 'selfhost', 'agent doctor --readonly'],
      },
      {
        id: 'curriculum-cli',
        heading: {
          zh: '用 CLI 生成或协作编写可交互 HTML 讲义（curriculum）',
          en: 'Author interactive HTML curricula from CLI (curriculum)',
        },
        paragraphs: [
          {
            zh: '除了在网页 /tech-tutor 对话中审批生成，你也可以直接在本机命令行用内置引擎或已授权的本地编程代理（codex、claude、deepseek_harness）生成讲义并幂等导入工作区。',
            en: 'In addition to proposing lessons inside /tech-tutor chat, you can author and idempotently import interactive HTML lessons directly from your terminal using the built-in engine or enabled local runners (codex, claude, deepseek_harness).',
          },
        ],
        command: {
          id: 'cli-curriculum-example',
          title: { zh: '查看本地可用编排代理并列出待认领课程任务', en: 'Inspect local curriculum runners and A2A tasks' },
          powershell: `interviewbuddy curriculum runners; if ($LASTEXITCODE -eq 0) { interviewbuddy curriculum tasks }`,
          posix: `interviewbuddy curriculum runners && interviewbuddy curriculum tasks`,
        },
        keywords: ['curriculum', 'runners', 'codex', 'claude', 'deepseek_harness', 'tasks', 'claim', 'submit', 'import'],
      },
      {
        id: 'local-policy-and-doctor',
        heading: {
          zh: '管理本机授权范围与一键自检',
          en: 'Manage local folder grants and run self-diagnostics',
        },
        paragraphs: [
          {
            zh: '配对后，你可以随时在本机调整目录授权模式（ask 每次确认 / workspace 仅限授权目录 / global 扩展范围）或单独增删允许访问的项目目录。项目摘要（evidence_card）与源码切片（source）分别授权。',
            en: 'Adjust your local access mode anytime (ask, workspace, or global) and add or remove authorized directories directly on your computer. Summary cards (evidence_card) and live source reads (source) are granted separately.',
          },
        ],
        command: {
          id: 'cli-policy-doctor',
          title: { zh: '添加授权目录并执行只读隧道自检', en: 'Authorize a folder and run read-only tunnel check' },
          powershell: `interviewbuddy policy status; if ($LASTEXITCODE -eq 0) { interviewbuddy agent doctor --readonly }`,
          posix: `interviewbuddy policy status && interviewbuddy agent doctor --readonly`,
        },
        keywords: ['policy', 'ask', 'workspace', 'global', 'grant-repository', 'doctor', 'upgrade'],
      },
    ],
  },
  {
    slug: 'selfhost-and-mcp',
    groupId: 'cli-hosting',
    order: '07',
    tab: { zh: '部署', en: 'Host' },
    shortTitle: {
      zh: '自托管与 MCP',
      en: 'Self-host & MCP',
    },
    title: {
      zh: '60 秒本机自托管与只读 MCP 集成',
      en: '60-second self-hosting and read-only MCP integration',
    },
    lead: {
      zh: '将数据库、后端、Worker 与前端完全运行在自己的电脑上，并通过只读 MCP 把备战档案和薄弱项接入 Claude Code 或 Cursor。',
      en: 'Run PostgreSQL, API, Worker, and Web UI completely on your own machine, and connect your prep dossier to Claude Code or Cursor via read-only MCP.',
    },
    sections: [
      {
        id: 'selfhost-stack',
        heading: {
          zh: '60 秒完全自托管（T2 回环栈）',
          en: '60-second full self-hosting (T2 loopback stack)',
        },
        paragraphs: [
          {
            zh: '准备 Git、Python 3.12+ 与 Docker Compose v2。在仓库根目录运行 interviewbuddy selfhost up，CLI 会自动生成仅当前用户可读的回环环境文件，拉起 PostgreSQL 16（pgvector）、API、Worker 与 Web 前端，完成本机自动配对并打开 http://127.0.0.1:5173/。',
            en: 'With Git, Python 3.12+, and Docker Compose v2 ready, run interviewbuddy selfhost up at the repo root. The CLI generates user-scoped loopback credentials, starts PostgreSQL 16 (pgvector), API, Worker, and Web UI, auto-pairs your machine, and opens http://127.0.0.1:5173/.',
          },
        ],
        command: {
          id: 'selfhost-up',
          title: { zh: '启动并检查本机自托管栈', en: 'Start and inspect the local self-hosted stack' },
          powershell: `interviewbuddy selfhost up; if ($LASTEXITCODE -eq 0) { interviewbuddy selfhost status }`,
          posix: `interviewbuddy selfhost up && interviewbuddy selfhost status`,
        },
        bullets: [
          {
            zh: '常用运维参数：interviewbuddy selfhost down 停止容器栈；追加 --hardened 启用严格人工登记门禁；追加 --no-browser 仅后台启动不弹浏览器。',
            en: 'Handy flags: interviewbuddy selfhost down stops the stack; pass --hardened for strict manual recovery registration; pass --no-browser for headless startup.',
          },
          {
            zh: '模型与语音需单独配置：自托管栈默认不含付费大模型或语音 Key；启动后在网页「设置 → 模型与语音」填入密钥，或在终端用 interviewbuddy model setup 配置本机 CLI 模型。',
            en: 'Models & voice are configured separately: enter your LLM/ASR/TTS keys in Settings → Models & Voice after boot, or configure CLI-only models with interviewbuddy model setup.',
          },
        ],
        keywords: ['selfhost', 'docker', 'postgresql', 'pgvector', '127.0.0.1', 'hardened', 'deploy'],
      },
      {
        id: 'byok-openai-gateway',
        heading: {
          zh: '配置本机 CLI 模型（独立于网页密钥）',
          en: 'Configure local CLI models (independent of web keys)',
        },
        paragraphs: [
          {
            zh: '如果你希望在本机运行 interviewbuddy research . --deep 进行深度代码分析或本地讲义起草，可用下方命令引导配置本机模型；密钥仅保存在系统钥匙串，绝不上传云端。如果自定义 OpenAI 兼容服务要求地址以 /v1 结尾，请保留它，无需再追加 /chat/completions。',
            en: 'To run interviewbuddy research . --deep or local curriculum drafting, configure a local CLI model below. Keys stay in your OS Keychain and never leave your machine. Keep /v1 in custom OpenAI-compatible base URLs and leave off /chat/completions.',
          },
        ],
        command: {
          id: 'byok-set',
          title: { zh: '引导配置并查看命令行本机模型', en: 'Configure and list local CLI models' },
          powershell: `interviewbuddy model setup; if ($LASTEXITCODE -eq 0) { interviewbuddy model list }`,
          posix: `interviewbuddy model setup && interviewbuddy model list`,
        },
        keywords: ['byok', 'model setup', 'openai', 'chat/completions', 'keychain', '无需再追加'],
      },
      {
        id: 'mcp-readonly',
        heading: {
          zh: '将备战档案接入 Claude Code / Cursor（只读 MCP）',
          en: 'Connect Claude Code or Cursor via read-only MCP',
        },
        paragraphs: [
          {
            zh: 'InterviewBuddy 通过本地 stdio 和远程 Streamable HTTP（/mcp）提供只读 MCP 接口，使用独立作用域令牌（ib_mcp_...）鉴权，方便你在写代码时直接让外部代理查阅你的备战档案、能力短板、项目卡与 agent.md。',
            en: 'InterviewBuddy exposes read-only MCP over both local stdio and remote Streamable HTTP (/mcp) using scoped ib_mcp_... tokens, letting your coding agent inspect your prep dossier, weak spots, project cards, and agent.md.',
          },
        ],
        codeBlock: {
          label: '.mcp.json (Streamable HTTP · Read-Only)',
          code: `{
  "mcpServers": {
    "interviewbuddy": {
      "type": "http",
      "url": "https://www.interview-buddy.com/mcp",
      "headers": {
        "Authorization": "Bearer ib_mcp_your_scoped_token",
        "X-MCP-Client": "claude-code"
      }
    }
  }
}`,
        },
        command: {
          id: 'mcp-install-cmd',
          title: { zh: '使用 CLI 为 Claude Code / Cursor 写入本地 MCP 配置', en: 'Generate local MCP config via CLI' },
          powershell: `interviewbuddy mcp install --help`,
          posix: `interviewbuddy mcp install --help`,
        },
        callout: {
          tone: 'warn',
          title: { zh: 'MCP 严格只读边界', en: 'Strict read-only MCP boundary' },
          body: {
            zh: '当前 MCP 仅开放只读查询（mcp:read），不支持通过外部客户端直接修改题库、覆盖规则或改动能力评分；任何高风险写入、审批与严肃评分都必须在网页工作台完成。',
            en: 'MCP currently grants read-only access (mcp:read) only. External clients cannot mutate banks, overwrite rules, or alter competency scores—all approvals and formal grading stay in the Web UI.',
          },
        },
        keywords: ['mcp', 'claude code', 'cursor', 'ib_mcp_', 'stdio', 'streamable http', 'mcp:read'],
      },
    ],
  },
];
