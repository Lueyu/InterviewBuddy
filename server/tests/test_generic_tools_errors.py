"""Tests for Task B1: 12 core generic tools, 4 code_* bridge primitives, self-healing errors & PolicyEngine gating."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.contracts import (
    CapabilityPlugin,
    OpSpec,
    PackContract,
    ResourceKind,
    SettingSpec,
    VisualKindSpec,
    WorkflowSpec,
)
from app.ai.harness.registry import bootstrap as reg_bootstrap, get_harness_registry
from app.ai.harness.tools import AgentToolContext
from app.domains.config_control.audit import undo_config_audit
from app.ai.rag.knowledge_indexer import ingest_knowledge_document_bytes
from app.models import ConfigAuditLog, ToolInvocation


class _TaskCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=2, max_length=120)
    minutes: int = Field(default=30, ge=5, le=180)


class _TaskItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str


class _ConfirmDeleteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_id: int
    slug: str


class _WorkflowStepArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: str = "start"


class _VisualBoxArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    summary: str = ""
    items: list[str] = Field(default_factory=list)


class _FakeCodeBridge:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tree(self, _s: Any, _c: Any, *, repo: str | None = None, path: str = "", max_depth: int = 3, limit: int = 200) -> dict[str, Any]:
        self.calls.append(("list_tree", {"repo": repo, "path": path, "max_depth": max_depth, "limit": limit}))
        return {"ok": True, "entries": ["src/app.py", "tests/test_app.py"]}

    async def read_skeletons(self, _s: Any, _c: Any, *, repo: str | None = None, paths: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
        self.calls.append(("read_skeletons", {"repo": repo, "paths": list(paths)}))
        return {"ok": True, "skeletons": [{"path": p, "symbols": ["def main()"]} for p in paths]}

    async def read_slices(self, _s: Any, _c: Any, *, repo: str | None = None, slices: Any = ()) -> dict[str, Any]:
        self.calls.append(("read_slices", {"repo": repo, "slices": list(slices)}))
        return {"ok": True, "slices": [{"path": s["path"], "start_line": s["start_line"], "end_line": s["end_line"], "content": "1: def main(): pass"} for s in slices]}

    async def search_text(self, _s: Any, _c: Any, *, repo: str | None = None, query: str = "", path_prefix: str = "", limit: int = 30) -> dict[str, Any]:
        self.calls.append(("search_text", {"repo": repo, "query": query, "path_prefix": path_prefix, "limit": limit}))
        return {"ok": True, "matches": [{"path": "src/app.py", "line": 1, "snippet": query}]}


@pytest.fixture
def fake_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate HarnessRegistry with a synthetic CapabilityPlugin (independent of W2-C domain plugins)."""
    reg = get_harness_registry()
    reg.clear()
    monkeypatch.setattr(reg_bootstrap, "_PLUGINS_BOOTSTRAPPED", True)

    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "drill.md").write_text(
        "---\nname: drill\ntitle: 弱项专项突破\ndescription: 1 句直觉 + 边界微测\ncommand: /drill\ntags: [practice]\n---\n\n# Drill Protocol\nStep 1: core intuition.\n",
        encoding="utf-8",
    )

    state: dict[str, Any] = {
        "theme": "dark",
        "budget": "standard",
        "role": "Backend Engineer",
        "admin_flag": False,
        "tasks": {1: {"id": 1, "title": "Old Task", "minutes": 20}},
        "next_id": 2,
    }

    async def get_theme(_s: Any, _c: Any) -> str:
        return str(state["theme"])

    async def set_theme(_s: Any, _c: Any, val: str) -> dict[str, Any]:
        before = state["theme"]
        state["theme"] = val
        return {
            "before": before,
            "after": val,
            "summary": f"主题从 {before} 切换为 {val}",
            "client_effects": [{"type": "set_theme", "value": val}],
        }

    async def get_role(_s: Any, _c: Any) -> str:
        return str(state["role"])

    async def set_role(_s: Any, _c: Any, val: str) -> dict[str, Any]:
        before = state["role"]
        state["role"] = val
        return {"before": before, "after": val, "summary": f"目标岗位从 {before} 改为 {val}"}

    async def get_admin(_s: Any, _c: Any) -> bool:
        return bool(state["admin_flag"])

    async def set_admin(_s: Any, _c: Any, val: bool) -> dict[str, Any]:
        before = state["admin_flag"]
        state["admin_flag"] = val
        return {"before": before, "after": val}

    async def get_ro(_s: Any, _c: Any) -> float:
        return 3.2

    async def get_secret(_s: Any, _c: Any) -> str:
        return "sk-SHOULD-NEVER-LEAK-1234567890"

    async def list_tasks(_s: Any, _c: Any, **_kw: Any) -> list[dict[str, Any]]:
        return list(state["tasks"].values())

    async def get_task(_s: Any, _c: Any, item_id: Any) -> dict[str, Any] | None:
        return state["tasks"].get(int(item_id))

    async def create_task(_s: Any, _c: Any, args: _TaskCreateArgs) -> dict[str, Any]:
        tid = state["next_id"]
        state["next_id"] += 1
        item = {"id": tid, "title": args.title, "minutes": args.minutes}
        state["tasks"][tid] = item
        return {
            "ok": True,
            "id": tid,
            "target_ref": f"task:{tid}",
            "before": {"id": tid},
            "after": item,
            "summary": f"创建任务 {args.title}",
            "client_effects": [{"type": "refresh_tasks"}],
        }

    async def undo_create_task(_s: Any, _c: Any, before: dict[str, Any]) -> dict[str, Any]:
        tid = int(before["id"])
        state["tasks"].pop(tid, None)
        return {"client_effects": [{"type": "refresh_tasks"}]}

    async def review_task(_s: Any, _c: Any, args: _TaskCreateArgs) -> dict[str, Any]:
        return {"ok": True, "reviewed": args.title}

    async def delete_ws_item(_s: Any, _c: Any, args: _ConfirmDeleteArgs) -> dict[str, Any]:
        state["tasks"].pop(args.target_id, None)
        return {"ok": True, "deleted": args.target_id}

    async def wf_advance(_s: Any, _c: Any, args: _WorkflowStepArgs) -> dict[str, Any]:
        return {
            "ok": True,
            "stage": args.stage,
            "client_effects": [{"type": "navigate", "target": "/chat", "highlight": "workflow"}],
        }

    def _validate_box(kind: str, raw: dict[str, Any], _sources: list[dict[str, Any]], position: int) -> tuple[dict[str, Any] | None, str | None]:
        return {
            "id": f"b{position + 1}",
            "type": kind,
            "tool": f"render_{kind}",
            "title": raw["title"],
            "summary": raw.get("summary", ""),
            "items": raw.get("items", []),
        }, None

    visual_specs = tuple(
        VisualKindSpec(
            kind=vk,
            description=f"Visual {vk}",
            args_model=_VisualBoxArgs,
            validator=_validate_box,
            aliases=(("playbook",) if vk == "interview_playbook" else ()),
        )
        for vk in (
            "analogy_card",
            "diagram",
            "table",
            "step_stepper",
            "interactive_lab",
            "code_block",
            "chart",
            "micro_check",
            "interview_playbook",
            "formula_breakdown",
            "mindmap",
        )
    )

    bridge = _FakeCodeBridge()
    plugin = CapabilityPlugin(
        id="fake_test_domain",
        description="Synthetic plugin for W2-B unit tests",
        settings=(
            SettingSpec(
                path="ui.theme",
                scope="workspace",
                value_model=str,
                description="界面主题（dark/light）",
                risk="T1",
                getter=get_theme,
                setter=set_theme,
                client_effect="set_theme",
                synonyms=("暗黑模式", "主题"),
            ),
            SettingSpec(
                path="benchmark.target_role",
                scope="workspace",
                value_model=str,
                description="目标岗位（T2 HITL）",
                risk="T2",
                getter=get_role,
                setter=set_role,
                ui_navigate="/twin",
            ),
            SettingSpec(
                path="admin.flag",
                scope="global",
                value_model=bool,
                description="管理员开关",
                risk="T1",
                getter=get_admin,
                setter=set_admin,
                required_role="owner",
                ui_navigate="/settings/admin",
            ),
            SettingSpec(
                path="competency.estimated_level",
                scope="workspace",
                value_model=float,
                description="实测能力分（只读）",
                risk="T0",
                getter=get_ro,
                setter=None,
                readonly=True,
                ui_navigate="/twin",
            ),
            SettingSpec(
                path="github.pat_secret",
                scope="workspace",
                value_model=str,
                description="GitHub PAT 密钥",
                risk="T1",
                getter=get_secret,
                setter=None,
                secret=True,
                secret_field="github_pat",
                ui_navigate="/settings?tab=github",
            ),
        ),
        resources=(
            ResourceKind(
                kind="plan_task",
                description="学习任务",
                item_model=_TaskItem,
                list_handler=list_tasks,
                get_handler=get_task,
                ops={
                    "create": OpSpec(
                        name="create",
                        args_model=_TaskCreateArgs,
                        risk="T1",
                        handler=create_task,
                        undo=undo_create_task,
                    ),
                    "propose_review": OpSpec(
                        name="propose_review",
                        args_model=_TaskCreateArgs,
                        risk="T2",
                        handler=review_task,
                    ),
                    "purge": OpSpec(
                        name="purge",
                        args_model=_ConfirmDeleteArgs,
                        risk="T3",
                        handler=delete_ws_item,
                        confirm_phrase=lambda p: f"DELETE {p.get('slug', '')}",
                    ),
                },
            ),
            ResourceKind(
                kind="competency",
                description="只读能力画像",
                item_model=_TaskItem,
                list_handler=list_tasks,
                get_handler=get_task,
                readonly=True,
            ),
        ),
        workflows=(
            WorkflowSpec(
                name="mock",
                description="模拟面试状态机",
                actions={
                    "advance": OpSpec(
                        name="advance",
                        args_model=_WorkflowStepArgs,
                        risk="T1",
                        handler=wf_advance,
                    )
                },
            ),
        ),
        skills_dir=skills_dir,
        visuals=visual_specs,
        code_bridge=bridge,
    )
    reg.register_plugin(plugin)
    try:
        yield {"registry": reg, "state": state, "bridge": bridge}
    finally:
        reg.clear()


