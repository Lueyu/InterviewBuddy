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


def test_resolve_cloud_author_cfg_uses_runtime_ceiling_instead_of_legacy_12k() -> None:
    """`resolve_cloud_author_cfg` must supply workspace/server cap (32k) when provider cfg omits `output_limit`."""
    from app.domains.study.curriculum.author_cloud_helpers import resolve_cloud_author_cfg

    settings = SimpleNamespace(study_output_budget=48000, private_llm_max_output_tokens=12000)
    base_cfg = {"provider": "custom", "model": "qwen4-max", "base_url": "https://mock.example/v1", "api_key": "sk-x"}

    # No workspace runtime prefs -> server hard cap (32000), not legacy 12000
    ws_default = SimpleNamespace(preferences={})
    resolved = resolve_cloud_author_cfg(base_cfg, ws=ws_default, settings=settings)
    assert resolved["output_limit"] == 32000

    # Chat style preset ("concise") without numeric max_output_tokens must not starve background lesson authoring
    ws_concise = SimpleNamespace(preferences={"llm_runtime": {"output_budget_preset": "concise"}})
    resolved_concise = resolve_cloud_author_cfg(base_cfg, ws=ws_concise, settings=settings)
    assert resolved_concise["output_limit"] == 32000

    # Explicit numeric max_output_tokens in Settings is honored
    ws_explicit = SimpleNamespace(preferences={"llm_runtime": {"max_output_tokens": 24576}})
    resolved_explicit = resolve_cloud_author_cfg(base_cfg, ws=ws_explicit, settings=settings)
    assert resolved_explicit["output_limit"] == 24576

    # Explicit per-model output_limit is preserved (and clamped to <= 32000 for billing ledger safety)
    resolved_model = resolve_cloud_author_cfg({**base_cfg, "output_limit": 16384}, ws=ws_default, settings=settings)
    assert resolved_model["output_limit"] == 16384
    resolved_over_32k = resolve_cloud_author_cfg({**base_cfg, "output_limit": 65536}, ws=ws_default, settings=settings)
    assert resolved_over_32k["output_limit"] == 32000

    # Lower server study_output_budget clamps explicit legacy workspace max_output_tokens; bool is ignored
    low_settings = SimpleNamespace(study_output_budget=16000, private_llm_max_output_tokens=12000)
    resolved_clamped = resolve_cloud_author_cfg(base_cfg, ws=ws_explicit, settings=low_settings)
    assert resolved_clamped["output_limit"] == 16000
    resolved_bool = resolve_cloud_author_cfg({**base_cfg, "output_limit": True}, ws=ws_default, settings=settings)
    assert resolved_bool["output_limit"] == 32000


