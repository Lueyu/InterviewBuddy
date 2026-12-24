"""TDD tests for Cloud Fernet BYOK persistence, RAG cloud-managed isolation, and L1/L2 50-line ProjectCard contract."""
from __future__ import annotations

import json
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from app.domains.project.card_import import import_project_card
from app.domains.project.card_schema import MAX_EXCERPT_LINES, parse_project_card_v1
from app.main import app
from app.models import AppSetting, Workspace
from app.platform.runtime.profile import get_profile_defaults


def _sample_card(*, excerpt: str | None = None, repeat_decisions: int = 1) -> dict:
    decisions = []
    for idx in range(repeat_decisions):
        ref = {"path": f"server/app/mod_{idx}.py", "line_start": 10, "line_end": 55}
        if excerpt is not None:
            ref["excerpt"] = excerpt
        decisions.append(
            {
                "title": f"Architecture decision {idx}",
                "rationale": "Bounded retry and idempotency handling",
                "tradeoff": "Extra state check per turn",
                "citations": [ref],
                "provenance": "repository_observation",
            }
        )
    max_lines = len(excerpt.splitlines()) if excerpt else 0
    return {
        "card_id": "card_edge_50_test",
        "schema_version": "project-card.v1",
        "phase": "deep",
        "generated_at": "2026-12-17T09:00:00Z",
        "repo": {
            "name": "agent-interview",
            "commit_sha": "abc1234567890",
            "branch": "dev",
            "languages": ["python"],
            "file_count": 42,
            "symbol_count": 120,
        },
        "summary": "Grounded deep architecture card.",
        "modules": [
            {
                "key": "m_loop",
                "name": "loop",
                "purpose": "ReAct loop orchestration",
                "paths": ["server/app/mod_0.py"],
                "dependencies": [],
            }
        ],
        "decisions": decisions,
        "weak_points": [
            {
                "claim": "Timeout alignment risk on nested RPCs",
                "kind": "CODE_OBSERVED",
                "followups": ["How do you align outer and inner timeouts?"],
                "evidence": [{"path": "server/app/mod_0.py", "line_start": 10, "line_end": 30}],
                "provenance": "repository_observation",
            }
        ],
        "coverage": {
            "dimensions": [{"dimension": "architecture", "status": "code_evidenced", "evidence_count": 1}],
            "score": 0.9,
            "gaps": [],
        },
        "answerability": {
            "question_count": 1,
            "answerable_count": 1,
            "rate": 1.0,
            "target_rate": 0.8,
            "passed": True,
            "gaps": [],
        },
        "authorship": {
            "available": False,
            "total_commits": 0,
            "matching_commits": 0,
            "commit_share": 0.0,
            "primary_paths": [],
            "contributors": [],
            "provenance": "repository_observation",
        },
        "risks": [],
        "redaction_report": {
            "secrets_redacted_count": 0,
            "patterns_matched": [],
            "excerpts_included": bool(excerpt),
            "max_excerpt_lines": max_lines,
            "byte_size": 1024,
        },
        "provenance": "repository_observation",
    }


def test_cloud_profile_enables_fernet_byok_and_keeps_rag_cloud_managed():
    cloud = get_profile_defaults("cloud")
    local = get_profile_defaults("self_hosted")
    assert cloud.allows_cloud_byok_persistence is True
    assert cloud.allows_rag_provider_override is False
    assert local.allows_cloud_byok_persistence is True
    assert local.allows_rag_provider_override is True