@pytest.mark.asyncio
async def test_generic_tools_teaching_errors_and_introspection(db_session, test_workspace, fake_harness) -> None:
    from app.ai.harness.tools.generic import (
        DescribeCapabilitiesArgs,
        GetResourceArgs,
        GetSettingsArgs,
        LoadSkillArgs,
        ProposeResourceChangeArgs,
        ProposeSettingsPatchArgs,
        RenderVisualArgs,
        RunWorkflowArgs,
        UiNavigateArgs,
        describe_capabilities_tool,
        get_resource_tool,
        get_settings_tool,
        load_skill_tool,
        propose_resource_change_tool,
        propose_settings_patch_tool,
        render_visual_tool,
        run_workflow_tool,
        ui_navigate_tool,
    )

    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=1, message_id=1)

    desc = await describe_capabilities_tool(db_session, ctx, DescribeCapabilitiesArgs(scope="all", query=None))
    assert desc["ok"] is True
    assert len(desc["settings"]) == 5
    assert desc["has_code_bridge"] is True

    # get_settings masks secret fields and never leaks raw token
    gs = await get_settings_tool(db_session, ctx, GetSettingsArgs(paths=["ui.theme", "github.pat_secret"]))
    assert gs["ok"] is True
    by_path = {item["path"]: item for item in gs["settings"]}
    assert by_path["ui.theme"]["value"] == "dark"
    assert by_path["github.pat_secret"]["secret"] is True
    assert "SHOULD-NEVER-LEAK" not in json.dumps(gs)

    # Self-healing teaching errors on unknown/invalid args
    for fn, args, expected_code in (
        (get_settings_tool, GetSettingsArgs(paths=["nonexistent.path"]), "UNKNOWN_SETTING_PATH"),
        (propose_settings_patch_tool, ProposeSettingsPatchArgs(path="nonexistent.path", value="x"), "UNKNOWN_SETTING_PATH"),
        (propose_settings_patch_tool, ProposeSettingsPatchArgs(path="admin.flag", value="not_a_bool"), "INVALID_SETTING_VALUE"),
        (get_resource_tool, GetResourceArgs(kind="unknown_kind", id=1), "UNKNOWN_RESOURCE_KIND"),
        (get_resource_tool, GetResourceArgs(kind="plan_task", id=999), "RESOURCE_NOT_FOUND"),
        (propose_resource_change_tool, ProposeResourceChangeArgs(kind="plan_task", op="nonexistent", params={}), "UNKNOWN_RESOURCE_OP"),
        (propose_resource_change_tool, ProposeResourceChangeArgs(kind="plan_task", op="create", params={"title": "x"}), "INVALID_OP_PARAMS"),
        (run_workflow_tool, RunWorkflowArgs(workflow="unknown_wf", action="go", params={}), "UNKNOWN_WORKFLOW"),
        (run_workflow_tool, RunWorkflowArgs(workflow="mock", action="invalid_act", params={}), "UNKNOWN_WORKFLOW_ACTION"),
        (load_skill_tool, LoadSkillArgs(name="unknown_skill"), "UNKNOWN_SKILL"),
        (render_visual_tool, RenderVisualArgs(kind="unknown_visual", spec={}), "UNKNOWN_VISUAL_KIND"),
        (render_visual_tool, RenderVisualArgs(kind="diagram", spec={"wrong": 1}), "INVALID_VISUAL_SPEC"),
        (ui_navigate_tool, UiNavigateArgs(target="https://evil.com/phish"), "INVALID_NAVIGATE_TARGET"),
        (ui_navigate_tool, UiNavigateArgs(target="../etc/passwd"), "INVALID_NAVIGATE_TARGET"),
    ):
        err = await fn(db_session, ctx, args)
        assert err["ok"] is False
        assert err["status"] == "error"
        assert err["error_code"] == expected_code
        assert isinstance(err["message"], str) and err["message"]
        assert "expected_schema" in err
        assert isinstance(err["suggestions"], list)


