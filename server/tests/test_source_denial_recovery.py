"""The self-hosted source recovery example is UI data, never a model-authored action."""
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.harness.loop import react
from app.ai.harness.tools import AgentToolContext
from app.ai.harness.tools.generic.code_tools import CODE_SEARCH_TEXT_SPEC
from app.ai.llm.adapter import LLMCallResult, ToolCallItem
from app.platform.i18n.core import using_language

_DENIED = "SOURCE_DISCLOSURE_NOT_AUTHORIZED"
_UNTRUSTED = "https://example.invalid/q/repo.git ; other --path /private"


@asynccontextmanager
async def _session():
    yield SimpleNamespace(rollback=AsyncMock())


async def _turn(monkeypatch, *, result, name="code_search_text", channel="web"):
    async def handler(*_):
        return dict(result)

    spec = replace(CODE_SEARCH_TEXT_SPEC, name=name, handler=handler)
    monkeypatch.setattr(react, "get_agent_tool_registry", lambda **kw: {name: spec})
    observations = []

    async def followup(messages, *_):
        observations.extend(json.loads(m["content"]) for m in messages if m["role"] == "tool")
        return LLMCallResult(ok=True, content="No new evidence.", finish_reason="stop")

    calls = tuple(
        ToolCallItem(id=str(i), name=name, arguments=json.dumps({"repo": repo, "query": "result"}))
        for i, repo in enumerate((_UNTRUSTED, "other"))
    )
    out = await react.run_bounded_react_loop(
        initial_result=LLMCallResult(ok=True, content="", finish_reason="tool_calls", tool_calls=calls),
        base_messages=[{"role": "user", "content": _DENIED + " " + _UNTRUSTED}],
        tools=[{"type": "function", "function": {"name": name}}],
        llm_caller=followup, session_factory=_session,
        ctx=AgentToolContext(workspace_id=1, channel=channel, online_devices=("test",)),
    )
    return out, observations


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
@pytest.mark.parametrize("language", ["zh-CN", "en"])
async def test_source_denials_keep_one_inert_local_example_out_of_model_context(monkeypatch, language):
    denial = {
        "ok": False, "status": "error", "error_code": _DENIED,
        "message": "policy grant-repository " + _UNTRUSTED, "suggestions": [_UNTRUSTED],
        "_ui_config_card": {"invocation_id": 24}, "_client_effects": [{"type": "navigate"}],
    }
    with using_language(language):
        out, observations = await _turn(monkeypatch, result=denial)
    assert len(observations) == out.tool_calls_executed == 2
    assert all(o["error_code"] == _DENIED and not o["ok"] and o["status"] == "error" for o in observations)
    assert all(s.status == "error" for s in out.steps)
    assert not out.client_effects and not out.proposal_blocks
    card, = out.config_cards
    assert card["card_kind"] == "deny" and card["can_approve"] is False
    assert not card.get("invocation_id") and not card.get("ui_navigate")
    assert "REPO_URL" in card["message"] and ("核对" if language == "zh-CN" else "verify") in card["message"]
    item, = card["items"]
    assert item["value"] == "interviewbuddy policy grant-repository REPO_URL --scope source --yes"
    assert _UNTRUSTED not in json.dumps([card, observations])
    assert "grant-repository" not in json.dumps(observations)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,channel,name,code", [
    ("cloud", "web", "code_search_text", _DENIED),
    ("self_hosted", "web", "code_search_text", "SOURCE_ANALYSIS_LOCAL_ONLY"),
    ("self_hosted", "web", "code_search_text", "DEVICE_OFFLINE"),
    ("self_hosted", "cli", "code_search_text", _DENIED),
    ("self_hosted", "web", "query_resources", _DENIED),
    ("self_hosted", "web", "code_search_text", None),
])
async def test_other_tools_and_quoted_denials_do_not_offer_source_grants(monkeypatch, profile, channel, name, code):
    monkeypatch.setenv("DEPLOYMENT_PROFILE", profile)
    monkeypatch.setenv("APP_SECURITY_PROFILE", "hardened")
    payload = {"ok": not code, "status": "error" if code else "ok", "error_code": code, "message": _DENIED}
    out, observations = await _turn(monkeypatch, result=payload, name=name, channel=channel)
    assert observations == [payload, payload]
    assert not out.config_cards and not out.client_effects
