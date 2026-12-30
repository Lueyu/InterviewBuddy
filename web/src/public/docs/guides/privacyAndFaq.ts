import type { DocGuide } from '../types';

const statusLabels = {
  active_new: { zh: '正式开放', en: 'Active' },
  historical_readonly: { zh: '历史只读', en: 'Read only' },
  manual_only: { zh: '仅手动确认', en: 'Manual only' },
  frozen: { zh: '已冻结', en: 'Frozen' },
};

export const PRIVACY_AND_FAQ_GUIDES: ReadonlyArray<DocGuide> = [
  {
    slug: 'privacy-and-faq',
    groupId: 'security-faq',
    order: '08',
    tab: { zh: '安全', en: 'Safety' },
    shortTitle: {
      zh: '隐私边界与 FAQ',
      en: 'Privacy, limits & FAQ',
    },
    title: {
      zh: '隐私边界、能力状态与高频排错 FAQ',
      en: 'Privacy boundaries, feature status, and troubleshooting FAQ',
    },
    lead: {
      zh: '清晰交代哪些数据留在本地、哪些能力正式开放或保持冻结，以及配对离线、方向锁定、模型报错的最快恢复步骤。',
      en: 'See exactly what stays on your computer, which features are active or frozen, and how to resolve offline devices, track locks, or model errors.',
    },
    sections: [
      {
        id: 'privacy-blocklist',
        heading: {
          zh: '端侧物理隐私黑名单（硬阻断不上传）',
          en: 'Local privacy blocklist (hard-denied before upload)',
        },
        paragraphs: [
          {
            zh: '无论你将本机策略设为 ask、workspace 还是 global，客户端内置的 privacy_guard 都会在读取前物理拦截以下高危路径与凭据文件，云端服务也绝不会克隆你的私有代码仓。',
            en: 'Regardless of whether your local policy is ask, workspace, or global, the client privacy_guard physically blocks reading sensitive credential paths below. The hosted server also never clones private repositories.',
          },
        ],
        table: {
          headers: [
            { zh: '受保护类别', en: 'Protected category' },
            { zh: '拦截路径与模式示例', en: 'Blocked examples' },
            { zh: '本机处理方式', en: 'Local action' },
          ],
          rows: [
            [
              { zh: '身份与云凭据文件', en: 'Identity & cloud credential paths' },
              { zh: '~/.ssh、~/.aws、~/.aliyun、~/.kube、.netrc、.npmrc、.git-credentials、.credentials', en: '~/.ssh, ~/.aws, ~/.aliyun, ~/.kube, .netrc, .npmrc, .git-credentials, .credentials' },
              { zh: 'CLI 端侧物理拒绝读取，零字节出站（网页文件夹上传另行过滤 credentials.json / service-account.json）', en: 'Denied locally by CLI privacy_guard (browser folder picker additionally filters credentials.json / service-account.json)' },
            ],
            [
              { zh: '环境变量与私钥证书', en: 'Env files & private keys' },
              { zh: '.env、.env.*、*.pem、*.key、*.p12、*.keystore', en: '.env, .env.*, *.pem, *.key, *.p12, *.keystore' },
              { zh: '物理拒绝读取，零字节出站', en: 'Read denied locally, 0 bytes sent' },
            ],
            [
              { zh: '含凭据的仓库配置', en: 'Git config with embedded tokens' },
              { zh: '含明文 Token / 密码链接的 .git/config', en: '.git/config containing credentialed remote URLs' },
              { zh: '物理拒绝读取，零字节出站', en: 'Read denied locally, 0 bytes sent' },
            ],
          ],
        },
        callout: {
          tone: 'note',
          title: { zh: '分享前仍请检查普通文档内容', en: 'Review ordinary documents before sharing' },
          body: {
            zh: '黑名单可拦截常见凭据文件，但普通 Markdown 笔记、截图或代码注释中如果手写了密码或内网地址，仍可能随授权切片发送给你所选的大模型提供方。请只授权可披露目录。',
            en: 'The blocklist catches standard secret files, but secrets pasted inside ordinary Markdown notes or comments could still be sent to your chosen model provider once authorized. Grant only shareable folders.',
          },
        },
        keywords: ['privacy', 'blocklist', 'privacy_guard', '.ssh', '.env', '.pem', 'security'],
      },
      {
        id: 'capability-boundary',
        heading: {
          zh: '现行能力状态与历史冻结边界',
          en: 'Current feature status and frozen boundaries',
        },
        paragraphs: [
          {
            zh: 'InterviewBuddy 以单声明式能力契约统一驱动前端界面、HTTP 接口与 Agent 工具隔离。以下为当前各模块的实际开放状态：',
            en: 'A single declarative capability contract governs UI controls, HTTP endpoints, and Agent tools. Below is the exact current status of each area:',
          },
        ],
        table: {
          headers: [
            { zh: '能力模块', en: 'Capability' },
            { zh: '当前状态', en: 'Status' },
            { zh: '实际可用行为', en: 'What you can do' },
          ],
          rows: [
            [
              { zh: '互联网技术 / AI 工程主线', en: 'AI Engineering track' },
              statusLabels.active_new,
              { zh: '伴学、/repo /sysdesign /tech-tutor、9 支柱题库、代码沙箱、全双工语音、/twin 与本机 CLI 联动。', en: 'Chat, /repo /sysdesign /tech-tutor, 9-pillar bank, coding sandbox, full-duplex voice, /twin, and local CLI.' },
            ],
            [
              { zh: '管理咨询 / 战略 BA 主线', en: 'Management Consulting track' },
              statusLabels.active_new,
              { zh: 'Case 四阶段演练（/case）、PEI 深挖（/pei）、商业方案测评、全双工语音与商业文档脱敏，自动隐藏代码功能。', en: 'Four-stage /case drills, /pei coaching, case-proposal exams, voice practice, and document redaction with code tools hidden.' },
            ],
            [
              { zh: '长期记忆纠错与规则写入', en: 'Memory & rule edits' },
              statusLabels.manual_only,
              { zh: '在 /library/memory 手动编辑/置顶/撤回，或经 /learn Diff 审批写入 agent.md；夜间自动改写保持关闭。', en: 'Edit, pin, or withdraw in /library/memory, or approve /learn Diffs for agent.md; nightly auto-dreaming stays off.' },
            ],
            [
              { zh: '历史工作区记录', en: 'Historical archives' },
              statusLabels.historical_readonly,
              { zh: '保留只读查阅与 JSON 导出，不污染当前绑定的职业方向。', en: 'Read-only access and JSON export without polluting your active track.' },
            ],
            [
              { zh: '自定义行业包、动态插件执行、扩展新配对', en: 'Custom packs, dynamic plugins & extension pairing' },
              statusLabels.frozen,
              { zh: '可只读查看历史配置与导出参考；伴学中不会启动动态插件，外部 MCP 维持只读。', en: 'Inspect legacy configs read-only; dynamic plugins do not execute in chat and MCP stays read-only.' },
            ],
          ],
        },
        codeBlock: {
          label: 'plugin.json (历史只读格式参考 · Legacy Read-Only Reference)',
          code: `{
  "plugin_id": "sqlite-profiler",
  "name": "Local SQLite Query Profiler",
  "version": "0.3.0",
  "entrypoint": "profiler_mod:run_tool",
  "approval_tier": "workspace"
}`,
        },
        keywords: ['active_new', 'historical_readonly', 'manual_only', 'frozen', 'plugin.json', '不会启动动态插件', 'local-plugins'],
      },
      {
        id: 'troubleshooting-faq',
        heading: {
          zh: '高频故障排查 FAQ',
          en: 'Troubleshooting FAQ',
        },
        paragraphs: [
          {
            zh: '涵盖设备离线重连、职业方向绑定锁、无模型降级与自定义接口排错。',
            en: 'Covers offline device recovery, career track locks, keyless fallback, and custom base URL troubleshooting.',
          },
        ],
        faqs: [
          {
            id: 'faq-offline',
            question: {
              zh: '配对电脑显示离线，或者导入仓库时提示设备未连接怎么办？',
              en: 'My paired computer shows offline or repo import says device required — how do I reconnect?',
            },
            answer: {
              zh: '先确认存放代码库的电脑处于开机且可访问外网状态：1）在网页「设置 → 设备」点击「一键唤醒本机」（依赖首次配对自动注册的 interviewbuddy:// 协议）；2）若浏览器拦截唤醒，直接在电脑终端运行下方命令重启后台守护并只读自检隧道。',
              en: 'Make sure the paired computer is awake with internet access: 1) Click Wake This Computer in Settings → Devices (uses the interviewbuddy:// handler registered during pairing); 2) Or run the command below in that computer’s terminal to restart the daemon and verify the tunnel.',
            },
            command: 'interviewbuddy up\ninterviewbuddy agent doctor --readonly',
          },
          {
            id: 'faq-track-lock',
            question: {
              zh: '为什么无法切换职业方向（AI 工程 ↔ 管理咨询）？',
              en: 'Why can I not switch between AI Engineering and Management Consulting on the same account?',
            },
            answer: {
              zh: '为避免代码能力域、商业案例题库与长期记忆混杂失真，完成首次引导或产生任意对话/测评后，账号会自动锁定单一职业方向（接口返回方向绑定锁提示）。同方向内修改目标岗位、职级或关注维度随时放行；若需同时备战另一方向，可在「设置 → 账户」一键注册第二个独立账号。',
              en: 'To keep competency profiles, banks, and long-term memory clean, each account locks to one career track once onboarding completes or your first session/exam is created. Updating target role or level within your bound track is always allowed; to prepare for the other track too, register a separate account from Settings → Account.',
            },
          },
          {
            id: 'faq-no-key',
            question: {
              zh: '还没有配置大模型或语音 Key 时，可以使用哪些功能？',
              en: 'What works before I configure an LLM or voice API key?',
            },
            answer: {
              zh: '未配置 Key 时仍可浏览题库与参考解析、查阅历史报告和已同步资料。触发需要模型推理或语音识别/合成的操作时，界面会明确标示待配置状态并给出跳转 /settings?tab=models（或 &voice=1）的快捷入口，绝不用固定模板假装 AI 评分。',
              en: 'You can still browse the question bank, reference guides, saved materials, and past reports. Actions requiring LLM inference or ASR/TTS clearly surface a setup prompt linking straight to /settings?tab=models (or &voice=1) rather than faking results.',
            },
          },
          {
            id: 'faq-privacy-upload',
            question: {
              zh: '授权本地代码仓库后，整仓源码或 .env 密钥会被上传到云端吗？',
              en: 'Does authorizing a local repository upload my entire codebase or .env secrets to the cloud?',
            },
            answer: {
              zh: '不会。云端服务永不克隆你的私有仓库，也不托管整包代码。Agent 仅在电脑在线且处于授权目录内时，通过出站 WSS 按需读取必要文件骨架或行号切片；.env、~/.ssh、*.pem 等敏感路径由本机黑名单物理阻断，零字节出站。',
              en: 'No. The server never clones or hosts your private repository. While your computer is online, the agent requests only authorized skeletons or line slices over outbound WSS, and .env, ~/.ssh, and *.pem paths are physically denied locally.',
            },
          },
          {
            id: 'faq-grading-pending',
            question: {
              zh: '测评提交后提示评分未完成或待重试，会影响能力画像吗？',
              en: 'My exam report says scoring is incomplete or pending retry — does that hurt my competency profile?',
            },
            answer: {
              zh: '不会。未完成或失败的评分记录不会计入正式能力画像，也不会凭空给 0 分。请先在「设置 → 模型与语音」测试聊天模型连通性，再回到测评报告点击重新评分。',
              en: 'No. Incomplete or failed grading never writes a zero or distorts your competency profile. Verify your model connection in Settings → Models & Voice, then click retry scoring on the report page.',
            },
          },
          {
            id: 'faq-custom-url',
            question: {
              zh: '配置自定义 OpenAI 兼容接口时总报 404 或连接失败怎么排查？',
              en: 'My custom OpenAI-compatible provider returns 404 or fails connection test — what should I check?',
            },
            answer: {
              zh: '最常见原因是地址多拼了后缀：请填写基础地址（例如 https://api.example.com/v1），不要在末尾追加 /chat/completions；同时确认填写的模型 ID 与提供方控制台完全一致，且该模型支持工具调用（Tool Calling）。',
              en: 'Most 404s come from appending /chat/completions to the Base URL. Enter only the base endpoint (keeping /v1 when required by the vendor), verify the exact model ID, and confirm the endpoint supports Tool Calling.',
            },
          },
        ],
        keywords: ['faq', 'troubleshooting', 'offline', '409', 'pack_binding_locked', '404', 'retry', '排错'],
      },
    ],
  },
];
