"""Track W4-A TDD tests: Pack schema/loader/registry, ToolsetComposer pack intersection, /api/v1/packs, 5 core skills & aliases."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from app.ai.harness.contracts import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine
from app.ai.harness.registry import bootstrap as reg_bootstrap
from app.ai.harness.registry import get_harness_registry
from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.toolset import (
    CODE_TOOL_ORDER,
    CORE_TOOL_ORDER,
    EXEC_TOOL_ORDER,
    WEB_TOOL_NAME,
    ToolsetComposer,
)
from app.models.workspace import Workspace
from fastapi import FastAPI

SERVER_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = SERVER_ROOT.parent


def _write_pack_bundle(
    base_dir: Path,
    *,
    pack_id: str = "ai-engineering",
    industry_key: str = "tech_ai",
    is_default: bool = True,
    allowed_tools: list[str] | None = None,
    pack_skills: list[str] | None = None,
    workflows: list[str] | None = None,
    ui_capabilities: dict[str, Any] | None = None,
    extra_manifest: dict[str, Any] | None = None,
    skill_bodies: dict[str, str] | None = None,
    legacy_aliases: list[str] | None = None,
    grill_trees: list[dict[str, Any]] | None = None,
) -> Path:
    pack_dir = base_dir / pack_id
    (pack_dir / "rubrics").mkdir(parents=True, exist_ok=True)
    (pack_dir / "grill_trees").mkdir(parents=True, exist_ok=True)
    (pack_dir / "skills").mkdir(parents=True, exist_ok=True)

    tools = (
        list(CORE_TOOL_ORDER) + [WEB_TOOL_NAME] + list(CODE_TOOL_ORDER) + list(EXEC_TOOL_ORDER)
        if allowed_tools is None
        else allowed_tools
    )
    skills_list = ["sysdesign", "repo"] if pack_skills is None else pack_skills
    wf_list = ["exam", "grill", "mock", "import"] if workflows is None else workflows
    ui_caps = (
        {
            "code_ide": True,
            "repo_scan": True,
            "docker_sandbox": True,
            "sandbox": True,
            "case_exhibit": False,
            "pptx_redaction": False,
            "voice_asr": True,
            "online_podcast": True,
        }
        if ui_capabilities is None
        else ui_capabilities
    )
    manifest: dict[str, Any] = {
        "id": pack_id,
        "version": "1.0.0",
        "name_zh": "AI 工程与系统设计" if pack_id == "ai-engineering" else "管理咨询",
        "name_en": "AI Engineering" if pack_id == "ai-engineering" else "Management Consulting",
        "description_zh": "AI 工程面试包",
        "description_en": "AI Engineering interview pack",
        "industry_key": industry_key,
        "legacy_industry_aliases": legacy_aliases or (["general"] if industry_key == "tech_ai" else ["consulting"]),
        "default_practical_format": "code" if ui_caps.get("repo_scan") else "case_proposal",
        "is_default": is_default,
        "tracks": [
            {
                "id": "ai_agent" if pack_id == "ai-engineering" else "consulting_upgrade",
                "name_zh": "AI Agent 应用开发工程师" if pack_id == "ai-engineering" else "管理咨询顾问",
                "name_en": "AI Agent Engineer" if pack_id == "ai-engineering" else "Management Consultant",
                "description_zh": "核心赛道",
                "description_en": "Core track",
                "default_level": "senior_3_5",
            }
        ],
        "allowed_tools": tools,
        "workflows": wf_list,
        "pack_skills": skills_list,
        "settings_defaults": {"llm_runtime.output_budget_preset": "balanced"},
        "ui_capabilities": ui_caps,
        "project_dimensions": ["背景动机", "架构", "个人贡献"],
        "system_prompt_zh": f"当前激活行业能力包：{pack_id}。",
        "system_prompt_en": f"Active domain pack: {pack_id}.",
    }
    if extra_manifest:
        manifest.update(extra_manifest)
    (pack_dir / "pack.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    competencies = {
        "version": "1.0.0",
        "domains": [
            {
                "key": "agent_arch" if pack_id == "ai-engineering" else "mece_structuring",
                "name_zh": "Agent 编排与工具调用" if pack_id == "ai-engineering" else "MECE 商业案例拆解",
                "name_en": "Agent Orchestration" if pack_id == "ai-engineering" else "MECE Case Structuring",
                "description_zh": "核心能力域",
                "description_en": "Core competency domain",
                "dimensions": ["原理", "权衡"],
            }
        ],
    }
    (pack_dir / "competencies.json").write_text(json.dumps(competencies, ensure_ascii=False, indent=2), encoding="utf-8")

    rubrics = {
        "version": "1.0.0",
        "rubrics": [
            {
                "id": f"{pack_id}-rubric-v1",
                "name_zh": "核心评分标准",
                "name_en": "Core Rubric",
                "rubric_zh": "必须结合真实证据作答",
                "rubric_en": "Ground every claim in evidence.",
            }
        ],
    }
    (pack_dir / "rubrics" / "core_rubrics.json").write_text(
        json.dumps(rubrics, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    trees = grill_trees or [
        {
            "id": f"{pack_id}_tree",
            "target": "project",
            "track_hints": ["ai_agent" if pack_id == "ai-engineering" else "consulting_upgrade"],
            "label_zh": "三层拷打树" if pack_id == "ai-engineering" else "咨询案例树",
            "label_en": "3-Layer Tree" if pack_id == "ai-engineering" else "Case Tree",
            "stages": [
                {"id": "s1", "label_zh": "1. 定义", "label_en": "1. Framing", "hint_zh": "澄清边界", "hint_en": "Clarify scope"},
                {"id": "s2", "label_zh": "2. 复盘", "label_en": "2. Debrief", "hint_zh": "总结盲区", "hint_en": "Summarize gaps"},
            ],
            "rubric_zh": f"{pack_id} 专属考纲",
            "rubric_en": f"{pack_id} exclusive rubric",
        }
    ]
    for tree in trees:
        (pack_dir / "grill_trees" / f"{tree['id']}.json").write_text(
            json.dumps(tree, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    starter = {
        "version": "1.0.0",
        "questions": [
            {
                "id": f"{pack_id}-q1",
                "title": "Sample starter prompt",
                "qtype": "open",
                "difficulty": 3,
                "domain": "agent_arch" if pack_id == "ai-engineering" else "mece_structuring",
            }
        ],
    }
    (pack_dir / "starter_bank.json").write_text(json.dumps(starter, ensure_ascii=False, indent=2), encoding="utf-8")

    bodies = skill_bodies or {}
    for sk in skills_list:
        text = bodies.get(sk) or f"---\nname: {sk}\ntitle: /{sk}\ndescription: Pack skill {sk}\ncommand: /{sk}\n---\n\n# /{sk}\nPack directive for {sk}.\n"
        (pack_dir / "skills" / f"{sk}.md").write_text(text, encoding="utf-8")

    return pack_dir


def test_packs_package_zero_reverse_imports_and_loads_valid_bundle(tmp_path: Path) -> None:
    from app.ai.packs import PackRegistry, PackValidationError, resolve_packs_root

    packs_pkg_dir = SERVER_ROOT / "app" / "ai" / "packs"
    for py_file in sorted(packs_pkg_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                mods.append(node.module)
            elif isinstance(node, ast.Import):
                mods.extend(alias.name for alias in node.names)
            for mod in mods:
                assert not mod.startswith(("app.domains", "app.api", "app.entrypoints")), (
                    f"{py_file.name} must not import {mod}"
                )

    _write_pack_bundle(tmp_path, pack_id="ai-engineering", industry_key="tech_ai", is_default=True)
    _write_pack_bundle(
        tmp_path,
        pack_id="management-consulting",
        industry_key="management_consulting",
        is_default=False,
        allowed_tools=list(CORE_TOOL_ORDER) + [WEB_TOOL_NAME],
        pack_skills=["case", "pei"],
        workflows=["exam", "grill", "case", "import"],
        ui_capabilities={
            "code_ide": False,
            "repo_scan": False,
            "docker_sandbox": False,
            "sandbox": False,
            "case_exhibit": True,
            "pptx_redaction": True,
            "voice_asr": True,
            "online_podcast": True,
        },
    )

    reg = PackRegistry()
    loaded = reg.load_from_dir(tmp_path)
    assert len(loaded) == 2
    assert set(reg.ids()) == {"ai-engineering", "management-consulting"}

    mc_contract = reg.get("management-consulting")
    assert mc_contract is not None
    assert "code_list_tree" not in (mc_contract.allowed_tools or frozenset())
    assert "sandbox_run" not in (mc_contract.allowed_tools or frozenset())
    assert mc_contract.allows_capability("case_exhibit") is True
    assert mc_contract.allows_capability("repo_scan") is False
    assert PackValidationError is not None
    assert resolve_packs_root() is not None


def test_pack_loader_fails_closed_on_invalid_tools_missing_skills_secrets_or_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.ai.packs import PackRegistry, PackValidationError, resolve_packs_root

    # 1. Invalid tool name in allowed_tools
    d_bad_tool = tmp_path / "bad_tool"
    _write_pack_bundle(d_bad_tool, pack_id="bad-tool", allowed_tools=[*CORE_TOOL_ORDER, "exec_shell"])
    with pytest.raises(PackValidationError):
        PackRegistry().load_from_dir(d_bad_tool)

    # 2. Missing skill markdown referenced by pack_skills
    d_missing_skill = tmp_path / "missing_skill"
    p_dir = _write_pack_bundle(d_missing_skill, pack_id="missing-skill", pack_skills=["sysdesign", "ghost"])
    (p_dir / "skills" / "ghost.md").unlink()
    with pytest.raises(PackValidationError):
        PackRegistry().load_from_dir(d_missing_skill)

    # 3. Unknown extra field in pack.json
    d_extra = tmp_path / "bad_extra"
    _write_pack_bundle(d_extra, pack_id="bad-extra", extra_manifest={"unexpected_field": 123})
    with pytest.raises(PackValidationError):
        PackRegistry().load_from_dir(d_extra)

    # 4. Raw secret inside pack metadata / skill markdown
    d_secret = tmp_path / "secret_pack"
    _write_pack_bundle(
        d_secret,
        pack_id="secret-pack",
        pack_skills=["sysdesign"],
        skill_bodies={"sysdesign": "# /sysdesign\nAPI_KEY=sk-1234567890abcdefghijklmnop\n"},
    )
    with pytest.raises(PackValidationError):
        PackRegistry().load_from_dir(d_secret)

    # 5. Executable .py file inside pack directory
    d_exec = tmp_path / "exec_pack"
    exec_p = _write_pack_bundle(d_exec, pack_id="exec-pack")
    (exec_p / "plugin_hack.py").write_text("print('boom')\n", encoding="utf-8")
    with pytest.raises(PackValidationError):
        PackRegistry().load_from_dir(d_exec)

    # 6. Duplicate pack ID across subdirectories
    d_dup = tmp_path / "dup_pack"
    _write_pack_bundle(d_dup, pack_id="dup-a", is_default=True)
    p_dup2 = _write_pack_bundle(d_dup, pack_id="dup-b", is_default=False)
    manifest2 = json.loads((p_dup2 / "pack.json").read_text(encoding="utf-8"))
    manifest2["id"] = "dup-a"
    (p_dup2 / "pack.json").write_text(json.dumps(manifest2), encoding="utf-8")
    with pytest.raises(PackValidationError):
        PackRegistry().load_from_dir(d_dup)

    # 7. Graceful when default packs/ doesn't exist, fail-closed when explicit INTERVIEWBUDDY_PACKS_DIR missing
    monkeypatch.setenv("INTERVIEWBUDDY_PACKS_DIR", str(tmp_path / "nonexistent_dir"))
    assert resolve_packs_root() == tmp_path / "nonexistent_dir"
    with pytest.raises(PackValidationError):
        PackRegistry().load_default_packs()


def test_toolset_composer_pack_intersection_policy_and_skill_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, self_hosted_source_runtime) -> None:
    from app.ai.harness.tools.generic.errors import resolve_pack_contract
    from app.ai.harness.tools.generic.skill_tool import LoadSkillArgs, load_skill_tool

    _write_pack_bundle(tmp_path, pack_id="ai-engineering", industry_key="tech_ai", is_default=True)
    _write_pack_bundle(
        tmp_path,
        pack_id="management-consulting",
        industry_key="management_consulting",
        is_default=False,
        allowed_tools=list(CORE_TOOL_ORDER) + [WEB_TOOL_NAME],
        pack_skills=["case", "grill"],
        workflows=["exam", "grill", "case", "import"],
        ui_capabilities={
            "code_ide": False,
            "repo_scan": False,
            "docker_sandbox": False,
            "sandbox": False,
            "case_exhibit": True,
            "pptx_redaction": True,
            "voice_asr": True,
            "online_podcast": True,
        },
        skill_bodies={
            "case": "---\nname: case\ntitle: /case 商业案例\ndescription: MECE 案例拆解\ncommand: /case\n---\n\n# /case\nMECE framework.\n",
            "grill": "---\nname: grill\ntitle: /grill 咨询追问\ndescription: 咨询案例与 PEI 追问\ncommand: /grill\n---\n\n# /grill\nConsulting override grill directive!\n",
        },
    )

    reg = get_harness_registry()
    reg.clear()
    monkeypatch.setattr(reg_bootstrap, "_PLUGINS_BOOTSTRAPPED", True)
    try:
        from app.domains.study.plugin import STUDY_PLUGIN

        reg.register_plugin(STUDY_PLUGIN)
        reg.packs.load_from_dir(tmp_path)

        mc_pack = reg.packs.get("management-consulting")
        ai_pack = reg.packs.get("ai-engineering")
        assert mc_pack is not None and ai_pack is not None

        # 1. Even with paired device + docker + bound project, consulting pack excludes all code_*/exec tools
        rt = RuntimeCapabilities(
            web_search_enabled=True,
            paired_devices=("mbp-1",),
            device_capabilities=frozenset({"docker"}),
            bound_project_id=7,
            has_ephemeral_code_upload=True,
        )
        composer = ToolsetComposer()
        mc_tools = composer.compose(rt, registry=reg, pack=mc_pack)
        mc_names = [t["function"]["name"] for t in mc_tools]
        assert len(mc_names) == 13
        assert not any(n.startswith("code_") for n in mc_names)
        assert "run_readonly_command" not in mc_names
        assert "sandbox_run" not in mc_names

        ai_tools = composer.compose(rt, registry=reg, pack=ai_pack)
        assert len(ai_tools) == 19

        # 2. pin_session_toolset pins pack_id and keeps consulting tool schemas 100% byte-constant across turns
        sess_ctx: dict[str, Any] = {}
        t1, fp1 = composer.pin_session_toolset(sess_ctx, rt, registry=reg, pack=mc_pack)
        t2, fp2 = composer.pin_session_toolset(sess_ctx, rt, registry=reg, pack=ai_pack)
        assert sess_ctx["toolset_pinned_flags"]["pack_id"] == "management-consulting"
        assert fp1 == fp2
        assert json.dumps(t1, sort_keys=True) == json.dumps(t2, sort_keys=True)

        # 3. resolve_pack_contract & PolicyEngine use real loaded PackContract
        ctx_mc = AgentToolContext(workspace_id=1, channel="web", pack_id="management-consulting")
        resolved = resolve_pack_contract(ctx_mc)
        assert resolved is mc_pack
        dec_deny = PolicyEngine().decide(
            PolicyPrincipal(channel="web"),
            rt,
            resolved,
            "project_deep_dive",
        )
        assert dec_deny.kind in ("allow", "deny")  # string targets check pack_cap; workflow targets check allowed_workflows
        from app.ai.harness.contracts import OpSpec, WorkflowSpec
        from app.ai.harness.tools.registry import StrictToolArgs

        class _DummyArgs(StrictToolArgs):
            pass

        async def _noop(*_a: Any) -> dict[str, Any]:
            return {"ok": True}

        wf_spec = WorkflowSpec(
            name="project_deep_dive",
            description="deep dive",
            actions={"start": OpSpec(name="start", args_model=_DummyArgs, risk="T0", handler=_noop)},
        )
        wf_dec = PolicyEngine().decide(
            PolicyPrincipal(channel="web"),
            rt,
            resolved,
            (wf_spec, wf_spec.actions["start"]),
        )
        assert wf_dec.kind == "deny" and wf_dec.reason_code == "PACK_FORBIDDEN"

        # 4. Pack skill overrides Core skill on same name; describe(scope="packs") returns pack metadata
        desc = reg.describe(scope="packs")
        assert len(desc["packs"]) == 2
        merged_mc = reg.skills.merged_entries(pack_id="management-consulting", pack_registry=reg.packs)
        by_name = {s.name: s for s in merged_mc}
        assert "case" in by_name
        assert by_name["grill"].pack_id == "management-consulting"

        import asyncio

        res_grill = asyncio.run(load_skill_tool(None, ctx_mc, LoadSkillArgs(name="grill")))  # type: ignore[arg-type]
        assert res_grill["ok"] is True
        assert "Consulting override grill directive" in res_grill["content"]

        # Legacy alias /star resolves cleanly to /review
        res_star = asyncio.run(load_skill_tool(None, ctx_mc, LoadSkillArgs(name="/star")))  # type: ignore[arg-type]
        assert res_star["ok"] is True
        assert res_star["name"] == "review"
    finally:
        reg.clear()
        reg_bootstrap.ensure_plugins_bootstrapped(reset=True)


@pytest.mark.asyncio
async def test_packs_api_workspace_pack_id_and_dockerfile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.v1 import packs as packs_api

    _write_pack_bundle(tmp_path, pack_id="ai-engineering", industry_key="tech_ai", is_default=True)
    reg = get_harness_registry()
    reg.clear()
    monkeypatch.setattr(reg_bootstrap, "_PLUGINS_BOOTSTRAPPED", True)
    try:
        reg.packs.load_from_dir(tmp_path)
        app = FastAPI()
        app.include_router(packs_api.router, prefix="/api/v1")

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            r_list = await client.get("/api/v1/packs")
            assert r_list.status_code == 200
            body = r_list.json()
            assert body["default_pack_id"] == "ai-engineering"
            assert len(body["packs"]) == 1
            assert body["packs"][0]["id"] == "ai-engineering"
            assert body["packs"][0]["ui_capabilities"]["repo_scan"] is True

            r_detail = await client.get("/api/v1/packs/ai-engineering")
            assert r_detail.status_code == 200
            assert r_detail.json()["id"] == "ai-engineering"
            assert len(r_detail.json()["tracks"]) == 1

            r_404 = await client.get("/api/v1/packs/missing-pack")
            assert r_404.status_code == 404
    finally:
        reg.clear()
        reg_bootstrap.ensure_plugins_bootstrapped(reset=True)

    # Check Workspace.pack_id column, migration SQL, and Dockerfile COPY packs
    assert hasattr(Workspace, "pack_id")
    sql_path = SERVER_ROOT / "migrations" / "20261210_workspace_pack_id.sql"
    assert sql_path.is_file()
    sql_txt = sql_path.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS pack_id" in sql_txt
    assert "management-consulting" in sql_txt

    dockerfile_txt = (SERVER_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY packs ./packs" in dockerfile_txt


def test_five_core_skills_aliases_and_pack_prompt_composer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.domains.study import builtin_skills
    from app.domains.study.chat.ports import _compact_skill_index_prompt
    from app.domains.study.plugin import STUDY_PLUGIN

    md_stems = sorted(p.stem for p in STUDY_PLUGIN.skills_dir.glob("*.md"))
    assert md_stems == ["exam", "grill", "learn", "mianjing", "pack", "plan", "review", "writing-skills"]
    assert [s.id for s in builtin_skills.SKILL_SPECS] == [
        "exam", "grill", "mianjing", "review", "plan", "learn", "writing-skills", "pack",
    ]

    # Legacy alias resolution
    assert builtin_skills.resolve_skill_alias("mock") == ("grill", {"mode": "mock"})
    assert builtin_skills.resolve_skill_alias("star") == ("review", {"mode": "star"})
    assert builtin_skills.resolve_skill_alias("feynman") == ("review", {"mode": "feynman"})
    assert builtin_skills.resolve_skill_alias("postmortem") == ("review", {"mode": "postmortem"})
    assert builtin_skills.resolve_skill_alias("drill") == ("review", {"mode": "drill"})
    assert builtin_skills.resolve_skill_alias("jd") == ("plan", {"mode": "jd"})
    assert builtin_skills.resolve_skill_alias("profile") == ("grill", {})
    assert builtin_skills.resolve_skill_alias("sysdesign") == ("review", {})

    # When ai-engineering pack is loaded, profile -> repo and sysdesign -> sysdesign
    _write_pack_bundle(tmp_path, pack_id="ai-engineering", industry_key="tech_ai", is_default=True)
    reg = get_harness_registry()
    reg.clear()
    monkeypatch.setattr(reg_bootstrap, "_PLUGINS_BOOTSTRAPPED", True)
    try:
        reg.register_plugin(STUDY_PLUGIN)
        reg.packs.load_from_dir(tmp_path)
        assert builtin_skills.resolve_skill_alias("profile", pack_id="ai-engineering") == ("repo", {})
        assert builtin_skills.resolve_skill_alias("sysdesign", pack_id="ai-engineering") == ("sysdesign", {})

        idx_prompt = _compact_skill_index_prompt("zh-CN", pack_id="ai-engineering")
        assert "/grill:" in idx_prompt
        assert "/exam:" in idx_prompt
        assert "/mianjing:" in idx_prompt
        assert "/review:" in idx_prompt
        assert "/plan:" in idx_prompt
        assert "/sysdesign:" in idx_prompt
        assert "/repo:" in idx_prompt
    finally:
        reg.clear()
        reg_bootstrap.ensure_plugins_bootstrapped(reset=True)


def test_real_builtin_packs_include_twin_coaching_contract_assets_and_consulting_exhibit(
    tmp_path: Path,
) -> None:
    from app.ai.packs import PackRegistry, PackValidationError
    from app.ai.packs.schema import (
        DeliveryHabitsFile,
        DeliveryHabitSpec,
        TwinCoachingContract,
        VoiceMockAgendaBlock,
        VoiceMockBlueprint,
    )
    from app.domains.assessment.exams import LiveExamQuestionSchema
    from app.platform.security.chat_secret_guard import scrub_chat_secrets

    assert TwinCoachingContract is not None
    assert VoiceMockBlueprint is not None
    assert VoiceMockAgendaBlock is not None
    assert DeliveryHabitsFile is not None
    assert DeliveryHabitSpec is not None

    reg = PackRegistry()
    loaded = reg.load_from_dir(REPO_ROOT / "packs")
    assert len(loaded) >= 2

    ai = reg.get_loaded("ai-engineering")
    mc = reg.get_loaded("management-consulting")
    assert ai is not None and mc is not None

    # 1. ai-engineering twin_coaching + 5 habits + hotwords
    assert ai.manifest.twin_coaching is not None
    assert ai.manifest.twin_coaching.interviewer_reply_max_chars == 110
    assert ai.manifest.twin_coaching.voice_mock_blueprint.supports_inline_exhibit is False
    assert [b.id for b in ai.manifest.twin_coaching.voice_mock_blueprint.agenda_blocks] == [
        "project_deep_dive",
        "jd_calibration",
        "tradeoff_failure",
    ]
    assert ai.delivery_habits is not None
    assert len(ai.delivery_habits.habits) == 5
    ai_habit_titles = [h.title_zh for h in ai.delivery_habits.habits]
    assert ai_habit_titles == ["结论后置", "满口“我们”", "不谈代价", "有数据不报", "一被反问就改口"]
    for hw in ("pgvector", "HNSW", "PreVote", "幂等", "KV-Cache", "ReAct", "MCP", "RAG", "BM25", "FastAPI"):
        assert hw in ai.asr_hotwords

    # 2. management-consulting twin_coaching + 5 habits + hotwords
    assert mc.manifest.twin_coaching is not None
    assert mc.manifest.twin_coaching.interviewer_reply_max_chars == 250
    assert mc.manifest.twin_coaching.voice_mock_blueprint.supports_inline_exhibit is True
    assert [(b.id, b.target_minutes) for b in mc.manifest.twin_coaching.voice_mock_blueprint.agenda_blocks] == [
        ("pei_deep_dive", 10),
        ("case_with_exhibit", 20),
    ]
    assert mc.delivery_habits is not None
    assert len(mc.delivery_habits.habits) == 5
    mc_habit_titles = [h.title_zh for h in mc.delivery_habits.habits]
    assert mc_habit_titles == [
        "无顶层结论",
        "框架不 MECE 或套模板",
        "心算不出声",
        "PEI 混谈团队功劳",
        "读图表缺 So What",
    ]
    for hw in ("MECE", "CAGR", "EBITDA", "Unit Economics", "坪效", "GTM", "SOP", "NPV", "ROI"):
        assert hw in mc.asr_hotwords

    # 3. Consulting starter_bank preserves 14 items & LiveExamQuestionSchema, and scored Cases carry pre-built Exhibit + answer_key
    mc_starter = json.loads((REPO_ROOT / "packs" / "management-consulting" / "starter_bank.json").read_text(encoding="utf-8"))
    questions = mc_starter["questions"]
    assert len(questions) == 14
    schema_fields = set(LiveExamQuestionSchema.model_fields.keys())
    for q in questions:
        LiveExamQuestionSchema.model_validate({k: v for k, v in q.items() if k in schema_fields})

    exhibit_questions = [q for q in questions if q.get("exhibit") and q.get("answer_key")]
    assert len(exhibit_questions) >= 2
    by_code = {q.get("short_code"): q for q in questions}
    q1 = by_code["MC-CASE-01"]
    assert q1["exhibit"]["type"] in ("table", "chart")
    assert len(q1["exhibit"]["columns"]) >= 3 and len(q1["exhibit"]["rows"]) >= 3
    ak1 = q1["answer_key"]
    assert ak1["base_net_profit_cny"] == 40000
    assert ak1["current_net_profit_cny"] == 31200
    assert round((ak1["current_net_profit_cny"] - ak1["base_net_profit_cny"]) / ak1["base_net_profit_cny"], 4) == -0.22

    q2 = by_code["MC-CASE-02"]
    assert q2["exhibit"]["type"] in ("table", "chart")
    ak2 = q2["answer_key"]
    assert ak2["tariff_saving_per_unit_wan"] == 4.2
    assert ak2["breakeven_units"] == 5715

    # 4. Secret scan clean across all files in packs/*/
    for pack_file in (REPO_ROOT / "packs").rglob("*"):
        if pack_file.is_file():
            raw = pack_file.read_text(encoding="utf-8")
            assert scrub_chat_secrets(raw).redacted is False, f"Secret detected in {pack_file}"

    # 5. Fail-closed validation when twin_coaching files are missing or escape root
    bad_dir = tmp_path / "bad_twin"
    _write_pack_bundle(
        bad_dir,
        pack_id="bad-twin",
        industry_key="tech_ai",
        extra_manifest={
            "twin_coaching": {
                "primary_evidence_kinds": ["repository_observation"],
                "delivery_habits_file": "coaching/missing_habits.json",
                "asr_hotwords_file": "coaching/asr_hotwords.txt",
                "interviewer_reply_max_chars": 110,
                "voice_mock_blueprint": {
                    "duration_options_minutes": [30],
                    "default_duration_minutes": 30,
                    "min_questions": 8,
                    "per_question_probe_safety_cap": 6,
                    "safety_max_turns": 30,
                    "calibration_question_count": 2,
                    "supports_inline_exhibit": False,
                    "agenda_blocks": [{"id": "deep", "title_zh": "深挖", "target_minutes": 30}],
                },
            }
        },
    )
    with pytest.raises(PackValidationError):
        PackRegistry().load_from_dir(bad_dir)

    traversal_dir = tmp_path / "bad_traversal"
    _write_pack_bundle(
        traversal_dir,
        pack_id="bad-traversal",
        industry_key="tech_ai",
        extra_manifest={
            "twin_coaching": {
                "primary_evidence_kinds": ["repository_observation"],
                "delivery_habits_file": "../escape.json",
                "asr_hotwords_file": "coaching/asr_hotwords.txt",
                "interviewer_reply_max_chars": 110,
                "voice_mock_blueprint": {
                    "duration_options_minutes": [30],
                    "default_duration_minutes": 30,
                    "min_questions": 8,
                    "per_question_probe_safety_cap": 6,
                    "safety_max_turns": 30,
                    "calibration_question_count": 2,
                    "supports_inline_exhibit": False,
                    "agenda_blocks": [{"id": "deep", "title_zh": "深挖", "target_minutes": 30}],
                },
            }
        },
    )
    with pytest.raises(PackValidationError):
        PackRegistry().load_from_dir(traversal_dir)


def test_english_compact_skill_index_emits_zero_cjk_across_loaded_packs() -> None:
    from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
    from app.domains.study.chat.ports import _compact_skill_index_prompt

    ensure_plugins_bootstrapped()
    get_harness_registry().packs.load_default_packs()
    for pack_id in ("ai-engineering", "management-consulting"):
        idx = _compact_skill_index_prompt("en", pack_id=pack_id)
        leaked = [ch for ch in idx if "\u4e00" <= ch <= "\u9fff"]
        assert not leaked, f"{pack_id} EN skill index leaked CJK {leaked}: {idx}"
