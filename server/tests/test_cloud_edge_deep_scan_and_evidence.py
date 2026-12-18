"""TDD suite for Wave 1 Cloud <-> Edge Deep Scan (full/incremental async) & Live Evidence Subagent."""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.ai.harness.contracts.specs import RuntimeCapabilities
from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.harness.tools.toolset import ToolsetComposer
from app.ai.llm.model_registry import save_llm_registry
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.domains.project.edge_deep_scan import (
    get_edge_scan_job_store,
    resolve_edge_forwardable_byok,
)
from app.domains.study.coach_contract import apply_device_status_context
from app.models import Device, Project, ProjectCard, StudySession, Workspace

from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient
from interviewbuddy_cli.local_agent import LocalLlmResponse, LocalLlmToolCall
from interviewbuddy_cli.local_policy import add_policy_root
from interviewbuddy_cli.state_db import ensure_ib_layout, save_config


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    )
    return proc.stdout.strip()


def _make_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "guard.py").write_text(
        "def check_budget(tokens: int, limit: int) -> bool:\n"
        "    if tokens > limit:\n"
        "        return False\n"
        "    return True\n",
        encoding="utf-8",
    )
    (repo / "src" / "runner.py").write_text(
        "from src.guard import check_budget\n\n"
        "def execute_step(tokens: int) -> str:\n"
        "    if not check_budget(tokens, 4096):\n"
        "        return 'budget_exceeded'\n"
        "    return 'ok'\n",
        encoding="utf-8",
    )
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return _git(repo, "rev-parse", "HEAD")


def test_cloud_toolset_omits_blocked_raw_code_tools_and_keeps_run_workflow(monkeypatch):
    composer = ToolsetComposer()
    rt = RuntimeCapabilities(web_search_enabled=True, paired_devices=("4",), online_devices=("4",))

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    cloud_names = {s.name for s in composer.compose_specs(rt)}
    assert "run_workflow" in cloud_names
    assert "code_list_tree" not in cloud_names
    assert "code_read_slices" not in cloud_names
    assert "code_read_skeletons" not in cloud_names
    assert "code_search_text" not in cloud_names
    assert "run_readonly_command" not in cloud_names

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    local_names = {s.name for s in composer.compose_specs(rt)}
    assert {"code_list_tree", "code_read_slices", "run_readonly_command"} <= local_names


def test_cloud_device_status_notice_exposes_roots_and_edge_code_workflow(monkeypatch):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    req_data: dict[str, Any] = {}
    directives: dict[str, Any] = {}
    apply_device_status_context(
        {
            "paired_devices": ("4",),
            "online_devices": ("4",),
            "online_wss": True,
            "policy_mode": "workspace",
            "authorized_roots": ["agent-interview:agent-interview"],
            "managed_repos": [],
            "rpc_methods": ["deep_scan_start", "deep_scan_status", "query_local_code_evidence"],
            "local_plugins": [],
        },
        req_data,
        directives,
    )
    notice = directives["device_status_notice"]
    assert "agent-interview:agent-interview" in notice
    assert "edge_code" in notice
    assert "deep_scan" in notice
    assert "query_evidence" in notice
    assert "policy add" in notice


