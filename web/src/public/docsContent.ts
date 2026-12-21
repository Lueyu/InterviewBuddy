type DocSlug =
  | 'quickstart'
  | 'cli-edge'
  | 'feynman-loop'
  | 'local-plugins'
  | 'selfhost-byok';

export interface LocalizedText {
  zh: string;
  en: string;
}

interface DocCommandSnippet {
  id: string;
  title: LocalizedText;
  npx?: string;
  uvx?: string;
  powershell: string;
  posix: string;
}

interface DocTableBlock {
  headers: LocalizedText[];
  rows: LocalizedText[][];
}

interface DocStaticCodeBlock {
  label: string;
  code: string;
}

interface DocSection {
  id: string;
  heading: LocalizedText;
  paragraphs: LocalizedText[];
  bullets?: LocalizedText[];
  callout?: LocalizedText;
  diagram?: 'edge-cloud-arch';
  command?: DocCommandSnippet;
  codeBlock?: DocStaticCodeBlock;
  table?: DocTableBlock;
  keywords?: string[];
}

export interface DocGuide {
  slug: DocSlug;
  order: string;
  shortTitle: LocalizedText;
  tab: LocalizedText;
  title: LocalizedText;
  lead: LocalizedText;
  sections: DocSection[];
}

const statusLabels = {
  active_new: { zh: '可新建', en: 'Active' },
  historical_readonly: { zh: '只读', en: 'Read only' },
  manual_only: { zh: '手动', en: 'Manual' },
  frozen: { zh: '已冻结', en: 'Frozen' },
};

