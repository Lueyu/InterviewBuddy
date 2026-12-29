"""InterviewBuddy 5 Core Skills catalog, Pack overrides, legacy alias resolution, and directive builder."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

from app.ai.harness.registry import get_harness_registry

BUILTIN_SKILLS_SPEC: dict[str, Any] = json.loads(
    Path(__file__).with_name("builtin_skills_v1.json").read_text(encoding="utf-8")
)
ROLE_PRIORITY: dict[str, int] = {
    str(k): int(v) for k, v in (BUILTIN_SKILLS_SPEC.get("role_priority") or {}).items()
}
INCOMPATIBLE_SKILLS: dict[str, frozenset[str]] = {
    str(k): frozenset(str(x) for x in v)
    for k, v in (BUILTIN_SKILLS_SPEC.get("incompatible_skills") or {}).items()
}
LEGACY_SKILL_ALIASES: dict[str, dict[str, Any]] = {
    str(k).lower(): dict(v)
    for k, v in (BUILTIN_SKILLS_SPEC.get("legacy_skill_aliases") or {}).items()
    if isinstance(v, Mapping)
}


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
            "[技能激活：/review 多模态精修与训练]\n"
            "根据 `mode` 执行对应协议（严禁编造指标）：\n"
            "- `star`（/star）：30 秒结论前置电梯版（零占位）+ 2 分钟指标量化 STAR 深度版（缺口标 `[待补充：...]`）+ 预测追问反制；\n"
            "- `feynman`（/feynman）：角色反转由用户主讲，挑 1–2 处逻辑跳跃与反例发问，不抢麦；\n"
            "- `postmortem`（/postmortem）：拆解面试官潜台词、三类根因（概念/表达/量化）与改写，沉淀 14 天 `WorkingFocus` (`propose_resource_change(kind='memory', op='create', ...)`)；\n"
            "- `drill`（/drill）：先调 `query_resources(kind='competency')`（未指定话题时），给出 1 句核心直觉 + 踩坑对比 + 不剧透微测 + 换题复测验收标准。"
        ),
        directive_en=(
            "[Active Skill: /review Multi-Mode Coaching]\n"
            "Follow the active `mode` with zero metric fabrication:\n"
            "- `star`: 30s conclusion-first pitch + 2min metric-backed STAR script (`[TBD metric]` for gaps) + follow-up defense;\n"
            "- `feynman`: reverse-role audit probing 1-2 logical leaps/counterexamples without hijacking;\n"
            "- `postmortem`: hidden intent, root cause, stronger rewrite, and `WorkingFocus` memory write;\n"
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
)

SKILL_SPECS_BY_ID: dict[str, BuiltinSkillSpec] = {spec.id: spec for spec in SKILL_SPECS}
SKILL_SPECS_BY_COMMAND: dict[str, BuiltinSkillSpec] = {
    spec.command.lstrip("/").lower(): spec for spec in SKILL_SPECS
}
_LEADING_SLASH_TOKEN_RE = re.compile(
    str(BUILTIN_SKILLS_SPEC["leading_slash_token_pattern"]),
    re.IGNORECASE,
)


def _pack_skill_to_spec(entry: Any) -> BuiltinSkillSpec:
    cmd = entry.command or f"/{entry.name}"
    role, action, icon, params = "coach", "explain", "sparkles", ()
    if entry.name == "sysdesign":
        action, icon = "diagram", "network"
    elif entry.name == "repo":
        role, action, icon = "resume", "project", "folder-git"
    elif entry.name == "tech-tutor":
        icon = "graduation-cap"
        params = (
            _param("stage", "精读模式", "Stage", "full", _opt("full", "五阶段闭环", "Full Loop"), _opt("gap", "缺口靶向推演", "Gap Drill"), _opt("html", "生成/更新 HTML 讲义", "Author HTML"), _opt("patch", "按考试失分补洞", "Exam Patch")),
            _param("depth", "深度", "Depth", "standard", _opt("standard", "社招架构级", "Senior Arch"), _opt("deep", "压测深挖级", "Deep Stress")),
        )
    elif entry.name in ("case", "pei"):
        role, action, icon = "interviewer", "interview", "briefcase"
    body = entry.path.read_text(encoding="utf-8-sig").strip() if entry.path.is_file() else ""
    return BuiltinSkillSpec(
        id=entry.name,
        command=cmd if cmd.startswith("/") else f"/{cmd}",
        icon=icon,
        title_zh=entry.title or entry.name,
        title_en=entry.title or entry.name,
        description_zh=entry.description,
        description_en=(getattr(entry, "description_en", "") or entry.description),
        default_role=role,
        default_action=action,
        params=params,
        directive_zh=body,
        directive_en=body,
        pack_id=getattr(entry, "pack_id", None),
    )


def _lookup_pack_skill(skill_name: str, pack_id: str | None) -> Any | None:
    if not pack_id:
        return None
    packs_reg = getattr(get_harness_registry(), "packs", None)
    if packs_reg is None:
        return None
    return packs_reg.resolve_skill(skill_name, pack_id=pack_id)


def resolve_skill_alias(
    skill_id: str | None,
    *,
    pack_id: str | None = None,
    pack_skills: Sequence[str] | Mapping[str, Any] | None = None,
) -> tuple[str | None, dict[str, str]]:
    """Resolve Core skill, Pack skill, or legacy slash alias into `(target_id, default_params)`."""
    if not skill_id:
        return None, {}
    key = str(skill_id).strip().lower().lstrip("/")
    if not key:
        return None, {}

    if pack_skills is not None and key in pack_skills:
        return key, {}
    if _lookup_pack_skill(key, pack_id) is not None:
        return key, {}
    if key in SKILL_SPECS_BY_ID:
        return key, {}
    if key in SKILL_SPECS_BY_COMMAND:
        return SKILL_SPECS_BY_COMMAND[key].id, {}

    if key in LEGACY_SKILL_ALIASES:
        cfg = LEGACY_SKILL_ALIASES[key]
        target = str(cfg.get("target") or "").strip().lower()
        fallback = str(cfg.get("fallback") or "").strip().lower()
        params = {str(pk): str(pv) for pk, pv in (cfg.get("params") or {}).items()}
        if target in SKILL_SPECS_BY_ID:
            return target, params
        if (pack_skills is not None and target in pack_skills) or _lookup_pack_skill(target, pack_id) is not None:
            return target, params
        if fallback:
            return fallback, params
    return None, {}


def get_skill_spec(skill_id: str | None, *, pack_id: str | None = None) -> BuiltinSkillSpec | None:
    if not skill_id:
        return None
    clean = str(skill_id).strip().lower().lstrip("/")
    pack_entry = _lookup_pack_skill(clean, pack_id)
    if pack_entry is not None:
        return _pack_skill_to_spec(pack_entry)
    target_id, _ = resolve_skill_alias(clean, pack_id=pack_id)
    if target_id is None:
        return None
    pack_target = _lookup_pack_skill(target_id, pack_id)
    if pack_target is not None:
        return _pack_skill_to_spec(pack_target)
    return SKILL_SPECS_BY_ID.get(target_id) or SKILL_SPECS_BY_COMMAND.get(target_id)


def are_skills_incompatible(skill_a: str, skill_b: str) -> bool:
    if skill_a == skill_b:
        return False
    return (
        skill_b in INCOMPATIBLE_SKILLS.get(skill_a, frozenset())
        or skill_a in INCOMPATIBLE_SKILLS.get(skill_b, frozenset())
    )


def normalize_compatible_skills(
    skill_ids: Sequence[str],
    *,
    pack_id: str | None = None,
) -> tuple[list[str], list[str]]:
    """Resolve aliases, deduplicate valid skill IDs, and drop mutually incompatible skills."""
    kept: list[str] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for raw_id in skill_ids:
        target_id, _ = resolve_skill_alias(raw_id, pack_id=pack_id)
        if target_id is None or target_id in seen:
            continue
        seen.add(target_id)
        if any(are_skills_incompatible(target_id, existing) for existing in kept):
            dropped.append(target_id)
        else:
            kept.append(target_id)
    return kept, dropped


def parse_inline_slash_skills_with_params(
    question: str,
    *,
    pack_id: str | None = None,
) -> tuple[list[str], dict[str, dict[str, str]], str]:
    """Extract leading `/command` invocations, resolving aliases and default mode params."""
    rest = (question or "").strip()
    if not rest or not rest.startswith("/"):
        return [], {}, rest
    matched: list[str] = []
    params_by_id: dict[str, dict[str, str]] = {}
    seen: set[str] = set()
    while rest.startswith("/"):
        match = _LEADING_SLASH_TOKEN_RE.match(rest)
        if match is None:
            break
        target_id, alias_params = resolve_skill_alias(match.group(1), pack_id=pack_id)
        if target_id is None:
            break
        if target_id not in seen:
            seen.add(target_id)
            matched.append(target_id)
        if alias_params:
            merged = dict(params_by_id.get(target_id) or {})
            merged.update(alias_params)
            params_by_id[target_id] = merged
        rest = rest[match.end() :].lstrip()
    return matched, params_by_id, rest


def parse_inline_slash_skills(question: str, *, pack_id: str | None = None) -> tuple[list[str], str]:
    """Extract leading consecutive built-in/pack `/command` invocations at the start of a message."""
    matched, _params, rest = parse_inline_slash_skills_with_params(question, pack_id=pack_id)
    return matched, rest


def resolve_skills_primary_route(
    skill_ids: Sequence[str],
    *,
    pack_id: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Choose coordinated (role, action, panel_intent) across 1..N compatible co-active skills."""
    compatible_ids, _ = normalize_compatible_skills(skill_ids, pack_id=pack_id)
    specs = [spec for sid in compatible_ids if (spec := get_skill_spec(sid, pack_id=pack_id)) is not None]
    if not specs:
        return None, None, None
    best_role_spec = max(specs, key=lambda s: ROLE_PRIORITY.get(s.default_role, 0))
    primary_action = specs[0].default_action
    if best_role_spec.default_role == "interviewer" and primary_action == "explain":
        primary_action = best_role_spec.default_action
    panel_intent = next((s.panel_intent for s in specs if s.panel_intent), None)
    return best_role_spec.default_role, primary_action, panel_intent


