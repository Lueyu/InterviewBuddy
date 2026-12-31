"""End-to-end backend tests for Twin Resume Intake (preview, dedupe, commit, RAG mirror, delete, demo guard)."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from test_llm_stream_transport import CONFIG, install

from app.ai.llm.adapter import AgentAdapter
from app.ai.rag.asset_mirrors import build_career_resume_mirror
from app.api.deps import get_workspace
from app.api.v1 import twin as twin_api
from app.db import get_session
from app.domains.learning.resume_intake_models import redact_resume_contacts
from app.models import CareerAsset, Project, Workspace

pytestmark = pytest.mark.usefixtures("mock_private_billing")


def _build_twin_test_app(db_session, ws: Workspace) -> FastAPI:
    app = FastAPI()
    app.include_router(twin_api.router, prefix="/api/v1")
    ws_id = ws.id

    async def _override_ws():
        if ws_id is not None:
            fresh = await db_session.get(Workspace, ws_id)
            if fresh is not None:
                return fresh
        return ws

    app.dependency_overrides[get_workspace] = _override_ws

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    return app


SAMPLE_RESUME_TEXT = """
2026/12/18 17:33  Lueyu · AI Agent & Systems Engineer
王略宇 Lueyu
AI Agent & Systems Engineer | 工程师A · 基础平台 PL · 华为
lueyuw@umich.edu  13800138000  微信：lueyu_wx_demo  github.com/Lueyu  https://lueyu.me/resume

Education
电子与计算机工程 · 硕士 · 密歇根大学安娜堡分校 (2022.09 - 2023.12, GPA 4.0)
计算机科学 · 本科 · 密歇根大学安娜堡分校 (2019.09 - 2022.04, GPA 3.73)

Experience
工程师A · 基础平台 PL · 华为 (2024 - 至今)
参与华为企业级数据保护产品 OceanProtect 及开源备份软件 open-eBackup 的基础设施研发，负责安装部署升级与核心中间件容器化供应。

ADAS 工程师（实习）· Subaru Research and Development, Inc. (2023 - 2024)
智能车门设计（OpenCV, Pygaze, Docker），测试车辆预约软件（React + Django, JWT）。

Projects
InterviewBuddy · 独立项目（进行中）
RAG v3 生产级检索与忠实生成闭环：100 题零水分盲测 Recall@5 达 97.5%、精排 P50 压至 0.54s、异构裁判 Faithfulness 100%，离线 RSI 飞轮将线上 TTFT P95 从 35.1s 压至 1.39s。

AIDR · 深度参与（进行中）
面向 AI 智能体时代的数据保护平台：14 Pod 全栈单命令迁入 Kubernetes，集群内昇腾推理与 357 项 E2E 全通。

Squabble · 独立项目（进行中）
自托管开源投资研究工作台：多空辩论与风控硬门沉淀 14 节研报，财报资料库盲重排正确性提至 90.55%。

Huawei OceanProtect / open-eBackup · 基础平台 PL (2024 - 至今)
后端与 Kubernetes 基础设施研发、安装部署平滑升级链路与中间件供应。

