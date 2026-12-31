"""Tests for Task B2: ToolsetComposer constant toolset, session fingerprint stability, HITL web-channel guard & ReAct integration."""
from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.contracts import (
    CapabilityPlugin,
    OpSpec,
    ResourceKind,
    RuntimeCapabilities,
    SettingSpec,
    VisualKindSpec,
)
from app.ai.harness.loop import BoundedReActBudget, run_bounded_react_loop
from app.ai.harness.registry import bootstrap as reg_bootstrap, get_harness_registry
from app.ai.harness.tools import AgentToolContext, approve_tool_invocation
from app.ai.llm.adapter import LLMCallResult, ToolCallItem
from app.api.v1 import tool_invocations as hitl_api
from app.models import StudySession


class _MemoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=2, max_length=200)


class _MemoItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    content: str


class _VisualArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    summary: str = ""


@pytest.fixture
def b2_fake_harness(monkeypatch: pytest.MonkeyPatch):
    reg = get_harness_registry()
    reg.clear()
    monkeypatch.setattr(reg_bootstrap, "_PLUGINS_BOOTSTRAPPED", True)

    state: dict[str, Any] = {
        "target_role": "Backend Engineer",
        "owner_mode": "standard",
        "memos": [],
    }

    async def get_role(_s: Any, _c: Any) -> str:
        return str(state["target_role"])

    async def set_role(_s: Any, _c: Any, val: str) -> dict[str, Any]:
        before = state["target_role"]
        state["target_role"] = val
        return {
            "before": before,
            "after": val,
            "summary": f"目标岗位改为 {val}",
            "client_effects": [{"type": "refresh_context"}],
        }

    async def get_owner_mode(_s: Any, _c: Any) -> str:
        return str(state["owner_mode"])

    async def set_owner_mode(_s: Any, _c: Any, val: str) -> dict[str, Any]:
        before = state["owner_mode"]
        state["owner_mode"] = val
        return {"before": before, "after": val}

    async def list_memos(_s: Any, _c: Any, **_kw: Any) -> list[dict[str, Any]]:
        return list(state["memos"])

    async def get_memo(_s: Any, _c: Any, item_id: Any) -> dict[str, Any] | None:
        idx = int(item_id) - 1
        return state["memos"][idx] if 0 <= idx < len(state["memos"]) else None

    async def create_memo(_s: Any, _c: Any, args: _MemoArgs) -> dict[str, Any]:
        mid = len(state["memos"]) + 1
        item = {"id": mid, "content": args.content}
        state["memos"].append(item)
        return {
            "ok": True,
            "id": mid,
            "target_ref": f"memo:{mid}",
            "before": {"id": mid},
            "after": item,
            "summary": f"保存 memo {mid}",
            "client_effects": [{"type": "refresh_memory"}],
        }

    async def undo_memo(_s: Any, _c: Any, before: dict[str, Any]) -> dict[str, Any]:
        mid = int(before["id"])
        state["memos"] = [m for m in state["memos"] if m["id"] != mid]
        return {"client_effects": [{"type": "refresh_memory"}]}

    async def delete_all_memos(_s: Any, _c: Any, _args: _MemoArgs) -> dict[str, Any]:
        state["memos"].clear()
        return {"ok": True, "cleared": True}

    def _vis_validate(kind: str, raw: dict[str, Any], _sources: list[dict[str, Any]], position: int) -> tuple[dict[str, Any] | None, str | None]:
        return {
            "id": f"b{position + 1}",
            "type": kind,
            "tool": f"render_{kind}",
            "title": raw["title"],
            "summary": raw.get("summary", ""),
        }, None

    plugin = CapabilityPlugin(
        id="b2_fake",
        settings=(
            SettingSpec(
                path="benchmark.target_role",
                scope="workspace",
                value_model=str,
                description="目标岗位",
                risk="T2",
                getter=get_role,
                setter=set_role,
                client_effect="refresh_context",
            ),
            SettingSpec(
                path="admin.mode",
                scope="global",
                value_model=str,
                description="管理员模式",
                risk="T2",
                getter=get_owner_mode,
                setter=set_owner_mode,
                required_role="owner",
            ),
        ),
        resources=(
            ResourceKind(
                kind="memo",
                description="记忆条目",
                item_model=_MemoItem,
                list_handler=list_memos,
                get_handler=get_memo,
                ops={
                    "create": OpSpec(
                        name="create",
                        args_model=_MemoArgs,
                        risk="T2",
                        handler=create_memo,
                        undo=undo_memo,
                    ),
                    "purge": OpSpec(
                        name="purge",
                        args_model=_MemoArgs,
                        risk="T3",
                        handler=delete_all_memos,
                        confirm_phrase=lambda p: f"PURGE {p.get('content', '')}",
                    ),
                },
            ),
        ),
        visuals=(
            VisualKindSpec(
                kind="diagram",
                description="架构图",
                args_model=_VisualArgs,
                validator=_vis_validate,
            ),
        ),
    )
    reg.register_plugin(plugin)
    try:
        yield {"registry": reg, "state": state}
    finally:
        reg.clear()
        reg_bootstrap.ensure_plugins_bootstrapped(reset=True)