def serialize_skill_catalog(locale: str = "zh-CN", *, pack_id: str | None = None) -> list[dict[str, Any]]:
    is_en = str(locale or "").lower().startswith("en")
    by_id: dict[str, BuiltinSkillSpec] = {s.id: s for s in SKILL_SPECS}
    if pack_id:
        packs_reg = getattr(get_harness_registry(), "packs", None)
        if packs_reg is not None:
            for entry in packs_reg.list_skills_for_pack(pack_id):
                by_id[entry.name] = _pack_skill_to_spec(entry)
    return [
        {
            "id": s.id,
            "command": s.command,
            "icon": s.icon,
            "title": s.title_en if is_en else s.title_zh,
            "title_zh": s.title_zh,
            "title_en": s.title_en,
            "description": s.description_en if is_en else s.description_zh,
            "description_zh": s.description_zh,
            "description_en": s.description_en,
            "default_role": s.default_role,
            "default_action": s.default_action,
            "panel_intent": s.panel_intent,
            "featured_empty_state": s.featured_empty_state,
            "pack_id": s.pack_id,
            "params": [
                {
                    "key": p.key,
                    "label": p.label_en if is_en else p.label_zh,
                    "label_zh": p.label_zh,
                    "label_en": p.label_en,
                    "default": p.default,
                    "options": [
                        {"value": o.value, "label": o.label_en if is_en else o.label_zh, "label_zh": o.label_zh, "label_en": o.label_en}
                        for o in p.options
                    ],
                }
                for p in s.params
            ],
        }
        for s in by_id.values()
    ]


