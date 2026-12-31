"""Batch 1A verification suite: multi-model registry, 11 builtin skills, 3-layer progressive context, pressure route/tools, and direct memory CRUD."""
from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest
from app.ai.harness.tools import AgentToolContext, get_agent_tool_registry
from app.ai.llm.adapter.config_store import (
    get_llm_registry,
    normalize_llm_registry_payload,
    resolve_effective_llm_config,
    save_llm_registry,
)
from app.ai.llm.presets import model_capabilities_for, serialize_presets
from app.api.deps import get_workspace, require_auth
from app.api.v1 import memory as memory_api
from app.api.v1.model_registry import router as model_registry_router
from app.db import get_session
from app.domains.study.builtin_skills import (
    SKILL_SPECS,
    build_skill_directive,
    get_skill_spec,
    resolve_skill_alias,
    serialize_skill_catalog,
)
from app.models import AppSetting, Project, StudySession
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.auth.secret_storage import open_setting
from fastapi import FastAPI
from sqlalchemy import delete, select, text


def test_model_capabilities_and_legacy_registry_migration():
    assert model_capabilities_for("gemini-2.5-pro") == {"vision": True, "native_pdf": True, "reasoning": True}
    assert model_capabilities_for("gemini-2.5-flash") == {"vision": True, "native_pdf": True, "reasoning": False}
    assert model_capabilities_for("gpt-4.1") == {"vision": True, "native_pdf": True, "reasoning": False}
    assert model_capabilities_for("gpt-4.1-mini") == {"vision": True, "native_pdf": True, "reasoning": False}
    assert model_capabilities_for("gpt-4o") == {"vision": True, "native_pdf": True, "reasoning": False}
    assert model_capabilities_for("claude-sonnet-4") == {"vision": True, "native_pdf": True, "reasoning": True}
    assert model_capabilities_for("claude-3-7-sonnet") == {"vision": True, "native_pdf": True, "reasoning": True}
    assert model_capabilities_for("deepseek-chat") == {"vision": False, "native_pdf": False, "reasoning": False}
    assert model_capabilities_for("deepseek-reasoner") == {"vision": False, "native_pdf": False, "reasoning": True}
    assert model_capabilities_for("gemini::gemini-2.5-pro")["native_pdf"] is True

    presets = serialize_presets()
    assert [p["id"] for p in presets] == [
        "deepseek",
        "openai",
        "anthropic",
        "siliconflow",
        "kimi",
        "qwen",
        "zhipu",
        "gemini",
        "openrouter",
        "ollama",
        "custom",
    ]

    legacy = {
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
        "api_key": "sk-legacy-synthetic",
    }
    reg = normalize_llm_registry_payload(legacy)
    assert reg["version"] == 2
    assert reg["default_model_id"] == "deepseek::deepseek-chat"
    assert reg["fast_model_id"] is None
    assert len(reg["providers"]) == 1
    assert reg["providers"][0]["api_key"] == "sk-legacy-synthetic"
    assert reg["providers"][0]["models"][0]["capabilities"] == {"vision": False, "native_pdf": False, "reasoning": False}


