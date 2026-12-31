"""Strategic Merge Patch engine, human diff summary, and unified effective Pack resolver (ai layer)."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from typing import Any

from app.ai.harness.contracts.specs import PackContract
from app.ai.packs.overlay_schema import (
    ALLOWED_UI_CAPABILITY_KEYS,
    OVERLAY_SECTION_KEYS,
    PACK_OVERLAY_EXPECTED_SCHEMA,
    RESTRICTED_CAPABILITIES,
    CompetenciesPatch,
    CurriculumTemplateSpec,
    DeliveryHabitsPatch,
    GrillTreesPatch,
    ListDeltaPatch,
    MasteryRubricPatch,
    PackOverlayPatch,
    PackOverlayValidationError,
    PackRubricPatchItem,
    RubricsPatch,
    TrackPatchSpec,
    VoiceMockBlueprintPatch,
    assess_overlay_relaxation,
    enforce_overlay_guardrails,
    is_overlay_empty,
    validate_pack_overlay,
)
from app.ai.packs.registry import PackRegistry
from app.ai.packs.resolver import resolve_pack_contract
from app.ai.packs.schema import (
    DeliveryHabitsFile,
    LoadedPack,
    PackCompetenciesFile,
    PackMasteryRubric,
    PackRubricSpec,
    PackStarterBankFile,
    PackTrackSpec,
)


def merge_overlay_patches(
    existing: PackOverlayPatch | None,
    incoming: Mapping[str, Any],
    *,
    base: LoadedPack,
    replace: bool = False,
) -> PackOverlayPatch:
    """Strategic merge of an incremental patch dict onto an existing workspace overlay."""
    if replace or existing is None:
        return validate_pack_overlay(base, incoming)
    merged: dict[str, Any] = existing.model_dump(mode="json")
    for key, val in incoming.items():
        if key in ("schema_version", "base_pack_id"):
            merged[key] = val
        elif key == "asr_hotwords_patch" and isinstance(val, Mapping):
            cur = merged.get("asr_hotwords_patch") or {"add": [], "remove": []}
            add_l = [w for w in dict.fromkeys([*(cur.get("add") or []), *(val.get("add") or [])]) if w not in set(val.get("remove") or [])]
            rem_l = [w for w in dict.fromkeys([*(cur.get("remove") or []), *(val.get("remove") or [])]) if w not in set(val.get("add") or [])]
            merged[key] = {"add": add_l, "remove": rem_l}
        elif key == "competencies_patch" and isinstance(val, Mapping):
            cur = merged.get("competencies_patch") or {"weights": {}, "target_levels": {}, "upsert": [], "archive": []}
            by_k = {(d.get("key") or d.get("id")): d for d in (cur.get("upsert") or []) if isinstance(d, dict)}
            for d in val.get("upsert") or []:
                if isinstance(d, Mapping):
                    by_k[d.get("key") or d.get("id")] = dict(d)
            merged[key] = {
                "weights": {**(cur.get("weights") or {}), **(val.get("weights") or {})},
                "target_levels": {**(cur.get("target_levels") or {}), **(val.get("target_levels") or {})},
                "upsert": list(by_k.values()),
                "archive": list(dict.fromkeys([*(cur.get("archive") or []), *(val.get("archive") or [])])),
            }
        elif key == "tracks_patch" and isinstance(val, Mapping):
            cur_t = dict(merged.get("tracks_patch") or {})
            for tid, tspec in val.items():
                cur_t[tid] = {**cur_t[tid], **tspec} if (isinstance(tspec, Mapping) and isinstance(cur_t.get(tid), Mapping)) else tspec
            merged[key] = cur_t
        elif key == "delivery_habits_patch" and isinstance(val, Mapping):
            cur = merged.get("delivery_habits_patch") or {"upsert": [], "disable": []}
            by_id = {h.get("id"): h for h in (cur.get("upsert") or []) if isinstance(h, dict)}
            for h in val.get("upsert") or []:
                if isinstance(h, Mapping):
                    by_id[h.get("id")] = dict(h)
            merged[key] = {
                "upsert": list(by_id.values()),
                "disable": list(dict.fromkeys([*(cur.get("disable") or []), *(val.get("disable") or [])])),
            }
        elif key == "rubrics_patch" and isinstance(val, Mapping):
            cur = merged.get("rubrics_patch") or {"upsert": []}
            by_id = {r.get("id"): r for r in (cur.get("upsert") or []) if isinstance(r, dict)}
            for r in val.get("upsert") or []:
                if isinstance(r, Mapping):
                    by_id[r.get("id")] = {**(by_id.get(r.get("id")) or {}), **dict(r)}
            merged[key] = {"upsert": list(by_id.values())}
        elif key == "mastery_rubric_patch" and isinstance(val, Mapping):
            cur = dict(merged.get("mastery_rubric_patch") or {})
            cur.update({k2: v2 for k2, v2 in val.items() if k2 != "add_dimensions"})
            if "add_dimensions" in val:
                dm = {d["key"]: d for d in (cur.get("add_dimensions") or []) if isinstance(d, dict) and "key" in d}
                for d in val.get("add_dimensions") or []:
                    if isinstance(d, Mapping) and d.get("key"):
                        dm[str(d["key"])] = dict(d)
                cur["add_dimensions"] = list(dm.values())
            merged[key] = cur
        elif key in ("voice_mock_blueprint_patch", "ui_capabilities_patch") and isinstance(val, Mapping):
            merged[key] = {**(merged.get(key) or {}), **dict(val)}
        elif key == "grill_trees_patch" and isinstance(val, Mapping):
            cur = merged.get("grill_trees_patch") or {"upsert": [], "append_probes": {}}
            by_id = {t.get("id"): t for t in (cur.get("upsert") or []) if isinstance(t, dict)}
            for t in val.get("upsert") or []:
                if isinstance(t, Mapping):
                    by_id[t.get("id")] = dict(t)
            ap = deepcopy(cur.get("append_probes") or {})
            for tid, st_map in (val.get("append_probes") or {}).items():
                if isinstance(st_map, Mapping):
                    ap.setdefault(tid, {})
                    for sid, probes in st_map.items():
                        ap[tid][sid] = list(dict.fromkeys([*(ap[tid].get(sid) or []), *(probes or [])]))
            merged[key] = {"upsert": list(by_id.values()), "append_probes": ap}
        elif key == "curriculum_templates" and isinstance(val, list):
            by_id = {t.get("id"): t for t in (merged.get("curriculum_templates") or []) if isinstance(t, dict)}
            for t in val:
                if isinstance(t, Mapping) and t.get("id"):
                    by_id[str(t["id"])] = dict(t)
            merged[key] = list(by_id.values())
        elif key == "starter_bank_additions" and isinstance(val, list):
            by_k = {(q.get("id") or q.get("short_code") or q.get("title")): q for q in (merged.get("starter_bank_additions") or []) if isinstance(q, dict)}
            for q in val:
                if isinstance(q, Mapping):
                    by_k[q.get("id") or q.get("short_code") or q.get("title")] = dict(q)
            merged[key] = list(by_k.values())
        else:
            merged[key] = val
    return validate_pack_overlay(base, merged)


def reset_overlay_sections(
    existing: PackOverlayPatch | None,
    sections: list[str] | None,
    *,
    base: LoadedPack,
) -> PackOverlayPatch | None:
    if existing is None or not sections:
        return None
    bad = [s for s in sections if s not in OVERLAY_SECTION_KEYS]
    if bad:
        raise PackOverlayValidationError(
            "PACK_OVERLAY_UNKNOWN_SECTION",
            f"未知的重置模块：{bad}",
            suggestions=[f"支持按模块重置：{list(OVERLAY_SECTION_KEYS)}，或留空以全部恢复默认。"],
        )
    data = existing.model_dump(mode="json")
    blank = PackOverlayPatch(base_pack_id=base.manifest.id).model_dump(mode="json")
    for sec in sections:
        data[sec] = blank[sec]
    cleaned = validate_pack_overlay(base, data)
    return None if is_overlay_empty(cleaned) else cleaned


def summarize_pack_overlay(base: LoadedPack, overlay: PackOverlayPatch | None) -> list[dict[str, Any]]:
    if overlay is None or is_overlay_empty(overlay):
        return []
    items: list[dict[str, Any]] = []
    if overlay.system_prompt_append_zh.strip() or overlay.system_prompt_append_en.strip():
        items.append({"key": "system_prompt", "label_zh": "面试官风格已追加", "label_en": "Interviewer style appended"})
    if overlay.tools_disable:
        items.append({"key": "tools_disable", "label_zh": f"已裁剪工具 {len(overlay.tools_disable)} 项", "label_en": f"{len(overlay.tools_disable)} tool(s) disabled"})
    if overlay.workflows_disable:
        items.append({"key": "workflows_disable", "label_zh": f"已关闭工作流 {len(overlay.workflows_disable)} 项", "label_en": f"{len(overlay.workflows_disable)} workflow(s) disabled"})
    if overlay.ui_capabilities_patch:
        items.append({"key": "ui_capabilities", "label_zh": f"能力开关 {len(overlay.ui_capabilities_patch)} 项", "label_en": f"{len(overlay.ui_capabilities_patch)} capability toggle(s)"})
    if overlay.tracks_patch:
        items.append({"key": "tracks", "label_zh": f"子轨定制 {len(overlay.tracks_patch)} 项", "label_en": f"{len(overlay.tracks_patch)} track(s) customized"})
    if overlay.competencies_patch:
        cp = overlay.competencies_patch
        cnt = len(cp.weights) + len(cp.target_levels) + len(cp.upsert) + len(cp.archive)
        if cnt:
            items.append({"key": "competencies", "label_zh": f"能力域微调 {cnt} 项", "label_en": f"{cnt} competency tweak(s)"})
    if overlay.rubrics_patch and overlay.rubrics_patch.upsert:
        items.append({"key": "rubrics", "label_zh": f"Rubric 已自定义 ({len(overlay.rubrics_patch.upsert)})", "label_en": f"Rubrics customized ({len(overlay.rubrics_patch.upsert)})"})
    if overlay.mastery_rubric_patch:
        items.append({"key": "mastery_rubric", "label_zh": "精讲过关门槛已微调", "label_en": "Mastery gate tuned"})
    if overlay.grill_trees_patch and (overlay.grill_trees_patch.upsert or overlay.grill_trees_patch.append_probes):
        items.append({"key": "grill_trees", "label_zh": "追问树已扩展", "label_en": "Grill trees extended"})
    if overlay.voice_mock_blueprint_patch:
        items.append({"key": "voice_mock", "label_zh": "语音面蓝图已定制", "label_en": "Voice mock blueprint customized"})
    if overlay.delivery_habits_patch and (overlay.delivery_habits_patch.upsert or overlay.delivery_habits_patch.disable):
        dh = overlay.delivery_habits_patch
        items.append({"key": "delivery_habits", "label_zh": f"表达盯防 +{len(dh.upsert)}/-{len(dh.disable)}", "label_en": f"Delivery habits +{len(dh.upsert)}/-{len(dh.disable)}"})
    if overlay.asr_hotwords_patch and (overlay.asr_hotwords_patch.add or overlay.asr_hotwords_patch.remove):
        hw = overlay.asr_hotwords_patch
        items.append({"key": "asr_hotwords", "label_zh": f"热词 +{len(hw.add)}" + (f"/-{len(hw.remove)}" if hw.remove else ""), "label_en": f"Hotwords +{len(hw.add)}" + (f"/-{len(hw.remove)}" if hw.remove else "")})
    if overlay.project_dimensions_override is not None:
        items.append({"key": "project_dimensions", "label_zh": "项目维度已自定义", "label_en": "Project dimensions customized"})
    if overlay.starter_bank_additions or overlay.starter_bank_disable:
        items.append({"key": "starter_bank", "label_zh": f"种子题 +{len(overlay.starter_bank_additions)}/-{len(overlay.starter_bank_disable)}", "label_en": f"Starter bank +{len(overlay.starter_bank_additions)}/-{len(overlay.starter_bank_disable)}"})
    if overlay.curriculum_templates:
        items.append({"key": "curriculum_templates", "label_zh": f"精讲模板 +{len(overlay.curriculum_templates)}", "label_en": f"Curriculum templates +{len(overlay.curriculum_templates)}"})
    relaxed, _reasons = assess_overlay_relaxation(base, overlay)
    if relaxed:
        items.append({"key": "custom_relaxed_rubric", "label_zh": "自定义宽松口径", "label_en": "Custom Relaxed Rubric", "tone": "warn"})
    return items


def _merge_manifest(base: LoadedPack, overlay: PackOverlayPatch) -> Any:
    mdata = base.manifest.model_dump(mode="python")
    if overlay.tools_disable:
        dis = set(overlay.tools_disable)
        mdata["allowed_tools"] = [t for t in mdata.get("allowed_tools", []) if t not in dis]
    if overlay.workflows_disable:
        dis_wf = set(overlay.workflows_disable)
        mdata["workflows"] = [w for w in mdata.get("workflows", []) if w not in dis_wf]
    if overlay.ui_capabilities_patch:
        caps = dict(mdata.get("ui_capabilities") or {})
        for k, v in overlay.ui_capabilities_patch.items():
            caps[k] = bool(v)
        mdata["ui_capabilities"] = caps
    if overlay.system_prompt_append_zh.strip():
        cur_zh = str(mdata.get("system_prompt_zh") or "").strip()
        mdata["system_prompt_zh"] = f"{cur_zh}\n\n[工作区 /pack 自定义指令]\n{overlay.system_prompt_append_zh.strip()}".strip()
    if overlay.system_prompt_append_en.strip():
        cur_en = str(mdata.get("system_prompt_en") or "").strip()
        mdata["system_prompt_en"] = f"{cur_en}\n\n[Workspace /pack Custom Overlay]\n{overlay.system_prompt_append_en.strip()}".strip()
    if overlay.project_dimensions_override is not None:
        mdata["project_dimensions"] = [str(d).strip() for d in overlay.project_dimensions_override if str(d).strip()]
    if overlay.tracks_patch:
        tracks = [dict(t) for t in mdata.get("tracks") or []]
        by_tid = {t["id"]: t for t in tracks}
        for tid, tp in overlay.tracks_patch.items():
            pd = tp.model_dump(exclude_none=True)
            if tid in by_tid:
                by_tid[tid].update(pd)
            elif pd.get("name_zh") and pd.get("name_en"):
                nt = PackTrackSpec(id=tid, **pd).model_dump(mode="python")
                tracks.append(nt)
                by_tid[tid] = nt
        mdata["tracks"] = tracks
    if overlay.voice_mock_blueprint_patch and mdata.get("twin_coaching"):
        vbp = overlay.voice_mock_blueprint_patch
        tc = dict(mdata["twin_coaching"])
        bp = dict(tc.get("voice_mock_blueprint") or {})
        for fld in ("duration_options_minutes", "default_duration_minutes", "min_questions", "per_question_probe_safety_cap", "safety_max_turns", "calibration_question_count"):
            if (val := getattr(vbp, fld)) is not None:
                bp[fld] = val
        if vbp.agenda_blocks is not None:
            bp["agenda_blocks"] = [b.model_dump(mode="python") for b in vbp.agenda_blocks]
        if bp.get("default_duration_minutes") not in (bp.get("duration_options_minutes") or []):
            bp["duration_options_minutes"] = list(dict.fromkeys([*(bp.get("duration_options_minutes") or []), bp["default_duration_minutes"]]))
        tc["voice_mock_blueprint"] = bp
        if vbp.interviewer_reply_max_chars is not None:
            tc["interviewer_reply_max_chars"] = vbp.interviewer_reply_max_chars
        mdata["twin_coaching"] = tc
    if overlay.mastery_rubric_patch:
        mrp = overlay.mastery_rubric_patch
        cur_mr = dict(mdata.get("mastery_rubric") or {"questions_per_gate": 3, "pass_score": 80, "missing_dimension_score_cap": 60, "required_dimensions": []})
        for fld in ("questions_per_gate", "pass_score", "missing_dimension_score_cap"):
            if (val := getattr(mrp, fld)) is not None:
                cur_mr[fld] = val
        if mrp.add_dimensions:
            dims = list(cur_mr.get("required_dimensions") or [])
            seen = {d.get("key") for d in dims if isinstance(d, dict)}
            for dim in mrp.add_dimensions:
                if dim.key not in seen:
                    dims.append(dim.model_dump(mode="python"))
                    seen.add(dim.key)
            cur_mr["required_dimensions"] = dims
        if cur_mr.get("required_dimensions"):
            mdata["mastery_rubric"] = PackMasteryRubric.model_validate(cur_mr).model_dump(mode="python")
    return base.manifest.__class__.model_validate(mdata)


def apply_pack_overlay(base: LoadedPack, overlay: PackOverlayPatch | None, *, overlay_version: int = 0) -> LoadedPack:
    """Apply a validated sparse overlay onto an immutable official LoadedPack without mutating the base."""
    if overlay is None or is_overlay_empty(overlay):
        return base
    enforce_overlay_guardrails(base, overlay)
    new_manifest = _merge_manifest(base, overlay)

    comp_domains = [d.model_copy(deep=True) for d in base.competencies.domains]
    if overlay.competencies_patch:
        cp = overlay.competencies_patch
        by_k = {(d.key or d.id): d for d in comp_domains}
        for k, w in cp.weights.items():
            if k in by_k:
                by_k[k].weight_pct = w
        for k, lvl in cp.target_levels.items():
            if k in by_k:
                by_k[k].target_level = lvl
        for k in cp.archive:
            if k in by_k:
                setattr(by_k[k], "archived", True)
        for up in cp.upsert:
            uk = up.key or up.id
            copy_d = up.model_copy(deep=True)
            if uk in by_k:
                comp_domains[comp_domains.index(by_k[uk])] = copy_d
            else:
                comp_domains.append(copy_d)
            by_k[uk] = copy_d
    new_competencies = PackCompetenciesFile(version=base.competencies.version, domains=comp_domains)

    rubrics = [r.model_copy(deep=True) for r in base.rubrics]
    if overlay.rubrics_patch and overlay.rubrics_patch.upsert:
        r_by_id = {r.id: r for r in rubrics}
        for item in overlay.rubrics_patch.upsert:
            if item.id in r_by_id:
                cur_r = r_by_id[item.id]
                if item.name_zh:
                    cur_r.name_zh = item.name_zh
                if item.name_en:
                    cur_r.name_en = item.name_en
                if item.weight_overrides and isinstance(cur_r.dimensions, list):
                    for dim in cur_r.dimensions:
                        if isinstance(dim, dict) and (dk := str(dim.get("key") or dim.get("id") or "")) in item.weight_overrides:
                            dim["weight_pct"] = item.weight_overrides[dk]
                if item.add_dimensions:
                    cur_r.dimensions = [*cur_r.dimensions, *item.add_dimensions]
                if item.add_criteria:
                    cur_r.criteria = [*cur_r.criteria, *item.add_criteria]
                if item.remove_fail_closed_rules:
                    rem = set(item.remove_fail_closed_rules)
                    cur_r.fail_closed_rules = [x for x in cur_r.fail_closed_rules if x not in rem]
                if item.add_fail_closed_rules:
                    cur_r.fail_closed_rules = list(dict.fromkeys([*cur_r.fail_closed_rules, *item.add_fail_closed_rules]))
                if item.rubric_append_zh.strip():
                    cur_r.rubric_zh = f"{cur_r.rubric_zh}\n{item.rubric_append_zh.strip()}".strip()
                if item.rubric_append_en.strip():
                    cur_r.rubric_en = f"{cur_r.rubric_en}\n{item.rubric_append_en.strip()}".strip()
            else:
                nr = PackRubricSpec(
                    id=item.id, name_zh=item.name_zh or item.id, name_en=item.name_en or item.id,
                    dimensions=list(item.add_dimensions), criteria=list(item.add_criteria),
                    fail_closed_rules=list(item.add_fail_closed_rules),
                    rubric_zh=item.rubric_append_zh, rubric_en=item.rubric_append_en,
                )
                rubrics.append(nr)
                r_by_id[item.id] = nr

    trees = [t.model_copy(deep=True) for t in base.grill_trees]
    if overlay.grill_trees_patch:
        t_by_id = {t.id: t for t in trees}
        for ut in overlay.grill_trees_patch.upsert:
            ct = ut.model_copy(deep=True)
            if ut.id in t_by_id:
                trees[trees.index(t_by_id[ut.id])] = ct
            else:
                trees.append(ct)
            t_by_id[ut.id] = ct
        for tid, stage_map in overlay.grill_trees_patch.append_probes.items():
            if (target_t := t_by_id.get(tid)) is None:
                continue
            for st in target_t.stages:
                if extra := stage_map.get(st.id):
                    st.probes = list(dict.fromkeys([*st.probes, *[str(p).strip() for p in extra if str(p).strip()]]))

    new_habits = base.delivery_habits
    if overlay.delivery_habits_patch:
        dhp = overlay.delivery_habits_patch
        cur_h = [h.model_copy(deep=True) for h in (base.delivery_habits.habits if base.delivery_habits else []) if h.id not in set(dhp.disable)]
        by_hid = {h.id: h for h in cur_h}
        for uh in dhp.upsert:
            ch = uh.model_copy(deep=True)
            if uh.id in by_hid:
                cur_h[cur_h.index(by_hid[uh.id])] = ch
            else:
                cur_h.append(ch)
            by_hid[uh.id] = ch
        if cur_h:
            new_habits = DeliveryHabitsFile(version=base.delivery_habits.version if base.delivery_habits else "1.0.0", habits=cur_h)

    hotwords = list(base.asr_hotwords)
    if overlay.asr_hotwords_patch:
        rem_l = {w.strip().lower() for w in overlay.asr_hotwords_patch.remove if w.strip()}
        hotwords = [w for w in hotwords if w.strip().lower() not in rem_l]
        seen_hw = {w.strip().lower() for w in hotwords}
        for rw in overlay.asr_hotwords_patch.add:
            cw = rw.strip()
            if cw and cw.lower() not in seen_hw:
                hotwords.append(cw)
                seen_hw.add(cw.lower())

    bank_qs = [q.model_copy(deep=True) for q in base.starter_bank.questions]
    if overlay.starter_bank_disable:
        dis = {d.strip().lower() for d in overlay.starter_bank_disable if d.strip()}
        kept = [q for q in bank_qs if (q.id or "").lower() not in dis and (q.short_code or "").lower() not in dis]
        if kept:
            bank_qs = kept
    if overlay.starter_bank_additions:
        bank_qs.extend(q.model_copy(deep=True) for q in overlay.starter_bank_additions)
    new_bank = PackStarterBankFile(version=base.starter_bank.version, questions=bank_qs)

    relaxed, relaxed_reasons = assess_overlay_relaxation(base, overlay)
    return LoadedPack(
        manifest=new_manifest,
        root_dir=base.root_dir,
        competencies=new_competencies,
        rubrics=tuple(rubrics),
        grill_trees=tuple(trees),
        starter_bank=new_bank,
        skills=dict(base.skills),
        delivery_habits=new_habits,
        asr_hotwords=tuple(hotwords),
        overlay_version=overlay_version,
        overlay_summary=tuple(item["label_zh"] for item in summarize_pack_overlay(base, overlay)),
        custom_relaxed_rubric=relaxed,
        relaxed_rubric_reasons=tuple(relaxed_reasons),
        curriculum_templates=tuple(t.model_dump(mode="json") for t in overlay.curriculum_templates),
    )


def build_mid_session_overlay_directive(base: LoadedPack, overlay: PackOverlayPatch | None, version: int) -> str:
    """Compact dynamic tail notice for KV-Cache-safe mid-session /pack updates (never mutates messages[0])."""
    if overlay is None or is_overlay_empty(overlay):
        return f"Workspace /pack overlay for {base.manifest.id} was reset to official defaults (v{version}). Follow base pack rules immediately."
    parts: list[str] = [f"Updated workspace /pack overlay for {base.manifest.id} (v{version}):"]
    if badges := [item["label_zh"] for item in summarize_pack_overlay(base, overlay)]:
        parts.append("Active changes: " + ", ".join(badges))
    if overlay.system_prompt_append_zh.strip():
        parts.append(f"Additional style/rules (ZH): {overlay.system_prompt_append_zh.strip()[:600]}")
    if overlay.system_prompt_append_en.strip():
        parts.append(f"Additional style/rules (EN): {overlay.system_prompt_append_en.strip()[:600]}")
    relaxed, reasons = assess_overlay_relaxation(base, overlay)
    if relaxed:
        parts.append(f"Note: custom_relaxed_rubric=true ({'; '.join(reasons)}) — label evaluations transparently.")
    return "\n".join(parts)


WorkspaceOverlayProvider = Callable[[int, str], tuple[PackOverlayPatch, int] | None]
_WORKSPACE_OVERLAY_PROVIDER: WorkspaceOverlayProvider | None = None


def register_workspace_overlay_provider(provider: WorkspaceOverlayProvider | None) -> None:
    global _WORKSPACE_OVERLAY_PROVIDER
    _WORKSPACE_OVERLAY_PROVIDER = provider


def _active_packs_reg(registry: PackRegistry | None = None) -> PackRegistry:
    if registry is not None:
        return registry
    from app.ai.harness.registry import get_harness_registry

    reg = get_harness_registry().packs
    if not reg.all() and not getattr(reg, "explicitly_cleared", False):
        try:
            reg.load_default_packs()
        except Exception:
            pass
    return reg


def resolve_effective_loaded_pack(
    pack_id: str | None = None,
    *,
    workspace_id: int | None = None,
    industry_key: str | None = None,
    registry: PackRegistry | None = None,
) -> LoadedPack | None:
    """Single source of truth resolving Official Base Pack + Workspace Sparse Overlay."""
    reg = _active_packs_reg(registry)
    base = reg.get_loaded(pack_id) if pack_id else None
    if base is None and industry_key:
        base = reg.find_by_industry(industry_key)
    if base is None:
        return None
    if workspace_id is not None and _WORKSPACE_OVERLAY_PROVIDER is not None:
        try:
            hit = _WORKSPACE_OVERLAY_PROVIDER(int(workspace_id), base.manifest.id)
        except Exception:
            hit = None
        if hit is not None:
            overlay, ver = hit
            try:
                return apply_pack_overlay(base, overlay, overlay_version=ver)
            except PackOverlayValidationError:
                return base
    return base


def resolve_effective_pack_contract(
    pack_id: str | None = None,
    *,
    workspace_id: int | None = None,
    industry_key: str | None = None,
    registry: PackRegistry | None = None,
) -> PackContract | None:
    loaded = resolve_effective_loaded_pack(
        pack_id, workspace_id=workspace_id, industry_key=industry_key, registry=registry,
    )
    if loaded is not None:
        return loaded.contract
    return resolve_pack_contract(pack_id, industry_key=industry_key, registry=registry)


__all__ = [
    "ALLOWED_UI_CAPABILITY_KEYS", "CompetenciesPatch", "CurriculumTemplateSpec", "DeliveryHabitsPatch",
    "GrillTreesPatch", "ListDeltaPatch", "MasteryRubricPatch", "OVERLAY_SECTION_KEYS",
    "PACK_OVERLAY_EXPECTED_SCHEMA", "PackOverlayPatch", "PackOverlayValidationError", "PackRubricPatchItem",
    "RESTRICTED_CAPABILITIES", "RubricsPatch", "TrackPatchSpec", "VoiceMockBlueprintPatch",
    "WorkspaceOverlayProvider", "apply_pack_overlay", "assess_overlay_relaxation",
    "build_mid_session_overlay_directive", "is_overlay_empty", "merge_overlay_patches",
    "register_workspace_overlay_provider", "reset_overlay_sections",
    "resolve_effective_loaded_pack", "resolve_effective_pack_contract",
    "summarize_pack_overlay", "validate_pack_overlay",
]