@pytest.mark.asyncio
async def test_cloud_author_caller_steps_down_max_tokens_400_enables_length_finish_and_latches_direct() -> None:
    """Caller scopes `allow_length_finish`, steps down on HTTP 400 max_tokens range errors, and latches direct mode."""
    seen_cfgs: list[dict] = []

    class _StepDownAndTruncateAdapter:
        async def complete(self, messages, **kwargs):
            cfg_seen = dict(kwargs["cfg"])
            seen_cfgs.append(cfg_seen)
            n = len(seen_cfgs)
            if n == 1:
                return LLMCallResult(
                    ok=False,
                    content=None,
                    error={"kind": "http", "status": 400, "max_tokens_rejected": True},
                    upstream_error={"message": "Range of max_tokens should be [1, 16384]"},
                    meta={"model": "qwen4-max"},
                )
            if n == 2:
                return LLMCallResult(
                    ok=True,
                    content='{"title":"05B","sections":[{"id":"act-1"',
                    finish_reason="length",
                    usage={"prompt_tokens": 4000, "completion_tokens": 16384, "total_tokens": 20384},
                    meta={"model": "qwen4-max", "finish_reason": "length"},
                )
            return LLMCallResult(
                ok=True,
                content='}]}',
                finish_reason="stop",
                usage={"prompt_tokens": 18000, "completion_tokens": 500, "total_tokens": 18500},
                meta={"model": "qwen4-max", "finish_reason": "stop"},
            )

    fuse = TurnFuse.from_timeout(300.0, stream_idle_timeout=90.0)
    cfg = {
        "provider": "custom",
        "api_key": "sk-test",
        "base_url": "https://mock.example/v1",
        "model": "qwen4-max",
        "output_limit": 32000,
    }
    caller = _make_adapter_llm_caller(
        _StepDownAndTruncateAdapter(),  # type: ignore[arg-type]
        cfg,
        workspace_id=1,
        task_id=12,
        fuse=fuse,
        allow_length_finish=True,
    )
    rep1 = await caller([{"role": "user", "content": "draft html"}], None)
    assert rep1.ok is True
    assert rep1.finish_reason == "length"
    assert seen_cfgs[0]["allow_length_finish"] is True
    assert seen_cfgs[0]["output_limit"] == 32000
    assert seen_cfgs[1]["output_limit"] == 16384

    # Subsequent continuation call keeps reduced output_limit=16384 and latches thinking_mode="disabled"
    rep2 = await caller([{"role": "user", "content": "continue"}], None)
    assert rep2.ok is True
    assert seen_cfgs[2]["output_limit"] == 16384
    assert seen_cfgs[2]["thinking_mode"] == "disabled"

    # Markdown mode (default allow_length_finish=False) must NOT inject allow_length_finish
    md_seen: list[dict] = []

    class _MdAdapter:
        async def complete(self, messages, **kwargs):
            md_seen.append(dict(kwargs["cfg"]))
            return LLMCallResult(ok=True, content="ok", finish_reason="stop", meta={"model": "qwen4-max"})

    md_caller = _make_adapter_llm_caller(_MdAdapter(), cfg, workspace_id=1, task_id=13, fuse=fuse)  # type: ignore[arg-type]
    await md_caller([{"role": "user", "content": "md"}], None)
    assert md_seen[0].get("allow_length_finish") is None


@pytest.mark.asyncio
async def test_cloud_author_concurrent_400_stepdown_does_not_cascade_below_upstream_cap() -> None:
    """4 concurrent calls hitting HTTP 400 `[1, 16384]` must all converge to 16384 without cascading to 8192/4096."""
    import asyncio as _asyncio

    barrier_count = 0
    all_hit_first = _asyncio.Event()
    attempted_limits: list[int] = []

    class _ConcurrentCapAdapter:
        async def complete(self, messages, **kwargs):
            nonlocal barrier_count
            lim = int(kwargs["cfg"]["output_limit"])
            attempted_limits.append(lim)
            if lim > 16384:
                barrier_count += 1
                if barrier_count >= 4:
                    all_hit_first.set()
                await all_hit_first.wait()
                return LLMCallResult(
                    ok=False,
                    content=None,
                    error={"kind": "http", "status": 400, "max_tokens_rejected": True},
                    upstream_error={"message": "Range of max_tokens should be [1, 16384]"},
                    meta={"model": "qwen4-max"},
                )
            return LLMCallResult(ok=True, content="done", finish_reason="stop", meta={"model": "qwen4-max"})

    fuse = TurnFuse.from_timeout(120.0)
    cfg = {"provider": "custom", "api_key": "sk-test", "base_url": "https://mock.example/v1", "model": "qwen4-max", "output_limit": 32000}
    caller = _make_adapter_llm_caller(_ConcurrentCapAdapter(), cfg, workspace_id=1, task_id=14, fuse=fuse)  # type: ignore[arg-type]
    results = await _asyncio.gather(*(caller([{"role": "user", "content": f"p{i}"}], None) for i in range(4)))
    assert all(r.ok for r in results)
    assert all(lim in (32000, 16384) for lim in attempted_limits), attempted_limits


