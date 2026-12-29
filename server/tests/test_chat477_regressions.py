"""Regression tests for chat/477 fixes:
1B) Pack Skill preservation at HTTP accept (`pack_id`) + multi-turn `/tech-tutor` persistence.
2A) Live SSE delivery for safe same-session in-place `client_effects` (`ui_navigate` study_note / `highlight`).
3) Unified outer `TurnFuse` + streaming + `max_tokens=None` + honest transport diagnostics & reasoning-exhaustion retry.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from codekit.curriculum_author_engine import AuthorLlmReply
from codekit.curriculum_html_author import author_html_explorable_lesson

from app.ai.harness.loop.react_executor import _is_in_place_live_effect
from app.ai.harness.loop.turn_fuse import TurnFuse
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.llm.adapter import AgentAdapter, LLMCallResult
from app.ai.llm.adapter import client as adapter_client_mod
from app.ai.llm.adapter import transport as adapter_transport_mod
from app.api.v1.study_chat_accept_prep import _build_reply_coach_and_update_context
from app.domains.study.chat.tech_tutor_turn import (
    advance_tech_tutor_session_state,
    apply_persisted_tech_tutor_skill,
)
from app.domains.study.curriculum.author_cloud_runner import _make_adapter_llm_caller


@pytest.fixture(autouse=True)
def _bootstrap_packs() -> None:
    reg = ensure_plugins_bootstrapped()
    if not reg.packs.all():
        reg.packs.load_default_packs()


# ── 1B: HTTP Accept Pack Skill Seam + Multi-Turn `/tech-tutor` Persistence ───


@pytest.mark.asyncio
async def test_accept_prep_preserves_pack_skill_tech_tutor_for_ai_engineering() -> None:
    """Real HTTP accept prep must resolve Pack Skills (`tech-tutor`) using workspace/session `pack_id`."""
    ws = SimpleNamespace(id=1, slug="personal", pack_id="ai-engineering", industry_key=None)
    row = SimpleNamespace(id=477, workspace_id=1, context={"pinned_pack_id": "ai-engineering"}, title="")
    body = SimpleNamespace(
        content="给我对照精讲讲义05教会我里面的内容，讲的仔细同时小白友好",
        agent_role="coach",
        revision_of=None,
        request_id="req-chat477-accept",
        viewport_exam_id=None,
        review_mode=None,
        study_context=None,
        voice_context=None,
        model_id="local::custom::qwen4-max",
        thinking_mode="enabled",
        disable_nl_project_bind=False,
        active_skill="tech-tutor",
        active_skills=["tech-tutor"],
        skill_params={"stage": "full", "depth": "standard"},
        skill_params_map={"tech-tutor": {"stage": "full", "depth": "standard"}},
        authorized_folder=None,
        context_attachments=None,
    )
    scrub = SimpleNamespace(redacted=False, detected_kinds=(), suggested_card_kind=None)
    fake_session = AsyncMock()
    fake_session.scalars = AsyncMock(return_value=SimpleNamespace(all=lambda: []))
    coach = await _build_reply_coach_and_update_context(
        fake_session,
        ws,
        row,
        user_id=2929,
        body=body,
        mode="auto",
        language="zh-CN",
        corr_id="corr-1",
        trace_hdr="trace-1",
        accept_version=1,
        principal=None,
        scrub_res=scrub,
        admission=None,
        workflow_binding=None,
        exam_review_binding=None,
    )
    assert coach.get("active_skill") == "tech-tutor"
    assert coach.get("active_skills") == ["tech-tutor"]
    assert coach.get("skill_params") == {"stage": "full", "depth": "standard"}

    # Non-tech pack must still exclude ai-engineering-only `tech-tutor`
    ws_mc = SimpleNamespace(id=2, slug="mc", pack_id="management-consulting", industry_key=None)
    row_mc = SimpleNamespace(id=478, workspace_id=2, context={"pinned_pack_id": "management-consulting"}, title="")
    coach_mc = await _build_reply_coach_and_update_context(
        fake_session,
        ws_mc,
        row_mc,
        user_id=2930,
        body=body,
        mode="auto",
        language="zh-CN",
        corr_id=None,
        trace_hdr=None,
        accept_version=1,
        principal=None,
        scrub_res=scrub,
        admission=None,
        workflow_binding=None,
        exam_review_binding=None,
    )
    assert coach_mc.get("active_skill") is None
    assert coach_mc.get("active_skills") is None


def test_tech_tutor_multi_turn_session_persistence_and_exit() -> None:
    """`/tech-tutor` stays active on follow-up learner replies and cleanly exits on stop or skill switch."""
    # Turn 1: explicit invocation
    coach1: dict = {
        "active_skill": "tech-tutor",
        "active_skills": ["tech-tutor"],
        "skill_params_map": {"tech-tutor": {"stage": "full", "depth": "deep"}},
    }
    ids1, explicit1 = apply_persisted_tech_tutor_skill(["tech-tutor"], coach1, None, "给我讲 05A", pack_id="ai-engineering")
    assert ids1 == ["tech-tutor"] and explicit1 is True
    state1 = advance_tech_tutor_session_state(
        None,
        explicit_invoked=explicit1,
        active_skill_ids=ids1,
        coach=coach1,
        user_text="给我讲 05A",
        study_note_id=7,
    )
    assert state1 == {"active": True, "stage": "full", "depth": "deep", "note_id": 7, "turns": 1}

    # Turn 2: plain follow-up reply without re-selecting skill chip
    coach2: dict = {}
    ids2, explicit2 = apply_persisted_tech_tutor_skill([], coach2, state1, "我认为动 Zone 0 会让后面缓存全失效", pack_id="ai-engineering")
    assert ids2 == ["tech-tutor"] and explicit2 is False
    assert coach2["active_skill"] == "tech-tutor"
    assert coach2["skill_params_map"]["tech-tutor"] == {"stage": "full", "depth": "deep"}
    state2 = advance_tech_tutor_session_state(
        state1,
        explicit_invoked=explicit2,
        active_skill_ids=ids2,
        coach=coach2,
        user_text="我认为动 Zone 0 会让后面缓存全失效",
        study_note_id=7,
    )
    assert state2 == {"active": True, "stage": "full", "depth": "deep", "note_id": 7, "turns": 2}

    # Turn 3: explicit exit phrase disables persistence cleanly
    coach3: dict = {}
    ids3, explicit3 = apply_persisted_tech_tutor_skill([], coach3, state2, "好了，结束辅导", pack_id="ai-engineering")
    assert ids3 == [] and explicit3 is False
    state3 = advance_tech_tutor_session_state(
        state2,
        explicit_invoked=explicit3,
        active_skill_ids=ids3,
        coach=coach3,
        user_text="好了，结束辅导",
        study_note_id=7,
    )
    assert state3 is not None and state3["active"] is False

    # Switching to `/grill` also deactivates tech-tutor cleanly
    coach4: dict = {"active_skill": "grill", "active_skills": ["grill"]}
    ids4, explicit4 = apply_persisted_tech_tutor_skill(["grill"], coach4, state2, "/grill 拷打我", pack_id="ai-engineering")
    assert ids4 == ["grill"] and explicit4 is False
    state4 = advance_tech_tutor_session_state(
        state2,
        explicit_invoked=explicit4,
        active_skill_ids=ids4,
        coach=coach4,
        user_text="/grill 拷打我",
        study_note_id=7,
    )
    assert state4 is not None and state4["active"] is False


# ── 2A: Live SSE Filtering for Safe In-Place Study Split-Pane Effects ────────


def test_in_place_live_client_effect_filter_allows_only_same_session_study_pane_and_highlight() -> None:
    assert _is_in_place_live_effect({"type": "navigate", "target": "/chat/477?study_note=7&tab=read"}, session_id=477) is True
    assert _is_in_place_live_effect({"type": "navigate", "target": "/chat?study_note=7&tab=read"}, session_id=477) is True
    assert _is_in_place_live_effect({"type": "highlight", "target": "act-2"}, session_id=477) is True
    # Cross-session or route-leaving navigations must NOT fire mid-stream
    assert _is_in_place_live_effect({"type": "navigate", "target": "/chat/478?study_note=7&tab=read"}, session_id=477) is False
    assert _is_in_place_live_effect({"type": "navigate", "target": "/exam?note_id=7&phase=pre"}, session_id=477) is False
    assert _is_in_place_live_effect({"type": "navigate", "target": "/settings?tab=devices"}, session_id=477) is False
    assert _is_in_place_live_effect({"type": "navigate", "target": "/chat/477"}, session_id=477) is False
    assert _is_in_place_live_effect({"type": "navigate", "target": "//evil.example/?study_note=7"}, session_id=477) is False
    assert _is_in_place_live_effect({"type": "navigate", "target": "/\n/evil.example/chat?study_note=7"}, session_id=477) is False
    assert _is_in_place_live_effect({"type": "navigate", "target": "/chat/477?study_note=7\r\n"}, session_id=477) is False


# ── 3: Transport Diagnostics, TurnFuse Streaming & Zero Magic 12000 Caps ─────


@pytest.mark.asyncio
async def test_non_streaming_transport_classifies_reasoning_exhaustion_without_swallowing(monkeypatch, mock_private_billing) -> None:
    """Empty content after reasoning exhaustion (`finish_reason=length`) must record `LLM_OUTPUT_TRUNCATED`."""
    async def _handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-reason-exhaust",
                "model": "qwen4-max",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "length",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "reasoning_content": "思考过程" * 400,
                        },
                    }
                ],
                "usage": {"prompt_tokens": 6114, "completion_tokens": 12000, "total_tokens": 18114},
            },
        )

    transport = httpx.MockTransport(_handler)

    def _fake_model_client(_base_url: str, *, timeout: float = 60.0, event_hooks=None) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, timeout=timeout, event_hooks=event_hooks)

    monkeypatch.setattr(adapter_client_mod._pkg(), "model_client", _fake_model_client)
    monkeypatch.setattr(adapter_transport_mod._pkg(), "model_client", _fake_model_client)

    adapter = AgentAdapter()
    cfg = {
        "provider": "custom",
        "api_key": "sk-test-qwen",
        "base_url": "https://mock.example/v1",
        "model": "qwen4-max",
        "output_limit": 16384,
    }
    res = await adapter.complete(
        [{"role": "user", "content": "生成 HTML"}],
        cfg=cfg,
        stream=False,
    )
    assert res.ok is False
    assert res.error == {"kind": "invalid_response"}
    assert res.meta.get("finish_reason") == "length"
    assert int(res.meta.get("reasoning_chars") or 0) == 1600
    assert res.meta.get("stream_error") == "output_truncated"
    assert res.meta.get("error_code") == "LLM_OUTPUT_TRUNCATED"


@pytest.mark.asyncio
async def test_cloud_author_caller_uses_turn_fuse_streams_omits_magic_max_tokens_and_retries_direct_mode() -> None:
    """`author_cloud_runner` must stream under TurnFuse, pass `max_tokens=None`, and retry with thinking disabled on exhaustion."""
    seen_calls: list[dict] = []

    class _FakeAdapter:
        async def complete(self, messages, **kwargs):
            seen_calls.append({"messages": messages, **kwargs})
            if len(seen_calls) == 1:
                return LLMCallResult(
                    ok=False,
                    content=None,
                    finish_reason="length",
                    usage={"prompt_tokens": 5000, "completion_tokens": 16384, "total_tokens": 21384},
                    error={"kind": "invalid_response"},
                    meta={
                        "model": "qwen4-max",
                        "finish_reason": "length",
                        "stream_error": "output_truncated",
                        "error_code": "LLM_OUTPUT_TRUNCATED",
                        "reasoning_chars": 24000,
                    },
                )
            return LLMCallResult(
                ok=True,
                content='{"title":"05A","sections":[]}',
                finish_reason="stop",
                usage={"prompt_tokens": 5000, "completion_tokens": 4200, "total_tokens": 9200},
                meta={"model": "qwen4-max", "finish_reason": "stop"},
            )

    fuse = TurnFuse.from_timeout(300.0, stream_idle_timeout=90.0)
    cfg = {
        "provider": "custom",
        "api_key": "sk-test",
        "base_url": "https://mock.example/v1",
        "model": "qwen4-max",
        "output_limit": 16384,
    }
    caller = _make_adapter_llm_caller(
        _FakeAdapter(),  # type: ignore[arg-type]
        cfg,
        workspace_id=1,
        task_id=9,
        fuse=fuse,
    )
    rep = await caller([{"role": "user", "content": "draft html"}], None)
    assert rep.ok is True
    assert len(seen_calls) == 2
    assert seen_calls[0]["stream"] is True
    assert seen_calls[0]["max_tokens"] is None
    assert 0 < seen_calls[0]["total_timeout"] <= 300.0
    assert 0 < seen_calls[0]["first_content_timeout"] <= 90.0
    # Second attempt automatically disabled thinking mode
    assert seen_calls[1]["cfg"]["thinking_mode"] == "disabled"
    assert seen_calls[1]["max_tokens"] is None
    assert rep.tokens_used == 21384 + 9200


@pytest.mark.asyncio
async def test_cloud_author_caller_formats_human_readable_error_never_raw_dict() -> None:
    class _AlwaysTruncatedAdapter:
        async def complete(self, messages, **kwargs):
            return LLMCallResult(
                ok=False,
                content=None,
                finish_reason="length",
                usage={"prompt_tokens": 4000, "completion_tokens": 16384, "total_tokens": 20384},
                error={"kind": "invalid_response"},
                meta={
                    "model": "qwen4-max",
                    "finish_reason": "length",
                    "stream_error": "output_truncated",
                    "error_code": "LLM_OUTPUT_TRUNCATED",
                    "reasoning_chars": 19500,
                },
            )

    fuse = TurnFuse.from_timeout(300.0, stream_idle_timeout=90.0)
    cfg = {"provider": "custom", "api_key": "sk-test", "base_url": "https://mock.example/v1", "model": "qwen4-max"}
    caller = _make_adapter_llm_caller(
        _AlwaysTruncatedAdapter(),  # type: ignore[arg-type]
        cfg,
        workspace_id=1,
        task_id=10,
        fuse=fuse,
    )
    rep = await caller([{"role": "user", "content": "draft html"}], None)
    assert rep.ok is False
    assert rep.error_code == "LLM_OUTPUT_TRUNCATED"
    assert rep.error is not None
    assert "{'kind'" not in rep.error
    assert "思考过程" in rep.error


@pytest.mark.asyncio
async def test_html_author_passes_none_max_tokens_and_stops_on_zero_progress_under_turn_fuse() -> None:
    """`author_html_explorable_lesson` must pass `max_tokens=None` and halt on identical errors without magic repair caps."""
    seen_max_tokens: list[int | None] = []

    async def _repeating_bad_llm(messages: list[dict], max_tokens: int | None) -> AuthorLlmReply:
        seen_max_tokens.append(max_tokens)
        return AuthorLlmReply(ok=True, content="not-json-at-all", tokens_used=1200, model="qwen4-max")

    fuse = TurnFuse.from_timeout(120.0)
    res = await author_html_explorable_lesson(
        llm_caller=_repeating_bad_llm,
        mode="concept_cloud",
        topic="05A · TurnFuse 物理熔断",
        external_key="05a_turnfuse",
        fuse=fuse,
    )
    assert res["ok"] is False
    assert seen_max_tokens == [None, None]
    assert res["telemetry"]["fuse_stopped"] == "zero_progress"
    assert res["telemetry"]["repair_rounds"] == 1


def test_curriculum_author_args_accept_title_alias_for_topic_while_forbidding_other_extras() -> None:
    """`curriculum_author.create/update` cleanly coerces LLM `title` alias to `topic` without relaxing extra=forbid."""
    from pydantic import ValidationError

    from app.domains.study.curriculum.author_workflow import AuthorCreateArgs, AuthorUpdateArgs

    created = AuthorCreateArgs.model_validate(
        {"title": "05B · TurnFuse 物理熔断", "content_format": "html_explorable"}
    )
    assert created.topic == "05B · TurnFuse 物理熔断"
    assert created.content_format == "html_explorable"

    updated = AuthorUpdateArgs.model_validate({"note_id": 7, "title": "05B 更新"})
    assert updated.topic == "05B 更新"

    with pytest.raises(ValidationError):
        AuthorCreateArgs.model_validate({"topic": "ok", "unexpected_field": 123})


def test_message_out_exposes_user_mounted_skills_and_skill_params() -> None:
    """`message_item` must forward mounted skills and skill params on user messages for chat bubble pills."""
    from datetime import datetime, timezone

    from app.api.v1.study_chat_helpers import message_item

    row = SimpleNamespace(
        id=2933,
        request_id="req-477-3",
        role="user",
        content="给我生成html教学吧，现在的看的太累",
        status="completed",
        action="explain",
        sources=[],
        created_at=datetime.now(timezone.utc),
        attempt=1,
        error=None,
        model=None,
        project_id=None,
        coach={
            "mode": "auto",
            "agent_role": "coach",
            "active_skill": "tech-tutor",
            "active_skills": ["tech-tutor"],
            "skill_params": {"stage": "html", "depth": "standard"},
            "skill_params_map": {"tech-tutor": {"stage": "html", "depth": "standard"}},
        },
    )
    out = message_item(row)
    assert out["active_skill"] == "tech-tutor"
    assert out["active_skills"] == ["tech-tutor"]
    assert out["skill_params"] == {"stage": "html", "depth": "standard"}
    assert out["skill_params_map"] == {"tech-tutor": {"stage": "html", "depth": "standard"}}

