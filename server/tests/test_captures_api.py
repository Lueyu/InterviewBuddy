"""TDD tests for Track W4-E: extension pairing (`capture:write`) and `/api/v1/captures` API."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.api.errors import install_error_handlers
from app.config import get_settings
from app.models import JdSource, MemoryItem, Workspace


def _auth_headers(ws_slug: str) -> dict[str, str]:
    return {"X-Workspace": ws_slug, "X-Api-Token": get_settings().api_token}


@pytest_asyncio.fixture(autouse=True)
async def _isolated_db_sessionlocal(monkeypatch):
    from app import db
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    try:
        yield
    finally:
        await engine.dispose()


def _build_test_app() -> FastAPI:
    from app.api.v1 import captures, devices

    test_app = FastAPI()
    install_error_handlers(test_app)
    test_app.include_router(devices.router, prefix="/api/v1")
    test_app.include_router(captures.router, prefix="/api/v1")
    return test_app


@pytest.mark.asyncio
async def test_extension_pairing_issues_capture_write_scope_only_and_blocks_cli_endpoints(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    from app.domains.devices.pairing import CAPTURE_WRITE_SCOPE, lookup_workspace_devices, complete_pairing

    app = _build_test_app()
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        # Even if pairing code started with byok_sync_consented=True, extension MUST NEVER get byok:read or tasks:pull
        r_start = await client.post("/api/v1/devices/pair/start", json={"byok_sync_consented": True})
        assert r_start.status_code == 200, r_start.text
        code = r_start.json()["pairing_code"]

        r_comp = await client.post(
            "/api/v1/devices/pair/complete",
            json={
                "code": code,
                "device_name": "Chrome MV3",
                "client_type": "extension",
                "capabilities": ["browser_extension"],
            },
        )
        assert r_comp.status_code == 409, r_comp.text
        assert r_comp.json()["detail"]["feature"] == "mv3_installation"
        # Seed pre-D1A device identity; all historical token scope and revoke checks remain real.
        dev = await complete_pairing(db_session, code=code, device_name="Legacy Chrome MV3", client_type="extension", capabilities=["browser_extension"])
        await db_session.commit()
        ext_token = dev["device_token"]
        assert ext_token.startswith("ib_dev_")
        assert dev["scopes"] == [CAPTURE_WRITE_SCOPE]
        assert dev["byok_sync_consented"] is False
        assert "byok:read" not in dev["scopes"]
        assert "tasks:pull" not in dev["scopes"]
        assert "browser_extension" in dev["capabilities"]
        assert "codekit" not in dev["capabilities"]

        # Extension-only workspace must NOT falsely advertise CLI paired_devices
        lookup = await lookup_workspace_devices(db_session, test_workspace.id, None)
        assert lookup["paired_devices"] == ()

        ext_headers = {"Authorization": f"Bearer {ext_token}"}
        # Extension token is strictly rejected on CLI / BYOK / Authored endpoints
        assert (await client.get("/api/v1/devices/tasks/next?wait=0", headers=ext_headers)).status_code == 403
        assert (await client.get("/api/v1/devices/byok", headers=ext_headers)).status_code == 403
        assert (await client.get("/api/v1/authored", headers=ext_headers)).status_code == 403

        # Revocation immediately blocks /api/v1/captures
        r_rev = await client.post(f"/api/v1/devices/{dev['device_id']}/revoke")
        assert r_rev.status_code == 200
        r_cap_revoked = await client.post(
            "/api/v1/captures",
            headers=ext_headers,
            json={"capture_id": "cap_revoked", "url": "https://www.linkedin.com/in/alice/", "text": "Engineer"},
        )
        assert r_cap_revoked.status_code == 403


@pytest.mark.asyncio
async def test_captures_create_stages_preview_scrubs_secrets_and_enforces_512kb(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    app = _build_test_app()
    other_ws = Workspace(slug=f"other-{uuid4().hex[:8]}", name="Other WS", is_demo=False)
    db_session.add(other_ws)
    await db_session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        code = (await client.post("/api/v1/devices/pair/start", json={})).json()["pairing_code"]
        from app.domains.devices.pairing import complete_pairing
        legacy = await complete_pairing(db_session, code=code, device_name="Legacy Edge Ext", client_type="extension")
        await db_session.commit()
        ext_tok = legacy["device_token"]
        ext_headers = {"Authorization": f"Bearer {ext_tok}"}

        # Missing/empty capture_id rejected for extension token
        r_missing_id = await client.post(
            "/api/v1/captures",
            headers=ext_headers,
            json={"capture_id": "", "url": "https://www.zhipin.com/web/geek/resume", "text": "hello"},
        )
        assert r_missing_id.status_code == 422

        # Payload > 512 KB must return 413
        oversized_text = "x" * (520 * 1024)
        r_413 = await client.post(
            "/api/v1/captures",
            headers=ext_headers,
            json={"capture_id": "cap_big", "url": "https://www.zhipin.com/web/geek/resume", "text": oversized_text},
        )
        assert r_413.status_code == 413

        # Valid capture scrubs secrets and stages editable preview
        leaked_openai = "sk-proj-capturesecret9876543210abcd"
        leaked_ghp = "ghp_1234567890abcdefghijklmnopqr"
        r_ok = await client.post(
            "/api/v1/captures",
            headers=ext_headers,
            json={
                "capture_id": "cap_linkedin_01",
                "url": "https://www.linkedin.com/in/alice-engineer/",
                "title": "Alice · Senior Agent Engineer at AcmeAI",
                "provider_hint": "linkedin",
                "text": (
                    "Alice\nAcmeAI · Senior AI Agent Engineer\n2023.01 - 2026.03\n"
                    "- Built multi-turn ReAct tool harness reducing latency by 38%\n"
                    f"- Debug token {leaked_openai} and PAT {leaked_ghp} must be stripped\n"
                    "- Designed semantic RAG evaluator across 500 cases"
                ),
                "sections": [
                    {
                        "heading": "Experience",
                        "kind": "experience",
                        "content": "AcmeAI | Senior AI Agent Engineer | 2023.01 - 2026.03",
                    }
                ],
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        body = r_ok.json()
        assert body["status"] == "preview_ready"
        assert body["capture_id"] == "cap_linkedin_01"
        assert body["secrets_redacted"] is True
        dumped = json.dumps(body, ensure_ascii=False)
        assert leaked_openai not in dumped
        assert leaked_ghp not in dumped
        assert "[REDACTED_SECRET:" in dumped

        preview = body["preview"]
        assert preview["target_kind"] == "profile_experience"
        assert preview["provider"] == "linkedin"
        assert len(preview["highlights"]) >= 2
        assert preview["raw_text_preview"]

        # Web session in same workspace can read staged preview
        r_get = await client.get("/api/v1/captures/cap_linkedin_01")
        assert r_get.status_code == 200
        assert r_get.json()["capture_id"] == "cap_linkedin_01"

        # Different workspace cannot access staged preview (tenant isolation)
        r_cross = await client.get(
            "/api/v1/captures/cap_linkedin_01",
            headers=_auth_headers(other_ws.slug),
        )
        assert r_cross.status_code == 404

        # Extension token cannot bypass user confirmation to commit directly
        r_ext_commit = await client.post(
            "/api/v1/captures/commit",
            headers=ext_headers,
            json={"target_kind": "profile_experience", "title": "Bypass attempt", "highlights": ["x"]},
        )
        assert r_ext_commit.status_code in {401, 403}


@pytest.mark.asyncio
async def test_captures_llm_extraction_and_offline_fallback(monkeypatch, db_session, test_workspace) -> None:
    from app.domains.ingest import capture_extract

    # 1. Offline deterministic fallback for JD
    res_jd = await capture_extract.extract_capture_preview(
        session=db_session,
        workspace_id=test_workspace.id,
        url="https://www.zhipin.com/job_detail/abc123.html",
        title="大模型 Agent 工程师 - 星辰科技",
        text="岗位职责：\n1. 负责多智能体编排与工具调用框架。\n2. 构建评测与可观测链路。\n任职要求：\n- 熟悉 Python / FastAPI",
        provider_hint="zhipin",
        cfg={"provider": "", "api_key": "", "base_url": ""},
    )
    assert res_jd.preview.extraction_method == "rules"
    assert res_jd.preview.target_kind == "jd"
    assert len(res_jd.preview.highlights) >= 2

    # 2. Mocked LLM structured extraction
    async def _fake_complete(self, messages, **kwargs):
        return SimpleNamespace(
            ok=True,
            content=json.dumps(
                {
                    "target_kind": "profile_experience",
                    "title": "字节跳动 · AI Agent 架构师",
                    "organization": "字节跳动",
                    "role": "AI Agent 架构师",
                    "period": "2023.04 - 2026.01",
                    "highlights": ["主导 4 层 Agent Harness 重构", "实现 ToolsetComposer 前缀缓存命中率 94%"],
                    "summary": "负责企业级 AI Agent 编排平台核心架构设计。",
                },
                ensure_ascii=False,
            ),
            usage={"prompt_tokens": 50, "completion_tokens": 40, "total_tokens": 90},
            error=None,
            finish_reason="stop",
            meta={},
        )

    monkeypatch.setattr("app.ai.llm.adapter.AgentAdapter.complete", _fake_complete)
    res_llm = await capture_extract.extract_capture_preview(
        session=db_session,
        workspace_id=test_workspace.id,
        url="https://maimai.cn/contact/share/card?u=xyz",
        title="脉脉档案",
        text="字节跳动 AI Agent 架构师 2023.04-2026.01",
        provider_hint="maimai",
        cfg={"provider": "deepseek", "api_key": "sk-test-fake-key", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    )
    assert res_llm.preview.extraction_method == "llm"
    assert res_llm.preview.organization == "字节跳动"
    assert res_llm.preview.period == "2023.04 - 2026.01"
    assert len(res_llm.preview.highlights) == 2


@pytest.mark.asyncio
async def test_captures_commit_persists_profile_experience_and_jd_and_blocks_demo(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    app = _build_test_app()
    demo_ws = await db_session.scalar(select(Workspace).where(Workspace.slug == "demo"))
    if demo_ws is None:
        demo_ws = Workspace(slug="demo", name="Demo Workspace", is_demo=True)
        db_session.add(demo_ws)
        await db_session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        # Commit profile_experience -> MemoryItem with provenance=user_statement & secret scrubbed
        secret_in_edit = "AIzaSyD1234567890abcdefghijklmnopq"
        r_exp = await client.post(
            "/api/v1/captures/commit",
            json={
                "capture_id": "cap_exp_1",
                "target_kind": "profile_experience",
                "title": "向量检索网关优化",
                "organization": "星河智能",
                "role": "高级后端工程师",
                "period": "2024.01 - 2026.02",
                "highlights": ["P99 延迟从 210ms 降至 45ms", f"密钥清理 {secret_in_edit}"],
                "summary": "重构混合检索与 Rerank 流水线。",
                "url": "https://www.liepin.com/resume/999",
                "provider": "liepin",
            },
        )
        assert r_exp.status_code == 200, r_exp.text
        exp_body = r_exp.json()
        assert exp_body["ok"] is True
        assert exp_body["resource_kind"] == "profile_experience"
        assert exp_body["secrets_redacted"] is True

        mem = await db_session.get(MemoryItem, exp_body["resource_id"])
        assert mem is not None
        assert mem.workspace_id == test_workspace.id
        assert mem.meta["provenance"] == "user_statement"
        assert mem.meta["resource_kind"] == "profile_experience"
        assert secret_in_edit not in mem.content
        assert "[REDACTED_SECRET:" in mem.content

        # Commit jd -> JdSource
        r_jd = await client.post(
            "/api/v1/captures/commit",
            json={
                "capture_id": "cap_jd_1",
                "target_kind": "jd",
                "title": "AI Agent 研发工程师",
                "organization": "云帆科技",
                "role": "AI Agent 研发工程师",
                "highlights": ["熟悉 Tool Calling 与评测基准", "具备高并发 Go/Python 服务经验"],
                "summary": "负责企业知识库与工作流 Agent 研发。",
                "url": "https://www.zhipin.com/job_detail/123.html",
                "provider": "zhipin",
            },
        )
        assert r_jd.status_code == 200, r_jd.text
        jd_body = r_jd.json()
        assert jd_body["ok"] is True
        assert jd_body["resource_kind"] == "jd"

        jd_row = await db_session.get(JdSource, jd_body["resource_id"])
        assert jd_row is not None
        assert jd_row.workspace_id == test_workspace.id
        assert jd_row.company == "云帆科技"
        assert "熟悉 Tool Calling 与评测基准" in jd_row.raw_text

        # Demo workspace MUST be blocked with 403 DEMO_READ_ONLY (both via X-Workspace: demo and handler guard)
        r_demo = await client.post(
            "/api/v1/captures/commit",
            headers=_auth_headers("demo"),
            json={
                "target_kind": "jd",
                "title": "Blocked Demo JD",
                "highlights": ["Should fail"],
            },
        )
        assert r_demo.status_code == 403
        assert r_demo.json()["code"] == "DEMO_READ_ONLY"

        # Verify handler-level _ensure_not_demo returns DEMO_READ_ONLY even if get_workspace is overridden
        from app.api.deps import get_workspace as _dep_get_ws

        app.dependency_overrides[_dep_get_ws] = lambda: demo_ws
        try:
            r_demo_handler = await client.post(
                "/api/v1/captures/commit",
                json={"target_kind": "jd", "title": "Blocked Demo JD 2", "highlights": ["Should fail"]},
            )
            assert r_demo_handler.status_code == 403
            assert r_demo_handler.json()["code"] == "DEMO_READ_ONLY"
        finally:
            app.dependency_overrides.pop(_dep_get_ws, None)