@pytest.mark.asyncio
async def test_real_adapter_max_tokens_400_marks_rejected_before_execution_for_clean_settlement(monkeypatch) -> None:
    """HTTP 400 `max_tokens` range rejection must settle as `rejected_before_execution=True` (never UNKNOWN)."""
    settle_calls: list[dict] = []

    async def _fake_reserve(*args, **kwargs):
        return "call-max-tok-400"

    async def _fake_settle(call_id, usage, *, has_output=False, rejected_before_execution=False):
        settle_calls.append(
            {"call_id": call_id, "usage": usage, "has_output": has_output, "rejected_before_execution": rejected_before_execution}
        )
        return SimpleNamespace(actual_nano_cny=0, state="SETTLED", billing_mode="token_only", cache_savings_nano_cny=0)

    async def _handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "Range of max_tokens should be [1, 16384]", "type": "invalid_request_error"}})

    transport = httpx.MockTransport(_handler)

    def _fake_model_client(_base_url: str, *, timeout: float = 60.0, event_hooks=None) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, timeout=timeout, event_hooks=event_hooks)

    pkg = adapter_client_mod._pkg()
    monkeypatch.setattr(pkg, "reserve", _fake_reserve)
    monkeypatch.setattr(pkg, "settle", _fake_settle)
    monkeypatch.setattr(pkg, "model_client", _fake_model_client)
    monkeypatch.setattr(adapter_transport_mod._pkg(), "model_client", _fake_model_client)

    res = await AgentAdapter().complete(
        [{"role": "user", "content": "hi"}],
        cfg={"provider": "custom", "api_key": "sk-test", "base_url": "https://mock.example/v1", "model": "qwen4-max", "output_limit": 32000},
        stream=True,
    )
    assert res.ok is False
    assert res.error is not None and res.error.get("max_tokens_rejected") is True
    assert len(settle_calls) == 1
    assert settle_calls[0]["rejected_before_execution"] is True
    assert res.meta.get("billing_state") == "SETTLED"

    # Unsupported parameter errors (e.g. o1/gpt-5 max_tokens unsupported) must NOT trigger cap step-down
    from app.domains.study.curriculum.author_cloud_helpers import parse_upstream_max_tokens_cap

    unsupported = LLMCallResult(
        ok=False,
        error={"kind": "http", "status": 400},
        upstream_error={"message": "Unsupported parameter: 'max_tokens' is not supported with this model."},
    )
    assert parse_upstream_max_tokens_cap(unsupported, 32000) is None


