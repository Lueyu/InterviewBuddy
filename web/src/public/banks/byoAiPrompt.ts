export interface ByoAiIndustryPreset {
  key: string;
  nameZh: string;
  nameEn: string;
  sampleRoleZh: string;
  sampleRoleEn: string;
  sampleTopicsZh: string;
  sampleTopicsEn: string;
  practicalFormat: 'coding' | 'case_proposal';
}

export const BYO_AI_INDUSTRY_PRESETS: ReadonlyArray<ByoAiIndustryPreset> = [
  {
    key: 'product_strategy',
    nameZh: '产品经理 / AI 产品',
    nameEn: 'Product & AI PM',
    sampleRoleZh: '高级 AI 产品经理（3-5 年）',
    sampleRoleEn: 'Senior AI Product Manager',
    sampleTopicsZh: '需求定义与场景落地、评测与幻觉护栏、指标体系与增长、商业化定价',
    sampleTopicsEn: 'Product Discovery, Eval & Guardrails, Metrics & Growth, Pricing & Monetization',
    practicalFormat: 'case_proposal',
  },
  {
    key: 'finance_quant',
    nameZh: '金融投行 / 量化研究',
    nameEn: 'Finance & Quant',
    sampleRoleZh: '投行 IBD / 量化策略研究员',
    sampleRoleEn: 'IBD / Quant Researcher',
    sampleTopicsZh: '财务建模与估值、并购重组案例、概率统计与因子挖掘、风控与回测防过拟合',
    sampleTopicsEn: 'Valuation & Modeling, M&A Case, Probability & Alpha Factors, Risk & Backtest',
    practicalFormat: 'case_proposal',
  },
  {
    key: 'backend_distributed',
    nameZh: '后端与分布式系统',
    nameEn: 'Backend & Distributed Systems',
    sampleRoleZh: '高级后端 / 基础设施工程师',
    sampleRoleEn: 'Senior Backend / Infra Engineer',
    sampleTopicsZh: '高并发缓存与限流、分布式事务与一致性、数据库索引与调优、线上故障排错',
    sampleTopicsEn: 'High-Concurrency Caching, Distributed Consistency, Database Internals, Production Debugging',
    practicalFormat: 'coding',
  },
  {
    key: 'biomed_rd',
    nameZh: '生物医药 / 临床研发',
    nameEn: 'Biomed & Clinical R&D',
    sampleRoleZh: '药物研发 / 临床试验方案经理',
    sampleRoleEn: 'Drug R&D / Clinical Trial Lead',
    sampleTopicsZh: '靶点验证与机制设计、临床试验终点与统计功效、CMC 与合规申报、真实世界数据',
    sampleTopicsEn: 'Target Validation, Clinical Endpoints & Stats, CMC & Regulatory, Real-World Evidence',
    practicalFormat: 'case_proposal',
  },
  {
    key: 'frontend_fullstack',
    nameZh: '前端与全栈工程',
    nameEn: 'Frontend & Full-Stack',
    sampleRoleZh: '资深前端 / 全栈研发工程师',
    sampleRoleEn: 'Staff Frontend / Full-Stack Engineer',
    sampleTopicsZh: '渲染性能与 Core Web Vitals、状态同步与流式交互、浏览器安全、工程化架构',
    sampleTopicsEn: 'Rendering & CWV, Streaming State Sync, Web Security, Frontend Architecture',
    practicalFormat: 'coding',
  },
];