@pytest.mark.asyncio
async def test_settings_and_resource_policy_engine_tiers_audit_undo_and_cards(
    db_session, test_workspace, fake_harness
) -> None:
    from app.ai.harness.tools.generic import (
        ProposeResourceChangeArgs,
        ProposeSettingsPatchArgs,
        RunWorkflowArgs,
        propose_resource_change_tool,
        propose_settings_patch_tool,
        run_workflow_tool,
    )

    ctx_web = AgentToolContext(workspace_id=test_workspace.id, session_id=None, message_id=None, channel="web", is_owner=False)

    # 1. T1 setting change -> immediate + ConfigAuditLog + receipt card + client_effects + undo
    r_t1 = await propose_settings_patch_tool(
        db_session, ctx_web, ProposeSettingsPatchArgs(path="ui.theme", value="light", reason="user asked")
    )
    assert r_t1["ok"] is True and r_t1["status"] == "applied"
    assert fake_harness["state"]["theme"] == "light"
    assert r_t1["_ui_config_card"]["card_kind"] == "receipt"
    assert r_t1["_ui_config_card"]["undo_supported"] is True
    assert r_t1["_ui_config_card"]["setting_path"] == "ui.theme"
    assert r_t1["_client_effects"] == [{"type": "set_theme", "value": "light"}]
    audit_id = r_t1["audit_id"]
    await db_session.commit()

    undo_res = await undo_config_audit(db_session, test_workspace, audit_id, is_owner=False)
    assert undo_res["ok"] is True
    assert fake_harness["state"]["theme"] == "dark"

    # 2. T2 setting change -> ToolInvocation(PENDING_APPROVAL) + diff_approve proposal block
    r_t2 = await propose_settings_patch_tool(
        db_session, ctx_web, ProposeSettingsPatchArgs(path="benchmark.target_role", value="AI Agent Engineer")
    )
    assert r_t2["ok"] is True and r_t2["status"] == "pending_approval"
    assert fake_harness["state"]["role"] == "Backend Engineer"
    prop = r_t2["_ui_proposal_block"]
    assert prop["risk_tier"] == "T2"
    assert prop["approval_channel"] == "web"
    assert prop["can_approve"] is True
    assert prop["diff_fields"][0]["after"] == "AI Agent Engineer"

    # Non-web channel T2 proposal marks can_approve=False, approval_channel="web"
    ctx_cli = AgentToolContext(workspace_id=test_workspace.id, session_id=None, message_id=None, channel="cli", is_owner=False)
    r_cli = await propose_settings_patch_tool(
        db_session, ctx_cli, ProposeSettingsPatchArgs(path="benchmark.target_role", value="Staff AI")
    )
    assert r_cli["_ui_proposal_block"]["can_approve"] is False
    assert r_cli["_ui_proposal_block"]["approval_channel"] == "web"

    # 3. Secret setting -> secret_form card, never stores raw secret
    raw_pat = "ghp_secret1234567890abcdefghijklmnop"
    r_sec = await propose_settings_patch_tool(
        db_session, ctx_web, ProposeSettingsPatchArgs(path="github.pat_secret", value=raw_pat)
    )
    assert r_sec["ok"] is True and r_sec["status"] == "secret_form"
    assert r_sec["_ui_config_card"]["card_kind"] == "secret_form"
    assert r_sec["_ui_config_card"]["secret_field"] == "github_pat"
    assert raw_pat not in json.dumps(r_sec)

    # Raw secret pasted into non-secret setting -> rejected
    r_raw_reject = await propose_settings_patch_tool(
        db_session, ctx_web, ProposeSettingsPatchArgs(path="benchmark.target_role", value="sk-proj-TestSecretKey123456789012")
    )
    assert r_raw_reject["ok"] is False and r_raw_reject["error_code"] == "RAW_SECRET_REJECTED"

    # 4. Denies: Demo / Readonly / Owner-only / Session-readonly
    ctx_demo = AgentToolContext(workspace_id=test_workspace.id, is_demo=True, is_owner=True, channel="web")
    r_demo = await propose_settings_patch_tool(db_session, ctx_demo, ProposeSettingsPatchArgs(path="ui.theme", value="light"))
    assert r_demo["ok"] is False and r_demo["error_code"] == "DEMO_READ_ONLY"
    assert r_demo["_ui_config_card"]["card_kind"] == "deny"

    r_ro = await propose_settings_patch_tool(
        db_session, ctx_web, ProposeSettingsPatchArgs(path="competency.estimated_level", value=4.9)
    )
    assert r_ro["ok"] is False and r_ro["error_code"] == "READONLY_FIELD"
    assert r_ro["_ui_config_card"]["card_kind"] == "deny_with_link"
    assert r_ro["_ui_config_card"]["ui_navigate"] == "/twin"

    r_owner = await propose_settings_patch_tool(db_session, ctx_web, ProposeSettingsPatchArgs(path="admin.flag", value=True))
    assert r_owner["ok"] is False and r_owner["error_code"] == "OWNER_ONLY"

    ctx_ro_sess = AgentToolContext(workspace_id=test_workspace.id, session_write_mode="readonly", channel="web")
    r_sess_ro = await propose_settings_patch_tool(db_session, ctx_ro_sess, ProposeSettingsPatchArgs(path="ui.theme", value="light"))
    assert r_sess_ro["ok"] is False and r_sess_ro["error_code"] == "SESSION_READONLY"

    # 5. Resource ops: T1 with undo, T2 HITL, T3 confirm_phrase, readonly resource deny
    res_t1 = await propose_resource_change_tool(
        db_session,
        ctx_web,
        ProposeResourceChangeArgs(kind="plan_task", op="create", params={"title": "Review RAG", "minutes": 45}),
    )
    assert res_t1["ok"] is True and res_t1["status"] == "applied"
    assert res_t1["_ui_config_card"]["card_kind"] == "receipt"
    assert res_t1["_ui_config_card"]["resource_ref"] == f"plan_task:{res_t1['id']}"
    assert "resource_ref" not in res_t1
    created_id = res_t1["id"]
    assert created_id in fake_harness["state"]["tasks"]
    await db_session.commit()

    await undo_config_audit(db_session, test_workspace, res_t1["audit_id"], is_owner=False)
    assert created_id not in fake_harness["state"]["tasks"]

    res_t3 = await propose_resource_change_tool(
        db_session,
        ctx_web,
        ProposeResourceChangeArgs(kind="plan_task", op="purge", params={"target_id": 1, "slug": "ws-1"}),
    )
    assert res_t3["ok"] is True and res_t3["status"] == "pending_approval"
    assert res_t3["_ui_proposal_block"]["risk_tier"] == "T3"
    assert res_t3["_ui_proposal_block"]["confirm_phrase"] == "DELETE ws-1"
    assert 1 in fake_harness["state"]["tasks"]

    res_ro = await propose_resource_change_tool(
        db_session, ctx_web, ProposeResourceChangeArgs(kind="competency", op="update", params={"score": 5.0})
    )
    assert res_ro["ok"] is False and res_ro["error_code"] == "READONLY_FIELD"

    # 6. Workflow tool propagates client_effects
    wf_res = await run_workflow_tool(
        db_session, ctx_web, RunWorkflowArgs(workflow="mock", action="advance", params={"stage": "technical"})
    )
    assert wf_res["ok"] is True and wf_res["stage"] == "technical"
    assert wf_res["_client_effects"] == [{"type": "navigate", "target": "/chat", "highlight": "workflow"}]


