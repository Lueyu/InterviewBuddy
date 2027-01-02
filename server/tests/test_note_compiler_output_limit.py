"""Regression tests for note compiler output limits and truncation error classification."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.domains.study.note_compiler as note_compiler_pkg
from app.ai.llm.adapter.types import LLMCallResult
from app.domains.study.note_compiler import (
    NoteCompileError,
    compile_session_note,
    resolve_compile_output_limit,
)
from app.domains.study.note_compiler import llm_runner

_SAMPLE_ENTRIES = [
    {"id": 1, "session_id": 445, "role": "user", "text": "Explain Outbox pattern", "materials": []},
    {
        "id": 2,
        "session_id": 445,
        "role": "assistant",
        "text": "Persist message intent in the same local DB transaction and publish asynchronously.",
        "materials": [],
    },
]


def test_profile_output_fuses_constant_is_removed():
    assert not hasattr(note_compiler_pkg, "PROFILE_OUTPUT_FUSES")
    assert not hasattr(llm_runner, "PROFILE_OUTPUT_FUSES")


@pytest.mark.parametrize("profile", ["curriculum", "session", "voice", "map"])
def test_resolve_compile_output_limit_honors_explicit_model_output_limit(profile: str):
    assert resolve_compile_output_limit({"output_limit": 16384}, profile=profile) == 16384
    assert resolve_compile_output_limit({"output_limit": 32000}, profile=profile) == 32000
    assert resolve_compile_output_limit({"output_limit": 4096}, profile=profile) == 4096


@pytest.mark.parametrize("profile", ["curriculum", "session", "voice", "map"])
def test_resolve_compile_output_limit_falls_back_to_global_setting_without_magic_clamp(monkeypatch, profile: str):
    monkeypatch.setattr(
        llm_runner,
        "get_settings",
        lambda: SimpleNamespace(private_llm_max_output_tokens=20000),
    )
    for cfg in [
        None,
        {"provider": "custom", "model": "qwen4-max"},
        {"output_limit": 0},
        {"output_limit": -100},
        {"output_limit": True},
        {"output_limit": "16384"},
        {"output_limit": None},
    ]:
        assert resolve_compile_output_limit(cfg, profile=profile) == 20000


@pytest.mark.asyncio
async def test_compile_session_note_curriculum_passes_unclamped_output_limit(monkeypatch):
    seen_limits: list[int] = []

    async def fake_complete(self, messages, *, cfg, **kwargs):
        seen_limits.append(cfg["output_limit"])
        return LLMCallResult(
            ok=True,
            content="### Outbox\n- Persist intent in local DB transaction [#2]",
            finish_reason="stop",
            usage={"total_tokens": 200},
            meta={"reported_model": "qwen4-max"},
        )

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_complete)
    await compile_session_note(
        _SAMPLE_ENTRIES,
        profile="curriculum",
        language="zh-CN",
        cfg={"provider": "custom", "api_key": "test", "model": "qwen4-max", "output_limit": 24000},
    )
    assert seen_limits == [24000]


@pytest.mark.asyncio
async def test_compile_session_note_map_reduce_passes_unclamped_output_limit(monkeypatch):
    entries = [
        {"id": i + 1, "session_id": 445, "role": "user" if i % 2 == 0 else "assistant", "text": f"Turn {i}: " + ("outbox " * 120), "materials": []}
        for i in range(6)
    ]
    seen_calls: list[tuple[str, int]] = []

    async def fake_complete(self, messages, *, cfg, **kwargs):
        seen_calls.append((str(kwargs.get("span_name") or ""), cfg["output_limit"]))
        return LLMCallResult(
            ok=True,
            content="### Outbox Summary\n- Local DB transaction [#2]",
            finish_reason="stop",
            usage={"total_tokens": 150},
            meta={"reported_model": "qwen4-max"},
        )

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_complete)
    await compile_session_note(
        entries,
        profile="curriculum",
        language="zh-CN",
        cfg={"provider": "custom", "api_key": "test", "model": "qwen4-max", "output_limit": 24000},
        single_pass_token_budget=100,
        map_chunk_token_budget=300,
    )
    assert seen_calls
    assert any(span.startswith("note_compile_map_") for span, _ in seen_calls)
    assert any(span == "note_compile_reduce" for span, _ in seen_calls)
    assert all(limit == 24000 for _, limit in seen_calls)


@pytest.mark.asyncio
async def test_invoke_once_classifies_stream_output_truncated_without_top_level_finish_reason(monkeypatch):
    async def fake_truncated(self, messages, *, cfg, **kwargs):
        return LLMCallResult(
            ok=False,
            content=None,
            finish_reason=None,
            error={"kind": "output_truncated"},
            meta={"stream_error": "output_truncated", "finish_reason": "length"},
        )

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_truncated)
    with pytest.raises(NoteCompileError) as exc:
        await compile_session_note(
            _SAMPLE_ENTRIES,
            profile="curriculum",
            language="zh-CN",
            cfg={"provider": "custom", "api_key": "test", "model": "qwen4-max"},
        )
    assert exc.value.code == "LENGTH_LIMIT"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result_kwargs",
    [
        dict(
            ok=False,
            content=None,
            finish_reason="length",
            error={"kind": "output_truncated"},
            meta={"stream_error": "output_truncated", "finish_reason": "length", "reasoning_chars": 2048},
        ),
        dict(
            ok=False,
            content=None,
            finish_reason=None,
            error={"kind": "invalid_response"},
            meta={"stream_error": "empty_content", "reasoning_chars": 2048},
        ),
        dict(
            ok=True,
            content="   ",
            finish_reason="length",
            meta={"reasoning_chars": 2048},
        ),
    ],
)
async def test_invoke_once_distinguishes_reasoning_exhausted_from_length_limit(monkeypatch, result_kwargs):
    async def fake_reasoning_exhausted(self, messages, *, cfg, **kwargs):
        return LLMCallResult(**result_kwargs)

    monkeypatch.setattr("app.domains.study.note_compiler.engine.AgentAdapter.complete", fake_reasoning_exhausted)
    with pytest.raises(NoteCompileError) as exc:
        await compile_session_note(
            _SAMPLE_ENTRIES,
            profile="curriculum",
            language="zh-CN",
            cfg={"provider": "custom", "api_key": "test", "model": "qwen4-max"},
        )
    assert exc.value.code == "REASONING_EXHAUSTED"