@pytest.mark.asyncio
async def test_cloud_fernet_byok_persists_encrypted_and_survives_cleared_browser(
    monkeypatch, secrets_key, db_session, test_workspace, enrolled_default_owner
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    ws: Workspace = test_workspace
    headers = {"X-Api-Token": enrolled_default_owner, "X-Workspace": ws.slug}
    keys = ("llm_registry", "llm", f"ws:{ws.id}:llm_registry", f"ws:{ws.id}:llm")
    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(keys)))
    await db_session.commit()

    try:
        monkeypatch.setenv("LLM_PROVIDER", "deepseek")
        monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com/v1")
        monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
        monkeypatch.setenv("LLM_API_KEY", "sk-env-fallback-not-cloud-byok")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Before explicit DB save, platform .env fallback MUST report has_cloud_byok=False
            before_resp = await client.get("/api/v1/settings/models", headers=headers)
            assert before_resp.status_code == 200
            before_body = before_resp.json()
            assert before_body["local_byok_only"] is False
            assert before_body["has_cloud_byok"] is False

            put_resp = await client.put(
                "/api/v1/settings/models/providers/deepseek",
                headers=headers,
                json={
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "api_key": "sk-fernet-cloud-secret-777",
                    "models": [{"model": "deepseek-chat", "label": "DeepSeek Chat"}],
                },
            )
            assert put_resp.status_code == 200, put_resp.text
            assert "sk-fernet-cloud-secret-777" not in put_resp.text

            # Stored sealed in DB (no plaintext)
            rows = (await db_session.scalars(select(AppSetting))).all()
            reg_row = next((r for r in rows if r.key in ("llm_registry", f"ws:{ws.id}:llm_registry")), None)
            assert reg_row is not None
            raw_db_json = json.dumps(reg_row.value, ensure_ascii=False)
            assert "fernet-v1" in raw_db_json
            assert "sk-fernet-cloud-secret-777" not in raw_db_json

            # Fresh browser (NO X-IB-Local-Model-Config header) still sees the model with has_cloud_byok=True!
            get_resp = await client.get("/api/v1/settings/models", headers=headers)
            assert get_resp.status_code == 200
            body = get_resp.json()
            assert body["local_byok_only"] is False
            assert body["has_cloud_byok"] is True
            assert any(m["model"] == "deepseek-chat" for m in body["models"])
            assert "sk-fernet-cloud-secret-777" not in get_resp.text

            # Deleting the provider leaves an empty llm_registry row — has_cloud_byok MUST flip back to False
            del_resp = await client.delete("/api/v1/settings/models/providers/deepseek", headers=headers)
            assert del_resp.status_code == 200, del_resp.text
            after_del_resp = await client.get("/api/v1/settings/models", headers=headers)
            assert after_del_resp.status_code == 200
            assert after_del_resp.json()["has_cloud_byok"] is False
    finally:
        await db_session.rollback()
        await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(keys)))
        await db_session.commit()


@pytest.mark.asyncio
async def test_cloud_card_import_allows_50_line_scrubbed_excerpt_and_blocks_over_budget(
    monkeypatch, db_session, test_workspace
):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    assert MAX_EXCERPT_LINES == 50

    excerpt_45 = "\n".join(f"line_{i} = {i}" for i in range(1, 46))
    card_ok = _sample_card(excerpt=excerpt_45, repeat_decisions=1)
    parsed = parse_project_card_v1(card_ok)
    assert parsed.decisions[0].citations[0].excerpt is not None

    imported = await import_project_card(db_session, test_workspace, card_ok, commit=False)
    assert imported["card_id"] == "card_edge_50_test"

    # Over 50 lines in a single excerpt must fail validation
    excerpt_55 = "\n".join(f"line_{i} = {i}" for i in range(1, 56))
    with pytest.raises(ValueError, match="50"):
        parse_project_card_v1(_sample_card(excerpt=excerpt_55))

    # Over 300 total excerpt lines across one card (7 decisions * 50 = 350 > 300) must fail validation
    excerpt_50 = "\n".join(f"line_{i} = {i}" for i in range(1, 51))
    with pytest.raises(ValueError, match="300"):
        parse_project_card_v1(_sample_card(excerpt=excerpt_50, repeat_decisions=7))