@pytest.mark.asyncio
async def test_model_registry_encrypted_persistence_routing_and_api(
    db_session, test_workspace, secrets_key, synthetic_model_dns, monkeypatch
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry"])))
    await db_session.commit()

    secret_gemini = "synthetic-gemini-key-9876"
    secret_ds = "synthetic-deepseek-key-4321"
    saved = await save_llm_registry(
        {
            "version": 2,
            "default_model_id": "gemini::gemini-2.5-pro",
            "fast_model_id": "deepseek::deepseek-chat",
            "providers": [
                {
                    "id": "gemini",
                    "provider": "gemini",
                    "name": "Google Gemini",
                    "base_url": "https://gemini.example/v1",
                    "api_key": secret_gemini,
                    "models": [
                        {"model": "gemini-2.5-pro", "enabled": True},
                        {"model": "gemini-2.5-flash", "enabled": True},
                    ],
                },
                {
                    "id": "deepseek",
                    "provider": "deepseek",
                    "name": "DeepSeek",
                    "base_url": "https://deepseek.example/v1",
                    "api_key": secret_ds,
                    "models": [{"model": "deepseek-chat", "enabled": True}],
                },
            ],
        },
        session=db_session,
    )
    assert saved["default_model_id"] == "gemini::gemini-2.5-pro"
    assert saved["fast_model_id"] == "deepseek::deepseek-chat"

    raw_reg = await db_session.scalar(text("SELECT value::text FROM app_settings WHERE key='llm_registry'"))
    raw_legacy = await db_session.scalar(text("SELECT value::text FROM app_settings WHERE key='llm'"))
    assert raw_reg and secret_gemini not in raw_reg and secret_ds not in raw_reg
    assert raw_legacy and secret_gemini not in raw_legacy

    legacy_row = await db_session.get(AppSetting, "llm")
    opened_legacy = open_setting("llm", legacy_row.value)
    assert opened_legacy["model"] == "gemini-2.5-pro"
    assert opened_legacy["api_key"] == secret_gemini

    primary = await resolve_effective_llm_config(slot="primary", session=db_session)
    fast = await resolve_effective_llm_config(slot="fast", session=db_session)
    override = await resolve_effective_llm_config(override_model_id="gemini::gemini-2.5-flash", session=db_session)
    assert primary["model"] == "gemini-2.5-pro" and primary["vision"] is True and primary["reasoning"] is True
    assert fast["model"] == "deepseek-chat" and fast["vision"] is False
    assert override["model"] == "gemini-2.5-flash" and override["native_pdf"] is True

    # Exercise FastAPI router endpoints end-to-end
    app = FastAPI()
    app.include_router(model_registry_router, prefix="/api/v1")

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_workspace] = lambda: test_workspace
    app.dependency_overrides[require_auth] = lambda: AuthenticatedPrincipal(
        credential_id="test-owner", generation="1", kind="OWNER", workspace_id=None
    )

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1") as client:
        res_get = await client.get("/settings/models")
        assert res_get.status_code == 200
        body = res_get.json()
        assert secret_gemini not in res_get.text and secret_ds not in res_get.text
        assert body["default_model_id"] == "gemini::gemini-2.5-pro"
        assert len(body["models"]) == 3
        assert all(p["has_key"] is True and "api_key" not in p for p in body["providers"])

        # SSRF / loopback URL must be rejected by validate_model_url
        res_ssrf = await client.put(
            "/settings/models/providers/bad",
            json={
                "provider": "custom",
                "base_url": "http://127.0.0.1:8080/v1",
                "api_key": "synthetic-key",
                "models": [{"model": "foo", "enabled": True}],
            },
        )
        assert res_ssrf.status_code in (400, 403, 422)

        # Upsert new provider (OpenAI) and switch routing
        res_put = await client.put(
            "/settings/models/providers/openai",
            json={
                "provider": "openai",
                "name": "OpenAI",
                "base_url": "https://openai.example/v1",
                "api_key": "synthetic-openai-key-5555",
                "models": [{"model": "gpt-4.1", "enabled": True}],
            },
        )
        assert res_put.status_code == 200, res_put.text
        assert "synthetic-openai-key-5555" not in res_put.text

        res_route = await client.put(
            "/settings/models/routing",
            json={"default_model_id": "openai::gpt-4.1", "fast_model_id": "gemini::gemini-2.5-flash"},
        )
        assert res_route.status_code == 200
        assert res_route.json()["default_model_id"] == "openai::gpt-4.1"
        assert res_route.json()["fast_model_id"] == "gemini::gemini-2.5-flash"

        res_del = await client.delete("/settings/models/providers/deepseek")
        assert res_del.status_code == 200
        assert all(p["id"] != "deepseek" for p in res_del.json()["providers"])

    reloaded = await get_llm_registry(session=db_session)
    assert reloaded["default_model_id"] == "openai::gpt-4.1"

    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(["llm", "llm_registry"])))
    await db_session.commit()


