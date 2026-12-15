"""Batch 1B verification: Ephemeral Project Scanner, Async RL Curation, AI Target JD, and Plan Calendar."""
from __future__ import annotations

import io
import tempfile
import zipfile
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.api.deps import get_workspace
from app.api.v1 import benchmark, curation, daily_learning_plan, projects, tasks
from app.db import get_session
from app.domains.assessment.live_tasks.task_center import list_unified_workspace_tasks
from app.domains.bank.autonomous_curation import await_curation_task
from app.models import (
    BackgroundTask,
    CurationDecisionTrace,
    JdSource,
    MemoryItem,
    Project,
    Question,
)


def _build_test_app(db_session, ws) -> FastAPI:
    app = FastAPI()
    for r in (projects.router, curation.router, tasks.router, benchmark.router, daily_learning_plan.router):
        app.include_router(r)
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_workspace] = lambda: ws
    return app


def _make_zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "rag-engine/README.md",
            "# HybridRAG Engine\n"
            "基于 FastAPI + pgvector + Redis 构建企业级多路混合检索系统。\n"
            "通过 RRF 倒数排名融合与 Cross-Encoder 重排，将 Top-5 召回率提升 28%，P95 延迟降低到 180ms。\n"
            "关键架构权衡：采用异步分块入库与降级超时熔断保障高并发稳定性。\n",
        )
        zf.writestr(
            "rag-engine/pyproject.toml",
            '[project]\nname = "hybrid-rag-engine"\ndependencies = ["fastapi", "pgvector", "redis"]\n',
        )
        zf.writestr("rag-engine/app/retriever.py", "async def hybrid_search(query: str):\n    return []\n")
    return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize('profile',['cloud','self_hosted'])
