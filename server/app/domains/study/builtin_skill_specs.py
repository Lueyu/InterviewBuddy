"""Core built-in skill specs for InterviewBuddy (data catalog imported by `builtin_skills.py`)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SkillParamOption:
    value: str
    label_zh: str
    label_en: str


@dataclass(frozen=True)
class SkillParamSpec:
    key: str
    label_zh: str
    label_en: str
    default: str
    options: tuple[SkillParamOption, ...]


@dataclass(frozen=True)
class BuiltinSkillSpec:
    id: str
    command: str
    icon: str
    title_zh: str
    title_en: str
    description_zh: str
    description_en: str
    default_role: str
    default_action: str
    panel_intent: str | None = None
    featured_empty_state: bool = False
    params: tuple[SkillParamSpec, ...] = ()
    directive_zh: str = ""
    directive_en: str = ""
    pack_id: str | None = None
    category: str = "core"


def _opt(v: str, zh: str, en: str) -> SkillParamOption:
    return SkillParamOption(v, zh, en)


def _param(k: str, zh: str, en: str, default: str, *opts: SkillParamOption) -> SkillParamSpec:
    return SkillParamSpec(k, zh, en, default, opts)


SKILL_SPECS: tuple[BuiltinSkillSpec, ...] = (
    BuiltinSkillSpec(
        "exam", "/exam", "clipboard-check", "AI 实时出卷", "Live AI Exam & Review",
        "围绕能力短板或目标岗位实时组卷，并支持考后逐题失分复盘。",
        "Generate a calibrated timed exam targeting gaps/JD and review missed exam items.",
        "exam", "explain", panel_intent="exam", featured_empty_state=True,
        params=(
            _param("count", "题量", "Questions", "5", _opt("3", "3 题快测", "3 Qs"), _opt("5", "5 题标准", "5 Qs"), _opt("8", "8 题深度", "8 Qs")),
            _param("duration_min", "限时", "Duration", "30", _opt("15", "15m", "15m"), _opt("30", "30m", "30m"), _opt("45", "45m", "45m")),
            _param("focus", "聚焦", "Focus", "weak_spots", _opt("weak_spots", "当前薄弱项", "Weak Spots"), _opt("balanced", "全维度摸底", "Balanced"), _opt("jd", "对齐目标 JD", "Target JD"), _opt("review_missed", "考后失分复盘", "Missed Review")),
        ),
        directive_zh=(
            "[技能激活：/exam AI 实时出卷与考后复盘]\n"
            "你担任主考官：可调用 `query_resources(kind='competency')` 或 `get_resource(kind='exam', ...)` 核实短板与历史冻结卷，"
            "清晰说明题量、限时、覆盖维度与考察意图。交卷前绝不泄题或提供解析要点，也不伪造建卷状态。"
        ),
        directive_en=(
            "[Active Skill: /exam Live AI Exam & Post-Exam Review]\n"
            "Act as an examiner: pull `query_resources(kind='competency')` or `get_resource(kind='exam', ...)` to ground exam scope, "
            "count, timing, and missed-item review. Never leak solutions before submission or claim an exam was stored by chat text."
        ),
    ),
    BuiltinSkillSpec(
        "grill", "/grill", "flame", "极限追问拷打 (Grill & Mock)", "Relentless Grill & Mock",
        "按当前行业 Pack 决策树逐层追问项目、方案或面经，支持 /mock 模拟面试挡位与卡壳可视化复测。",
        "Pack-driven decision-tree deep probing, /mock interview pressure modes, visual rescue, and memory logging.",
        "interviewer", "interview", featured_empty_state=True,
        params=(
            _param("mode", "模式", "Mode", "grill", _opt("grill", "极限拷打", "Grill Probe"), _opt("mock", "模拟面试", "Mock Interview")),
            _param("target", "对象", "Target", "project", _opt("project", "核心项目深挖", "Core Project"), _opt("interview_exp", "面经逐题拷打", "Interview Exp"), _opt("design", "技术方案设计", "System Design"), _opt("answer", "面试作答草稿", "Draft Answer")),
            _param("intensity", "烈度", "Intensity", "deep", _opt("deep", "逐层深挖", "Deep Probe"), _opt("devil", "魔鬼拷打", "Devil's Advocate")),
        ),
        directive_zh=(
            "[技能激活：/grill 极限追问拷打与模拟面试]\n"
            "1. 按当前会话绑定的行业 Pack 决策树逐层追问（每轮 1–2 记尖锐追问），严禁过早说教、严禁放过空洞套话。\n"
            "2. `mode=mock` 时调用 `run_workflow(workflow='mock', ...)` 与 `propose_settings_patch(path='session.interviewer_pressure', ...)` 同步状态与压力挡位；\n"
            "3. 卡壳时先调用 `render_visual` 讲透核心对比（仅本机自托管且已获授权时可用 `code_read_slices`）再当场换角复测；关键盲区通过 `propose_resource_change(kind='memory', op='create', ...)` 沉淀，收尾输出《防守盲区卡 (Defense Blindspot Card)》。"
        ),
        directive_en=(
            "[Active Skill: /grill Decision-Tree Deep Probing & Mock Mode]\n"
            "1. 1-2 Sharp Probes per turn following the active domain pack tree; never lecture prematurely or accept buzzwords.\n"
            "2. In `mode=mock`, drive `run_workflow(workflow='mock', ...)` and `propose_settings_patch(path='session.interviewer_pressure', ...)`.\n"
            "3. On stalls, call `render_visual` FIRST (use `code_read_slices` only if self-hosted and authorized) then retest from a fresh angle; persist high-signal gaps via `propose_resource_change(kind='memory', op='create', ...)`, concluding with a Defense Blindspot Card."
        ),
    ),
    BuiltinSkillSpec(
        "mianjing", "/mianjing", "stethoscope", "面经刷题闭环", "Interview-Exp Loop",
        "面经逐题试答、可视化拆解、换角复测、进度推进与精选真题入库闭环。",
        "Question-by-question interview-exp loop: attempt first, visual breakdown, retest, and selective bank commit.",
        "interviewer", "interview", featured_empty_state=True,
        params=(_param("stage", "环节", "Stage", "loop", _opt("loop", "逐题拷打闭环", "Grill Loop"), _opt("curate", "精选入库", "Curate Bank")),),
        directive_zh=(
            "[技能激活：/mianjing 面经刷题闭环]\n"
            "每次严格聚焦当前 1 道面经题：先邀候选人独立作答 → 卡壳时调 `render_visual` 讲透机制 → 换角复测 → "
            "调用 `run_workflow(workflow='import', action='advance', ...)` 推进进度，高价值真题通过 `propose_resource_change(kind='question', op='propose', ...)` 提交待审。"
        ),
        directive_en=(
            "[Active Skill: /mianjing Interview-Exp Grill Loop]\n"
            "Focus on ONE question at a time: probe attempt -> teach with `render_visual` -> fresh retest -> "
            "`run_workflow(workflow='import', action='advance', ...)` and `propose_resource_change(kind='question', op='propose', ...)`."
        ),
    ),
    BuiltinSkillSpec(
        "review", "/review", "sparkles", "精修、复盘与专项突破", "STAR, Feynman, Postmortem & Drill",
        "统一整合 /star 话术精修、/feynman 费曼反讲、/postmortem 真面复盘与 /drill 弱项突破。",
        "Unified coaching skill covering /star surgery, /feynman reverse-teach, /postmortem audit, and /drill remediation.",
        "coach", "critique", featured_empty_state=False,
        params=(_param("mode", "训练模式", "Mode", "star", _opt("star", "STAR 精修 (/star)", "STAR Surgery"), _opt("feynman", "费曼反讲 (/feynman)", "Feynman Audit"), _opt("postmortem", "真面复盘 (/postmortem)", "Postmortem"), _opt("drill", "弱项突破 (/drill)", "Weakness Drill")),),
        directive_zh=(
            "[技能激活：/review 精修、复盘与专项突破]\n"
            "按 `mode` 执行：\n"
            "- `star`：仅保留真实数据（缺口用 `[待补充]` 占位），输出 30 秒电梯版 + 2 分钟量化 STAR + 预测追问；\n"
            "- `feynman`：角色反转由学员主讲，每轮抓核心断层并只追问 1–2 个问题，收尾输出《费曼清晰度诊断》；\n"
            "- `postmortem`：拆解考察意图、根因、高分改写、入库建议并写 14 天 `WorkingFocus`；\n"
            "- `drill`：按需查 `query_resources(kind='competency')`，给 1 句核心直觉 + 故障反例 + 无剧透边界微测 + 换题验收标准。"
        ),
        directive_en=(
            "[Active Skill: /review STAR, Feynman, Postmortem & Drill]\n"
            "- `star`: zero fabricated metrics; deliver 30s pitch + 2m quantified STAR + follow-up traps;\n"
            "- `feynman`: reverse roles; 1-2 targeted gap probes per turn, ending with Clarity & Rigor diagnosis;\n"
            "- `postmortem`: hidden intent, root cause, stronger rewrite, bank curation, 14-day WorkingFocus;\n"
            "- `drill`: `query_resources(kind='competency')` if needed, 1-line intuition + pitfall contrast + no-spoiler micro-check + transfer criteria."
        ),
    ),
    BuiltinSkillSpec(
        "plan", "/plan", "calendar", "制定备战计划与 JD 校准", "Sprint Planner & JD Calibration",
        "设定冲刺截止日期与每日学习预算，并支持 /jd 目标岗位拆解与能力权重校准。",
        "Set sprint deadlines and daily budgets, or calibrate Target JD and competency domain weights (/jd).",
        "coach", "explain", panel_intent="plan", featured_empty_state=True,
        params=(
            _param("mode", "模式", "Mode", "sprint", _opt("sprint", "每日备战排期", "Sprint Plan"), _opt("jd", "目标岗位 JD 校准", "JD Calibration")),
            _param("horizon_days", "周期", "Horizon", "14", _opt("7", "7 天冲刺", "7d"), _opt("14", "14 天备战", "14d"), _opt("30", "30 天系统", "30d")),
            _param("daily_minutes", "每日时长", "Daily Budget", "90", _opt("45", "45m", "45m"), _opt("90", "90m", "90m"), _opt("120", "120m", "120m")),
        ),
        directive_zh=(
            "[技能激活：/plan 制定备战计划与 JD 校准]\n"
            "1. `mode=sprint`：并发查询 `query_resources(kind='plan_task')`、`get_settings(paths=['benchmark.study_plan_cadence'])` 与 `query_resources(kind='competency')`，随后调用 `propose_settings_patch(path='benchmark.study_plan_cadence', ...)` 与 `propose_resource_change(kind='plan_task', op='create', ...)` 落盘并输出逐日计划；\n"
            "2. `mode=jd`（/jd）：读取 `get_settings(paths=['benchmark.target_jd', 'benchmark.skill_targets'])`，拆解硬性条件/加分项并用 `propose_settings_patch(path='benchmark.target_jd', ...)` 与 `propose_settings_patch(path='benchmark.skill_targets', ...)` 同步权重。"
        ),
        directive_en=(
            "[Active Skill: /plan Sprint Planner & JD Calibration]\n"
            "1. `mode=sprint`: query `plan_task`, `benchmark.study_plan_cadence`, and `competency`, then persist via `propose_settings_patch` + `propose_resource_change`.\n"
            "2. `mode=jd`: inspect `benchmark.target_jd` & `benchmark.skill_targets`, parse/synthesize JD weights, and sync targets."
        ),
    ),
    BuiltinSkillSpec(
        "learn", "/learn", "sparkles", "沉淀经验与规则", "Distill Lessons & Rules",
        "复盘本轮纠偏，去重后按三层落点提炼进 agent.md、自定义技能或长期记忆。",
        "Distill session corrections into agent.md, reusable skills/*.md, or memory via Diff approval.",
        "coach", "explain", panel_intent=None, featured_empty_state=False,
        category="authoring",
        directive_zh=(
            "[技能激活：/learn 会话蒸馏与分层固化]\n"
            "先查询现有 `profile_doc(agent.md)`、`skill` 与 `memory` 去重，再按三层路由提交 Diff 审批：\n"
            "1. 全局短讲解偏好 → `agent.md`（仅改 `## 对内讲解风格`，保 1200 字内且严禁考场标尺放水）；\n"
            "2. 多步骤可复用流程 → 先调 `load_skill('writing-skills')` 再提 `propose_resource_change(kind='skill', ...)`；\n"
            "3. 项目事实或短期聚焦 → `propose_resource_change(kind='memory', ...)`。"
        ),
        directive_en=(
            "[Active Skill: /learn Session Distillation]\n"
            "Inventory existing `profile_doc(agent.md)`, `skill`, and `memory` first, then propose typed Diff changes via `propose_resource_change` "
            "(load `writing-skills` before proposing any new or updated `skills/*.md`)."
        ),
    ),
    BuiltinSkillSpec(
        "writing-skills", "/writing-skills", "book-open", "编写高质量技能", "Author & Refactor Skills",
        "按 TDD 压力基线、CSO 纯触发描述与反合理化规范设计或重构 skills/*.md。",
        "Design or refactor declarative skills/*.md with TDD baseline testing, trigger-only CSO descriptions, and anti-rationalization checks.",
        "coach", "explain", panel_intent=None, featured_empty_state=False,
        category="authoring",
        directive_zh=(
            "[技能激活：/writing-skills 声明式技能编写规范]\n"
            "按 RED（基线失败场景）→ GREEN（最小可执行步骤）→ REFACTOR（反合理化表）设计技能；"
            "YAML `description` 仅写触发条件绝不剧透步骤；先查 `query_resources(kind='skill')` 再调 `propose_resource_change(kind='skill', ...)` 提交审批。"
        ),
        directive_en=(
            "[Active Skill: /writing-skills Declarative Skill Authoring]\n"
            "Follow RED (baseline failure) -> GREEN (minimal actionable skill) -> REFACTOR (anti-rationalization counters). "
            "Keep YAML `description` trigger-only (no workflow summary), check existing skills first, and propose via `propose_resource_change(kind='skill', ...)`."
        ),
    ),
    BuiltinSkillSpec(
        "pack", "/pack", "briefcase", "自定义职业能力包", "Customize Domain Pack",
        "查看、对话定制、测试、导出或重置当前职业包的流派、权重、Rubric、追问树、语音蓝图、热词与精讲模板。",
        "Inspect, customize, dry-run, export, or reset your bound Domain Pack overlay (style, weights, rubrics, grill trees, voice mock, hotwords, templates).",
        "coach", "explain", panel_intent=None, featured_empty_state=False,
        category="authoring",
        params=(
            _param("action", "操作", "Action", "inspect", _opt("inspect", "查看配置", "Inspect"), _opt("edit", "对话定制", "Customize"), _opt("test", "极速试跑", "Dry-Run"), _opt("reset", "恢复默认", "Reset"), _opt("export", "导出补丁", "Export")),
        ),
        directive_zh=(
            "[技能激活：/pack 职业能力包自定义控制台]\n"
            "先调 `get_resource(kind='pack_overlay', id='active')` 读取现状与版本号，按 L0/L1/L2 护栏构造最小稀疏补丁，"
            "通过 `propose_resource_change(kind='pack_overlay', op='patch'|'reset', ...)` 提交 T2 人话 Diff 审批；"
            "涉及新建多步骤自定义技能时联动 `load_skill('writing-skills')`。"
        ),
        directive_en=(
            "[Active Skill: /pack Domain Pack Customization]\n"
            "Call `get_resource(kind='pack_overlay', id='active')` first, enforce L0/L1/L2 guardrails, and submit minimal sparse patches "
            "via `propose_resource_change(kind='pack_overlay', op='patch'|'reset', ...)` for T2 human-readable Diff approval."
        ),
    ),
)

__all__ = [
    "BuiltinSkillSpec",
    "SKILL_SPECS",
    "SkillParamOption",
    "SkillParamSpec",
    "_opt",
    "_param",
]
