export interface PackSkillParamOption {
  value: string;
  labelZh: string;
  labelEn: string;
}

export interface PackSkillParamSpec {
  key: string;
  labelZh: string;
  labelEn: string;
  defaultValue: string;
  options: readonly PackSkillParamOption[];
}

export const PACK_SKILL_PRESETS: Readonly<
  Record<
    string,
    {
      defaultPromptZh: string;
      defaultPromptEn: string;
      params: readonly PackSkillParamSpec[];
    }
  >
> = {
  "tech-tutor": {
    defaultPromptZh:
      "请启用 /tech-tutor v3 带我按原子切片做架构精读：先核对当前讲义或测验缺口，再用物理直觉与单选型钩子逐个击穿；如判断需要新建、更新或按考试失分补洞可交互 HTML 讲义，直接发起审批提案由我确认。",
    defaultPromptEn:
      "Start a /tech-tutor v3 architecture mastery session: ground in my current lesson/exam gaps, drill first-principles trade-offs one hook at a time, and propose an interactive HTML lesson create/update/patch card for my approval whenever helpful.",
    params: [
      {
        key: "stage",
        labelZh: "精读模式",
        labelEn: "Stage",
        defaultValue: "full",
        options: [
          { value: "full", labelZh: "五阶段闭环", labelEn: "Full Loop" },
          { value: "gap", labelZh: "缺口靶向推演", labelEn: "Gap Drill" },
          { value: "html", labelZh: "生成/更新 HTML 讲义", labelEn: "Author HTML" },
          { value: "patch", labelZh: "按考试失分补洞", labelEn: "Exam Patch" },
        ],
      },
      {
        key: "depth",
        labelZh: "深度",
        labelEn: "Depth",
        defaultValue: "standard",
        options: [
          { value: "standard", labelZh: "社招架构级", labelEn: "Senior Arch" },
          { value: "deep", labelZh: "压测深挖级", labelEn: "Deep Stress" },
        ],
      },
    ],
  },
  "case-tutor": {
    defaultPromptZh:
      "请启用 /case-tutor 带我做商业专题精讲（行业指标卡 / 财务估值 / 商业框架）：先锁 1 个原子切片并闭卷摸底，再逐洞推演；适合沉淀交互复盘页时直接发起云端精讲审批提案。",
    defaultPromptEn:
      "Start a /case-tutor business mastery session (industry metric cards, financial valuation, or commercial frameworks): lock one atomic slice, run a quick pre-test, drill gaps one by one, and propose an interactive cloud HTML lesson when ready.",
    params: [
      {
        key: "stage",
        labelZh: "精讲模式",
        labelEn: "Stage",
        defaultValue: "full",
        options: [
          { value: "full", labelZh: "五阶段闭环", labelEn: "Full Loop" },
          { value: "gap", labelZh: "缺口靶向推演", labelEn: "Gap Drill" },
          { value: "html", labelZh: "生成交互精讲 HTML", labelEn: "Author HTML" },
          { value: "patch", labelZh: "考后失分补洞", labelEn: "Exam Patch" },
        ],
      },
      {
        key: "focus",
        labelZh: "专题范式",
        labelEn: "Focus",
        defaultValue: "metric_card",
        options: [
          { value: "metric_card", labelZh: "行业指标卡", labelEn: "Metric Card" },
          { value: "valuation", labelZh: "财务三表与估值", labelEn: "Valuation" },
          { value: "framework", labelZh: "商业框架精讲", labelEn: "Frameworks" },
        ],
      },
    ],
  },
};