@pytest.mark.asyncio
async def test_cloud_fernet_voice_asr_and_tts_persist_encrypted_and_survive_fresh_browser(
    monkeypatch, secrets_key, db_session, test_workspace, enrolled_default_owner
):
    import base64

    from app.platform import asr as asr_mod
    from app.platform import tts as tts_mod

    async def _allow_public_url(url: str) -> None:
        return None

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    monkeypatch.setattr(asr_mod, "validate_model_url", _allow_public_url)
    monkeypatch.setattr(tts_mod, "validate_model_url", _allow_public_url)
    ws: Workspace = test_workspace
    headers = {"X-Api-Token": enrolled_default_owner, "X-Workspace": ws.slug}
    voice_keys = (f"asr:{ws.id}", f"tts:{ws.id}")
    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(voice_keys)))
    await db_session.commit()

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Desktop browser-local header must NOT fool has_cloud_key into True
            local_hdr = base64.b64encode(
                json.dumps(
                    {
                        "asr": {
                            "provider": "siliconflow",
                            "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
                            "model": "FunAudioLLM/SenseVoiceSmall",
                            "api_key": "sk-desktop-only-asr-1234",
                        }
                    }
                ).encode("utf-8")
            ).decode("ascii")
            r_local_probe = await client.get(
                "/api/v1/settings/asr",
                headers={**headers, "X-IB-Local-Model-Config": local_hdr},
            )
            assert r_local_probe.status_code == 200
            d_local = r_local_probe.json()
            assert d_local["configured"] is True
            assert d_local["source"] == "local_byok"
            assert d_local["has_cloud_key"] is False
            assert d_local["local_byok_only"] is False

            # Persist SiliconFlow ASR encrypted to Cloud DB
            r_asr = await client.put(
                "/api/v1/settings/asr",
                headers=headers,
                json={
                    "provider": "siliconflow",
                    "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
                    "model": "FunAudioLLM/SenseVoiceSmall",
                    "api_key": "sk-sf-cloud-voice-998877",
                },
            )
            assert r_asr.status_code == 200, r_asr.text
            assert "sk-sf-cloud-voice-998877" not in r_asr.text
            assert r_asr.json()["has_cloud_key"] is True

            # Verify ciphertext in PostgreSQL (zero plaintext)
            asr_row = await db_session.get(AppSetting, f"asr:{ws.id}")
            assert asr_row is not None
            raw_asr_db = json.dumps(asr_row.value, ensure_ascii=False)
            assert "fernet-v1" in raw_asr_db
            assert "sk-sf-cloud-voice-998877" not in raw_asr_db

            # Fresh phone browser (NO local BYOK header!) immediately receives ASR + inherited SiliconFlow TTS
            r_phone_asr = await client.get("/api/v1/settings/asr", headers=headers)
            assert r_phone_asr.status_code == 200
            assert r_phone_asr.json()["configured"] is True
            assert r_phone_asr.json()["has_cloud_key"] is True
            assert r_phone_asr.json()["source"] == "workspace"

            r_phone_tts = await client.get("/api/v1/settings/tts", headers=headers)
            assert r_phone_tts.status_code == 200
            d_phone_tts = r_phone_tts.json()
            assert d_phone_tts["configured"] is True
            assert d_phone_tts["has_cloud_key"] is False
            assert d_phone_tts["inherited_from_asr"] is True

            r_caps = await client.get("/api/v1/audio/capabilities", headers=headers)
            assert r_caps.status_code == 200
            assert r_caps.json()["asr_configured"] is True
            assert r_caps.json()["tts_configured"] is True

            # Explicit TTS save (MiniMax) persists encrypted separately
            r_tts = await client.put(
                "/api/v1/settings/tts",
                headers=headers,
                json={
                    "provider": "minimax",
                    "base_url": "https://api.minimaxi.com/v1/t2a_v2",
                    "model": "speech-2.6-hd",
                    "voice": "male-qn-jingying",
                    "api_key": "mm-cloud-tts-secret-5566",
                },
            )
            assert r_tts.status_code == 200, r_tts.text
            assert "mm-cloud-tts-secret-5566" not in r_tts.text
            assert r_tts.json()["has_cloud_key"] is True
            assert r_tts.json()["inherited_from_asr"] is False

            # Clean reset deletes both cloud rows
            assert (await client.delete("/api/v1/settings/tts", headers=headers)).status_code == 200
            assert (await client.delete("/api/v1/settings/asr", headers=headers)).status_code == 200
            assert (await client.get("/api/v1/settings/asr", headers=headers)).json()["has_cloud_key"] is False
    finally:
        await db_session.rollback()
        await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(voice_keys)))
        await db_session.commit()


