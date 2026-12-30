import type { DocGuide } from '../types';

export const CORE_LOOP_GUIDES: ReadonlyArray<DocGuide> = [
  {
    slug: 'study-and-skills',
    groupId: 'core-loop',
    order: '03',
    tab: { zh: '伴学', en: 'Study' },
    shortTitle: {
      zh: '伴学、技能与语音',
      en: 'Study, skills & voice',
    },
    title: {
      zh: '伴学对话、斜杠技能与全双工语音',
      en: 'Companion chat, slash skills, and full-duplex voice',
    },
    lead: {
      zh: '在 /chat 输入斜杠命令直接切换专业面试训练协议；按求职方向自动匹配专属技能，切入 /voice 即可免按住实时语音对练。',
      en: 'Type a slash command in /chat to launch structured coaching protocols matched to your career track, or switch into /voice for hands-free full-duplex voice practice.',
    },
    sections: [
      {
        id: 'track-skills',
        heading: {
          zh: '按求职方向查看专属技能',
          en: 'Career-track specialist skills',
        },
        paragraphs: [
          {
            zh: 'AI 工程与管理咨询均为当前正式开放的旗舰方向。切换下方选项卡，查看你所在方向独有的斜杠协议与工作流。',
            en: 'Both AI Engineering and Management Consulting are active flagship tracks. Toggle below to see the specialist slash protocols built for your track.',
          },
        ],
        tracks: [
          {
            id: 'ai-engineering',
            label: { zh: '互联网技术 / AI 工程', en: 'Tech & AI Engineering' },
            summary: {
              zh: '面向 AI Agent、RAG、后端分布式系统与全栈研发，涵盖代码行号实证、系统设计白板与可交互 HTML 架构精讲。',
              en: 'Built for AI Agent, RAG, distributed backend, and full-stack roles with line-level source verification, system design whiteboarding, and explorable HTML lessons.',
            },
            table: {
              headers: [
                { zh: '斜杠命令', en: 'Command' },
                { zh: '适用场景', en: 'When to use' },
                { zh: '核心机制', en: 'What it does' },
              ],
              rows: [
                [
                  { zh: '/repo', en: '/repo' },
                  { zh: '导入本机/GitHub 仓库或项目文档做深度梳理', en: 'Deep-dive a repository or project dossier' },
                  { zh: '按 11 个社招面试维度矩阵核验源码证据，严格区分代码事实与待确认项。', en: 'Audits 11 interview dimensions against real files, separating repository facts from unverified claims.' },
                ],
                [
                  { zh: '/sysdesign', en: '/sysdesign' },
                  { zh: '高并发、分布式或 Agent 系统设计推演', en: 'System design whiteboard drills' },
                  { zh: '四阶段推演：SLA 与需求澄清 → 容量估算 → 核心架构与 Mermaid 拓扑 → 瓶颈压测容灾。', en: 'Four-stage drill: SLA clarification → capacity math → Mermaid topology → bottleneck & failover stress test.' },
                ],
                [
                  { zh: '/tech-tutor', en: '/tech-tutor' },
                  { zh: '彻底学懂陌生架构与技术选型权衡', en: 'Master architecture & trade-offs deeply' },
                  { zh: '闭卷前后测 + 缺口靶向推演；需要时发起审批，为你生成或按考试失分补洞可交互 HTML 讲义。', en: 'Closed-book pre/post tests + gap drills; proposes generating, updating, or exam-patching interactive HTML lessons for your approval.' },
                ],
              ],
            },
            tip: {
              zh: '连接本机电脑后，对话首轮即具备代码只读探查工具；中途新配对设备或新增授权目录无需重开会话即可立即生效。',
              en: 'Once your computer is paired, read-only code inspection tools work immediately—even if you connect your device mid-session.',
            },
          },
          {
            id: 'management-consulting',
            label: { zh: '管理咨询 / 战略 BA', en: 'Management Consulting / Strategy BA' },
            summary: {
              zh: '面向 MBB 咨询与大厂战略 / 商业分析，系统自动隐藏代码仓、CLI 终端与编程 IDE，全程零技术门槛。',
              en: 'Built for MBB consulting and strategy BA prep. Local repositories, CLI commands, and coding IDEs are hidden automatically for zero technical friction.',
            },
            table: {
              headers: [
                { zh: '斜杠命令', en: 'Command' },
                { zh: '适用场景', en: 'When to use' },
                { zh: '核心机制', en: 'What it does' },
              ],
              rows: [
                [
                  { zh: '/case', en: '/case' },
                  { zh: '商业案例模拟、Market Sizing 与图表分析', en: 'Business case & exhibit drills' },
                  { zh: '四阶段案例状态机：问题澄清 → MECE 假设树 → 定量心算与 Exhibit 解读 → 金字塔电梯汇报。', en: 'Four-stage state machine: clarify objective → MECE issue tree → quantitative exhibit math → pyramid synthesis.' },
                ],
                [
                  { zh: '/pei', en: '/pei' },
                  { zh: '领导力、冲突破局与个人经历压力深挖', en: 'PEI behavioral & leadership probes' },
                  { zh: '剥离模糊的“我们”，逐层追问利益相关方阻力、备选方案取舍与个人增量归因。', en: 'Strips vague "we" claims to probe stakeholder pushback, decision trade-offs, and personal causal impact.' },
                ],
              ],
            },
            tip: {
              zh: '在 /exam 组卷时，管理咨询方向默认使用「Case 商业方案（case_proposal）」实操题型，并支持上传商业文档与脱敏材料作为伴学上下文。',
              en: 'In /exam, Management Consulting defaults to structured Case Proposal practical prompts and supports uploading redacted business documents as context.',
            },
          },
        ],
        keywords: ['repo', 'sysdesign', 'tech-tutor', 'case', 'pei', 'ai-engineering', 'management-consulting'],
      },
      {
        id: 'core-slash-skills',
        heading: {
          zh: '通用斜杠命令与分屏精读',
          en: 'Universal slash commands and split-pane study',
        },
        paragraphs: [
          {
            zh: '在 /chat 输入框敲下 / 或点击技能按钮即可选择命令（支持组合参数与 @ 引用资料库文件）。生成长讲义或打开复习笔记时，右侧会自动展开分屏阅读与 Mermaid 图表。',
            en: 'Type / or open the skills picker in /chat to invoke any command, and use @ to attach library materials. Interactive lessons and study notes open cleanly in a side-by-side split pane with Mermaid diagrams.',
          },
        ],
        table: {
          headers: [
            { zh: '命令', en: 'Command' },
            { zh: '定位', en: 'Role' },
            { zh: '常用模式与产出', en: 'Modes & output' },
          ],
          rows: [
            [
              { zh: '/grill', en: '/grill' },
              { zh: '项目深挖与模拟面试', en: 'Deep grill & mock interview' },
              { zh: '支持「极限拷打」与「模拟面试」（兼容旧 /mock），每次 1–2 记尖锐追问，拒绝泛泛而谈。', en: 'Grill Probe or Mock Interview (aliases /mock): 1–2 sharp questions per turn with zero hand-waving.' },
            ],
            [
              { zh: '/exam', en: '/exam' },
              { zh: 'AI 实时限时出卷', en: 'AI live timed exam' },
              { zh: '按当前薄弱项、全维度摸底、目标 JD 或考后失分复盘生成 3/5/8 题试卷。', en: 'Generates 3/5/8-question timed exams targeting weak spots, target JD, or missed review items.' },
            ],
            [
              { zh: '/mianjing', en: '/mianjing' },
              { zh: '面经逐题刷题闭环', en: 'Interview-exp drill loop' },
              { zh: '导入面经后逐题推进：先试答 → 卡壳拆解 → 复测过关 → 精选真题入库。', en: 'Walks imported interview writeups one by one: attempt first, break down blockers, retest, and curate into bank.' },
            ],
            [
              { zh: '/review', en: '/review' },
              { zh: '话术精修与真面复盘', en: 'STAR, Feynman & debrief' },
              { zh: '整合 /star（STAR 精修）、/feynman（费曼反讲）、/postmortem（真面复盘）、/drill（弱项突破）。', en: 'Combines /star, /feynman, /postmortem, and /drill without fabricating metrics.' },
            ],
            [
              { zh: '/plan', en: '/plan' },
              { zh: '备战排期与 JD 校准', en: 'Sprint plan & JD calibration' },
              { zh: '制定 7/14/30 天冲刺计划，或结合目标 JD 校准核心能力权重（兼容 /jd）。', en: 'Builds 7/14/30-day sprint plans or calibrates target JD competency weights (aliases /jd).' },
            ],
            [
              { zh: '/learn', en: '/learn' },
              { zh: '沉淀规则与自定义技能', en: 'Distill rules & custom skills' },
              { zh: '复盘本会话纠偏并去重，经 Diff 审批落盘到 agent.md、skills/*.md 或长期记忆（配合 /writing-skills）。', en: 'Distills session learnings into agent.md, skills/*.md, or memory via Diff approval (paired with /writing-skills).' },
            ],
          ],
        },
        keywords: ['grill', 'exam', 'mianjing', 'review', 'star', 'feynman', 'postmortem', 'plan', 'learn', 'writing-skills', 'slash'],
      },
      {
        id: 'full-duplex-voice',
        heading: {
          zh: '全双工语音伴学（/voice）与语音模拟面',
          en: 'Full-duplex Voice Studio (/voice) & Voice Mock',
        },
        paragraphs: [
          {
            zh: '从 /chat 顶栏进入语音伴学（/voice），或在 /exam 发起语音模拟面试，即可脱离键盘练口述表达。',
            en: 'Launch Voice Companion (/voice) from chat or start a Voice Mock inside /exam to practise spoken delivery without typing.',
          },
        ],
        bullets: [
          {
            zh: '两种收音模式自由切：支持「免按住（VAD 语音活动检测自动收音）」与「点击说」，嘈杂环境下可一键切回手动收音。',
            en: 'Hands-free VAD or Push-to-Talk: toggle seamlessly between automatic voice-activity detection and tap-to-speak in noisy rooms.',
          },
          {
            zh: '流式分句播报 + 开口即打断（Barge-in）：AI 回答按句流式合成播放，想到反驳或追问时直接开口即可打断播报并续聊。',
            en: 'Streaming sentence TTS + natural barge-in: replies stream sentence by sentence, and speaking mid-reply interrupts playback immediately.',
          },
          {
            zh: '无语音 Key 或麦克风降级指引：未配置 ASR/TTS 或浏览器禁麦时，界面会直接给出「去配置语音服务」与「改用打字继续聊」两个恢复按钮，绝不静默卡死。',
            en: 'Graceful degraded recovery: if ASR/TTS or mic permission is missing, the studio offers direct links to voice setup or instant fallback to typing.',
          },
        ],
        callout: {
          tone: 'tip',
          title: { zh: '语音服务 1 分钟就绪', en: 'Enable voice in one minute' },
          body: {
            zh: '打开 /settings?tab=models&voice=1，选择 ASR（推荐硅基流动 Qwen3-ASR 或 OpenAI Whisper）与 TTS（MiniMax Speech 2.8 / CosyVoice2 / OpenAI TTS）并测试通过即可。',
            en: 'Open /settings?tab=models&voice=1, configure an ASR provider (SiliconFlow Qwen3-ASR or OpenAI Whisper) and TTS provider (MiniMax Speech 2.8, CosyVoice2, or OpenAI TTS), and run the test.',
          },
        },
        keywords: ['voice', 'duplex', 'vad', 'barge-in', 'voicecallpod', 'asr', 'tts', '免按住', '插话打断'],
      },
      {
        id: 'four-step-loop',
        heading: {
          zh: '示例：怎样把一道项目题真正讲透',
          en: 'Example: drilling a real project question end to end',
        },
        paragraphs: [
          {
            zh: '例如面试官追问「异步任务重试时如何避免重复写入」，按下面四步练习比背模板有效得多：',
            en: 'Suppose an interviewer asks: "How do you prevent duplicate writes when an async job retries?" Follow these four steps instead of reciting a template:',
          },
        ],
        steps: [
          {
            step: '01',
            title: { zh: '划清职责与触发边界', en: 'Scope your exact module' },
            description: {
              zh: '先说清你参与的具体模块、上下游接口与重试发生在哪一层，不把整个团队的架构混为一谈。',
              en: 'Name the specific service you built, where retries trigger, and why duplicate writes can occur.',
            },
          },
          {
            step: '02',
            title: { zh: '先口述/手写初版解释，不提前偷看答案', en: 'Explain first in your own words' },
            description: {
              zh: '用自己的话讲出幂等键、状态机或唯一约束怎么落地；口述卡壳时也可切回打字补全。',
              en: 'Walk through your idempotency key, state guard, or unique constraint before asking for hints.',
            },
          },
          {
            step: '03',
            title: { zh: '对照实证核验，标出待补证项', en: 'Verify against evidence' },
            description: {
              zh: '连上本机仓库时，Agent 会按源码行号核对实现，清晰区分「代码实证」「本人口述」和「待核实」。',
              en: 'With a paired computer online, the agent checks line-level code and clearly separates repository observations from user statements.',
            },
          },
          {
            step: '04',
            title: { zh: '补洞后换一道新变体题闭卷验证', en: 'Retest on a fresh variant' },
            description: {
              zh: '针对漏讲的并发竞态条件（例如两条写入同时到达），去 /exam 独立作答一道没见过的新题确认真掌握。',
              en: 'After fixing missed edge cases (such as two concurrent writes racing), verify mastery on a fresh unseen question in /exam.',
            },
          },
        ],
        keywords: ['feynman', 'micro-lesson', 'project', 'repository_observation', 'user_statement', 'needs_context'],
      },
    ],
  },
  {
    slug: 'exams-and-dossier',
    groupId: 'core-loop',
    order: '04',
    tab: { zh: '测评', en: 'Exams' },
    shortTitle: {
      zh: '测评、沙箱与档案',
      en: 'Exams, sandbox & dossier',
    },
    title: {
      zh: '严肃测评、代码沙箱与备战档案（/twin）',
      en: 'Serious exams, coding sandboxes, and Prep Dossier (/twin)',
    },
    lead: {
      zh: '练习看反馈，验收看独立新题。把考卷、沙箱运行证据、失分项和项目口述卡串成一条可追溯的能力成长链。',
      en: 'Practice freely, then prove mastery on unseen timed exams. Connect exam rubrics, sandbox runs, missed criteria, and pitch cards in one traceable profile.',
    },
    sections: [
      {
        id: 'exam-modes',
        heading: {
          zh: '在 /exam 组卷与作答',
          en: 'Configure and take exams in /exam',
        },
        paragraphs: [
          {
            zh: '严肃测评支持 5–90 分钟按 5 分钟步进计时，可按薄弱能力域、导入笔记或目标岗位动态出卷，也可从题库精准抽题。',
            en: 'Configure timed assessments from 5 to 90 minutes in 5-minute increments, drawing from your weak spots, study notes, target JD, or curated question bank.',
          },
        ],
        table: {
          headers: [
            { zh: '题型 / 形式', en: 'Format' },
            { zh: '适用方向', en: 'Track' },
            { zh: '考察重点', en: 'What it tests' },
          ],
          rows: [
            [
              { zh: '客观与找茬（单选 / 多选 / 填空 / Spot-Bug）', en: 'Objective & Spot-Bug' },
              { zh: '双方向（找茬限 AI 工程）', en: 'Both (Spot-Bug in AI Eng)' },
              { zh: '快速排查机制误区、边界漏洞与关键口径陷阱。', en: 'Rapidly exposes conceptual traps, edge bugs, and metric inconsistencies.' },
            ],
            [
              { zh: '开放简答与架构推演（Open）', en: 'Open-ended synthesis' },
              { zh: '双方向', en: 'Both tracks' },
              { zh: '按评分维度逐项校验机制推理、权衡深度与量化表达。', en: 'Rubric-graded reasoning, trade-off depth, and structured articulation.' },
            ],
            [
              { zh: '代码与设计实操（Code）', en: 'Code & Design IDE' },
              { zh: 'AI 工程专属', en: 'AI Engineering' },
              { zh: '内置代码编辑器与骨架代码，支持运行测试用例并保存执行证据。', en: 'In-exam code editor with starter skeletons and runnable test verification.' },
            ],
            [
              { zh: '商业案例方案（Case Proposal）', en: 'Case & Proposal' },
              { zh: '管理咨询专属', en: 'Management Consulting' },
              { zh: '围绕商业 Exhibit 做 MECE 拆解、定量测算与结论先行建议。', en: 'Structured MECE breakdown, exhibit math, and pyramid recommendations.' },
            ],
            [
              { zh: '语音模拟面试（Voice Mock）', en: 'Voice Mock Interview' },
              { zh: '双方向', en: 'Both tracks' },
              { zh: '10 / 15 / 25 / 30 / 45 分钟多档真实口述模拟，考后生成逐轮复盘与表达建议。', en: 'Timed spoken interview simulations (10–45 min presets) with full turn-by-turn review.' },
            ],
          ],
        },
        keywords: ['exam', 'timed', 'spot_bug', 'code', 'case_proposal', 'voice mock', 'rubric'],
      },
      {
        id: 'code-sandbox',
        heading: {
          zh: '代码运行环境：浏览器 Pyodide 与本机断网沙箱',
          en: 'Code execution: in-browser Pyodide vs local Edge sandbox',
        },
        paragraphs: [
          {
            zh: 'AI 工程方向的代码题提供两档执行环境，均不在云端 2C2G 服务器直接代跑不可信代码：',
            en: 'AI Engineering coding questions offer two safe execution environments—untrusted user code is never executed directly on the cloud server:',
          },
        ],
        bullets: [
          {
            zh: '浏览器内置 Pyodide（WebAssembly Python）：无需配对电脑，打开桌面或移动端浏览器即可运行标准 Python 题目并查看控制台输出。',
            en: 'In-browser Pyodide (WASM Python): runs Python snippets and test cases directly inside your browser without needing a paired computer.',
          },
          {
            zh: '本机断网 Docker 沙箱（sandbox_run）：配对电脑在线且本机装有 Docker 时，可在隔离断网容器中验证多文件或仓库相关代码，支持热池加速启动。',
            en: 'Local networkless Docker sandbox (sandbox_run): when your paired computer is online with Docker, verifies multi-file or repository-linked code locally using a warm pool.',
          },
        ],
        keywords: ['pyodide', 'wasm', 'sandbox', 'sandbox_run', 'docker', 'ide'],
      },
      {
        id: 'grading-isolation-and-honesty',
        heading: {
          zh: '评分隔离与诚实报告（怎样看懂你的测评报告）',
          en: 'Grading isolation and reading your report honestly',
        },
        paragraphs: [
          {
            zh: '日常伴学用于练习，测评报告严格以你独立提交的原答快照为依据。报告页支持渲染 Markdown 公式与 Mermaid 架构图，并逐条对照题目、你的原答引用和评分说明。',
            en: 'Chat practice never inflates your formal rating. Reports evaluate the frozen answer snapshot you submitted, rendering Markdown/Mermaid review notes alongside exact quotes from your answer.',
          },
          {
            zh: '规则判分与模型评语的依据分开展示。若模型未配置或评分未完成，系统会保留待评分/失败状态并提示重试，绝不用模板分数冒充真实判分；点击失分项可一键带回 /chat 精讲，再安排新题复测验证是否真正通过。',
            en: 'Rule checks and model rubric feedback are shown distinctly. If a model is unconfigured or scoring is incomplete, the report stays pending with retry instructions instead of faking a grade. Jump from any missed criterion into /chat for targeted study, then verify with a fresh retest.',
          },
        ],
        keywords: ['score', 'grading', 'rubric', '未配置或评分未完成', 'retest', 'mermaid', '评语'],
      },
      {
        id: 'prep-dossier-twin',
        heading: {
          zh: '用备战档案（/twin）管理你的面试资产',
          en: 'Manage your interview assets in Prep Dossier (/twin)',
        },
        paragraphs: [
          {
            zh: '备战档案把所有零散练习沉淀成面试前可直接拿来复习的结构化个人面板：',
            en: 'Prep Dossier consolidates scattered practice into structured, pre-interview review panels:',
          },
        ],
        bullets: [
          {
            zh: '1 / 3 / 10 分钟项目口述卡：按面试不同时长快速切换版本，方便面试前 10 分钟快速过一遍核心故事线。',
            en: '1 / 3 / 10-minute pitch cards: switch narrative lengths quickly for rapid pre-interview warmups.',
          },
          {
            zh: 'JD 战情图与能力画像：对比目标岗位 JD 要求与你当前的独立测评证据；缺乏独立作答证据的维度诚实显示「待评估（UNKNOWN）」，不凭猜测打分。',
            en: 'JD Battleground & Competency Profile: maps target JD requirements against independent exam evidence, marking unverified areas honestly as UNKNOWN.',
          },
          {
            zh: '项目卡片证据分级与表达习惯：明确标注哪些结论有源码观察支撑、哪些来自你的口述、哪些仍需补齐量化指标；同时记录高频口头表达习惯，支持手动忽略或重点纠正。',
            en: 'Evidence-tiered Project Cards & delivery habits: separates verified repository observations from verbal statements and missing metrics, and lets you dismiss or drill recurring delivery habits.',
          },
        ],
        keywords: ['twin', 'dossier', 'pitch', 'jd', 'competency', 'unknown', 'habits', 'project card'],
      },
    ],
  },
  {
    slug: 'library-and-podcasts',
    groupId: 'core-loop',
    order: '05',
    tab: { zh: '资料', en: 'Library' },
    shortTitle: {
      zh: '题库、资料与播客',
      en: 'Library, memory & podcasts',
    },
    title: {
      zh: '题库、知识资料、长期记忆与通勤播客（/library）',
      en: 'Question bank, knowledge materials, memory, and commute podcasts (/library)',
    },
    lead: {
      zh: '资料库按「参考资料与课程、题库与错题本、长期记忆、通勤播客」四大支柱组织，自动为伴学对话和出卷提供检索依据。',
      en: 'Library organizes your prep into four pillars—Materials & Curricula, Question Bank & Wrong Book, Long-Term Memory, and Commute Podcasts—grounding every chat and exam.',
    },
    sections: [
      {
        id: 'materials-and-rag',
        heading: {
          zh: '支柱一：参考资料、面经导入与自动 RAG 检索',
          en: 'Pillar 1: Reference materials, interview writeups & automatic RAG',
        },
        paragraphs: [
          {
            zh: '进入 /library/materials 可上传个人简历、技术文档（PDF / Markdown）、商业材料（PPTX）或粘贴目标 JD 与面经。导入后自动切片并入工作区检索底座，在 /chat 提问或组卷时按相关性自动召回并附带来源引用。',
            en: 'Open /library/materials to upload resumes, technical docs (PDF/Markdown), business decks (PPTX), target JDs, or interview writeups. Uploaded content is indexed into your workspace retrieval layer for cited RAG grounding in chat and exams.',
          },
        ],
        keywords: ['materials', 'rag', 'upload', 'pdf', 'pptx', 'jd', 'notes', 'citation'],
      },
      {
        id: 'interactive-curricula',
        heading: {
          zh: '可交互 HTML 架构精讲课程（AI 工程）',
          en: 'Interactive HTML architecture curricula (AI Engineering)',
        },
        paragraphs: [
          {
            zh: '在 /library/materials?tab=curriculum 可集中管理所有可交互 HTML 精讲课，查看掌握进度与到期 SRS 抽查卡片，点击即可在 /chat 右侧分屏精读。',
            en: 'Manage interactive HTML lessons under /library/materials?tab=curriculum, track mastered lessons and due SRS review cards, and launch any lesson in the /chat split-screen reader.',
          },
        ],
        table: {
          headers: [
            { zh: '生成 / 创作方式', en: 'Authoring mode' },
            { zh: '前置条件', en: 'Prerequisites' },
            { zh: '特点', en: 'Best for' },
          ],
          rows: [
            [
              { zh: '内置本机精讲引擎', en: 'Built-in Local Author Engine' },
              { zh: '配对电脑在线 + 已授权仓库', en: 'Paired computer online + authorized repo' },
              { zh: '直接在本机读取源码并锚定精确行号，私有代码不离机。', en: 'Reads local repos directly, anchors exact line numbers, keeps source local.' },
            ],
            [
              { zh: '云端知识库模式', en: 'Cloud Knowledge Concept Mode' },
              { zh: '仅需网页模型（无需本地仓库）', en: 'Web LLM only (no private repo needed)' },
              { zh: '基于你的笔记、记忆与通用技术原理快速起草概念与架构精讲。', en: 'Drafts conceptual & system lessons from your notes, memories, and knowledge base.' },
            ],
            [
              { zh: '本机 CLI 编程代理协作（A2A）', en: 'Local CLI Coding Agent (A2A)' },
              { zh: '本机启用 codex / claude 等白名单 runner', en: 'Enabled local runner (codex / claude / deepseek_harness)' },
              { zh: '通过安全本地桥接调用你常用的命令行代理编写并自校验 HTML 讲义。', en: 'Delegates authoring to your whitelisted local CLI agent with local validation.' },
            ],
          ],
        },
        keywords: ['curriculum', 'html', 'tech-tutor', 'srs', 'codex', 'claude', 'runner', 'a2a'],
      },
      {
        id: 'question-bank-and-wrongbook',
        heading: {
          zh: '支柱二：9 支柱题库、Mermaid 精讲弹窗与错题本',
          en: 'Pillar 2: 9-pillar question bank, Mermaid guides & Wrong Book',
        },
        paragraphs: [
          {
            zh: '进入 /library/questions 可按多标签筛选高频题，点击参考精讲在弹窗中阅读带 Mermaid 架构图的标准解析，或直接跳到关联精讲课。',
            en: 'Filter high-signal questions under /library/questions, open reference guides with rendered Mermaid diagrams in a clean modal, or jump straight into linked lessons.',
          },
        ],
        bullets: [
          {
            zh: 'AI 工程 9 大知识支柱：工程底子、LLM 与 Agent 原理、Harness 与选型、评测体系、线上工程化、场景与取舍、RAG 与记忆、LLM 底层与推理、算法与手撕。',
            en: 'AI Engineering 9-pillar taxonomy: Engineering Foundations, LLM & Agent Principles, Harness & Selection, Evaluation, Production Ops, Scenarios & Trade-offs, RAG & Memory, LLM Internals & Inference, and Algorithms.',
          },
          {
            zh: '错题本与靶向复测（/library/questions?tab=wrong）：自动汇集测评中的失分题，支持一键查看原报告、带入对话精讲或按薄弱项生成独立复测卷。',
            en: 'Wrong Book (/library/questions?tab=wrong): collects missed exam questions with direct links to original reports, chat deep-dives, and fresh retest generation.',
          },
        ],
        keywords: ['questions', 'bank', '9-pillar', 'wrong book', '错题本', 'mermaid', 'taxonomy'],
      },
      {
        id: 'memory-and-podcasts',
        heading: {
          zh: '支柱三与四：人工审计长期记忆 & 通勤播客盲听',
          en: 'Pillars 3 & 4: Auditable Long-Term Memory & Commute Podcasts',
        },
        paragraphs: [
          {
            zh: '系统记住的所有长期事实均透明可控，通勤碎片时间还能把薄弱项与笔记合成音频反复听。',
            en: 'Every stored long-term memory stays transparent and editable, and you can turn weak spots and notes into audio episodes for commutes.',
          },
        ],
        bullets: [
          {
            zh: '长期记忆人工审计（/library/memory）：查看每条记忆的来源与分类，支持置顶核心事实、手动修正措辞或撤回过时结论；夜间自动改写记忆当前保持关闭，杜绝静默篡改。',
            en: 'Long-Term Memory (/library/memory): inspect sources, pin key facts, edit wording, or withdraw stale items manually. Nightly auto-dreaming stays disabled to prevent silent rewrites.',
          },
          {
            zh: '通勤播客与盲听遮罩（/library/podcasts）：基于笔记、错题本或专题生成播客文稿；配置 TTS 后可合成音频并在全局底部播放器收听，配合「盲听遮罩」先听再复述，点击揭晓逐字稿自查。',
            en: 'Commute Podcasts (/library/podcasts): synthesize scripts from notes or wrong questions, generate audio when TTS is configured, and use the blind-listening veil to recite before revealing the transcript.',
          },
        ],
        keywords: ['memory', 'podcasts', '盲听', 'commute', 'tts', 'pin', 'audit'],
      },
    ],
  },
];