def test_toolset_composer_counts_ordering_and_intra_session_byte_stability(self_hosted_source_runtime) -> None:
    from app.ai.harness.tools.toolset import ToolsetComposer

    composer = ToolsetComposer()

    # 1. Unpaired code-capable session (no pack), web_search disabled -> 12 core + 4 code + 1 readonly = 17 tools
    rt_11 = RuntimeCapabilities(web_search_enabled=False)
    tools_11 = composer.compose(rt_11)
    names_11 = [t["function"]["name"] for t in tools_11]
    assert len(tools_11) == 17
    assert "update_plan" in names_11
    assert "web_search" not in names_11
    assert {"code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text", "run_readonly_command"} <= set(names_11)
    assert "sandbox_run" not in names_11

    # 2. Unpaired code-capable session, web_search enabled -> 18 tools
    rt_12 = RuntimeCapabilities(web_search_enabled=True)
    tools_12 = composer.compose(rt_12)
    names_12 = [t["function"]["name"] for t in tools_12]
    assert len(tools_12) == 18
    assert "web_search" in names_12

    # 3. Paired/code-bound/ephemeral upload -> includes 4 code_* + run_readonly_command (<= 19)
    for rt_code in (
        RuntimeCapabilities(web_search_enabled=False, paired_devices=("mbp",)),
        RuntimeCapabilities(web_search_enabled=True, bound_project_id=42),
        RuntimeCapabilities(web_search_enabled=True, has_ephemeral_code_upload=True),
    ):
        composed = composer.compose(rt_code)
        assert 17 <= len(composed) <= 19
        c_names = [t["function"]["name"] for t in composed]
        assert {"code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text", "run_readonly_command"} <= set(c_names)

    # 4. Multi-turn session byte-identical tool schemas & fingerprint pinning on StudySession.context
    session_ctx: dict[str, Any] = {}
    turn_runtimes = [
        RuntimeCapabilities(web_search_enabled=False, session_write_mode="normal"),
        RuntimeCapabilities(web_search_enabled=False, session_write_mode="readonly"),  # "别写库"
        RuntimeCapabilities(web_search_enabled=False, session_write_mode="readonly", settings_values={"output_budget": "concise"}),  # "回答短一点"
        RuntimeCapabilities(web_search_enabled=False, session_write_mode="normal"),  # "我在哪改 ASR"
        RuntimeCapabilities(web_search_enabled=False, session_write_mode="normal"),  # "删掉工作区"
    ]
    serialized_turns: list[bytes] = []
    fingerprints: list[str] = []
    for rt in turn_runtimes:
        t_list, fp = composer.pin_session_toolset(session_ctx, rt)
        serialized_turns.append(json.dumps(t_list, ensure_ascii=False, sort_keys=False).encode("utf-8"))
        fingerprints.append(fp)

    assert len(set(serialized_turns)) == 1, "Intra-session tool schemas MUST be byte-identical across turns"
    assert len(set(fingerprints)) == 1
    assert session_ctx["toolset_fingerprint"] == fingerprints[0]


