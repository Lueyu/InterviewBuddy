import type { DocGuide } from '../types';

export const GETTING_STARTED_GUIDES: ReadonlyArray<DocGuide> = [
  {
    slug: 'quickstart',
    groupId: 'getting-started',
    order: '01',
    tab: { zh: '上手', en: 'Start' },
    shortTitle: {
      zh: '5 分钟快速上手',
      en: '5-minute quickstart',
    },
    title: {
      zh: '5 分钟跑通首轮练习与复测',
      en: 'Run your first practice and retest in 5 minutes',
    },
    lead: {
      zh: '先用自己的话作答一道题，再按失分项做针对性精讲，最后换一道新题独立验证。无论走 AI 工程还是管理咨询方向，都能在浏览器直接开练。',
      en: 'Answer one question in your own words, drill the exact missed criteria, then verify progress on an unseen question. Both AI Engineering and Management Consulting start directly in your browser.',
    },
    sections: [
      {
        id: 'choose-path',
        heading: {
          zh: '按你的目标选择入口',
          en: 'Choose your starting path',
        },
        paragraphs: [
          {
            zh: '不同职业方向和准备阶段有不同的最短路径，点击下方卡片可直接跳到对应操作指南。',
            en: 'Jump straight to the workflow that matches your career track or immediate setup goal.',
          },
        ],
        pathCards: [
          {
            id: 'path-ai-eng',
            icon: 'compass',
            title: { zh: 'AI 工程与技术岗', en: 'AI & Software Engineering' },
            summary: {
              zh: '系统设计、代码沙箱、9 支柱题库与本机代码实证。',
              en: 'System design, coding sandbox, 9-pillar bank, and local code checks.',
            },
            to: '/docs/study-and-skills?track=ai-engineering#track-skills',
          },
          {
            id: 'path-consulting',
            icon: 'briefcase',
            title: { zh: '管理咨询 / 战略 BA', en: 'Management Consulting / Strategy' },
            summary: {
              zh: 'Case 四阶段推演、PEI 深挖与方案评测，零终端门槛。',
              en: 'Four-stage case drills, PEI probes, and proposal exams with zero CLI setup.',
            },
            to: '/docs/study-and-skills?track=management-consulting#track-skills',
          },
          {
            id: 'path-models-voice',
            icon: 'mic',
            title: { zh: '配置模型与语音服务', en: 'Configure models & voice' },
            summary: {
              zh: '10 家预设一键接入，配好 ASR/TTS 即开免按住语音练。',
              en: '10 built-in LLM presets plus ASR/TTS setup for hands-free voice practice.',
            },
            to: '/docs/models-and-voice#llm-presets',
          },
          {
            id: 'path-cli-edge',
            icon: 'terminal',
            title: { zh: '配对本机电脑 (CLI)', en: 'Pair your computer (CLI)' },
            summary: {
              zh: 'npx / uv 一步绑定本机，仓库留在本地按授权读取。',
              en: 'Bind your laptop with npx or uv while keeping private repos strictly local.',
            },
            to: '/docs/cli-edge#install-scripts',
          },
        ],
        keywords: ['quickstart', 'entry', 'ai-engineering', 'management-consulting', 'track'],
      },
      {
        id: 'three-steps',
        heading: {
          zh: '三步完成首次闭环',
          en: 'Complete your first loop in three steps',
        },
        paragraphs: [
          {
            zh: '无需提前整理全套资料，按以下三步就能在 5 分钟内跑通「作答 → 纠偏 → 新题复测」。',
            en: 'You do not need to prepare every document upfront. Follow these three steps to complete your first answer, critique, and fresh retest.',
          },
        ],
        steps: [
          {
            step: '01',
            title: { zh: '选定职业方向（一账号一方向）', en: 'Pick your career track (one track per account)' },
            routeTag: { zh: '注册 / 首次引导', en: 'Sign up / Onboarding' },
            description: {
              zh: 'AI 工程与管理咨询独立隔离题库、能力画像与记忆，避免跨方向串味；同方向内可随时调整目标岗位与职级。',
              en: 'AI Engineering and Management Consulting keep separate banks, competency profiles, and memory. You can still update target role or seniority anytime within your bound track.',
            },
          },
          {
            step: '02',
            title: { zh: '配置模型并开始首轮伴学或测评', en: 'Connect a model and start studying' },
            routeTag: { zh: '左下角设置 → 模型与语音', en: 'Settings → Models & Voice' },
            description: {
              zh: '在设置页任选 10 家主流预设填入密钥并测试连接；回到 /chat 输入 /grill 追问项目，或输入 /exam 直接生成测验卷。',
              en: 'Choose from 10 provider presets, test the connection, then head to /chat to run /grill on a project or /exam for a timed drill.',
            },
          },
          {
            step: '03',
            title: { zh: '换新题独立提交，沉淀到备战档案', en: 'Verify on an unseen question and review your dossier' },
            routeTag: { zh: '严肃测评 /exam → /twin', en: 'Exams /exam → /twin' },
            description: {
              zh: '日常伴学不计入正式能力分；在 /exam 独立提交新题作答后，系统会列出逐项失分证据，并更新你的错题本与 /twin 能力画像。',
              en: 'Chat practice stays isolated from formal ratings. Submitting an unseen exam records rubric evidence, populates your wrong book, and updates /twin.',
            },
          },
        ],
        keywords: ['onboarding', 'setup', 'first loop', 'retest', '独立提交'],
      },
      {
        id: 'four-hubs',
        heading: {
          zh: '四个主工作区分别做什么',
          en: 'What each of the four workspaces does',
        },
        paragraphs: [
          {
            zh: '桌面左侧栏与手机底部栏统一收敛为四个主入口；「设置与设备」位于桌面左下角账号卡片与手机顶栏齿轮图标。',
            en: 'Desktop sidebar and mobile bottom navigation share four primary hubs. Settings & Devices live in the bottom-left account card on desktop and the topbar settings icon on mobile.',
          },
        ],
        table: {
          headers: [
            { zh: '工作区入口', en: 'Workspace' },
            { zh: '何时打开', en: 'When to use' },
            { zh: '核心产出', en: 'Key output' },
          ],
          rows: [
            [
              { zh: '伴学对话 /chat', en: 'Companion /chat' },
              { zh: '讲解思路、斜杠专项训练、分屏精读讲义、进入语音伴学', en: 'Explain concepts, run slash skills, read split lessons, or launch voice practice.' },
              { zh: '追问纠偏、架构图、可交互 HTML 精讲与语音纪要', en: 'Targeted follow-ups, Mermaid diagrams, interactive HTML lessons, and voice notes.' },
            ],
            [
              { zh: '严肃测评 /exam', en: 'Exam /exam' },
              { zh: '限时闭卷摸底、代码沙箱实操、Case 方案或语音模拟面试', en: 'Timed closed-book drills, code sandbox tasks, case proposals, or voice mocks.' },
              { zh: '独立评分报告、原答逐项失分证据与隔天复测安排', en: 'Independent rubric reports, exact quote evidence, and spaced retests.' },
            ],
            [
              { zh: '备战档案 /twin', en: 'Prep Dossier /twin' },
              { zh: '面试前冲刺：核对项目事实、打磨口述稿、对齐目标 JD 差距', en: 'Pre-interview prep: verify project facts, refine pitches, and map JD gaps.' },
              { zh: '1/3/10 分钟口述卡、JD 战情图、能力画像与表达习惯', en: '1/3/10-minute pitch cards, JD gap radar, competency profile, and delivery habits.' },
            ],
            [
              { zh: '题库与资料 /library', en: 'Library /library' },
              { zh: '管理简历/面经/精讲课程、刷 9 支柱题库错题本、审记忆与听播客', en: 'Manage docs/notes/curricula, drill the 9-pillar bank & wrong book, audit memory, or listen to podcasts.' },
              { zh: '自动 RAG 检索底座、错题复测清单与通勤音频节目', en: 'Automatic chat RAG grounding, wrong-book retests, and commute audio episodes.' },
            ],
          ],
        },
        diagram: 'learning-loop',
        keywords: ['chat', 'exam', 'twin', 'library', 'settings', 'sidebar', 'navigation'],
      },
      {
        id: 'topology',
        heading: {
          zh: '哪些内容需要配对电脑在线',
          en: 'When your paired computer needs to be online',
        },
        paragraphs: [
          {
            zh: '伴学对话、题库、语音练、测评、备战档案和已上传的文档材料都可直接在手机或电脑浏览器使用。只有在 AI 工程方向需要实时核对本机 Git 仓库代码、运行本机只读命令或本机断网沙箱时，才需要配对电脑保持在线。',
            en: 'Chat, questions, voice practice, exams, dossiers, and uploaded documents work in any browser. Your paired computer only needs to be online when verifying live local Git source code, running read-only commands, or executing inside your local sandbox.',
          },
          {
            zh: '端云之间由你的电脑主动向外建立加密出站 WSS 隧道，私有仓库始终留在本机。授权读取后，命中的代码切片会发给当前对话所选模型，请只授权你有权分享的目录。',
            en: 'Your computer initiates an outbound encrypted WSS tunnel while repositories stay on disk. Authorized excerpts are sent only to the model you selected, so grant access only to folders you may disclose.',
          },
        ],
        diagram: 'edge-cloud-arch',
        callout: {
          tone: 'tip',
          title: { zh: '电脑离线时也能继续学习', en: 'Keep studying even when your computer is offline' },
          body: {
            zh: '配对电脑离线时，仍可复习已同步的项目卡、文档资料和错题本。需要导入新仓库或核对最新代码时，在「设置 → 设备」点击一键唤醒本机，或在电脑终端运行 interviewbuddy up（等价于 interviewbuddy daemon start）即可重连。',
            en: 'Saved project cards, notes, and wrong questions remain available offline. When you need live code verification, click Wake This Computer in Settings → Devices or run interviewbuddy up (alias of interviewbuddy daemon start) on that machine.',
          },
        },
        keywords: ['2c2g', 'websocket', 'wss', 'devices/ws', 'offline', '配对电脑离线', 'architecture'],
      },
      {
        id: 'one-minute-pair',
        heading: {
          zh: '一步配对本机电脑（AI 工程选配）',
          en: 'Pair your computer in one command (optional for AI Engineering)',
        },
        paragraphs: [
          {
            zh: '推荐使用官方包源（npm 的 npx -y interviewbuddy 或 PyPI 的 uv tool install interviewbuddy-cli）一步配对，无需克隆仓库。在「设置 → 设备」生成 6 位配对码后，在存放代码库的电脑终端运行下方命令；首次配对会自动注册无窗开机常驻与 interviewbuddy:// 唤醒协议。',
            en: 'Pair directly via official registries (npx -y interviewbuddy on npm or uv tool install interviewbuddy-cli on PyPI) without cloning this repo. Generate a 6-digit pairing code in Settings → Devices and run the command below. First pairing automatically registers silent background autostart and interviewbuddy:// one-click wake.',
          },
        ],
        command: {
          id: 'quickstart-pair',
          title: { zh: '一步配对并开启静默常驻', en: 'Pair and start silent background daemon' },
          npx: `npx -y interviewbuddy pair <CODE> --server '{ORIGIN}'\nnpx -y interviewbuddy up`,
          uvx: `uv tool install --upgrade interviewbuddy-cli\ninterviewbuddy pair <CODE> --server '{ORIGIN}'\ninterviewbuddy up`,
          powershell: `$code = Read-Host 'Pairing code'; interviewbuddy pair $code --server '{ORIGIN}'; if ($LASTEXITCODE -eq 0) { interviewbuddy up }`,
          posix: `printf 'Pairing code: ' && IFS= read -r code && interviewbuddy pair "$code" --server '{ORIGIN}' && interviewbuddy up`,
        },
        keywords: ['npx', 'npm', 'uv', 'pypi', 'pair', 'daemon', 'up', 'autostart', 'reconnect'],
      },
    ],
  },
  {
    slug: 'models-and-voice',
    groupId: 'getting-started',
    order: '02',
    tab: { zh: '配置', en: 'Setup' },
    shortTitle: {
      zh: '模型、语音与规则',
      en: 'Models, voice & rules',
    },
    title: {
      zh: '配置大模型、全双工语音与个人规则',
      en: 'Configure LLMs, voice providers, and personal rules',
    },
    lead: {
      zh: '在设置中心一站式接入聊天模型、语音识别/合成、联网搜索开关与 agent.md 个性化指令；所有密钥按账户加密隔离，测试通过即刻生效。',
      en: 'Configure chat models, speech ASR/TTS, web search, and agent.md coaching rules in Settings. Credentials stay scoped to your account and activate as soon as connection tests pass.',
    },
    sections: [
      {
        id: 'llm-presets',
        heading: {
          zh: '接入聊天与推理模型（9 家主流预设 + 自定义兼容接口）',
          en: 'Connect chat and reasoning models (9 named presets + custom OpenAI-compatible)',
        },
        paragraphs: [
          {
            zh: '打开「设置 → 模型与语音」（/settings?tab=models），直接点选预设卡片填入 API Key 并测试连接。支持在对话输入框右下角按需切换常规对话模型与深度推理模型。',
            en: 'Open Settings → Models & Voice (/settings?tab=models), pick a provider card, enter your API key, and run the connection test. You can switch between fast chat models and reasoning models directly in the composer toolbar.',
          },
        ],
        table: {
          headers: [
            { zh: '内置预设分组', en: 'Preset group' },
            { zh: '支持的提供方', en: 'Supported providers' },
            { zh: '代表模型', en: 'Representative models' },
          ],
          rows: [
            [
              { zh: '国内主流模型', en: 'Mainland China providers' },
              { zh: 'DeepSeek、通义千问、智谱 GLM、硅基流动、Kimi', en: 'DeepSeek, Qwen, Zhipu GLM, SiliconFlow, Kimi' },
              { zh: 'DeepSeek V3 / R1、Qwen Plus / Max、GLM-4.5、Kimi K2.5', en: 'DeepSeek V3/R1, Qwen Plus/Max, GLM-4.5, Kimi K2.5' },
            ],
            [
              { zh: '国际模型与聚合', en: 'Global providers & routers' },
              { zh: 'OpenAI、Anthropic、Gemini、OpenRouter', en: 'OpenAI, Anthropic, Gemini, OpenRouter' },
              { zh: 'GPT-4.1 / 5-mini、Claude Sonnet / Opus 4.6、Gemini 2.5 Flash / Pro', en: 'GPT-4.1/5-mini, Claude Sonnet/Opus 4.6, Gemini 2.5 Flash/Pro' },
            ],
            [
              { zh: '自定义兼容接口', en: 'Custom OpenAI-compatible' },
              { zh: '任意 OpenAI Chat Completions 兼容网关或中转站', en: 'Any OpenAI Chat Completions compatible gateway' },
              { zh: '自定义 Base URL（如保留 /v1）+ 模型 ID，无需追加 /chat/completions', en: 'Custom Base URL (keep /v1 if required; omit /chat/completions) + model ID' },
            ],
          ],
        },
        callout: {
          tone: 'note',
          title: { zh: '网页与命令行模型相互独立', en: 'Web and CLI model settings are separate' },
          body: {
            zh: '网页设置的密钥用于浏览器伴学、出卷、评分与云端精讲；本机 CLI 深度代码分析（interviewbuddy research --deep）使用本机钥匙串里的配置（interviewbuddy model setup）。自定义网关如果要求 /v1 结尾请保留，无需再追加 /chat/completions。',
            en: 'Web settings power browser chat, exams, and grading; local CLI deep analysis (interviewbuddy research --deep) uses your OS Keychain via interviewbuddy model setup. Keep /v1 in custom Base URLs when required, and never append /chat/completions.',
          },
        },
        keywords: ['deepseek', 'qwen', 'zhipu', 'siliconflow', 'kimi', 'openai', 'anthropic', 'gemini', 'openrouter', 'byok', '无需再追加', '/v1'],
      },
      {
        id: 'voice-setup',
        heading: {
          zh: '配置语音识别（ASR）与语音合成（TTS）',
          en: 'Configure Speech Recognition (ASR) and Text-to-Speech (TTS)',
        },
        paragraphs: [
          {
            zh: '前往 /settings?tab=models&voice=1 可直接展开语音服务区。配好 ASR 即可在对话与语音模拟面中口述作答；同时配好 TTS 即可开启全双工免按住语音伴学（/voice）与通勤播客音频合成。',
            en: 'Visit /settings?tab=models&voice=1 to expand the voice panel directly. ASR enables spoken answers in chat and mock interviews; adding TTS unlocks hands-free full-duplex voice coaching (/voice) and commute podcast audio synthesis.',
          },
        ],
        table: {
          headers: [
            { zh: '语音能力', en: 'Voice capability' },
            { zh: '内置预设提供方', en: 'Built-in presets' },
            { zh: '适用场景', en: 'Used for' },
          ],
          rows: [
            [
              { zh: 'ASR 语音转文字', en: 'ASR (Speech-to-Text)' },
              { zh: '硅基流动 Qwen3-ASR、OpenAI Whisper、自定义 ASR', en: 'SiliconFlow Qwen3-ASR, OpenAI Whisper, Custom ASR' },
              { zh: '伴学语音输入、/voice 免按住口述、语音模拟面试录音转写', en: 'Voice input in chat, /voice hands-free capture, and voice mock transcripts.' },
            ],
            [
              { zh: 'TTS 文字转语音', en: 'TTS (Text-to-Speech)' },
              { zh: 'MiniMax Speech 2.8、硅基流动 CosyVoice2、OpenAI TTS、自定义 TTS', en: 'MiniMax Speech 2.8, SiliconFlow CosyVoice2, OpenAI TTS, Custom TTS' },
              { zh: '/voice 流式分句播报（支持插话打断）、通勤播客节目合成', en: '/voice streaming sentence playback with barge-in, and commute podcast synthesis.' },
            ],
          ],
        },
        keywords: ['asr', 'tts', 'voice', 'qwen3-asr', 'minimax', 'cosyvoice', 'whisper', 'voice=1'],
      },
      {
        id: 'agent-md-and-web-search',
        heading: {
          zh: '用 agent.md、联网搜索与 /learn 定制你的教练',
          en: 'Customize your coach with agent.md, Web Search, and /learn',
        },
        paragraphs: [
          {
            zh: '进入「设置 → Agent 与规则」（/settings?tab=agent），可以维护专属的 agent.md 长期协作准则（例如“追问直击边界条件、先给结论再展开”），并按工作区控制是否开启对话联网搜索（/settings?tab=agent&focus=web_search）。',
            en: 'Open Settings → Agent & Rules (/settings?tab=agent) to edit your personal agent.md coaching instructions and toggle external Web Search for chat (/settings?tab=agent&focus=web_search).',
          },
        ],
        bullets: [
          {
            zh: '用 /learn 自动沉淀经验：聊完一轮高质量纠偏后，在对话发送 /learn，Agent 会先与现有 agent.md、自定义技能和记忆去重，再发起 Diff 审批卡片，你点批准后才写入。',
            en: 'Distill corrections with /learn: send /learn after a productive session to deduplicate against existing agent.md, skills, and memory, then review an explicit Diff approval card before saving.',
          },
          {
            zh: '用 /writing-skills 编写声明式自定义技能：按触发条件与验收场景起草 skills/*.md，保存后直接出现在对话「/」斜杠菜单的「自定义」分组中。',
            en: 'Author reusable skills with /writing-skills: draft declarative skills/*.md files via Diff approval and invoke them directly from the slash menu.',
          },
          {
            zh: '联网搜索安全护栏：个人空间可自由开关联网搜索；Demo 演示空间固定只读，且触发站点日限额时会自动暂停并在次日 00:00（UTC+8）恢复。',
            en: 'Web Search guardrails: personal workspaces can toggle live web search anytime; Demo workspaces stay read-only and daily quota caps automatically pause until midnight UTC+8.',
          },
        ],
        keywords: ['agent.md', 'web_search', '联网搜索', 'learn', 'writing-skills', 'diff', 'custom skill'],
      },
      {
        id: 'appearance-and-account',
        heading: {
          zh: '外观主题、双语切换与账户数据导出',
          en: 'Appearance, language, and account data export',
        },
        paragraphs: [
          {
            zh: '全站支持「宣纸日间 / 松烟夜间」两套主题以及「简体中文 / English」双语切换，并在官网、文档中心、登录页和工作台之间自动保持一致。在「设置 → 账户」（/settings?tab=account）可随时一键导出个人完整学习数据（JSON），或查看当前绑定的职业方向。',
            en: 'Warm Xuan-Paper Day and Pine-Soot Night themes plus Chinese/English locale stay synchronized across the landing page, docs, sign-in, and workspace. Open Settings → Account (/settings?tab=account) anytime to export your full learning data as JSON or inspect your bound career track.',
          },
        ],
        keywords: ['appearance', 'theme', '宣纸', '松烟', 'export', 'json', 'account'],
      },
    ],
  },
];
