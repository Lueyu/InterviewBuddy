"""Wave 2 RAG settings API, cloud/local topology boundary, encryption, and auto background reindex tests."""
from __future__ import annotations

import asyncio
from dataclasses import replace

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from app.ai.rag.providers import (
    get_optional_embedding_provider,
    get_optional_rerank_provider,
    reset_default_rag_providers,
)
from app.ai.rag.settings_store import (
    DEFAULT_EMBED_MODEL,
    DEFAULT_RERANK_MODEL,
    RAG_SETTING_KEY,
    cancel_workspace_reindex,
    load_local_rag_settings_into_runtime,
)
from app.db import get_session
from app.main import app
from app.models import AppSetting, KnowledgeDocument, SearchChunk
from app.platform.runtime.profile import get_profile_defaults


async def _cleanup_rag_state(session, ws_id: int) -> None:
    cancel_workspace_reindex(ws_id)
    reset_default_rag_providers(clear_override=True)
    await session.execute(delete(AppSetting).where(AppSetting.key == RAG_SETTING_KEY))
    await session.execute(delete(SearchChunk).where(SearchChunk.workspace_id == ws_id))
    await session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.workspace_id == ws_id))
    await session.commit()


@pytest.mark.asyncio
async def test_cloud_topology_rag_settings_are_read_only(
    db_session, test_workspace, enrolled_default_owner, secrets_key, monkeypatch
):
    await _cleanup_rag_state(db_session, test_workspace.id)
    cloud_defaults = replace(get_profile_defaults(), topology="cloud_multi_tenant")
    monkeypatch.setattr("app.ai.rag.settings_store.get_profile_defaults", lambda: cloud_defaults)
    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-platform-managed-secret-9999")

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    headers = {
        "Authorization": f"Bearer {enrolled_default_owner}",
        "X-Workspace": test_workspace.slug,
    }
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            get_res = await client.get("/api/v1/settings/rag", headers=headers)
            assert get_res.status_code == 200
            body = get_res.json()
            assert body["editable"] is False
            assert body["deployment_mode"] == "cloud_managed"
            assert body["configured"] is True
            assert "api_key_masked" not in body
            assert "sk-platform" not in str(body)

            put_res = await client.put(
                "/api/v1/settings/rag",
                headers=headers,
                json={"api_key": "sk-user-should-be-blocked-1234"},
            )
            assert put_res.status_code == 400
            assert put_res.json()["detail"]["code"] == "CLOUD_BYOK_STORAGE_DISABLED"

            del_res = await client.delete("/api/v1/settings/rag", headers=headers)
            assert del_res.status_code == 400
            assert del_res.json()["detail"]["code"] == "CLOUD_BYOK_STORAGE_DISABLED"

            test_res = await client.post("/api/v1/settings/rag/test", headers=headers, json={"api_key": "sk-test"})
            assert test_res.status_code == 400
            assert test_res.json()["detail"]["code"] == "CLOUD_BYOK_STORAGE_DISABLED"
    finally:
        app.dependency_overrides.pop(get_session, None)
        await _cleanup_rag_state(db_session, test_workspace.id)


