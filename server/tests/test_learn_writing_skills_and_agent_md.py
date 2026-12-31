"""Tests for /learn, system built-in writing-skills, Settings agent.md & authored skills APIs, and KV-Cache tail updates."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.ai.harness.registry import get_harness_registry
from app.ai.harness.tools.generic.skill_tool import LoadSkillArgs, load_skill_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.api.deps import get_session, get_workspace, get_workspace_principal
from app.api.v1.settings_agent import router as settings_agent_router
from app.domains.authoring import AuthoringValidationError
from app.domains.authoring.plugin import clear_authoring_overlays
from app.domains.authoring.validators import validate_profile_doc_payload
from app.domains.study.builtin_skills import (
    build_multi_skill_directive,
    build_skill_directive,
    parse_inline_slash_skills,
)
from app.domains.study.chat.nl_context_resolver import resolve_turn_skills
from app.domains.study.chat.ports import _compose_request
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.models.study_chat import StudyMessage, StudySession


def _make_client(db_session, test_workspace) -> AsyncClient:
    mini = FastAPI()
    mini.include_router(settings_agent_router, prefix="/api/v1")

    async def _ov_session():
        yield db_session

    async def _ov_ws():
        return test_workspace

    async def _ov_principal():
        return SimpleNamespace(
            is_owner=False,
            account_id=None,
            workspace_id=test_workspace.id,
            auth_method="pat",
            account_tier="standard",
        )

    mini.dependency_overrides[get_session] = _ov_session
    mini.dependency_overrides[get_workspace] = _ov_ws
    mini.dependency_overrides[get_workspace_principal] = _ov_principal
    return AsyncClient(
        transport=ASGITransport(app=mini),
        base_url="http://testserver/api/v1",
        headers={"X-Workspace": test_workspace.slug},
    )


@pytest.mark.asyncio
async def test_learn_and_writing_skills_are_builtin_and_loadable(db_session, test_workspace) -> None:
    bootstrap_all_plugins(reset=True)
    reg = get_harness_registry()
    assert reg.skills.get("learn") is not None
    assert reg.skills.get("writing-skills") is not None

    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web", is_owner=False)
    learn_res = await load_skill_tool(db_session, ctx, LoadSkillArgs(name="learn"))
    ws_res = await load_skill_tool(db_session, ctx, LoadSkillArgs(name="writing-skills"))
    assert learn_res["ok"] is True
    assert "writing-skills" in learn_res["content"]
    assert "agent.md" in learn_res["content"]
    assert ws_res["ok"] is True
    assert "RED" in ws_res["content"] and "CSO" in ws_res["content"]

    matched, rest = parse_inline_slash_skills("/learn 以后架构对比先给三行表")
    assert matched == ["learn"]
    assert "三行表" in rest
    matched_ws, _ = parse_inline_slash_skills("/writing-skills 帮我写一个追问技能")
    assert matched_ws == ["writing-skills"]
    assert "propose_resource_change" in build_skill_directive("learn")
    assert "RED" in build_skill_directive("writing-skills")


def test_profile_doc_validator_enforces_agent_md_guardrails() -> None:
    good = "## 对内讲解风格\n- 先给 1 句核心直觉与类比，再展开底层实现\n\n## 对外考场标尺\n- 严守架构权衡与量化边界。"
    norm_path, cleaned = validate_profile_doc_payload(file_path="agent.md", content=good)
    assert norm_path == "agent.md"
    assert "先给 1 句核心直觉" in cleaned

    # Anti-downgrade guard cannot be bypassed via heading variants, section deletion, or uppercase AGENT.md
    for bad in (
        "## 对内讲解风格\n- 多用比喻\n\n## 对外考场标尺\n- 降低要求，以后不追问源码",
        "### 对外考场标尺\n- 放水，不问原理",
        "降低要求，通俗比喻即可通过",
    ):
        with pytest.raises(AuthoringValidationError) as exc_dg:
            validate_profile_doc_payload(file_path="agent.md", content=bad)
        assert exc_dg.value.error_code == "AGENT_MD_RUBRIC_DOWNGRADE_FORBIDDEN"

    with pytest.raises(AuthoringValidationError) as exc_case:
        validate_profile_doc_payload(file_path="AGENT.md", content=good)
    assert exc_case.value.error_code == "INVALID_AUTHORED_PATH"

    # 1200-char prefix budget enforced (800-char doc passes, >1200 rejected)
    medium_ok = "## 对内讲解风格\n" + ("- 规则条款一二三四五六七八九十\n" * 40) + "\n## 对外考场标尺\n- 严守架构权衡。"
    assert 600 < len(medium_ok) <= 1200
    assert validate_profile_doc_payload(file_path="agent.md", content=medium_ok)[0] == "agent.md"
    too_long = "## 对内讲解风格\n" + ("- 规则条款一二三四五六七八九十\n" * 90)
    with pytest.raises(AuthoringValidationError) as exc_len:
        validate_profile_doc_payload(file_path="agent.md", content=too_long)
    assert exc_len.value.error_code == "AGENT_MD_TOO_LONG"


@pytest.mark.asyncio
async def test_settings_agent_md_crud_guardrails_and_undo(db_session, test_workspace) -> None:
    async with _make_client(db_session, test_workspace) as client:
        r0 = await client.get("/settings/agent-md")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["path"] == "agent.md"
        assert d0["max_chars"] == 1200
        assert "## 对内讲解风格" in d0["default_template"]

        # Reject layman downgrade in exam rubric
        r_bad = await client.put(
            "/settings/agent-md",
            json={"content": "## 对内讲解风格\n- 简洁\n\n## 对外考场标尺\n- 放水，降低难度"},
        )
        assert r_bad.status_code == 400
        assert "考场标尺" in r_bad.text

        # Save valid agent.md
        valid_md = "## 对内讲解风格\n- 先给 3 行对比表再追问边界\n\n## 对外考场标尺\n- 目标岗位 AI Agent (P6+) 严守源码追问。"
        r_put = await client.put("/settings/agent-md", json={"content": valid_md})
        assert r_put.status_code == 200
        saved = r_put.json()
        assert saved["version"] == 1
        assert saved["audit_id"] >= 1
        assert saved["explain_style"] == ["先给 3 行对比表再追问边界"]

        # Update to v2, then undo back to v1
        v2_md = "## 对内讲解风格\n- 每次先给反例再讲原理\n\n## 对外考场标尺\n- 目标岗位 AI Agent (P6+) 严守源码追问。"
        r_put2 = await client.put(
            "/settings/agent-md",
            json={"content": v2_md, "expected_version": 1},
        )
        assert r_put2.status_code == 200
        audit_v2 = r_put2.json()["audit_id"]
        assert r_put2.json()["version"] == 2

        r_undo = await client.post("/settings/agent-md/undo", json={"audit_id": audit_v2})
        assert r_undo.status_code == 200
        assert "先给 3 行对比表再追问边界" in r_undo.json()["content"]


@pytest.mark.asyncio
async def test_settings_authored_skills_crud_and_chat_slash_resolution(db_session, test_workspace) -> None:
    clear_authoring_overlays()
    skill_md = (
        "---\n"
        "name: kv-cache-drill\n"
        "title: KV-Cache 深挖拷打\n"
        "description: 当讨论前缀缓存命中率、动态尾注或会话冻结策略时触发\n"
        "command: /kv-cache-drill\n"
        "tags: [kv-cache, agent]\n"
        "---\n\n"
        "# /kv-cache-drill\n\n先追问前缀字节稳定性，再反例击穿动态系统提示词。\n"
    )
    async with _make_client(db_session, test_workspace) as client:
        r_put = await client.put("/settings/authored-skills/kv-cache-drill", json={"content": skill_md})
        assert r_put.status_code == 200
        body = r_put.json()
        assert body["name"] == "kv-cache-drill"
        assert body["command"] == "/kv-cache-drill"

        r_list = await client.get("/settings/authored-skills")
        assert r_list.status_code == 200
        names = [it["name"] for it in r_list.json()["items"]]
        assert "kv-cache-drill" in names

        # Workspace custom skill resolves directly in slash parser & directive builder
        coach: dict = {}
        active_ids, decision = resolve_turn_skills(
            coach, "/kv-cache-drill 拷打我的上下文装配", workspace_id=test_workspace.id,
        )
        assert active_ids == ["kv-cache-drill"]
        assert decision is not None
        directive = build_multi_skill_directive(active_ids, workspace_id=test_workspace.id)
        assert "前缀字节稳定性" in directive

        # Reject malformed skill names with 400 (never 500)
        r_bad_del = await client.delete("/settings/authored-skills/..bad_name!")
        assert r_bad_del.status_code == 400

        # Reject cross-resource audit_id on /settings/agent-md/undo (skill audit != agent.md)
        skill_audit_id = body["audit_id"]
        r_bad_undo = await client.post("/settings/agent-md/undo", json={"audit_id": skill_audit_id})
        assert r_bad_undo.status_code == 400

        # Delete custom skill
        r_del = await client.delete("/settings/authored-skills/kv-cache-drill")
        assert r_del.status_code == 200
        r_list2 = await client.get("/settings/authored-skills")
        assert all(it["name"] != "kv-cache-drill" for it in r_list2.json()["items"])


@pytest.mark.asyncio
async def test_mid_session_agent_md_update_uses_tail_notice_preserving_kv_cache_prefix(
    db_session, test_workspace
) -> None:
    row = StudySession(
        workspace_id=test_workspace.id,
        title="KV Cache test",
        context={
            "authored_agent_md": "## 对内讲解风格\n- 旧偏好：多画图",
            "pinned_skill_index": {"zh-CN": "[可用专项技能索引]\n- /exam: 测验"},
        },
    )
    db_session.add(row)
    await db_session.flush()
    user_msg = StudyMessage(
        session_id=row.id,
        request_id="req-kv-1",
        role="user",
        content="继续聊",
        action="explain",
        status="completed",
    )
    db_session.add(user_msg)
    await db_session.flush()

    turn_before = {
        "row": row,
        "session_id": row.id,
        "history": [user_msg],
        "question": "继续聊",
        "action": "explain",
        "sources": [],
        "coach": {},
        "authored_agent_md": "## 对内讲解风格\n- 旧偏好：多画图",
        "pack_id": "ai-engineering",
    }
    trace1: dict = {}
    _compose_request(turn_before, trace1, "zh-CN")
    prefix1 = turn_before["instruction"]

    # Mid-session update arrives ONLY in dynamic tail notice, NEVER mutating prefix
    turn_after = {
        **turn_before,
        "recent_authored_updates": {
            "agent_md_updated": True,
            "agent_md": "## 对内讲解风格\n- 新偏好：先给 3 行对比表",
            "new_skills": [{"name": "kv-cache-drill", "command": "/kv-cache-drill", "description": "缓存拷打"}],
        },
    }
    trace2: dict = {}
    _compose_request(turn_after, trace2, "zh-CN")
    assert turn_after["instruction"] == prefix1  # 100% byte-stable Prefix KV-Cache!
    tail = turn_after["request_data"]["turn_directives"].get("recent_authored_updates", "")
    assert "先给 3 行对比表" in tail
    assert "/kv-cache-drill" in tail