async def test_ephemeral_zip_and_markdown_upload_zero_disk_persistence_and_url_scan(
    db_session, test_workspace, monkeypatch, tmp_path, profile
):
    monkeypatch.setenv('DEPLOYMENT_PROFILE',profile)
    app = _build_test_app(db_session, test_workspace)
    disk_writes: list[str] = []

    def _forbidden_temp(*args, **kwargs):
        disk_writes.append("tempfile")
        raise AssertionError("Ephemeral scanner must never create temp files on disk")

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _forbidden_temp)
    monkeypatch.setattr(tempfile, "mkstemp", _forbidden_temp)
    monkeypatch.setattr(tempfile, "mkdtemp", _forbidden_temp)

    before_tmp = set(Path(tmp_path).rglob("*"))

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. ZIP upload strictly in RAM
        zip_payload = _make_zip_bytes()
        resp_zip = await client.post(
            "/projects/scan-ephemeral-upload",
            files={"file": ("hybrid-rag.zip", zip_payload, "application/zip")},
            data={"role_hint": "AI Agent 工程师"},
        )
        if profile=='cloud':
            assert resp_zip.status_code==422 and 'CODE_ARCHIVE_LOCAL_ONLY' in resp_zip.text
            assert (await db_session.scalars(select(Project).where(Project.workspace_id==test_workspace.id))).all()==[]
        else:
            assert resp_zip.status_code == 200, resp_zip.text
            zdata = resp_zip.json()
            assert zdata["raw_file_persisted"] is False
            assert zdata["project"]["name"] == "HybridRAG Engine"
            assert "FastAPI" in zdata["dossier"]["stack"]
            assert "pgvector" in zdata["dossier"]["stack"]
            assert zdata["dossier"]["interview_probes"]
            assert len(zdata["memories_updated"]) >= 2
            assert all(m["mtype"] == "ProjectUnderstanding" and m["status"] == "ACTIVE" for m in zdata["memories_updated"])

        # 2. Markdown resume upload strictly in RAM
        md_bytes = (
            "# AgentOps Gateway\n"
            "主导多智能体工具调用网关，使用 Python、LangGraph、PostgreSQL 与 Docker。\n"
            "上线幂等重试与预算限流策略后，工具失败率下降 42%，吞吐达到 600 QPS。\n"
        ).encode("utf-8")
        resp_md = await client.post(
            "/projects/scan-ephemeral-upload",
            files={"file": ("agentops.md", md_bytes, "text/markdown")},
        )
        assert resp_md.status_code == 200, resp_md.text
        mdata = resp_md.json()
        assert mdata["raw_file_persisted"] is False
        assert mdata["project"]["name"] == "AgentOps Gateway"
        assert "LangGraph" in mdata["dossier"]["stack"]
        assert len(mdata["memories_updated"]) >= 1

        # Verify zero temp writes and zero raw bytes persisted in Project.meta
        assert not disk_writes
        assert set(Path(tmp_path).rglob("*")) == before_tmp
        saved_proj = await db_session.get(Project, (zdata if profile == "self_hosted" else mdata)["project"]["id"])
        assert saved_proj is not None
        assert saved_proj.meta.get("raw_file_persisted") is False
        assert "raw_bytes" not in saved_proj.meta

        # 3. SSRF private URL blocked
        bad_url = await client.post("/projects/scan-url", json={"url": "http://127.0.0.1:8000/internal"})
        assert bad_url.status_code == 422

        # 4. Offline repository imports fail closed; no cloud fetch or placeholder project.
        offline = await client.post('/projects/scan-url',json={'url':'https://github.com/example-org/agent-router','role_hint':'AI Backend Engineer'})
        assert offline.status_code==403
        assert offline.json()['detail']['code']=='DEVICE_REQUIRED'
        assert (await db_session.scalars(select(Project).where(Project.workspace_id==test_workspace.id,Project.repo=='agent-router'))).all()==[]
        from test_project_context import install_approved_repository_edge
        from app.domains.project import repository_import
        from types import SimpleNamespace
        hub=install_approved_repository_edge(monkeypatch)
        ok_url=await client.post('/projects/scan-url',json={'url':'https://github.com/example-org/agent-router','role_hint':'AI Backend Engineer'})
        assert ok_url.status_code==200,ok_url.text
        udata=ok_url.json()
        assert udata['project']['repo']=='agent-router'
        pid=udata['project']['id']
        assert await db_session.scalar(select(func.count()).select_from(MemoryItem).where(MemoryItem.workspace_id==test_workspace.id,MemoryItem.meta['project_id'].as_integer()==pid)) >= 1
        resync_ok=await client.post(f'/projects/{pid}/resync')
        assert resync_ok.status_code==200 and resync_ok.json()['project']['id']==pid
        monkeypatch.setattr(repository_import,'get_edge_ws_hub',lambda:SimpleNamespace(has_live_connection=lambda _:False))
        resync=await client.post(f'/projects/{pid}/resync')
        assert resync.status_code==403,resync.text
        detail=resync.json()['detail']
        assert detail['code'] == 'DEVICE_REQUIRED' and detail['ui_navigate'] == '/settings?tab=devices'
        assert detail['source_ready'] is False
        assert any('interviewbuddy daemon start' in s for s in detail['suggestions'])

