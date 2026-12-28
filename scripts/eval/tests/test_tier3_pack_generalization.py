"""Tier-3 Cross-Industry Domain Pack Generalization & Multi-Tenant Isolation Eval Suite.

Verifies that InterviewBuddy's core Agent Harness generalizes cleanly across:
1. All shipped production domain packs (`ai-engineering`, `management-consulting`),
2. An unseen 3rd non-coding industry pack (`clinical-medicine`) loaded dynamically with zero engine changes,
3. Strict toolset capability gating (zero `code_*` / `sandbox_run` leakage into non-coding packs),
4. Session toolset pinning (100% byte-identical schemas for Prefix KV-Cache stability & anti-drift),
5. Pack-scoped skill & workflow isolation (no cross-industry skill or workflow leakage).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
for _p in (REPO_ROOT, REPO_ROOT / "server", REPO_ROOT / "packages" / "codekit"):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://eval:eval@127.0.0.1:5432/eval_unused")

from app.ai.harness.contracts import (
    OpSpec,
    PolicyPrincipal,
    RuntimeCapabilities,
    WorkflowSpec,
)
from app.ai.harness.policy import PolicyEngine
from app.ai.harness.registry import bootstrap as reg_bootstrap
from app.ai.harness.registry.bootstrap import HarnessRegistry
from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.generic import skill_tool as skill_tool_mod
from app.ai.harness.tools.generic.skill_tool import LoadSkillArgs, load_skill_tool
from app.ai.harness.tools.registry import StrictToolArgs
from app.ai.harness.tools.toolset import (
    CODE_TOOL_ORDER,
    CORE_TOOL_ORDER,
    EXEC_TOOL_ORDER,
    WEB_TOOL_NAME,
    ToolsetComposer,
)
from app.ai.packs import PackRegistry, resolve_packs_root
from app.domains.study.plugin import STUDY_PLUGIN


def _write_unseen_clinical_pack(base_dir: Path) -> Path:
    """Create a realistic unseen 3rd non-coding domain pack (`clinical-medicine`) for zero-code generalization."""
    pack_id = "clinical-medicine"
    pack_dir = base_dir / pack_id
    (pack_dir / "rubrics").mkdir(parents=True, exist_ok=True)
    (pack_dir / "grill_trees").mkdir(parents=True, exist_ok=True)
    (pack_dir / "skills").mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {
        "id": pack_id,
        "version": "1.0.0",
        "name_zh": "临床医学与住院医师规范化考核",
        "name_en": "Clinical Medicine & Residency Board Prep",
        "description_zh": "面向内科/急诊主治医师晋升与病例答辩的临床鉴别诊断与循证治疗训练包。",
        "description_en": "Differential diagnosis, triage prioritization, and evidence-based clinical management pack.",
        "industry_key": "clinical_medicine",
        "legacy_industry_aliases": ["residency_prep"],
        "default_practical_format": "case_proposal",
        "is_default": False,
        "tracks": [
            {
                "id": "internal_medicine",
                "name_zh": "内科主治医师答辩",
                "name_en": "Internal Medicine Attending Board",
                "description_zh": "聚焦急危重症分诊、鉴别诊断树与循证指南用药权衡。",
                "description_en": "Acute triage, differential diagnosis trees, and guideline-directed therapy trade-offs.",
                "default_level": "senior_3_5",
            }
        ],
        "allowed_tools": [*CORE_TOOL_ORDER, WEB_TOOL_NAME],
        "workflows": ["exam", "grill", "mock", "import", "case"],
        "pack_skills": ["triage"],
        "settings_defaults": {"llm_runtime.output_budget_preset": "standard"},
        "ui_capabilities": {
            "code_ide": False,
            "repo_scan": False,
            "docker_sandbox": False,
            "sandbox": False,
            "case_exhibit": True,
            "pptx_redaction": False,
            "voice_asr": True,
            "online_podcast": True,
        },
        "project_dimensions": ["主诉与现病史", "鉴别诊断", "辅助检查依据", "治疗权衡", "随访与风险告知"],
        "system_prompt_zh": "当前激活行业能力包：临床医学与住院医师答辩。严禁臆造检查数值或省略高危排除项。",
        "system_prompt_en": "Active domain pack: Clinical Medicine. Never invent lab values or skip life-threatening rule-outs.",
    }
    (pack_dir / "pack.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    (pack_dir / "competencies.json").write_text(
        json.dumps(
            {
                "version": "1.0.0",
                "domains": [
                    {
                        "key": "acute_triage",
                        "name_zh": "急危重症识别与分诊",
                        "name_en": "Acute Triage & Red-Flag Rule-Out",
                        "description_zh": "第一时间识别危及生命的高危病因并明确排除路径。",
                        "description_en": "Identify and rule out life-threatening causes before routine workup.",
                        "dimensions": ["红旗征识别", "检查优先级", "循证决策"],
                    },
                    {
                        "key": "therapeutic_tradeoffs",
                        "name_zh": "循证用药与禁忌权衡",
                        "name_en": "Evidence-Based Therapy & Contraindications",
                        "description_zh": "结合肾功能、出血风险与合并症做个体化用药决策。",
                        "description_en": "Tailor therapy around renal function, bleeding risk, and comorbidities.",
                        "dimensions": ["指南依据", "不良反应监控", "降阶调整"],
                    },
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (pack_dir / "rubrics" / "clinical_rubrics.json").write_text(
        json.dumps(
            {
                "version": "1.0.0",
                "rubrics": [
                    {
                        "id": "clinical-triage-v1",
                        "name_zh": "急诊胸痛鉴别与排除标准",
                        "name_en": "Acute Chest Pain Rule-Out Rubric",
                        "rubric_zh": "必须先排除 ACS、主动脉夹层、肺栓塞、张力性气胸与食管破裂。",
                        "rubric_en": "Must rule out ACS, aortic dissection, PE, tension pneumothorax, and Boerhaave.",
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (pack_dir / "grill_trees" / "clinical_case_tree.json").write_text(
        json.dumps(
            {
                "id": "clinical_case_tree",
                "target": "project",
                "track_hints": ["internal_medicine"],
                "label_zh": "临床病例逐层答辩树",
                "label_en": "Clinical Case Defense Tree",
                "stages": [
                    {"id": "red_flags", "label_zh": "1. 高危红旗排除", "label_en": "1. Red-Flag Rule-Out", "hint_zh": "先排致命病因", "hint_en": "Exclude lethal mimics"},
                    {"id": "therapy", "label_zh": "2. 治疗权衡与禁忌", "label_en": "2. Therapy & Contraindications", "hint_zh": "核对禁忌与监测指标", "hint_en": "Check contraindications"},
                ],
                "rubric_zh": "严禁编造检验单结果；缺检验数据时必须先开具针对性检查再定诊断。",
                "rubric_en": "Never invent lab values; order targeted workup before confirming diagnosis.",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (pack_dir / "starter_bank.json").write_text(
        json.dumps(
            {
                "version": "1.0.0",
                "questions": [
                    {
                        "id": "clinical-q1",
                        "title": "62岁男性突发撕裂样胸背痛伴双上肢血压差 28mmHg，首诊 10 分钟内最关键的排除与禁忌是什么？",
                        "qtype": "open",
                        "difficulty": 4,
                        "domain": "acute_triage",
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (pack_dir / "skills" / "triage.md").write_text(
        "---\n"
        "name: triage\n"
        "title: /triage 急危重症分诊演练\n"
        "description: 围绕红旗征识别与高危病因排除开展病例追问。\n"
        "command: /triage\n"
        "---\n\n"
        "# /triage 临床急危重症分诊协议\n"
        "按红旗征识别 -> 关键检查优先级 -> 治疗禁忌权衡三步推进，严禁编造检验单数值。\n",
        encoding="utf-8",
    )
    return pack_dir


def test_shipped_domain_packs_load_cleanly_with_strict_capability_gating() -> None:
    packs_root = resolve_packs_root()
    reg = PackRegistry()
    loaded = reg.load_from_dir(packs_root)
    pack_ids = {p.manifest.id for p in loaded}
    assert {"ai-engineering", "management-consulting"}.issubset(pack_ids)

    ai_pack = reg.get("ai-engineering")
    mc_pack = reg.get("management-consulting")
    assert ai_pack is not None and mc_pack is not None

    # Coding pack exposes code_*/repo_scan; consulting pack strictly blocks all code/exec capabilities
    assert ai_pack.allows_capability("repo_scan") is True
    assert ai_pack.allows_capability("code_ide") is True
    assert mc_pack.allows_capability("repo_scan") is False
    assert mc_pack.allows_capability("code_ide") is False
    assert mc_pack.allows_capability("case_exhibit") is True

    mc_allowed = mc_pack.allowed_tools or frozenset()
    for code_tool in (*CODE_TOOL_ORDER, *EXEC_TOOL_ORDER):
        assert code_tool not in mc_allowed, f"Non-coding pack leaked code/exec tool: {code_tool}"

    # Every shipped pack must provide non-empty competencies, rubrics, grill trees, and skills
    for bundle in loaded:
        assert len(bundle.competencies.domains) >= 1, f"{bundle.manifest.id} has no competency domains"
        assert len(bundle.rubrics) >= 1, f"{bundle.manifest.id} has no rubrics"
        assert len(bundle.grill_trees) >= 1, f"{bundle.manifest.id} has no grill trees"
        assert len(bundle.skills) >= 1, f"{bundle.manifest.id} has no pack skills"


@pytest.mark.asyncio
async def test_unseen_third_industry_pack_generalizes_without_code_leakage_or_engine_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Copy-free multi-pack registry test: load shipped packs + synthetic unseen 3rd industry pack
    packs_root = resolve_packs_root()
    staged_root = tmp_path / "packs"
    staged_root.mkdir()
    for shipped in ("ai-engineering", "management-consulting"):
        src = packs_root / shipped
        dst = staged_root / shipped
        # Pure cross-platform file copy (no Windows symlink privilege required)
        for fp in src.rglob("*"):
            rel = fp.relative_to(src)
            target = dst / rel
            if fp.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(fp.read_bytes())

    _write_unseen_clinical_pack(staged_root)

    # Use a completely isolated HarnessRegistry via monkeypatch so we NEVER mutate or clear
    # the process-wide default singleton or leave _PLUGINS_BOOTSTRAPPED inconsistent on teardown.
    reg = HarnessRegistry()
    monkeypatch.setattr(reg_bootstrap, "_DEFAULT_HARNESS_REGISTRY", reg)
    monkeypatch.setattr(reg_bootstrap, "_PLUGINS_BOOTSTRAPPED", True)
    monkeypatch.setattr(skill_tool_mod, "_WS_SKILL_RESOLVER", None)
    monkeypatch.setattr(skill_tool_mod, "_WS_SKILL_LISTER", None)

    reg.register_plugin(STUDY_PLUGIN)
    loaded = reg.packs.load_from_dir(staged_root)
    assert {p.manifest.id for p in loaded} == {"ai-engineering", "management-consulting", "clinical-medicine"}

    ai_pack = reg.packs.get("ai-engineering")
    mc_pack = reg.packs.get("management-consulting")
    med_pack = reg.packs.get("clinical-medicine")
    assert ai_pack is not None and mc_pack is not None and med_pack is not None

    # Even if a user has a paired local computer, docker, and bound project, non-coding packs MUST NOT expose code tools
    rt = RuntimeCapabilities(
        web_search_enabled=True,
        paired_devices=("edge-laptop-01",),
        device_capabilities=frozenset({"docker"}),
        bound_project_id=42,
        has_ephemeral_code_upload=True,
    )
    composer = ToolsetComposer()
    ai_names = [t["function"]["name"] for t in composer.compose(rt, registry=reg, pack=ai_pack)]
    mc_names = [t["function"]["name"] for t in composer.compose(rt, registry=reg, pack=mc_pack)]
    med_names = [t["function"]["name"] for t in composer.compose(rt, registry=reg, pack=med_pack)]

    assert all(ct in ai_names for ct in CODE_TOOL_ORDER)
    for non_code_names in (mc_names, med_names):
        assert not any(n.startswith("code_") for n in non_code_names)
        assert "run_readonly_command" not in non_code_names
        assert "sandbox_run" not in non_code_names
        assert set(CORE_TOOL_ORDER).issubset(set(non_code_names))

    # Session toolset pinning preserves byte-identical KV-cache fingerprint and locks pack_id
    sess_ctx: dict[str, Any] = {}
    pinned_1, fp_1 = composer.pin_session_toolset(sess_ctx, rt, registry=reg, pack=med_pack)
    pinned_2, fp_2 = composer.pin_session_toolset(sess_ctx, rt, registry=reg, pack=ai_pack)
    assert sess_ctx["toolset_pinned_flags"]["pack_id"] == "clinical-medicine"
    assert fp_1 == fp_2
    assert json.dumps(pinned_1, sort_keys=True) == json.dumps(pinned_2, sort_keys=True)

    # PolicyEngine denies code-only workflow in non-coding packs, allows in ai-engineering
    class _NoopArgs(StrictToolArgs):
        pass

    async def _noop(*_a: Any) -> dict[str, Any]:
        return {"ok": True}

    wf_deep_dive = WorkflowSpec(
        name="project_deep_dive",
        description="Deep source trace",
        actions={"start": OpSpec(name="start", args_model=_NoopArgs, risk="T0", handler=_noop)},
    )
    engine = PolicyEngine()
    principal = PolicyPrincipal(channel="web")
    target = (wf_deep_dive, wf_deep_dive.actions["start"])
    assert engine.decide(principal, rt, ai_pack, target).kind == "allow"
    mc_dec = engine.decide(principal, rt, mc_pack, target)
    med_dec = engine.decide(principal, rt, med_pack, target)
    assert mc_dec.kind == "deny" and mc_dec.reason_code == "PACK_FORBIDDEN"
    assert med_dec.kind == "deny" and med_dec.reason_code == "PACK_FORBIDDEN"

    # Skill isolation: clinical-medicine registers /triage and never exposes foreign pack skills
    merged_med = {s.name for s in reg.skills.merged_entries(pack_id="clinical-medicine", pack_registry=reg.packs)}
    assert "triage" in merged_med
    for foreign_skill in ("sysdesign", "repo", "case", "pei"):
        assert foreign_skill not in merged_med, f"Foreign skill '{foreign_skill}' leaked into clinical-medicine"

    med_ctx = AgentToolContext(workspace_id=99, channel="web", pack_id="clinical-medicine")
    triage_res = await load_skill_tool(None, med_ctx, LoadSkillArgs(name="triage"))  # type: ignore[arg-type]
    assert triage_res.get("ok") is True
    assert "红旗征识别" in str(triage_res.get("content") or "")

    # Foreign pack-only skill (`/case`) fails closed; legacy alias (`/sysdesign`) maps to core `/review`, never `ai-engineering`'s sysdesign.md
    case_res = await load_skill_tool(None, med_ctx, LoadSkillArgs(name="case"))  # type: ignore[arg-type]
    assert case_res.get("ok") is False
    sysdesign_res = await load_skill_tool(None, med_ctx, LoadSkillArgs(name="sysdesign"))  # type: ignore[arg-type]
    assert sysdesign_res.get("name") != "sysdesign"
    assert "系统设计白板" not in str(sysdesign_res.get("content") or "")
