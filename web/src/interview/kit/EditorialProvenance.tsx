import { useState } from "react";
import { Link, useInRouterContext } from "react-router-dom";
import { useLocale } from "../../i18n";

const ENUM_MAP_ZH: Record<string, string> = {
  intern_grad: "实习 / 应届",
  junior_1_3: "社招 1-3 年",
  senior_3_5: "社招 3-5 年",
  lead_mgmt: "团队负责人",
  mid_1_3: "社招 1-3 年",
  junior_0_1: "校招 / 0-1 年",
  campus: "应届校招",
  staff_5_plus: "资深专家 5+ 年",
  principal: "首席架构 8+ 年",
  single_choice: "概念辨析单选",
  multi_choice: "多维权衡多选",
  fill_blank: "关键槽位填空",
  spot_bug: "生产排错辨析",
  open: "结构化深答题",
  code: "核心代码实现",
  coding: "核心代码实现",
  case_proposal: "架构方案推演",
  repository_observation: "代码实证",
  code_ast: "代码实证",
  user_statement: "本人口述",
  ai_agent_engineer: "AI Agent 架构工程师",
  backend_engineer: "后端系统工程师",
  fullstack_engineer: "全栈产品工程师",
  PinnedActive: "重点盯防中",
  active: "生效中",
  resolved: "已纠正",
  read_symbol_slice: "读取源码符号切片",
  fast_search: "毫秒级仓库检索",
  git_forensics: "Git 提交演进溯源",
  deep_research: "本机多代理深度研读",
  call_local_plugin: "调用本机零上云插件",
  hedge_language: "模糊口头禅",
  missing_quant_metrics: "缺少量化实测指标",
  no_top_down_conclusion: "缺少结论先行",
  workspace: "已授权项目内免问",
  ask: "每次询问",
  global: "本机授权目录",
  codekit: "代码分析",
  git: "Git",
  wss: "实时连接",
  heterogeneous_docs: "多格式文档",
  local_llm_proxy: "本机模型代理",
  local_plugins: "本机插件",
  readonly_exec: "只读命令",
  source_disclosure_v1: "仓库授权控制",
};

const ENUM_MAP_EN: Record<string, string> = {
  intern_grad: "Intern / New grad",
  junior_1_3: "Junior (1-3y)",
  senior_3_5: "Senior (3-5y)",
  lead_mgmt: "Team lead",
  mid_1_3: "Mid-Level (1-3y)",
  junior_0_1: "Entry (0-1y)",
  campus: "Campus Grad",
  staff_5_plus: "Staff (5+y)",
  principal: "Principal (8+y)",
  single_choice: "Single Choice",
  multi_choice: "Multi Choice",
  fill_blank: "Fill Blank",
  spot_bug: "Trap Diagnosis",
  open: "Structured Deep Q&A",
  code: "Code Implementation",
  coding: "Code Implementation",
  case_proposal: "Architecture Proposal",
  repository_observation: "Code Proof",
  code_ast: "Code Proof",
  user_statement: "Spoken Statement",
  ai_agent_engineer: "AI Agent Engineer",
  backend_engineer: "Backend Systems Engineer",
  fullstack_engineer: "Full-Stack Engineer",
  PinnedActive: "Active Watch",
  active: "Active",
  resolved: "Resolved",
  read_symbol_slice: "Read Symbol Slice",
  fast_search: "Fast Repo Search",
  git_forensics: "Git Forensics",
  deep_research: "Local DeepResearch",
  call_local_plugin: "Call Local Plugin",
  hedge_language: "Hedge Phrasing",
  missing_quant_metrics: "Missing Quant Metrics",
  no_top_down_conclusion: "Missing Top-Down Lead",
  workspace: "Workspace Auto-Allow",
  codekit: "Code analysis",
  git: "Git",
  wss: "Live connection",
  heterogeneous_docs: "Document parsing",
  local_llm_proxy: "Local model proxy",
  local_plugins: "Local plugins",
  readonly_exec: "Read-only commands",
  source_disclosure_v1: "Repository permissions",
  ask: "Ask Cross-Device",
  global: "Global Authorized",
};