@pytest.mark.asyncio
async def test_async_interview_notes_curation_and_rl_feedback_loop(db_session, test_workspace, monkeypatch):
    from tests.curation_fixtures import inject_curation_reply

    # The adapter deliberately admits an exact duplicate. The database must still reject it.
    calls = inject_curation_reply(monkeypatch, actions=("ADAPT", "ADMIT", "ADMIT", "SKIP", "SKIP"))
    ws = test_workspace
    ws.target_role = "AI Agent 应用开发工程师"
    # Seed one project dossier + one existing bank question to trigger ADAPT, ADMIT, and SKIP (dedup + noise)
    db_session.add(
        Project(
            workspace_id=ws.id,
            name="HybridRAG Engine",
            repo_url="",
            owner="",
            repo="",
            branch="",
            status="SUCCESS",
            meta={
                "kind": "ephemeral_upload",
                "description": "基于 pgvector、FastAPI 和 Redis 的多路混合 RAG 检索引擎与重排系统",
                "stack": ["Python", "FastAPI", "pgvector", "Redis", "RAG"],
                "profile": {"background": "RAG 混合检索与 RRF 重排", "stack": "FastAPI, pgvector, Redis"},
            },
        )
    )
    db_session.add(
        MemoryItem(
            workspace_id=ws.id,
            mtype="CareerGoal",
            tier=MemoryItem.TIER_LONG_TERM,
            content="目标是拿到 AI Agent 平台工程 P6 Offer，重点提升评测与可观测能力。",
            status=MemoryItem.STATUS_ACTIVE,
        )
    )
    db_session.add(
        Question(
            short_code=f"Q-EX-{ws.id}",
            workspace_id=ws.id,
            title="什么是 RAG 中的 RRF 融合算法？",
            qtype="open",
            topic="rag",
            difficulty=3,
            source_type="USER_PRIVATE",
        )
    )
    await db_session.commit()

    app = _build_test_app(db_session, ws)
    pasted_notes = "\n".join([
        "1. 在高并发 RAG 混合检索系统中，如何用 pgvector 和 Redis 平衡召回率与 P95 延迟？",
        "2. 如何设计一个自动化 LLM Agent 评测集与回归基准测试？",
        "3. 什么是 RAG 中的 RRF 融合算法？",
        "4. 请先做一个 3 分钟自我介绍，期望薪资是多少？",
        "5. 临床外科手术缝合有哪些基础步骤？",
    ])

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/tasks/import-interview-notes",
            json={"pasted_text": pasted_notes, "source_kind": "text", "company": "字节跳动"},
        )
        assert resp.status_code == 202, resp.text
        task_payload = resp.json()
        task_id = task_payload["id"]
        assert task_payload["kind"] == "import_interview_notes"
        assert task_payload["task_type"] == "import_interview_notes"

        # Wait for async curation background task to finish cleanly
        await await_curation_task(task_id, timeout=10.0)

        # Verify visible in unified Task Center
        unified = await list_unified_workspace_tasks(db_session, ws.id)
        matching_tasks = [t for t in unified["tasks"] if t["id"] == task_id]
        assert len(matching_tasks) == 1
        assert matching_tasks[0]["status"] == BackgroundTask.STATUS_COMPLETED
        assert matching_tasks[0]["progress_pct"] == 100
        assert [stage["status"] for stage in matching_tasks[0]["stages"]] == ["done"] * 4

        # Verify CurationDecisionTrace rows contain ADMIT, ADAPT, and SKIP
        traces = (
            await db_session.scalars(
                select(CurationDecisionTrace)
                .where(CurationDecisionTrace.workspace_id == ws.id, CurationDecisionTrace.task_id == task_id)
                .order_by(CurationDecisionTrace.id)
            )
        ).all()
        assert len(calls) == 1 and calls[0][1].workspace_id == ws.id
        assert len(traces) == 5
        assert sum(t.implicit_signals_json["review"]["decision_source"] == "exact_duplicate" for t in traces) == 1
        actions = {t.ai_action for t in traces}
        assert CurationDecisionTrace.ACTION_ADAPT in actions
        assert CurationDecisionTrace.ACTION_ADMIT in actions
        assert CurationDecisionTrace.ACTION_SKIP in actions

        # Verify GET /bank/curation/admitted
        admitted_res = await client.get("/bank/curation/admitted")
        assert admitted_res.status_code == 200
        admitted_items = admitted_res.json()["items"]
        assert len(admitted_items) >= 2
        adapted_item = next((i for i in admitted_items if i["ai_action"] == "ADAPT"), None)
        assert adapted_item is not None
        assert adapted_item["matched_project"] == "HybridRAG Engine"
        assert adapted_item["answer_markdown"]

        # Verify GET /bank/curation/filtered (30-day SKIP pool)
        filtered_res = await client.get("/bank/curation/filtered")
        assert filtered_res.status_code == 200
        filtered_items = filtered_res.json()["items"]
        assert len(filtered_items) >= 2

        # Dismiss an admitted item -> explicit_reward = -1 and hidden from admitted list
        dismiss_trace_id = admitted_items[0]["trace_id"]
        dismiss_res = await client.post(
            f"/bank/curation/{dismiss_trace_id}/feedback",
            json={"action": "dismiss", "reason": "已经完全掌握"},
        )
        assert dismiss_res.status_code == 200, dismiss_res.text
        assert dismiss_res.json()["explicit_reward"] == -1
        assert dismiss_res.json()["archived"] is True

        admitted_after_dismiss = (await client.get("/bank/curation/admitted")).json()["items"]
        assert all(i["trace_id"] != dismiss_trace_id for i in admitted_after_dismiss)

        recoverable = (await client.get("/bank/curation/filtered")).json()["items"]
        removed = next(item for item in recoverable if item["trace_id"] == dismiss_trace_id)
        assert removed["explicit_reward"] == -1
        restored = await client.post(f"/bank/curation/{dismiss_trace_id}/feedback", json={"action": "salvage"})
        original_id = admitted_items[0]["question_id"]
        assert restored.json()["admitted_question_id"] == original_id
        restored_row = await db_session.get(Question, original_id, populate_existing=True)
        assert not restored_row.generation_meta["archived"]
        assert restored_row.generation_meta["assessment_use"] == "PRACTICE_ONLY"
        assert restored_row.generation_meta["origin"] == "library_import"
        assert adapted_item["original_title"].startswith("在高并发 RAG")
        assert adapted_item["decision_source"] == "llm"
        assert any(i["decision_source"] == "exact_duplicate" for i in filtered_items)

        # Salvage a SKIP item -> explicit_reward = +1, creates Question, moves from filtered -> admitted
        salvage_trace_id = filtered_items[0]["trace_id"]
        salvage_res = await client.post(
            f"/bank/curation/{salvage_trace_id}/feedback",
            json={"action": "salvage", "reason": "想保留做对比练习"},
        )
        assert salvage_res.status_code == 200, salvage_res.text
        sdata = salvage_res.json()
        assert sdata["explicit_reward"] == 1
        assert sdata["admitted_question_id"] is not None

        filtered_after_salvage = (await client.get("/bank/curation/filtered")).json()["items"]
        assert all(i["trace_id"] != salvage_trace_id for i in filtered_after_salvage)
        admitted_after_salvage = (await client.get("/bank/curation/admitted")).json()["items"]
        assert any(i["trace_id"] == salvage_trace_id for i in admitted_after_salvage)

        # Verify multipart file upload path on POST /tasks/import-interview-notes
        mp_resp = await client.post(
            "/tasks/import-interview-notes",
            files={"files": ("ali-notes.md", "Q: 如何设计高可用的分布式限流与熔断机制？\nA: 使用令牌桶结合 Redis Lua 原子脚本。".encode("utf-8"), "text/markdown")},
            data={"company": "阿里云"},
        )
        assert mp_resp.status_code == 202, mp_resp.text
        mp_tid = mp_resp.json()["id"]
        await await_curation_task(mp_tid, timeout=10.0)
        mp_traces = (
            await db_session.scalars(
                select(CurationDecisionTrace).where(
                    CurationDecisionTrace.workspace_id == ws.id, CurationDecisionTrace.task_id == mp_tid
                )
            )
        ).all()
        assert len(mp_traces) == 1
        assert mp_traces[0].source_kind == "file"
        assert mp_traces[0].ai_action in (CurationDecisionTrace.ACTION_ADMIT, CurationDecisionTrace.ACTION_ADAPT)