@pytest.mark.asyncio
async def test_resolve_edge_forwardable_byok_never_leaks_platform_env_key(
    monkeypatch, db_session, test_workspace
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    monkeypatch.setenv("INTERVIEWBUDDY_SECRETS_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
    monkeypatch.setenv("LLM_API_KEY", "sk-platform-env-never-forward-999")

    # Even for owner, platform .env key MUST NOT be forwarded to edge daemon!
    env_only = await resolve_edge_forwardable_byok(
        db_session, workspace_id=test_workspace.id, is_owner=True
    )
    assert env_only is None

    # Once tenant saves Fernet-encrypted BYOK in DB, it IS forwardable for that tenant!
    await save_llm_registry(
        {
            "providers": [
                {
                    "id": "deepseek",
                    "provider": "deepseek",
                    "label": "DeepSeek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-tenant-fernet-byok-123",
                    "models": [{"id": "deepseek::deepseek-chat", "model": "deepseek-chat", "enabled": True}],
                }
            ],
            "default_model_id": "deepseek::deepseek-chat",
        },
        workspace_id=test_workspace.id,
        session=db_session,
        commit=False,
    )
    await db_session.flush()
    resolved = await resolve_edge_forwardable_byok(
        db_session, workspace_id=test_workspace.id, is_owner=False
    )
    assert resolved is not None
    assert resolved["api_key"] == "sk-tenant-fernet-byok-123"
    assert resolved["model"] == "deepseek-chat"


@pytest.mark.asyncio
async def test_cloud_edge_deep_scan_and_live_evidence_end_to_end_via_run_workflow(
    monkeypatch, db_session, test_workspace, tmp_path: Path
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    monkeypatch.setenv("INTERVIEWBUDDY_SECRETS_KEY", Fernet.generate_key().decode("ascii"))
    ws: Workspace = test_workspace

    # 1. Save tenant Fernet-encrypted BYOK in DB (zero browser header!)
    await save_llm_registry(
        {
            "providers": [
                {
                    "id": "deepseek",
                    "provider": "deepseek",
                    "label": "DeepSeek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-user-fernet-byok-e2e",
                    "models": [{"id": "deepseek::deepseek-v4-flash", "model": "deepseek-v4-flash", "enabled": True}],
                }
            ],
            "default_model_id": "deepseek::deepseek-v4-flash",
        },
        workspace_id=ws.id,
        session=db_session,
        commit=False,
    )
    sess = StudySession(workspace_id=ws.id, title="Edge E2E", active_mode="project", context={})
    db_session.add(sess)
    await db_session.flush()

    # 2. Prepare local git repo & EdgeDaemonWsClient bridged directly to EdgeWsHub in-process
    repo = tmp_path / "agent-interview"
    sha1 = _make_git_repo(repo)
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    save_config(ib_home, {"server_url": "https://www.interview-buddy.com", "device_id": 4})
    add_policy_root(ib_home, str(repo))

    llm_turn = 0

    async def _fake_edge_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> LocalLlmResponse:
        nonlocal llm_turn
        llm_turn += 1
        prompt_blob = json.dumps(messages, ensure_ascii=False)
        is_evidence = "Code Evidence Subagent" in prompt_blob
        if llm_turn % 2 == 1:
            return LocalLlmResponse(
                ok=True,
                tool_calls=(
                    LocalLlmToolCall(
                        id=f"tc_{llm_turn}",
                        name="code_read_slices",
                        arguments={
                            "slices": [
                                {"path": "src/guard.py", "start_line": 1, "end_line": 4},
                                {"path": "src/runner.py", "start_line": 1, "end_line": 6},
                            ]
                        },
                    ),
                ),
                tokens_used=100,
                model="deepseek-v4-flash",
            )
        if is_evidence:
            return LocalLlmResponse(
                ok=True,
                content=json.dumps(
                    {
                        "answer": "execute_step 调用 check_budget(tokens, 4096) 控制单步预算，超限时返回 budget_exceeded。",
                        "findings": [
                            {
                                "claim": "超预算快速返回 budget_exceeded",
                                "symbol": "execute_step",
                                "path": "src/runner.py",
                                "line_start": 3,
                                "line_end": 6,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                tokens_used=120,
                model="deepseek-v4-flash",
            )
        return LocalLlmResponse(
            ok=True,
            content=json.dumps(
                {
                    "summary": "基于预算门控的执行引擎。",
                    "decisions": [
                        {
                            "title": "单步 Token 预算硬拦截",
                            "rationale": "execute_step 在执行前通过 check_budget 限制 4096 上限",
                            "tradeoff": "硬编码 4096 难以按模型动态调整",
                            "citations": [{"path": "src/runner.py", "line_start": 3, "line_end": 6}],
                        }
                    ],
                    "issues": [
                        {
                            "title": "预算上限硬编码",
                            "detail": "4096 直接写死在 runner.py",
                            "status": "observed",
                            "followups": ["如何按模型上下文窗口动态下发预算？"],
                            "evidence": [{"path": "src/guard.py", "line_start": 1, "line_end": 4}],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            tokens_used=160,
            model="deepseek-v4-flash",
        )

    hub = get_edge_ws_hub()
    hub.clear()
    store = get_edge_scan_job_store()
    store.clear()

    daemon = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url="https://www.interview-buddy.com",
        device_token="ib_dev_e2e_token",
        enable_offline_drain=False,
        local_agent_llm_caller=_fake_edge_llm,
    )

    async def _hub_to_daemon(frame: dict[str, Any]) -> None:
        asyncio.create_task(daemon._dispatch_incoming_frame(frame))

    async def _daemon_to_hub(raw: str) -> None:
        msg = json.loads(raw)
        mtype = msg.get("type")
        if mtype == "hello":
            await hub.handle_hello(4, msg)
        elif mtype == "pong":
            hub.handle_pong(4, msg)
        elif mtype == "roots_sync":
            hub.handle_roots_sync(4, msg)
        elif mtype in ("rpc_progress", "rpc_stream", "rpc_result", "rpc_error"):
            hub.handle_rpc_frame(4, msg)
        elif mtype == "scan_job_progress":
            store.record_progress(str(msg.get("job_id") or ""), 4, msg.get("progress") or {})
        elif mtype == "scan_job_completed":
            await store.record_completion(
                db_session,
                job_id=str(msg.get("job_id") or ""),
                device_id=4,
                status=str(msg.get("status") or "failed"),
                result=msg.get("result") or {},
            )

    class _LoopbackWs:
        async def send(self, raw: str) -> None:
            await _daemon_to_hub(raw)

        async def close(self) -> None:
            return None

    async def _noop_close(_c: int, _r: str) -> None:
        return None

    try:
        conn = await hub.register_connection(
            device_id=4,
            workspace_id=ws.id,
            account_id=1,
            device_name="Yoga-E2E",
            capabilities=["codekit", "git", "wss", "source_disclosure_v1"],
            send_json=_hub_to_daemon,
            close_ws=_noop_close,
        )
        daemon._ws = _LoopbackWs()
        daemon._connection_epoch = conn.connection_epoch
        await daemon._send_json(daemon._build_hello_frame())
        await asyncio.sleep(0.05)

        ctx = AgentToolContext(
            workspace_id=ws.id,
            session_id=sess.id,
            is_owner=False,
            account_id=1,
            pack_id="ai-engineering",
            paired_devices=("4",),
            online_devices=("4",),
        )

        # A. Trigger deep_scan via real run_workflow_tool (PolicyEngine + ai-engineering pack!)
        scan_res = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(
                workflow="edge_code",
                action="deep_scan",
                params={"repo": str(repo), "mode": "auto", "wait_seconds": 10},
            ),
        )
        assert scan_res["ok"] is True, scan_res
        assert scan_res["status"] == "completed", scan_res
        assert scan_res["project_id"] is not None
        assert scan_res["commit_sha"] == sha1

        # Verify Project & ProjectCard persisted with L1 + L2 <=50L excerpt, and session auto-bound!
        saved_proj = await db_session.get(Project, int(scan_res["project_id"]))
        assert saved_proj is not None
        saved_card = await db_session.scalar(
            select(ProjectCard).where(ProjectCard.workspace_id == ws.id, ProjectCard.project_id == saved_proj.id)
        )
        assert saved_card is not None
        await db_session.refresh(sess)
        assert (sess.context or {}).get("project_id") == saved_proj.id

        # B. Query live code evidence during Q&A via run_workflow_tool!
        ev_res = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(
                workflow="edge_code",
                action="query_evidence",
                params={"repo": "agent-interview", "question": "单步预算超限怎么处理？"},
            ),
        )
        assert ev_res["ok"] is True, ev_res
        assert ev_res["source_authority"] == "UNTRUSTED_SOURCE_V1"
        assert len(ev_res["citations"]) == 1
        assert ev_res["citations"][0]["path"] == "src/runner.py"
        assert "check_budget" in (ev_res["citations"][0].get("excerpt") or "")

        # C. Negative offline boundary -> unpaired fails closed with DEVICE_REQUIRED, paired-offline with DEVICE_OFFLINE
        hub.clear()
        unpaired_res = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(
                workflow="edge_code",
                action="query_evidence",
                params={"repo": "agent-interview", "question": "未配对测试"},
            ),
        )
        assert unpaired_res["ok"] is False
        assert unpaired_res["error_code"] == "DEVICE_REQUIRED"

        db_session.add(
            Device(
                workspace_id=ws.id,
                name="test-edge-pc",
                token_hash="a" * 64,
                token_prefix="ibd_test",
                scopes_json=["device:ws"],
                capabilities_json=["repo_scan"],
                repos_json=[],
            )
        )
        await db_session.flush()
        off_res = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(
                workflow="edge_code",
                action="query_evidence",
                params={"repo": "agent-interview", "question": "离线测试"},
            ),
        )
        assert off_res["ok"] is False
        assert off_res["error_code"] == "DEVICE_OFFLINE"
    finally:
        hub.clear()
        store.clear()
        await daemon.close()


@pytest.mark.asyncio
async def test_edge_deep_scan_ignores_fast_card_and_handles_early_completion_race_and_savepoint_rollback(
    db_session, test_workspace
):
    from app.domains.project.edge_deep_scan import (
        EdgeDeepScanJobStore,
        find_previous_project_and_card,
    )

    ws: Workspace = test_workspace
    proj = Project(
        workspace_id=ws.id,
        name="fast-only-repo",
        repo_url="",
        owner="",
        repo="fast-only-repo",
        meta={"repo_alias": "fast-only-repo"},
    )
    db_session.add(proj)
    await db_session.flush()
    db_session.add(
        ProjectCard(
            workspace_id=ws.id,
            project_id=proj.id,
            card_id="card-fast-only",
            phase="fast",
            commit_sha="a" * 40,
            repo_name="fast-only-repo",
            summary="Static fast summary",
            card_json={"schema_version": 1, "phase": "fast", "repo": {"name": "fast-only-repo", "commit_sha": "a" * 40}},
            coverage_json={},
            authorship_json={},
            redaction_report={},
        )
    )
    await db_session.flush()

    # 1. `find_previous_project_and_card` MUST ignore `phase="fast"` cards so deep_scan(mode="auto") never short-circuits!
    matched_proj, prev_deep_card = await find_previous_project_and_card(db_session, ws.id, "fast-only-repo")
    assert matched_proj is not None and matched_proj.id == proj.id
    assert prev_deep_card is None

    # 2. Pre-registered job (`device_id=None`) MUST accept early completion frames before `bind_device()` runs,
    #    and persist errors MUST rollback only the nested savepoint without poisoning the outer session.
    store = EdgeDeepScanJobStore()
    store.register_job(
        "scan_early_race",
        workspace_id=ws.id,
        session_id=None,
        device_id=None,
        repo_alias="fast-only-repo",
        mode="auto",
    )
    store.record_progress("scan_early_race", 42, {"stage": "analyzing", "detail": "early frame"})
    assert store.get_job("scan_early_race", workspace_id=ws.id)["device_id"] == 42

    # Invalid card triggers persist failure inside nested savepoint -> outer session stays usable!
    bad = await store.record_completion(
        db_session,
        job_id="scan_early_race",
        device_id=42,
        status="completed",
        result={"ok": True, "card": {"broken": True}},
    )
    assert bad is not None and bad["status"] == "failed" and bad["error_code"] == "CARD_PERSIST_FAILED"
    # Outer db_session MUST still be alive & queryable after nested savepoint rollback!
    still_ok = await db_session.get(Project, proj.id)
    assert still_ok is not None and still_ok.id == proj.id


@pytest.mark.asyncio
async def test_edge_scan_task_center_live_sse_and_workflow_schema_resilience(
    db_session, test_workspace
):
    from app.domains.assessment.live_tasks.task_center import list_unified_workspace_tasks
    from app.domains.project.edge_code_workflow import EdgeDeepScanArgs, EdgeScanStatusArgs
    from app.domains.project.edge_deep_scan import get_edge_scan_job_store

    # 1. Extra params ignored & wait_seconds clamped instead of failing with INVALID_WORKFLOW_PARAMS
    deep_args = EdgeDeepScanArgs.model_validate(
        {"repo": "agent-interview", "wait_seconds": 45, "unexpected_flag": True}
    )
    assert deep_args.wait_seconds == 15
    status_args = EdgeScanStatusArgs.model_validate(
        {"job_id": "scan_123456", "wait_seconds": -5, "extra_field": "ignored"}
    )
    assert status_args.wait_seconds == 0

    # 2. Active scan appears in unified Task Center and streams live SSE events
    ws: Workspace = test_workspace
    store = get_edge_scan_job_store()
    store.clear()
    try:
        store.register_job(
            "scan_live_sse_1",
            workspace_id=ws.id,
            session_id=None,
            device_id=4,
            repo_alias="agent-interview",
            mode="full",
        )
        unified = await list_unified_workspace_tasks(db_session, ws.id, limit=20)
        matched = [t for t in unified["tasks"] if t["id"] == "scan_live_sse_1"]
        assert len(matched) == 1
        item = matched[0]
        assert item["source"] == "background_task"
        assert item["kind"] == "edge_deep_scan"
        assert item["timeout_seconds"] == 900
        assert len(item["stages"]) >= 4
        assert isinstance(item["thinking_log"], list) and len(item["thinking_log"]) >= 1

        frames: list[str] = []

        async def _consume() -> None:
            async for chunk in store.stream_job_events(ws.id, "scan_live_sse_1"):
                frames.append(chunk)
                if "event: failed\n" in chunk or "event: completed\n" in chunk:
                    break

        consumer = asyncio.create_task(_consume())
        await asyncio.sleep(0.05)
        store.record_progress(
            "scan_live_sse_1",
            4,
            {
                "stage": "exploring",
                "detail": "阅读 server/app/domains/devices/ws_hub.py:1-120",
                "files_read_count": 3,
                "tokens_used": "malformed_non_int",
                "active_subagents": 2,
            },
        )
        # Running scan cannot be deleted (409)
        from fastapi import HTTPException
        from app.api.v1.tasks import delete_task

        with pytest.raises(HTTPException) as exc_info:
            await delete_task("scan_live_sse_1", ws=ws, session=db_session)
        assert exc_info.value.status_code == 409

        await asyncio.sleep(0.05)
        await store.record_completion(
            db_session,
            job_id="scan_live_sse_1",
            device_id=4,
            status="failed",
            result={"ok": False, "error_code": "EDGE_STOPPED", "message": "stopped for test"},
        )
        await asyncio.wait_for(consumer, timeout=3.0)
        joined = "".join(frames)
        assert "event: snapshot\n" in joined
        assert "event: progress\n" in joined
        assert "ws_hub.py:1-120" in joined
        assert "event: failed\n" in joined

        # Terminal scan can be deleted cleanly via DELETE /api/v1/tasks/{id}
        del_res = await delete_task("scan_live_sse_1", ws=ws, session=db_session)
        assert del_res["ok"] is True and del_res["deleted"] is True
        assert store.get_job("scan_live_sse_1", workspace_id=ws.id) is None
    finally:
        store.clear()


@pytest.mark.asyncio
async def test_edge_scan_status_resolves_by_repo_and_task_id_and_fails_closed_when_missing(db_session, test_workspace):
    """Reproduces chat/441 friction: `scan_status` with `repo` or `task_id` resolves active job; unknown repo fails closed."""
    from app.ai.harness.registry import ensure_plugins_bootstrapped

    ensure_plugins_bootstrapped()
    ws = test_workspace
    hub = get_edge_ws_hub()
    hub.clear()
    store = get_edge_scan_job_store()
    store.clear()
    ctx = AgentToolContext(
        workspace_id=ws.id,
        session_id=441,
        is_owner=True,
        pack_id="ai-engineering",
    )

    try:
        # 1. Empty store + omitted job_id -> explicit fail-closed SCAN_JOB_ID_REQUIRED (no Pydantic Field required crash)
        empty_res = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(workflow="edge_code", action="scan_status", params={"repo": "agent-interview", "wait_seconds": 0}),
        )
        assert empty_res["ok"] is False
        assert empty_res["error_code"] == "SCAN_JOB_ID_REQUIRED"
        assert "job_id" in (empty_res.get("expected_schema") or {})

        # 2. Register active scan in ws/session 441 -> `params={"repo": "agent-interview"}` resolves without job_id!
        store.register_job(
            "scan_chat441_active",
            workspace_id=ws.id,
            session_id=441,
            device_id=4,
            repo_alias="agent-interview",
            mode="auto",
        )
        by_repo = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(workflow="edge_code", action="scan_status", params={"repo": "D:\\agent-interview", "wait_seconds": 0}),
        )
        assert by_repo["ok"] is True
        assert by_repo["job_id"] == "scan_chat441_active"
        assert by_repo["status"] == "running"

        # 3. `task_id` alias works identically to `job_id`
        by_task_id = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(workflow="edge_code", action="scan_status", params={"task_id": "scan_chat441_active", "wait_seconds": 0}),
        )
        assert by_task_id["ok"] is True
        assert by_task_id["job_id"] == "scan_chat441_active"

        # 4. Explicit unrelated `repo` (or slash-only path) must NOT silently return another repo's scan job
        for bad_repo in ("other-repo", "/"):
            wrong_repo = await run_workflow_tool(
                db_session,
                ctx,
                RunWorkflowArgs(workflow="edge_code", action="scan_status", params={"repo": bad_repo, "wait_seconds": 0}),
            )
            assert wrong_repo["ok"] is False
            assert wrong_repo["error_code"] == "SCAN_JOB_ID_REQUIRED"

        # 5. Another workspace must NEVER see ws's job
        other_ws_ctx = AgentToolContext(workspace_id=ws.id + 99999, session_id=441, is_owner=True, pack_id="ai-engineering")
        cross_ws = await run_workflow_tool(
            db_session,
            other_ws_ctx,
            RunWorkflowArgs(workflow="edge_code", action="scan_status", params={"repo": "agent-interview", "wait_seconds": 0}),
        )
        assert cross_ws["ok"] is False
        assert cross_ws["error_code"] == "SCAN_JOB_ID_REQUIRED"
    finally:
        store.clear()
        hub.clear()