@pytest.mark.asyncio
async def test_local_rag_settings_save_encrypt_auto_reindex_and_reset(
    db_session, test_workspace, enrolled_default_owner, secrets_key, monkeypatch
):
    await _cleanup_rag_state(db_session, test_workspace.id)
    local_defaults = replace(get_profile_defaults(), topology="self_hosted")
    monkeypatch.setattr("app.ai.rag.settings_store.get_profile_defaults", lambda: local_defaults)
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    monkeypatch.delenv("RAG_EMBEDDING_API_KEY", raising=False)
    monkeypatch.delenv("RAG_EMBEDDING_BASE_URL", raising=False)

    # Seed one READY document with old lexical fallback model
    doc = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="分布式事务笔记",
        file_name="dist-tx.md",
        file_suffix=".md",
        file_size_bytes=200,
        raw_sha256="abc123",
        parsed_markdown="# 分布式事务\n\nSeata AT 模式通过全局锁与 undo_log 保证最终一致性，TCC 适合高并发资金链路。",
        status=KnowledgeDocument.STATUS_READY,
        progress_pct=100,
        active_embedding_model="bm25-lexical-fallback",
    )
    db_session.add(doc)
    await db_session.commit()
    doc_id = doc.id

    async def _fake_validate_url(url: str) -> None:
        return None

    embed_calls: list[list[str]] = []

    async def _fake_embed_documents(self, texts):
        embed_calls.append(list(texts))
        return [[0.1] * self.dim for _ in texts]

    async def _fake_embed_query(self, text):
        return [0.2] * self.dim

    async def _fake_rerank(self, query, docs):
        return [0.91, 0.12][: len(docs)]

    monkeypatch.setattr("app.ai.rag.settings_store.validate_model_url", _fake_validate_url)
    monkeypatch.setattr(
        "app.ai.rag.providers.remote_http.OpenAICompatibleEmbeddingProvider.embed_documents",
        _fake_embed_documents,
    )
    monkeypatch.setattr(
        "app.ai.rag.providers.remote_http.OpenAICompatibleEmbeddingProvider.embed_query",
        _fake_embed_query,
    )
    monkeypatch.setattr(
        "app.ai.rag.providers.remote_http.HttpRerankProvider.rerank",
        _fake_rerank,
    )

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    headers = {
        "Authorization": f"Bearer {enrolled_default_owner}",
        "X-Workspace": test_workspace.slug,
    }
    secret_key = "sk-localtestsecretkeyvalue8f2a"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Initial state: local basic search with Plan D SiliconFlow defaults
            init_res = await client.get("/api/v1/settings/rag", headers=headers)
            assert init_res.status_code == 200
            init_body = init_res.json()
            assert init_body["editable"] is True
            assert init_body["active_mode"] == "lexical_only"
            assert init_body["configured"] is False
            assert init_body["embedding_model"] == DEFAULT_EMBED_MODEL
            assert init_body["rerank_model"] == DEFAULT_RERANK_MODEL
            assert init_body["doc_count"] >= 1

            # 2. Live connection test
            probe_res = await client.post(
                "/api/v1/settings/rag/test",
                headers=headers,
                json={"api_key": secret_key},
            )
            assert probe_res.status_code == 200
            probe_body = probe_res.json()
            assert probe_body["ok"] is True
            assert probe_body["embedding_model"] == DEFAULT_EMBED_MODEL
            assert probe_body["rerank_model"] == DEFAULT_RERANK_MODEL
            assert probe_body["rerank_ok"] is True
            assert probe_body["latency_ms"] >= 1

            # 3. Save key -> encrypts in DB, switches runtime, auto-spawns background reindex (no confirm)
            save_res = await client.put(
                "/api/v1/settings/rag",
                headers=headers,
                json={"api_key": secret_key},
            )
            assert save_res.status_code == 200
            saved = save_res.json()
            assert saved["active_mode"] == "remote"
            assert saved["configured"] is True
            assert saved["embedding_model"] == DEFAULT_EMBED_MODEL
            assert saved["rerank_model"] == DEFAULT_RERANK_MODEL
            assert saved["api_key_masked"] and saved["api_key_masked"].endswith("8f2a")
            assert secret_key not in str(saved)

            # Verify encrypted at rest (no plaintext secret in AppSetting)
            row = await db_session.get(AppSetting, RAG_SETTING_KEY)
            assert row is not None
            assert secret_key not in str(row.value)

            # Wait briefly for background async reindex task to complete
            for _ in range(50):
                st = (await client.get("/api/v1/settings/rag", headers=headers)).json()
                if not st["reindex"]["running"]:
                    break
                await asyncio.sleep(0.05)

            db_session.expire_all()
            fresh_doc = await db_session.get(KnowledgeDocument, doc_id)
            assert fresh_doc is not None
            assert fresh_doc.active_embedding_model == DEFAULT_EMBED_MODEL
            assert len(embed_calls) >= 1

            # 4. Change ONLY rerank_model -> preserves saved key, zero new embed calls
            calls_before = len(embed_calls)
            rerank_only = await client.put(
                "/api/v1/settings/rag",
                headers=headers,
                json={"rerank_model": "BAAI/bge-reranker-v2-m3"},
            )
            assert rerank_only.status_code == 200
            assert rerank_only.json()["rerank_model"] == "BAAI/bge-reranker-v2-m3"
            assert rerank_only.json()["has_saved_key"] is True
            assert get_optional_rerank_provider().model_id == "BAAI/bge-reranker-v2-m3"
            assert len(embed_calls) == calls_before

            # 5. Restart persistence: clear runtime override and reload from DB
            reset_default_rag_providers(clear_override=True)
            await load_local_rag_settings_into_runtime(db_session)
            assert get_optional_embedding_provider().model_id == DEFAULT_EMBED_MODEL
            assert get_optional_rerank_provider().model_id == "BAAI/bge-reranker-v2-m3"

            # 6. Reset to local basic search (even when env key is present!)
            monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-env-should-be-overridden-by-reset")
            del_res = await client.delete("/api/v1/settings/rag", headers=headers)
            assert del_res.status_code == 200
            assert del_res.json()["active_mode"] == "lexical_only"
            assert get_optional_embedding_provider() is None
            assert get_optional_rerank_provider() is None

            # 7. Saving again with empty key after reset requires key cleanly (no silent env fallback)
            empty_save = await client.put("/api/v1/settings/rag", headers=headers, json={})
            assert empty_save.status_code == 422
            assert empty_save.json()["detail"]["code"] == "API_KEY_REQUIRED"
    finally:
        app.dependency_overrides.pop(get_session, None)
        await _cleanup_rag_state(db_session, test_workspace.id)


@pytest.mark.asyncio
async def test_rag_probe_maps_401_without_leaking_key(
    db_session, test_workspace, enrolled_default_owner, secrets_key, monkeypatch
):
    await _cleanup_rag_state(db_session, test_workspace.id)
    local_defaults = replace(get_profile_defaults(), topology="self_hosted")
    monkeypatch.setattr("app.ai.rag.settings_store.get_profile_defaults", lambda: local_defaults)

    async def _fake_validate_url(url: str) -> None:
        return None

    async def _fake_embed_401(self, text):
        req = httpx.Request("POST", "https://api.siliconflow.cn/v1/embeddings")
        resp = httpx.Response(401, request=req, text="Unauthorized")
        raise httpx.HTTPStatusError("401", request=req, response=resp)

    monkeypatch.setattr("app.ai.rag.settings_store.validate_model_url", _fake_validate_url)
    monkeypatch.setattr(
        "app.ai.rag.providers.remote_http.OpenAICompatibleEmbeddingProvider.embed_query",
        _fake_embed_401,
    )

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    bad_key = "sk-invalid-secret-xyz999"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v1/settings/rag/test",
                headers={
                    "Authorization": f"Bearer {enrolled_default_owner}",
                    "X-Workspace": test_workspace.slug,
                },
                json={"api_key": bad_key},
            )
            assert res.status_code == 502
            detail = res.json()["detail"]
            assert detail["code"] == "RAG_PROBE_FAILED"
            assert "密钥无效" in detail["message"]
            assert bad_key not in str(detail)
    finally:
        app.dependency_overrides.pop(get_session, None)
        await _cleanup_rag_state(db_session, test_workspace.id)
