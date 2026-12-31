import type { CurriculumAuthorRunnerInfo } from "../../api/curriculum";

export const PIPELINE_STAGES: Array<{ key: string; zh: string; en: string }> = [
  { key: "recon", zh: "1. 源码漂移探测与上下文采样", en: "1. Source recon & context sampling" },
  { key: "outline", zh: "2. 融合个人画像与大纲预热", en: "2. Personalized outline warmup" },
  { key: "draft", zh: "3. 并行撰写章节与逐字代码走查", en: "3. Parallel drafting & code walkthroughs" },
  { key: "validate", zh: "4. 教学块语法校验与磁盘行号锚定", en: "4. Teaching-block validation & line anchoring" },
  { key: "persist", zh: "5. 隐私脱敏落库与过时记忆比对", en: "5. Privacy sanitize & stale-memory check" },
];

export const CONSULTING_PIPELINE_STAGES: Array<{ key: string; zh: string; en: string }> = [
  { key: "recon", zh: "1. 商业资料采样与学习画像融合", en: "1. Business context & learner profile sampling" },
  { key: "outline", zh: "2. 规划商业结构骨架与口径清单", en: "2. Structuring commercial outline & metrics" },
  { key: "draft", zh: "3. 撰写精讲正文与交互式商业沙盘", en: "3. Drafting lesson & interactive business calculators" },
  { key: "validate", zh: "4. 公式口径校验与交互门禁核验", en: "4. Formula sanity & interactive sandbox validation" },
  { key: "persist", zh: "5. 入库生成 SRS 抽查卡片", en: "5. Persisting lesson & SRS review cards" },
];

export const CONSULTING_TOPIC_PRESETS: ReadonlyArray<{
  id: string;
  labelZh: string;
  labelEn: string;
  topicZh: string;
  topicEn: string;
  instructionsZh: string;
  instructionsEn: string;
}> = [
  {
    id: "metric-card",
    labelZh: "行业指标卡",
    labelEn: "Industry Metric Card",
    topicZh: "消费零售与连锁餐饮核心行业指标卡（单店 UE / 坪效 / 翻台率 / SSSG）",
    topicEn: "Consumer & Retail Industry Metric Card (Unit Economics / SSSG / Payback)",
    instructionsZh:
      "按行业指标卡范式撰写：给出完整盈利公式树、行业基准区间对比表、带客单价/坪效/外卖占比敏感性滑块的交互单店测算沙盘，以及 30 秒高管金字塔口述骨架。",
    instructionsEn:
      "Author as an industry metric card with full unit economics equations, benchmark ranges, an interactive sensitivity slider calculator, and a 30s Pyramid executive pitch.",
  },
  {
    id: "valuation",
    labelZh: "财务三表与估值",
    labelEn: "Financial Valuation",
    topicZh: "商业尽调（Commercial DD）财务三表勾稽与 Adjusted EBITDA 估值排雷",
    topicEn: "Commercial DD Financial Statements & Adjusted EBITDA Valuation Traps",
    instructionsZh:
      "按财务估值范式撰写：讲透三表勾稽、卖方 Adjusted EBITDA 常见注水项（一次性补贴/关联交易/新店亏损加回），内置交互式 EBITDA 调整开关与 EV/EBITDA 倍数矩阵。",
    instructionsEn:
      "Author as a financial valuation deep-dive covering 3-statement links, Adjusted EBITDA add-back traps, and an interactive EV/EBITDA valuation toggle matrix.",
  },
  {
    id: "framework",
    labelZh: "商业框架精讲",
    labelEn: "Commercial Frameworks",
    topicZh: "MECE 盈利诊断与市场进入框架反模板精讲（适用边界与裁剪实战）",
    topicEn: "Anti-Template MECE Profitability & Market Entry Framework Deep-Dive",
    instructionsZh:
      "按反模板框架范式撰写：对比通用模板失效场景与定制 MECE 假设树，内置可点选分层诊断漏斗、价格/渠道弹性测算微件与 3 列框架适用/失效边界表。",
    instructionsEn:
      "Author as an anti-template framework deep-dive comparing cookie-cutter templates vs tailored MECE issue trees with an interactive diagnostic funnel and failure-boundary table.",
  },
];

export function stageIndexFor(stageName: string | undefined, pct: number): number {
  const s = (stageName || "").toLowerCase();
  if (s.includes("persist") || s.includes("done") || s.includes("complete") || pct >= 95) return 4;
  if (s.includes("valid") || s.includes("repair") || s.includes("reanchor") || pct >= 78) return 3;
  if (s.includes("draft") || s.includes("write") || pct >= 35) return 2;
  if (s.includes("outline") || s.includes("plan") || pct >= 18) return 1;
  return 0;
}