_SKILL_DIRECTIVES_DIR = Path(__file__).with_name("skill_directives")
_EVOLVED_DIRECTIVE_CACHE: dict[str, str | None] = {}
_FRONT_MATTER_STRIP_RE = re.compile(r"^---\r?\n[\s\S]*?\r?\n---\r?\n?")


def _strip_frontmatter(text: str) -> str:
    return _FRONT_MATTER_STRIP_RE.sub("", text, count=1).strip()


def load_evolved_skill_directive(skill_id: str, *, pack_id: str | None = None) -> str | None:
    """Load SkillOpt-verified Markdown directive from active Pack or `skill_directives/<skill_id>.md`."""
    clean_id = str(skill_id or "").strip().lstrip("/").lower()
    if not clean_id:
        return None
    pack_entry = _lookup_pack_skill(clean_id, pack_id)
    if pack_entry is not None and pack_entry.path.is_file():
        return _strip_frontmatter(pack_entry.path.read_text(encoding="utf-8-sig")) or None
    if clean_id in _EVOLVED_DIRECTIVE_CACHE:
        return _EVOLVED_DIRECTIVE_CACHE[clean_id]
    path = _SKILL_DIRECTIVES_DIR / f"{clean_id}.md"
    raw = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    text = _strip_frontmatter(raw) if raw else ""
    _EVOLVED_DIRECTIVE_CACHE[clean_id] = text or None
    return _EVOLVED_DIRECTIVE_CACHE[clean_id]