Honors & Awards
华为质量之星 2025
华为明日之星 2024
Ingersoll Prize 2019
""".strip()


def _mock_parsed_resume_payload() -> dict:
    return {
        "candidate": {
            "name": "王略宇 Lueyu",
            "headline": "AI Agent & Systems Engineer",
            "current_role": "工程师A · 基础平台 PL",
            "current_company": "华为",
            "location": "上海",
            "years_summary": "2024-至今",
            "target_role_suggestion": "AI Agent 应用开发工程师",
            "target_level_suggestion": "P6",
            "summary": "专注 AI Agent、系统工程与云原生基础设施。",
            "skills": ["Python", "C++", "TypeScript", "Go", "Kubernetes", "AI Agent", "RAG", "MCP"],
            "languages": ["普通话", "英语", "日语 N2"],
        },
        "education": [
            {"school": "密歇根大学安娜堡分校", "degree": "硕士", "major": "电子与计算机工程", "period": "2022.09 - 2023.12", "location": "Ann Arbor", "gpa_or_notes": "GPA 4.0"},
            {"school": "密歇根大学安娜堡分校", "degree": "本科", "major": "计算机科学", "period": "2019.09 - 2022.04", "location": "Ann Arbor", "gpa_or_notes": "GPA 3.73"},
        ],
        "experiences": [
            {
                "company": "华为", "role": "工程师A · 基础平台 PL", "period": "2024 - 至今", "location": "",
                "employment_type": "全职", "summary": "参与 OceanProtect / open-eBackup 基础设施研发。",
                "highlights": ["负责安装部署与平滑升级全链路", "核心中间件容器化供应与配置治理"],
                "stack": ["Kubernetes", "Docker"], "related_project_names": ["Huawei OceanProtect / open-eBackup"],
            },
            {
                "company": "Subaru Research and Development, Inc.", "role": "ADAS 工程师", "period": "2023 - 2024", "location": "底特律",
                "employment_type": "实习", "summary": "开发自动开关车门 CV 功能与测试车辆预约全栈系统。",
                "highlights": ["人脸识别、低光照增强与眼球追踪 (OpenCV, Docker)", "React + Django + JWT 预约系统"],
                "stack": ["OpenCV", "Python", "React", "Django", "Docker"], "related_project_names": [],
            },
        ],
        "projects": [
            {
                "name": "InterviewBuddy", "role": "独立开发者", "period": "进行中", "status_label": "独立项目",
                "summary": "围绕 AI Agent 工作台、RAG v3 混合检索内核与开源题库构建的面试准备系统。",
                "responsibilities": "端到端架构设计与实现。",
                "outcomes": "100 题盲测 Recall@5 97.5%、精排 P50 0.54s、Faithfulness 100%、TTFT P95 35.1s -> 1.39s",
                "stack": ["Python", "RAG", "AI Agent", "FastAPI"],
                "key_highlights": ["加权 RRF + 远程精排", "双档 Auto 路由与离线 RSI 飞轮"],
                "interview_probes": ["RRF 与精排权重如何防过拟合校准？", "TTFT 从 35.1s 压到 1.39s 的具体归因？"],
                "related_experience_company": "",
            },
            {
                "name": "AIDR", "role": "核心参与", "period": "进行中", "status_label": "深度参与",
                "summary": "面向 AI 智能体时代的数据保护平台，按工具调用行为推导爆炸半径并原子恢复。",
                "responsibilities": "Kubernetes 迁移与昇腾推理全链路联调。",
                "outcomes": "14 Pod 全栈单命令迁入 K8s，357 项 E2E 全通",
                "stack": ["Kubernetes", "Python"],
                "key_highlights": ["保护单位升级为 Agent 数据世界", "观测与保护共享同一张图"],
                "interview_probes": ["如何从工具调用行为静态与动态推导爆炸半径？"],
                "related_experience_company": "",
            },
            {
                "name": "Squabble", "role": "独立开发者", "period": "进行中", "status_label": "独立项目",
                "summary": "多头、空头与批评者辩论的开源投资研究工作台。",
                "responsibilities": "多代理辩论与风控硬门设计。",
                "outcomes": "产出 14 节研报，财报资料库盲重排正确性提至 90.55%",
                "stack": ["Python", "RAG"],
                "key_highlights": ["风控规则作为硬门", "投委会审批候选策略"],
                "interview_probes": ["财报盲重排 90.55% 的基线与错误分桶是什么？"],
                "related_experience_company": "",
            },
            {
                "name": "Huawei OceanProtect / open-eBackup", "role": "基础平台 PL", "period": "2024 - 至今", "status_label": "核心负责",
                "summary": "企业级数据保护产品与开源备份软件基础设施底座。",
                "responsibilities": "集群安装部署升级与核心中间件供应。",
                "outcomes": "",
                "stack": ["Kubernetes", "Docker"],
                "key_highlights": ["平滑升级全链路工程化", "中间件容器化编排与治理"],
                "interview_probes": ["大规模备份集群平滑升级失败时如何保证状态回滚一致性？"],
                "related_experience_company": "华为",
            },
        ],
        "honors": [
            {"title": "华为质量之星", "year": "2025", "issuer": "华为"},
            {"title": "华为明日之星", "year": "2024", "issuer": "华为"},
            {"title": "Ingersoll Prize", "year": "2019", "issuer": ""},
        ],
        "weaknesses": [
            "Huawei OceanProtect 缺少集群节点规模、升级耗时与回滚 SLA 等量化指标",
            "AIDR 与 Squabble 尚未补充线上故障止血案例与个人边界取舍",
        ],
    }


def _llm_json_response(obj: dict, *, stream: bool = False) -> httpx.Response:
    content = json.dumps(obj, ensure_ascii=False)
    usage = {"prompt_tokens": 620, "completion_tokens": 580, "total_tokens": 1200}
    if stream:
        c1 = {
            "id": "chatcmpl-twin-resume",
            "model": CONFIG["model"],
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": None}],
        }
        c2 = {
            "id": "chatcmpl-twin-resume",
            "model": CONFIG["model"],
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": usage,
        }
        body = f"data: {json.dumps(c1, ensure_ascii=False)}\n\ndata: {json.dumps(c2, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode("utf-8"))
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-twin-resume",
            "model": CONFIG["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": usage,
        },
    )


def test_redact_resume_contacts_preserves_metrics_and_github():
    cleaned, count = redact_resume_contacts(SAMPLE_RESUME_TEXT)
    assert count >= 3
    assert "lueyuw@umich.edu" not in cleaned
    assert "13800138000" not in cleaned
    assert "lueyu_wx_demo" not in cleaned
    assert "github.com/Lueyu" in cleaned
    assert "97.5%" in cleaned
    assert "35.1s" in cleaned
    assert "90.55%" in cleaned


@pytest.mark.asyncio
async def test_resume_parse_preview_respects_consent_and_degrades_honestly(db_session, test_workspace):
    app = _build_twin_test_app(db_session, test_workspace)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/v1/twin/resume/parse-preview",
            data={"pasted_text": SAMPLE_RESUME_TEXT, "allow_external_model": "false", "redact_contact": "true"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["generation_mode"] == "degraded_no_llm"
    assert body["degraded"] is True
    assert body["degraded_reason"] == "EXTERNAL_MODEL_NOT_GRANTED"
    assert body["llm_calls"] == 0
    assert body["tokens_used"] == 0
    assert body["raw_file_persisted"] is False
    assert "lueyuw@umich.edu" not in body["raw_excerpt"]
    assert "13800138000" not in body["raw_excerpt"]
    assets = (await db_session.scalars(select(CareerAsset).where(CareerAsset.workspace_id == test_workspace.id))).all()
    assert assets == []


@pytest.mark.asyncio
async def test_resume_endpoints_forbid_demo_workspace(db_session):
    demo_ws = Workspace(slug="demo", name="Demo", is_demo=True)
    app = _build_twin_test_app(db_session, demo_ws)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.post("/api/v1/twin/resume/parse-preview", data={"pasted_text": SAMPLE_RESUME_TEXT})
        r2 = await client.post("/api/v1/twin/resume/commit", json={"source_filename": "r.pdf"})
        r3 = await client.delete("/api/v1/twin/resume")
    assert r1.status_code == 403
    assert r2.status_code == 403
    assert r3.status_code == 403


@pytest.mark.asyncio
async def test_resume_parse_preview_commit_merge_promote_rag_mirror_and_delete(db_session, test_workspace, monkeypatch):
    ws = test_workspace
    app = _build_twin_test_app(db_session, ws)

    # Seed an existing code-linked InterviewBuddy project so smart deduplication suggests merge
    existing_ib = Project(
        workspace_id=ws.id,
        name="InterviewBuddy",
        repo_url="https://github.com/Lueyu/InterviewBuddy",
        owner="Lueyu",
        repo="InterviewBuddy",
        status="SUCCESS",
        meta={"kind": "github", "source_ready": True, "repo_alias": "agent-interview", "stack": ["FastAPI", "React"]},
    )
    db_session.add(existing_ib)
    await db_session.commit()
    await db_session.refresh(existing_ib)
    existing_ib_id = int(existing_ib.id)
    ws_id = int(ws.id)

    captured_requests: list[dict] = []

    async def _handler(req: httpx.Request) -> httpx.Response:
        body_json = json.loads(req.content.decode("utf-8"))
        captured_requests.append(body_json)
        return _llm_json_response(_mock_parsed_resume_payload(), stream=bool(body_json.get("stream")))

    install(monkeypatch, None, handler=_handler)
    from app.ai.llm import workspace_resolver
    from app.domains.learning import resume_intake

    async def _fake_resolve(_session, _ws_id, **_kw):
        from app.ai.llm.workspace_resolver import ResolvedWorkspaceLLM, WorkspaceBoundAdapter
        return ResolvedWorkspaceLLM(
            adapter=WorkspaceBoundAdapter(AgentAdapter(), cfg=dict(CONFIG), workspace_id=ws.id, session=_session),
            cfg=dict(CONFIG),
            active=True,
            model_id=CONFIG["model"],
            source="test",
        )

    monkeypatch.setattr(resume_intake, "resolve_workspace_llm_adapter", _fake_resolve)
    monkeypatch.setattr(workspace_resolver, "resolve_workspace_llm_adapter", _fake_resolve)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        prev = await client.post(
            "/api/v1/twin/resume/parse-preview",
            files={"file": ("Lueyu_Resume.txt", SAMPLE_RESUME_TEXT.encode("utf-8"), "text/plain")},
            data={"allow_external_model": "true", "redact_contact": "true"},
        )
        assert prev.status_code == 200, prev.text
        pbody = prev.json()
        assert pbody["generation_mode"] == "llm"
        assert pbody["degraded"] is False
        assert pbody["llm_calls"] == 1
        assert pbody["tokens_used"] == 1200
        assert len(pbody["projects"]) == 4
        assert len(pbody["experiences"]) == 2
        assert len(pbody["education"]) == 2
        assert len(pbody["honors"]) == 3
        assert len(captured_requests) == 1
        prompt_blob = json.dumps(captured_requests[0], ensure_ascii=False)
        assert "lueyuw@umich.edu" not in prompt_blob
        assert "13800138000" not in prompt_blob

        ib_item = next(p for p in pbody["projects"] if p["name"] == "InterviewBuddy")
        assert ib_item["suggested_action"] == "merge"
        assert ib_item["target_project_id"] == existing_ib_id
        aidr_item = next(p for p in pbody["projects"] if p["name"] == "AIDR")
        assert aidr_item["suggested_action"] == "create"

        commit_payload = {
            "source_filename": pbody["source_filename"],
            "source_kind": pbody["source_kind"],
            "generation_mode": pbody["generation_mode"],
            "model_id": pbody["model_id"],
            "redacted_contacts": True,
            "redacted_count": pbody["redacted_count"],
            "page_count": pbody["page_count"],
            "apply_target_focus": True,
            "candidate": pbody["candidate"],
            "education": pbody["education"],
            "experiences": [
                {**e, "promote_to_project": ("Subaru" in e["company"])}
                for e in pbody["experiences"]
            ],
            "projects": pbody["projects"],
            "honors": pbody["honors"],
            "weaknesses": pbody["weaknesses"],
        }
        commit = await client.post("/api/v1/twin/resume/commit", json=commit_payload)
        assert commit.status_code == 200, commit.text
        cbody = commit.json()
        assert cbody["committed"] is True
        assert len(cbody["merged_projects"]) == 1
        assert cbody["merged_projects"][0]["id"] == existing_ib_id
        assert len(cbody["created_projects"]) == 4

        db_session.expire_all()
        refreshed_ib = await db_session.get(Project, existing_ib_id)
        assert refreshed_ib is not None
        assert refreshed_ib.repo_url == "https://github.com/Lueyu/InterviewBuddy"
        assert (refreshed_ib.meta or {}).get("source_ready") is True
        assert (refreshed_ib.meta or {}).get("resume_linked") is True
        assert "97.5%" in ((refreshed_ib.meta or {}).get("profile") or {}).get("outcomes", "")

        asset = await db_session.scalar(select(CareerAsset).where(CareerAsset.workspace_id == ws_id, CareerAsset.kind == "RESUME"))
        assert asset is not None
        mirrored = build_career_resume_mirror(asset)
        assert mirrored is not None
        m_title, m_body, m_meta = mirrored
        assert "王略宇" in m_title
        assert "Subaru" in m_body
        assert "华为质量之星" in m_body
        assert "90.55%" in m_body
        assert m_meta["url"] == "/twin?tab=projects"

        prof = await client.get("/api/v1/twin/profile")
        assert prof.status_code == 200, prof.text
        prof_body = prof.json()
        assert prof_body["resume_dossier"]["candidate"]["name"] == "王略宇 Lueyu"
        assert len(prof_body["projects"]) == 5
        assert any("简历背景" in line for line in prof_body["blocks"]["target_focus"])

        deleted = await client.delete("/api/v1/twin/resume")
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        prof_after = (await client.get("/api/v1/twin/profile")).json()
        assert prof_after["resume_dossier"] is None
        assert len(prof_after["projects"]) == 5


@pytest.mark.asyncio
async def test_scanned_pdf_routes_to_remote_vlm_and_never_decodes_binary_garbage(monkeypatch):
    from app.domains.learning import resume_intake
    from app.domains.project.ephemeral_scanner import extract_text_from_upload_bytes
    from app.platform.documents.policy import ErrorKind, ParseRejected, ParseResult

    fake_pdf = b"%PDF-1.7\n1 0 obj\n<< /Subtype /Image /Filter /DCTDecode >>\nstream\xff\xd8\xff\xe0JFIF\nendstream\n%%EOF"
    raw_txt, _tree, _kind = extract_text_from_upload_bytes("scanned.pdf", fake_pdf)
    assert raw_txt == ""

    def _raise_ocr(_raw, _policy):
        raise ParseRejected(ErrorKind.OCR, "检测到扫描版或纯图片 PDF")

    monkeypatch.setattr(resume_intake, "_parse_pdf", _raise_ocr)

    with pytest.raises(ValueError, match="离线模式无法识别图片文字"):
        await resume_intake.extract_resume_markdown_in_memory(
            filename="scanned.pdf", raw_bytes=fake_pdf, allow_external_model=False,
        )

    vlm_called = {"count": 0}

    async def _fake_vlm(_session, **_kw):
        vlm_called["count"] += 1
        return ParseResult(
            text="<!-- cp:loc=Page 1 -->\n# 王略宇 Lueyu\nProjects: InterviewBuddy Recall@5 97.5%",
            chars=72,
            meta={"parser": "remote_vlm", "page_count": 4},
        )

    import app.ai.rag.knowledge_indexer.vlm_extract as vlm_mod
    monkeypatch.setattr(vlm_mod, "maybe_extract_with_remote_vlm", _fake_vlm)
    md, meta = await resume_intake.extract_resume_markdown_in_memory(
        filename="scanned.pdf", raw_bytes=fake_pdf, workspace_id=1, allow_external_model=True,
    )
    assert vlm_called["count"] == 1
    assert meta["parser"] == "remote_vlm"
    assert meta["page_count"] == 4
    assert "97.5%" in md
    assert "%PDF" not in md


@pytest.mark.asyncio
async def test_local_byok_resume_parse_uses_server_output_limit_and_detects_qwen4_vision(db_session, test_workspace, monkeypatch):
    from types import SimpleNamespace

    from app.ai.llm.adapter import model_supports_vision
    from app.ai.llm.workspace_resolver import ResolvedWorkspaceLLM, WorkspaceBoundAdapter
    from app.domains.learning import resume_intake

    assert model_supports_vision({"model": "qwen4-max"}) is True
    assert model_supports_vision({"model": "qwen3.5-plus"}) is True
    assert model_supports_vision({"model": "qwen3.6-plus"}) is True

    captured_requests: list[dict] = []

    async def _handler(req: httpx.Request) -> httpx.Response:
        body_json = json.loads(req.content.decode("utf-8"))
        captured_requests.append(body_json)
        return _llm_json_response(_mock_parsed_resume_payload(), stream=bool(body_json.get("stream")))

    install(monkeypatch, None, handler=_handler)
    local_byok_cfg = {k: v for k, v in CONFIG.items() if k != "output_limit"}
    local_byok_cfg["source"] = "local_byok"
    local_byok_cfg["model"] = "qwen4-max"

    async def _fake_resolve(_session, _ws_id, **_kw):
        return ResolvedWorkspaceLLM(
            active=True,
            adapter=WorkspaceBoundAdapter(AgentAdapter(), cfg=local_byok_cfg, workspace_id=test_workspace.id, session=_session),
            cfg=local_byok_cfg,
            model_id="qwen4-max",
            source="local_byok",
        )

    monkeypatch.setattr(resume_intake, "resolve_workspace_llm_adapter", _fake_resolve)
    out = await resume_intake.parse_resume_preview(
        db_session,
        test_workspace,
        raw_text=SAMPLE_RESUME_TEXT,
        source_filename="王略宇.pdf",
        file_meta={"file_kind": "pdf", "page_count": 4, "parser": "remote_vlm", "warning": ""},
        allow_external_model=True,
        redact_contact=True,
    )
    assert out["generation_mode"] == "llm"
    assert captured_requests
    assert int(captured_requests[0].get("max_tokens") or 0) >= 12000

    trunc_stub = SimpleNamespace(
        last_result=SimpleNamespace(finish_reason=None, meta={"stream_error": "output_truncated", "finish_reason": "length"}, error={"kind": "invalid_response"}),
        validation_errors=(),
    )
    assert resume_intake._extract_structured_failure_reason(trunc_stub) == "OUTPUT_TRUNCATED"