@pytest.mark.asyncio
async def test_benchmark_auto_synthesizes_target_jd_and_allows_user_override(db_session, test_workspace):
    ws = test_workspace
    ws.target_role = "AI Agent 应用开发工程师"
    ws.target_level = "P6"
    db_session.add(
        MemoryItem(
            workspace_id=ws.id,
            mtype="Identity",
            tier=MemoryItem.TIER_CORE,
            content="4 年后端与 LLM 工程经验，主攻 Agent 工具编排与混合 RAG。",
            status=MemoryItem.STATUS_ACTIVE,
        )
    )
    db_session.add(
        Project(
            workspace_id=ws.id,
            name="InterviewBuddy Core",
            repo_url="",
            owner="",
            repo="",
            branch="",
            status="SUCCESS",
            meta={"kind": "ephemeral_upload", "stack": ["FastAPI", "PostgreSQL", "LangGraph"]},
        )
    )
    await db_session.commit()

    app = _build_test_app(db_session, ws)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/benchmark")
        assert res.status_code == 200, res.text
        payload = res.json()
        tjd = payload["target_jd"]
        assert tjd["origin"] == "rule_baseline"
        assert tjd["generation_mode"] == "degraded_no_llm"
        assert tjd["role"] == "AI Agent 应用开发工程师"
        assert len(tjd["requirements"]) >= 4
        assert len(tjd["text"]) >= 60
        assert "FastAPI" in tjd["text"]
        # Ensure GET never inserts fake JdSource rows
        assert await db_session.scalar(select(func.count(JdSource.id)).where(JdSource.workspace_id == ws.id)) == 0

        jds_res = await client.get("/benchmark/jds")
        assert jds_res.status_code == 200
        assert jds_res.json()["target_jd"]["origin"] == "rule_baseline"

        # User overwrites via POST /benchmark/jd
        save_res = await client.post(
            "/benchmark/jd",
            json={
                "title": "字节 AI Agent P6 JD",
                "company": "字节跳动",
                "text": "负责多智能体规划、RAG 检索优化、工具调用 MCP 协议落地以及高并发评估平台建设，要求精通 Python 与分布式系统设计。",
                "apply": True,
            },
        )
        assert save_res.status_code == 200, save_res.text

        after = (await client.get("/benchmark")).json()
        assert after["target_jd"]["origin"] == "user_saved"
        assert after["target_jd"]["title"] == "字节 AI Agent P6 JD"