@pytest.mark.asyncio
async def test_html_author_seamlessly_continues_truncated_json_under_turn_fuse() -> None:
    """`author_html_explorable_lesson` stitches multi-chunk `finish_reason='length'` JSON into a valid lesson."""
    import json as _json

    valid_spec = {
        "title": "05B · TurnFuse 外层物理熔断与保缓存收口",
        "brand_mark": "05B · TURNFUSE",
        "kicker": "AGENT HARNESS · 零源码可探索精讲",
        "lead": "用回合级外层物理保险丝取代拍脑袋内部轮次上限，保住前缀缓存并避免误杀复杂排障。",
        "hero_metrics": [
            {"value": "41.67% → 96.00%", "label": "75 题基准通过率 [讲义已核实引用]", "tone": "good"},
            {"value": "1800s / 90s", "label": "外层墙钟与流静默看门狗", "tone": "accent"},
        ],
        "sections": [
            {
                "id": "act-1",
                "nav_label": "01 底层直觉",
                "kicker": "ACT 01",
                "title": "为什么裸 while 循环会上线即事故",
                "body_html": (
                    "<p>裸循环缺少回合级保险丝，一旦工具挂起或模型陷入重复参数调用，费用与延迟就会失控。</p>"
                    "<div class='stage'><div class='stage-head'><h3 class='stage-title'>保险丝实验室</h3></div>"
                    "<div class='range-row'><label for='wallSlider'>墙钟阈值</label><input id='wallSlider' type='range' min='30' max='1800' value='300'><span id='wallVal'>300s</span></div>"
                    "<div class='kpi-row'><div class='kpi'><div class='k-label'>当前状态</div><div class='k-val good' id='fuseStatus'>安全运行</div></div></div></div>"
                ),
            },
            {
                "id": "act-2",
                "nav_label": "02 保缓存收口",
                "kicker": "ACT 02",
                "title": "为什么收口只切 tool_choice 而不删工具列表",
                "body_html": (
                    "<p>删除工具声明会破坏系统前缀字节一致性，导致前缀 KV-Cache 全量失效；改为设置 tool_choice 为 none 可在禁调用的同时保住约九成前缀缓存命中。</p>"
                    "<div class='stage'><div class='stage-head'><h3 class='stage-title'>排障步进演练</h3></div>"
                    "<div class='controls'><button type='button' class='ctrl-btn primary' id='stepBtn'>推进下一步</button></div>"
                    "<div class='callout' id='stepOut'>步骤 1：并行调用只读探测工具获取现场证据。</div></div>"
                ),
            },
            {
                "id": "act-3",
                "nav_label": "03 面试武器库",
                "kicker": "ACT 03",
                "title": "30 秒四块口述骨架与诚实代价表",
                "body_html": (
                    "<p>结论先止血：用外层物理保险丝取代硬编码内部轮次上限，既防死循环烧钱又不误杀长排障链路。机制分层包括墙钟、流静默看门狗、轮后总账本、规范化签名零进展熔断与子代理预算预留。</p>"
                    "<table class='kv-table'><thead><tr><th>刻意接受的代价</th><th>当前边界内为何划算</th><th>量化推翻条件</th></tr></thead>"
                    "<tbody><tr><td>Token 轮后算账非流式硬切</td><td>不破坏结构化收尾与计费一致性</td><td>单次流式生成超 128K 且无上游预算控制</td></tr></tbody></table>"
                ),
            },
        ],
        "source_anchors": ["TurnFuse 外层保险丝：server/app/ai/harness/loop/turn_fuse.py"],
        "interactive_script": (
            "(function(){"
            "var s=document.getElementById('wallSlider');var v=document.getElementById('wallVal');var st=document.getElementById('fuseStatus');"
            "if(s&&v&&st){s.addEventListener('input',function(){v.textContent=s.value+'s';st.textContent=Number(s.value)<120?'易误杀长任务':'安全运行';});}"
            "var b=document.getElementById('stepBtn');var o=document.getElementById('stepOut');var idx=0;"
            "var steps=['步骤 1：并行调用只读工具','步骤 2：签名去重触发零进展熔断','步骤 3：切 tool_choice=none 保缓存收口'];"
            "if(b&&o){b.addEventListener('click',function(){idx=(idx+1)%steps.length;o.textContent=steps[idx];});}"
            "})();"
        ),
        "cards": [
            {
                "external_card_key": "turnfuse_kv_cache_close",
                "question": "为什么熔断收口时只切 tool_choice='none' 而不删除 tools 列表？",
                "answer": "结论：为了保住前缀 KV-Cache。机制：厂商缓存按系统提示加工具 Schema 前缀字节匹配，删工具会让整段前缀失效。边界：仅在收口轮切 tool_choice='none'。观测：对比收口轮 cached_tokens 命中率。",
                "knowledge_point": "保缓存收口",
                "card_kind": "tradeoff",
                "requires_dimensions": ["mechanism", "tradeoffs_or_cost"],
            },
            {
                "external_card_key": "turnfuse_zero_progress",
                "question": "规范化签名去重与零进展熔断相比硬编码轮次上限有什么优势与边界？",
                "answer": "结论：复杂深挖不被误杀，重复兜圈立刻止损。机制：按工具名加排序参数生成规范化签名，整轮零新信息直接熔断。边界：防不了近义词换皮兜圈，需外层墙钟与 Token 账本兜底。",
                "knowledge_point": "零进展熔断",
                "card_kind": "failure_mode",
                "requires_dimensions": ["mechanism", "verified_metrics_or_bounds"],
            },
            {
                "external_card_key": "turnfuse_subagent_reserve",
                "question": "为什么子代理派发预算要与主代理剩余时间的 75% 取小？",
                "answer": "结论：防止子代理吃光时间导致主代理无法综合收口。机制：取剩余墙钟、单次上限与剩余 75% 三者最小值，不足 0.5 秒直接拒派。观测：记录子代理超时比例与主代理收口成功率。",
                "knowledge_point": "子代理预算预留",
                "card_kind": "concept",
                "requires_dimensions": ["mechanism", "tradeoffs_or_cost"],
            },
        ],
    }
    full_json = _json.dumps(valid_spec, ensure_ascii=False)
    cut1 = len(full_json) // 2
    # Intentionally overlap 16 chars and wrap continuation in a markdown fence to test robust stitching
    part1 = full_json[:cut1]
    part2 = f"```json\n{full_json[cut1 - 16:]}\n```"

    calls: list[list[dict]] = []

    async def _chunked_llm(messages: list[dict], max_tokens: int | None) -> AuthorLlmReply:
        calls.append(messages)
        assert max_tokens is None
        if len(calls) == 1:
            return AuthorLlmReply(ok=True, content=part1, finish_reason="length", tokens_used=16000, model="qwen4-max")
        return AuthorLlmReply(ok=True, content=part2, finish_reason="stop", tokens_used=4000, model="qwen4-max")

    progress_msgs: list[str] = []

    async def _progress(stage: str, msg: str, pct: int, extra: dict) -> None:
        progress_msgs.append(msg)

    res = await author_html_explorable_lesson(
        llm_caller=_chunked_llm,
        mode="concept_cloud",
        topic="05B · TurnFuse 外层物理熔断与保缓存收口",
        external_key="05b_turnfuse",
        fuse=TurnFuse.from_timeout(180.0),
        progress_cb=_progress,
    )
    assert res["ok"] is True, res.get("validation")
    assert len(calls) == 2
    assert res["telemetry"]["llm_calls"] == 2
    assert res["telemetry"]["tokens_used"] == 20000
    assert any("无缝续写" in m for m in progress_msgs)
    assert "TurnFuse" in res["lesson"]["body_html"]
    assert len(res["lesson"]["cards"]) == 3

    # Zero-progress continuation (including whitespace-only or repeated tiny chunks) must halt cleanly
    ws_count = 0

    async def _whitespace_stalled_llm(messages: list[dict], max_tokens: int | None) -> AuthorLlmReply:
        nonlocal ws_count
        ws_count += 1
        if ws_count == 1:
            return AuthorLlmReply(ok=True, content='{"title":"incomplete', finish_reason="length", tokens_used=1000, model="qwen4-max")
        return AuthorLlmReply(ok=True, content="   \n  ", finish_reason="length", tokens_used=50, model="qwen4-max")

    stalled_res = await author_html_explorable_lesson(
        llm_caller=_whitespace_stalled_llm,
        mode="concept_cloud",
        topic="05B · Stalled",
        external_key="05b_stalled",
        fuse=TurnFuse.from_timeout(180.0),
    )
    assert stalled_res["ok"] is False
    assert stalled_res["telemetry"]["fuse_stopped"] == "zero_progress"
    assert "自动续写后仍未闭合" in (stalled_res["error"] or "")

    # Whitespace-prefixed boundary echo deduplication
    from codekit.curriculum_fuse import stitch_truncated_continuation

    assert stitch_truncated_continuation('{"title":"05B TurnFuse', '\n  "title":"05B TurnFuse","ok":true}') == '{"title":"05B TurnFuse","ok":true}'