export function humanizeInternalEnum(
  raw: string | null | undefined,
  english = false,
): string {
  const key = (raw ?? "").trim();
  if (!key) return "";
  const table = english ? ENUM_MAP_EN : ENUM_MAP_ZH;
  if (table[key]) return table[key];
  const lower = key.toLowerCase();
  for (const [k, v] of Object.entries(table)) {
    if (k.toLowerCase() === lower) return v;
  }
  if (/^[a-z0-9]+(_[a-z0-9]+)+$/i.test(key)) {
    return key
      .split("_")
      .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
      .join(" ");
  }
  return key;
}

export function sanitizeEvidenceAnchor(
  raw: string | null | undefined,
  english = false,
): { kind: "code" | "oral" | "rubric" | "note"; label: string } {
  const trimmed = (raw ?? "").trim();
  if (!trimmed) {
    return {
      kind: "note",
      label: "",
    };
  }
  if (/^(?:ProjectCard\s*:\s*)?card_[0-9a-z_-]{4,}(?:#[a-z0-9:_-]+)?$/i.test(trimmed)) {
    const frag = trimmed.split("#")[1] || "";
    if (/^weak/i.test(frag)) {
      return {
        kind: "oral",
        label: english ? "Follow-up blind spot to reinforce" : "待补强追问细节",
      };
    }
    if (/^summary/i.test(frag)) {
      return {
        kind: "code",
        label: english ? "Core project architecture summary" : "项目核心架构摘要",
      };
    }
    return {
      kind: "code",
      label: english ? "Project architecture proof" : "项目架构实证",
    };
  }
  if (/^#[a-z0-9:_-]+$/i.test(trimmed)) {
    const frag = trimmed.slice(1);
    if (/^weak/i.test(frag)) {
      return {
        kind: "oral",
        label: english ? "Follow-up blind spot to reinforce" : "待补强追问细节",
      };
    }
    if (/^summary/i.test(frag)) {
      return {
        kind: "code",
        label: english ? "Core project architecture summary" : "项目核心架构摘要",
      };
    }
    return {
      kind: "code",
      label: english ? "Verified project evidence item" : "已核对项目依据",
    };
  }
  if (/^ProjectCard\s*:/i.test(trimmed)) {
    const rest = trimmed.replace(/^ProjectCard\s*:\s*/i, "").trim();
    const isRawHash =
      !rest ||
      /^card_[0-9a-z_-]{5,}$/i.test(rest) ||
      /^[0-9a-f]{10,}$/i.test(rest) ||
      /^\d+$/.test(rest);
    return {
      kind: "code",
      label: isRawHash
        ? english
          ? "Project architecture proof"
          : "项目架构实证"
        : english
          ? `Project proof · ${rest}`
          : `项目实证 · ${rest}`,
    };
  }
  if (/^(?:Memory|user_memory|project_memory)\s*:\s*\d+/i.test(trimmed)) {
    return {
      kind: "oral",
      label: english ? "Recorded spoken memory" : "历史口述记录",
    };
  }
  if (/^Question\s*:\s*\d+/i.test(trimmed)) {
    return {
      kind: "rubric",
      label: english ? "Audited rubric question" : "已核对题库标尺",
    };
  }
  if (/^(?:code_ast|repository_observation)$/i.test(trimmed)) {
    return {
      kind: "code",
      label: english ? "Local AST symbol proof" : "本地仓库符号实证",
    };
  }
  if (/^user_statement$/i.test(trimmed)) {
    return {
      kind: "oral",
      label: english ? "Candidate spoken statement" : "候选人本人口述",
    };
  }
  const kind: "code" | "oral" | "rubric" | "note" =
    /^(?:[A-Za-z0-9_.-]+\/)*[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|go|rs|java|sql)(?::[Ll]?\d+(?:-[Ll]?\d+)?)?$/i.test(
      trimmed,
    )
      ? "code"
      : "oral";
  return {
    kind,
    label: humanizeInlineTokens(trimmed, english),
  };
}

export function humanizeInlineTokens(text: string, english = false): string {
  if (!text) return "";
  let out = text;
  out = out.replace(
    /\b(?:ProjectCard\s*:\s*)?card_[0-9a-z_-]+(?:#[a-z0-9:_-]+)?/gi,
    english ? "Project architecture proof" : "项目架构实证",
  );
  out = out.replace(
    /\bTrack\s*:\s*ai-engineering\b/gi,
    english ? "AI Engineering" : "AI 工程方向",
  );
  out = out.replace(
    /\bpreview_sample_repo\b/gi,
    english ? "Sample Agent Repo" : "示例 Agent 仓库",
  );
  out = out.replace(
    /\bthick_evidence_pack\b/gi,
    english ? "project evidence summary" : "项目证据摘要",
  );
  out = out.replace(
    /\b(?:Memory|user_memory|project_memory)\s*:\s*\d+/gi,
    english ? "Recorded spoken memory" : "历史口述记录",
  );
  const bracketMap: Array<[RegExp, string, string]> = [
    [/\[(?:code_ast|repository_observation)\]/gi, "[代码实证]", "[Code Proof]"],
    [/\[user_statement\]/gi, "[本人口述]", "[Spoken Statement]"],
  ];
  for (const [re, zh, en] of bracketMap) {
    out = out.replace(re, english ? en : zh);
  }
  for (const token of [
    "senior_3_5",
    "mid_1_3",
    "junior_0_1",
    "staff_5_plus",
    "single_choice",
    "repository_observation",
    "code_ast",
    "user_statement",
    "ai_agent_engineer",
    "PinnedActive",
  ]) {
    const label = humanizeInternalEnum(token, english);
    out = out.replace(new RegExp(`\\b${token}\\b`, "g"), label);
  }
  return out;
}

export function ProvenanceBadge({
  source,
  anchor,
  testId,
}: {
  source?: string | null;
  anchor?: string | null;
  testId?: string;
}) {
  const english = useLocale() === "en";
  const norm = (source ?? "").trim().toLowerCase();
  const parsedAnchor = anchor ? sanitizeEvidenceAnchor(anchor, english) : null;
  const isNeutralNote = norm === "note" || norm === "unverified";
  const isCode =
    !isNeutralNote &&
    (norm === "code_ast" ||
      norm === "repository_observation" ||
      norm === "project" ||
      norm === "code" ||
      (norm === "" && parsedAnchor?.kind === "code"));
  const isRubric =
    !isNeutralNote &&
    (norm === "rubric" || norm === "benchmark" || (norm === "" && parsedAnchor?.kind === "rubric"));

  if (isNeutralNote) {
    const noteText = parsedAnchor?.label || (anchor ?? "").trim();
    if (!noteText) return null;
    return (
      <span className="ib-v5-prov-badge is-note" data-testid={testId}>
        <span>{noteText}</span>
      </span>
    );
  }

  const kindClass = isCode ? "is-code" : isRubric ? "is-rubric" : "is-oral";
  const prefix = isCode
    ? english
      ? "[Code Proof]"
      : "[代码实证]"
    : isRubric
      ? english
        ? "[Cloud Rubric]"
        : "[云端题库 Rubric]"
      : english
        ? "[Spoken Statement]"
        : "[本人口述]";

  const cleanAnchor = parsedAnchor ? parsedAnchor.label : "";

  return (
    <span className={`ib-v5-prov-badge ${kindClass}`} data-testid={testId}>
      <span>{prefix}</span>
      {cleanAnchor && cleanAnchor !== prefix ? <span>· {cleanAnchor}</span> : null}
    </span>
  );
}

export function EvidenceDisclosurePill({
  refs,
  factsCount = 0,
  english: englishProp,
  testId = "evidence-disclosure-pill",
}: {
  refs: ReadonlyArray<string>;
  factsCount?: number;
  english?: boolean;
  testId?: string;
}) {
  const ctxLocale = useLocale();
  const english = englishProp ?? ctxLocale === "en";
  const [expanded, setExpanded] = useState(false);

  const sanitized = refs
    .map((item) => sanitizeEvidenceAnchor(item, english))
    .filter((item, idx, arr) => arr.findIndex((x) => x.label === item.label) === idx);

  const totalVerified = Math.max(sanitized.length, factsCount);
  if (totalVerified === 0) return null;

  return (
    <div className="ib-v32-evidence-disclosure">
      <div className="ib-v32-evidence-bar">
        <button
          type="button"
          className="ib-v32-evidence-pill"
          data-testid={testId}
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
        >
          <span>
            {english
              ? `Code & Spoken Basis · ${totalVerified} verified ${expanded ? "▴" : "▾"}`
              : `代码与口述依据 · ${totalVerified} 处已核对 ${expanded ? "▴" : "▾"}`}
          </span>
        </button>
        <span className="ib-v32-evidence-hint">
          {english
            ? "Click to inspect grounded source files & spoken quotes"
            : "点击展开对应源码文件与口述原话"}
        </span>
      </div>
      {expanded && sanitized.length > 0 && (
        <ul className="ib-v32-evidence-drawer" data-testid={`${testId}-list`}>
          {sanitized.map((item, idx) => (
            <li key={`${item.label}-${idx}`} className="ib-v32-evidence-row">
              <span
                className={`ib-v5-prov-badge ${item.kind === "code" ? "is-code" : item.kind === "rubric" ? "is-rubric" : "is-oral"}`}
              >
                {item.kind === "code"
                  ? english
                    ? "[Code Proof]"
                    : "[代码实证]"
                  : item.kind === "rubric"
                    ? english
                      ? "[Rubric]"
                      : "[题库标尺]"
                    : english
                      ? "[Spoken]"
                      : "[本人口述]"}
              </span>
              <span className="ib-v32-evidence-label">{item.label}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function GenerationProvenancePill({
  generationMode,
  degraded,
  modelId,
  tokensUsed,
}: {
  generationMode?: string | null;
  degraded?: boolean | null;
  modelId?: string | null;
  tokensUsed?: number | null;
}) {
  const english = useLocale() === "en";
  const isDegraded = generationMode === "degraded_no_llm" || degraded === true;
  if (isDegraded) {
    return (
      <span className="ib-v5-prov-badge is-oral" data-testid="generation-mode-degraded-pill">
        {english ? "Generation unavailable" : "生成暂不可用"}
      </span>
    );
  }
  if (generationMode === "llm" || modelId) {
    return (
      <span className="ib-v5-prov-badge is-llm" data-testid="generation-mode-llm-pill">
        {english
          ? `Real LLM · ${modelId || "Verified"}${tokensUsed ? ` (${tokensUsed} tok)` : ""}`
          : `真大模型生成 · ${modelId || "已核验"}${tokensUsed ? ` (${tokensUsed} tok)` : ""}`}
      </span>
    );
  }
  return null;
}

export function DegradedNoLlmBanner({
  generationMode,
  degraded,
  degradedReason,
  testId = "degraded-no-llm-banner",
}: {
  generationMode?: string | null;
  degraded?: boolean | null;
  degradedReason?: string | null;
  testId?: string;
}) {
  const english = useLocale() === "en";
  const inRouter = useInRouterContext();
  const isDegraded = generationMode === "degraded_no_llm" || degraded === true;
  if (!isDegraded) return null;

  const needsSetup = degradedReason === "NO_ACTIVE_LLM_CREDENTIALS";
  const reasonNote =
    degradedReason === "LLM_UPSTREAM_UNAVAILABLE"
      ? english
        ? "Configured LLM gateway was temporarily unreachable."
        : "已配置的模型网关暂时不可达或额度受限。"
      : degradedReason === "LLM_INVALID_AUDIT_EVIDENCE"
        ? english ? "Model output did not match the source questions or evidence. No assessment was accepted." : "模型结果与原始问答或引用不一致，本次未采纳审计结论。"
        : degradedReason && degradedReason !== "NO_ACTIVE_LLM_CREDENTIALS"
          ? english ? "Generation was not completed. Source records remain available." : "本次生成未完成，原始记录仍可查看。"
          : english
        ? "Connect a model to generate analyses from your records."
        : "连接模型后才能生成分析。已有资料仍可查看。";

  const linkText = english ? "Model settings →" : "模型设置 →";

  return (
    <aside className="ib-v5-degraded-banner" role="status" data-testid={testId}>
      <div className="ib-v5-degraded-copy">
        <span className="ib-v5-degraded-tag">
          {needsSetup
            ? english ? "No model configured" : "尚未配置模型"
            : english ? "Generation incomplete" : "本次生成未完成"}
        </span>
        <span>{reasonNote}</span>
      </div>
      {inRouter ? (
        <Link
          to="/settings?tab=models"
          className="ib-v5-degraded-link"
          data-testid={`${testId}-byok-link`}
        >
          {linkText}
        </Link>
      ) : (
        <a
          href="/settings?tab=models"
          className="ib-v5-degraded-link"
          data-testid={`${testId}-byok-link`}
        >
          {linkText}
        </a>
      )}
    </aside>
  );
}
