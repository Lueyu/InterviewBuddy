"""工业级 agent 观测(ops) API 测试: 指标汇总 / 明细 / 健康。"""
from uuid import uuid4

import httpx
import pytest
from credential_fixtures import enroll_token
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.db import get_session
from app.main import app
from app.models import AgentMetric


async def _setup(db_session, monkeypatch):
    db = db_session
    _fixture_ws = db_session  # noqa: F841 (夹具占位)
    cfg = get_settings()
    monkeypatch.setattr(cfg, "workspace_token_hashes", {})
    monkeypatch.setattr(cfg, "api_token", "owner-" + uuid4().hex)
    await enroll_token(db, cfg.api_token)
    factory = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)

    async def request_db():
        async with factory() as conn:
            yield conn

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    return db, cfg, request_db


@pytest.mark.asyncio
async def test_ops_summary_requires_owner(db_session, test_workspace, monkeypatch):
    db, cfg, _ = await _setup(db_session, monkeypatch)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            assert (await client.get("/ops/metrics/summary")).status_code == 401
            ok = await client.get("/ops/metrics/summary", headers={"X-Api-Token": cfg.api_token})
            assert ok.status_code == 200, ok.text
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ops_alerts_owner_only_safe_unknown_and_no_file_input(db_session, test_workspace, monkeypatch):
    _, cfg, _ = await _setup(db_session, monkeypatch)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture/api/v1') as client:
            assert (await client.get('/ops/alerts')).status_code == 401
            response = await client.get('/ops/alerts?scope=unconfigured', headers={'X-Api-Token': cfg.api_token})
            assert response.status_code == 200
            data = response.json()
            assert data['health'] == 'UNKNOWN' and data['notification_readiness'] == 'UNKNOWN'
            assert len(data['monitors']) == 5 and all(item['observation'] == 'UNKNOWN' for item in data['monitors'])
            invalid = await client.get('/ops/alerts?scope=../private/file', headers={'X-Api-Token': cfg.api_token})
            assert invalid.status_code == 422
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ops_summary_aggregates_agent_metrics(db_session, test_workspace, monkeypatch):
    db, cfg, _ = await _setup(db_session, monkeypatch)
    try:
        await db.execute(AgentMetric.__table__.delete())
        await db.commit()
        db.add_all([
            AgentMetric(kind="llm", provider="gateway", model="deepseek-v4-pro", duration_ms=1200,
                        ttft_ms=300, prompt_tokens=100, completion_tokens=200, total_tokens=300,
                        cost_basis="configured_price", cost_cny=0.0006, ok=True, finish_reason="stop", stream=False),
            AgentMetric(kind="llm", provider="gateway", model="deepseek-v4-flash", duration_ms=300,
                        ttft_ms=80, prompt_tokens=50, completion_tokens=60, total_tokens=110,
                        cost_basis="configured_price", cost_cny=0.00022, ok=False, error_kind="timeout", finish_reason=None, stream=True),
            AgentMetric(kind="llm", provider="gateway", model="deepseek-v4-flash", duration_ms=450,
                        ttft_ms=90, prompt_tokens=40, completion_tokens=70, total_tokens=110,
                        cost_basis="configured_price", cost_cny=0.00022, ok=True, finish_reason="length", stream=True),
        ])
        await db.commit()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            resp = await client.get("/ops/metrics/summary", headers={"X-Api-Token": cfg.api_token})
            assert resp.status_code == 200, resp.text
            data = resp.json()
            agent = data["agent"]
            assert agent["calls"] == 3
            assert agent["ok_rate"] == pytest.approx(66.7, abs=0.1)
            assert agent["errors"] == {"timeout": 1}
            assert agent["latency_ms"]["p50"] == 450
            assert agent["latency_ms"]["p95"] == 1200
            assert agent["latency_ms"]["p99"] == 1200
            # The non-stream header (300ms) is historical transport data, not first output.
            # Nearest rank matches PostgreSQL percentile_disc, including even samples.
            assert agent["ttft_ms"] == {"p50": 80, "p95": 90, "count": 2}
            assert agent["by_transport"][0]["p95_ttft_ms"] == 90
            assert agent["by_prompt_version"][0]["ttft_p95_ms"] == 90
            assert agent["by_release_sha"][0]["ttft_p95_ms"] == 90
            assert agent["tokens"] == {"prompt": 190, "completion": 330, "total": 520}
            assert agent["cost_estimate_cny"] == pytest.approx(0.00104, abs=0.0001)
            models = {m["model"]: m for m in agent["by_model"]}
            assert models["deepseek-v4-flash"]["calls"] == 2
            assert models["deepseek-v4-flash"]["errors"] == 1
            assert models["deepseek-v4-pro"]["calls"] == 1
            assert models["deepseek-v4-pro"]["p95_ttft_ms"] is None
            headers = {"X-Api-Token": cfg.api_token}
            params = {"model": "deepseek-v4-pro", "days": 1}
            filtered = (await client.get("/ops/metrics/summary", params=params, headers=headers)).json()
            assert filtered["sample_count"] == filtered["agent"]["calls"] == 1
            assert filtered["agent"]["ttft_ms"] == {"p50": None, "p95": None, "count": 0}
            assert filtered["agent"]["latency_ms"]["p95"] == 1200
            assert filtered["agent"]["tokens"]["total"] == 300
            recent = (await client.get("/ops/metrics/recent", params=params, headers=headers)).json()["items"]
            assert len(recent) == 1 and recent[0]["model"] == params["model"]
            assert recent[0]["ttft_ms"] is None and recent[0]["duration_ms"] == 1200
            assert recent[0]["response_headers_ms"] == 300
            missing = (await client.get("/ops/metrics/summary?model=unknown-none", headers=headers)).json()
            assert missing["agent"]["calls"] == 0 and missing["agent"]["ok_rate"] is None
            reasons = {r["name"]: r["count"] for r in agent["finish_reasons"]}
            assert reasons == {"stop": 1, "length": 1}
            assert agent["stream_share"] == pytest.approx(66.7, abs=0.1)
            assert data["engine"]["traces"] >= 0
            assert data["trend"] is not None
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ops_recent_and_health(db_session, test_workspace, monkeypatch):
    db, cfg, _ = await _setup(db_session, monkeypatch)
    try:
        await db.execute(AgentMetric.__table__.delete())
        await db.commit()
        db.add_all([
            AgentMetric(kind="llm", model="deepseek-v4-flash", duration_ms=111, ok=True),
            AgentMetric(kind="study_chat", model="deepseek-v4-pro", duration_ms=222, ok=True),
        ])
        await db.commit()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            resp = await client.get("/ops/metrics/recent?limit=5", headers={"X-Api-Token": cfg.api_token})
            assert resp.status_code == 200, resp.text
            items = resp.json()["items"]
            assert len(items) == 2
            assert items[0]["model"] == "deepseek-v4-pro"

            health = await client.get("/ops/health", headers={"X-Api-Token": cfg.api_token})
            assert health.status_code == 200, health.text
            assert health.json()["ok"] is True
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ops_summary_handles_empty_metrics(db_session, test_workspace, monkeypatch):
    """无指标数据时 summary 不崩, 返回空聚合。"""
    db, cfg, _ = await _setup(db_session, monkeypatch)
    try:
        await db.execute(AgentMetric.__table__.delete())
        await db.commit()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            resp = await client.get("/ops/metrics/summary", headers={"X-Api-Token": cfg.api_token})
            assert resp.status_code == 200, resp.text
            assert resp.json()["agent"]["calls"] == 0
    finally:
        app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_ops_summary_excludes_controlled_fixture_calls(db_session, test_workspace, monkeypatch):
    """Fixture adapters must not distort production success rate or the error list."""
    db, cfg, _ = await _setup(db_session, monkeypatch)
    try:
        await db.execute(AgentMetric.__table__.delete())
        await db.commit()
        db.add_all([
            AgentMetric(kind="llm", provider="gateway", model="deepseek-v4-pro",
                        duration_ms=900, ok=True, total_tokens=10),
            AgentMetric(kind="llm", provider="fixture", model="unchanged-model",
                        duration_ms=2100, ok=False, error_kind="network", total_tokens=0),
            AgentMetric(kind="llm", provider="fixture", model="unchanged-model",
                        duration_ms=2200, ok=True, total_tokens=0),
        ])
        await db.commit()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            resp = await client.get("/ops/metrics/summary", headers={"X-Api-Token": cfg.api_token})
            assert resp.status_code == 200, resp.text
            agent = resp.json()["agent"]
            assert agent["calls"] == 1
            assert agent["ok_rate"] == 100.0
            assert agent["errors"] == {}
            assert "unchanged-model" not in {m["model"] for m in agent["by_model"]}
            recent = await client.get("/ops/metrics/recent", headers={"X-Api-Token": cfg.api_token})
            assert [i["model"] for i in recent.json()["items"]] == ["deepseek-v4-pro"]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ops_summary_honours_time_window(db_session, test_workspace, monkeypatch):
    """Old rows must not leak into a 14-day success rate; days widens the window."""
    from datetime import datetime, timedelta, timezone
    db, cfg, _ = await _setup(db_session, monkeypatch)
    try:
        await db.execute(AgentMetric.__table__.delete())
        await db.commit()
        db.add_all([
            AgentMetric(kind="llm", provider="gateway", model="deepseek-v4-pro",
                        duration_ms=500, ok=True, total_tokens=10),
            AgentMetric(kind="llm", provider="gateway", model="deepseek-v4-pro",
                        duration_ms=999999, ok=False, error_kind="timeout", total_tokens=0,
                        created_at=datetime.now(timezone.utc) - timedelta(days=40)),
        ])
        await db.commit()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture/api/v1") as client:
            resp = await client.get("/ops/metrics/summary", headers={"X-Api-Token": cfg.api_token})
            assert resp.status_code == 200, resp.text
            data = resp.json()
            recent = (await client.get("/ops/metrics/recent?days=14", headers={"X-Api-Token": cfg.api_token})).json()
            assert [item["duration_ms"] for item in recent["items"]] == [500]
            assert data["window_days"] == 14
            assert data["sample_count"] == 1
            assert data["agent"]["calls"] == 1
            assert data["agent"]["ok_rate"] == 100.0
            assert data["agent_denominator"] == "每次模型调用"
            assert data["quality_denominator"] == "每条助手回复"

            wide = await client.get("/ops/metrics/summary?days=90", headers={"X-Api-Token": cfg.api_token})
            assert wide.status_code == 200, wide.text
            wide_data = wide.json()
            assert wide_data["window_days"] == 90
            assert wide_data["sample_count"] == 2
            assert wide_data["agent"]["ok_rate"] == 50.0

            bad = await client.get("/ops/metrics/summary?days=0", headers={"X-Api-Token": cfg.api_token})
            assert bad.status_code == 422
    finally:
        app.dependency_overrides.clear()