@pytest.mark.asyncio
async def test_study_plan_calendar_natural_update_and_auto_checkoff(db_session, test_workspace):
    ws = test_workspace
    app = _build_test_app(db_session, ws)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. GET calendar on fresh workspace
        cal_res = await client.get("/learning/daily-plan/calendar")
        assert cal_res.status_code == 200, cal_res.text
        cal = cal_res.json()
        assert cal["today_iso"]
        assert cal["days_remaining"] >= 0
        assert isinstance(cal["weekly_attainment_pct"], int)
        assert cal["total_count"] > 0
        assert any(d["is_today"] for d in cal["days"])
        first_item = next(it for d in cal["days"] for it in d["items"])
        assert {"item_key", "title", "kind", "est_minutes", "status", "action_url", "completed_on"} <= set(first_item)

        # 2. Natural-language plan update via /plan
        nat_res = await client.post(
            "/learning/daily-plan/natural",
            json={"instruction": "3周后冲刺面试，每天90分钟，重点突破 RAG 和 Agent 评测"},
        )
        assert nat_res.status_code == 200, nat_res.text
        nat = nat_res.json()
        assert nat["daily_minutes"] == 90
        assert 19 <= nat["days_remaining"] <= 22
        assert "rag" in nat["focus_domains"]
        assert "agent" in nat["focus_domains"]
        assert nat["applied"]["daily_minutes"] == 90

        # 3. Auto-checkoff upon completed practice/exam activity
        before_done = nat["completed_count"]
        checkoff = await daily_learning_plan.auto_complete_plan_item_for_activity(
            db_session, ws, domain_key="rag", kind="practice"
        )
        assert checkoff["checked_off"] is True
        assert checkoff["item_key"] is not None
        assert checkoff["completed_on"] == nat["today_iso"]

        cal_after = (await client.get("/learning/daily-plan/calendar")).json()
        assert cal_after["completed_count"] == before_done + 1
        assert cal_after["weekly_attainment_pct"] > 0

        # Verify short-term milestone memory recorded
        st_mem = await db_session.scalar(
            select(MemoryItem).where(
                MemoryItem.workspace_id == ws.id,
                MemoryItem.tier == MemoryItem.TIER_SHORT_TERM,
                MemoryItem.mtype == "WorkingFocus",
            )
        )
        assert st_mem is not None
        assert "自动打卡完成" in st_mem.content