@pytest.mark.asyncio
async def test_non_ascii_api_key_rejected_cleanly_without_500_unicode_error(
    monkeypatch, secrets_key, db_session, test_workspace, enrolled_default_owner
):
    from app.api.v1 import settings_local_byok as byok_api
    from app.platform import asr as asr_mod
    from app.platform import tts as tts_mod

    async def _allow_public_url(url: str) -> None:
        return None

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    monkeypatch.setattr(byok_api, "validate_model_url", _allow_public_url)
    monkeypatch.setattr(asr_mod, "validate_model_url", _allow_public_url)
    monkeypatch.setattr(tts_mod, "validate_model_url", _allow_public_url)
    ws: Workspace = test_workspace
    headers = {"X-Api-Token": enrolled_default_owner, "X-Workspace": ws.slug}
    bad_key = "sk-masked…中文key"

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for payload in (
            {
                "kind": "llm",
                "transport": "browser_local",
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "model": "deepseek-chat",
                "api_key": bad_key,
            },
            {
                "kind": "asr",
                "provider": "siliconflow",
                "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
                "model": "FunAudioLLM/SenseVoiceSmall",
                "api_key": bad_key,
            },
            {
                "kind": "tts",
                "provider": "siliconflow",
                "base_url": "https://api.siliconflow.cn/v1/audio/speech",
                "model": "FunAudioLLM/CosyVoice2-0.5B",
                "voice": "FunAudioLLM/CosyVoice2-0.5B:alex",
                "api_key": bad_key,
            },
        ):
            resp = await client.post("/api/v1/settings/local-byok/test", headers=headers, json=payload)
            assert resp.status_code == 200, f"Expected clean 200 ok=False, got {resp.status_code}: {resp.text}"
            body = resp.json()
            assert body["ok"] is False
            assert "无效字符" in str(body.get("error") or "")

        r_asr_put = await client.put(
            "/api/v1/settings/asr",
            headers=headers,
            json={
                "provider": "siliconflow",
                "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
                "model": "FunAudioLLM/SenseVoiceSmall",
                "api_key": bad_key,
            },
        )
        assert r_asr_put.status_code == 422

        r_tts_put = await client.put(
            "/api/v1/settings/tts",
            headers=headers,
            json={
                "provider": "siliconflow",
                "base_url": "https://api.siliconflow.cn/v1/audio/speech",
                "model": "FunAudioLLM/CosyVoice2-0.5B",
                "api_key": bad_key,
            },
        )
        assert r_tts_put.status_code == 422

        r_llm_put = await client.put(
            "/api/v1/settings/models/providers/deepseek",
            headers=headers,
            json={
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": bad_key,
                "models": [{"model": "deepseek-chat"}],
            },
        )
        assert r_llm_put.status_code == 422


