"""Unit & integration tests for `/tech-tutor` Pack Skill and T2 HITL curriculum_author HTML workflow."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.ai.harness.contracts import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine
from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.harness.tools.generic.skill_tool import LoadSkillArgs, load_skill_tool
from app.ai.harness.tools.generic.workflow_tool import resolve_effective_side_effect_level
from app.ai.harness.tools.registry import AgentToolContext
from app.domains.study.builtin_skills import (
    build_skill_directive,
    resolve_skill_alias,
    serialize_skill_catalog,
)
from app.domains.study.curriculum.author_workflow import (
    _wf_create,
    _wf_patch_from_exam,
    _wf_patch_plan,
)


@pytest.fixture(autouse=True)
def _ensure_default_packs() -> None:
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.all():
        reg.packs.load_default_packs()


def test_tech_tutor_pack_skill_registered_in_ai_engineering_pack() -> None:
    reg = get_harness_registry()
    pack = reg.packs.get("ai-engineering")
    assert pack is not None
    assert "tech-tutor" in pack.pack_skills

    entry = reg.skills.resolve_for_pack("tech-tutor", pack_id="ai-engineering", pack_registry=reg.packs)
    assert entry is not None
    assert entry.name == "tech-tutor"
    assert entry.command == "/tech-tutor"
    assert entry.pack_id == "ai-engineering"
    assert entry.path.is_file()
    body = entry.path.read_text(encoding="utf-8")
    assert "html_explorable" in body
    assert "patch_from_exam" in body
    assert "pending_approval" in body

    # Non-tech pack should not expose tech-tutor
    mc_entry = reg.skills.resolve_for_pack("tech-tutor", pack_id="management-consulting", pack_registry=reg.packs)
    assert mc_entry is None

    # Alias resolution returns tech-tutor cleanly for ai-engineering
    assert resolve_skill_alias("tech-tutor", pack_id="ai-engineering") == ("tech-tutor", {})

    # P1-3: Backend catalog & directive must expose and honor stage/depth quick params
    catalog = serialize_skill_catalog(pack_id="ai-engineering")
    tt_item = next((item for item in catalog if item["id"] == "tech-tutor"), None)
    assert tt_item is not None
    assert tt_item["icon"] == "graduation-cap"
    assert [p["key"] for p in tt_item["params"]] == ["stage", "depth"]

    directive = build_skill_directive(
        "tech-tutor",
        {"stage": "patch", "depth": "deep"},
        pack_id="ai-engineering",
    )
    assert "精读模式=按考试失分补洞 (patch)" in directive
    assert "深度=压测深挖级 (deep)" in directive


@pytest.mark.asyncio
async def test_load_skill_tech_tutor_returns_full_v3_directive() -> None:
    ctx = AgentToolContext(
        workspace_id=1,
        session_id=None,
        tool_call_id="tc-load-tt",
        is_owner=True,
        pack_id="ai-engineering",
    )
    res = await load_skill_tool(None, ctx, LoadSkillArgs(name="/tech-tutor"))
    assert res["ok"] is True
    assert res["name"] == "tech-tutor"
    assert res["command"] == "/tech-tutor"
    assert "curriculum_author" in res["content"]
    assert "cloud_concept" in res["content"]


def test_curriculum_author_mutating_actions_are_t2_hitl_and_patch_plan_is_t0_readonly() -> None:
    reg = get_harness_registry()
    wf = reg.workflows.get("curriculum_author")
    assert wf is not None

    for t2_action in ("create", "update", "patch_from_exam"):
        op = wf.actions[t2_action]
        assert op.risk == "T2", f"{t2_action} must require T2 HITL approval"
        assert op.quota_gated is True

    patch_plan_op = wf.actions["patch_plan"]
    assert patch_plan_op.risk == "T0"
    assert patch_plan_op.readonly is True

    # Dynamic side effect level must treat patch_plan as READ_ONLY
    from app.ai.harness.tools.generic.workflow_tool import RUN_WORKFLOW_SPEC

    assert (
        resolve_effective_side_effect_level(
            "run_workflow",
            {"workflow": "curriculum_author", "action": "patch_plan", "params": {"note_id": 7}},
            RUN_WORKFLOW_SPEC,
        )
        == "READ_ONLY"
    )

    # PolicyEngine must return HITL decision on Web even when session_write_mode='auto'
    engine = PolicyEngine()
    principal = PolicyPrincipal(workspace_id=1, channel="web", is_owner=True, is_demo=False)
    runtime = RuntimeCapabilities(session_write_mode="auto", spend_fuse_tripped=False)
    pack = reg.packs.get("ai-engineering")
    assert pack is not None
    for t2_action in ("create", "update", "patch_from_exam"):
        dec = engine.decide(principal, runtime, pack, (wf, wf.actions[t2_action]), payload={"note_id": 7, "topic": "KV"})
        assert dec.kind == "hitl"
        assert dec.risk_tier == "T2"
        assert dec.can_approve is True

    # Spend fuse must block T2 quota-gated HTML authoring cleanly
    fused_runtime = RuntimeCapabilities(session_write_mode="auto", spend_fuse_tripped=True)
    fused_dec = engine.decide(principal, fused_runtime, pack, (wf, wf.actions["create"]), payload={"topic": "KV"})
    assert fused_dec.kind == "deny"
    assert fused_dec.reason_code == "QUOTA_EXHAUSTED"


@pytest.mark.asyncio
async def test_wf_create_cloud_concept_sanitizes_repo_and_emits_rich_refresh_effect(monkeypatch) -> None:
    captured: dict = {}

    async def _fake_load_ws(_db, _ctx):
        return SimpleNamespace(id=1, slug="personal", is_demo=False)

    async def _fake_create_author_task(_db, _ws, **kwargs):
        captured.update(kwargs)
        return {
            "ok": True,
            "task": {"task_id": 501, "note_id": None, "status": "QUEUED", "content_format": kwargs["content_format"]},
            "dispatched": True,
            "transport": "cloud_async",
        }

    monkeypatch.setattr("app.domains.study.curriculum.author_workflow._load_ws", _fake_load_ws)
    monkeypatch.setattr("app.domains.study.curriculum.author_workflow.create_author_task", _fake_create_author_task)

    ctx = AgentToolContext(workspace_id=1, session_id=9, tool_call_id="tc-1", is_owner=True, pack_id="ai-engineering")
    res = await _wf_create(
        None,  # type: ignore[arg-type]
        ctx,
        {
            "topic": "05A Prefix KV-Cache",
            "mode": "create",
            "content_format": "html_explorable",
            "runner_type": "cloud_concept",
            "runner_id": "cloud_concept",
            "source_repo": "should-be-stripped",
        },
    )
    assert res["ok"] is True
    assert captured["mode"] == "concept_cloud"
    assert captured["source_repo"] is None
    assert captured["content_format"] == "html_explorable"
    assert captured["commit"] is False
    assert res["client_effects"] == [{"type": "refresh_curriculum", "action": "create", "phase": "queued", "task_id": 501}]


@pytest.mark.asyncio
async def test_wf_patch_plan_and_patch_from_exam_flatten_task_and_emit_effect(monkeypatch) -> None:
    async def _fake_load_ws(_db, _ctx):
        return SimpleNamespace(id=1, slug="personal", is_demo=False)

    async def _fake_plan(_db, _ws_id, note_id, **_kwargs):
        return {
            "note_id": note_id,
            "content_format": "html_explorable",
            "recommended_runner_type": "cloud_concept",
            "gap_count": 2,
            "zero_rubric_holes": 1,
            "user_instructions": "Patch 2 gaps",
        }

    async def _fake_patch_task(_db, _ws, note_id, **_kwargs):
        return {
            "task": {
                "ok": True,
                "task": {"task_id": 602, "note_id": note_id, "status": "QUEUED", "runner_type": "cloud_concept"},
                "dispatched": True,
                "transport": "cloud_async",
            },
            "patch_plan": {"exam_id": 44, "gap_count": 2, "zero_rubric_holes": 1, "runner_type": "cloud_concept"},
        }

    monkeypatch.setattr("app.domains.study.curriculum.author_workflow._load_ws", _fake_load_ws)
    monkeypatch.setattr("app.domains.study.curriculum.author_workflow.build_exam_gap_patch_plan", _fake_plan)
    monkeypatch.setattr("app.domains.study.curriculum.author_workflow.create_exam_gap_patch_task", _fake_patch_task)

    ctx = AgentToolContext(workspace_id=1, session_id=9, tool_call_id="tc-2", is_owner=True, pack_id="ai-engineering")
    plan_res = await _wf_patch_plan(None, ctx, {"note_id": 12})  # type: ignore[arg-type]
    assert plan_res["ok"] is True
    assert plan_res["plan"]["gap_count"] == 2

    patch_res = await _wf_patch_from_exam(None, ctx, {"note_id": 12})  # type: ignore[arg-type]
    assert patch_res["ok"] is True
    assert patch_res["task"]["task_id"] == 602
    assert patch_res["patch_plan"]["exam_id"] == 44
    assert patch_res["client_effects"] == [
        {"type": "refresh_curriculum", "action": "patch_from_exam", "phase": "queued", "task_id": 602, "note_id": 12}
    ]

    # P2-4: Empty/malformed task payload must fail closed (ok=False)
    async def _broken_patch_task(_db, _ws, _note_id, **_kwargs):
        return {"task": None, "patch_plan": None}

    monkeypatch.setattr("app.domains.study.curriculum.author_workflow.create_exam_gap_patch_task", _broken_patch_task)
    bad_res = await _wf_patch_from_exam(None, ctx, {"note_id": 12})  # type: ignore[arg-type]
    assert bad_res["ok"] is False
