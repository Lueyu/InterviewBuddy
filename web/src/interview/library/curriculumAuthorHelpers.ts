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
