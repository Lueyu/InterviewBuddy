/**
 * Canonical zero-billing, zero-emoji provider presets shared by Settings and Onboarding.
 */

export interface ModelPresetItem {
  id: string;
  label: string;
  recommended?: boolean;
  vision?: boolean;
  native_pdf?: boolean;
  reasoning?: boolean;
}

export interface ProviderPresetItem {
  id: string;
  name: string;
  nameEn: string;
  provider: string;
  baseUrl: string;
  defaultModel: string;
  keyPlaceholder: string;
  docsUrl: string;
  region: "cn" | "global" | "local";
  recommended?: boolean;
  custom?: boolean;
  guideStepsZh: [string, string, string];
  guideStepsEn: [string, string, string];
  models: ModelPresetItem[];
}

export const MODEL_PROVIDER_PRESETS: readonly ProviderPresetItem[] = [
  {
    id: "deepseek",
    name: "DeepSeek",
    nameEn: "DeepSeek",
    provider: "deepseek",
    baseUrl: "https://api.deepseek.com/v1",
    defaultModel: "deepseek-chat",
    keyPlaceholder: "sk-...",
    docsUrl: "https://platform.deepseek.com/api_keys",
    region: "cn",
    recommended: true,
    guideStepsZh: [
      "点右侧链接登录 DeepSeek 开放平台",
      "在「API keys」点击创建并复制密钥",
      "粘贴到下方，点「测试连接并启用」",
    ],
    guideStepsEn: [
      "Open DeepSeek Platform using the link",
      "Create and copy a new API key",
      "Paste below and click Test & Enable",
    ],
    models: [
      { id: "deepseek-chat", label: "DeepSeek Chat (V3)", recommended: true },
      { id: "deepseek-reasoner", label: "DeepSeek Reasoner (R1)", reasoning: true },
    ],
  },
  {
    id: "qwen",
    name: "通义千问",
    nameEn: "Qwen (DashScope)",
    provider: "qwen",
    baseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    defaultModel: "qwen-plus",
    keyPlaceholder: "sk-...",
    docsUrl: "https://bailian.console.aliyun.com/",
    region: "cn",
    guideStepsZh: [
      "登录阿里云百炼控制台",
      "在右上角「API-KEY 管理」新建并复制",
      "粘贴到下方，点「测试连接并启用」",
    ],
    guideStepsEn: [
      "Sign in to Alibaba Cloud Bailian Console",
      "Create and copy a DashScope API key",
      "Paste below and click Test & Enable",
    ],
    models: [
      { id: "qwen-plus", label: "Qwen Plus", recommended: true },
      { id: "qwen-turbo", label: "Qwen Turbo" },
      { id: "qwen-max", label: "Qwen Max" },
      { id: "qwq-plus", label: "QwQ Plus", reasoning: true },
    ],
  },
  {
    id: "zhipu",
    name: "智谱 GLM",
    nameEn: "Zhipu GLM",
    provider: "zhipu",
    baseUrl: "https://open.bigmodel.cn/api/paas/v4",
    defaultModel: "glm-4.5-air",
    keyPlaceholder: "id.secret",
    docsUrl: "https://open.bigmodel.cn/usercenter/apikeys",
    region: "cn",
    guideStepsZh: [
      "打开智谱开放平台控制台",
      "在「API 密钥」页复制已有或新建 Key",
      "粘贴到下方，点「测试连接并启用」",
    ],
    guideStepsEn: [
      "Open Zhipu BigModel Console",
      "Copy an API key from API Keys",
      "Paste below and click Test & Enable",
    ],
    models: [
      { id: "glm-4.5-air", label: "GLM-4.5 Air", recommended: true },
      { id: "glm-4.5", label: "GLM-4.5" },
      { id: "glm-4-flash", label: "GLM-4 Flash" },
    ],
  },
  {
    id: "siliconflow",
    name: "硅基流动",
    nameEn: "SiliconFlow",
    provider: "siliconflow",
    baseUrl: "https://api.siliconflow.cn/v1",
    defaultModel: "deepseek-ai/DeepSeek-V3",
    keyPlaceholder: "sk-...",
    docsUrl: "https://cloud.siliconflow.cn/account/ak",
    region: "cn",
    guideStepsZh: [
      "打开硅基流动控制台并登录",
      "在「API 密钥」新建并复制密钥",
      "粘贴到下方，点「测试连接并启用」",
    ],
    guideStepsEn: [
      "Sign in to SiliconFlow Cloud",
      "Create a new API key",
      "Paste below and click Test & Enable",
    ],
    models: [
      { id: "deepseek-ai/DeepSeek-V3", label: "DeepSeek-V3", recommended: true },
      { id: "deepseek-ai/DeepSeek-R1", label: "DeepSeek-R1", reasoning: true },
      { id: "Qwen/Qwen2.5-72B-Instruct", label: "Qwen 2.5 72B" },
    ],
  },
  {
    id: "kimi",
    name: "Kimi",
    nameEn: "Kimi (Moonshot)",
    provider: "kimi",
    baseUrl: "https://api.moonshot.cn/v1",
    defaultModel: "kimi-k2-0905-preview",
    keyPlaceholder: "sk-...",
    docsUrl: "https://platform.moonshot.cn/console/api-keys",
    region: "cn",
    guideStepsZh: [
      "打开 Moonshot 开放平台控制台",
      "在「API Key 管理」新建并复制密钥",
      "粘贴到下方，点「测试连接并启用」",
    ],
    guideStepsEn: [
      "Open Moonshot Platform Console",
      "Create and copy an API key",
      "Paste below and click Test & Enable",
    ],
    models: [
      { id: "kimi-k2-0905-preview", label: "Kimi K2", recommended: true },
      { id: "kimi-k2.5", label: "Kimi K2.5", vision: true, reasoning: true },
      { id: "moonshot-v1-auto", label: "Moonshot v1 Auto" },
    ],
  },
  {
    id: "openai",
    name: "OpenAI",
    nameEn: "OpenAI",
    provider: "openai",
    baseUrl: "https://api.openai.com/v1",
    defaultModel: "gpt-4.1-mini",
    keyPlaceholder: "sk-proj-...",
    docsUrl: "https://platform.openai.com/api-keys",
    region: "global",
    guideStepsZh: [
      "国内云端访问海外接口建议改走「本机守护进程」",
      "或使用自定义兼容中转地址",
      "在 OpenAI Platform 创建 Key 后粘贴",
    ],
    guideStepsEn: [
      "Open OpenAI Platform API keys page",
      "Create and copy a secret key",
      "Paste below or run via local daemon",
    ],
    models: [
      { id: "gpt-4.1-mini", label: "GPT-4.1 mini", recommended: true, vision: true, native_pdf: true },
      { id: "gpt-4.1", label: "GPT-4.1", vision: true, native_pdf: true },
      { id: "gpt-4o-mini", label: "GPT-4o mini", vision: true },
      { id: "gpt-5-mini", label: "GPT-5 mini", vision: true, native_pdf: true, reasoning: true },
    ],
  },
  {
    id: "anthropic",
    name: "Anthropic",
    nameEn: "Anthropic (Claude)",
    provider: "anthropic",
    baseUrl: "https://api.anthropic.com/v1",
    defaultModel: "claude-sonnet-4-6",
    keyPlaceholder: "sk-ant-...",
    docsUrl: "https://console.anthropic.com/settings/keys",
    region: "global",
    guideStepsZh: [
      "国内云端访问海外接口建议改走「本机守护进程」",
      "在 Anthropic Console 创建 API Key",
      "粘贴后点击「测试连接并启用」",
    ],
    guideStepsEn: [
      "Open Anthropic Console API keys",
      "Create and copy a Claude API key",
      "Paste below or run via local daemon",
    ],
    models: [
      { id: "claude-sonnet-4-6", label: "Claude Sonnet 4.6", recommended: true, vision: true, native_pdf: true, reasoning: true },
      { id: "claude-haiku-4-5", label: "Claude Haiku 4.5", vision: true, native_pdf: true },
      { id: "claude-opus-4-6", label: "Claude Opus 4.6", vision: true, native_pdf: true, reasoning: true },
    ],
  },
  {
    id: "gemini",
    name: "Gemini",
    nameEn: "Google Gemini",
    provider: "gemini",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
    defaultModel: "gemini-2.5-flash",
    keyPlaceholder: "AIza...",
    docsUrl: "https://aistudio.google.com/apikey",
    region: "global",
    guideStepsZh: [
      "国内云端访问海外接口建议改走「本机守护进程」",
      "在 Google AI Studio 创建 API Key",
      "粘贴后点击「测试连接并启用」",
    ],
    guideStepsEn: [
      "Open Google AI Studio API Keys",
      "Create a Gemini API key",
      "Paste below or run via local daemon",
    ],
    models: [
      { id: "gemini-2.5-flash", label: "Gemini 2.5 Flash", recommended: true, vision: true, native_pdf: true },
      { id: "gemini-2.5-pro", label: "Gemini 2.5 Pro", vision: true, native_pdf: true, reasoning: true },
    ],
  },
  {
    id: "openrouter",
    name: "OpenRouter",
    nameEn: "OpenRouter",
    provider: "openrouter",
    baseUrl: "https://openrouter.ai/api/v1",
    defaultModel: "anthropic/claude-sonnet-4",
    keyPlaceholder: "sk-or-...",
    docsUrl: "https://openrouter.ai/keys",
    region: "global",
    guideStepsZh: [
      "在 OpenRouter 控制台创建 API Key",
      "若云端直连超时，可切到「本机守护进程」走本机代理",
      "选择或输入任意 OpenRouter 模型 ID",
    ],
    guideStepsEn: [
      "Open OpenRouter Keys dashboard",
      "Create and copy an API key",
      "Pick or enter any OpenRouter model ID",
    ],
    models: [
      { id: "anthropic/claude-sonnet-4", label: "Claude Sonnet 4", recommended: true, vision: true, reasoning: true },
      { id: "openai/gpt-4.1-mini", label: "GPT-4.1 mini", vision: true },
      { id: "deepseek/deepseek-chat-v3-0324", label: "DeepSeek V3" },
    ],
  },
  {
    id: "custom",
    name: "自定义兼容接口",
    nameEn: "Custom Compatible",
    provider: "custom",
    baseUrl: "",
    defaultModel: "",
    keyPlaceholder: "sk-...",
    docsUrl: "",
    region: "cn",
    custom: true,
    guideStepsZh: [
      "填写任何 OpenAI 兼容网关地址（以 /v1 结尾）",
      "粘贴你的 API Key 与模型名称",
      "点「测试连接并启用」，仅保存在本机",
    ],
    guideStepsEn: [
      "Enter any OpenAI-compatible Base URL",
      "Paste API key and exact model ID",
      "Click Test & Enable (stored locally only)",
    ],
    models: [],
  },
];

