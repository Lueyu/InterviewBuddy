"""W3 backend regressions for IB-17 (podcast bank-save gate & 4-state honesty) and IB-23 (single capability boundary)."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.api.v1.packs import get_pack, list_packs
from app.api.v1.podcasts import CommuteSynthesizeBody, synthesize_commute_episode
from app.api.v1.settings import WorkspaceUpdate, export_workspace, settings_overview, update_workspace
from app.domains.podcast.plugin import CommutePodcastSynthesizeArgs, synthesize_commute_podcast_handler
from app.models import Question, Workspace
from app.models.podcast import EpisodeStatus, PodcastEpisode, PodcastSource
from app.models.question import SOURCE_PRIVATE
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.runtime.product_boundary import (
    CAPABILITY_STATUSES,
    PRODUCT_CAPABILITIES,
    frozen,
    get_product_capability_matrix,
    require_new_pack,
)


def metered_podcast_adapter(monkeypatch, usage):
    """Deterministic API contract fixture. Live quality is verified separately."""
    async def complete(_messages, schema, **kwargs):
        parsed = schema(
            episode_title="消息交付与恢复",
            turns=[{"speaker": "面试官", "line": "如何发现重复投递？"},
                   {"speaker": "教练", "line": "先比对消息的唯一标识。"}],
            closing_interview_answer="在同一事务中保存幂等记录和处理结果。",
        )
        return SimpleNamespace(ok=True, parsed=parsed, usage=usage)

    async def resolve(*args, **kwargs):
        return SimpleNamespace(
            active=True, adapter=SimpleNamespace(complete_structured=complete),
            model_id="unit-test", degraded_reason=None,
        )
    monkeypatch.setattr("app.domains.podcast.preview.resolve_workspace_llm_adapter", resolve)


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [None, {}, {"total_tokens": 0}, {"total_tokens": False}])
async def test_missing_usage_never_authorizes_save_or_audio(db_session, test_workspace, monkeypatch, usage):
    metered_podcast_adapter(monkeypatch, usage)
    for confirm in (False, True):
        queued = []
        response = await synthesize_commute_podcast_handler(
            db_session, {"workspace_id": test_workspace.id},
            CommutePodcastSynthesizeArgs(topic="离线验收", confirm_save_question=confirm),
            queued_audio=queued,
        )
        assert not response["ok"] and response["degraded"]
        assert response["degraded_reason"] == "LLM_USAGE_UNAVAILABLE"
        assert response["tokens_used"] == 0 and not response.get("draft_receipt")
        assert not response["saved_to_bank"] and not response["requires_bank_confirmation"]
        assert not queued
    for model in (Question, PodcastSource, PodcastEpisode):
        assert not await db_session.scalar(select(func.count(model.id)).where(model.workspace_id == test_workspace.id))


class _DummyResponse:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {}


@pytest.mark.asyncio
async def test_ib17_keyless_workspace_cannot_issue_preview_or_insert_private_question(
    db_session,
    test_workspace,
) -> None:
    """IB-17: Empty workspace + confirm_save_question=False must NOT silently insert Question/PodcastSource/Episode."""
    topic = "HNSW 迭代扫描与过滤召回衰减"
    resp = _DummyResponse()
    out = await synthesize_commute_episode(
        CommuteSynthesizeBody(topic=topic, host_mode="dual", duration_minutes=8, language="zh"),
        test_workspace,
        db_session,
        resp,
    )

    assert out["ok"] is False
    assert out["saved_to_bank"] is False
    assert out["requires_bank_confirmation"] is False and not out.get("draft_receipt")
    assert out["question_id"] is None
    assert out["episode_id"] is None
    assert out["status"] == EpisodeStatus.SCRIPT_FAILED
    assert out["audio_status"] == "generation_blocked"
    assert out["offline_cached"] is False
    assert out["generation_mode"] == "degraded_no_llm"
    assert out["degraded"] is True and out["tokens_used"] == 0
    assert not out.get("script") and not out.get("script_preview")

    q_count = await db_session.scalar(
        select(func.count(Question.id)).where(Question.workspace_id == test_workspace.id)
    )
    src_count = await db_session.scalar(
        select(func.count(PodcastSource.id)).where(PodcastSource.workspace_id == test_workspace.id)
    )
    ep_count = await db_session.scalar(
        select(func.count(PodcastEpisode.id)).where(PodcastEpisode.workspace_id == test_workspace.id)
    )
    assert q_count == 0, "Preview draft must NOT silently insert synthetic private Question"
    assert src_count == 0
    assert ep_count == 0


@pytest.mark.asyncio
async def test_ib17_confirm_save_question_persists_question_and_honest_draft_status(
    db_session,
    test_workspace,
    monkeypatch,
) -> None:
    """IB-17: Explicit confirm_save_question=True persists Question + PodcastSource + PodcastEpisode with honest status."""
    topic = "Agent Outbox 幂等状态机与补偿恢复"
    resp = _DummyResponse()
    metered_podcast_adapter(monkeypatch, {"prompt_tokens": 18, "completion_tokens": 10})
    draft = await synthesize_commute_episode(CommuteSynthesizeBody(topic=topic), test_workspace, db_session, resp)
    assert draft["requires_bank_confirmation"] and not draft["degraded"] and draft["tokens_used"] == 28
    preview = {key: draft[key] for key in ("title", "script", "draft_receipt")}

    async def no_second_generation(*args, **kwargs):
        pytest.fail("Saving the preview must not resolve or charge a model again")

    monkeypatch.setattr("app.domains.podcast.preview.resolve_workspace_llm_adapter", no_second_generation)
    out = await synthesize_commute_episode(
        CommuteSynthesizeBody(
            topic=topic,
            host_mode="dual",
            duration_minutes=8,
            language="zh",
            confirm_save_question=True,
            preview=preview,
        ),
        test_workspace,
        db_session,
        resp,
    )

    assert out["ok"] is True
    assert out["saved_to_bank"] is True
    assert out["requires_bank_confirmation"] is False
    assert isinstance(out["question_id"], int) and out["question_id"] > 0
    assert isinstance(out["episode_id"], int) and out["episode_id"] > 0
    assert out["status"] == EpisodeStatus.DRAFT
    assert out["audio_status"] == "tts_unconfigured"
    assert out["tts_configured"] is False
    assert out["offline_cached"] is False
    assert out["generation_mode"] == draft["generation_mode"]
    assert out["script"] == draft["script"]
    assert out["title"] == draft["title"]
    assert out["tokens_used"] == 0
    ep = await db_session.get(PodcastEpisode, out["episode_id"])
    await db_session.refresh(ep, attribute_names=["script"])
    assert ep.script == draft["script"]
    repeated = await synthesize_commute_episode(
        CommuteSynthesizeBody(topic=topic, confirm_save_question=True, preview=preview),
        test_workspace, db_session, resp,
    )
    assert repeated["episode_id"] == ep.id

    saved_q = await db_session.get(Question, out["question_id"])
    assert saved_q is not None
    assert saved_q.workspace_id == test_workspace.id
    assert saved_q.source_type == SOURCE_PRIVATE


@pytest.mark.asyncio
async def test_commute_confirmation_rejects_wrong_or_stale_preview_before_writes(
    db_session, test_workspace, monkeypatch,
) -> None:
    resp = _DummyResponse()
    topic = "消息队列消费失败时如何恢复"
    metered_podcast_adapter(monkeypatch, {"prompt_tokens": 18, "completion_tokens": 10})
    draft = await synthesize_commute_episode(CommuteSynthesizeBody(topic=topic), test_workspace, db_session, resp)
    preview = {key: draft[key] for key in ("title", "script", "draft_receipt")}
    receipt = draft["draft_receipt"]
    args = dict(topic=topic, confirm_save_question=True, preview=preview)

    async def reject(ws=test_workspace, **overrides):
        with pytest.raises(HTTPException) as caught:
            await synthesize_commute_episode(CommuteSynthesizeBody(**(args | overrides)), ws, db_session, resp)
        assert caught.value.status_code == 409

    await reject(preview=None)
    await reject(confirm_save_question=False)
    await reject(topic=topic + "？")
    await reject(host_mode="single")
    await reject(question_ids=[123])
    await reject(preview={**preview, "script": draft["script"] + "被改写"})
    await reject(preview={**preview, "title": "被改写"})
    await reject(preview={**preview, "draft_receipt": {**receipt, "tokens_used": 1200}})
    await reject(SimpleNamespace(id=test_workspace.id + 100, is_demo=False, slug="other"))
    monkeypatch.setattr("app.domains.podcast.preview.time", lambda: receipt["expires_at"] + 1)
    await reject()
    for model in (Question, PodcastSource, PodcastEpisode):
        assert not await db_session.scalar(select(func.count(model.id)).where(model.workspace_id == test_workspace.id))


@pytest.mark.asyncio
async def test_ib17_existing_matching_question_reuses_without_confirmation_and_tts_enters_synthesizing(
    db_session,
    test_workspace,
    monkeypatch,
) -> None:
    """IB-17: Matching workspace Question saves cleanly without extra synthetic Question; TTS configured -> synthesizing."""
    existing_q = Question(
        workspace_id=test_workspace.id,
        short_code=f"Q-W3-{uuid4().hex[:6]}",
        title="Prefix KV Cache 字节恒定与动态尾注设计",
        qtype="open",
        topic="kv_cache",
        source_type=SOURCE_PRIVATE,
        answer_html="<p>保持系统前缀与工具 Schema 会话内字节恒定，动态信息置于尾注。</p>",
    )
    db_session.add(existing_q)
    await db_session.flush()

    async def _fake_tts_cfg(_session, _ws_id):
        return {"api_key": "tts-test-key", "provider": "minimax"}

    import app.platform.storage as storage_mod
    import app.platform.tts as tts_mod

    monkeypatch.setattr(tts_mod, "resolve_workspace_tts_config", _fake_tts_cfg)
    monkeypatch.setattr(storage_mod, "get_object_store", lambda: object())

    metered_podcast_adapter(monkeypatch, {"total_tokens": 16})
    out = await synthesize_commute_podcast_handler(
        db_session,
        {"workspace_id": test_workspace.id},
        CommutePodcastSynthesizeArgs(
            topic="Prefix KV Cache",
            host_mode="dual",
            language="zh",
            confirm_save_question=False,
        ),
    )

    assert out["ok"] is True
    assert out["saved_to_bank"] is True
    assert out["requires_bank_confirmation"] is False
    assert out["question_id"] == existing_q.id
    assert isinstance(out["episode_id"], int)
    assert out["status"] == EpisodeStatus.SYNTHESIZING
    assert out["audio_status"] == "synthesizing"
    assert out["tts_configured"] is True
    assert out["offline_cached"] is False

    q_count = await db_session.scalar(
        select(func.count(Question.id)).where(Question.workspace_id == test_workspace.id)
    )
    assert q_count == 1, "Must reuse existing matching Question instead of inserting duplicate"


@pytest.mark.asyncio
async def test_ib23_capability_matrix_and_packs_api_single_source_of_truth() -> None:
    """IB-23: Single authoritative capability matrix drives require_new_pack, frozen, and /packs."""
    matrix = get_product_capability_matrix()
    assert set(CAPABILITY_STATUSES) == {"active_new", "historical_readonly", "manual_only", "frozen"}
    assert matrix["ai_engineering_pack"]["status"] == "active_new"
    assert matrix["management_consulting_pack"]["status"] == "active_new"
    assert matrix["management_consulting_pack"]["new_creation"] is True
    assert matrix["management_consulting_pack"]["switch_to_ai_engineering"] is False
    assert matrix["manual_fact_correction"]["status"] == "manual_only"
    assert matrix["custom_pack_creation"]["status"] == "frozen"
    assert matrix["local_dynamic_plugins"]["status"] == "frozen"
    assert matrix["browser_extension_pairing"]["status"] == "frozen"
    assert matrix["nightly_auto_dreaming"]["status"] == "frozen"

    # Returned copy must not mutate module-level PRODUCT_CAPABILITIES
    matrix["ai_engineering_pack"]["status"] = "frozen"
    assert PRODUCT_CAPABILITIES["ai_engineering_pack"]["status"] == "active_new"

    # require_new_pack & frozen enforce the matrix (dual active flagship packs + custom frozen)
    require_new_pack("ai-engineering")
    require_new_pack("management-consulting")
    with pytest.raises(HTTPException) as exc_pack:
        require_new_pack("custom.frozen")
    assert exc_pack.value.status_code == 409
    assert exc_pack.value.detail["code"] == "PACK_CREATION_FROZEN"

    with pytest.raises(HTTPException) as exc_frozen:
        frozen("local_dynamic_plugins")
    assert exc_frozen.value.status_code == 409
    assert exc_frozen.value.detail["code"] == "FEATURE_FROZEN"
    assert exc_frozen.value.detail["capability"] == "local_dynamic_plugins"

    # /packs reflects the exact dual-active matrix
    listed = await list_packs()
    assert listed["capabilities"]["ai_engineering_pack"]["status"] == "active_new"
    assert listed["capabilities"]["management_consulting_pack"]["status"] == "active_new"
    consulting = await get_pack("management-consulting")
    assert consulting["creation_enabled"] is True
    assert consulting["capability_status"] == "active_new"


@pytest.mark.asyncio
async def test_ib23_legacy_consulting_workspace_reads_exports_and_switches_to_ai_engineering(
    db_session,
) -> None:
    """IB-23: Legacy consulting workspace can read & export history, switch to ai-engineering, and cannot create consulting."""
    legacy_ws = Workspace(
        slug=f"legacy-mc-{uuid4().hex[:8]}",
        name="Legacy Consulting Workspace",
        pack_id="management-consulting",
        industry_key="management_consulting",
        target_role="管理咨询顾问",
        is_demo=False,
    )
    db_session.add(legacy_ws)
    await db_session.flush()

    q_hist = Question(
        workspace_id=legacy_ws.id,
        short_code=f"MC-{uuid4().hex[:6]}",
        title="某零售连锁毛利下滑 MECE 拆解",
        qtype="case_proposal",
        topic="profitability",
        source_type=SOURCE_PRIVATE,
        answer_html="<p>先拆收入与成本，再按区域与品类定位毛利下滑来源。</p>",
    )
    db_session.add(q_hist)
    await db_session.commit()

    principal = AuthenticatedPrincipal(
        credential_id="cred-w3-legacy",
        generation="gen-1",
        kind="WORKSPACE",
        workspace_id=legacy_ws.id,
        account_id=None,
        auth_method="pat",
    )

    try:
        # 1. Historical read & export stay available and expose pack_binding + ui_capabilities
        overview = await settings_overview(ws=legacy_ws, scope=principal, session=db_session)
        assert overview["workspace"]["pack_id"] == "management-consulting"
        assert overview["counts"]["questions"] == 1
        assert overview["ui_capabilities"]["repo_scan"] is False
        assert overview["ui_capabilities"]["case_exhibit"] is True
        assert overview["pack_binding"]["pack_id"] == "management-consulting"
        assert overview["pack_binding"]["locked"] is False

        exported = await export_workspace(ws=legacy_ws, session=db_session)
        assert exported.status_code == 200
        assert "某零售连锁毛利下滑 MECE 拆解" in exported.body.decode("utf-8")

        # 2. Updating within management-consulting succeeds cleanly now that it is active_new
        same_pack = await update_workspace(
            WorkspaceUpdate(pack_id="management-consulting", target_role="战略与商业分析顾问"),
            ws=legacy_ws,
            session=db_session,
        )
        assert same_pack["workspace"]["pack_id"] == "management-consulting"
        assert same_pack["workspace"]["target_role"] == "战略与商业分析顾问"

        # 3. Switching an unlocked workspace (0 sessions, 0 exams, wizard not completed) to ai-engineering succeeds cleanly
        switched = await update_workspace(
            WorkspaceUpdate(pack_id="ai-engineering"),
            ws=legacy_ws,
            session=db_session,
        )
        assert switched["workspace"]["pack_id"] == "ai-engineering"
        assert switched["workspace"]["industry_key"] == "tech_ai"
        # Historical records remain preserved after switching
        q_after = await db_session.scalar(
            select(func.count(Question.id)).where(Question.workspace_id == legacy_ws.id)
        )
        assert q_after == 1
    finally:
        await db_session.rollback()
        await db_session.delete(legacy_ws)
        await db_session.commit()