export function humanRunnerCopy(
  runner: CurriculumAuthorRunnerInfo,
  english: boolean,
): { title: string; desc: string; badge: string; badgeTone: "online" | "warn" | "neutral" } {
  switch (runner.runner_type) {
    case "builtin":
      return {
        title: english ? "Built-in Local Author Engine" : "内置本机精讲引擎",
        desc: english
          ? "Reads local repo directly, anchors exact line numbers, keeps source local"
          : "直连本机代码仓 · 逐字锚定源码行号，源码不出本机",
        badge: runner.available
          ? english
            ? "Online"
            : "电脑在线"
          : english
            ? "Offline"
            : "电脑离线",
        badgeTone: runner.available ? "online" : "warn",
      };
    case "cloud_concept":
      return {
        title: english ? "Cloud Knowledge Concept Mode" : "云端知识库模式",
        desc: english
          ? "No private repo needed · drafts from your notes, memories & knowledge base"
          : "不读私有代码 · 基于已有资料与你的学习画像撰写纯概念讲义",
        badge: english ? "Always Ready" : "随时可用",
        badgeTone: "neutral",
      };
    case "mcp_pull":
      return {
        title: english ? "External IDE Collaboration" : "外部 IDE 协作（Antigravity / Cursor）",
        desc: english
          ? "Queues the task for your local IDE agent to claim, draft, and auto-submit"
          : "推送至协作队列，由外部智能体领单撰写并自动回传入库",
        badge: english ? "Auto Submit" : "自动回传",
        badgeTone: "neutral",
      };
    case "task_pack":
      return {
        title: english ? "Export Task Pack & Paste-Back" : "导出任务包与回贴",
        desc: english
          ? "Copy the full context pack to any AI chat, then paste JSON to validate & import"
          : "一键复制完整上下文，任意对话工具生成后粘贴即校验入库",
        badge: english ? "Zero Setup" : "零依赖",
        badgeTone: "neutral",
      };
    default:
      return {
        title: runner.name || runner.runner_id,
        desc: english
          ? "Runs your locally enabled CLI coding agent over secure local bridge"
          : "通过本机已授权命令行工具执行撰写并自动回传校验",
        badge: runner.available
          ? english
            ? "Ready"
            : "本机就绪"
          : english
            ? "Disabled"
            : "需本机启用",
        badgeTone: runner.available ? "online" : "warn",
      };
  }
}

export function getAuthorModalCopy(isConsulting: boolean, english: boolean) {
  const t = (zh: string, en: string) => (english ? en : zh);
  if (isConsulting) {
    return {
      subCompleted: t("商业结构与口径校验通过 · 原个人批注与抽查进度零丢失。", "Business structure verified. Personal notes & SRS intervals preserved."),
      subStreaming: t("正在结合商业资料与个人画像撰写交互沙盘与指标卡。", "Drafting interactive calculators and metric cards from your business profile."),
      subConfigure: t("基于商业资料库与学习画像生成，增量更新绝不覆盖个人笔记与抽查进度。", "Grounded in your business docs and learner memory. Updates preserve notes & SRS."),
      demoDesc: t("体验账号可完整浏览商业精讲与抽查卡；登录后解锁 AI 商业精讲生成与增量更新。", "Demo accounts can browse lessons and SRS cards. Sign in to generate or update business lessons."),
      persItem1: t("目标岗位与商业背景画像（贴合咨询/战略 BA 视角）", "Career profile & target role for consulting/BA framing"),
      persItem2: t("与本主题相关的已确认长期记忆与复盘结论", "Topic-scoped memories and past debrief conclusions"),
      taskPackHtmlPlaceholder: '{\n  "external_key": "retail_ue_card",\n  "title": "消费零售单店 UE 指标卡",\n  "content_format": "html_explorable",\n  "body_html": "<!doctype html><html lang=\\"zh-CN\\">...</html>",\n  "cards": []\n}',
      taskPackMdPlaceholder: '{\n  "external_key": "dd_ebitda_guide",\n  "title": "商业尽调 Adjusted EBITDA 排雷手册",\n  "body_markdown": "## 一、商业痛点 {#pain}\\n...",\n  "cards": []\n}',
      footConfigure: t("支持云端纯概念与离线任务包，绝不上传敏感原文件", "Cloud concept & offline task pack · zero raw file persistence"),
    };
  }
  return {
    subCompleted: t("内容结构校验通过并完成行号锚定 · 原个人批注与抽查进度零丢失。", "Lesson structure verified with line anchors. Personal notes & SRS intervals preserved."),
    subStreaming: t("仅重修漂移章节，实时校验源码锚点与个人学习画像融合。", "Updating drifted sections with grounded source anchoring and your learner profile."),
    subConfigure: t("按你的真实源码与学习画像生成，增量更新绝不覆盖个人笔记与抽查进度。", "Grounded in your codebase and learner memory. Updates never overwrite personal notes or SRS."),
    demoDesc: t("体验账号可完整浏览系统精讲与抽查卡；登录后即可使用 AI 精讲生成、本机源码增量更新与记忆联动。", "Demo accounts can browse lessons and SRS cards. Sign in to generate or incrementally update lessons."),
    persItem1: t("职业背景与目标岗位画像（用你熟悉的架构做类比）", "Career profile & target role for tailored analogies"),
    persItem2: t("与本主题相关的已确认长期记忆（并在发现源码过时时生成待审批建议）", "Topic-scoped memories (proposing updates for review if code drifted)"),
    taskPackHtmlPlaceholder: '{\n  "external_key": "d2_prefix_kv_cache",\n  "title": "Prefix KV-Cache 可探索精讲",\n  "content_format": "html_explorable",\n  "body_html": "<!doctype html><html lang=\\"zh-CN\\">...</html>",\n  "cards": []\n}',
    taskPackMdPlaceholder: '{\n  "external_key": "d2_bounded_react_loop",\n  "title": "第 05 讲 · ReAct 边界循环与上下文预算治理",\n  "body_markdown": "## 1. 核心痛点 {#pain}\\n...",\n  "cards": []\n}',
    footConfigure: t("私有源码默认脱敏，绝不上传原文至云端", "Private source stays local by default"),
  };
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fallback below */
  }
  try {
    const el = document.createElement("textarea");
    el.value = text;
    el.style.position = "fixed";
    el.style.opacity = "0";
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}