def test_five_core_builtin_skills_aliases_and_grill_directive():
    expected_ids = ["exam", "grill", "mianjing", "review", "plan", "learn", "writing-skills", "pack"]
    assert [s.id for s in SKILL_SPECS] == expected_ids

    catalog_zh = serialize_skill_catalog("zh-CN")
    catalog_en = serialize_skill_catalog("en")
    assert len(catalog_zh) == 8 and len(catalog_en) == 8
    assert get_skill_spec("/grill") is not None
    assert get_skill_spec("exam").params[0].key == "count"

    assert resolve_skill_alias("star") == ("review", {"mode": "star"})
    assert resolve_skill_alias("mock") == ("grill", {"mode": "mock"})
    assert resolve_skill_alias("jd") == ("plan", {"mode": "jd"})

    grill_zh = build_skill_directive("grill", {"focus": "project", "intensity": "hardcore"}, locale="zh-CN")
    assert "决策树" in grill_zh and "1–2" in grill_zh and "严禁过早说教" in grill_zh and "防守盲区卡" in grill_zh
    grill_en = build_skill_directive("grill", {"focus": "architecture"}, locale="en")
    assert "1-2 sharp probes" in grill_en.lower() and "defense blindspot card" in grill_en.lower()

    star = build_skill_directive("star", locale="zh-CN")
    assert "30 秒" in star and "2 分钟" in star
    feynman = build_skill_directive("feynman", locale="zh-CN")
    assert "角色反转" in feynman
    postmortem = build_skill_directive("postmortem", locale="zh-CN")
    assert "WorkingFocus" in postmortem
    mock = build_skill_directive("mock", locale="zh-CN")
    assert "mock" in mock.lower() or "模拟面试" in mock


