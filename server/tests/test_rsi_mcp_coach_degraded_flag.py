"""Red->Green regression tests for Track A bugfix `mcp-coach-silent-degraded-fallback`.

Ensures `mcp_coach.run_mcp_coach` never silently falls back to `_build_deterministic_reply`
without marking `degraded=True`, `generation_mode="degraded_no_llm"`, a secret-redacted
`degraded_reason`, and `model="deterministic-fallback"` — both in the returned payload
and persisted `StudyMessage.coach` metadata — while keeping normal LLM turns marked
`degraded=False`, `generation_mode="llm"`, `degraded_reason=None`.
"""
from __future__ import annotations

import logging

import pytest

from app.ai.harness.mcp.tools_bridge import format_mcp_tool_result
from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm.adapter import LLMCallResult
from app.domains.study import mcp_coach
from app.models import StudyMessage


def _coach_ctx(workspace_id: int) -> AgentToolContext:
    return AgentToolContext(
        workspace_id=workspace_id,
        is_owner=False,
        auth_method="mcp_token",
        channel="mcp",
        pack_id="ai-engineering",
        mcp_scopes=frozenset({"mcp:coach", "mcp:read"}),
    )


@pytest.mark.asyncio
async def test_mcp_coach_missing_credentials_marks_degraded(
    db_session,
    test_workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_plugins_bootstrapped()
    mcp_coach.ensure_mcp_coach_registered()

    async def _empty_cfg(*_args, **_kwargs):
        return {"source": "none", "api_key": "", "provider": "openai", "model": "gpt-4o-mini"}

    class _FailIfCalledAdapter:
        async def complete(self, *_args, **_kwargs):
            raise AssertionError("LLM must not be called without api_key")

    monkeypatch.setattr(mcp_coach, "resolve_effective_llm_config", _empty_cfg)
    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: _FailIfCalledAdapter())

    res = await mcp_coach.run_mcp_coach(
        db_session,
        _coach_ctx(test_workspace.id),
        message="讲讲 Agent 幂等性",
    )

    assert res["ok"] is True
    assert res["status"] == "ok"
    assert "[InterviewBuddy Coach |" in res["reply"]
    assert res["degraded"] is True
    assert res["generation_mode"] == "degraded_no_llm"
    assert res["degraded_reason"] == "NO_ACTIVE_LLM_CREDENTIALS"

    mcp_result = format_mcp_tool_result(res)
    assert mcp_result.structuredContent["degraded"] is True
    assert mcp_result.structuredContent["generation_mode"] == "degraded_no_llm"
    assert mcp_result.structuredContent["degraded_reason"] == "NO_ACTIVE_LLM_CREDENTIALS"

    msg = await db_session.get(StudyMessage, res["message_id"])
    assert msg is not None
    assert msg.model == "deterministic-fallback"
    assert msg.coach["degraded"] is True
    assert msg.coach["generation_mode"] == "degraded_no_llm"
    assert msg.coach["degraded_reason"] == "NO_ACTIVE_LLM_CREDENTIALS"