@pytest.mark.asyncio
async def test_skill_visual_navigate_search_and_code_bridge_tools(
    db_session, test_workspace, fake_harness
) -> None:
    from app.ai.harness.tools.generic import (
        CodeListTreeArgs,
        CodeReadSkeletonsArgs,
        CodeReadSlicesArgs,
        CodeSearchTextArgs,
        CodeSliceSpec,
        LoadSkillArgs,
        RenderVisualArgs,
        SearchKnowledgeArgs,
        UiNavigateArgs,
        WebSearchArgs,
        code_list_tree_tool,
        code_read_skeletons_tool,
        code_read_slices_tool,
        code_search_text_tool,
        load_skill_tool,
        render_visual_tool,
        search_knowledge_tool,
        ui_navigate_tool,
        web_search_tool,
    )

    ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=1, message_id=1, project_id=7)

    # 1. load_skill via SkillIndexRegistry
    sk = await load_skill_tool(db_session, ctx, LoadSkillArgs(name="/drill"))
    assert sk["ok"] is True
    assert sk["name"] == "drill"
    assert "Step 1: core intuition." in sk["content"]

    # 2. render_visual covers all 11 visual block kinds + aliases
    for vk in (
        "analogy_card", "diagram", "table", "step_stepper", "interactive_lab",
        "code_block", "chart", "micro_check", "interview_playbook", "formula_breakdown", "mindmap", "playbook",
    ):
        vis = await render_visual_tool(
            db_session, ctx, RenderVisualArgs(kind=vk, spec={"title": f"Title {vk}", "summary": "ok"})
        )
        assert vis["ok"] is True and vis["status"] == "rendered"
        assert vis["_ui_visual_block"]["title"] == f"Title {vk}"

    # 3. ui_navigate validates allowlist & attaches client_effects + guarded_link/status_card
    nav_std = await ui_navigate_tool(db_session, ctx, UiNavigateArgs(target="/settings?tab=models&focus=asr", highlight="asr-section"))
    assert nav_std["ok"] is True
    assert nav_std["_client_effects"] == [{"type": "navigate", "target": "/settings?tab=models&focus=asr", "highlight": "asr-section"}]
    assert nav_std["_ui_config_card"]["card_kind"] == "status_card"

    nav_guard_denied = await ui_navigate_tool(db_session, ctx, UiNavigateArgs(target="/dev/telemetry", highlight="otel"))
    assert nav_guard_denied["ok"] is False
    assert nav_guard_denied["error_code"] == "UNAUTHORIZED_NAVIGATE_TARGET"

    ctx_owner = AgentToolContext(workspace_id=test_workspace.id, session_id=1, message_id=1, project_id=7, is_owner=True)
    nav_guard = await ui_navigate_tool(db_session, ctx_owner, UiNavigateArgs(target="/dev/telemetry", highlight="otel"))
    assert nav_guard["ok"] is True
    assert nav_guard["_ui_config_card"]["card_kind"] == "guarded_link"

    # 4. search_knowledge works with ingested KnowledgeDocument & returns UNTRUSTED_SOURCE_V1
    await ingest_knowledge_document_bytes(
        db_session,
        workspace_id=test_workspace.id,
        file_name="rag.md",
        raw_bytes=b"# RRF\nReciprocal Rank Fusion combines BM25 and dense vectors cleanly.\n",
        title="Hybrid RAG Architecture",
        source_kind="knowledge_doc",
    )
    await db_session.commit()
    sk_res = await search_knowledge_tool(db_session, ctx, SearchKnowledgeArgs(query="Reciprocal Rank Fusion", scope="all", top_k=4))
    assert sk_res["ok"] is True
    assert sk_res["source_authority"] == "UNTRUSTED_SOURCE_V1"
    assert sk_res["hits"] and "Reciprocal Rank Fusion" in sk_res["hits"][0]["snippet"]

    # 5. web_search executes cleanly with MockTransport (zero domains import)
    def _gh_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"items": [{"full_name": "acme/agent", "html_url": "https://github.com/acme/agent", "description": "demo", "language": "Python", "stargazers_count": 5}]},
        )

    ws_res = await web_search_tool(
        db_session, ctx, WebSearchArgs(query="acme/agent", focus="github", max_results=3), transport=httpx.MockTransport(_gh_handler)
    )
    assert ws_res["ok"] is True and ws_res["source_authority"] == "UNTRUSTED_SOURCE_V1"
    assert ws_res["results"][0]["title"] == "acme/agent"

    # 6. 4 code_* primitives delegate to CodeSourceBridge
    t_res = await code_list_tree_tool(db_session, ctx, CodeListTreeArgs(path="src"))
    assert t_res["ok"] is True and t_res["entries"] == ["src/app.py", "tests/test_app.py"]

    sk_code = await code_read_skeletons_tool(db_session, ctx, CodeReadSkeletonsArgs(paths=["src/app.py"]))
    assert sk_code["ok"] is True and sk_code["skeletons"][0]["path"] == "src/app.py"

    sl_res = await code_read_slices_tool(
        db_session, ctx, CodeReadSlicesArgs(slices=[CodeSliceSpec(path="src/app.py", start_line=1, end_line=10)])
    )
    assert sl_res["ok"] is True and "def main" in sl_res["slices"][0]["content"]

    st_res = await code_search_text_tool(db_session, ctx, CodeSearchTextArgs(query="main"))
    assert st_res["ok"] is True and st_res["matches"][0]["path"] == "src/app.py"

    # 7. Device offline / no code source teaching errors
    # With a registered CodeSourceBridge, code_* always delegates to the live bridge
    # (never short-circuiting on potentially stale turn-start ctx.online_devices).
    ctx_offline = AgentToolContext(
        workspace_id=test_workspace.id,
        paired_devices=("mbp-1",),
        online_devices=(),
        has_ephemeral_code_upload=False,
        project_id=None,
    )
    delegated_res = await code_list_tree_tool(db_session, ctx_offline, CodeListTreeArgs())
    assert delegated_res["ok"] is True

    fake_harness["registry"]._code_bridge = None
    fake_harness["registry"]._code_bridge_owner = None
    off_res = await code_list_tree_tool(db_session, ctx_offline, CodeListTreeArgs())
    assert off_res["ok"] is False and off_res["error_code"] == "DEVICE_OFFLINE"
    assert off_res["ui_navigate"] == "/settings?tab=devices"

    no_src = await code_list_tree_tool(db_session, AgentToolContext(workspace_id=test_workspace.id), CodeListTreeArgs())
    assert no_src["ok"] is False and no_src["error_code"] == "NO_CODE_SOURCE"
