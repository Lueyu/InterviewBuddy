export type DocSlug =
  | 'quickstart'
  | 'cli-edge'
  | 'feynman-loop'
  | 'local-plugins'
  | 'selfhost-byok';

export interface LocalizedText {
  zh: string;
  en: string;
}

export interface DocCommandSnippet {
  id: string;
  title: LocalizedText;
  powershell: string;
  posix: string;
}

export interface DocTableBlock {
  headers: LocalizedText[];
  rows: LocalizedText[][];
}

export interface DocStaticCodeBlock {
  label: string;
  code: string;
}

export interface DocSection {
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
  title: LocalizedText;
  lead: LocalizedText;
  sections: DocSection[];
}

export const DOC_GUIDES: ReadonlyArray<DocGuide> = [
  {
    slug: 'quickstart',
    order: '01',
    shortTitle: {
      zh: '端云协同总览 & 快速接入',
      en: 'Edge-Cloud Overview & Quickstart',
    },
    title: {
      zh: '2C2G 随身云 + 本地电脑端云协同总览',
      en: '2C2G Pocket Cloud + Always-On Desktop Edge Architecture',
    },
    lead: {
      zh: 'InterviewBuddy v3 以“云端零代码克隆、本地电脑零 Docker 负担、伴学零虚假刷分”为核心工程哲学，让 2C2G 轻量云实例与本地电脑通过单条出站 WebSocket 隧道无缝协同。',
      en: 'InterviewBuddy v3 pairs a lightweight 2C2G cloud brain with your home desktop over a single outbound WebSocket tunnel — zero Docker, zero Electron, and zero private source-code cloning.',
    },
    sections: [
      {
        id: 'topology',
        heading: {
          zh: '端云职责切分与 15~30ms 反向 WSS 隧道',
          en: 'Edge-Cloud Topology & 15–30ms Outbound WSS Tunnel',
        },
        paragraphs: [
          {
            zh: '传统云端 AI 面试工具要么只靠一页简历胡编八股追问，要么强迫开发者把私有代码仓整库上传云端跑重型容器。InterviewBuddy v3 将控制面与重算力彻底解耦：2C2G 随身云仅托管脱敏三层记忆、能力坐标与多端会话；本地电脑主动拨号至 /api/v1/devices/ws，空闲态 0 数据库轮询。',
            en: 'Traditional AI interview tools either hallucinate generic questions from a 1-page resume or demand full cloud repo uploads. InterviewBuddy v3 decouples orchestration from local disk: 2C2G cloud stores redacted 3-tier memory, while your desktop dials outbound to /api/v1/devices/ws with zero idle DB polling.',
          },
        ],
        diagram: 'edge-cloud-arch',
        callout: {
          zh: '离线厚证据包兜底：当本地电脑休眠或断网时，云端 RPC 自动返回 fallback_mode="thick_evidence_pack"，无缝降级至上次同步的 ProjectCard 厚证据包，通勤语音伴学绝不中断。',
          en: 'Thick Evidence Pack Fallback: When your desktop sleeps, cloud RPC cleanly degrades to fallback_mode="thick_evidence_pack" using your last synced ProjectCard without interrupting mobile voice coaching.',
        },
        keywords: ['2c2g', 'websocket', 'wss', 'devices/ws', 'thick_evidence_pack', 'docker', 'architecture'],
      },
      {
        id: 'two-modes',
        heading: {
          zh: '80% 费曼语音伴学 vs 20% 严肃实战考核',
          en: '80% Feynman Voice Companion vs 20% Graded Verification',
        },
        paragraphs: [
          {
            zh: '我们将日常备战严格切分为“高频无压输入输出”与“低频防伪盲测”两套状态机，从根源上杜绝传统题库刷分带来的虚假熟练度。',
            en: 'Daily preparation is strictly partitioned into unpressured Feynman voice coaching and rigorous blind verification so practice volume never masquerades as mastery.',
          },
        ],
        table: {
          headers: [
            { zh: '维度', en: 'Dimension' },
            { zh: '80% 费曼伴学台 (/chat)', en: '80% Feynman Studio (/chat)' },
            { zh: '20% 严肃考核场 (/exam)', en: '20% Exam & Mock (/exam)' },
          ],
          rows: [
            [
              { zh: '核心交互', en: 'Interaction' },
              { zh: '靶向出题 → 口述理解 → 双源源码核验 → <=25行微教学', en: 'Prompt -> Spoken intuition -> Dual-source audit -> <=25-line micro-lesson' },
              { zh: '100% 不透明全屏盲听模拟面 & 桌面 Pyodide WASM 闭卷', en: '100% opaque blind-listening voice mock & desktop Pyodide WASM' },
            ],
            [
              { zh: '手机 390px 体验', en: 'Mobile 390px UX' },
              { zh: '通勤单手语音口述 + 1 分钟 1/3/7d 闪回复测', en: 'One-handed commute voice + 1-min 1/3/7d recall' },
              { zh: '彻底砍掉手机代码编辑框，算法与架构全口述复杂度与权衡', en: 'Zero mobile code editor — spoken algorithm & tradeoff defense only' },
            ],
            [
              { zh: '能力分影响', en: 'SkillState Mutation' },
              { zh: '仅更新薄弱点记忆权重，绝不调高 SkillState (+0.00)', en: 'Updates weakness memory weights only; SkillState +0.00' },
              { zh: 'Judge-v2 双评委盲评通过后正式点亮能力雷达并盖朱砂印', en: 'Judge-v2 consensus advances SkillState & stamps Cinnabar seal' },
            ],
          ],
        },
        keywords: ['80%', '20%', 'feynman', 'exam', 'pyodide', 'wasm', 'skillstate'],
      },
      {
        id: 'one-minute-pair',
        heading: {
          zh: '60 秒完成本地电脑边缘守护进程接入',
          en: '60-Second Desktop Edge Daemon Pairing',
        },
        paragraphs: [
          {
            zh: '在网页工作台右上角点击连接边缘节点获取 6 位一次性配对短码（10 分钟有效），随后在本地电脑终端粘贴以下一行命令即可完成安装、配对与后台常驻自启：',
            en: 'Generate a 6-digit pairing code (valid for 10 minutes) from the workspace Edge capsule, then run the verified one-liner on your home desktop:',
          },
        ],
        command: {
          id: 'quickstart-pair',
          title: { zh: '一键安装并启动边缘守护进程', en: 'One-liner install, pair & daemon start' },
          powershell: `irm {ORIGIN}/install.ps1 | iex; if ($?) { interviewbuddy pair 482910 --server {ORIGIN}; if ($LASTEXITCODE -eq 0) { interviewbuddy daemon install-autostart; interviewbuddy daemon start } }`,
          posix: `curl -fsSL {ORIGIN}/install.sh | sh && interviewbuddy pair 482910 --server {ORIGIN} && interviewbuddy daemon install-autostart && interviewbuddy daemon start`,
        },
        keywords: ['install.ps1', 'install.sh', 'pair', 'daemon', 'quickstart'],
      },
    ],
  },
  {
    slug: 'cli-edge',
    order: '02',
    shortTitle: {
      zh: '边缘守护进程与 8 命令 CLI',
      en: 'Edge Daemon & 8-Command CLI',
    },
    title: {
      zh: '本地边缘守护进程与 8 命令 CLI 完整手册',
      en: 'Local Edge Daemon & 8-Command CLI Reference Manual',
    },
    lead: {
      zh: '收敛冗余子命令后，interviewbuddy CLI 仅保留职责正交的 8 大顶层命令组，原生兼容 Windows PowerShell 5.1 (;) 与 macOS / Linux POSIX 终端 (&&)。',
      en: 'Converged to 8 orthogonal command groups with native Windows PowerShell 5.1 (;) and POSIX (&&) shell compatibility.',
    },
    sections: [
      {
        id: 'install-scripts',
        heading: {
          zh: '无 Docker 原生安装脚本 (/install.ps1 & /install.sh)',
          en: 'Zero-Docker Native Installers (/install.ps1 & /install.sh)',
        },
        paragraphs: [
          {
            zh: '服务端根路径直接托管经过 AST 语法校验的 Windows PowerShell 5.1 安装脚本 (/install.ps1，严格使用分号 ; 与 $LASTEXITCODE，零 && 语法错误) 与 POSIX sh 脚本 (/install.sh)。',
            en: 'The root server serves AST-verified Windows PowerShell 5.1 (/install.ps1 using ; and $LASTEXITCODE, zero && tokens) and POSIX sh (/install.sh) installers.',
          },
        ],
        command: {
          id: 'cli-install',
          title: { zh: '从当前实例拉取安装器并验证版本', en: 'Install CLI from current server origin' },
          powershell: `irm {ORIGIN}/install.ps1 | iex; if ($LASTEXITCODE -eq 0) { interviewbuddy --help; interviewbuddy daemon status }`,
          posix: `curl -fsSL {ORIGIN}/install.sh | sh && interviewbuddy --help && interviewbuddy daemon status`,
        },
        keywords: ['install.ps1', 'install.sh', 'powershell 5.1', 'LASTEXITCODE', 'pip'],
      },
      {
        id: 'eight-commands',
        heading: {
          zh: '8 大公开命令组参数速查表',
          en: 'Complete 8-Command CLI Reference Table',
        },
        paragraphs: [
          {
            zh: '所有状态文件、PID 锁与大文件流式拆解临时目录均隔离在用户目录 <IB_HOME> 下，绝不污染业务 Git 工作区。',
            en: 'All daemon PID state, plugin registries, and document extraction scratch directories live cleanly under <IB_HOME> without polluting your Git repo.',
          },
        ],
        table: {
          headers: [
            { zh: '命令组', en: 'Command' },
            { zh: '核心子命令与参数', en: 'Subcommands & Flags' },
            { zh: '工程用途', en: 'Purpose' },
          ],
          rows: [
            [
              { zh: 'pair', en: 'pair' },
              { zh: 'interviewbuddy pair <code> --server <url>', en: 'interviewbuddy pair <code> --server <url>' },
              { zh: '兑换 6 位短码签发设备专属令牌 ib_dev_* 并绑定工作区', en: 'Exchange 6-digit code for scoped ib_dev_* device token' },
            ],
            [
              { zh: 'daemon', en: 'daemon' },
              { zh: 'start | stop | status | install-autostart', en: 'start | stop | status | install-autostart' },
              { zh: '维护 /api/v1/devices/ws 反向 WSS 隧道、RTT 心跳与断线指数退避重连', en: 'Maintain /api/v1/devices/ws outbound tunnel & exponential reconnect' },
            ],
            [
              { zh: 'policy', en: 'policy' },
              { zh: 'mode <ask|workspace|global> | add <dir> | remove | status', en: 'mode <ask|workspace|global> | add <dir> | remove | status' },
              { zh: '仅限本机终端调整三档读取权限与白名单代码仓根目录', en: 'Local-only 3-tier read policy & authorized repo roots' },
            ],
            [
              { zh: 'research', en: 'research' },
              { zh: '<path_or_url> [--attach <file>] [--deep] [--push]', en: '<path_or_url> [--attach <file>] [--deep] [--push]' },
              { zh: '<=300ms 快速符号/Git 取证，或流式提取 .pptx/.pdf/.xlsx/.ipynb/.sqlite 生成厚证据包', en: '<=300ms symbol/Git lookup or deep >10MB doc extraction into ProjectCard' },
            ],
            [
              { zh: 'plugin', en: 'plugin' },
              { zh: 'add <dir> | remove | list | enable | disable', en: 'add <dir> | remove | list | enable | disable' },
              { zh: '本地动态插件执行已冻结；仅保留已有配置读取', en: 'Dynamic local plugin execution is frozen; installed configuration remains readable' },
            ],
            [
              { zh: 'byok', en: 'byok' },
              { zh: 'set --base-url ... --model ... | status | sync | clear', en: 'set --base-url ... --model ... | status | sync | clear' },
              { zh: '本机系统钥匙串配置 OpenAI 兼容模型网关，按需授权同步工作区', en: 'Store OpenAI-compatible gateway credentials in OS keychain' },
            ],
            [
              { zh: 'mcp', en: 'mcp' },
              { zh: 'install | serve', en: 'install | serve' },
              { zh: '向 Claude Code / Cursor 写入零明文密钥 .mcp.json 桥接配置', en: 'Write zero-secret .mcp.json for Claude Code & Cursor' },
            ],
            [
              { zh: 'selfhost', en: 'selfhost' },
              { zh: 'up | down | status', en: 'up | down | status' },
              { zh: '一键拉起或检查本地开源离线自托管服务栈', en: 'Manage local open-source self-hosted server stack' },
            ],
          ],
        },
        command: {
          id: 'cli-research-example',
          title: { zh: '本地授权白名单并执行代码仓 + PPTX 架构文档深度精读', en: 'Authorize workspace root & run deep repo + PPTX research' },
          powershell: `interviewbuddy policy mode workspace; if ($LASTEXITCODE -eq 0) { interviewbuddy policy add .; interviewbuddy research . --attach .\\docs\\arch-review.pptx --deep --push }`,
          posix: `interviewbuddy policy mode workspace && interviewbuddy policy add . && interviewbuddy research . --attach ./docs/arch-review.pptx --deep --push`,
        },
        keywords: ['pair', 'daemon', 'policy', 'research', 'grill', 'plugin', 'byok', 'mcp', 'selfhost', 'pptx', 'sqlite'],
      },
      {
        id: 'privacy-blocklist',
        heading: {
          zh: '三档本机权限 (Ask / Workspace / Global) 与硬编码物理黑名单',
          en: 'Local-Only Policy Tiers & Hardcoded Physical Privacy Blocklist',
        },
        paragraphs: [
          {
            zh: '权限切档仅能通过本地电脑本地 CLI 执行，云端绝无远程修改 policy_mode 的接口。在 Ask 档下，每次跨目录只读切片都会向你的手机或网页端推送单次审批卡 (POST /api/v1/devices/approvals/{id}/decide)。更重要的是，以下高危路径在 privacy_guard.py 中被硬编码物理封死——即便切至 Global 档亦返回拒绝且 0 字节出站：',
            en: 'Policy tiers can only be changed locally via CLI. In Ask mode, reads trigger live mobile/web approval cards. Regardless of mode — even in Global — privacy_guard.py physically blocks the following paths locally:',
          },
        ],
        table: {
          headers: [
            { zh: '黑名单类别', en: 'Blocked Category' },
            { zh: '硬编码拦截路径模式', en: 'Hardcoded Path Patterns' },
            { zh: '出站行为', en: 'Outbound Behavior' },
          ],
          rows: [
            [
              { zh: 'SSH 与云厂商密钥', en: 'SSH & Cloud Keys' },
              { zh: '~/.ssh, ~/.aws, ~/.aliyun, ~/.kube, ~/.gnupg, ~/.codex, id_rsa*, id_ed25519*', en: '~/.ssh, ~/.aws, ~/.aliyun, ~/.kube, ~/.gnupg, ~/.codex, id_rsa*, id_ed25519*' },
              { zh: '本机直接阻断 (0 Bytes)', en: 'Blocked locally (0 Bytes)' },
            ],
            [
              { zh: '环境变量与证书私钥', en: 'Env & Certificates' },
              { zh: '.env, .env.*, *.pem, *.key, .git/config (含凭据 URL)', en: '.env, .env.*, *.pem, *.key, .git/config (with credentials)' },
              { zh: '本机直接阻断 + scrub_outbound_payload 二次脱敏', en: 'Blocked locally + outbound regex scrubber' },
            ],
            [
              { zh: '浏览器与即时通讯隐私库', en: 'Browser & IM Databases' },
              { zh: 'Chrome/Edge Cookies, Login Data, History, WeChat/DingTalk/Feishu 本地库', en: 'Browser Cookies, Login Data, History, WeChat/DingTalk/Feishu DBs' },
              { zh: '永久物理拒绝', en: 'Permanently denied' },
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
    shortTitle: {
      zh: '费曼闭环与计分防伪铁律',
      en: 'Feynman Loop & Grading Isolation',
    },
    title: {
      zh: '费曼伴学闭环、内置技能与计分防伪铁律',
      en: 'Feynman Companion Loop, Built-In Skills & Anti-Fake Grading Rules',
    },
    lead: {
      zh: '把真实社招面试拆解为“口述直觉 → 源码行号对账 → 定制微教学 → 1/3/7 天变体复测”的科学闭环，同时严守反“壳通脑假”透明契约。',
      en: 'Turns senior interview prep into a closed loop of spoken intuition, desktop code verification, <=25-line micro-teaching, and 1/3/7-day variant retests.',
    },
    sections: [
      {
        id: 'four-step-loop',
        heading: {
          zh: '四步费曼双源核验闭环',
          en: 'Four-Step Dual-Source Feynman Verification',
        },
        paragraphs: [
          {
            zh: '在费曼伴学台 (/chat) 中，导师不会一上来就贴出长篇大论的标准答案，而是按照四步节奏逼出你的真实工程盲区：',
            en: 'Inside /chat, your mentor never dumps encyclopedic textbook answers upfront — it drives a disciplined 4-step calibration cycle:',
          },
        ],
        bullets: [
          {
            zh: '① 靶向出题：结合你的目标 JD 差距卡、历史失分记忆与本人 ProjectCard 模块拓扑提出具体边界追问。',
            en: '1. Targeted Prompt: Synthesizes follow-ups from your JD battleground gaps, mistake memory, and ProjectCard topology.',
          },
          {
            zh: '② 开口讲理解：支持语音或自然口述（内置技术术语 ASR 热词纠偏），鼓励先讲架构取舍再讲实现细节。',
            en: '2. Spoken Intuition: Speak naturally with domain-calibrated ASR terminology normalization.',
          },
          {
            zh: '③ 本地电脑双源核验：同时对照云端 Rubric 与 15~30ms WSS 拉取的本人真实源码行号切片，精准指出“口述与代码不一致”之处。',
            en: '3. Dual-Source Audit: Cross-checks your spoken claim against both cloud rubrics and live 15–30ms WSS source slices.',
          },
          {
            zh: '④ <=25 行本人代码微教学：仅截取不超过 25 行的高亮本人源码 + 架构微图 + 1 句高分社招口语示范 TTS，一键排入 1/3/7 天碎片复测。',
            en: '4. <=25-Line Micro-Lesson: Highlights <=25 lines of your own code + spoken model TTS + 1-click 1/3/7d retest scheduling.',
          },
        ],
        keywords: ['feynman', 'micro-lesson', '25行', 'asr', 'tts', '1/3/7'],
      },
      {
        id: 'builtin-skills',
        heading: {
          zh: '高频内置工作流技能：/反向访谈冷启动 与 /考后口述复盘',
          en: 'Built-In Workflows: Reverse-Interview Cold Start & Post-Interview Debrief',
        },
        paragraphs: [
          {
            zh: '除日常自由伴学外，系统内置两项全真结构化 LLM 推理技能（100% 绑定真实证据锚点，零静态填空模板）：',
            en: 'Two structured real-LLM workflows help before you have a polished resume and right after a live company interview:',
          },
        ],
        bullets: [
          {
            zh: '/反向访谈冷启动 (project_intake)：针对尚未整理简历或离线无仓库场景，由真 LLM 基于 6 大工程维度缺口动态生成高优先级反向采访追问，快速凝练出第一张结构化 ProjectCard。',
            en: 'Reverse-Interview Cold Start (project_intake): Dynamically generates gap-targeted reverse-interview questions across 6 engineering dimensions.',
          },
          {
            zh: '/考后口述复盘 (debrief_audit)：刚面完走出会议室，用手机语音复述面试官追问与你的现场回答；系统对照你的 ProjectCard 与记忆库输出红/黄/绿三色语义审计与 90 秒重讲示范稿。',
            en: 'Post-Interview Oral Debrief (debrief_audit): Speak what happened right after an interview to get a green/yellow/red semantic audit against your ProjectCard plus a 90s spoken rewrite.',
          },
        ],
        keywords: ['反向访谈冷启动', '考后口述复盘', 'project_intake', 'debrief', 'script_90s'],
      },
      {
        id: 'grading-isolation-and-honesty',
        heading: {
          zh: '计分防伪铁律与 degraded_no_llm 诚实降级契约',
          en: 'Grading Isolation & Explicit degraded_no_llm Provenance Contract',
        },
        paragraphs: [
          {
            zh: '为保证能力雷达对真实社招面试具有高预测效度，系统执行两条不可逾越的防伪红线：其一，伴学会话与严肃计分严格物理隔离（伴学绝不调高 SkillState）；其二，所有 AI 生成与审计接口均返回五元组溯源头，未配置模型 Key 时显式标记 degraded_no_llm，绝不静默套模板冒充 AI。',
            en: 'Two non-negotiable anti-fake invariants protect assessment integrity: Feynman study turns never mutate SkillState upward, and every AI payload carries explicit 5-key provenance metadata.',
          },
        ],
        codeBlock: {
          label: 'Canonical 5-Key AI Provenance Header (Live LLM vs Explicit Keyless Fallback)',
          code: `// 1. Live OpenAI-Compatible LLM Call (tokens_used > 0, grounded evidence_refs)
{
  "generation_mode": "llm",
  "degraded": false,
  "degraded_reason": null,
  "tokens_used": 3440,
  "model_id": "deepseek-v4-flash"
}

// 2. Unconfigured Keyless Fallback (Explicit warm-amber UI disclosure, zero silent faking)
{
  "generation_mode": "degraded_no_llm",
  "degraded": true,
  "degraded_reason": "NO_ACTIVE_LLM_CREDENTIALS",
  "tokens_used": 0,
  "model_id": null
}`,
        },
        keywords: ['degraded_no_llm', 'generation_mode', 'tokens_used', 'anti-fake', '壳通脑假', 'skillstate'],
      },
    ],
  },
  {
    slug: 'local-plugins',
    order: '04',
    shortTitle: {
      zh: '能力包、历史插件与 MCP 桥接',
      en: 'Packs, Historical Plugins & MCP',
    },
    title: {
      zh: 'AI 工程能力与历史插件契约（动态执行已冻结）',
      en: 'AI Engineering and Historical Plugin Contracts (Execution Frozen)',
    },
    lead: {
      zh: '聚焦开放新建的 AI 工程旗舰主线，明确划分历史只读、手动操作与已冻结能力边界，同时保持大模型 Prefix KV Cache 字节级恒定。',
      en: 'Focuses active creation on the ai-engineering flagship track with an explicit boundary separating historical read-only, manual-only, and frozen capabilities while keeping Prefix KV-Cache stable.',
    },
    sections: [
      {
        id: 'three-tiers',
        heading: {
          zh: '单一产品能力边界（active_new / historical_readonly / manual_only / frozen）',
          en: 'Single Product Capability Boundary (active_new / historical_readonly / manual_only / frozen)',
        },
        paragraphs: [
          {
            zh: '文档、新手引导与后端运行门禁共享同一份能力边界真值表：当前仅开放 AI 工程主线新建，历史管理咨询空间保留只读与导出并可切换至 AI 工程，冻结能力明确阻断且不上传可执行代码：',
            en: 'Docs, onboarding, and runtime guards share one authoritative capability matrix: new creation is open exclusively for AI Engineering, legacy consulting stays readable/exportable and can switch to AI Engineering, and frozen features fail closed:',
          },
        ],
        table: {
          headers: [
            { zh: '能力项', en: 'Capability' },
            { zh: '状态', en: 'Status' },
            { zh: '当前行为边界', en: 'Runtime Behavior' },
          ],
          rows: [
            [
              { zh: 'AI 工程主线 (ai-engineering)', en: 'AI Engineering Pack (ai-engineering)' },
              { zh: 'active_new（开放新建）', en: 'active_new' },
              { zh: '开放新建练习、模拟考核、备战档案 (/twin) 与本地 CLI 源码只读核验 (/settings?tab=devices)', en: 'Open for new practice, exams, /twin dossier, and local CLI source checks (/settings?tab=devices)' },
            ],
            [
              { zh: '管理咨询历史包 (management-consulting)', en: 'Management Consulting (legacy)' },
              { zh: 'historical_readonly（历史只读）', en: 'historical_readonly' },
              { zh: '禁止新建练习；已有工作区可读取与导出历史数据，并可切换至 AI 工程主线', en: 'New creation frozen; existing spaces remain readable/exportable and can switch to AI Engineering' },
            ],
            [
              { zh: '记忆编辑与事实纠错', en: 'Memory Edits & Fact Corrections' },
              { zh: 'manual_only（仅手动）', en: 'manual_only' },
              { zh: '由用户在 /twin 或资料库中手动修订，不后台自动改写', en: 'Triggered explicitly by the user in /twin or Library without automatic background rewrites' },
            ],
            [
              { zh: '自定义 Pack / 规则保存 · 本地动态插件 · 浏览器扩展 · 夜间自动整理', en: 'Custom Pack Save · Local Dynamic Plugins · Browser Extension · Nightly Auto Dreaming' },
              { zh: 'frozen（已冻结）', en: 'frozen' },
              { zh: '禁止新建/自动执行；保留模板预览、JSON 导出、历史配置与历史报告只读', en: 'Creation and automatic execution frozen; template preview, JSON export, and historical reads preserved' },
            ],
          ],
        },
        bullets: [
          {
            zh: '官方旗舰包 (ai-engineering)：聚焦 LLM Harness、RAG 检索校准、Agent 状态机容错、防伪评测与推理缓存优化的深度工业级评分量表。',
            en: 'Flagship Pack (ai-engineering): Production rubrics covering Agent Harness, RAG grounding, fault-tolerant state machines, and KV-cache economics.',
          },
          {
            zh: '自然语言规则预览（已冻结保存）：仅支持在网页端输入意图预览模板 Diff 与导出 JSON，保存自定义规则当前已冻结。',
            en: 'NL Skill Template Preview (saving frozen): Preview generated config diffs and export JSON; saving custom rules is currently frozen.',
          },
          {
            zh: '历史本地插件契约（动态执行已冻结）：已有本地配置可读取，源码与数据库 0 字节上云，云端拒收任何可执行代码上传。',
            en: 'Historical Local Plugin Contract (execution frozen): Existing local manifests remain readable with zero cloud code upload.',
          },
        ],
        keywords: ['ai-engineering', 'management-consulting', 'active_new', 'historical_readonly', 'manual_only', 'frozen', 'CLOUD_PLUGIN_CODE_UPLOAD_FORBIDDEN'],
      },
      {
        id: 'plugin-json-contract',
        heading: {
          zh: '历史 plugin.json 配置格式（仅供读取和导出）',
          en: 'Historical plugin.json Format (Read and Export Only)',
        },
        paragraphs: [
          {
            zh: '在本地电脑任意本地目录创建 plugin.json（支持 Python module:function entrypoint 或任意语言 stdio MCP Server mcp_command），此历史格式仅供导出和兼容性参考；动态调用与新建推广已冻结：',
            en: 'Create a plugin.json in any local folder using either a Python module:func entrypoint or an mcp_command stdio JSON-RPC server, this historical format is for configuration export only; execution and installation promotion are frozen:',
          },
        ],
        codeBlock: {
          label: 'plugin.json (Zero-Cloud Local Plugin Manifest)',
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
          title: { zh: '读取已有本地插件配置（执行已冻结）', en: 'Read installed configuration (execution frozen)' },
          powershell: `interviewbuddy plugin list`,
          posix: `interviewbuddy plugin list`,
        },
        keywords: ['plugin.json', 'entrypoint', 'mcp_command', 'plugin add', 'mcp install', 'cursor', 'claude code'],
      },
      {
        id: 'constant-gateway-kv-cache',
        heading: {
          zh: '恒定单网关工具与 Prefix KV Cache 稳定复用',
          en: 'Constant Tool Gateway & Prefix KV-Cache Stability',
        },
        paragraphs: [
          {
            zh: '如果把用户随时启停的几十个本地工具直接注入顶层 LLM tools 数组，每次变更都会破坏 System+Tools 前缀字节流，导致推理网关 Prefix KV Cache 失效。InterviewBuddy 在顶层保持恒定单网关工具 call_local_plugin 并按需懒披露在线能力描述，兼顾能力扩展与稳定的前缀缓存复用。',
            en: 'Injecting dynamic local tools directly into the top-level LLM tools array invalidates Prefix KV Cache whenever tools toggle. InterviewBuddy keeps a constant top-level gateway tool call_local_plugin and discloses active capabilities lazily to preserve prefix cache reuse.',
          },
        ],
        keywords: ['call_local_plugin', 'describe_capabilities', 'kv cache', 'ab7019bd', 'prefix'],
      },
    ],
  },
  {
    slug: 'selfhost-byok',
    order: '05',
    shortTitle: {
      zh: '开源自托管与 OpenAI BYOK',
      en: 'Self-Hosting & OpenAI BYOK',
    },
    title: {
      zh: '开源离线自托管与 OpenAI 兼容网关 BYOK 配置',
      en: 'Open-Source Self-Hosting & OpenAI-Compatible BYOK Configuration',
    },
    lead: {
      zh: '完整支持个人本地或私有云服务器自托管部署，原生适配任何 OpenAI 兼容 /v1/chat/completions 推理网关与带思维链 (reasoning_content) 的新一代高性价比模型。',
      en: 'Run completely self-hosted on your own machine or VPS with first-class support for any OpenAI-compatible /v1/chat/completions gateway and reasoning models.',
    },
    sections: [
      {
        id: 'selfhost-stack',
        heading: {
          zh: '一键拉起本地自托管服务栈 (interviewbuddy selfhost)',
          en: 'Launch Local Self-Hosted Stack (interviewbuddy selfhost)',
        },
        paragraphs: [
          {
            zh: '无需复杂微服务编排，单台 2C2G Linux 云主机或本机开发环境即可承载 FastAPI 后端、PostgreSQL 数据库与构建后的 web/dist 静态前端（设置 STATIC_DIR=web/dist 后自动为 /、/welcome、/docs/* 与 /login 提供 SPA 托管）。',
            en: 'A single 2C2G Linux VM or local workstation runs FastAPI, PostgreSQL, and web/dist static hosting (set STATIC_DIR=web/dist for zero-config SPA routing across /, /welcome, /docs/*, and /login).',
          },
        ],
        command: {
          id: 'selfhost-up',
          title: { zh: '启动并检查本地自托管实例健康状态', en: 'Start and verify local self-hosted stack' },
          powershell: `interviewbuddy selfhost up; if ($LASTEXITCODE -eq 0) { interviewbuddy selfhost status }`,
          posix: `interviewbuddy selfhost up && interviewbuddy selfhost status`,
        },
        keywords: ['selfhost', 'static_dir', '2c2g', 'postgresql', 'deploy'],
      },
      {
        id: 'byok-openai-gateway',
        heading: {
          zh: '配置 OpenAI 兼容网关 BYOK（系统钥匙串安全托管）',
          en: 'Configure OpenAI-Compatible BYOK via OS Keychain',
        },
        paragraphs: [
          {
            zh: '无论是本地电脑本地深度精读 (interviewbuddy research --deep) 还是工作区云端伴学，均可接入任意兼容 OpenAI /v1/chat/completions 协议的模型网关（如 DeepSeek、GLM、Volcengine Ark、vLLM 或 LiteLLM）。密钥默认写入操作系统原生钥匙串，绝不落盘明文配置文件：',
            en: 'Connect any OpenAI-compatible /v1/chat/completions endpoint (DeepSeek, GLM, Volcengine Ark, vLLM, LiteLLM) for both local deep research and workspace coaching. API keys are stored in your OS keychain, never in plaintext repo files:',
          },
        ],
        command: {
          id: 'byok-set',
          title: { zh: '30 秒交互式配置本机模型（密钥仅存 OS Keychain，不上传云端）', en: '30s interactive local model setup (OS Keychain only)' },
          powershell: `interviewbuddy model setup; if ($LASTEXITCODE -eq 0) { interviewbuddy model list }`,
          posix: `interviewbuddy model setup && interviewbuddy model list`,
        },
        callout: {
          zh: '推理模型 (Reasoning Models) 最佳实践：针对输出包含 reasoning_content 思考链的模型（如 deepseek-v4-flash / glm-5.3-flash），内置适配器已自动保障结构化调用 max_tokens >= 2048 并容错提取最终 JSON，避免思考链耗尽窗口导致正文字段截断。',
          en: 'Reasoning Model Best Practice: For models emitting reasoning_content (e.g. deepseek-v4-flash / glm-5.3-flash), the built-in adapter enforces max_tokens >= 2048 and extracts structured JSON cleanly without reasoning truncation.',
        },
        keywords: ['byok', 'openai', 'chat/completions', 'deepseek-v4-flash', 'glm-5.3-flash', 'max_tokens', '2048', 'reasoning_content'],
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
      const cmd = sec.command ? `${sec.command.powershell} ${sec.command.posix}` : '';
      const code = sec.codeBlock ? sec.codeBlock.code : '';
      const kws = (sec.keywords || []).join(' ');
      const haystack = `${guideTitle} ${pick(guide.title)} ${heading} ${body} ${bullets} ${cmd} ${code} ${kws}`.toLowerCase();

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
