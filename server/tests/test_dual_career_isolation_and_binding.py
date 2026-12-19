"""Wave 5A regressions: Dual-career activation, 1-account-1-career lock, declarative capability isolation & Online Judge snapshots."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.ai.harness.contracts import RuntimeCapabilities
from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.generic.code_tools import (
    CodeListTreeArgs,
    CodeReadSkeletonsArgs,
    CodeReadSlicesArgs,
    CodeSearchTextArgs,
    CodeSliceSpec,
    code_list_tree_tool,
    code_read_skeletons_tool,
    code_read_slices_tool,
    code_search_text_tool,
)
from app.ai.harness.tools.generic.exec_tools import (
    RunReadonlyCommandArgs,
    SandboxRunArgs,
    run_readonly_command_tool,
    sandbox_run_tool,
)
from app.ai.harness.tools.generic.local_plugin_tool import CallLocalPluginArgs, call_local_plugin_tool
from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.toolset import (
    CODE_TOOL_ORDER,
    EXEC_TOOL_ORDER,
    LOCAL_PLUGIN_TOOL_NAME,
    ToolsetComposer,
)
from app.ai.packs import (
    build_pack_binding_state,
    require_pack_capability,
    require_pack_switch_allowed,
)
from app.ai.rsi.online_judge import enqueue_rsi_eval_job
from app.ai.rsi.snapshots import (
    build_exam_generation_snapshot,
    build_exam_scoring_snapshot,
    build_study_chat_snapshot,
    build_voice_report_snapshot,
)
from app.main import app
from app.models import Exam, Question, StudySession, User, Workspace
from app.models.auth import AuthAccount, AuthSession, AuthThrottle
from app.models.rsi import RsiEvalJob
from app.platform.runtime.product_boundary import PRODUCT_CAPABILITIES, get_product_capability_matrix, require_new_pack


@pytest_asyncio.fixture
async def clean_auth_state(db_session):
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthThrottle))
    await db_session.execute(delete(AuthAccount))
    await db_session.commit()
    yield
    await db_session.rollback()
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthThrottle))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(Workspace).where(Workspace.slug.like("u-p5a-%")))
    await db_session.execute(delete(User).where(User.email.like("acct-%@accounts.local.invalid")))
    await db_session.commit()


def test_dual_flagship_product_boundary_and_frozen_invariants() -> None:
    matrix = get_product_capability_matrix()
    assert matrix["ai_engineering_pack"]["status"] == "active_new"
    assert matrix["ai_engineering_pack"]["new_creation"] is True
    assert matrix["management_consulting_pack"]["status"] == "active_new"
    assert matrix["management_consulting_pack"]["new_creation"] is True
    assert matrix["management_consulting_pack"]["switch_to_ai_engineering"] is False
    for frozen_key in (
        "custom_pack_creation",
        "local_dynamic_plugins",
        "browser_extension_pairing",
        "nightly_auto_dreaming",
    ):
        assert PRODUCT_CAPABILITIES[frozen_key]["status"] == "frozen"
        assert PRODUCT_CAPABILITIES[frozen_key]["new_creation"] is False

    require_new_pack("ai-engineering")
    require_new_pack("management-consulting")
    with pytest.raises(HTTPException) as exc:
        require_new_pack("custom.demo")
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "PACK_CREATION_FROZEN"


def test_binding_helper_lock_transitions_and_capability_gate() -> None:
    ws_unlocked = SimpleNamespace(
        pack_id="management-consulting",
        industry_key="management_consulting",
        preferences={"onboarding": {}},
    )
    st0 = build_pack_binding_state(ws_unlocked, session_count=0, exam_count=0)
    assert st0["pack_id"] == "management-consulting"
    assert st0["locked"] is False
    assert st0["can_switch"] is True
    assert st0["recommended_action"] is None
    require_pack_switch_allowed(ws_unlocked, "ai-engineering", session_count=0, exam_count=0)

    # Lock via wizard completion or session/exam activity
    ws_wizard_done = SimpleNamespace(
        pack_id="management-consulting",
        industry_key="management_consulting",
        preferences={"onboarding": {"wizard_completed_at": "2026-12-19T12:00:00+00:00"}},
    )
    st_locked = build_pack_binding_state(ws_wizard_done, session_count=0, exam_count=0)
    assert st_locked["locked"] is True
    assert st_locked["can_switch"] is False
    assert st_locked["recommended_action"] == "register_new_account"

    # Same-pack update stays allowed; cross-pack switch returns 409 PACK_BINDING_LOCKED
    require_pack_switch_allowed(ws_wizard_done, "management-consulting", session_count=0, exam_count=0)
    with pytest.raises(HTTPException) as exc_lock:
        require_pack_switch_allowed(ws_wizard_done, "ai-engineering", session_count=0, exam_count=0)
    assert exc_lock.value.status_code == 409
    assert exc_lock.value.detail["code"] == "PACK_BINDING_LOCKED"
    assert exc_lock.value.detail["recommended_action"] == "register_new_account"

    # Activity lock even without wizard completion
    with pytest.raises(HTTPException) as exc_act:
        require_pack_switch_allowed(ws_unlocked, "ai-engineering", session_count=1, exam_count=0)
    assert exc_act.value.status_code == 409
    assert exc_act.value.detail["code"] == "PACK_BINDING_LOCKED"

    # Capability gates driven by PackContract
    with pytest.raises(HTTPException) as exc_cap:
        require_pack_capability(ws_unlocked, "repo_scan")
    assert exc_cap.value.status_code == 403
    assert exc_cap.value.detail["code"] == "PACK_CAPABILITY_DISABLED"
    assert exc_cap.value.detail["capability"] == "repo_scan"
    require_pack_capability(ws_unlocked, "case_exhibit")

    ws_ai = SimpleNamespace(pack_id="ai-engineering", industry_key="tech_ai", preferences={})
    require_pack_capability(ws_ai, "repo_scan")
    require_pack_capability(ws_ai, "code_ide")
    with pytest.raises(HTTPException) as exc_ai_case:
        require_pack_capability(ws_ai, "case_exhibit")
    assert exc_ai_case.value.status_code == 403
    assert exc_ai_case.value.detail["code"] == "PACK_CAPABILITY_DISABLED"


@pytest.mark.asyncio
async def test_registration_onboarding_and_settings_pack_binding_lock_lifecycle(
    db_session,
    clean_auth_state,
) -> None:
    transport = ASGITransport(app=app)
    uname = f"p5a_{uuid4().hex[:8]}"
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # 1. Register directly into management-consulting track
        reg = await client.post(
            "/api/v1/auth/register",
            json={
                "username": uname,
                "password": "SafePassword123",
                "pack_id": "management-consulting",
            },
        )
        assert reg.status_code == 201, reg.text
        ws_id = reg.json()["workspace"]["id"]
        assert reg.json()["workspace"]["pack_id"] == "management-consulting"
        assert reg.json()["workspace"]["industry_key"] == "management_consulting"

        # 2. Onboarding state exposes pack_binding, ui_capabilities & both active available_packs
        st0 = await client.get("/api/v1/onboarding/state")
        assert st0.status_code == 200, st0.text
        body0 = st0.json()
        assert body0["pack_binding"]["pack_id"] == "management-consulting"
        assert body0["pack_binding"]["locked"] is False
        assert body0["ui_capabilities"]["repo_scan"] is False
        assert body0["ui_capabilities"]["code_ide"] is False
        assert body0["ui_capabilities"]["case_exhibit"] is True
        avail_ids = {p["id"] for p in body0["available_packs"]}
        assert {"ai-engineering", "management-consulting"} <= avail_ids

        # 3. Before locking, user can freely switch back & forth in onboarding
        sw1 = await client.patch(
            "/api/v1/onboarding/state",
            json={"action": "save_profile", "pack_id": "ai-engineering"},
        )
        assert sw1.status_code == 200 and sw1.json()["workspace"]["pack_id"] == "ai-engineering"
        sw2 = await client.patch(
            "/api/v1/onboarding/state",
            json={
                "action": "save_profile",
                "pack_id": "management-consulting",
                "target_role": "管理咨询顾问",
                "target_level": "senior_3_5",
            },
        )
        assert sw2.status_code == 200 and sw2.json()["workspace"]["pack_id"] == "management-consulting"

        # 4. Complete wizard -> locks career binding permanently (even after replay_wizard!)
        done = await client.patch("/api/v1/onboarding/state", json={"action": "complete_wizard"})
        assert done.status_code == 200
        assert done.json()["pack_binding"]["locked"] is True
        assert done.json()["pack_binding"]["recommended_action"] == "register_new_account"

        # Replay wizard cannot unlock pack binding
        replay = await client.patch("/api/v1/onboarding/state", json={"action": "replay_wizard"})
        assert replay.status_code == 200
        assert replay.json()["pack_binding"]["locked"] is True

        # 5. Cross-pack switch rejected across onboarding, settings/workspace, settings/workspaces/{id}
        blocked_ob = await client.patch(
            "/api/v1/onboarding/state",
            json={"action": "save_profile", "pack_id": "ai-engineering"},
        )
        assert blocked_ob.status_code == 409, blocked_ob.text
        assert blocked_ob.json()["detail"]["code"] == "PACK_BINDING_LOCKED"
        assert blocked_ob.json()["detail"]["recommended_action"] == "register_new_account"

        blocked_ws = await client.patch(
            "/api/v1/settings/workspace",
            json={"pack_id": "ai-engineering"},
        )
        assert blocked_ws.status_code == 409, blocked_ws.text
        assert blocked_ws.json()["detail"]["code"] == "PACK_BINDING_LOCKED"

        blocked_ws_id = await client.patch(
            f"/api/v1/settings/workspaces/{ws_id}",
            json={"industry_key": "tech_ai"},
        )
        assert blocked_ws_id.status_code == 409, blocked_ws_id.text
        assert blocked_ws_id.json()["detail"]["code"] == "PACK_BINDING_LOCKED"

        # 6. Same-pack profile/role/level/focus updates ALWAYS succeed even when locked
        same_ob = await client.patch(
            "/api/v1/onboarding/state",
            json={
                "action": "save_profile",
                "pack_id": "management-consulting",
                "target_role": "大厂战略分析",
                "target_level": "P7",
                "focus_domains": ["MECE 商业案例拆解", "北极星指标拆解与增长杠杆"],
            },
        )
        assert same_ob.status_code == 200, same_ob.text
        assert same_ob.json()["workspace"]["target_role"] == "大厂战略分析"

        same_ws = await client.patch(
            "/api/v1/settings/workspace",
            json={"target_role": "MBB Senior Associate", "target_level": "P8"},
        )
        assert same_ws.status_code == 200, same_ws.text
        assert same_ws.json()["workspace"]["target_role"] == "MBB Senior Associate"

        # 7. Settings overview exposes additive pack_binding & ui_capabilities
        ov = await client.get("/api/v1/settings/overview")
        assert ov.status_code == 200, ov.text
        assert ov.json()["pack_binding"]["locked"] is True
        assert ov.json()["pack_binding"]["pack_id"] == "management-consulting"
        assert ov.json()["ui_capabilities"]["repo_scan"] is False
        assert ov.json()["ui_capabilities"]["case_exhibit"] is True


@pytest.mark.asyncio
async def test_consulting_http_capability_isolation_and_valid_consulting_flows(
    db_session,
    enrolled_default_owner,
) -> None:
    mc_ws = Workspace(
        slug=f"mc-iso-{uuid4().hex[:8]}",
        name="Consulting Isolation",
        pack_id="management-consulting",
        industry_key="management_consulting",
        target_role="管理咨询顾问",
        is_demo=False,
    )
    ai_ws = Workspace(
        slug=f"ai-iso-{uuid4().hex[:8]}",
        name="AI Isolation",
        pack_id="ai-engineering",
        industry_key="tech_ai",
        target_role="AI Agent 工程师",
        is_demo=False,
    )
    db_session.add_all([mc_ws, ai_ws])
    await db_session.flush()
    mc_q = Question(
        workspace_id=mc_ws.id,
        short_code=f"MC-CP-{uuid4().hex[:8]}",
        title="某现制茶饮华东区单店净利下滑 22% MECE 止血方案",
        qtype="case_proposal",
        topic="profitability",
        rubric={
            "points": [
                {
                    "title": "MECE 利润树",
                    "detail": "按收入（杯量×实收客单价）与成本（COGS/包材/平台佣金/固定租金）互斥穷举拆解。",
                }
            ]
        },
        answer_html="拆分收入与外卖成本结构。",
    )
    db_session.add(mc_q)
    await db_session.commit()

    mc_ws_id, ai_ws_id = mc_ws.id, ai_ws.id
    mc_headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": mc_ws.slug}
    ai_headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ai_ws.slug}

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000") as client:
            # --- Consulting BLOCKED on repo_scan / code_ide / sandbox endpoints (403 PACK_CAPABILITY_DISABLED) ---
            r_repo = await client.post(
                "/api/v1/projects",
                headers=mc_headers,
                json={"kind": "github", "repo_url": "https://github.com/org/repo", "name": "repo"},
            )
            assert r_repo.status_code == 403 and r_repo.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_scan = await client.post(
                "/api/v1/projects/scan-url",
                headers=mc_headers,
                json={"url": "https://github.com/org/repo"},
            )
            assert r_scan.status_code == 403 and r_scan.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_card = await client.post(
                "/api/v1/project-cards/import",
                headers=mc_headers,
                json={"schema_version": "project_card.v1"},
            )
            assert r_card.status_code == 403 and r_card.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_gh = await client.get("/api/v1/projects/github-repos", headers=mc_headers)
            assert r_gh.status_code == 403 and r_gh.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_sp_get = await client.get("/api/v1/devices/source-policy", headers=mc_headers)
            assert r_sp_get.status_code == 403 and r_sp_get.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_sp_patch = await client.patch(
                "/api/v1/devices/source-policy",
                headers=mc_headers,
                json={"allow_cloud_source_transfer": True},
            )
            assert r_sp_patch.status_code == 403 and r_sp_patch.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_dt = await client.post(
                "/api/v1/devices/tasks",
                headers=mc_headers,
                json={"kind": "project.scan", "params": {"repo": "demo"}},
            )
            assert r_dt.status_code == 403 and r_dt.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_sb = await client.post(
                "/api/v1/sandbox/verify",
                headers=mc_headers,
                json={"purpose": "snippet_verify", "code": "print(1)"},
            )
            assert r_sb.status_code == 403 and r_sb.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_code_exam = await client.post(
                "/api/v1/exams",
                headers=mc_headers,
                json={"kind": "diagnosis", "question_count": 1, "practical_format": "code"},
            )
            assert r_code_exam.status_code == 403 and r_code_exam.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_code_ia = await client.post(
                "/api/v1/exams",
                headers=mc_headers,
                json={
                    "kind": "bank_exam",
                    "question_count": 1,
                    "interview_agent": {
                        "mode": "practice",
                        "source": "bank",
                        "question_types": ["code"],
                    },
                },
            )
            assert r_code_ia.status_code == 403 and r_code_ia.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            r_live_code = await client.post(
                "/api/v1/tasks/live-exam",
                headers=mc_headers,
                json={
                    "question_count": 2,
                    "interview_agent": {
                        "mode": "test",
                        "source": "ai_live",
                        "question_types": ["code"],
                    },
                },
            )
            assert r_live_code.status_code == 403 and r_live_code.json()["detail"]["code"] == "PACK_CAPABILITY_DISABLED"

            # --- Consulting SUCCEEDS on manual case portfolio, study chat, and case_proposal exam ---
            r_manual = await client.post(
                "/api/v1/projects",
                headers=mc_headers,
                json={
                    "kind": "manual",
                    "name": "华东茶饮盈利诊断案例",
                    "description": "90 天门店毛利止血咨询项目",
                },
            )
            assert r_manual.status_code in (200, 201), r_manual.text
            proj_id = r_manual.json()["id"]
            r_manual_upd = await client.patch(
                f"/api/v1/projects/{proj_id}/profile",
                headers=mc_headers,
                json={"profile": {"role": "项目核心分析顾问"}},
            )
            assert r_manual_upd.status_code == 200, r_manual_upd.text

            r_chat = await client.post(
                "/api/v1/study/sessions",
                headers=mc_headers,
                json={"title": "Case 盈利拆解演练"},
            )
            assert r_chat.status_code in (200, 201), r_chat.text

            r_case_exam = await client.post(
                "/api/v1/exams",
                headers=mc_headers,
                json={
                    "kind": "bank_exam",
                    "question_count": 1,
                    "practical_format": "case_proposal",
                    "question_ids": [mc_q.id],
                },
            )
            assert r_case_exam.status_code in (200, 201), r_case_exam.text
            assert r_case_exam.json()["questions"][0]["qtype"] == "case_proposal"

            # --- AI Engineering RETAINS full repo_scan / source-policy capability ---
            r_ai_sp = await client.get("/api/v1/devices/source-policy", headers=ai_headers)
            assert r_ai_sp.status_code == 200, r_ai_sp.text
    finally:
        await db_session.rollback()
        await db_session.execute(delete(Exam).where(Exam.workspace_id.in_((mc_ws_id, ai_ws_id))))
        await db_session.execute(delete(Workspace).where(Workspace.id.in_((mc_ws_id, ai_ws_id))))
        await db_session.commit()


@pytest.mark.asyncio
async def test_harness_toolset_direct_tool_and_workflow_isolation(db_session) -> None:
    ensure_plugins_bootstrapped()
    reg = get_harness_registry()
    if not reg.packs.all():
        reg.packs.load_default_packs()

    mc_pack = reg.packs.get("management-consulting")
    ai_pack = reg.packs.get("ai-engineering")
    assert mc_pack is not None and ai_pack is not None

    # 1. ToolsetComposer: consulting exposes 0 code/exec/plugin tools even with live docker device
    rich_runtime = RuntimeCapabilities(
        paired_devices=("1",),
        online_devices=("1",),
        device_capabilities=frozenset({"codekit", "readonly_exec", "docker"}),
        web_search_enabled=True,
        cloud_source_transfer_enabled=True,
    )
    composer = ToolsetComposer()
    mc_tool_names = {s.name for s in composer.compose_specs(rich_runtime, registry=reg, pack=mc_pack)}
    forbidden_for_mc = {*CODE_TOOL_ORDER, *EXEC_TOOL_ORDER, LOCAL_PLUGIN_TOOL_NAME}
    assert mc_tool_names.isdisjoint(forbidden_for_mc), f"Leaked code tools to consulting: {mc_tool_names & forbidden_for_mc}"

    ai_tool_names = {s.name for s in composer.compose_specs(rich_runtime, registry=reg, pack=ai_pack)}
    assert set(CODE_TOOL_ORDER) <= ai_tool_names
    assert "sandbox_run" in ai_tool_names
    assert LOCAL_PLUGIN_TOOL_NAME not in ai_tool_names

    # Consulting pack skills (/case, /pei) resolve cleanly
    assert reg.packs.resolve_skill("case", "management-consulting") is not None
    assert reg.packs.resolve_skill("pei", "management-consulting") is not None
    assert reg.packs.resolve_skill("case", "ai-engineering") is None

    # 2. Direct invocation of code/exec/plugin tools fails closed on management-consulting
    mc_ws = Workspace(
        slug=f"mc-harness-{uuid4().hex[:8]}",
        name="MC Harness",
        pack_id="management-consulting",
        industry_key="management_consulting",
        is_demo=False,
    )
    ai_ws = Workspace(
        slug=f"ai-harness-{uuid4().hex[:8]}",
        name="AI Harness",
        pack_id="ai-engineering",
        industry_key="tech_ai",
        is_demo=False,
    )
    db_session.add_all([mc_ws, ai_ws])
    await db_session.flush()
    mc_sess = StudySession(workspace_id=mc_ws.id, title="MC Case", context={})
    ai_sess = StudySession(workspace_id=ai_ws.id, title="AI Chat", context={})
    db_session.add_all([mc_sess, ai_sess])
    await db_session.commit()

    mc_ws_id, ai_ws_id = mc_ws.id, ai_ws.id
    mc_ctx = AgentToolContext(
        workspace_id=mc_ws.id,
        session_id=mc_sess.id,
        pack_id="management-consulting",
        pack_contract=mc_pack,
        paired_devices=("1",),
        online_devices=("1",),
        device_capabilities=frozenset({"codekit", "readonly_exec", "docker"}),
    )
    ai_ctx = AgentToolContext(
        workspace_id=ai_ws.id,
        session_id=ai_sess.id,
        pack_id="ai-engineering",
        pack_contract=ai_pack,
    )

    try:
        for res in (
            await code_list_tree_tool(db_session, mc_ctx, CodeListTreeArgs()),
            await code_read_skeletons_tool(db_session, mc_ctx, CodeReadSkeletonsArgs(paths=["main.py"])),
            await code_read_slices_tool(
                db_session,
                mc_ctx,
                CodeReadSlicesArgs(slices=[CodeSliceSpec(path="main.py", start_line=1, end_line=10)]),
            ),
            await code_search_text_tool(db_session, mc_ctx, CodeSearchTextArgs(query="def")),
            await run_readonly_command_tool(db_session, mc_ctx, RunReadonlyCommandArgs(repo="demo", argv=["git", "log", "-n", "1"])),
            await sandbox_run_tool(db_session, mc_ctx, SandboxRunArgs(code="print(1)")),
        ):
            assert res["ok"] is False
            assert res["error_code"] == "PACK_FORBIDDEN"

        with pytest.raises(HTTPException) as exc_plug:
            await call_local_plugin_tool(
                db_session,
                mc_ctx,
                CallLocalPluginArgs(plugin_id="p", tool_name="t"),
            )
        assert exc_plug.value.detail["code"] == "FEATURE_FROZEN"

        # 3. Workflow isolation: AI Engineering blocked on consulting-only `case`; consulting blocked on `edge_code`/`project_deep_dive`
        ai_case = await run_workflow_tool(
            db_session,
            ai_ctx,
            RunWorkflowArgs(workflow="case", action="start", params={"topic": "茶饮毛利下降"}),
        )
        assert ai_case["ok"] is False
        assert ai_case["error_code"] == "PACK_FORBIDDEN"

        mc_edge = await run_workflow_tool(
            db_session,
            mc_ctx,
            RunWorkflowArgs(workflow="edge_code", action="scan_status", params={"job_id": "scan_1"}),
        )
        assert mc_edge["ok"] is False
        assert mc_edge["error_code"] == "PACK_FORBIDDEN"

        mc_deep = await run_workflow_tool(
            db_session,
            mc_ctx,
            RunWorkflowArgs(workflow="project_deep_dive", action="start", params={"question": "trace auth flow"}),
        )
        assert mc_deep["ok"] is False
        assert mc_deep["error_code"] == "PACK_FORBIDDEN"

        # Consulting SUCCEEDS on `case` workflow
        mc_case_ok = await run_workflow_tool(
            db_session,
            mc_ctx,
            RunWorkflowArgs(
                workflow="case",
                action="start",
                params={"topic": "连锁茶饮毛利下滑", "track": "consulting_upgrade"},
            ),
        )
        assert mc_case_ok["ok"] is True
        assert mc_case_ok["workflow"] == "case"
    finally:
        await db_session.rollback()
        await db_session.execute(delete(Exam).where(Exam.workspace_id.in_((mc_ws_id, ai_ws_id))))
        await db_session.execute(delete(Workspace).where(Workspace.id.in_((mc_ws_id, ai_ws_id))))
        await db_session.commit()


def test_online_judge_snapshots_enrich_all_four_surfaces_with_bounded_redacted_content() -> None:
    # 1. exam_generation
    qs = [
        SimpleNamespace(
            qtype="single_choice",
            difficulty=4,
            title="HNSW 图检索在过滤条件极严格时如何避免召回塌陷？",
            options=["Iterative Scan 动态扩搜", "增大 efSearch 至无穷", "禁用过滤", "随机抽样"],
            rubric={"max_points": 5, "answer_index": 0, "criteria": [{"title": "理解过滤后召回衰减机制"}]},
            answer_html="<p>使用 <b>Iterative Scan</b> 并配合预过滤兜底，绝不泄露 sk-secret1234567890abcdef。</p>",
        ),
        SimpleNamespace(
            qtype="case_proposal",
            difficulty=4,
            title="茶饮品牌毛利下滑 22% MECE 盈利诊断",
            options=None,
            rubric={"max_points": 10, "criteria": [{"title": "MECE 利润树"}, {"title": "90天止血动作"}]},
            answer_html="<p>拆分堂食与外卖单杯经济。</p>",
        ),
    ]
    gen_snap = build_exam_generation_snapshot(
        exam_id=101,
        task_id="task_gen_1",
        model="deepseek-chat",
        outcome="ai_first_pass",
        target_total=2,
        bank_filled_count=0,
        summary={"topic": "RAG"},
        final_questions=qs,
    )
    assert len(gen_snap["sample_questions"]) == 2
    assert "HNSW" in gen_snap["sample_questions"][0]["title"]
    assert gen_snap["sample_questions"][0]["options"][0] == "Iterative Scan 动态扩搜"
    assert gen_snap["sample_questions"][0]["rubric"]["criteria"] == ["理解过滤后召回衰减机制"]
    assert "sk-secret1234567890abcdef" not in json.dumps(gen_snap, ensure_ascii=False)
    assert len(json.dumps(gen_snap["sample_questions"], ensure_ascii=False).encode("utf-8")) <= 4096

    # 2. exam_scoring
    steps = [
        SimpleNamespace(
            order_no=1,
            input_json={
                "qtype": "open",
                "title": "如何设计幂等异步任务消费状态机？",
                "submitted_answer": {"text_answer": "通过唯一幂等键与事务级 outbox 表原子落库。"},
                "rubric": {"max_points": 10, "criteria": [{"title": "幂等键设计"}, {"title": "租约恢复"}]},
            },
            result_json={
                "points": 8.0,
                "max_points": 10.0,
                "verdict": "PARTIAL",
                "reasoning": "幂等键与 outbox 正确，缺少租约过期 fencing token 说明。",
                "criterion_scores": [{"answer_quotes": ["唯一幂等键与事务级 outbox 表"]}],
            },
        )
    ]
    score_snap = build_exam_scoring_snapshot(
        run_id="run-99",
        exam_id=101,
        mode="OFFICIAL",
        score=80.0,
        gained_points=8.0,
        total_points=10.0,
        steps=steps,
    )
    step0 = score_snap["step_results"][0]
    assert "幂等异步任务" in step0["question_stem"]
    assert "outbox" in step0["user_answer_excerpt"]
    assert step0["rubric"]["criteria"] == ["幂等键设计", "租约恢复"]
    assert "fencing token" in step0["rationale_excerpt"]
    assert step0["evidence_quotes"] == ["唯一幂等键与事务级 outbox 表"]

    # 3. voice_report
    voice_snap = build_voice_report_snapshot(
        exam_id=202,
        model="deepseek-chat",
        score=84,
        summary="结构清晰，定量口径自洽，需加强风险对冲说明。",
        answered_turns=[
            {
                "turn_index": 1,
                "question": "如何定位华东区单店净利下滑 22% 的主因？",
                "transcript": "我先拆单店利润等于杯量乘实收客单减成本，发现外卖占比涨了16个百分点。",
                "assisted": False,
            }
        ],
        report={
            "readiness_level": "almost_ready",
            "dimension_scores": [
                {"key": "mece", "label": "MECE 拆解", "score": 88, "evidence_quote": "单店利润等于杯量乘实收客单"}
            ],
            "skill_assessments": [
                {"skill_key": "mc-mece-structuring", "skill_name": "MECE", "verdict": "STRONG", "evidence_quote": "外卖占比涨了16个百分点"}
            ],
            "coaching_plan": [{"title": "演练 30 秒金字塔收口"}],
        },
        rag_matches=[{"title": "茶饮行业单店盈利模型"}],
        pack_id="management-consulting",
    )
    assert voice_snap["pack_id"] == "management-consulting"
    assert len(voice_snap["transcript_turns"]) == 1
    assert "外卖占比" in voice_snap["transcript_turns"][0]["transcript"]
    assert len(voice_snap["cited_evidence"]) == 2
    assert voice_snap["coaching_plan_titles"] == ["演练 30 秒金字塔收口"]

    # 4. study_chat
    chat_snap = build_study_chat_snapshot(
        turn={
            "row": SimpleNamespace(id=55, workspace_id=7, active_mode="chat"),
            "pack_id": "ai-engineering",
            "action": "project",
            "question": "核查我的代码里 retry 退避逻辑",
            "sources": [
                {"kind": "project_code", "label": "retry.py:12-30", "text": "def backoff(attempt): return min(30, 2 ** attempt)"}
            ],
            "online_wss": True,
            "paired_devices": ("1",),
            "online_devices": ("1",),
            "policy_mode": "workspace",
            "authorized_roots": ["agent-interview"],
            "managed_repos": ["agent-interview"],
        },
        trace={
            "calls": [{"reported_model": "deepseek-chat"}],
            "agent_react": {
                "stop_reason": "completed",
                "rounds_used": 2,
                "tool_calls_executed": 1,
                "steps": [
                    {
                        "tool": "code_read_slices",
                        "tool_target": "code_read_slices",
                        "status": "ok",
                        "round": 1,
                        "arguments_preview": '{"path": "retry.py"}',
                        "result_preview": "slices=[retry.py:12-30 exponential backoff cap 30s]",
                    }
                ],
            },
            "rag_diagnostics": {"hits": 1},
        },
        content="根据 retry.py:12-30，当前指数退避上限为 30 秒。",
        message_id=901,
    )
    assert chat_snap["evidence_excerpts"][0]["label"] == "retry.py:12-30"
    assert "backoff" in chat_snap["evidence_excerpts"][0]["excerpt"]
    assert chat_snap["tool_outputs"][0]["tool"] == "code_read_slices"
    assert "cap 30s" in chat_snap["tool_outputs"][0]["result_preview"]
    assert chat_snap["device_status"]["online_wss"] is True
    assert chat_snap["device_status"]["authorized_roots_count"] == 1


@pytest.mark.asyncio
async def test_online_judge_enriched_snapshots_persist_to_pg_and_scrub_secrets(
    db_session,
    test_workspace,
) -> None:
    uid = uuid4().hex[:8]
    snap = build_study_chat_snapshot(
        turn={
            "row": SimpleNamespace(id=1, workspace_id=test_workspace.id, active_mode="general"),
            "pack_id": "ai-engineering",
            "action": "project",
            "question": "检查配置",
            "sources": [{"kind": "project_code", "label": "cfg.py", "text": "api_key=sk-secret999888777666"}],
            "online_wss": False,
            "paired_devices": (),
            "online_devices": (),
            "policy_mode": "workspace",
        },
        trace={"calls": [{"reported_model": "deepseek-chat"}], "agent_react": {"stop_reason": "completed", "steps": []}},
        content="当前设备离线，无法读取本地代码。",
        message_id=999,
    )
    job_id = await enqueue_rsi_eval_job(
        target_kind="study_chat",
        target_id=f"p5a:{uid}",
        workspace_id=test_workspace.id,
        payload_snapshot=snap,
        session=db_session,
    )
    await db_session.commit()
    assert job_id is not None
    row = await db_session.scalar(select(RsiEvalJob).where(RsiEvalJob.id == job_id))
    assert row is not None
    persisted = row.payload_snapshot or {}
    assert persisted["evidence_excerpts"][0]["label"] == "cfg.py"
    assert persisted["device_status"]["online_wss"] is False
    assert "sk-secret999888777666" not in json.dumps(persisted, ensure_ascii=False)

