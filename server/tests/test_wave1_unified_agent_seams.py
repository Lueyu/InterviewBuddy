"""Wave 1 Unified Agent & Edge WSS Seam Tests (Track B).

Verifies:
- Strict zero-cloud source & offline fail-closed for repo `import_url` (zero cloud HTTP, zero empty-shell Project)
- Live WSS `repo_resolve_or_fetch` import -> Project persistence + session bind + in-turn ReAct `ctx.project_id` update
- `ProjectCodeSourceBridge` never short-circuits on `file_tree_sample=[]`, routes all 4 code ops to exact WSS RPCs,
  falls back cleanly for legacy v1 daemons (`read_symbol_slice` / `fast_search`), and fails closed offline
- `run_readonly_command` synchronous WSS execution, offline fail-closed, and v1 `DAEMON_UPGRADE_REQUIRED`
- `EdgeWsHub` v2 `hello`/`roots_sync`/`notify_drain_tasks`/`get_workspace_live_telemetry` & dynamic turn tail
- Cold-start constant toolset (0 projects, 0 paired devices) + legacy v1 pin upgrade + consulting pack exclusion
- Outer/inner timeout alignment & scrubbed exception details in `react_helpers`
- Static producer<->consumer audit: zero stale `interviewbuddy agent` strings in `server/app/`
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.harness.contracts import PackContract, RuntimeCapabilities
from app.ai.harness.loop import BoundedReActBudget, run_bounded_react_loop
from app.ai.harness.loop.react_helpers import execute_single_agent_tool
from app.ai.harness.subagents.project_deep_dive import PROJECT_DEEP_DIVE_TOOL_SPEC
from app.ai.harness.tools import AgentToolContext, AgentToolSpec, StrictToolArgs
from app.ai.harness.tools.generic.code_tools import (
    CODE_LIST_TREE_SPEC,
    CODE_READ_SKELETONS_SPEC,
    CODE_READ_SLICES_SPEC,
    CODE_SEARCH_TEXT_SPEC,
    CodeListTreeArgs,
    CodeReadSlicesArgs,
    CodeSliceSpec,
    code_list_tree_tool,
    code_read_slices_tool,
)
from app.ai.harness.tools.generic.exec_tools import (
    RUN_READONLY_COMMAND_SPEC,
    SANDBOX_RUN_SPEC,
    RunReadonlyCommandArgs,
    SandboxRunArgs,
    run_readonly_command_tool,
    sandbox_run_tool,
)
from app.ai.harness.tools.generic.resource_tools import (
    PROPOSE_RESOURCE_CHANGE_SPEC,
    ProposeResourceChangeArgs,
    propose_resource_change_tool,
)
from app.ai.harness.tools.generic.workflow_tool import RUN_WORKFLOW_SPEC
from app.ai.harness.tools.toolset import MAX_TOOLS_PER_SESSION, ToolsetComposer
from app.ai.llm.adapter import LLMCallResult, ToolCallItem
from app.domains.devices.service import enqueue_device_task, load_turn_device_context
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.devices.ws_protocol import LEGACY_V1_RPC_METHODS, VALID_RPC_METHODS
from app.domains.project.code_bridge import ProjectCodeSourceBridge
from app.domains.project.import_persistence import upsert_scanned_project_and_memories
from app.domains.project.plugin import ProjectImportUrlArgs, import_url_op
from app.domains.study.coach_contract import apply_device_status_context
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.models import ConfigAuditLog, Device, MemoryItem, Project, StudySession


async def _register_mock_ws_device(
    *,
    device_id: int,
    workspace_id: int,
    rpc_handler,
    rpc_methods: list[str] | None = None,
    protocol_version: int = 2,
    authorized_roots: list[str] | None = None,
    managed_repos: list[str] | None = None,
):
    hub = get_edge_ws_hub()
    sent_frames: list[dict[str, Any]] = []

    async def _send_json(frame: dict[str, Any]) -> None:
        sent_frames.append(frame)
        if frame.get("type") == "rpc_request":
            reply = rpc_handler(frame["method"], frame.get("params") or {})
            if reply.get("_error"):
                hub.handle_rpc_frame(
                    device_id,
                    {
                        "type": "rpc_error",
                        "request_id": frame["request_id"],
                        "error_code": reply.get("error_code", "EDGE_RPC_ERROR"),
                        "message": reply.get("message", "mock error"),
                    },
                )
            else:
                hub.handle_rpc_frame(
                    device_id,
                    {
                        "type": "rpc_result",
                        "request_id": frame["request_id"],
                        "result": reply,
                    },
                )

    async def _close_ws(_code: int, _reason: str) -> None:
        return None

    conn = await hub.register_connection(
        device_id=device_id,
        workspace_id=workspace_id,
        account_id=None,
        device_name=f"edge-{device_id}",
        send_json=_send_json,
        close_ws=_close_ws,
    )
    hello_payload: dict[str, Any] = {
        "capabilities": ["source_disclosure_v1"],
        "protocol_version": protocol_version,
        "policy_mode": "workspace",
        "authorized_roots": authorized_roots if authorized_roots is not None else ["/repos/demo"],
        "managed_repos": managed_repos if managed_repos is not None else ["demo-repo"],
    }
    if rpc_methods is not None:
        hello_payload["rpc_methods"] = rpc_methods
    await hub.handle_hello(device_id, hello_payload)
    return conn, sent_frames


@pytest.mark.asyncio
async def test_import_url_code_repo_offline_fail_closed_zero_cloud_fetch(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.domains.project import plugin as proj_plugin

    bootstrap_all_plugins(reset=True)
    hub = get_edge_ws_hub()
    hub.clear()

    async def _forbid_cloud_scan(*_a, **_kw):
        raise AssertionError("Cloud scanner MUST NEVER be invoked for code_repo when Edge WSS is offline!")

    monkeypatch.setattr(proj_plugin, "scan_external_project_url", _forbid_cloud_scan)

    # 1. Unpaired workspace -> DEVICE_REQUIRED, zero Project rows, zero ConfigAuditLog rows
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")
    res_unpaired = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="project",
            op="import_url",
            params={"url": "https://github.com/Lueyu/demo-agent"},
        ),
    )
    assert res_unpaired["ok"] is False
    assert res_unpaired["status"] == "error"
    assert res_unpaired["error_code"] == "DEVICE_REQUIRED"
    assert res_unpaired["source_ready"] is False
    assert res_unpaired["ui_navigate"] == "/settings?tab=devices"
    assert "audit_id" not in res_unpaired

    projs = (await db_session.scalars(select(Project).where(Project.workspace_id == test_workspace.id))).all()
    assert projs == []
    audits = (await db_session.scalars(select(ConfigAuditLog).where(ConfigAuditLog.workspace_id == test_workspace.id))).all()
    assert audits == []

    # 2. Paired device exists in DB, but NO live WSS connection -> DEVICE_OFFLINE, still zero Project rows
    dev = Device(
        workspace_id=test_workspace.id,
        name="offline-laptop",
        token_prefix=f"ib_dev_{uuid4().hex[:8]}",
        token_hash=uuid4().hex * 2,
        scopes_json=["tasks:pull", "tasks:report"],
        capabilities_json=["codekit", "wss"],
    )
    db_session.add(dev)
    await db_session.flush()

    res_offline = await import_url_op(
        db_session,
        ctx,
        ProjectImportUrlArgs(url="https://github.com/Lueyu/demo-agent"),
    )
    assert res_offline["ok"] is False
    assert res_offline["error_code"] == "DEVICE_OFFLINE"
    assert "interviewbuddy daemon start" in " ".join(res_offline["suggestions"])
    projs_after = (await db_session.scalars(select(Project).where(Project.workspace_id == test_workspace.id))).all()
    assert projs_after == []


@pytest.mark.asyncio
@pytest.mark.parametrize('deployment_profile', ['self_hosted', 'cloud'])
async def test_import_url_online_wss_and_same_turn_react_auto_binds_project(
    db_session, test_workspace, monkeypatch, deployment_profile
) -> None:
    monkeypatch.setenv('DEPLOYMENT_PROFILE', deployment_profile)
    from test_project_card_import import _make_valid_card
    card = _make_valid_card(card_id='cold-start-card', commit_sha='deadbeef12345678')
    card['repo']['name'] = 'careerpilot-demo'
    card['summary'] = 'FastAPI agent runtime with WSS bridge.'
    bootstrap_all_plugins(reset=True)
    hub = get_edge_ws_hub()
    hub.clear()

    sess = StudySession(workspace_id=test_workspace.id, title="Cold Start Import", context={})
    db_session.add(sess)
    await db_session.commit()
    sess_id = int(sess.id)

    rpc_calls: list[tuple[str, dict[str, Any]]] = []

    def _rpc_handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        rpc_calls.append((method, params))
        if method == "repo_resolve_or_fetch_v2":
            assert params["transfer_scope"] == ("source" if deployment_profile == "self_hosted" else "evidence_card")
            return {
                "transfer_scope": params["transfer_scope"],
                "project_card": card,
                "repo_alias": "careerpilot-demo",
                "name": "careerpilot-demo",
                "branch": "main",
                "commit_sha": "deadbeef12345678",
                "source_origin": "edge_managed_clone",
                "file_tree": ["app/main.py", "app/router.py", "README.md"],
                "stack_hints": ["Python", "FastAPI"],
                "summary": "FastAPI agent runtime with WSS bridge.",
            }
        if method == "list_tree":
            assert params.get("repo") == "careerpilot-demo"
            return {"entries": [{"path": "app/main.py"}, {"path": "app/router.py"}]}
        if method == "read_slices":
            assert params.get("repo") == "careerpilot-demo"
            return {
                "slices": [
                    {
                        "path": "app/main.py",
                        "found": True,
                        "start_line": 1,
                        "end_line": 3,
                        "content": "1: from fastapi import FastAPI\n2: app = FastAPI()\n",
                    }
                ]
            }
        return {"_error": True, "error_code": "UNEXPECTED_METHOD", "message": method}

    try:
        conn, _frames = await _register_mock_ws_device(
            device_id=501,
            workspace_id=test_workspace.id,
            rpc_handler=_rpc_handler,
            rpc_methods=sorted(VALID_RPC_METHODS),
        )

        # Drive real BoundedReActLoop from a cold-start context (project_id=None):
        # Round 1: import_url -> auto-binds ctx.project_id in-loop AND persists StudySession.context
        # Round 2: code_list_tree + code_read_slices WITHOUT passing explicit `repo` -> resolves newly imported project!
        composer = ToolsetComposer()
        tools = composer.compose(RuntimeCapabilities(web_search_enabled=False))
        factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
        ctx = AgentToolContext(workspace_id=test_workspace.id, session_id=sess.id, project_id=None, channel="web")

        initial = LLMCallResult(
            ok=True,
            content="",
            tool_calls=(
                ToolCallItem(
                    id="tc-import-1",
                    name="propose_resource_change",
                    arguments=json.dumps(
                        {
                            "kind": "project",
                            "op": "import_url",
                            "params": {"url": "https://github.com/Lueyu/careerpilot-demo"},
                        }
                    ),
                ),
            ),
            finish_reason="tool_calls",
            usage={"total_tokens": 120},
        )

        async def _llm_caller(msgs, _tools, _tc, round_no: int) -> LLMCallResult:
            if round_no == 1:
                return LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=(
                        ToolCallItem(id="tc-tree-2", name="code_list_tree", arguments=json.dumps({})),
                        ToolCallItem(
                            id="tc-slice-3",
                            name="code_read_slices",
                            arguments=json.dumps({"slices": [{"path": "app/main.py", "start_line": 1, "end_line": 3}]}),
                        ),
                    ),
                    finish_reason="tool_calls",
                    usage={"total_tokens": 140},
                )
            return LLMCallResult(
                ok=True,
                content="已导入 careerpilot-demo 并读取 app/main.py:1-2。" if deployment_profile == "self_hosted" else "已导入脱敏证据卡，源码片段仅限自托管会话。",
                tool_calls=(),
                finish_reason="stop",
                usage={"total_tokens": 100},
            )

        outcome = await run_bounded_react_loop(
            initial_result=initial,
            base_messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "导入并分析仓库"}],
            tools=tools,
            llm_caller=_llm_caller,
            session_factory=factory,
            ctx=ctx,
            budget=BoundedReActBudget(),
        )
        assert outcome.stop_reason == "completed"
        assert [m for m, _p in rpc_calls] == (["repo_resolve_or_fetch_v2", "list_tree", "read_slices"] if deployment_profile == "self_hosted" else ["repo_resolve_or_fetch_v2"])
        if deployment_profile == "cloud":
            assert outcome.steps[-1].error_code == "unknown_or_forbidden_tool"
        else:
            assert all(step.status != "error" for step in outcome.steps)
        assert outcome.steps[0].imported_project_id is not None

        imported_pid = outcome.steps[0].imported_project_id
        db_session.expire_all()
        proj_row = await db_session.get(Project, imported_pid)
        assert proj_row is not None
        assert proj_row.status == "SUCCESS"
        assert proj_row.last_seen_sha == "deadbeef12345678"
        assert proj_row.meta["fetch_status"] == "live_edge"
        assert proj_row.meta["source_ready"] is True
        assert proj_row.meta["repo_alias"] == "careerpilot-demo"
        assert proj_row.meta["file_tree_sample"] == ["app/main.py", "app/router.py", "README.md"]

        sess_row = await db_session.get(StudySession, sess_id)
        assert sess_row is not None
        assert sess_row.context["project_id"] == imported_pid
        assert sess_row.context["last_imported_project_id"] == imported_pid

        hub.unregister_connection(501, conn.conn_token)
    finally:
        hub.clear()


@pytest.mark.asyncio
async def test_code_bridge_empty_file_tree_sample_never_short_circuits_and_routes_exact_rpcs(
    db_session, test_workspace, monkeypatch
) -> None:
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    hub = get_edge_ws_hub()
    hub.clear()

    # Project with empty `file_tree_sample=[]` MUST NOT short-circuit to ok=True, entries=[]!
    proj = Project(
        workspace_id=test_workspace.id,
        name="EmptyShell",
        repo_url="https://github.com/Lueyu/empty-shell",
        owner="Lueyu",
        repo="empty-shell",
        branch="main",
        status="PARTIAL",
        meta={"file_tree_sample": [], "repo_alias": "empty-shell-alias"},
    )
    db_session.add(proj)
    await db_session.flush()

    bridge = ProjectCodeSourceBridge()
    ctx = SimpleNamespace(workspace_id=test_workspace.id, session_id=None, project_id=proj.id, account_id=None)
    with pytest.raises(ValueError, match="150"):
        await bridge.read_slices(db_session, ctx, slices=[{"path": "src/app.py", "start_line": 8, "end_line": 158}])

    # 1. Offline -> MUST fail closed (NOT ok=True, entries=[])!
    res_off = await bridge.list_tree(db_session, ctx)
    assert res_off["ok"] is False
    assert res_off["error_code"] == "DEVICE_REQUIRED"
    assert res_off["entries"] == []

    # 2. Online v2 daemon -> exact RPC methods invoked with resolved repo_alias
    seen_methods: list[tuple[str, dict[str, Any]]] = []

    def _v2_handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        seen_methods.append((method, params))
        if method == "list_tree":
            return {"entries": [{"path": "src/app.py"}]}
        if method == "read_skeletons":
            return {"skeletons": [{"path": "src/app.py", "symbols": ["main"]}]}
        if method == "read_slices":
            return {"slices": [
                {"path": "src/app.py", "start_line": 3, "end_line": 6, "content": "def main():\n\n    pass\n"},
                {"path": "src/other.py", "start_line": 1, "end_line": 4, "content": "[redacted]"},
            ]}
        if method == "search_text":
            return {"matches": [{"path": "src/app.py", "line": 1, "excerpt": "def main(): pass"}]}
        return {"_error": True, "error_code": "BAD"}

    try:
        conn_v2, _ = await _register_mock_ws_device(
            device_id=601,
            workspace_id=test_workspace.id,
            rpc_handler=_v2_handler,
            rpc_methods=sorted(VALID_RPC_METHODS),
        )
        t_res = await bridge.list_tree(db_session, ctx)
        assert t_res["ok"] is True and t_res["entries"] == [{"path": "src/app.py"}]
        sk_res = await bridge.read_skeletons(db_session, ctx, paths=["src/app.py"])
        assert sk_res["ok"] is True and sk_res["skeletons"][0]["symbols"] == ["main"]
        sl_res = await bridge.read_slices(db_session, ctx, slices=[
            {"path": "src/app.py", "start_line": 3, "end_line": 10},
            {"path": "src/other.py", "start_line": 1, "end_line": 4},
        ])
        assert sl_res["ok"] is True
        assert sl_res["slices"][0]["content"] == "3: def main():\n4: \n5:     pass\n6: "
        assert sl_res["slices"][1]["content"] == "[redacted]"
        sr_res = await bridge.search_text(db_session, ctx, query="main")
        assert sr_res["ok"] is True and len(sr_res["matches"]) == 1
        assert [m for m, _p in seen_methods] == ["list_tree", "read_skeletons", "read_slices", "search_text"]
        assert all(p.get("repo") == "empty-shell-alias" for _m, p in seen_methods)
        hub.unregister_connection(601, conn_v2.conn_token)

        # 3. Legacy v1 daemon (omits rpc_methods -> defaults to LEGACY_V1_RPC_METHODS):
        #    - read_slices gracefully falls back to read_symbol_slice
        #    - search_text gracefully falls back to fast_search
        #    - list_tree & run_readonly_command return DAEMON_UPGRADE_REQUIRED
        v1_methods: list[str] = []

        def _v1_handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
            v1_methods.append(method)
            if method == "read_symbol_slice":
                if params["start_line"] == 9:
                    return {"path": params["path"], "start_line": 9, "end_line": 9, "content": "    return True"}
                return {"path": params["path"], "content": "1: legacy slice"}
            if method == "fast_search":
                assert params["query"] == "main"
                return {"matches": [{"path": "src/app.py", "line": 1, "excerpt": "main"}]}
            return {"_error": True, "error_code": "UNEXPECTED"}

        conn_v1, _ = await _register_mock_ws_device(
            device_id=602,
            workspace_id=test_workspace.id,
            rpc_handler=_v1_handler,
            rpc_methods=None,  # Legacy v1 hello omits rpc_methods
            protocol_version=1,
        )
        assert conn_v1.rpc_methods == list(LEGACY_V1_RPC_METHODS)

        v1_tree = await bridge.list_tree(db_session, ctx)
        assert v1_tree["ok"] is False and v1_tree["error_code"] == "DAEMON_UPGRADE_REQUIRED"

        v1_slice = await bridge.read_slices(db_session, ctx, slices=[
            {"path": "src/app.py", "start_line": 1, "end_line": 5},
            {"path": "src/app.py", "start_line": 9, "end_line": 9},
        ])
        assert v1_slice["ok"] is True and v1_slice["slices"][0]["content"] == "1: legacy slice"
        assert v1_slice["slices"][1]["content"] == "9:     return True"

        v1_search = await bridge.search_text(db_session, ctx, query="main")
        assert v1_search["ok"] is True and len(v1_search["matches"]) == 1
        assert v1_methods == ["read_symbol_slice", "read_symbol_slice", "fast_search"]

        ro_v1 = await run_readonly_command_tool(
            db_session,
            AgentToolContext(
                workspace_id=test_workspace.id,
                paired_devices=("602",),
                online_devices=("602",),
                device_capabilities=frozenset({"readonly_exec"}),
            ),
            RunReadonlyCommandArgs(repo="empty-shell-alias", argv=["git", "log", "-n", "1"]),
        )
        assert ro_v1["ok"] is False and ro_v1["error_code"] == "DAEMON_UPGRADE_REQUIRED"
        hub.unregister_connection(602, conn_v1.conn_token)
    finally:
        hub.clear()


@pytest.mark.asyncio
async def test_edge_ws_roots_sync_drain_tasks_and_live_telemetry_tail(db_session, test_workspace, monkeypatch) -> None:
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    hub = get_edge_ws_hub()
    hub.clear()

    dev = Device(
        workspace_id=test_workspace.id,
        name="workstation-ws",
        token_prefix=f"ib_dev_{uuid4().hex[:8]}",
        token_hash=uuid4().hex * 2,
        scopes_json=["tasks:pull", "tasks:report"],
        capabilities_json=["codekit", "wss", "source_disclosure_v1"],
    )
    db_session.add(dev)
    await db_session.flush()
    ws_id = int(test_workspace.id)
    dev_id = int(dev.id)

    try:
        conn, sent_frames = await _register_mock_ws_device(
            device_id=dev_id,
            workspace_id=ws_id,
            rpc_handler=lambda _m, _p: {},
            rpc_methods=sorted(VALID_RPC_METHODS),
            authorized_roots=["/work/alpha"],
            managed_repos=["alpha"],
        )

        # roots_sync updates live telemetry immediately
        synced = hub.handle_roots_sync(
            dev_id,
            {"authorized_roots": ["/work/alpha", "/work/beta"], "managed_repos": ["alpha", "beta"], "policy_mode": "global"},
        )
        assert synced["policy_mode"] == "global"
        assert synced["managed_repos"] == ["alpha", "beta"]

        # P0-4: enqueue_device_task MUST NOT send `drain_tasks` before commit (avoids READ COMMITTED race)!
        await enqueue_device_task(
            db_session,
            workspace_id=ws_id,
            account_id=None,
            kind="knowledge.search",
            params={"query": "hybrid rag"},
            device_id=dev_id,
        )
        await asyncio.sleep(0)
        assert not any(f.get("type") == "drain_tasks" for f in sent_frames), "drain_tasks must wait until after commit!"

        await db_session.commit()
        await asyncio.sleep(0.02)
        drain_count_after_commit = sum(1 for f in sent_frames if f.get("type") == "drain_tasks")
        assert drain_count_after_commit == 1

        # Rolled-back enqueue MUST NOT emit any `drain_tasks` notification
        await enqueue_device_task(
            db_session,
            workspace_id=ws_id,
            account_id=None,
            kind="knowledge.search",
            params={"query": "rolled back"},
            device_id=dev_id,
        )
        await db_session.rollback()
        await asyncio.sleep(0.02)
        assert sum(1 for f in sent_frames if f.get("type") == "drain_tasks") == 1

        # load_turn_device_context + apply_device_status_context propagate live WSS telemetry into dynamic tail
        dev_ctx = await load_turn_device_context(
            db_session, workspace_id=ws_id, account_id=None, is_demo=False, sess_ctx={}
        )
        assert dev_ctx["online_wss"] is True
        assert str(dev_id) in dev_ctx["online_devices"]
        assert dev_ctx["policy_mode"] == "global"
        assert dev_ctx["managed_repos"] == ["alpha", "beta"]
        assert "repo_resolve_or_fetch_v2" in dev_ctx["rpc_methods"]

        req_data: dict[str, Any] = {}
        directives: dict[str, Any] = {}
        apply_device_status_context(dev_ctx, req_data, directives)
        assert req_data["device_status"]["online_wss"] is True
        assert req_data["device_status"]["managed_repos"] == ["alpha", "beta"]
        assert "Local Edge WSS daemon ONLINE" in directives["device_status_notice"]

        hub.unregister_connection(dev_id, conn.conn_token)
    finally:
        hub.clear()


@pytest.mark.parametrize("override", [
    {"start_line": True}, {"start_line": 0}, {"end_line": "1"}, {"end_line": 0}, {"content": ""},
    {"content": None}, {"found": False}, {"excerpt_omitted": True}, {"content": "a\nb"},
])
def test_device_slice_never_assigns_an_unverified_line_number(override: dict) -> None:
    from app.domains.project.code_bridge import _number_device_slice

    item = {"start_line": 1, "end_line": 1, "content": "return", **override}
    assert _number_device_slice(item) is item


def test_slice_limit_counts_both_endpoints() -> None:
    from app.ai.harness.tools.generic.code_tools import CodeSliceSpec

    CodeSliceSpec(path="src/app.py", start_line=8, end_line=157)
    with pytest.raises(ValueError, match="150"):
        CodeSliceSpec(path="src/app.py", start_line=8, end_line=158)


def test_cold_start_constant_toolset_and_legacy_v1_pin_upgrade(self_hosted_source_runtime) -> None:
    composer = ToolsetComposer()
    assert MAX_TOOLS_PER_SESSION == 19

    # Cold-start turn 1 (0 projects, 0 paired devices) -> code_* + run_readonly_command ALREADY present
    sess_ctx: dict[str, Any] = {}
    rt_t1 = RuntimeCapabilities(web_search_enabled=False, bound_project_id=None, paired_devices=())
    rt_t2 = RuntimeCapabilities(web_search_enabled=False, bound_project_id=99, paired_devices=("dev-1",))

    t1, fp1 = composer.pin_session_toolset(sess_ctx, rt_t1)
    t2, fp2 = composer.pin_session_toolset(sess_ctx, rt_t2)
    names_t1 = [t["function"]["name"] for t in t1]
    assert {"code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text", "run_readonly_command"} <= set(names_t1)
    assert fp1 == fp2
    assert json.dumps(t1, sort_keys=True) == json.dumps(t2, sort_keys=True)

    # Legacy v1 pinned session (like old chat/409 with code=False, paired=False) upgrades automatically to schema_v=2
    legacy_ctx: dict[str, Any] = {
        "toolset_pinned_flags": {"web": False, "code": False, "paired": False, "docker": False},
    }
    upgraded_tools, _ = composer.pin_session_toolset(legacy_ctx, rt_t1)
    upgraded_names = [t["function"]["name"] for t in upgraded_tools]
    assert "code_list_tree" in upgraded_names
    assert "run_readonly_command" in upgraded_names
    assert legacy_ctx["toolset_pinned_flags"]["schema_v"] == 2

    # Consulting pack without repo_scan MUST STILL exclude code_* and run_readonly_command
    consulting = PackContract(id="management-consulting", capabilities=frozenset(), ui_capabilities={"repo_scan": False})
    c_tools = composer.compose(rt_t2, pack=consulting)
    c_names = [t["function"]["name"] for t in c_tools]
    assert not any(n.startswith("code_") for n in c_names)
    assert "run_readonly_command" not in c_names


@pytest.mark.asyncio
async def test_timeout_alignment_exception_message_scrubbing_and_honest_persistence(
    db_session, test_workspace
) -> None:
    # 1. Outer/inner timeout alignment (including ask-mode 65s WSS approval ceiling >= 75s)
    assert PROJECT_DEEP_DIVE_TOOL_SPEC.timeout_seconds is not None and PROJECT_DEEP_DIVE_TOOL_SPEC.timeout_seconds > 90.0
    assert PROPOSE_RESOURCE_CHANGE_SPEC.timeout_seconds is not None and PROPOSE_RESOURCE_CHANGE_SPEC.timeout_seconds >= 95.0
    assert RUN_WORKFLOW_SPEC.timeout_seconds is not None and RUN_WORKFLOW_SPEC.timeout_seconds >= 95.0
    for spec in (
        CODE_LIST_TREE_SPEC,
        CODE_READ_SKELETONS_SPEC,
        CODE_READ_SLICES_SPEC,
        CODE_SEARCH_TEXT_SPEC,
        RUN_READONLY_COMMAND_SPEC,
        SANDBOX_RUN_SPEC,
    ):
        assert spec.timeout_seconds is not None and spec.timeout_seconds >= 75.0, spec.name

    # 2. `execute_single_agent_tool` surfaces scrubbed exception message alongside reason
    class _BoomArgs(StrictToolArgs):
        x: str = "a"

    async def _boom_handler(_s, _c, _a):
        raise RuntimeError("Upstream rejected token sk-proj-SecretKeyValue1234567890abcdef during repo fetch")

    boom_spec = AgentToolSpec(
        name="boom_tool",
        description="test",
        args_model=_BoomArgs,
        side_effect_level="READ_ONLY",
        handler=_boom_handler,
    )
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    wire_msg, step_rec, _ = await execute_single_agent_tool(
        factory,
        AgentToolContext(workspace_id=test_workspace.id),
        tc_id="tc-boom",
        tc_name="boom_tool",
        tc_arguments={"x": "1"},
        round_no=1,
        registry={"boom_tool": boom_spec},
        budget=BoundedReActBudget(),
    )
    obs = json.loads(wire_msg["content"])
    assert step_rec.status == "error"
    assert obs["reason"] == "RuntimeError"
    assert "Upstream rejected token" in obs["message"]
    assert "sk-proj-SecretKeyValue1234567890abcdef" not in obs["message"]

    # 3. Failed fetches cannot create projects or update existing project/memory evidence.
    before_projects = await db_session.scalar(select(func.count()).select_from(Project).where(Project.workspace_id == test_workspace.id))
    before_memories = await db_session.scalar(select(func.count()).select_from(MemoryItem).where(MemoryItem.workspace_id == test_workspace.id))
    with pytest.raises(ValueError, match='FETCH_FAILED'):
        await upsert_scanned_project_and_memories(
            db_session, test_workspace,
            {'name': 'FailedPage', 'fetch_status': 'fetch_failed', 'fetch_warning': 'HTTP 502', 'source_kind': 'url_scan', 'summary': '', 'memories': [{'content': 'must not become a fact'}]},
            repo_url='https://example.com/down', kind='portfolio',
        )
    assert await db_session.scalar(select(func.count()).select_from(Project).where(Project.workspace_id == test_workspace.id)) == before_projects
    assert await db_session.scalar(select(func.count()).select_from(MemoryItem).where(MemoryItem.workspace_id == test_workspace.id)) == before_memories

def test_zero_stale_interviewbuddy_agent_strings_in_server_app() -> None:
    app_root = Path(__file__).resolve().parent.parent / "app"
    hits: list[str] = []
    for py_file in sorted(app_root.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        text = py_file.read_text(encoding="utf-8-sig")
        if "interviewbuddy agent" in text:
            hits.append(str(py_file.relative_to(app_root)))
    assert hits == [], f"Stale 'interviewbuddy agent' references found in server/app/: {hits}"

    for rel in (
        "ai/harness/tools/generic/code_tools.py",
        "ai/harness/policy/engine.py",
        "api/v1/sandbox.py",
        "domains/devices/plugin.py",
    ):
        txt = (app_root / rel).read_text(encoding="utf-8-sig")
        assert "本地设备 Agent" not in txt, f"Stale '本地设备 Agent' copy remains in {rel}"


@pytest.mark.asyncio
async def test_p0_1_inline_url_resolver_skips_code_repos_zero_cloud_http(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.domains.study.chat import nl_context_resolver

    http_calls: list[str] = []

    def _forbid_http(request: httpx.Request) -> httpx.Response:
        http_calls.append(str(request.url))
        raise AssertionError(f"Zero-cloud source violation: unexpected HTTP request to {request.url}")

    async def _forbid_validate(url: str) -> None:
        http_calls.append(url)
        raise AssertionError(f"Zero-cloud source violation: attempted validate_model_url on {url}")

    monkeypatch.setattr(nl_context_resolver, "_TEST_TRANSPORT", httpx.MockTransport(_forbid_http), raising=False)
    monkeypatch.setattr(nl_context_resolver, "validate_model_url", _forbid_validate)

    for repo_url in (
        "https://github.com/Lueyu/squabble",
        "https://gitee.com/Lueyu/squabble",
        "https://gitlab.com/org/squabble",
    ):
        items = await nl_context_resolver.fetch_inline_url_sources(f"帮我分析 {repo_url}")
        assert items == []
    assert http_calls == []


@pytest.mark.asyncio
async def test_p0_2_ingest_workflow_code_repo_offline_fail_closed(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.domains.ingest import workflow as ingest_wf

    hub = get_edge_ws_hub()
    hub.clear()
    http_calls = 0

    def _forbid_cloud(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        raise AssertionError(f"Offline code_repo ingest must not hit cloud: {request.url}")

    monkeypatch.setattr(ingest_wf, "_TEST_TRANSPORT", httpx.MockTransport(_forbid_cloud), raising=False)
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")

    # Unpaired -> DEVICE_REQUIRED, zero Project rows
    res_unpaired = await ingest_wf.run_ingest_workflow(
        db_session, ctx, action="start", payload={"url": "https://github.com/Lueyu/squabble"}
    )
    assert res_unpaired["ok"] is False
    assert res_unpaired["status"] == "failed"
    assert res_unpaired["error_code"] == "DEVICE_REQUIRED"
    assert res_unpaired["ui_navigate"] == "/settings?tab=devices"
    assert http_calls == 0
    assert (await db_session.scalars(select(Project).where(Project.workspace_id == test_workspace.id))).all() == []


@pytest.mark.asyncio
async def test_p0_3_import_url_attaches_card_without_duplicate_project_and_savepoint_protects_project(
    db_session, test_workspace
) -> None:
    # This mock edge has locally approved card-only disclosure; source grants are tested by the real CLI suite.
    from app.models import ProjectCard

    bootstrap_all_plugins(reset=True)
    hub = get_edge_ws_hub()
    hub.clear()

    ws_id = int(test_workspace.id)
    valid_card = {
        "schema_version": "project-card.v1",
        "card_id": "card_squabble_01",
        "phase": "fast",
        "generated_at": "2026-12-12T00:00:00Z",
        "repo": {
            "name": "squabble-a1b2c3d4",
            "branch": "main",
            "commit_sha": "abcdef1234567890",
            "languages": ["TypeScript", "Python"],
            "file_count": 12,
            "symbol_count": 40,
        },
        "summary": "Squabble multi-agent debate platform.",
        "modules": [],
        "decisions": [],
        "weak_points": [],
        "coverage": {"dimensions": [], "score": 0.9, "gaps": []},
        "answerability": {
            "question_count": 10,
            "answerable_count": 9,
            "rate": 0.9,
            "target_rate": 0.8,
            "passed": True,
            "gaps": [],
        },
        "authorship": {
            "available": True,
            "total_commits": 5,
            "matching_commits": 5,
            "commit_share": 1.0,
            "provenance": "repository_observation",
        },
        "risks": [],
        "redaction_report": {
            "secrets_redacted_count": 0,
            "patterns_matched": [],
            "excerpts_included": False,
            "max_excerpt_lines": 0,
            "byte_size": 512,
        },
        "provenance": "repository_observation",
    }

    card_payload_ref: list[dict[str, Any]] = [valid_card]

    def _rpc_handler(method: str, _params: dict[str, Any]) -> dict[str, Any]:
        assert method == "repo_resolve_or_fetch_v2"
        assert _params["transfer_scope"] == "evidence_card"
        return {
            "transfer_scope": "evidence_card",
            "repo_alias": "squabble-a1b2c3d4",
            "name": "squabble",
            "branch": "main",
            "commit_sha": "abcdef1234567890",
            "source_origin": "managed_clone",
            "file_tree": ["src/index.ts", "README.md"],
            "stack_hints": ["TypeScript"],
            "summary": "Squabble repo.",
            "project_card": card_payload_ref[0],
        }

    try:
        conn, _ = await _register_mock_ws_device(
            device_id=701,
            workspace_id=ws_id,
            rpc_handler=_rpc_handler,
            rpc_methods=sorted(VALID_RPC_METHODS),
        )
        ctx = AgentToolContext(workspace_id=ws_id, channel="web")

        # 1. Valid ProjectCard attaches to the SINGLE Project row without duplicating or clobbering meta.kind
        res_ok = await import_url_op(db_session, ctx, ProjectImportUrlArgs(url="https://github.com/Lueyu/squabble"))
        assert res_ok["ok"] is True
        await db_session.commit()

        projs = (await db_session.scalars(select(Project).where(Project.workspace_id == ws_id))).all()
        assert len(projs) == 1, f"Expected single Project row, got {[p.name for p in projs]}"
        proj = projs[0]
        assert proj.id == res_ok["project_id"]
        assert proj.meta["kind"] == "github"
        assert proj.meta["latest_card_id"] == "card_squabble_01"
        assert proj.last_commit_sha == "abcdef1234567890"
        cards = (await db_session.scalars(select(ProjectCard).where(ProjectCard.workspace_id == ws_id))).all()
        assert len(cards) == 1 and cards[0].project_id == proj.id

        # 2. An invalid card cannot replace good evidence, nor create a successful shell.
        existing_id = proj.id
        before_meta = dict(proj.meta)
        before_memories = await db_session.scalar(select(func.count()).select_from(MemoryItem).where(MemoryItem.workspace_id == ws_id))
        card_payload_ref[0] = {'schema_version': 'invalid', 'bad': True}
        for url in ('https://github.com/Lueyu/squabble', 'https://github.com/Lueyu/squabble-two'):
            res_bad_card = await import_url_op(db_session, ctx, ProjectImportUrlArgs(url=url))
            assert res_bad_card['ok'] is False
            assert res_bad_card['error_code'] == 'EVIDENCE_CARD_REQUIRED'
        await db_session.refresh(proj)
        assert proj.id == existing_id and proj.status == 'SUCCESS'
        assert proj.meta == before_meta
        assert proj.last_commit_sha == 'abcdef1234567890'
        assert await db_session.scalar(select(func.count()).select_from(Project).where(Project.workspace_id == ws_id)) == 1
        assert await db_session.scalar(select(func.count()).select_from(ProjectCard).where(ProjectCard.workspace_id == ws_id)) == 1
        assert await db_session.scalar(select(func.count()).select_from(MemoryItem).where(MemoryItem.workspace_id == ws_id)) == before_memories
        hub.unregister_connection(701, conn.conn_token)
    finally:
        hub.clear()


@pytest.mark.asyncio
async def test_p0_5_p1_2_p1_4_dotfile_filter_invalid_code_path_mid_session_wss_and_sandbox_repo_cmd(
    db_session, test_workspace, monkeypatch
) -> None:
    monkeypatch.setenv('DEPLOYMENT_PROFILE', 'self_hosted')
    bootstrap_all_plugins(reset=True)
    hub = get_edge_ws_hub()
    hub.clear()

    def _rpc_handler(method: str, _params: dict[str, Any]) -> dict[str, Any]:
        if method == "list_tree":
            return {
                "entries": [
                    {"path": ".github/workflows/ci.yml"},
                    {"path": ".stylelintrc.js"},
                    {"path": ".env"},
                    {"path": "src/main.py"},
                    {"path": "README.md"},
                ]
            }
        if method == "read_skeletons":
            return {"skeletons": None}
        return {}

    try:
        conn, _ = await _register_mock_ws_device(
            device_id=702,
            workspace_id=test_workspace.id,
            rpc_handler=_rpc_handler,
            rpc_methods=sorted(VALID_RPC_METHODS),
        )
        # P1-4: Stale turn-start `online_devices=()` MUST NOT block live mid-session WSS!
        stale_ctx = AgentToolContext(
            workspace_id=test_workspace.id,
            paired_devices=("702",),
            online_devices=(),
            channel="web",
        )
        tree_res = await code_list_tree_tool(db_session, stale_ctx, CodeListTreeArgs(repo="squabble"))
        assert tree_res["ok"] is True
        paths = [e["path"] for e in tree_res["entries"]]
        assert paths == ["src/main.py", "README.md"], f"Unsafe dotfiles must be filtered out: {paths}"

        # P0-5: None in res_body never overwrites []
        bridge = ProjectCodeSourceBridge()
        sk_res = await bridge.read_skeletons(db_session, stale_ctx, repo="squabble", paths=["src/main.py"])
        assert sk_res["ok"] is True and sk_res["skeletons"] == []

        # P0-5: Unsafe dotfile/traversal path in code_* tools returns structured INVALID_CODE_PATH (not unhandled ValueError)
        bad_slice = await code_read_slices_tool(
            db_session,
            stale_ctx,
            CodeReadSlicesArgs(
                repo="squabble",
                slices=[CodeSliceSpec(path=".github/workflows/ci.yml", start_line=1, end_line=10)],
            ),
        )
        assert bad_slice["ok"] is False
        assert bad_slice["error_code"] == "INVALID_CODE_PATH"

        # P1-2: sandbox_run rejects repo + arbitrary command without command_key upfront
        sbx_res = await sandbox_run_tool(
            db_session,
            AgentToolContext(
                workspace_id=test_workspace.id,
                paired_devices=("702",),
                online_devices=("702",),
                device_capabilities=frozenset({"docker"}),
                channel="web",
            ),
            SandboxRunArgs(repo="squabble", command=["pytest", "-q"]),
        )
        assert sbx_res["ok"] is False
        assert sbx_res["error_code"] == "INVALID_SANDBOX_SPEC"
        hub.unregister_connection(702, conn.conn_token)
    finally:
        hub.clear()
