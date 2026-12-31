"""InterviewBuddy Core Skills catalog, Pack & Workspace overrides, legacy alias resolution, and directive builder."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from app.ai.harness.registry import get_harness_registry
from app.domains.study.builtin_skill_specs import (
    SKILL_SPECS,
    BuiltinSkillSpec,
    _opt,
    _param,
)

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
    elif entry.name == "case-tutor":
        icon = "graduation-cap"
        params = (
            _param("stage", "精讲模式", "Stage", "full", _opt("full", "五阶段闭环", "Full Loop"), _opt("gap", "缺口靶向推演", "Gap Drill"), _opt("html", "生成交互精讲 HTML", "Author HTML"), _opt("patch", "考后失分补洞", "Exam Patch")),
            _param("focus", "专题范式", "Focus", "metric_card", _opt("metric_card", "行业指标卡", "Metric Card"), _opt("valuation", "财务三表与估值", "Valuation"), _opt("framework", "商业框架精讲", "Frameworks")),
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


def _lookup_workspace_skill(skill_name: str, workspace_id: int | None) -> tuple[Any, str] | None:
    if not workspace_id:
        return None
    try:
        from app.domains.authoring.plugin import _WS_SKILL_CONTENTS, get_workspace_skill_registry

        ws_id = int(workspace_id)
        entry = get_workspace_skill_registry(ws_id).resolve_for_pack(skill_name)
        if entry is None:
            return None
        content = _WS_SKILL_CONTENTS.get((ws_id, entry.name), "")
        return entry, content
    except Exception:
        return None


def _workspace_skill_to_spec(entry: Any, raw_content: str) -> BuiltinSkillSpec:
    cmd = entry.command or f"/{entry.name}"
    body = _strip_frontmatter(raw_content) if raw_content else ""
    return BuiltinSkillSpec(
        id=entry.name,
        command=cmd if cmd.startswith("/") else f"/{cmd}",
        icon="sparkles",
        title_zh=entry.title or entry.name,
        title_en=entry.title or entry.name,
        description_zh=entry.description,
        description_en=(getattr(entry, "description_en", "") or entry.description),
        default_role="coach",
        default_action="explain",
        directive_zh=body,
        directive_en=body,
        pack_id=None,
        category="workspace",
    )


def resolve_skill_alias(
    skill_id: str | None,
    *,
    pack_id: str | None = None,
    pack_skills: Sequence[str] | Mapping[str, Any] | None = None,
    workspace_id: int | None = None,
) -> tuple[str | None, dict[str, str]]:
    """Resolve Workspace authored skill, Core skill, Pack skill, or legacy slash alias into `(target_id, default_params)`."""
    if not skill_id:
        return None, {}
    key = str(skill_id).strip().lower().lstrip("/")
    if not key:
        return None, {}

    ws_hit = _lookup_workspace_skill(key, workspace_id)
    if ws_hit is not None:
        return ws_hit[0].name, {}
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


def get_skill_spec(
    skill_id: str | None,
    *,
    pack_id: str | None = None,
    workspace_id: int | None = None,
) -> BuiltinSkillSpec | None:
    if not skill_id:
        return None
    clean = str(skill_id).strip().lower().lstrip("/")
    ws_hit = _lookup_workspace_skill(clean, workspace_id)
    if ws_hit is not None:
        return _workspace_skill_to_spec(ws_hit[0], ws_hit[1])
    pack_entry = _lookup_pack_skill(clean, pack_id)
    if pack_entry is not None:
        return _pack_skill_to_spec(pack_entry)
    target_id, _ = resolve_skill_alias(clean, pack_id=pack_id, workspace_id=workspace_id)
    if target_id is None:
        return None
    ws_target = _lookup_workspace_skill(target_id, workspace_id)
    if ws_target is not None:
        return _workspace_skill_to_spec(ws_target[0], ws_target[1])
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
    workspace_id: int | None = None,
) -> tuple[list[str], list[str]]:
    """Resolve aliases, deduplicate valid skill IDs, and drop mutually incompatible skills."""
    kept: list[str] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for raw_id in skill_ids:
        target_id, _ = resolve_skill_alias(raw_id, pack_id=pack_id, workspace_id=workspace_id)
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
    workspace_id: int | None = None,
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
        target_id, alias_params = resolve_skill_alias(match.group(1), pack_id=pack_id, workspace_id=workspace_id)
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


def parse_inline_slash_skills(
    question: str,
    *,
    pack_id: str | None = None,
    workspace_id: int | None = None,
) -> tuple[list[str], str]:
    """Extract leading consecutive built-in/pack/workspace `/command` invocations at the start of a message."""
    matched, _params, rest = parse_inline_slash_skills_with_params(
        question, pack_id=pack_id, workspace_id=workspace_id,
    )
    return matched, rest


def resolve_skills_primary_route(
    skill_ids: Sequence[str],
    *,
    pack_id: str | None = None,
    workspace_id: int | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Choose coordinated (role, action, panel_intent) across 1..N compatible co-active skills."""
    compatible_ids, _ = normalize_compatible_skills(skill_ids, pack_id=pack_id, workspace_id=workspace_id)
    specs = [
        spec
        for sid in compatible_ids
        if (spec := get_skill_spec(sid, pack_id=pack_id, workspace_id=workspace_id)) is not None
    ]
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


def load_evolved_skill_directive(
    skill_id: str,
    *,
    pack_id: str | None = None,
    workspace_id: int | None = None,
) -> str | None:
    """Load Workspace-authored, active Pack, or SkillOpt-verified Markdown directive."""
    clean_id = str(skill_id or "").strip().lstrip("/").lower()
    if not clean_id:
        return None
    ws_hit = _lookup_workspace_skill(clean_id, workspace_id)
    if ws_hit is not None and ws_hit[1]:
        return _strip_frontmatter(ws_hit[1]) or None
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
    workspace_id: int | None = None,
) -> str:
    """Build localized system directive for an active skill plus resolved quick-parameter overrides."""
    resolved_id, alias_defaults = resolve_skill_alias(skill_id, pack_id=pack_id, workspace_id=workspace_id)
    spec = get_skill_spec(resolved_id or skill_id, pack_id=pack_id, workspace_id=workspace_id)
    if spec is None:
        return ""
    is_en = str(locale or "").lower().startswith("en")
    evolved = load_evolved_skill_directive(spec.id, pack_id=pack_id, workspace_id=workspace_id)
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
    workspace_id: int | None = None,
) -> str:
    """Compose localized directives for 1..N compatible simultaneously active built-in/pack/workspace skills."""
    ordered, _dropped = normalize_compatible_skills(skill_ids, pack_id=pack_id, workspace_id=workspace_id)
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
            workspace_id=workspace_id,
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