@pytest.mark.asyncio
async def test_mcp_coach_denied_llm_marks_degraded(
    db_session,
    test_workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_plugins_bootstrapped()
    mcp_coach.ensure_mcp_coach_registered()

    async def _denied_cfg(*_args, **_kwargs):
        return {"source": "denied", "api_key": "", "provider": "openai", "model": "gpt-4o-mini"}

    monkeypatch.setattr(mcp_coach, "resolve_effective_llm_config", _denied_cfg)

    res = await mcp_coach.run_mcp_coach(
        db_session,
        _coach_ctx(test_workspace.id),
        message="讲讲 ReAct 循环",
    )

    assert res["ok"] is True
    assert res["status"] == "ok"
    assert "[InterviewBuddy Coach |" in res["reply"]
    assert res["degraded"] is True
    assert res["generation_mode"] == "degraded_no_llm"
    assert res["degraded_reason"] == "EXTERNAL_MODEL_NOT_GRANTED"

    msg = await db_session.get(StudyMessage, res["message_id"])
    assert msg is not None
    assert msg.model == "deterministic-fallback"
    assert msg.coach["degraded"] is True
    assert msg.coach["generation_mode"] == "degraded_no_llm"
    assert msg.coach["degraded_reason"] == "EXTERNAL_MODEL_NOT_GRANTED"


@pytest.mark.asyncio
async def test_mcp_coach_loop_exception_marks_degraded_and_redacts_secrets(
    db_session,
    test_workspace,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ensure_plugins_bootstrapped()
    mcp_coach.ensure_mcp_coach_registered()

    async def _allow_cfg(*_args, **_kwargs):
        return {"source": "owner", "api_key": "sk-test-config-key", "provider": "openai", "model": "gpt-4o-mini"}

    fake_openai_key = "sk-proj-1234567890abcdefghij1234"
    fake_gh_pat = "ghp_1234567890abcdefghij123456"
    fake_kv_secret = "my_super_secret_999"
    fake_email = "owner@example.com"

    async def _exploding_loop(*_args, **_kwargs):
        raise RuntimeError(
            f"upstream 502 key={fake_openai_key} Bearer {fake_gh_pat} "
            f"api_key={fake_kv_secret} contact={fake_email}"
        )

    monkeypatch.setattr(mcp_coach, "resolve_effective_llm_config", _allow_cfg)
    monkeypatch.setattr(mcp_coach, "_run_llm_coach_loop", _exploding_loop)

    with caplog.at_level(logging.WARNING, logger="interviewbuddy.domains.study.mcp_coach"):
        res = await mcp_coach.run_mcp_coach(
            db_session,
            _coach_ctx(test_workspace.id),
            message="解释 KV-Cache",
        )

    assert res["ok"] is True
    assert res["status"] == "ok"
    assert "[InterviewBuddy Coach |" in res["reply"]
    assert res["degraded"] is True
    assert res["generation_mode"] == "degraded_no_llm"
    reason = res["degraded_reason"]
    assert isinstance(reason, str)
    assert reason.startswith("LLM_LOOP_ERROR:RuntimeError:")
    for leaked in (fake_openai_key, fake_gh_pat, fake_kv_secret, fake_email):
        assert leaked not in reason
        assert leaked not in caplog.text
    assert "[REDACTED" in reason

    msg = await db_session.get(StudyMessage, res["message_id"])
    assert msg is not None
    assert msg.model == "deterministic-fallback"
    assert msg.coach["degraded"] is True
    assert msg.coach["generation_mode"] == "degraded_no_llm"
    assert msg.coach["degraded_reason"] == reason


@pytest.mark.asyncio
async def test_mcp_coach_empty_or_failed_llm_result_marks_degraded(
    db_session,
    test_workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_plugins_bootstrapped()
    mcp_coach.ensure_mcp_coach_registered()

    async def _allow_cfg(*_args, **_kwargs):
        return {"source": "owner", "api_key": "sk-test-config-key", "provider": "openai", "model": "gpt-4o-mini"}

    class _FailedAdapter:
        async def complete(self, *_args, **_kwargs):
            return LLMCallResult(ok=False, content=None, error={"code": "upstream_error"})

    monkeypatch.setattr(mcp_coach, "resolve_effective_llm_config", _allow_cfg)
    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: _FailedAdapter())

    res = await mcp_coach.run_mcp_coach(
        db_session,
        _coach_ctx(test_workspace.id),
        message="解释 RAG 评估",
    )

    assert res["ok"] is True
    assert res["status"] == "ok"
    assert "[InterviewBuddy Coach |" in res["reply"]
    assert res["degraded"] is True
    assert res["generation_mode"] == "degraded_no_llm"
    assert res["degraded_reason"] == "LLM_UPSTREAM_UNAVAILABLE"

    msg = await db_session.get(StudyMessage, res["message_id"])
    assert msg is not None
    assert msg.model == "deterministic-fallback"
    assert msg.coach["degraded"] is True
    assert msg.coach["generation_mode"] == "degraded_no_llm"
    assert msg.coach["degraded_reason"] == "LLM_UPSTREAM_UNAVAILABLE"


@pytest.mark.asyncio
async def test_mcp_coach_normal_llm_path_marks_not_degraded(
    db_session,
    test_workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure_plugins_bootstrapped()
    mcp_coach.ensure_mcp_coach_registered()

    async def _allow_cfg(*_args, **_kwargs):
        return {"source": "owner", "api_key": "sk-test-config-key", "provider": "openai", "model": "gpt-4o-mini"}

    class _OkAdapter:
        async def complete(self, *_args, **_kwargs):
            return LLMCallResult(ok=True, content="这是真实模型给出的教练回答。", finish_reason="stop")

    monkeypatch.setattr(mcp_coach, "resolve_effective_llm_config", _allow_cfg)
    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: _OkAdapter())

    res = await mcp_coach.run_mcp_coach(
        db_session,
        _coach_ctx(test_workspace.id),
        message="解释分布式锁",
    )

    assert res["ok"] is True
    assert res["status"] == "ok"
    assert res["reply"] == "这是真实模型给出的教练回答。"
    assert res["degraded"] is False
    assert res["generation_mode"] == "llm"
    assert res["degraded_reason"] is None

    msg = await db_session.get(StudyMessage, res["message_id"])
    assert msg is not None
    assert msg.model == "gpt-4o-mini"
    assert msg.coach["degraded"] is False
    assert msg.coach["generation_mode"] == "llm"
    assert msg.coach["degraded_reason"] is None