def test_rsi_separates_non_stream_headers_and_preserves_zero_latency():
    from app.ai.rsi.attribution import _summarize_metric_rows

    rows = [
        AgentMetric(kind="llm", model="sample", ttft_ms=7300, stream=False, ok=True, prompt_tokens=1000),
        AgentMetric(kind="llm", model="sample", ttft_ms=0, stream=True, ok=True, prompt_tokens=1000),
        AgentMetric(kind="llm", model="sample", ttft_ms=None, stream=True, ok=False, prompt_tokens=1000),
    ]
    result = _summarize_metric_rows(rows, [], [])
    assert result["calls"] == 3
    assert result["ttft_count"] == 1 and result["p95_ttft_ms"] == 0
    group, = result["context_buckets"].values()
    assert group["ttft_count"] == 1 and group["p95_ttft_ms"] == 0


def test_agent_percentiles_match_postgres_discrete_rank_on_small_samples():
    from app.ai.telemetry.agent_metrics import percentile

    assert percentile([], .95) is None
    assert percentile([0], .95) == 0
    assert percentile(list(range(16, 0, -1)), .95) == 16
    assert percentile(list(range(1, 21)), .95) == 19
    assert percentile(list(range(1, 21)), .5) == 10


def test_partial_pricing_is_not_a_total_even_within_one_model():
    from app.ai.telemetry.agent_metrics import summarize_agent

    paid = AgentMetric(kind="llm", model="sample", cost_basis="configured_price", cost_cny=.23)
    usage = AgentMetric(kind="llm", model="sample", cost_basis="token_only", total_tokens=80)
    partial = summarize_agent([paid, usage])
    assert partial["configured_cost_cny"] == .23
    assert partial["cost_estimate_cny"] is None and partial["cost_basis"] == "unknown"
    assert partial["by_model"][0]["cost_cny"] is None
    assert summarize_agent([usage])["cost_basis"] == "token_only"
    assert summarize_agent([paid])["cost_estimate_cny"] == .23
    paid.cost_cny = None
    assert summarize_agent([paid])["cost_estimate_cny"] is None