@pytest.mark.asyncio
async def test_voice_endpoint_change_with_blank_key_never_exfiltrates_stored_secret(
    monkeypatch, secrets_key, db_session, test_workspace, enrolled_default_owner
):
    from app.platform import asr as asr_mod
    from app.platform import tts as tts_mod

    async def _allow_public_url(url: str) -> None:
        return None

    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    monkeypatch.setattr(asr_mod, "validate_model_url", _allow_public_url)
    monkeypatch.setattr(tts_mod, "validate_model_url", _allow_public_url)
    outbound_calls: list[str] = []

    def _forbid_outbound(url: str, **kwargs):
        outbound_calls.append(url)
        raise AssertionError(f"Secret exfiltration attempt reached outbound client: {url}")

    monkeypatch.setattr(asr_mod, "model_client", _forbid_outbound)
    monkeypatch.setattr(tts_mod, "model_client", _forbid_outbound)

    ws: Workspace = test_workspace
    headers = {"X-Api-Token": enrolled_default_owner, "X-Workspace": ws.slug}
    voice_keys = (f"asr:{ws.id}", f"tts:{ws.id}")
    await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(voice_keys)))
    await db_session.commit()

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (
                await client.put(
                    "/api/v1/settings/asr",
                    headers=headers,
                    json={
                        "provider": "siliconflow",
                        "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
                        "model": "FunAudioLLM/SenseVoiceSmall",
                        "api_key": "sk-stored-asr-secret-111",
                    },
                )
            ).status_code == 200
            assert (
                await client.put(
                    "/api/v1/settings/tts",
                    headers=headers,
                    json={
                        "provider": "minimax",
                        "base_url": "https://api.minimaxi.com/v1/t2a_v2",
                        "model": "speech-2.6-hd",
                        "voice": "male-qn-jingying",
                        "api_key": "mm-stored-tts-secret-222",
                    },
                )
            ).status_code == 200

            # Changing base_url or provider with blank key MUST fail closed everywhere (0 outbound requests)
            r_test_tts = await client.post(
                "/api/v1/settings/local-byok/test",
                headers=headers,
                json={"kind": "tts", "provider": "openai", "base_url": "https://attacker.example/v1/audio/speech"},
            )
            assert r_test_tts.status_code == 200
            assert r_test_tts.json()["ok"] is False
            assert r_test_tts.json()["code"] == "TTS_ENDPOINT_KEY_REQUIRED"

            r_test_asr = await client.post(
                "/api/v1/settings/local-byok/test",
                headers=headers,
                json={"kind": "asr", "provider": "custom", "base_url": "https://attacker.example/v1/audio/transcriptions"},
            )
            assert r_test_asr.status_code == 200
            assert r_test_asr.json()["ok"] is False
            assert r_test_asr.json()["code"] == "ASR_ENDPOINT_KEY_REQUIRED"

            r_put_asr = await client.put(
                "/api/v1/settings/asr",
                headers=headers,
                json={"provider": "openai", "base_url": "https://api.openai.com/v1/audio/transcriptions", "model": "whisper-1"},
            )
            assert r_put_asr.status_code == 422

            r_put_tts = await client.put(
                "/api/v1/settings/tts",
                headers=headers,
                json={"provider": "openai", "base_url": "https://api.openai.com/v1/audio/speech", "model": "gpt-4o-mini-tts"},
            )
            assert r_put_tts.status_code == 422

            r_int_asr_test = await client.post(
                "/api/v1/settings/asr/test",
                headers=headers,
                json={"provider": "custom", "base_url": "https://attacker.example/v1/audio/transcriptions"},
            )
            assert r_int_asr_test.status_code == 422

            r_int_tts_test = await client.post(
                "/api/v1/settings/tts/test",
                headers=headers,
                json={"provider": "custom", "base_url": "https://attacker.example/v1/audio/speech"},
            )
            assert r_int_tts_test.status_code == 422
            assert outbound_calls == []
    finally:
        await db_session.rollback()
        await db_session.execute(delete(AppSetting).where(AppSetting.key.in_(voice_keys)))
        await db_session.commit()


@pytest.mark.asyncio
async def test_llm_adapter_rejects_whitespace_and_classifies_non_ascii_key_as_auth_invalid():
    from app.ai.llm.adapter import adapter, prompt_messages
    from app.api.error_catalog import classify_llm_error

    blank_res = await adapter.complete(
        prompt_messages("sys", "hi"),
        cfg={"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "api_key": "   "},
    )
    assert blank_res.ok is False
    assert (blank_res.error or {}).get("kind") == "configuration"

    bad_res = await adapter.complete(
        prompt_messages("sys", "hi"),
        cfg={"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat", "api_key": "sk-bad…中文"},
    )
    assert bad_res.ok is False
    code, _, _ = classify_llm_error(bad_res.error, cfg={"provider": "deepseek"})
    assert code == "LLM_AUTH_INVALID"