export const DOC_GUIDES: ReadonlyArray<DocGuide> = [
  {
    slug: 'quickstart',
    order: '01',
    tab: { zh: '入门', en: 'Start' },
    shortTitle: {
      zh: '快速入门',
      en: 'Quick start',
    },
    title: {
      zh: '在手机和电脑上练习',
      en: 'Practise on your phone and computer',
    },
    lead: {
      zh: '登录后，先用自己的话回答一道题，再对照反馈练习。想结合项目追问，可以上传文字材料，或配对一台有权访问仓库的电脑。',
      en: 'Start by answering a question in your own words. Review the feedback and try another one. For project questions, share a written account or pair a computer with access to the repository.',
    },
    sections: [
      {
        id: 'topology',
        heading: {
          zh: '哪些内容需要电脑在线',
          en: 'When your computer needs to be online',
        },
        paragraphs: [
          {
            zh: '浏览器可以直接打开对话、题库和测评。使用云端服务时，电脑主动通过加密连接接收本机任务。仓库保留在本机。授权读取后，相关结果可能包含代码片段，也可能发给所选模型。只授权你有权分享的内容。',
            en: 'Use your browser for chat, questions and exams. In a hosted setup, your computer opens an outbound connection for local requests. The repository stays on that computer. Authorised results can include excerpts sent to the service and the selected model. Share only what you may disclose.',
          },
        ],
        diagram: 'edge-cloud-arch',
        callout: {
          zh: '配对电脑离线时，仍可查看已同步的项目材料。导入仓库和核对最新代码需要重新连接。在「设置与设备」点击一键唤醒本机，或在电脑终端运行 interviewbuddy up（等价于 interviewbuddy daemon start），再查看在线状态和授权范围。',
          en: 'You can still review saved material when the paired computer is offline. Importing repositories or checking current code requires a live connection. Click Wake This Computer in Settings, or run interviewbuddy up (alias of interviewbuddy daemon start) on that computer and check device status and permissions.',
        },
        keywords: ['2c2g', 'websocket', 'wss', 'devices/ws', 'docker', 'architecture'],
      },
      {
        id: 'two-modes',
        heading: {
          zh: '怎样练习，怎样验证进步',
          en: 'Practice and assessment',
        },
        paragraphs: [
          {
            zh: '日常练习时，可以看资料、提问、尝试解释。希望确认自己是否掌握时，换一道没看过的题，先独立提交，再看报告。',
            en: 'Ask questions and use references while practising. To check your progress, answer an unseen question independently before looking at the report.',
          },
        ],
        table: {
          headers: [
            { zh: '任务', en: 'Task' },
            { zh: '伴学', en: 'Study' },
            { zh: '测评', en: 'Assessment' },
          ],
          rows: [
            [
              { zh: '入口', en: 'Start' },
              { zh: '在对话中讲解思路、追问细节', en: 'Explain your approach and ask follow-up questions in chat.' },
              { zh: '在测评页选题、作答并提交', en: 'Select questions, answer and submit in Exams.' },
            ],
            [
              { zh: '手机', en: 'Phone' },
              { zh: '打字练习，语音可用时也可口述', en: 'Type or speak when voice input is available.' },
              { zh: '先记下解题思路，代码可回桌面继续', en: 'Save your approach and continue coding on desktop.' },
            ],
            [
              { zh: '复盘', en: 'Review' },
              { zh: '根据对话找出还说不清的地方', en: 'Identify gaps in your explanation.' },
              { zh: '结合原答和失分项，用新题复测', en: 'Review your answer and missed criteria, then try a fresh question.' },
            ],
          ],
        },
        keywords: ['feynman', 'exam', 'pyodide', 'wasm', 'skillstate'],
      },
      {
        id: 'one-minute-pair',
        heading: {
          zh: '配对本地电脑',
          en: 'Pair your computer',
        },
        paragraphs: [
          {
            zh: '推荐使用官方包源（npm 的 npx -y interviewbuddy 或 PyPI 的 uv tool install interviewbuddy-cli）一步配对；无需手工下载脚本。在「设置与设备」的本地设备页生成 6 位配对码后，在这台电脑的终端运行下方命令即可。首次配对会自动注册无窗开机常驻与一键唤醒协议；过期后请回网页重新生成。',
            en: 'Pair directly via the official registries (npx -y interviewbuddy on npm or uv tool install interviewbuddy-cli on PyPI) — no manual install script required. Generate a 6-digit code in Settings → Devices and run the command below on that computer. First pairing automatically registers silent background autostart and one-click wake; generate a new code if it expires.',
          },
        ],
        command: {
          id: 'quickstart-pair',
          title: { zh: '一步配对并开启静默常驻', en: 'Pair and start silent background daemon' },
          npx: `npx -y interviewbuddy pair <CODE> --server '{ORIGIN}'\nnpx -y interviewbuddy up`,
          uvx: `uv tool install --upgrade interviewbuddy-cli\ninterviewbuddy pair <CODE> --server '{ORIGIN}'\ninterviewbuddy up`,
          powershell: `$code = Read-Host 'Pairing code'; interviewbuddy pair $code --server '{ORIGIN}'; if ($LASTEXITCODE -eq 0) { interviewbuddy up }`,
          posix: `printf 'Pairing code ' && IFS= read -r code && interviewbuddy pair "$code" --server '{ORIGIN}' && interviewbuddy up`,
        },
        keywords: ['npx', 'npm', 'uv', 'pypi', 'install.ps1', 'install.sh', 'pair', 'daemon', 'up', 'autostart', 'reconnect', 'quickstart'],
      },
    ],
  },
  {
    slug: 'cli-edge',
    order: '02',
    tab: { zh: '命令', en: 'CLI' },
    shortTitle: {
      zh: '命令行与设备',
      en: 'CLI and devices',
    },
    title: {
      zh: '连接、诊断和本机授权',
      en: 'Connect and manage a device',
    },
    lead: {
      zh: '在需要访问仓库的电脑上使用命令行工具。先确认所连接的站点，再运行安装命令。可以用 interviewbuddy --help 查看当前版本提供的命令。',
      en: 'Use the command line on the computer with the repository. Check which site you are connecting to before installing. Run interviewbuddy --help for commands in your version.',
    },
    sections: [
      {
        id: 'install-scripts',
        heading: {
          zh: '安装与检查',
          en: 'Install and verify',
        },
        paragraphs: [
          {
            zh: '推荐直接通过 npm（npx -y interviewbuddy）或 PyPI（uv tool install --upgrade interviewbuddy-cli）安装官方包；内网或自托管环境也可切换到 PowerShell 5.1 / macOS & Linux 站点安装脚本。设备尚未配对时，状态检查会显示未连接。',
            en: 'Install from the official registries via npm (npx -y interviewbuddy) or PyPI (uv tool install --upgrade interviewbuddy-cli), or switch to the PowerShell 5.1 / macOS & Linux site script tabs for self-hosted or offline environments. Status shows disconnected until pairing.',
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
        keywords: ['npx', 'npm', 'uv', 'pypi', 'install.ps1', 'install.sh', 'powershell 5.1', 'LASTEXITCODE', 'pip'],
      },
      {
        id: 'eight-commands',
        heading: {
          zh: '命令速查',
          en: 'Command reference',
        },
        paragraphs: [
          {
            zh: '每条命令以 interviewbuddy 开头。例如，查看设备连接状态可运行 interviewbuddy daemon status。完整用法见各命令的 --help。',
            en: 'Start each command with interviewbuddy. For instance, run interviewbuddy daemon status to inspect your connection. Use --help on any command for its full syntax.',
          },
        ],
        table: {
          headers: [
            { zh: '命令', en: 'Command' },
            { zh: '用法示例', en: 'Usage' },
            { zh: '用途', en: 'Purpose' },
          ],
          rows: [
            [
              { zh: 'pair', en: 'pair' },
              { zh: 'pair <配对码> --server <地址>', en: 'pair <code> --server <url>' },
              { zh: '把当前电脑绑定到账号，并自动注册无窗开机常驻与 interviewbuddy:// 一键唤醒。', en: 'Bind this computer to your account and auto-register silent autostart and interviewbuddy:// one-click wake.' },
            ],
            [
              { zh: 'daemon', en: 'daemon' },
              { zh: 'up / daemon status / daemon install-autostart', en: 'up / daemon status / daemon install-autostart' },
              { zh: '静默后台常驻与快速重连（up 等价于 daemon start；另含 stop、restart、install-uri-handler）。', en: 'Silent background daemon and quick reconnect (up aliases daemon start; plus stop, restart, install-uri-handler).' },
            ],
            [
              { zh: 'model', en: 'model' },
              { zh: 'model setup', en: 'model setup' },
              { zh: '设置命令行使用的模型。', en: 'Set up a model for CLI use.' },
            ],
            [
              { zh: 'agent', en: 'agent' },
              { zh: 'agent doctor --readonly', en: 'agent doctor --readonly' },
              { zh: '只读诊断本机连接。', en: 'Run local checks in read-only mode.' },
            ],
            [
              { zh: 'policy', en: 'policy' },
              { zh: 'policy --help', en: 'policy --help' },
              { zh: '在本机管理目录和仓库授权。', en: 'Manage access to folders and repositories locally.' },
            ],
            [
              { zh: 'research', en: 'research' },
              { zh: 'research .', en: 'research .' },
              { zh: '分析当前项目。加 --deep 时需要本机模型，--push 会上传项目卡。', en: 'Inspect this project. Use --deep with a configured model. Adding --push uploads a project card.' },
            ],
            [
              { zh: 'plugin', en: 'plugin' },
              { zh: 'plugin list', en: 'plugin list' },
              { zh: '查看本地配置。伴学中已停用动态插件执行。', en: 'List local configurations. Dynamic execution in chat is disabled.' },
            ],
            [
              { zh: 'byok', en: 'byok' },
              { zh: 'byok status', en: 'byok status' },
              { zh: '查看本机模型密钥的配置状态。旧同步命令已停用。', en: 'Inspect local key status. Cloud key sync is retired.' },
            ],
            [
              { zh: 'mcp', en: 'mcp' },
              { zh: 'mcp --help', en: 'mcp --help' },
              { zh: '查看如何安装或启动本机工具桥接服务。', en: 'Inspect options to install or start the local bridge.' },
            ],
            [
              { zh: 'selfhost', en: 'selfhost' },
              { zh: 'selfhost status', en: 'selfhost status' },
              { zh: '查看自托管服务状态。', en: 'Check your self-hosted instance.' },
            ],
          ],
        },
        command: {
          id: 'cli-research-example',
          title: { zh: '在当前项目目录开始检查', en: 'Inspect the current project' },
          powershell: `interviewbuddy research .`,
          posix: `interviewbuddy research .`,
        },
        keywords: ['pair', 'daemon', 'model', 'agent', 'policy', 'research', 'plugin', 'byok', 'mcp', 'selfhost'],
      },
      {
        id: 'privacy-blocklist',
        heading: {
          zh: '限制本机访问范围',
          en: 'Limit local access',
        },
        paragraphs: [
          {
            zh: '配对后，请在电脑上检查目录和仓库授权。项目摘要与源代码读取分开授权。分享前检查文件和输出，敏感内容也可能出现在普通文档中。以下是客户端拦截的部分示例。',
            en: 'Check folder and repository permissions on the paired computer. Project summaries and source access are separate grants. Review files and output before sharing. Ordinary documents can also contain sensitive data. The client blocks paths such as those below.',
          },
        ],
        table: {
          headers: [
            { zh: '类型', en: 'Type' },
            { zh: '示例', en: 'Examples' },
            { zh: '处理', en: 'Action' },
          ],
          rows: [
            [
              { zh: '身份凭据', en: 'Credentials' },
              { zh: '.ssh、.aws', en: '.ssh, .aws' },
              { zh: '拒绝读取', en: 'Read denied' },
            ],
            [
              { zh: '配置与证书', en: 'Config and certificates' },
              { zh: '.env、.env.*、*.pem、*.key', en: '.env, .env.*, *.pem, *.key' },
              { zh: '拒绝读取', en: 'Read denied' },
            ],
            [
              { zh: '仓库配置', en: 'Git configuration' },
              { zh: '含凭据链接的 .git/config', en: '.git/config with credentials in a URL' },
              { zh: '拒绝读取', en: 'Read denied' },
            ],
          ],
        },
        keywords: ['ask', 'workspace', 'global', 'privacy', 'blocklist', '.ssh', '.env', 'cookies', 'approvals'],
      },
    ],
  },
  {
    slug: 'feynman-loop',
    order: '03',
    tab: { zh: '练习', en: 'Study' },
    shortTitle: {
      zh: '练习与复测',
      en: 'Practice and retests',
    },
    title: {
      zh: '用一道新题检查进步',
      en: 'Check progress with a new question',
    },
    lead: {
      zh: '先独立作答，再查看失分原因。把没讲清楚的部分带回对话练习，最后换个情境验证。',
      en: 'Answer first, inspect missed criteria, practise what you struggled to explain and try a fresh example.',
    },
    sections: [
      {
        id: 'four-step-loop',
        heading: {
          zh: '如何练习项目题',
          en: 'Practise a project question',
        },
        paragraphs: [
          {
            zh: '例如，面试官问「任务重试时如何避免重复写入」，可以按下面的顺序练习。',
            en: 'Try this interview question. How would you prevent duplicate writes when a job retries?',
          },
        ],
        bullets: [
          {
            zh: '选一个你参与的具体模块，说明你负责的范围。',
            en: 'Pick a module you worked on and describe your contribution.',
          },
          {
            zh: '先用自己的话解释重试会在哪里发生，写入为何可能重复。语音不可用时可以打字。',
            en: 'Explain where retries occur and why they might repeat a write. Type your answer if voice input is unavailable.',
          },
          {
            zh: '要求结合证据检查你的解释。区分本人实现、同事实现和尚未核实的部分。只有在设备在线并已授权时才能核对当前代码。',
            en: 'Ask for evidence. Separate your work from that of teammates and mark unverified details. Checking current source requires an online, authorised device.',
          },
          {
            zh: '找出漏讲的条件，换一道新题独立作答。例如，两次写入同时到达时会发生什么？',
            en: 'Name the missing condition and try a fresh question without hints. What happens if the writes arrive at the same time?',
          },
        ],
        keywords: ['feynman', 'micro-lesson', 'asr', 'tts', '1/3/7'],
      },
      {
        id: 'builtin-skills',
        heading: {
          zh: '整理项目和面试复盘',
          en: 'Organise project and interview notes',
        },
        paragraphs: [
          {
            zh: '在对话的技能菜单中查看当前可用的练习。先选好相关材料，缺少模型时按界面提示配置。',
            en: 'Check the skills menu in chat for available exercises. Select relevant material first and follow setup instructions if a model is missing.',
          },
        ],
        bullets: [
          {
            zh: '反向访谈适合梳理未写进简历的项目。先说清目标、职责和约束，再根据追问补充真实细节。',
            en: 'An intake interview can help you describe work missing from your CV. Begin with goals, responsibilities and constraints. Add specific details in response to follow-ups.',
          },
          {
            zh: '考后复盘时，分别记录面试官原话、你的原答和事后补充。保留原答，便于对照。',
            en: 'To review an interview, record the question, your original answer and later corrections separately. Preserve the original for comparison.',
          },
        ],
        keywords: ['反向访谈冷启动', '考后口述复盘', 'project_intake', 'debrief', 'review'],
      },
      {
        id: 'grading-isolation-and-honesty',
        heading: {
          zh: '怎样看懂评分',
          en: 'Read your report',
        },
        paragraphs: [
          {
            zh: '日常对话用于练习。测评报告以提交的作答为依据。查看每个失分项时，对照题目、原答和评分说明。规则判分与模型评语的依据不同。若模型未配置或评分未完成，请按提示重试，暂时缺少结论的部分仍待验证。',
            en: 'Use chat for practice. Reports assess the answer you submitted. Compare each missed criterion with the question, your words and the explanation. Rule-based marks and model feedback use different evidence. If setup or scoring is incomplete, follow the retry instructions and leave unresolved items open.',
          },
        ],
        keywords: ['score', 'grading', 'rubric', '评语', '计分'],
      },
    ],
  },
  {
    slug: 'local-plugins',
    order: '04',
    tab: { zh: '能力', en: 'Tools' },
    shortTitle: {
      zh: '能力与插件',
      en: 'Features and plugins',
    },
    title: {
      zh: '双求职方向与能力边界',
      en: 'Dual career tracks and capabilities',
    },
    lead: {
      zh: 'AI 工程与管理咨询均为当前正式开放的求职方向。每个账号专注绑定一个方向，保证题库、能力画像与长期记忆互不串味。',
      en: 'Both AI Engineering and Management Consulting are active flagship tracks. Each account binds to one track so question banks, capability profiles, and long-term memory stay clean.',
    },
    sections: [
      {
        id: 'three-tiers',
        heading: {
          zh: '双旗舰方向与历史配置',
          en: 'Flagship tracks and legacy settings',
        },
        paragraphs: [
          {
            zh: '注册或首次引导时任选一个方向后即自动锁定；如需同时备战另一方向，建议新建独立账号。',
            en: 'Choose a track during sign-up or first-run onboarding to bind your account. To prepare for the other track as well, create a separate account.',
          },
        ],
        table: {
          headers: [
            { zh: '能力', en: 'Feature' },
            { zh: '状态', en: 'Status' },
            { zh: '可以做什么', en: 'Available actions' },
          ],
          rows: [
            [
              { zh: '互联网技术 / AI 工程', en: 'AI Engineering' },
              statusLabels.active_new,
              { zh: '系统设计、代码实现、本机仓库分析、测评与备战档案。', en: 'System design, coding IDE, local repository analysis, exams, and profile.' },
            ],
            [
              { zh: '管理咨询 / 战略 BA', en: 'Management Consulting' },
              statusLabels.active_new,
              { zh: 'Case 案例模拟、Market Sizing、PEI 行为深挖、商业方案测评与文档脱敏。', en: 'Case drills, market sizing, PEI leadership probes, case exams, and PPTX redaction.' },
            ],
            [
              { zh: '历史只读归档', en: 'Historical archives' },
              statusLabels.historical_readonly,
              { zh: '查看和导出旧版工作区记录，不影响当前绑定方向。', en: 'Read and export historical records without affecting your active track.' },
            ],
            [
              { zh: '记忆纠错', en: 'Memory corrections' },
              statusLabels.manual_only,
              { zh: '在资料库的记忆页核对、修改或撤回。', en: 'Review, correct or withdraw memories in the library.' },
            ],
            [
              { zh: '自定义规则和动态插件', en: 'Custom rules and plugins' },
              statusLabels.frozen,
              { zh: '可预览和导出规则，查看历史配置。', en: 'Preview and export rules or view prior configurations.' },
            ],
          ],
        },
        bullets: [
          {
            zh: '管理咨询方向默认隐藏本地代码仓、终端命令与编程 IDE，全程零技术门槛。',
            en: 'Management Consulting hides local repository connectors, CLI commands, and coding IDE controls by default.',
          },
          {
            zh: '每个账号绑定单一求职方向；在「设置」中可一键跳转注册新账号体验另一方向。',
            en: 'Each account binds to one career track; Settings provides a one-click link to register a new account for another track.',
          },
          {
            zh: '规则预览可帮助理解模板变化。导出的 JSON 文件不会改变当前练习规则。',
            en: 'Preview a rule to inspect a template change. Exporting JSON does not update active exercises.',
          },
        ],
        keywords: ['ai-engineering', 'management-consulting', 'active_new', 'historical_readonly', 'manual_only', 'frozen', 'CLOUD_PLUGIN_CODE_UPLOAD_FORBIDDEN'],
      },
      {
        id: 'plugin-json-contract',
        heading: {
          zh: '查看历史 plugin.json',
          en: 'Inspect a legacy plugin.json',
        },
        paragraphs: [
          {
            zh: '以下是旧配置的格式示例，便于核对已有记录。可在电脑上列出现有配置。',
            en: 'Use this legacy format as a reference when checking existing records. List the configurations on your computer with the command below.',
          },
        ],
        codeBlock: {
          label: 'plugin.json',
          code: `{
  "plugin_id": "sqlite-profiler",
  "name": "Local SQLite Query Profiler",
  "version": "0.3.0",
  "description": "Profiles local SQLite query plans without uploading database files.",
  "entrypoint": "profiler_mod:run_tool",
  "approval_tier": "workspace",
  "tools": [
    {
      "name": "explain_query_plan",
      "description": "Return local EXPLAIN QUERY PLAN summary.",
      "input_schema": {
        "type": "object",
        "properties": { "sql": { "type": "string" } },
        "required": ["sql"]
      }
    }
  ]
}`,
        },
        command: {
          id: 'plugin-add-and-mcp',
          title: { zh: '列出本机插件配置', en: 'List local plugin configurations' },
          powershell: `interviewbuddy plugin list`,
          posix: `interviewbuddy plugin list`,
        },
        keywords: ['plugin.json', 'entrypoint', 'mcp_command', 'plugin add', 'mcp install', 'cursor', 'claude code'],
      },
      {
        id: 'constant-gateway-kv-cache',
        heading: {
          zh: '工具与设备状态',
          en: 'Tools and device status',
        },
        paragraphs: [
          {
            zh: '聊天会保留本轮会话可用的工具定义。在线状态和授权会随设备变化。即使对话中出现过某个工具，重新读取时仍需满足当前权限。历史插件配置不会启动动态插件。',
            en: 'Chat keeps tool definitions for the session. Availability and permissions change as devices connect and disconnect. Each read needs current permission, even if a previous turn used the same tool. Legacy configurations do not enable dynamic plugins.',
          },
        ],
        keywords: ['call_local_plugin', 'describe_capabilities', 'kv cache', 'prefix'],
      },
    ],
  },
  {
    slug: 'selfhost-byok',
    order: '05',
    tab: { zh: '部署', en: 'Host' },
    shortTitle: {
      zh: '自托管与模型',
      en: 'Self-hosting and models',
    },
    title: {
      zh: '在本机运行和连接模型',
      en: 'Run locally and connect a model',
    },
    lead: {
      zh: '你可以在本机运行服务，也可以在浏览器连接已有站点。选择远程模型时，请先确认哪些材料可以发给该服务。',
      en: 'Run the service on your computer or use an existing site in your browser. Check what you may share before choosing a remote model.',
    },
    sections: [
      {
        id: 'selfhost-stack',
        heading: {
          zh: '自托管服务',
          en: 'Self-hosted service',
        },
        paragraphs: [
          {
            zh: '先按项目说明准备 Python 环境、PostgreSQL 数据库和前端构建产物，确认本地服务端口可用。运行 interviewbuddy selfhost up --help 检查启动选项。模型、语音等依赖外部服务的能力需要另外配置。',
            en: 'Prepare Python, PostgreSQL and the built web app as described in the project setup guide. Check local ports and review interviewbuddy selfhost up --help. Models and speech services may need separate configuration.',
          },
        ],
        command: {
          id: 'selfhost-up',
          title: { zh: '启动并检查本机服务', en: 'Start and check the local instance' },
          powershell: `interviewbuddy selfhost up; if ($LASTEXITCODE -eq 0) { interviewbuddy selfhost status }`,
          posix: `interviewbuddy selfhost up && interviewbuddy selfhost status`,
        },
        keywords: ['selfhost', 'static_dir', '2c2g', 'postgresql', 'deploy'],
      },
      {
        id: 'byok-openai-gateway',
        heading: {
          zh: '连接 OpenAI 兼容模型',
          en: 'Connect an OpenAI-compatible model',
        },
        paragraphs: [
          {
            zh: '在网页的「设置与设备」中配置聊天模型。选择自定义服务时填入模型提供方的基础地址和模型名称，按提示测试连接。如果服务要求地址以 /v1 结尾，请保留它，无需再追加 /chat/completions。',
            en: 'Configure chat in Settings. For a custom provider, enter its base URL and model name and test the connection. If the provider requires /v1, keep it in the base URL. Leave off /chat/completions.',
          },
        ],
        command: {
          id: 'byok-set',
          title: { zh: '配置并查看命令行使用的本机模型', en: 'Configure and list models used by the CLI' },
          powershell: `interviewbuddy model setup; if ($LASTEXITCODE -eq 0) { interviewbuddy model list }`,
          posix: `interviewbuddy model setup && interviewbuddy model list`,
        },
        callout: {
          zh: '网页和命令行的模型配置相互独立。本机深度分析会把选定材料发送给配置的模型。请在终端提示处输入密钥，并检查提供方是否支持工具调用。',
          en: 'Web and CLI model settings are separate. Local deep analysis sends selected material to the configured model. Enter your key at the terminal prompt and check that your provider supports tool calls.',
        },
        keywords: ['byok', 'openai', 'chat/completions', 'max_tokens', 'reasoning_content'],
      },
    ],
  },
];

export interface DocSearchHit {
  slug: DocSlug;
  sectionId: string;
  guideTitle: string;
  sectionHeading: string;
  snippet: string;
}

export function searchDocsCatalog(query: string, english: boolean): DocSearchHit[] {
  const pick = (t: LocalizedText) => (english ? t.en : t.zh);
  const q = query.trim().toLowerCase();
  const hits: DocSearchHit[] = [];

  for (const guide of DOC_GUIDES) {
    for (const sec of guide.sections) {
      const heading = pick(sec.heading);
      const guideTitle = pick(guide.shortTitle);
      const body = sec.paragraphs.map(pick).join(' ');
      const bullets = (sec.bullets || []).map(pick).join(' ');
      const table = sec.table ? [...sec.table.headers, ...sec.table.rows.flat()].map(pick).join(' ') : '';
      const callout = sec.callout ? pick(sec.callout) : '';
      const cmd = sec.command ? `${pick(sec.command.title)} ${sec.command.powershell} ${sec.command.posix}` : '';
      const code = sec.codeBlock ? sec.codeBlock.code : '';
      const kws = (sec.keywords || []).join(' ');
      const haystack = [guideTitle, pick(guide.title), heading, body, bullets, table, callout, cmd, code, kws]
        .join(' ').toLowerCase();

      if (!q || haystack.includes(q)) {
        hits.push({
          slug: guide.slug,
          sectionId: sec.id,
          guideTitle,
          sectionHeading: heading,
          snippet: (sec.paragraphs[0] ? pick(sec.paragraphs[0]) : pick(guide.lead)).slice(0, 96) + '…',
        });
      }
    }
  }
  return hits.slice(0, 12);
}