def build_skill_directive(
    skill_id: str,
    skill_params: Mapping[str, Any] | None = None,
    locale: str = "zh-CN",
    *,
    pack_id: str | None = None,
) -> str:
    """Build localized system directive for an active skill plus resolved quick-parameter overrides."""
    resolved_id, alias_defaults = resolve_skill_alias(skill_id, pack_id=pack_id)
    spec = get_skill_spec(resolved_id or skill_id, pack_id=pack_id)
    if spec is None:
        return ""
    is_en = str(locale or "").lower().startswith("en")
    evolved = load_evolved_skill_directive(spec.id, pack_id=pack_id)
    base = evolved if evolved else (spec.directive_en if is_en else spec.directive_zh)
    provided = {**alias_defaults, **(dict(skill_params) if isinstance(skill_params, Mapping) else {})}
    pairs: list[str] = []
    for p in spec.params:
        raw_val = provided.get(p.key)
        valid = {o.value for o in p.options}
        val = str(raw_val).strip() if raw_val is not None and str(raw_val).strip() in valid else p.default
        opt = next((o for o in p.options if o.value == val), None)
        pairs.append(f"{p.label_en if is_en else p.label_zh}={(opt.label_en if is_en else opt.label_zh) if opt else val} ({val})")
    if not pairs:
        return base
    return f"{base}\n{'Active Parameters' if is_en else '当前快捷参数'}: " + ", ".join(pairs)


def build_multi_skill_directive(
    skill_ids: Sequence[str],
    skill_params_map: Mapping[str, Any] | None = None,
    legacy_params: Mapping[str, Any] | None = None,
    locale: str = "zh-CN",
    *,
    pack_id: str | None = None,
) -> str:
    """Compose localized directives for 1..N compatible simultaneously active built-in/pack skills."""
    ordered, _dropped = normalize_compatible_skills(skill_ids, pack_id=pack_id)
    if not ordered:
        return ""
    params_by_id = skill_params_map if isinstance(skill_params_map, Mapping) else {}
    parts: list[str] = []
    for idx, sid in enumerate(ordered):
        per_skill = params_by_id.get(sid)
        if not isinstance(per_skill, Mapping) and idx == 0 and isinstance(legacy_params, Mapping):
            per_skill = legacy_params
        piece = build_skill_directive(
            sid,
            per_skill if isinstance(per_skill, Mapping) else None,
            locale,
            pack_id=pack_id,
        )
        if piece:
            parts.append(piece)
    if len(parts) <= 1:
        return parts[0] if parts else ""
    is_en = str(locale or "").lower().startswith("en")
    if is_en:
        header = f"[Multi-Skill Composition ({len(parts)} compatible skills: 1 primary + {len(parts) - 1} lens modifier(s))]"
        return f"{header}\n\n[Primary Execution Skill]\n{parts[0]}\n\n[Co-Active Lens Modifier(s)]\n" + "\n\n".join(parts[1:])
    header = f"[多技能协同模式（已激活 {len(parts)} 项兼容技能：1 项主执行 + {len(parts) - 1} 项视角修饰）]"
    return f"{header}\n\n[主执行技能 / Primary Execution Skill]\n{parts[0]}\n\n[协同视角修饰 / Co-Active Lens Modifier(s)]\n" + "\n\n".join(parts[1:])


_PRESSURE_INTENT_RE = re.compile(
    r"(?:调整|调节|修改|切换|设置|把).{0,14}(?:面试官)?压力(?:挡位|档位|模式|强度)?|"
    r"(?:调成|切成|设为).{0,6}(?:高压|温和|真实)(?:面试|模式)?|"
    r"(?:adjust|change|set).{0,12}(?:interviewer\s+)?pressure",
    re.IGNORECASE,
)


def match_pressure_control_intent(content: str) -> dict[str, Any] | None:
    """Detect natural-language interviewer pressure adjustment intent without mutating frozen B10 v1.1 spec."""
    text = (content or "").strip()
    if not text or not _PRESSURE_INTENT_RE.search(text):
        return None
    low = text.lower()
    requested_mode = (
        "stress"
        if any(k in low for k in ("高压", "压力大", "严厉", "魔鬼", "stress", "hard"))
        else "gentle"
        if any(k in low for k in ("温和", "轻松", "柔和", "gentle", "easy"))
        else "realistic"
        if any(k in low for k in ("真实", "标准", "正常", "realistic"))
        else None
    )
    return {
        "open_widget": True,
        "requested_mode": requested_mode,
        "rule_id": "v5_pressure_control",
    }