export const TTS_PROVIDER_PRESETS = [
  {
    id: "minimax",
    name: "MiniMax Speech 2.6",
    baseUrl: "https://api.minimaxi.com/v1/t2a_v2",
    model: "speech-2.6-hd",
    voice: "male-qn-jingying",
    voiceSecondary: "female-shaonv",
    docsUrl: "https://platform.minimaxi.com/user-center/basic-information/interface-key",
  },
  {
    id: "openai",
    name: "OpenAI TTS",
    baseUrl: "https://api.openai.com/v1/audio/speech",
    model: "gpt-4o-mini-tts",
    voice: "alloy",
    voiceSecondary: "nova",
    docsUrl: "https://platform.openai.com/api-keys",
  },
  {
    id: "siliconflow",
    name: "硅基流动 CosyVoice2",
    baseUrl: "https://api.siliconflow.cn/v1/audio/speech",
    model: "FunAudioLLM/CosyVoice2-0.5B",
    voice: "FunAudioLLM/CosyVoice2-0.5B:alex",
    voiceSecondary: "FunAudioLLM/CosyVoice2-0.5B:anna",
    docsUrl: "https://cloud.siliconflow.cn/account/ak",
  },
  {
    id: "custom",
    name: "自定义 TTS",
    baseUrl: "",
    model: "",
    voice: "",
    voiceSecondary: "",
    docsUrl: "",
  },
] as const;

export const ASR_PROVIDER_PRESETS = [
  {
    id: "siliconflow",
    name: "硅基流动 SenseVoice",
    baseUrl: "https://api.siliconflow.cn/v1/audio/transcriptions",
    model: "FunAudioLLM/SenseVoiceSmall",
    docsUrl: "https://cloud.siliconflow.cn/account/ak",
  },
  {
    id: "openai",
    name: "OpenAI Whisper",
    baseUrl: "https://api.openai.com/v1/audio/transcriptions",
    model: "whisper-1",
    docsUrl: "https://platform.openai.com/api-keys",
  },
  {
    id: "custom",
    name: "自定义 ASR",
    baseUrl: "",
    model: "",
    docsUrl: "",
  },
] as const;

export function findPresetById(id: string | null | undefined): ProviderPresetItem {
  const clean = (id || "").trim().toLowerCase();
  return MODEL_PROVIDER_PRESETS.find((p) => p.id === clean || p.provider === clean) ?? MODEL_PROVIDER_PRESETS[0];
}
