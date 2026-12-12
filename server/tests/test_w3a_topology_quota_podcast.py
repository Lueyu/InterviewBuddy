"""TDD tests for Wave 3 Track W3-A: Topology defaults, Spend Fuse, 300MB Storage Quota, halfvec & ObjectStore Podcast."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

import httpx
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text

from app.config import get_settings
from app.models import (
    AppSetting,
    KnowledgeDocument,
    MemoryItem,
    PrivateModelCall,
    Question,
    SearchChunk,
    StudyMessage,
    StudySession,
    Workspace,
)
from app.models.auth import AuthAccount, AuthSession
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastSource


def _auth_headers(ws_slug: str) -> dict[str, str]:
    return {"X-Workspace": ws_slug, "X-Api-Token": get_settings().api_token}


def _fake_mp3(tag: bytes = b"SEG") -> bytes:
    # Valid ID3v2 header (10 bytes, size=0) + MPEG1 Layer3 128kbps 44.1kHz frame padding >= 192 bytes
    return b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + (tag * 60)


@pytest_asyncio.fixture(autouse=True)
async def _isolated_db(monkeypatch):
    from app import db, main
    from app.domains.podcast import jobs as podcast_jobs
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(podcast_jobs, "SessionLocal", factory)
    monkeypatch.setattr(main, "engine", engine)
    yield
    await engine.dispose()


def test_profile_defaults_cloud_vs_self_hosted(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.platform.runtime import ProfileDefaults, get_profile_defaults

    monkeypatch.delenv("DEPLOYMENT_PROFILE", raising=False)
    cloud = get_profile_defaults()
    assert isinstance(cloud, ProfileDefaults)
    assert cloud.storage_quota_bytes == 300 * 1024 * 1024
    assert cloud.object_store_backend == "oss"
    assert cloud.security_tier == "hardened"
    assert cloud.daily_spend_fuse_cny == 40.0
    assert cloud.require_account is True
    assert cloud.demo_readonly is True
    assert cloud.dreaming_default_enabled is False
    assert cloud.device_relay_repo_daily_limit == 1

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")
    self_hosted = get_profile_defaults()
    assert self_hosted.storage_quota_bytes is None
    assert self_hosted.object_store_backend == "local_disk"
    assert self_hosted.security_tier == "oss_local"
    assert self_hosted.daily_spend_fuse_cny is None
    assert self_hosted.require_account is False
    assert self_hosted.demo_readonly is True
    assert self_hosted.dreaming_default_enabled is True
    assert self_hosted.device_relay_repo_daily_limit is None


@pytest.mark.asyncio
async def test_spend_fuse_daily_cny_and_plan_b_relay_cap(db_session, test_workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.platform.runtime.spend_fuse import (
        CHINA_TZ,
        PlanBRepoLimitError,
        SpendFuseTrippedError,
        consume_plan_b_relay_quota,
        get_spend_fuse_status,
        require_spend_fuse_clear,
    )

    monkeypatch.delenv("DEPLOYMENT_PROFILE", raising=False)
    today = datetime.now(CHINA_TZ).date()
    await db_session.execute(delete(PrivateModelCall).where(PrivateModelCall.day == today))
    await db_session.execute(delete(AppSetting).where(AppSetting.key == "spend_fuse"))
    await db_session.execute(delete(AppSetting).where(AppSetting.key.like("plan_b:%")))
    await db_session.commit()

    st0 = await get_spend_fuse_status(db_session)
    assert st0.tripped is False
    assert st0.daily_limit_cny == 40.0

    # Plan B 1-repo/day cap in cloud: same repo allowed twice, distinct 2nd repo blocked
    q1 = await consume_plan_b_relay_quota(
        db_session, account_id=None, workspace_id=test_workspace.id, repo_key="github.com/org/repo-a"
    )
    assert q1.used_repos == 1
    q1_repeat = await consume_plan_b_relay_quota(
        db_session, account_id=None, workspace_id=test_workspace.id, repo_key="github.com/org/repo-a"
    )
    assert q1_repeat.used_repos == 1
    with pytest.raises(PlanBRepoLimitError) as exc_info:
        await consume_plan_b_relay_quota(
            db_session, account_id=None, workspace_id=test_workspace.id, repo_key="github.com/org/repo-b"
        )
    assert exc_info.value.code == "PLAN_B_DAILY_REPO_LIMIT_EXCEEDED"

    # Insert >= ¥40 PrivateModelCall spend -> trips spend fuse
    try:
        db_session.add(
            PrivateModelCall(
                id=str(uuid4()),
                workspace_id=test_workspace.id,
                operation="test.spend_fuse",
                day=today,
                provider="deepseek",
                endpoint="https://api.deepseek.com/v1",
                model="deepseek-chat",
                input_price_nano_per_million=1000,
                output_price_nano_per_million=2000,
                daily_limit_nano_cny=100_000_000_000,
                input_ceiling=100,
                max_tokens=100,
                reserved_nano_cny=41_000_000_000,
                charged_nano_cny=41_000_000_000,
                state="SETTLED",
                is_eval=False,
            )
        )
        await db_session.commit()

        st1 = await get_spend_fuse_status(db_session)
        assert st1.tripped is True
        assert st1.spent_cny >= 41.0
        with pytest.raises(SpendFuseTrippedError):
            await require_spend_fuse_clear(db_session, operation="tts")
    finally:
        await db_session.execute(delete(PrivateModelCall).where(PrivateModelCall.day == today))
        await db_session.execute(delete(AppSetting).where(AppSetting.key.like("plan_b:%")))
        await db_session.commit()


@pytest.fixture
def podcast_workspace_audio(monkeypatch, test_workspace):
    from app.platform import tts

    async def configured_audio(session, workspace_id):
        assert workspace_id == test_workspace.id
        return {"api_key": "synthetic", "source": "workspace", "base_url": "https://tts.test/v1",
                "model": "tts-1", "voice": "alloy"}

    monkeypatch.setattr(tts, "resolve_workspace_tts_config", configured_audio)


@pytest.mark.asyncio
async def test_spend_fuse_blocks_platform_tools_but_separates_byok_tts(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch, enrolled_default_owner,
    podcast_workspace_audio, tmp_path: Path,
) -> None:
    monkeypatch.setenv("OBJECT_STORE_BACKEND", "local_disk")
    monkeypatch.setenv("LOCAL_OBJECT_STORE_DIR", str(tmp_path / "objects"))
    from app.ai.harness.tools.generic.search_tool import WebSearchArgs, web_search_tool
    from app.ai.harness.tools.registry import AgentToolContext
    from app.ai.harness.tools.toolset import ToolsetComposer
    from app.ai.harness.contracts.specs import RuntimeCapabilities as HarnessRuntimeCaps
    from app.ai.rag import pipeline as rag_pipeline
    from app.main import app
    from app.platform.runtime.spend_fuse import CHINA_TZ

    today = datetime.now(CHINA_TZ).date()
    try:
        db_session.add(
            PrivateModelCall(
                id=str(uuid4()),
                workspace_id=test_workspace.id,
                operation="test.trip_fuse",
                day=today,
                provider="deepseek",
                endpoint="https://api.deepseek.com/v1",
                model="deepseek-chat",
                input_price_nano_per_million=1000,
                output_price_nano_per_million=2000,
                daily_limit_nano_cny=100_000_000_000,
                input_ceiling=100,
                max_tokens=100,
                reserved_nano_cny=45_000_000_000,
                charged_nano_cny=45_000_000_000,
                state="SETTLED",
                is_eval=False,
            )
        )
        await db_session.commit()

        # 1. RAG pipeline falls back to BM25 when spend_fuse is tripped
        observed_modes: list[str | None] = []

        async def _fake_retrieve(session, *, workspace_id, query, mode=None, **kwargs):
            observed_modes.append(mode)
            return {"results": [], "diagnostics": {"mode": mode, "stage_counts": {}, "corpus_stats": {"chunk_count": 0}}}

        monkeypatch.setattr(rag_pipeline, "retrieve_knowledge_v2", _fake_retrieve)
        rag_out = await rag_pipeline.retrieve_library_hybrid(
            db_session, test_workspace.id, "什么是 HNSW iterative_scan", include_public=False
        )
        assert observed_modes == ["bm25_only"]
        assert rag_out.get("spend_fuse_tripped") is True

        # 2. web_search schema stays in ToolsetComposer while execution returns deny(QUOTA_EXHAUSTED)
        tools = ToolsetComposer().compose(HarnessRuntimeCaps(web_search_enabled=True, spend_fuse_tripped=True))
        tool_names = [t["function"]["name"] for t in tools]
        assert "web_search" in tool_names

        ws_res = await web_search_tool(
            db_session,
            AgentToolContext(workspace_id=test_workspace.id, spend_fuse_tripped=True, web_search_enabled=True),
            WebSearchArgs(query="pgvector halfvec", focus="general"),
        )
        assert ws_res["ok"] is False
        assert ws_res["error_code"] == "QUOTA_EXHAUSTED"

        # 3. Only a workspace credential permits enqueueing. Platform spend stays blocked.
        q = Question(
            workspace_id=test_workspace.id,
            short_code="sf-" + uuid4().hex[:12],
            title="Spend fuse TTS block",
            topic="rag",
            answer_html="<p>Reference</p>",
        )
        db_session.add(q)
        await db_session.flush()
        src = PodcastSource(
            workspace_id=test_workspace.id,
            question_id=q.id,
            question_code=q.short_code,
            title=q.title,
            topic=q.topic,
            source_type="GENERATED",
            answer="<p>Reference</p>",
            version="v-" + uuid4().hex[:12],
            series=False,
        )
        db_session.add(src)
        await db_session.flush()
        ep = PodcastEpisode(
            source_id=src.id,
            workspace_id=test_workspace.id,
            part=1,
            title=q.title,
            status=EpisodeStatus.DRAFT,
            script="Hello world",
        )
        db_session.add(ep)
        await db_session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers=_auth_headers(test_workspace.slug),
        ) as client:
            from unittest.mock import AsyncMock
            from app.platform import tts
            from app.platform.runtime.spend_fuse import SpendFuseTrippedError, require_spend_fuse_clear

            with pytest.raises(SpendFuseTrippedError) as blocked:
                await require_spend_fuse_clear(db_session, operation="tts")
            assert blocked.value.to_detail()["code"] == "DAILY_BUDGET_EXHAUSTED"
            url = f"/api/v1/podcasts/episodes/{ep.id}/synthesize"
            with monkeypatch.context() as missing:
                missing.setattr(tts, "resolve_workspace_tts_config", AsyncMock(return_value={}))
                denied = await client.post(url)
                assert denied.status_code == 503
                assert denied.json()["code"] == "TTS_UNCONFIGURED"
            await db_session.refresh(ep)
            assert ep.status == EpisodeStatus.DRAFT
            resp = await client.post(url)
            assert resp.status_code == 200
            assert resp.json() == {"status": EpisodeStatus.SYNTHESIZING}
            await db_session.refresh(ep)
            assert ep.status == EpisodeStatus.SYNTHESIZING
            assert ep.audio_object_key is None
    finally:
        await db_session.execute(delete(PrivateModelCall).where(PrivateModelCall.day == today))
        await db_session.commit()


@pytest.mark.asyncio
async def test_storage_quota_breakdown_archive_and_knowledge_413(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch, enrolled_default_owner
) -> None:
    from app.main import app
    from app.platform.runtime.storage_quota import (
        StorageQuotaExceededError,
        archive_excess_sessions,
        enforce_storage_quota,
        get_workspace_storage_quota,
    )

    doc = KnowledgeDocument(
        workspace_id=test_workspace.id,
        source_kind="uploaded_file",
        title="Big Notes",
        file_name="notes.md",
        file_suffix=".md",
        file_size_bytes=2048,
        raw_sha256="a" * 64,
        parsed_markdown="x" * 2048,
        status=KnowledgeDocument.STATUS_READY,
    )
    db_session.add(doc)
    await db_session.flush()

    db_session.add(
        SearchChunk(
            workspace_id=test_workspace.id,
            document_id=doc.id,
            source_kind="knowledge_doc",
            source_id=str(doc.id),
            chunk_index=0,
            content_sha256="b" * 64,
            title="Big Notes",
            chunk_text="chunk " * 200,
            segmented_tokens="chunk",
            doc_len=200,
            token_freq={"chunk": 200},
        )
    )

    old_sess = StudySession(
        workspace_id=test_workspace.id,
        title="Old Architecture Session",
        status="ended",
        context={},
    )
    new_sess = StudySession(
        workspace_id=test_workspace.id,
        title="Latest Session",
        status="active",
        context={},
    )
    db_session.add_all([old_sess, new_sess])
    await db_session.flush()

    db_session.add_all(
        [
            StudyMessage(
                session_id=old_sess.id,
                request_id="old-1",
                role="user",
                content="U" * 4000,
                status="completed",
                action="explain",
            ),
            StudyMessage(
                session_id=old_sess.id,
                request_id="old-2",
                role="assistant",
                content="A" * 4000,
                status="completed",
                action="explain",
            ),
            StudyMessage(
                session_id=new_sess.id,
                request_id="new-1",
                role="user",
                content="Recent question",
                status="completed",
                action="explain",
            ),
        ]
    )
    mem = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="StandingRule",
        tier=MemoryItem.TIER_CORE,
        content="Always verify evidence before claiming completion",
        source="USER",
        status=MemoryItem.STATUS_ACTIVE,
        freshness="CURRENT",
    )
    db_session.add(mem)
    await db_session.commit()

    report = await get_workspace_storage_quota(db_session, test_workspace.id)
    assert set(report.breakdown.keys()) == {
        "knowledge_documents",
        "search_chunks",
        "study_messages",
        "memories",
        "podcasts",
        "projects",
    }
    assert report.breakdown["knowledge_documents"] >= 2048
    assert report.breakdown["study_messages"] >= 8000
    assert report.breakdown["memories"] > 0

    with pytest.raises(StorageQuotaExceededError) as exc_info:
        await enforce_storage_quota(db_session, test_workspace.id, incoming_bytes=5000, quota_bytes_override=4096)
    detail = exc_info.value.to_detail()
    assert detail["code"] == "STORAGE_QUOTA_EXCEEDED"
    assert [item["ui_navigate"] for item in detail["guidance"]] == ["/library"]

    # Archive excess sessions keeps 1 recent session, deletes old session messages, preserves summary & memories
    arch = await archive_excess_sessions(db_session, test_workspace.id, keep_recent_sessions=1)
    await db_session.commit()
    assert arch.archived_sessions_count == 1
    assert arch.deleted_messages_count == 2
    assert arch.freed_bytes >= 8000

    await db_session.refresh(old_sess)
    assert old_sess.context.get("archived_summary")
    assert old_sess.context.get("messages_archived_at")
    assert (
        await db_session.scalar(select(func.count(StudyMessage.id)).where(StudyMessage.session_id == new_sess.id))
        == 1
    )
    assert (await db_session.get(MemoryItem, mem.id)) is not None

    # HTTP upload enforces quota -> 413 STORAGE_QUOTA_EXCEEDED
    monkeypatch.setattr(
        "app.platform.runtime.storage_quota.get_profile_defaults",
        lambda: type("D", (), {"storage_quota_bytes": 100})(),
    )
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        up = await client.post(
            "/api/v1/knowledge/documents",
            files=[("files", ("large.md", b"# Big\n" + b"a" * 500, "text/markdown"))],
        )
        assert up.status_code == 413
        assert up.json()["code"] == "STORAGE_QUOTA_EXCEEDED"


@pytest.mark.asyncio
async def test_runtime_capabilities_hook_and_endpoints(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    from app.main import app
    from app.platform.runtime.capabilities import (
        get_device_lookup_hook,
        resolve_runtime_capabilities,
        set_device_lookup_hook,
    )

    prev_hook = get_device_lookup_hook()
    try:
        set_device_lookup_hook(None)
        caps0 = await resolve_runtime_capabilities(db_session, workspace_id=test_workspace.id)
        assert caps0.paired_devices == ()
        assert caps0.server_exec_enabled is False

        async def _fake_hook(_session, _ws_id, _acct_id):
            return {
                "paired_devices": ("dev-1",),
                "online_devices": ("dev-1",),
                "device_capabilities": frozenset({"git", "docker"}),
                "devices": [{"device_id": "dev-1", "name": "MacBook", "online": True, "capabilities": ["git", "docker"]}],
            }

        set_device_lookup_hook(_fake_hook)
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers=_auth_headers(test_workspace.slug),
        ) as client:
            r_cap = await client.get("/api/v1/runtime/capabilities")
            assert r_cap.status_code == 200
            body = r_cap.json()
            assert body["paired_devices"] == ["dev-1"]
            assert body["online_devices"] == ["dev-1"]
            assert sorted(body["device_capabilities"]) == ["docker", "git"]
            assert body["server_exec_enabled"] is False
            assert body["require_account"] is True

            r_q = await client.get("/api/v1/runtime/storage-quota")
            assert r_q.status_code == 200
            assert "breakdown" in r_q.json()

            r_arch = await client.post("/api/v1/runtime/storage-quota/archive-sessions", json={})
            assert r_arch.status_code == 200
            assert "quota" in r_arch.json()
    finally:
        set_device_lookup_hook(prev_hook)


@pytest.mark.asyncio
async def test_local_disk_object_store_ttl_and_sweep(tmp_path: Path) -> None:
    from app.platform.storage.object_store import LocalDiskObjectStore

    store = LocalDiskObjectStore(tmp_path)
    meta = await store.put("podcasts/ws-1/ep-9.mp3", b"MP3DATA", content_type="audio/mpeg", ttl_days=30)
    assert meta.expires_at is not None
    assert await store.get("podcasts/ws-1/ep-9.mp3") == b"MP3DATA"

    with pytest.raises(ValueError):
        await store.put("../escape.mp3", b"x")

    # Backdate expires_at in .meta.json -> get/head return None and sweep_expired removes files
    meta_file = tmp_path / "podcasts" / "ws-1" / "ep-9.mp3.meta.json"
    meta_json = json.loads(meta_file.read_text(encoding="utf-8"))
    meta_json["expires_at"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    meta_file.write_text(json.dumps(meta_json), encoding="utf-8")

    assert await store.get("podcasts/ws-1/ep-9.mp3") is None
    assert await store.head("podcasts/ws-1/ep-9.mp3") is None
    swept = await store.sweep_expired()
    assert swept == 1
    assert not (tmp_path / "podcasts" / "ws-1" / "ep-9.mp3").exists()


@pytest.mark.asyncio
async def test_oss_object_store_pure_httpx_hmac_sha1() -> None:
    from app.platform.storage.object_store import OssObjectStore

    captured: list[tuple[str, str, dict[str, str], bytes]] = []
    stored_blobs: dict[str, tuple[bytes, dict[str, str]]] = {}

    async def _handler(request: httpx.Request) -> httpx.Response:
        headers = dict(request.headers)
        captured.append((request.method, str(request.url), headers, request.content))
        auth_hdr = headers.get("authorization") or ""
        assert auth_hdr.startswith("OSS test-ak-id:")
        path_key = request.url.path.lstrip("/")
        if request.method == "PUT":
            stored_blobs[path_key] = (
                request.content,
                {
                    "content-type": headers.get("content-type", "audio/mpeg"),
                    "x-oss-meta-expires-at": headers.get("x-oss-meta-expires-at", ""),
                },
            )
            return httpx.Response(200, headers={"ETag": '"etag-1"'})
        if request.method == "GET":
            item = stored_blobs.get(path_key)
            if not item:
                return httpx.Response(404)
            return httpx.Response(200, content=item[0], headers=item[1])
        if request.method == "HEAD":
            item = stored_blobs.get(path_key)
            if not item:
                return httpx.Response(404)
            return httpx.Response(200, headers={**item[1], "content-length": str(len(item[0]))})
        if request.method == "DELETE":
            stored_blobs.pop(path_key, None)
            return httpx.Response(204)
        return httpx.Response(405)

    oss = OssObjectStore(
        endpoint="https://oss-cn-hangzhou.aliyuncs.com",
        bucket="ib-media",
        access_key_id="test-ak-id",
        access_key_secret="test-ak-secret",
        transport=httpx.MockTransport(_handler),
    )
    meta = await oss.put("podcasts/ep-1.mp3", b"AUDIO123", content_type="audio/mpeg", ttl_days=30)
    assert meta.size_bytes == 8
    assert await oss.get("podcasts/ep-1.mp3") == b"AUDIO123"
    assert (await oss.head("podcasts/ep-1.mp3")) is not None
    assert await oss.delete("podcasts/ep-1.mp3") is True
    assert await oss.get("podcasts/ep-1.mp3") is None
    assert len(captured) >= 4


@pytest.mark.asyncio
async def test_podcast_model_drops_audio_column_and_halfvec_migration_idempotent(db_session) -> None:
    assert not hasattr(PodcastEpisode, "audio")
    cols = (
        await db_session.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='podcast_episodes'"
            )
        )
    ).scalars().all()
    col_set = set(cols)
    assert "audio" not in col_set
    for expected in (
        "audio_object_key",
        "audio_expires_at",
        "tts_model",
        "tts_voice",
        "tts_speed",
        "tts_params_json",
        "cost_cny",
        "generated_at",
    ):
        assert expected in col_set

    has_halfvec = (
        await db_session.execute(text("SELECT 1 FROM pg_type WHERE typname = 'halfvec'"))
    ).scalar_one_or_none()
    if has_halfvec:
        udt = (
            await db_session.execute(
                text(
                    "SELECT udt_name FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name='search_chunks' AND column_name='embedding_512'"
                )
            )
        ).scalar_one_or_none()
        assert udt == "halfvec"


@pytest.mark.asyncio
async def test_podcast_expired_audio_410_and_streaming_regeneration(
    db_session, test_workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enrolled_default_owner,
    podcast_workspace_audio,
) -> None:
    from app.domains.podcast import voice
    from app.main import app
    from app.platform.storage.object_store import LocalDiskObjectStore, set_object_store_for_test

    store = LocalDiskObjectStore(tmp_path)
    set_object_store_for_test(store)
    try:
        # 1. Segmented streaming strips secondary ID3v2 headers cleanly
        seg0 = _fake_mp3(b"AAA")
        seg1 = _fake_mp3(b"BBB")
        seg2_gate = asyncio.Event()

        async def _fake_synth(text_chunk: str, **kwargs) -> bytes:
            if "Part two" in text_chunk:
                await seg2_gate.wait()
                return seg1
            return seg0

        seg2_gate.clear()
        gen = voice.synthesize_segments_streaming(
            "Part one sentence. " + ("word " * 180) + " Part two sentence.",
            language="en",
            cfg={"api_key": "k", "base_url": "https://tts.test/v1", "model": "tts-1", "voice": "alloy"},
            synthesize_fn=_fake_synth,
        )
        first_direct = await asyncio.wait_for(anext(gen), timeout=2.0)
        assert first_direct.startswith(b"ID3")
        seg2_gate.set()
        streamed_parts: list[bytes] = [first_direct]
        async for chunk in gen:
            streamed_parts.append(chunk)
        assert len(streamed_parts) >= 2
        assert not streamed_parts[1].startswith(b"ID3")

        # 2. Expired episode returns audio_expired=True in library & 410 PODCAST_AUDIO_EXPIRED on /audio
        q = Question(
            workspace_id=test_workspace.id,
            short_code="exp-" + uuid4().hex[:12],
            title="Expired Podcast",
            topic="rag",
            answer_html="<p>Reference</p>",
        )
        db_session.add(q)
        await db_session.flush()
        src = PodcastSource(
            workspace_id=test_workspace.id,
            question_id=q.id,
            question_code=q.short_code,
            title=q.title,
            topic=q.topic,
            source_type="GENERATED",
            answer="<p>Reference</p>",
            version="v-" + uuid4().hex[:12],
            series=False,
        )
        db_session.add(src)
        await db_session.flush()
        ep = PodcastEpisode(
            source_id=src.id,
            workspace_id=test_workspace.id,
            part=1,
            title=q.title,
            status=EpisodeStatus.READY,
            script="First segment. " + ("word " * 180) + "Second segment.",
            audio_object_key=f"podcasts/ws-{test_workspace.id}/ep-expired.mp3",
            audio_expires_at=datetime.now(timezone.utc) - timedelta(days=1),
            tts_model="tts-1",
            tts_voice="alloy",
            tts_speed=1.0,
            duration_seconds=30.0,
        )
        db_session.add(ep)
        await db_session.commit()

        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers=_auth_headers(test_workspace.slug),
        ) as client:
            lib_resp = await client.get("/api/v1/podcasts")
            assert lib_resp.status_code == 200
            ep_row = lib_resp.json()["episodes"][0]
            assert ep_row["audio_expired"] is True
            assert ep_row["tts_model"] == "tts-1"

            aud_resp = await client.get(f"/api/v1/podcasts/episodes/{ep.id}/audio")
            assert aud_resp.status_code == 410
            assert aud_resp.json()["code"] == "PODCAST_AUDIO_EXPIRED"

            # 3. Streaming regen returns audio/mpeg and persists full MP3 back to ObjectStore
            # (Note: httpx.ASGITransport buffers the ASGI callable to completion before returning Response)
            call_idx = 0

            async def _stream_synth(text_chunk: str, **kwargs) -> bytes:
                nonlocal call_idx
                idx = call_idx
                call_idx += 1
                return seg0 if idx == 0 else seg1

            monkeypatch.setattr(voice, "synthesize_speech", _stream_synth)
            async with client.stream("POST", f"/api/v1/podcasts/episodes/{ep.id}/regenerate-stream") as stream_resp:
                assert stream_resp.status_code == 200
                assert stream_resp.headers["content-type"].startswith("audio/mpeg")
                rest_chunks: list[bytes] = []
                async for c in stream_resp.aiter_bytes():
                    rest_chunks.append(c)
                full_streamed = b"".join(rest_chunks)

            assert call_idx >= 2
            assert len(full_streamed) > len(seg0)
            # ObjectStore now holds full concatenated MP3 with fresh 30-day TTL!
            lib_after = await client.get("/api/v1/podcasts")
            assert lib_after.json()["episodes"][0]["audio_expired"] is False
            aud_after = await client.get(f"/api/v1/podcasts/episodes/{ep.id}/audio")
            assert aud_after.status_code == 200
            assert aud_after.content == full_streamed
    finally:
        set_object_store_for_test(None)


@pytest.mark.asyncio
async def test_sandbox_device_required_demo_readonly_and_auth_onboarding_metadata(
    db_session, test_workspace, enrolled_default_owner
) -> None:
    from app.main import app

    # Ensure demo workspace exists
    demo_ws = await db_session.scalar(select(Workspace).where(Workspace.slug == "demo"))
    if demo_ws is None:
        demo_ws = Workspace(slug="demo", name="Demo", is_demo=True)
        db_session.add(demo_ws)
        await db_session.commit()

    await db_session.execute(delete(AppSetting).where(AppSetting.key == "auth_invite"))
    await db_session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=_auth_headers(test_workspace.slug),
    ) as client:
        st = await client.get("/api/v1/sandbox/status")
        assert st.status_code == 200
        assert st.json()["server_exec"] is False
        assert st.json()["device_required"] is True

        ver = await client.post(
            "/api/v1/sandbox/verify",
            json={"purpose": "snippet_verify", "code": "print(1)"},
        )
        assert ver.status_code == 403
        assert ver.json()["code"] == "DEVICE_REQUIRED"

        # Demo read-only blocks archive-sessions
        demo_arch = await client.post(
            "/api/v1/runtime/storage-quota/archive-sessions",
            headers=_auth_headers("demo"),
            json={},
        )
        assert demo_arch.status_code == 403

        # Auth providers expose T1 cloud require_account metadata
        prov = await client.get("/api/v1/auth/providers")
        assert prov.status_code == 200
        assert prov.json()["require_account"] is True
        assert prov.json()["demo_readonly"] is True

        # Invite code enforcement when configured in AppSetting
        db_session.add(
            AppSetting(
                key="auth_invite",
                value={"enabled": True, "required": True, "codes": ["INVITE-W3A"]},
            )
        )
        await db_session.commit()

        bad_reg = await client.post(
            "/api/v1/auth/register",
            json={"username": "u_" + uuid4().hex[:8], "password": "strong-password-99", "invite_code": "WRONG"},
        )
        assert bad_reg.status_code == 403
        assert bad_reg.json()["code"] == "INVALID_INVITE_CODE"

        ok_reg = await client.post(
            "/api/v1/auth/register",
            json={"username": "u_" + uuid4().hex[:8], "password": "strong-password-99", "invite_code": "INVITE-W3A"},
        )
        assert ok_reg.status_code == 201

        # 5-step onboarding state
        ob = await client.get("/api/v1/onboarding/state")
        assert ob.status_code == 200
        ob_data = ob.json()["onboarding"]
        assert ob_data["total_steps"] == 5
        assert "steps_status" in ob_data
        assert "device_paired" in ob_data

    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(AuthAccount))
    await db_session.execute(delete(AppSetting).where(AppSetting.key == "auth_invite"))
    await db_session.commit()