export function buildByoAiBankPrompt({
  industryName,
  industryKey,
  targetRole,
  focusTopics,
  questionCount,
  practicalFormat = 'case_proposal',
  english = false,
}: {
  industryName: string;
  industryKey: string;
  targetRole: string;
  focusTopics: string;
  questionCount: number;
  practicalFormat?: 'coding' | 'case_proposal';
  english?: boolean;
}): string {
  const safeIndustry = industryName.trim() || (english ? 'Custom Industry' : '我的目标行业');
  const safeSlug =
    industryKey
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, '-')
      .replace(/^-+|-+$/g, '') || 'custom-industry';
  const safeRole = targetRole.trim() || (english ? 'Senior Specialist (3-5 yrs)' : '资深岗位（3-5年）');
  const safeTopics = focusTopics.trim() || (english ? 'Core fundamentals, System/Case design, Trade-offs' : '核心基础原理、实战案例拆解、权衡与避坑');
  const count = Math.max(5, Math.min(50, Math.round(questionCount || 15)));

  if (english) {
    return `You are a senior hiring panelist for "${safeIndustry}" (${safeRole}).
Generate a high-signal, interview-ready question bank in strict InterviewBuddy \`ib-bank/v1\` JSON format.

Requirements:
1. Total questions: ${count}, covering these topics: ${safeTopics}.
2. Mix question formats cleanly: ~60% "open", ~20% objective ("mcq" / "multi_choice" / "fill_blank"), ~20% "${practicalFormat}" or "behavioral".
3. Every question MUST include:
   - Crisp real-world prompt (no textbook fluff)
   - Structured \`answer_markdown\` (core intuition, trade-off comparison, follow-up defense)
   - Actionable \`rubric\` scoring criteria (and \`options\` + \`answer_index\` / \`answer_indices\` for objective items)
4. Output ONLY one valid raw JSON object (no introductory prose, no trailing comments, no invented fake company confidential data).

Exact JSON Schema (\`ib-bank/v1\`):
{
  "schema_version": "ib-bank/v1",
  "pack": {
    "slug": "${safeSlug}-bank-${count}",
    "version": "1.0.0",
    "industry_key": "${safeSlug}",
    "industry_name_zh": "${safeIndustry}",
    "industry_name_en": "${safeIndustry}",
    "title_zh": "${safeIndustry} · ${safeRole} 实战题库 (${count} 题)",
    "title_en": "${safeIndustry} · ${safeRole} Interview Bank (${count} Questions)",
    "summary_zh": "围绕 ${safeTopics} 整理的高频实战面试题与评分要点。",
    "license": "CC-BY-NC-SA-4.0",
    "author": "BYO-AI Curated"
  },
  "questions": [
    {
      "short_code": "Q-001",
      "title": "Concrete senior interview question prompt",
      "qtype": "open",
      "topic": "Topic name",
      "difficulty": 4,
      "company": "Industry High-Frequency",
      "tags": ["Tag1", "Tag2"],
      "options": null,
      "answer_index": null,
      "answer_indices": null,
      "rubric": ["Key criterion 1", "Key criterion 2", "Key criterion 3"],
      "answer_markdown": "### Core Mechanism\\n...\\n### Trade-offs & Follow-ups\\n..."
    }
  ]
}`;
  }

  return `你现在是「${safeIndustry}」领域的资深面试官，请为「${safeRole}」生成一套可直接导入 InterviewBuddy 的高质量结构化题库包，严格遵循 \`ib-bank/v1\` JSON 协议。

生成要求：
1. 题目总数：**${count} 题**，重点覆盖方向：${safeTopics}。
2. 题型配比：约 60% 深度问答题（\`open\`），约 20% 客观互动题（\`mcq\` 单选 / \`multi_choice\` 多选 / \`fill_blank\` 填空），约 20% 实战题（\`${practicalFormat}\` 或 \`behavioral\` 行为深挖）。
3. 每道题必须满足：
   - 题干贴近真实社招追问，拒绝空洞概念背诵；
   - \`answer_markdown\` 为结构化精讲（核心直觉 + 原理/框架拆解 + 方案权衡与高频追问反杀）；
   - 提供可落地的 \`rubric\` 评分要点；其中 \`mcq\` 必须带 \`options\` 数组和 0 起始的 \`answer_index\`，\`multi_choice\` 带 \`answer_indices\` 数组，\`fill_blank\` 题干用 \`{{blank_0}}\` 占位并附 \`blanks\` 关键词数组。
4. **输出硬约束**：只输出一个合法的纯 JSON 对象（不要在 JSON 前后写多余解释文字，不要编造涉密内部数据），方便我直接一键粘贴导入 InterviewBuddy。

严格按以下 \`ib-bank/v1\` 结构输出：
{
  "schema_version": "ib-bank/v1",
  "pack": {
    "slug": "${safeSlug}-bank-${count}",
    "version": "1.0.0",
    "industry_key": "${safeSlug}",
    "industry_name_zh": "${safeIndustry}",
    "industry_name_en": "${safeIndustry}",
    "title_zh": "${safeIndustry} · ${safeRole} 实战题库（${count} 题）",
    "summary_zh": "聚焦 ${safeTopics} 的高频社招真题与评分要点。",
    "license": "CC-BY-NC-SA-4.0",
    "author": "AI 辅助共创"
  },
  "questions": [
    {
      "short_code": "Q-001",
      "title": "具体的资深社招核心问答题题干",
      "qtype": "open",
      "topic": "所属能力模块",
      "difficulty": 4,
      "company": "行业高频",
      "tags": ["标签1", "标签2"],
      "options": null,
      "answer_index": null,
      "answer_indices": null,
      "blanks": null,
      "code_snippet": null,
      "rubric": ["得分要点 1（核心机制）", "得分要点 2（量化权衡）", "得分要点 3（边界与风控）"],
      "answer_markdown": "### 一、核心直觉与机制拆解\\n...\\n### 二、方案对比与量化取舍\\n...\\n### 三、高频追问反杀\\n..."
    }
  ]
}`;
}