def test_toolset_composer_exec_tools_pinning_and_18_tool_cap(self_hosted_source_runtime) -> None:
    from app.ai.harness.tools.toolset import EXEC_TOOL_ORDER, MAX_TOOLS_PER_SESSION, ToolsetComposer

    assert EXEC_TOOL_ORDER == ("run_readonly_command", "sandbox_run")
    assert MAX_TOOLS_PER_SESSION == 19
    composer = ToolsetComposer()

    # Paired without docker -> 17 without web, 18 with web
    rt_no_docker = RuntimeCapabilities(
        web_search_enabled=True,
        paired_devices=("mbp-1",),
        device_capabilities=frozenset(),
    )
    names_no_docker = [t["function"]["name"] for t in composer.compose(rt_no_docker)]
    assert len(names_no_docker) == 18
    assert "run_readonly_command" in names_no_docker
    assert "sandbox_run" not in names_no_docker

    # Paired + docker + web_search -> exact 19 tools (MAX_TOOLS_PER_SESSION)
    rt_full = RuntimeCapabilities(
        web_search_enabled=True,
        paired_devices=("mbp-1",),
        device_capabilities=frozenset({"docker"}),
    )
    full_tools = composer.compose(rt_full)
    full_names = [t["function"]["name"] for t in full_tools]
    assert len(full_tools) == 19
    assert full_names[-2:] == ["run_readonly_command", "sandbox_run"]

    # IB-26: frozen `call_local_plugin` MUST NOT enter candidate toolset even when `local_plugins` is declared.
    rt_max = RuntimeCapabilities(
        web_search_enabled=True,
        paired_devices=("mbp-1",),
        device_capabilities=frozenset({"docker", "local_plugins"}),
    )
    max_tools = composer.compose(rt_max)
    max_names = [t["function"]["name"] for t in max_tools]
    assert len(max_tools) == 19
    assert len(max_tools) <= MAX_TOOLS_PER_SESSION == 19
    assert "call_local_plugin" not in max_names
    assert max_names[-2:] == ["run_readonly_command", "sandbox_run"]

    # Pinning keeps tool schemas byte-identical even if device unpairs / goes offline / drops docker mid-session
    session_ctx: dict[str, Any] = {}
    turn_runtimes = [
        rt_full,
        RuntimeCapabilities(web_search_enabled=True, paired_devices=("mbp-1",), online_devices=(), device_capabilities=frozenset({"docker"})),
        RuntimeCapabilities(web_search_enabled=False, paired_devices=(), device_capabilities=frozenset()),
    ]
    turn_bytes: list[bytes] = []
    turn_fps: list[str] = []
    for rt in turn_runtimes:
        t_list, fp = composer.pin_session_toolset(session_ctx, rt)
        turn_bytes.append(json.dumps(t_list, ensure_ascii=False, sort_keys=False).encode("utf-8"))
        turn_fps.append(fp)

    assert len(set(turn_bytes)) == 1
    assert len(set(turn_fps)) == 1
    assert session_ctx["toolset_pinned_flags"] == {
        "web": True,
        "code": True,
        "paired": True,
        "docker": True,
        "schema_v": 2,
    }


@pytest.mark.asyncio
async def test_hitl_channel_guard_policy_reevaluation_and_generic_dispatch(
    db_session, test_workspace, b2_fake_harness
) -> None:
    from app.ai.harness.tools.generic import (
        ProposeResourceChangeArgs,
        ProposeSettingsPatchArgs,
        propose_resource_change_tool,
        propose_settings_patch_tool,
    )

    sess = StudySession(workspace_id=test_workspace.id, title="B2 HITL Test", context={})
    db_session.add(sess)
    await db_session.flush()
    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=sess.id, message_id=None, channel="web", is_owner=False)

    # 1. Create T2 setting proposal, T2 resource proposal, owner-only proposal, T3 confirm_phrase proposal
    p_set = await propose_settings_patch_tool(
        db_session, ctx, ProposeSettingsPatchArgs(path="benchmark.target_role", value="AI Infra Architect")
    )
    inv_set_id = p_set["_ui_proposal_block"]["invocation_id"]

    p_res = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="memo", op="create", params={"content": "Use Hybrid RAG"})
    )
    inv_res_id = p_res["_ui_proposal_block"]["invocation_id"]

    ctx_owner = AgentToolContext(workspace_id=test_workspace.id, session_id=sess.id, message_id=None, channel="web", is_owner=True)
    p_adm = await propose_settings_patch_tool(
        db_session, ctx_owner, ProposeSettingsPatchArgs(path="admin.mode", value="strict")
    )
    inv_adm_id = p_adm["_ui_proposal_block"]["invocation_id"]

    p_t3 = await propose_resource_change_tool(
        db_session, ctx, ProposeResourceChangeArgs(kind="memo", op="purge", params={"content": "ALL"})
    )
    inv_t3_id = p_t3["_ui_proposal_block"]["invocation_id"]
    await db_session.commit()

    # 2. Non-web channels MUST be rejected with HTTP 403 APPROVAL_CHANNEL_FORBIDDEN
    for bad_channel in ("mcp", "cli", "device"):
        with pytest.raises(HTTPException) as exc_info:
            await approve_tool_invocation(db_session, test_workspace.id, inv_set_id, channel=bad_channel)
        assert exc_info.value.status_code == 403
        assert exc_info.value.detail["code"] == "APPROVAL_CHANNEL_FORBIDDEN"

        with pytest.raises(HTTPException) as api_exc:
            await hitl_api.approve_endpoint(
                inv_set_id,
                db_session,
                test_workspace,
                principal=None,
                body=None,
                x_interviewbuddy_channel=bad_channel,
            )
        assert api_exc.value.status_code == 403
        assert api_exc.value.detail["code"] == "APPROVAL_CHANNEL_FORBIDDEN"

    # 3. PolicyEngine re-evaluation at approval time:
    # - session_write_mode="readonly" blocks approval
    with pytest.raises(HTTPException) as ro_exc:
        await approve_tool_invocation(
            db_session, test_workspace.id, inv_set_id, channel="web", session_write_mode="readonly"
        )
    assert ro_exc.value.status_code == 403
    assert ro_exc.value.detail["code"] == "SESSION_READONLY"

    # - non-owner cannot approve owner-only T2
    with pytest.raises(HTTPException) as own_exc:
        await approve_tool_invocation(db_session, test_workspace.id, inv_adm_id, channel="web", is_owner=False)
    assert own_exc.value.status_code == 403

    # - demo workspace cannot approve
    with pytest.raises(HTTPException) as demo_exc:
        await approve_tool_invocation(db_session, test_workspace.id, inv_set_id, channel="web", is_demo=True)
    assert demo_exc.value.status_code == 403
    assert demo_exc.value.detail["code"] == "DEMO_READ_ONLY"

    # 4. Web channel approval executes setting change + writes ConfigAuditLog + returns client_effects
    app_set = await approve_tool_invocation(db_session, test_workspace.id, inv_set_id, channel="web", is_owner=False)
    assert app_set["status"] == "EXECUTED"
    assert b2_fake_harness["state"]["target_role"] == "AI Infra Architect"
    assert isinstance(app_set.get("audit_id"), int)
    assert {"type": "refresh_context"} in app_set.get("client_effects", [])

    # 5. Web channel approval executes resource change + undoable ConfigAuditLog
    app_res = await approve_tool_invocation(db_session, test_workspace.id, inv_res_id, channel="web", is_owner=False)
    assert app_res["status"] == "EXECUTED"
    assert len(b2_fake_harness["state"]["memos"]) == 1
    assert isinstance(app_res.get("audit_id"), int)
    assert {"type": "refresh_memory"} in app_res.get("client_effects", [])

    # 6. T3 confirm_phrase requires exact match
    with pytest.raises(HTTPException) as t3_bad:
        await approve_tool_invocation(db_session, test_workspace.id, inv_t3_id, channel="web", confirm_text="WRONG")
    assert t3_bad.value.status_code == 422
    assert len(b2_fake_harness["state"]["memos"]) == 1

    app_t3 = await approve_tool_invocation(db_session, test_workspace.id, inv_t3_id, channel="web", confirm_text="PURGE ALL")
    assert app_t3["status"] == "EXECUTED"
    assert b2_fake_harness["state"]["memos"] == []


