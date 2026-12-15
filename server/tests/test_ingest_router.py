"""TDD suite for Track W3-F: Ingest router, INGEST_PLUGIN (`jd`, `profile_experience`, `ingest`), and recruitment scraping removal."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import httpx
import pytest
from sqlalchemy import select


def test_classify_ingest_url_all_routes_and_security_blocks() -> None:
    from app.domains.ingest.router import IngestRouteDecision, classify_ingest_url

    # 1. Code repo routes (primary = device, fallback depends on cloud reachability)
    gh_repo = classify_ingest_url("https://github.com/Lueyu/CareerPilot")
    assert isinstance(gh_repo, IngestRouteDecision)
    assert gh_repo.link_type == "code_repo"
    assert gh_repo.provider == "github"
    assert gh_repo.execution_location == "device"
    assert gh_repo.cloud_reachable is False
    assert gh_repo.fallback_location == "none"
    assert gh_repo.owner == "Lueyu"
    assert gh_repo.repo == "CareerPilot"

    shorthand = classify_ingest_url("Lueyu/CareerPilot")
    assert shorthand.link_type == "code_repo"
    assert shorthand.url == "https://github.com/Lueyu/CareerPilot"
    assert shorthand.execution_location == "device"

    codeberg = classify_ingest_url("https://codeberg.org/forgejo/forgejo")
    assert codeberg.link_type == "code_repo"
    assert codeberg.provider == "codeberg"
    assert codeberg.execution_location == "device"
    assert codeberg.cloud_reachable is False
    assert codeberg.fallback_location == "none"

    ssh_scp = classify_ingest_url("git@github.com:Lueyu/CareerPilot.git")
    assert ssh_scp.link_type == "code_repo"
    assert ssh_scp.is_ssh is True
    assert ssh_scp.execution_location == "device"
    assert ssh_scp.owner == "Lueyu"
    assert ssh_scp.repo == "CareerPilot"

    ssh_url = classify_ingest_url("ssh://git@gitlab.com/org/team/app.git")
    assert ssh_url.link_type == "code_repo"
    assert ssh_url.is_ssh is True
    assert ssh_url.execution_location == "device"
    assert ssh_url.owner == "org/team"
    assert ssh_url.repo == "app"

    # 2. Code profile -> Top 3 repos mode
    profile = classify_ingest_url("https://github.com/Lueyu")
    assert profile.link_type == "code_profile"
    assert profile.execution_location == "device"
    assert profile.profile_repo_limit == 3
    assert profile.owner == "Lueyu"
    assert profile.repo == ""

    # 3. Code file (tree/blob path -> focus_path)
    blob = classify_ingest_url("https://github.com/Lueyu/CareerPilot/blob/dev/server/app/main.py")
    assert blob.link_type == "code_file"
    assert blob.branch == "dev"
    assert blob.focus_path == "server/app/main.py"
    assert blob.execution_location == "device"

    gl_tree = classify_ingest_url("https://gitlab.com/org/sub/svc/-/tree/main/src/api")
    assert gl_tree.link_type == "code_file"
    assert gl_tree.owner == "org/sub"
    assert gl_tree.repo == "svc"
    assert gl_tree.branch == "main"
    assert gl_tree.focus_path == "src/api"

    # 4. Code PR / commit -> focus_ref
    pr = classify_ingest_url("https://github.com/Lueyu/CareerPilot/pull/188")
    assert pr.link_type == "code_pr_commit"
    assert pr.focus_ref == "pull/188"
    assert pr.execution_location == "device"

    commit = classify_ingest_url("https://github.com/Lueyu/CareerPilot/commit/a1b2c3d4")
    assert commit.link_type == "code_pr_commit"
    assert commit.focus_ref == "commit/a1b2c3d4"

    mr = classify_ingest_url("https://gitlab.com/org/svc/-/merge_requests/42")
    assert mr.link_type == "code_pr_commit"
    assert mr.focus_ref == "merge_requests/42"

    # 5. Code archive (.zip / .tar.gz / .tgz)
    zip_url = classify_ingest_url("https://github.com/Lueyu/CareerPilot/archive/refs/heads/main.zip")
    assert zip_url.link_type == "code_archive"
    assert zip_url.archive_format == "zip"
    assert zip_url.execution_location == "device"

    tgz_url = classify_ingest_url("https://releases.example.org/dist/agent-0.2.tar.gz")
    assert tgz_url.link_type == "code_archive"
    assert tgz_url.archive_format == "tar.gz"
    assert tgz_url.execution_location == "device"

    # 6. Static webpage -> cloud
    for static_url in (
        "https://juejin.cn/post/731234567890",
        "https://blog.csdn.net/dev/article/details/123",
        "https://docs.python.org/3/library/asyncio.html",
    ):
        dec = classify_ingest_url(static_url)
        assert dec.link_type == "static_webpage"
        assert dec.execution_location == "cloud"

    # 7. Login-wall / JS sites -> browser_extension_or_screenshot
    for lw_url in (
        "https://www.linkedin.com/in/lueyu-ai/",
        "https://www.zhipin.com/web/geek/resume",
        "https://www.liepin.com/resume/12345",
        "https://maimai.cn/contact/share/card?u=abc",
        "https://www.lagou.com/wn/jobs/123.html",
        "https://www.zhaopin.com/resume/abc",
        "https://jobs.51job.com/all/co123.html",
        "https://www.notion.so/my-workspace/Agent-Notes-1234",
        "https://myteam.feishu.cn/docx/abc123",
    ):
        dec = classify_ingest_url(lw_url)
        assert dec.link_type == "login_wall_or_js", lw_url
        assert dec.execution_location == "browser_extension_or_screenshot", lw_url

    # 8. Dangerous schemes, credentials, null bytes, SSRF on cloud route MUST be rejected
    bad_urls = [
        "file:///etc/passwd",
        "ext::sh -c whoami",
        "javascript:alert(1)",
        "https://github.com/org/repo\x00evil",
        "https://github.com/org/repo%00evil",
        "https://user:secret@github.com/org/repo",
        "https://ghp_token@github.com/org/repo",
        "ssh://user:pass@github.com/org/repo.git",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal-page",
        "http://localhost:8000/dashboard",
        "http://[::1]/local",
        "https://portal.internal/docs",
    ]
    for bad in bad_urls:
        with pytest.raises(ValueError):
            classify_ingest_url(bad)


@pytest.mark.asyncio
async def test_source_ingest_stops_scraping_login_wall_sites(monkeypatch) -> None:
    from app.domains.project import ephemeral_scanner, source_ingest

    calls = 0

    def _fail_if_called(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise AssertionError("Login-wall recruitment site must NEVER be remotely scraped!")

    async def _noop_vetted(endpoint, policy, timeout=3.0):
        return None

    monkeypatch.setattr(source_ingest, "vetted_target", _noop_vetted)
    transport = httpx.MockTransport(_fail_if_called)

    for url in (
        "https://www.linkedin.com/in/zhangsan/",
        "https://www.zhipin.com/web/geek/resume",
        "https://www.liepin.com/resume/123",
        "https://maimai.cn/contact/share/card?u=1",
        "https://www.lagou.com/wn/jobs/123.html",
        "https://www.zhaopin.com/resume/abc",
        "https://jobs.51job.com/all/co123.html",
    ):
        dossier = await ephemeral_scanner.scan_external_project_url(url, transport=transport)
        assert dossier["fetch_status"] == "login_wall_requires_capture"
        assert dossier["needs_manual_supplement"] is True
        assert "browser_extension" in dossier["fallback_actions"]
        assert "screenshot_upload" in dossier["fallback_actions"]
    assert calls == 0


@pytest.mark.asyncio
async def test_github_profile_returns_top_3_repo_choices(monkeypatch) -> None:
    from app.domains.project import source_codehosts, source_ingest

    async def _noop_vetted(endpoint, policy, timeout=3.0):
        return None

    async def _no_token(**_kw):
        return ""

    monkeypatch.setattr(source_ingest, "vetted_target", _noop_vetted)
    monkeypatch.setattr(source_ingest, "_resolve_github_token", _no_token)

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/users/Lueyu":
            return httpx.Response(200, json={"name": "Lueyu", "bio": "AI Engineer"})
        if request.url.path == "/users/Lueyu/repos":
            return httpx.Response(
                200,
                json=[
                    {"full_name": "Lueyu/r1", "html_url": "https://github.com/Lueyu/r1", "language": "Python", "description": "One", "stargazers_count": 30},
                    {"full_name": "Lueyu/r2", "html_url": "https://github.com/Lueyu/r2", "language": "TypeScript", "description": "Two", "stargazers_count": 20},
                    {"full_name": "Lueyu/r3", "html_url": "https://github.com/Lueyu/r3", "language": "Go", "description": "Three", "stargazers_count": 10},
                    {"full_name": "Lueyu/r4", "html_url": "https://github.com/Lueyu/r4", "language": "Rust", "description": "Four", "stargazers_count": 5},
                ],
            )
        return httpx.Response(404)

    parsed = source_ingest.classify_project_source_url("https://github.com/Lueyu")
    bundle = await source_codehosts._fetch_github_bundle(parsed, transport=httpx.MockTransport(_handler))
    assert bundle["fetch_status"] == "live"
    assert len(bundle["extra_meta"]["top_repos"]) == 3
    assert [r["full_name"] for r in bundle["extra_meta"]["top_repos"]] == ["Lueyu/r1", "Lueyu/r2", "Lueyu/r3"]


@pytest.mark.asyncio
async def test_ingest_plugin_resources_jd_profile_experience_and_workflow(db_session, test_workspace, monkeypatch) -> None:
    from app.ai.harness.contracts import PolicyPrincipal, RuntimeCapabilities
    from app.ai.harness.policy import PolicyEngine
    from app.ai.harness.registry import HarnessRegistry
    from app.ai.harness.tools import AgentToolContext
    from app.ai.harness.tools.generic import errors as tool_errors, resource_tools, workflow_tool
    from app.ai.harness.tools.generic.resource_tools import (
        GetResourceArgs,
        ProposeResourceChangeArgs,
        QueryResourcesArgs,
        get_resource_tool,
        propose_resource_change_tool,
        query_resources_tool,
    )
    from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
    from app.domains.ingest import INGEST_PLUGIN
    from app.domains.ingest import workflow as ingest_wf
    from app.domains.project import source_ingest
    from app.models import Device, DeviceTask, JdSource, MemoryItem

    reg = HarnessRegistry()
    reg.register_plugin(INGEST_PLUGIN)
    monkeypatch.setattr(tool_errors, "resolve_harness_registry", lambda: reg)
    monkeypatch.setattr(resource_tools, "resolve_harness_registry", lambda: reg)
    monkeypatch.setattr(workflow_tool, "resolve_harness_registry", lambda: reg)

    assert reg.resources.get("jd") is not None
    assert reg.resources.get("profile_experience") is not None
    assert reg.workflows.get("ingest") is not None

    ctx = AgentToolContext(workspace_id=test_workspace.id, is_owner=False, channel="web")

    # 1. Create JD (T1 -> immediate execution with undo audit)
    jd_create = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="jd",
            op="create",
            params={
                "title": "字节 AI Agent 工程师",
                "company": "ByteDance",
                "role": "AI Agent Engineer",
                "raw_text": "负责多智能体工具调用与 RAG 架构设计，要求 Python / FastAPI / pgvector。",
            },
        ),
    )
    assert jd_create["ok"] is True
    assert jd_create["undo_supported"] is True
    jd_id = jd_create["jd_id"]

    jds = await query_resources_tool(db_session, ctx, QueryResourcesArgs(kind="jd"))
    assert any(item["id"] == jd_id for item in jds["items"])
    jd_detail = await get_resource_tool(db_session, ctx, GetResourceArgs(kind="jd", id=jd_id))
    assert jd_detail["item"]["company"] == "ByteDance"

    # Delete JD -> T2 HITL proposal required (no immediate delete!)
    jd_del = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(kind="jd", op="delete", params={"jd_id": jd_id}),
    )
    assert jd_del["status"] == "pending_approval"
    assert await db_session.get(JdSource, jd_id) is not None

    # 2. Create profile_experience (T1 -> immediate execution + delete is T2)
    exp_create = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(
            kind="profile_experience",
            op="create",
            params={
                "title": "智能客服多 Agent 平台",
                "organization": "Acme Cloud",
                "role": "Tech Lead",
                "period": "2024.03 - 2025.10",
                "summary": "主导 ReAct 工具路由器与 3-Tier 记忆底座落地。",
                "highlights": ["工具成功率提升至 98%", "首字延迟下降 40%"],
            },
        ),
    )
    assert exp_create["ok"] is True
    exp_id = exp_create["experience_id"]
    exps = await query_resources_tool(db_session, ctx, QueryResourcesArgs(kind="profile_experience"))
    assert any(item["id"] == exp_id for item in exps["items"])
    exp_del = await propose_resource_change_tool(
        db_session,
        ctx,
        ProposeResourceChangeArgs(kind="profile_experience", op="delete", params={"experience_id": exp_id}),
    )
    assert exp_del["status"] == "pending_approval"
    assert (await db_session.get(MemoryItem, exp_id)).status == MemoryItem.STATUS_ACTIVE

    # 3. Workflow: login_wall -> stage=login_wall, zero HTTP requests
    lw_res = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(workflow="ingest", action="start", params={"url": "https://www.zhipin.com/web/geek/resume"}),
    )
    assert lw_res["ok"] is True
    assert lw_res["card"]["card_kind"] == "ingest_progress"
    assert lw_res["card"]["stage"] == "login_wall"

    # 4. Workflow: static webpage -> extracts JD/project in cloud
    async def _noop_vetted(endpoint, policy, timeout=3.0):
        return None

    monkeypatch.setattr(source_ingest, "vetted_target", _noop_vetted)

    def _static_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="<html><title>AI Agent 资深工程师 JD</title><body><main><p>岗位职责：负责多智能体系统、RAG 检索与评测基准建设，熟练使用 Python 与 FastAPI。</p></main></body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
        )

    monkeypatch.setattr(ingest_wf, "_TEST_TRANSPORT", httpx.MockTransport(_static_handler), raising=False)
    static_res = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(
            workflow="ingest",
            action="start",
            params={"url": "https://example.com/jobs/ai-agent", "target_kind": "jd"},
        ),
    )
    assert static_res["ok"] is True
    assert static_res["card"]["stage"] == "done"
    assert static_res["resource_kind"] == "jd"

    # 5. A paired device without live WSS cannot create an old source.import_url task or project shell.
    dev = Device(workspace_id=test_workspace.id,name='ingest-mbp',token_prefix=f'ib_dev_{uuid4().hex[:8]}',token_hash=uuid4().hex*2,scopes_json=['tasks:poll','cards:write'],capabilities_json=['git'],repos_json=[],last_seen_at=datetime.now(timezone.utc))
    db_session.add(dev)
    await db_session.flush()
    code_res = await run_workflow_tool(db_session,ctx,RunWorkflowArgs(workflow='ingest',action='start',params={'url':'https://github.com/Lueyu/CareerPilot/blob/dev/server/app/main.py'}))
    assert code_res['ok'] is False and code_res['error_code']=='REPOSITORY_URL_REQUIRED'
    assert (await db_session.scalars(select(DeviceTask).where(DeviceTask.workspace_id==test_workspace.id))).all()==[]
    # A root repository instead completes synchronously through the locally approved v2 card route.
    from test_project_context import install_approved_repository_edge
    from app.domains.project import repository_import
    hub=install_approved_repository_edge(monkeypatch)
    code_res=await run_workflow_tool(db_session,ctx,RunWorkflowArgs(workflow='ingest',action='start',params={'url':'https://github.com/Lueyu/CareerPilot'}))
    assert code_res['ok'] is True and code_res['source_ready'] is True
    assert code_res['card']['stage']=='done'
    assert code_res.get('task_id') is None
    assert hub.dispatch_rpc.call_args.kwargs['method']=='repo_resolve_or_fetch_v2'
    assert hub.dispatch_rpc.call_args.kwargs['params']['transfer_scope']=='evidence_card'
    assert (await db_session.scalars(select(DeviceTask).where(DeviceTask.workspace_id==test_workspace.id))).all()==[]
    monkeypatch.setattr(repository_import,'get_edge_ws_hub',lambda:SimpleNamespace(has_live_connection=lambda _:False))
    # 6. Offline code_repo MUST fail closed with ZERO cloud HTTP calls and ZERO Project rows persisted (Decision #2 / P0-2)
    from app.models import Project

    dev.last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=15)
    await db_session.flush()
    gh_calls = 0

    def _forbid_gh_repo_cloud_fetch(request: httpx.Request) -> httpx.Response:
        nonlocal gh_calls
        gh_calls += 1
        raise AssertionError(f"Offline code_repo ingest MUST NOT hit cloud GitHub API: {request.url}")

    monkeypatch.setattr(ingest_wf, "_TEST_TRANSPORT", httpx.MockTransport(_forbid_gh_repo_cloud_fetch), raising=False)
    monkeypatch.setattr(source_ingest, "_resolve_github_token", lambda **_kw: _async_str(""))
    off_res = await run_workflow_tool(
        db_session,
        ctx,
        RunWorkflowArgs(workflow="ingest", action="start", params={"url": "https://github.com/Lueyu/demo"}),
    )
    assert off_res["ok"] is False
    assert off_res["status"] == "failed"
    assert off_res["error_code"] == "DEVICE_OFFLINE"
    assert off_res["ui_navigate"] == "/settings?tab=devices"
    assert off_res["card"]["stage"] == "failed"
    assert gh_calls == 0
    demo_projs = (
        await db_session.scalars(
            select(Project).where(Project.workspace_id == test_workspace.id, Project.repo_url == "https://github.com/Lueyu/demo")
        )
    ).all()
    assert demo_projs == []

    # 7. Historical task progress remains readable; no new source task producer is used.
    real_task_id='dt_'+uuid4().hex[:24]
    task_row=DeviceTask(id=real_task_id,workspace_id=test_workspace.id,device_id=dev.id,kind='source.import_url',params_json={'url':'https://github.com/Lueyu/historical'},status='awaiting_user_auth',expires_at=datetime.now(timezone.utc)+timedelta(hours=1),progress_json={'verification_uri':'https://github.com/login/device','user_code':'WDJB-MJHT'})
    db_session.add(task_row)
    await db_session.flush()
    poll_res=await run_workflow_tool(db_session,ctx,RunWorkflowArgs(workflow='ingest',action='poll',params={'task_id':real_task_id}))
    assert poll_res['ok'] is True and poll_res['task_id']==real_task_id
    assert poll_res['card']['stage']=='awaiting_user_auth'
    assert poll_res['card']['user_code']=='WDJB-MJHT'
    assert poll_res['card']['verification_uri']=='https://github.com/login/device'

    # 8. Code profiles cannot produce a cloud Top-3 card. Explicit repository selection uses WSS.
    prof_res=await run_workflow_tool(db_session,ctx,RunWorkflowArgs(workflow='ingest',action='start',params={'url':'https://github.com/Lueyu'}))
    assert prof_res['ok'] is False and prof_res['error_code']=='REPOSITORY_URL_REQUIRED'
    assert gh_calls==0
    approved=install_approved_repository_edge(monkeypatch)
    sel_res=await run_workflow_tool(db_session,ctx,RunWorkflowArgs(workflow='ingest',action='select_repos',params={'urls':['https://github.com/Lueyu/r1'],'profile_url':'https://github.com/Lueyu'}))
    assert sel_res['ok'] is True
    assert len(sel_res['project_ids'])==1 and sel_res['task_ids']==[]
    assert sel_res['card']['stage']=='done'
    assert approved.dispatch_rpc.call_args.kwargs['method']=='repo_resolve_or_fetch_v2'
    assert (await db_session.scalars(select(DeviceTask).where(DeviceTask.workspace_id==test_workspace.id))).all()==[task_row]
    # 9. Undo support for jd & profile_experience T1 create
    from app.domains.ingest.plugin import undo_create_jd, undo_create_profile_experience

    await undo_create_jd(db_session, ctx, jd_create["before"])
    assert await db_session.get(JdSource, jd_id) is None
    await undo_create_profile_experience(db_session, ctx, exp_create["before"])
    assert (await db_session.get(MemoryItem, exp_id)).status == MemoryItem.STATUS_DISMISSED

    # 10. Demo principal is denied T1 ingest start via PolicyEngine
    demo_decision = PolicyEngine().decide(
        PolicyPrincipal(is_demo=True, channel="web"),
        RuntimeCapabilities(),
        None,
        (INGEST_PLUGIN.workflows[0], INGEST_PLUGIN.workflows[0].actions["start"]),
    )
    assert demo_decision.kind == "deny"
    assert demo_decision.reason_code == "DEMO_READ_ONLY"


async def _async_str(val: str) -> str:
    return val


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["auth_required", "anti_bot_blocked", "login_wall_requires_capture"])
async def test_public_page_requiring_capture_offers_recovery_without_writing(monkeypatch, status):
    from app.domains.ingest import workflow
    from app.domains.ingest.router import classify_ingest_url

    async def blocked(*args, **kwargs):
        return {"fetch_status": status, "fetch_warning": "请在浏览器打开"}

    monkeypatch.setattr(workflow, "fetch_external_source_bundle", blocked)
    decision = classify_ingest_url("https://example.com/portfolio")
    assert decision.execution_location == "cloud"
    result = await workflow._persist_static_webpage(
        None, SimpleNamespace(id=1), decision, target_kind="project", name_override=None, role_hint=None,
    )
    assert result["status"] == "login_wall"
    assert result["card"]["execution_location"] == "browser_extension_or_screenshot"
    assert result["card"]["summary"] == "请在浏览器打开"
    assert result["card"]["project_id"] is None
    assert "paste_text" in result["card"]["fallback_actions"]