def test_honest_prompt_assembly_snapshot_matches_wire_messages_and_kv_prefix_stability():
    from types import SimpleNamespace

    from app.ai.harness.context import refresh_prompt_assembly_snapshot

    system_text = (
        "You are InterviewBuddy coach.\n"
        "<session_memory>\n"
        "[Identity] 候选人目标岗位为高级 AI Agent 工程师\n"
        "[StandingRule] 所有回答必须结论前置，给出工程权衡与可验证指标\n"
        "</session_memory>"
    )
    plan_payload = {"deadline": "2027-01-15", "today": ["完成 2 题 RAG 检索专项练习"]}
    dossier_payload = {"project": "InterviewBuddy", "summary": "FastAPI + pgvector + ReAct Agent 架构"}
    selected = SimpleNamespace(config={"provider": "openai", "model": "deepseek-v4-flash"})
    tools = [
        {"type": "function", "function": {"name": "query_resources", "description": "Read plan/resources", "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {"name": "search_knowledge", "description": "Search knowledge/bank", "parameters": {"type": "object", "properties": {}}}},
    ]

    # 1. Single-question turn -> skips study_plan & project_dossier absent from request_data, reflects real wire tokens
    trace_single: dict = {"agent_role": "coach"}
    msgs_single = [
        {"role": "system", "content": system_text},
        {"role": "user", "content": "为什么 RRF 常用 k=60？"},
    ]
    snap_single = refresh_prompt_assembly_snapshot(
        trace_single,
        messages=msgs_single,
        call_tools=tools,
        selected=selected,
        turn={
            "action": "why",
            "coach": {
                "context_attachments": [
                    {"kind": "question", "ref_id": "q:42", "label": "当前题目", "content": "为什么 RRF 常用 k=60?"}
                ]
            },
            "context": {"study_plan_snapshot": plan_payload, "project_dossier_summary": dossier_payload},
            "request_data": {},
            "sources": [
                {
                    "kind": "user_memory",
                    "id": "m1",
                    "text": '{"memory_id": 1, "mtype": "LearningPreference", "tier": "long_term", "relevance_score": 0.88, "content": "偏好先给直觉再给数学公式"}',
                },
            ],
        },
    )
    assert snap_single is not None
    assert snap_single["turn_profile"] == "single_question"
    assert sum(b["tokens"] for b in snap_single["layer0_blocks"]) == snap_single["prefix_cache_tokens"]
    assert snap_single["prefix_cache_tokens"] == snap_single["system_tokens"] + snap_single["tool_schemas_tokens"]
    assert snap_single["total_tokens"] == snap_single["prefix_cache_tokens"] + snap_single["history_tokens"]
    skipped_kinds = {s["kind"]: s for s in snap_single["skipped_blocks"]}
    assert "study_plan" in skipped_kinds and skipped_kinds["study_plan"]["saved_tokens"] > 0
    assert "project_dossier" in skipped_kinds and skipped_kinds["project_dossier"]["saved_tokens"] > 0
    injected_kinds = {b["kind"] for b in snap_single["layer1_injected"]}
    assert {"explicit_context", "semantic_memory"} <= injected_kinds
    assert snap_single["layer2_available_tools"] == ["query_resources", "search_knowledge"]

    # 2. Planning turn with identical real system+tools prefix -> byte-identical prefix_sha256 & prefix_cache_tokens
    trace_plan: dict = {"agent_role": "coach"}
    msgs_plan = [
        {"role": "system", "content": system_text},
        {"role": "user", "content": "帮我调整本周学习计划"},
    ]
    snap_plan = refresh_prompt_assembly_snapshot(
        trace_plan,
        messages=msgs_plan,
        call_tools=tools,
        selected=selected,
        turn={
            "action": "explain",
            "coach": {"active_skill": "plan"},
            "context": {"study_plan_snapshot": plan_payload, "project_dossier_summary": dossier_payload},
            "request_data": {"study_plan_snapshot": plan_payload},
            "sources": [],
        },
    )
    assert snap_plan is not None
    assert snap_plan["turn_profile"] == "planning"
    assert snap_plan["prefix_sha256"] == snap_single["prefix_sha256"]
    assert snap_plan["prefix_cache_tokens"] == snap_single["prefix_cache_tokens"]
    assert "study_plan_snapshot" in {b["kind"] for b in snap_plan["layer1_injected"]}
    assert "study_plan" not in {s["kind"] for s in snap_plan["skipped_blocks"]}


@pytest.mark.asyncio
async def test_pressure_deterministic_routing_and_v5_coach_tools(monkeypatch, db_session, test_workspace):
    from app.domains.study.builtin_skills import match_pressure_control_intent

    m_open = match_pressure_control_intent("调整面试官压力挡位")
    assert m_open is not None and m_open["open_widget"] is True and m_open["requested_mode"] is None
    assert m_open["rule_id"] == "v5_pressure_control"

    m_stress = match_pressure_control_intent("把面试官压力调成高压模式")
    assert m_stress is not None and m_stress["requested_mode"] == "stress"

    m_en = match_pressure_control_intent("adjust interviewer pressure mode")
    assert m_en is not None and m_en["open_widget"] is True
    assert match_pressure_control_intent("请解释一下 Raft 共识算法") is None

    registry = get_agent_tool_registry(include_proposal_tools=True)
    for removed in (
        "get_study_plan_status",
        "get_competency_gaps",
        "get_project_dossier",
        "adjust_interviewer_pressure",
        "upsert_study_plan",
        "manage_target_jd",
    ):
        assert removed not in registry
    assert {"get_settings", "propose_settings_patch", "query_resources", "propose_resource_change"} <= set(registry.keys())

    study_sess = StudySession(workspace_id=test_workspace.id, title="Pressure Test", context={})
    proj = Project(
        workspace_id=test_workspace.id,
        name="InterviewBuddy",
        repo_url="https://github.com/example/interviewbuddy",
        owner="example",
        repo="interviewbuddy",
        meta={"description": "AI Interview Coach"},
    )
    db_session.add_all([study_sess, proj])
    await db_session.flush()
    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=study_sess.id, is_owner=True, channel="web")

    from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind, SettingSpec
    from app.ai.harness.registry import bootstrap as reg_bootstrap
    from app.ai.harness.registry import get_harness_registry
    from pydantic import BaseModel

    class _PlanArgs(BaseModel):
        deadline: str
        daily_minutes: int
        focus_domains: list[str]

    class _ProjectItem(BaseModel):
        id: int
        name: str

    saved_plan: dict = {}

    async def _set_pressure(sess, tool_ctx, value):
        row = await sess.get(StudySession, tool_ctx.session_id)
        before = dict((row.context or {}).get("interviewer_pressure") or {})
        row.context = {**(row.context or {}), "interviewer_pressure": value}
        await sess.flush()
        return {"before": before, "after": value, "value": value, "summary": "更新压力档位"}

    async def _get_pressure(sess, tool_ctx):
        row = await sess.get(StudySession, tool_ctx.session_id)
        return (row.context or {}).get("interviewer_pressure") or {"mode": "normal", "allow_interrupt": False}

    async def _upsert_plan(_sess, _tool_ctx, params):
        saved_plan.update(params.model_dump())
        return {"status": "ok", **saved_plan}

    async def _list_projects(sess, tool_ctx, filters=None, limit=20):
        rows = (await sess.scalars(select(Project).where(Project.workspace_id == tool_ctx.workspace_id))).all()
        q = str((filters or {}).get("query") or "").lower()
        return [{"id": r.id, "name": r.name} for r in rows if not q or q in r.name.lower()][:limit]

    async def _list_plan(*_a, **_kw):
        return [dict(saved_plan)] if saved_plan else []

    async def _get_none(*_a, **_kw):
        return None

    hreg = get_harness_registry()
    hreg.clear()
    monkeypatch.setattr(reg_bootstrap, "_PLUGINS_BOOTSTRAPPED", True)
    try:
        hreg.register_plugin(
            CapabilityPlugin(
                id="test_v5_coach_plugin",
                description="Fixture plugin for generic v5 coach tools.",
                settings=(
                    SettingSpec(
                        path="study.interviewer_pressure",
                        scope="session",
                        value_model=dict,
                        description="Interviewer pressure setting",
                        risk="T1",
                        getter=_get_pressure,
                        setter=_set_pressure,
                    ),
                ),
                resources=(
                    ResourceKind(
                        kind="study_plan",
                        description="Study Plan",
                        item_model=_PlanArgs,
                        list_handler=_list_plan,
                        get_handler=_get_none,
                        ops={"upsert": OpSpec(name="upsert", args_model=_PlanArgs, risk="T1", handler=_upsert_plan)},
                    ),
                    ResourceKind(
                        kind="project",
                        description="Workspace Projects",
                        item_model=_ProjectItem,
                        list_handler=_list_projects,
                        get_handler=_get_none,
                        readonly=True,
                    ),
                ),
            )
        )

        # 1. Generic propose_settings_patch updates StudySession interviewer_pressure
        p_spec = registry["propose_settings_patch"]
        p_out = await p_spec.handler(
            db_session,
            ctx,
            p_spec.args_model.model_validate({"path": "study.interviewer_pressure", "value": {"mode": "stress", "allow_interrupt": True}}),
        )
        assert p_out["status"] == "applied" and study_sess.context["interviewer_pressure"] == {"mode": "stress", "allow_interrupt": True}

        # 2. Generic propose_resource_change + query_resources for study_plan
        target_day = (date.today() + timedelta(days=30)).isoformat()
        rc_spec = registry["propose_resource_change"]
        u_out = await rc_spec.handler(
            db_session,
            ctx,
            rc_spec.args_model.model_validate(
                {"kind": "study_plan", "op": "upsert", "params": {"deadline": target_day, "daily_minutes": 90, "focus_domains": ["rag", "eval"]}}
            ),
        )
        assert u_out["status"] == "applied"
        q_spec = registry["query_resources"]
        s_out = await q_spec.handler(db_session, ctx, q_spec.args_model.model_validate({"kind": "study_plan"}))
        assert s_out["status"] == "ok" and s_out["items"][0]["deadline"] == target_day

        # 3. Generic query_resources for project dossier
        dos_out = await q_spec.handler(
            db_session, ctx, q_spec.args_model.model_validate({"kind": "project", "filters": {"query": "InterviewBuddy"}})
        )
        assert dos_out["status"] == "ok" and dos_out["count"] == 1 and dos_out["items"][0]["name"] == "InterviewBuddy"
    finally:
        hreg.clear()
        reg_bootstrap.ensure_plugins_bootstrapped(reset=True)


@pytest.mark.asyncio
async def test_direct_memory_crud_post_patch_and_delete(db_session, test_workspace):
    # Direct POST /memory -> immediate ACTIVE with source="USER" for both core and long_term
    created_lt = await memory_api.create_memory(
        memory_api.CreateMemoryReq(mtype="Preference", content="技术讲解优先使用系统时序图与量化对比", tier="long_term"),
        ws=test_workspace,
        session=db_session,
    )
    lt_item = created_lt["item"]
    assert lt_item["status"] == "ACTIVE" and lt_item["source"] == "USER" and lt_item["tier"] == "long_term"

    created_wf = await memory_api.create_memory(
        memory_api.CreateMemoryReq(mtype="WorkingFocus", content="本周集中准备字节二面系统设计", tier="short_term", ttl_days=14),
        ws=test_workspace,
        session=db_session,
    )
    wf_item = created_wf["item"]
    assert wf_item["status"] == "ACTIVE" and wf_item["tier"] == "short_term"

    # PATCH /memory/{id}: toggle tier long_term -> core AND change mtype
    patched_meta = await memory_api.patch_memory(
        lt_item["id"],
        memory_api.PatchMemoryReq(mtype="StandingRule", tier="core"),
        ws=test_workspace,
        session=db_session,
    )
    assert patched_meta["item"]["mtype"] == "StandingRule" and patched_meta["item"]["tier"] == "core"

    # PATCH /memory/{id}: inline edit content + toggle core -> long_term
    patched_content = await memory_api.patch_memory(
        lt_item["id"],
        memory_api.PatchMemoryReq(content="目标冲刺 P6 Agent 架构岗，优先练高并发检索题", mtype="CareerGoal", tier="long_term"),
        ws=test_workspace,
        session=db_session,
    )
    edited = patched_content["item"]
    assert edited["status"] == "ACTIVE" and edited["mtype"] == "CareerGoal" and edited["tier"] == "long_term"
    assert patched_content["superseded"] == lt_item["id"]

    # DELETE /memory/{id} cleanly dismisses BOTH short-term WorkingFocus and long-term items
    del_wf = await memory_api.delete_memory(wf_item["id"], ws=test_workspace, session=db_session)
    del_lt = await memory_api.delete_memory(edited["id"], ws=test_workspace, session=db_session)
    assert del_wf["status"] == "DISMISSED" and del_wf["mtype"] == "WorkingFocus"
    assert del_lt["status"] == "DISMISSED" and del_lt["tier"] == "long_term"

    listed = await memory_api.list_memory(ws=test_workspace, session=db_session)
    remaining_ids = {i["id"] for i in listed["items"]}
    assert wf_item["id"] not in remaining_ids and edited["id"] not in remaining_ids