@pytest.mark.asyncio
async def test_react_loop_handles_render_visual_and_bubbles_generic_ui_cards(
    db_session, test_workspace, b2_fake_harness
) -> None:
    from app.ai.harness.tools.toolset import ToolsetComposer

    composer = ToolsetComposer()
    tools = composer.compose(RuntimeCapabilities(web_search_enabled=False))
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=None, message_id=None, channel="web")

    initial = LLMCallResult(
        ok=True,
        content="先为你画出拓扑并提交目标岗位调整提案。",
        tool_calls=(
            ToolCallItem(
                id="tc-vis",
                name="render_visual",
                arguments=json.dumps({"kind": "diagram", "spec": {"title": "RAG Flow", "summary": "ok"}}),
            ),
            ToolCallItem(
                id="tc-prop",
                name="propose_settings_patch",
                arguments=json.dumps({"path": "benchmark.target_role", "value": "Staff Agent Engineer"}),
            ),
            ToolCallItem(
                id="tc-nav",
                name="ui_navigate",
                arguments=json.dumps({"target": "/settings?tab=models", "highlight": "provider"}),
            ),
        ),
        finish_reason="tool_calls",
        usage={"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
    )

    async def _llm_caller(_msgs, _tools, _tc, _round_no):
        return LLMCallResult(
            ok=True,
            content="已绘制架构图并生成审批卡片。",
            tool_calls=(),
            finish_reason="stop",
            usage={"prompt_tokens": 150, "completion_tokens": 20, "total_tokens": 170},
        )

    outcome = await run_bounded_react_loop(
        initial_result=initial,
        base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        tools=tools,
        llm_caller=_llm_caller,
        session_factory=factory,
        ctx=ctx,
        budget=BoundedReActBudget(),
    )

    assert len(outcome.visual_blocks) == 1
    assert outcome.visual_blocks[0]["title"] == "RAG Flow"
    assert len(outcome.proposal_blocks) == 1
    assert outcome.proposal_blocks[0]["risk_tier"] == "T2"
    assert any(c.get("card_kind") == "status_card" for c in outcome.config_cards)
    assert {"type": "navigate", "target": "/settings?tab=models", "highlight": "provider"} in outcome.client_effects
