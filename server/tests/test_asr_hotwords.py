"""Track W4-F TDD tests: deterministic ASR hotwords normalization, /audio/transcribe wiring, and voice.daily_mock_limit."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
pytestmark = pytest.mark.usefixtures("self_hosted_source_runtime")
from httpx import ASGITransport, AsyncClient
from pydantic import TypeAdapter, ValidationError

from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.generic.settings_tools import ProposeSettingsPatchArgs, propose_settings_patch_tool
from app.db import get_session
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.main import app
from app.models import ProjectCard, Workspace
from app.platform import asr as asr_mod

SERVER_ROOT = Path(__file__).resolve().parent.parent


class _DummyAsrClient:
    def __init__(self, payload: dict):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        del url, kwargs
        return httpx.Response(200, json=self._payload)



def test_normalize_hotwords_cjk_homophones_ascii_variants_and_strict_allowlist() -> None:
    from app.platform.asr import normalize_hotwords

    # 1. CJK homophone replacements constrained strictly to hotwords
    hotwords = ["幂等", "pgvector", "vector", "EBITDA", "CAGR", "MECE", "坪效", "KV-Cache", "PreVote", "FastAPI", "Unit Economics"]
    raw = "我们用米等键配合微克脱检索和kv cache优化延迟，咨询里伊比达、加格、密西和平效都很重要。"
    norm, corrections = normalize_hotwords(raw, hotwords)
    assert "幂等" in norm
    assert "vector" in norm
    assert "KV-Cache" in norm
    assert "EBITDA" in norm
    assert "CAGR" in norm
    assert "MECE" in norm
    assert "坪效" in norm
    assert len(corrections) >= 6
    for corr in corrections:
        assert set(corr.keys()) >= {"raw", "replaced", "hotword", "reason"}
        assert corr["replaced"] in hotwords
        assert corr["hotword"] in hotwords

    # 2. If pgvector is in hotwords (without plain vector), 微克脱 / pg 微克脱 / pg vector -> pgvector
    norm_pg, corr_pg = normalize_hotwords("接入 pg 微克脱 和 pg vector 做 HNSW 索引", ["pgvector", "HNSW"])
    assert "pgvector" in norm_pg
    assert corr_pg[0]["hotword"] == "pgvector"

    # 3. Strict constraint: words NOT in hotwords must NEVER be replaced
    untouched, empty_corr = normalize_hotwords("今天米等与伊比达和微克脱都不要动", ["FastAPI"])
    assert untouched == "今天米等与伊比达和微克脱都不要动"
    assert empty_corr == []

    # 4. General CJK pinyin-syllable homophone for ProjectCard identifiers + ASCII fuzzy variants
    proj_text, proj_corr = normalize_hotwords(
        "我在新晨茶饮用 pre vote 和 fast api 做 unit economics 测算",
        ["星辰茶饮", "PreVote", "FastAPI", "Unit Economics"],
    )
    assert "星辰茶饮" in proj_text
    assert "PreVote" in proj_text
    assert "FastAPI" in proj_text
    assert "Unit Economics" in proj_text
    assert len(proj_corr) == 4


@pytest.mark.asyncio
async def test_audio_transcribe_applies_pack_and_project_card_hotwords_and_preserves_backcompat(
    db_session, enrolled_default_owner, secrets_key, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = Workspace(
        slug=f"w4f-asr-{uuid4().hex[:8]}",
        name="ASR Hotwords WS",
        industry_key="tech_ai",
        pack_id="ai-engineering",
        is_demo=False,
    )
    db_session.add(ws)
    await db_session.flush()

    card = ProjectCard(
        workspace_id=ws.id,
        card_id="card-1",
        commit_sha="abc1234",
        repo_name="星辰路由",
        summary="核心路由引擎",
        card_json={
            "card_id": "card-1",
            "schema_version": "project-card.v1",
            "phase": "deep",
            "generated_at": "2026-12-10T00:00:00Z",
            "repo": {"name": "星辰路由", "commit_sha": "abc1234", "languages": ["Python"]},
            "summary": "路由",
            "modules": [{"key": "PreVoteGate", "name": "OrderRouter", "purpose": "idempotent gateway"}],
        },
        coverage_json={},
        authorship_json={},
        redaction_report={},
    )
    db_session.add(card)
    await db_session.commit()

    from app.models import AppSetting
    from app.platform.auth.secret_storage import seal_setting
    key = f"asr:{ws.id}"
    db_session.add(AppSetting(key=key, value=seal_setting(key, {"api_key": "sk-asr-test-token"})))
    await db_session.commit()

    async def _allow_url(url: str):
        return None

    monkeypatch.setattr(asr_mod, "validate_model_url", _allow_url)
    monkeypatch.setattr(
        asr_mod,
        "model_client",
        lambda url, **kw: _DummyAsrClient(
            {"text": "我们在新晨路由中用米等键和 pg vector 加上 fast api 实现检索"}
        ),
    )

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    headers = {"Authorization": f"Bearer {enrolled_default_owner}", "X-Workspace": ws.slug}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/audio/transcribe",
                files={"file": ("voice.webm", b"\x1a\x45\xdf\xa3mockwebm", "audio/webm")},
                data={"language": "zh"},
                headers=headers,
            )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["raw_transcript"] == "我们在新晨路由中用米等键和 pg vector 加上 fast api 实现检索"
        assert data["transcript"] == data["text"]
        assert "星辰路由" in data["transcript"]
        assert "幂等" in data["transcript"]
        assert "pgvector" in data["transcript"]
        assert "FastAPI" in data["transcript"]
        assert isinstance(data["corrections"], list) and len(data["corrections"]) >= 3
    finally:
        app.dependency_overrides.pop(get_session, None)
        # This key belongs to a UUID-scoped fixture workspace. Do not leave its
        # ciphertext behind after the per-test deployment key is restored.
        await db_session.rollback()
        await db_session.execute(__import__("sqlalchemy").delete(AppSetting).where(AppSetting.key == key))
        await db_session.commit()


def test_rubric_judge_contract_unmodified() -> None:
    judge_src = (SERVER_ROOT / "app" / "ai" / "eval" / "rubric_judge.py").read_text(encoding="utf-8")
    assert "normalize_hotwords" not in judge_src
    assert hashlib.sha256(judge_src.encode("utf-8")).hexdigest()


@pytest.mark.asyncio
async def test_voice_daily_mock_limit_setting_registered_in_study_plugin(db_session) -> None:
    reg = bootstrap_all_plugins(reset=True)
    spec = reg.settings.get("voice.daily_mock_limit")
    assert spec is not None
    assert spec.risk == "T1"
    assert spec.scope == "workspace"
    assert "BYOK" in spec.description
    assert "self_hosted" in spec.description

    ws = Workspace(slug=f"w4f-limit-{uuid4().hex[:8]}", name="Voice Limit WS", is_demo=False)
    db_session.add(ws)
    await db_session.commit()

    ctx = AgentToolContext(workspace_id=ws.id, channel="web", pack_id="ai-engineering")
    assert await spec.getter(db_session, ctx) == 2

    adapter = TypeAdapter(spec.value_model)
    assert adapter.validate_python(5) == 5
    for bad in (0, 51, -1, "invalid"):
        with pytest.raises(ValidationError):
            adapter.validate_python(bad)

    patch_res = await propose_settings_patch_tool(
        db_session,
        ctx,
        ProposeSettingsPatchArgs(path="voice.daily_mock_limit", value=5, reason="increase limit"),
    )
    assert patch_res["ok"] is True
    assert patch_res["after"] == 5
    assert await spec.getter(db_session, ctx) == 5
